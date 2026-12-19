"""Syncing Jellyfin libraries into Kodi: first sync in resumable pages, item writes, live
changes, catch-up and drift repair."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import (Callable, Collection, Dict, FrozenSet, Iterable, List, NamedTuple,
                    Optional, Sequence, Set, Tuple)

from .. import log
from .art_precache import precache
from ..domain import dates, gate, sync_plan
from ..domain.errors import AuthRejected, ConnectionLost, ItemError, ServerRefused
from ..domain.events import Change, ChangeKind
from ..domain.gate import KodiState
from ..domain.model import (Connection, FailedItem, ItemKind, ItemRef, KodiRef, Library,
                            MediaItem, Mode, ServerItem, UserData, removal_rank)
from ..domain.music import kodi_db_of
from ..domain.sync_plan import BURST, PAGE_SIZE, PLAY_STATE_EVERY, PLAY_STATE_PAGE, batches
from ..ports.clock import Clock
from ..ports.image_cache import ImageCache
from ..ports.kodi_signal import KodiSignal
from ..ports.library_store import LibraryStore, LibraryTxn, StoreBusy
from ..ports.mapping_store import MappingStore
from ..ports.media_server import MediaServer
from ..ports.ui import UiPort

LOG = log.get("app.sync_service")

TITLE = "Jellybear"
PROGRESS_TEXT = "sync_progress"
_ENGLISH = {PROGRESS_TEXT: "{library}: {done} of {total}"}

PLAYBACK_POLL_SECONDS = 1.0
PROGRESS_INTERVAL = 1.0     # seconds between two progress updates of a first sync

# (progress kind, item kind, show progress) per library type, in sync order.
# Boxsets come after the movies so that their members are already mapped.
_PHASES = {
    "movies": (("movie", ItemKind.MOVIE, True), ("boxset", ItemKind.BOXSET, False)),
    "tvshows": (("series", ItemKind.SERIES, True),),
    "musicvideos": (("musicvideo", ItemKind.MUSIC_VIDEO, True),),
    # songs after their artists; each song page brings its albums along (_write_with_parents):
    # Kodi cannot open an album without a song, so none is written or announced alone
    "music": (("artist", ItemKind.MUSIC_ARTIST, True), ("song", ItemKind.AUDIO, True)),
}

# Parents before children inside one transaction.
_RANK = {ItemKind.MOVIE: 0, ItemKind.SERIES: 0, ItemKind.SEASON: 1, ItemKind.EPISODE: 2,
         ItemKind.BOXSET: 3, ItemKind.MUSIC_VIDEO: 0, ItemKind.MUSIC_ARTIST: 0,
         ItemKind.MUSIC_ALBUM: 1, ItemKind.AUDIO: 2}

_ALL_KINDS = (ItemKind.MOVIE, ItemKind.SERIES, ItemKind.SEASON, ItemKind.EPISODE,
              ItemKind.BOXSET, ItemKind.MUSIC_VIDEO, ItemKind.MUSIC_ARTIST,
              ItemKind.MUSIC_ALBUM, ItemKind.AUDIO)
# What a library lists directly; seasons and episodes follow their series. Collections are
# listed apart: Jellyfin lists them under a library only for BoxSet alone (then those that
# hold one of the library's movies), never next to other types. A music videos library is
# asked for music videos only, the others for movies and series (_LISTED_KINDS).
_LISTED_KINDS = {"movies": (ItemKind.MOVIE, ItemKind.SERIES),
                 "tvshows": (ItemKind.MOVIE, ItemKind.SERIES),
                 "musicvideos": (ItemKind.MUSIC_VIDEO,),
                 # songs follow their album (_Libraries.of)
                 "music": (ItemKind.MUSIC_ARTIST, ItemKind.MUSIC_ALBUM)}
# Only the key of the listing cache and the "not a set" test in _library_of: it says which
# kinds a top item can have, not what a library is asked for (that is _LISTED_KINDS).
_TOP_KINDS = (ItemKind.MOVIE, ItemKind.SERIES, ItemKind.MUSIC_VIDEO)
_SETS = (ItemKind.BOXSET,)
_MUSIC_VIDEOS = (ItemKind.MUSIC_VIDEO,)
# Kodi keeps play state on files only.
_PLAY_STATE_TYPES = ("movie", "episode", "musicvideo", "song")
# Library types v0.1 writes into Kodi; the service loop leaves the others alone.
SYNCED_TYPES = tuple(_PHASES)
# What a catch-up compares per library type, one server call per group: everything the
# mapping holds for it (collections apart, see _SETS), and the kinds whose play state Kodi
# keeps.
_CATCH_UP_KINDS = {"movies": ((ItemKind.MOVIE,), _SETS),
                   "tvshows": ((ItemKind.SERIES, ItemKind.SEASON, ItemKind.EPISODE),),
                   "musicvideos": (_MUSIC_VIDEOS,),
                   "music": ((ItemKind.MUSIC_ARTIST, ItemKind.MUSIC_ALBUM, ItemKind.AUDIO),)}
_KODI_TYPES = {ItemKind.MOVIE: "movie", ItemKind.SERIES: "tvshow", ItemKind.SEASON: "season",
               ItemKind.EPISODE: "episode", ItemKind.BOXSET: "set",
               ItemKind.MUSIC_VIDEO: "musicvideo", ItemKind.MUSIC_ARTIST: "artist",
               ItemKind.MUSIC_ALBUM: "album", ItemKind.AUDIO: "song"}
_USER_DATA_KINDS = {"movies": (ItemKind.MOVIE,), "tvshows": (ItemKind.EPISODE,),
                    "musicvideos": _MUSIC_VIDEOS, "music": (ItemKind.AUDIO,)}
# What the confirm step of a catch-up checks for a move to another library (R21: a boxset
# is not checked, nor is an artist); seasons and episodes follow their series, songs their
# album.
_OWN_ANCESTORS = (ItemKind.MOVIE, ItemKind.SERIES, ItemKind.MUSIC_VIDEO, ItemKind.MUSIC_ALBUM)
_SERIES_ANCESTORS = (ItemKind.SEASON, ItemKind.EPISODE)

Changes = Dict[ItemRef, Change]


def shared_sets_key(cid: str, library_id: str) -> str:
    """Meta key: collections a movies library lists that another synced library keeps."""
    return "shared_sets:%s:%s" % (cid, library_id)


def empty_albums_key(cid: str, library_id: str) -> str:
    """Meta key: ids of the library's albums left out for want of a song (comma
    separated). A catch-up counts them as here and does not fetch them again; the first
    song of one brings it along."""
    return "empty_albums:%s:%s" % (cid, library_id)


def first_sync_key(cid: str, library_id: str) -> str:
    """Meta key: the start moment of a first sync that has not finished."""
    return "first_sync:%s:%s" % (cid, library_id)


class _Aborted(Exception):
    """Kodi quits, or IPC work waits, in the middle of a catch-up page loop."""


def _english(key: str, values: dict) -> str:
    return _ENGLISH[key].format(**values)


@dataclass(frozen=True)
class SyncReport:
    written: int
    failed: int
    removed: int

    def __add__(self, other: "SyncReport") -> "SyncReport":
        return SyncReport(self.written + other.written, self.failed + other.failed,
                          self.removed + other.removed)


_EMPTY = SyncReport(0, 0, 0)


class _Page(NamedTuple):
    """One page of a library listing. ``size``: the places of the window it covers;
    ``skipped``: the server refused the window and its ids, nothing of it was read;
    ``unread``: ids of the window the server refused one by one (id -> error), for the
    caller to record once the page is done."""
    items: List[ServerItem]
    total: int
    size: int
    skipped: bool = False
    unread: Dict[str, str] = {}


class SyncService:
    def __init__(self, conn: Connection, server: MediaServer, store: LibraryStore,
                 mapping: MappingStore, signal: KodiSignal, ui: UiPort,
                 state: Callable[[], KodiState], clock: Clock,
                 text: Callable[[str, dict], str] = _english, title: str = TITLE,
                 types: Optional[Collection[str]] = None,
                 images: Optional[ImageCache] = None,
                 preload: Callable[[], bool] = lambda: True) -> None:
        """``types``: the library types this instance syncs (default SYNCED_TYPES); the
        others are left alone (music without a music DB). ``images``: Kodi's texture cache,
        filled with the art of each written page while ``preload`` says so."""
        self._conn = conn
        self._images = images
        self._art_pending: List[MediaItem] = []     # written, art not cached yet
        self._preload = preload
        self._types: FrozenSet[str] = frozenset(SYNCED_TYPES if types is None else types)
        self._server = server
        self._store = store
        self._mapping = mapping
        self._signal = signal
        self._ui = ui
        self._state = state
        self._clock = clock
        self._text = text
        self._title = title
        self._shown = False
        self._shown_done: Optional[int] = None    # last count shown in this phase
        self._shown_at: Optional[float] = None   # last state read for the count
        self._unsignalled = False
        self._parents_set = False   # old movies got their parent path (repair_drift)
        self._paths_checked = False     # 0.3.0 play URLs moved since this start (_fix_paths)
        self._stopped = False
        self._failed = False
        # ids recorded as failed by a server error since the last catch-up began: that
        # catch-up's retry leaves them for the next one
        self._fresh_failures: Set[str] = set()
        self._play_states_at: Optional[datetime] = None   # the last full play state listing
        self._play_states_now = True                      # this catch-up lists them
        self._play_states_failed = False                  # a play state page was refused
        # ids whose write failed in this run (first sync, catch-up, burst): a parent among
        # them is not fetched again for the next page (one try per run)
        self._run_failed: Set[str] = set()

    # first sync

    def first_sync(self, library: Library) -> SyncReport:
        """Write every item of ``library`` page by page; resume where a run stopped."""
        phases = (_PHASES.get(library.collection_type)
                  if library.collection_type in self._types else None)
        if phases is None:
            LOG.info("library %s (%s) is not synced", library.name, library.collection_type)
            return _EMPTY
        cid, lib = self._conn.id, library.id
        run = _Run(self._mapping, cid, lib)
        report = _EMPTY
        self._unsignalled = False
        self._run_failed = set()
        try:
            for kind, item_kind, show in phases:
                done, phase_report = self._pages(library, kind, item_kind, show, run)
                report += phase_report
                if not done:
                    return report  # Kodi quits or IPC work waits; the progress is saved
        finally:
            self._close_progress()
        with self._mapping.batch():
            self._mapping.set_watermark(cid, lib, run.started or self._clock.now())
            self._mapping.clear_progress(cid, lib)
            run.finish()
        self._flush_signal()
        return report

    def _pages(self, library: Library, kind: str, item_kind: ItemKind, show: bool,
               run: "_Run") -> Tuple[bool, SyncReport]:
        cid, lib = self._conn.id, library.id
        start = self._mapping.progress(cid, lib, kind)
        report = _EMPTY
        first = True
        total: Optional[int] = None
        self._shown_done = None         # a phase counts on from where it starts
        self._shown_at = None
        while True:
            if not self._hold_for_playback():
                return False, report
            try:
                items, total, size, _, unread = self._listed_page(lib, [item_kind], start,
                                                                  total)
                if run.started is None:
                    run.note_start(self._server.server_date() or self._clock.now())
                if show and first:
                    self._show(library, start, total, force=True)
                first = False
                if not size:
                    return True, report
                done_at = start + size
                ticked = 0
                listed = {i.id for i in items}

                def tick(item_id: str) -> None:
                    # one item of the page is done (written or failed); the page's own
                    # end shows the rest. The albums a song page brings along do not count.
                    nonlocal ticked
                    if item_id not in listed:
                        return
                    ticked += 1
                    if show:
                        self._show(library, min(start + ticked, done_at), total)

                def advance() -> None:
                    # a page cut by playback is read again on resume: its unread items
                    # count their try only with the page done
                    self._note_refused(unread, lib)
                    self._mapping.set_progress(cid, lib, kind, done_at)

                page = _EMPTY
                if item_kind is ItemKind.SERIES and items:
                    for index, series in enumerate(items):
                        if index and not self._hold_for_playback():
                            # written series stay; the page is fetched again on resume
                            return False, report + page
                        last = index == len(items) - 1
                        page += self._write_listed_series(series, lib,
                                                          advance if last else None)
                        if show:
                            self._show(library, start + index + 1, total)
                elif item_kind is ItemKind.AUDIO:
                    page = self._write_with_parents(items, lib, advance, tick=tick)
                else:
                    page = self._write(self._own_sets(items, lib), lib, advance, tick=tick)
            except (ConnectionLost, AuthRejected, StoreBusy):
                self._mapping.set_progress(cid, lib, kind, start)
                raise
            report += page
            start = done_at
            if page.written:
                self._unsignalled = True
            self._flush_signal()
            if show:
                self._show(library, start, total, force=True)
            if start >= total:
                return True, report

    def _listed_page(self, library_id: str, kinds: Sequence[ItemKind], start: int,
                     total: Optional[int], *, since: Optional[datetime] = None) -> _Page:
        """One page of a library listing. When the server refuses the page (one bad item
        can), the window's ids are listed and fetched; those the server refuses come back
        in ``unread``. When it refuses the ids too, the window is skipped (the next
        catch-up's listing finds them). Without a total from an earlier page the count
        gives it. When the count fails too, the server fails as a whole, not one item: the
        ServerRefused goes to the caller, the library fails and its progress stays."""
        try:
            items, total = self._server.items(library_id, kinds, start, PAGE_SIZE, since=since)
            return _Page(items, total, len(items))
        except ServerRefused as error:
            LOG.warning("page %d of %s: %s; item by item", start, library_id, error)
        try:
            ids, total = self._server.page_ids(library_id, kinds, start, PAGE_SIZE,
                                               since=since)
        except ServerRefused as error:
            LOG.warning("ids of page %d of %s not read either: %s; skipped", start,
                        library_id, error)
            if total is None:
                # with a delta: an upper bound; refused too: the whole server fails
                total = self._server.count(library_id, kinds)
            return _Page([], total, max(0, min(PAGE_SIZE, total - start)), skipped=True)
        items, unread = self._fetch_readable(library_id, ids)
        return _Page(items, total, len(ids), unread=unread)

    def _record_refused(self, errors: Dict[str, str], library_id: str, *,
                        names: Optional[Dict[str, str]] = None,
                        then: Optional[Callable[[], None]] = None) -> None:
        """Record items the server refused as failed (their retry waits for the next
        catch-up); ``then`` runs in the same mapping batch."""
        if not errors and then is None:
            return
        with self._mapping.batch():
            self._note_refused(errors, library_id, names=names)
            if then is not None:
                then()

    def _note_refused(self, errors: Dict[str, str], library_id: str, *,
                      names: Optional[Dict[str, str]] = None) -> None:
        """_record_refused inside a mapping batch the caller holds."""
        self._fresh_failures.update(errors)
        for item_id, error in sorted(errors.items()):
            LOG.warning("item %s failed: %s", item_id, error)
            self._mapping.fail(ItemRef(self._conn.id, item_id), error,
                               name=(names or {}).get(item_id, ""), library_id=library_id,
                               at=self._clock.now())

    def _write_listed_series(self, series: ServerItem, library_id: str,
                             then: Optional[Callable[[], None]]) -> SyncReport:
        """_write_series for a listed page: a series whose seasons or episodes the server
        refuses is recorded as failed, and ``then`` (the page's progress) runs all the
        same."""
        try:
            return self._write_series(series, library_id, then)
        except ServerRefused as error:
            self._record_refused({series.id: str(error)}, library_id,
                                 names={series.id: series.name}, then=then)
            return SyncReport(0, 1, 0)

    def _write_series(self, series: ServerItem, library_id: str,
                      then: Optional[Callable[[], None]], *, force: bool = False) -> SyncReport:
        if not series.id:
            return self._write([series], library_id, then, force=force)
        seasons = self._server.seasons(series.id)
        episodes = self._server.episodes(series.id)
        return self._write([series] + seasons + episodes, library_id, then, force=force)

    def _own_sets(self, items: List[ServerItem], library_id: str) -> List[ServerItem]:
        """``items`` without the collections mapped in another synced library: Jellyfin
        lists a collection in every library that holds one of its movies; it stays with the
        first one that mapped it."""
        sets = [i.id for i in items if i.kind is ItemKind.BOXSET and i.id]
        if not sets:
            return items
        elsewhere = self._mapped_elsewhere(sets, library_id)
        return [i for i in items if i.id not in elsewhere]

    def _mapped_elsewhere(self, item_ids: Sequence[str], library_id: str) -> Set[str]:
        """Those ``item_ids`` mapped in another synced library than ``library_id``."""
        synced = set(self._synced())
        return {i for i, lib in self._mapping.libraries_of(self._conn.id, item_ids).items()
                if lib != library_id and lib in synced}

    def _aborted(self) -> bool:
        return self._clock.wait(0)

    def _check_abort(self) -> None:
        if self._aborted():
            raise _Aborted()

    def _hold_for_playback(self) -> bool:
        """Wait while video plays; False when Kodi asks to abort."""
        if self._aborted():
            return False
        while not gate.may_write_metadata(self._state()):
            self._close_progress()
            if self._clock.wait(PLAYBACK_POLL_SECONDS):
                return False
        return True

    def _flush_signal(self) -> None:
        if self._unsignalled and gate.may_signal(self._state()):
            self._signal.batch_written()
            self._unsignalled = False
        # Kodi shows the page first: its images can take a while
        self._precache()

    def _show(self, library: Library, done: int, total: int, *, force: bool = False) -> None:
        """Show the count; at most once a second unless ``force`` (phase start and end).
        A count not above the last shown one of the phase stays hidden."""
        if total <= 0:
            return
        now = self._clock.monotonic()
        if self._shown_done is not None and done <= self._shown_done:
            return      # hidden counts skip the state query (4 Kodi calls)
        if (not force and self._shown_at is not None
                and now - self._shown_at < PROGRESS_INTERVAL):
            return      # so do throttled ones, also while the gate is shut
        self._shown_at = now
        if not gate.may_show_progress(self._state()):
            self._close_progress()
            return
        self._shown_done = done
        text = self._text(PROGRESS_TEXT, {"library": library.name, "done": done,
                                          "total": total})
        self._ui.progress(self._title, min(100, done * 100 // total), text)
        self._shown = True

    def _close_progress(self) -> None:
        if self._shown:
            self._ui.progress_close()
            self._shown = False

    # live changes

    def apply(self, changes: Changes) -> Changes:
        """Apply one coalesced flush of server changes; return the changes held back.

        User data goes through Kodi at once (except the playing item's), also when it rides
        on an update. Updates and removals wait while video plays or just stopped; they
        come back to the caller for the next flush.
        """
        return self._apply(changes, {})

    def _apply(self, changes: Changes, hint: Dict[str, str], *,
               moved: Optional[Set[str]] = None) -> Changes:
        """apply; ``hint`` (item id -> library) places new items without listing the
        synced libraries, and the mapped ``moved`` ones (a catch-up's listing sees a move
        between synced libraries before the mapping does)."""
        state = self._state()
        self._apply_user_data([c for c in changes.values() if c.user_data is not None
                               and c.kind is not ChangeKind.REMOVED], state)
        meta = {r: c for r, c in changes.items() if c.kind is not ChangeKind.USERDATA}
        if meta and not gate.may_write_metadata(state):
            return meta
        held: Changes = {}
        self._remove([r for r, c in meta.items() if c.kind is ChangeKind.REMOVED])
        refs = [r for r, c in meta.items() if c.kind is ChangeKind.UPDATED]
        if refs:
            try:
                plan = self._resolve(refs, hint, moved=moved)
                burst = plan.count > BURST
                if not burst:
                    self._update(plan)
            except ServerRefused as error:    # one item may fail the batch
                LOG.warning("update of %d items: %s; one by one", len(refs), error)
                held.update((r, meta[r]) for r in self._update_one_by_one(refs, hint, moved))
            else:
                if burst and not self._page_burst(plan.libraries()):
                    held.update((r, meta[r]) for r in refs)
        self._flush_signal()
        return held

    def _update_one_by_one(self, refs: Sequence[ItemRef], hint: Dict[str, str],
                           moved: Optional[Set[str]]) -> List[ItemRef]:
        """A server error for one item must not hold the others back: each is fetched and
        written alone, a failing one is recorded with a try. Returns the refs not reached
        because Kodi asks to abort."""
        libraries = self._mapping.libraries_of(self._conn.id, [r.item_id for r in refs])
        for index, ref in enumerate(refs):
            if self._aborted():
                return list(refs[index:])
            try:
                self._update(self._resolve([ref], hint, moved=moved))
            except ServerRefused as error:
                LOG.warning("item %s failed: %s", ref.item_id, error)
                self._fresh_failures.add(ref.item_id)
                library_id = libraries.get(ref.item_id) or hint.get(ref.item_id, "")
                with self._mapping.batch():
                    self._mapping.fail(ref, str(error), library_id=library_id,
                                       at=self._clock.now())
        return []

    def tick(self) -> None:
        """Called by the service loop: send a held-back batch signal once Kodi allows it."""
        self._flush_signal()

    def _apply_user_data(self, changes: List[Change], state: KodiState) -> None:
        applied: List[Change] = []
        # a change Kodi made that waits for the server: the server's older state stays out
        queued = ({q.ref for q in self._mapping.queued_user_data(self._conn.id)}
                  if changes else set())
        for change in changes:
            if change.ref in queued:
                continue
            if not gate.may_apply_user_data(state, change.ref):
                continue
            known = self._mapping.get_item(change.ref)
            if known is None or known[0].kodi_type not in _PLAY_STATE_TYPES:
                continue
            if _same_play_state(change.user_data, self._mapping.user_data_of(change.ref)):
                continue  # our own write coming back, or nothing new
            runtime = self._mapping.runtime_of(change.ref)
            try:
                self._signal.apply_user_data(known[0], change.user_data,
                                             total=runtime if runtime else None,
                                             of=change.ref)
            except Exception as error:   # e.g. a row the user removed in Kodi
                LOG.warning("play state of %s not applied: %s", change.ref.item_id, error)
                continue                 # its mapped play state stays as it was
            applied.append(change)
        if applied:
            with self._mapping.batch():
                for change in applied:
                    self._mapping.set_user_data(change.ref, change.user_data)

    def _keep_queued(self, todo: List[Tuple[MediaItem, Optional[KodiRef]]]
                     ) -> List[Tuple[MediaItem, Optional[KodiRef]]]:
        """A change Kodi made that waits for the server keeps its mapped play state through
        a metadata write: the server's is the older one (Settled 9)."""
        if not todo:
            return todo
        queued = {q.ref for q in self._mapping.queued_user_data(self._conn.id)}
        if not queued:
            return todo
        kept = []
        for item, existing in todo:
            mapped = self._mapping.user_data_of(item.ref) if item.ref in queued else None
            if mapped is not None:
                item = replace(item, user_data=mapped)
            kept.append((item, existing))
        return kept

    def _synced(self) -> List[str]:
        return [c.library_id for c in self._mapping.choices()
                if c.connection_id == self._conn.id and c.mode is Mode.SYNC]

    def _resolve(self, refs: Sequence[ItemRef], hint: Optional[Dict[str, str]] = None, *,
                 moved: Optional[Set[str]] = None) -> "_Plan":
        """Sort updated refs into synced libraries; drop those in none.

        Mapped refs keep their library. Unmapped ones are fetched by id (kinds we do not
        sync never come back) and placed through ``_Libraries``.
        """
        synced = self._synced()
        libraries = _Libraries(self._server, self._mapping, self._conn.id, synced, hint,
                               moved=moved, types=self._types)
        libraries.look_up(ref.item_id for ref in refs)
        plan = _Plan(synced, libraries)
        unmapped: List[str] = []
        for ref in refs:
            lib = libraries.mapped(ref.item_id)
            if lib is None:
                unmapped.append(ref.item_id)
            else:
                plan.mapped.setdefault(lib, []).append(ref.item_id)
        if synced and unmapped:
            plan.add(self._fetch(synced[0], unmapped))
        return plan

    def _update(self, plan: "_Plan") -> None:
        mapped = [i for ids in plan.mapped.values() for i in ids]
        if mapped:
            plan.add(self._fetch(plan.synced[0], mapped))
        missing = plan.missing_parents()
        if missing:
            plan.add(self._fetch(plan.synced[0], missing))
        for lib, items in plan.items.items():
            if self._write(items, lib, None, relocate=plan.relocated).written:
                self._unsignalled = True

    def _fetch(self, library_id: str, ids: Sequence[str]) -> List[ServerItem]:
        # R2: the library is passed but Jellyfin ignores it next to ids
        items: List[ServerItem] = []
        for batch in batches(ids):
            page, _ = self._server.items(library_id, _ALL_KINDS, 0, len(batch), ids=batch)
            items.extend(page)
        return items

    def _fetch_readable(self, library_id: str,
                        ids: Sequence[str]) -> Tuple[List[ServerItem], Dict[str, str]]:
        """_fetch that goes one by one after a server error; returns the items and the ids
        the server answered with an error (id -> error)."""
        try:
            return self._fetch(library_id, ids), {}
        except ServerRefused as error:    # one item may fail the batch
            LOG.warning("fetch of %d items: %s; one by one", len(ids), error)
        items: List[ServerItem] = []
        unread: Dict[str, str] = {}
        for item_id in ids:
            try:
                items.extend(self._fetch(library_id, [item_id]))
            except ServerRefused as error:
                LOG.warning("item %s not read: %s", item_id, error)
                unread[item_id] = str(error)
        return items, unread

    def _page_burst(self, library_ids: Set[str]) -> bool:
        """Too many updates to fetch one by one: page through the libraries they touch.

        False when playback interrupted it.
        """
        self._run_failed = set()
        for library in self._server.libraries():
            if library.id in library_ids and not self._page_library(library):
                return False
        return True

    def _page_library(self, library: Library) -> bool:
        for _, item_kind, _ in _PHASES.get(library.collection_type, ()):
            start = 0
            total: Optional[int] = None
            while True:
                if self._aborted() or not gate.may_write_metadata(self._state()):
                    return False
                items, total, size, _, unread = self._listed_page(library.id, [item_kind],
                                                                  start, total)
                if not size:
                    break
                self._record_refused(unread, library.id)
                page = _EMPTY
                if item_kind is ItemKind.SERIES:
                    for index, series in enumerate(items):
                        if index and (self._aborted()
                                      or not gate.may_write_metadata(self._state())):
                            self._unsignalled = self._unsignalled or bool(page.written)
                            return False
                        page += self._write_listed_series(series, library.id, None)
                elif item_kind is ItemKind.AUDIO:
                    page = self._write_with_parents(items, library.id)
                else:
                    page = self._write(self._own_sets(items, library.id), library.id, None)
                if page.written:
                    self._unsignalled = True
                start += size
                if start >= total:
                    break
        return True

    def _remove(self, refs: Sequence[ItemRef]) -> None:
        targets = []
        for ref in refs:
            known = self._mapping.get_item(ref)
            if known is not None:
                targets.append((ref, known[0]))
        if not targets:
            return
        cid = self._conn.id
        targets.sort(key=lambda t: removal_rank(t[1].kodi_type))
        # a series takes its seasons and episodes along: only its library is read for them
        shows = [ref.item_id for ref, kref in targets if kref.kodi_type == "tvshow"]
        mapped: Dict[str, KodiRef] = {}
        for lib in sorted(set(self._mapping.libraries_of(cid, shows).values())):
            mapped.update((item_id, kref) for item_id, (kref, _)
                          in self._mapping.items_of(cid, lib).items())
        gone: Set[str] = set()
        failures: List[Tuple[ItemRef, str]] = []
        extras: List[KodiRef] = []
        self._paths_first()
        with self._store.transaction() as tx:
            for ref, kref in targets:
                if kref.kodi_type == "set":
                    # our movies in it leave it; they stay in the library
                    children: Dict[str, KodiRef] = {}
                    members = tx.own_set_members(kref, cid)
                else:
                    children = _children(kref, mapped, gone)
                    members = list(children.values())
                try:
                    with tx.item(ref.item_id):
                        extra = tx.remove(kref, children=members, of=ref)
                except ItemError as error:
                    failures.append((ref, str(error)))
                    continue
                gone.add(ref.item_id)
                gone.update(children)
                extras.extend(extra)
            # an album whose last song went leaves too (Kodi cannot open it)
            left = self._take_out_left(tx, gone)
        notes = self._album_notes("", set(), left)
        gone.update(r.item_id for r in left)
        if gone:
            self._unsignalled = True
        for k in extras:
            known = self._mapping.ref_for_kodi(k.kodi_type, k.kodi_id)
            if known is not None and known.connection_id == cid:
                gone.add(known.item_id)
        if gone or failures:
            libraries = self._mapping.libraries_of(cid, [r.item_id for r, _ in failures])
            with self._mapping.batch():
                for item_id in sorted(gone):
                    self._mapping.drop_item(ItemRef(cid, item_id))
                self._write_notes(notes)
                for ref, error in failures:
                    LOG.warning("item %s not removed: %s", ref.item_id, error)
                    self._mapping.fail(ref, error, library_id=libraries.get(ref.item_id, ""),
                                       at=self._clock.now())

    # catch-up

    def catch_up(self, reason: str) -> Changes:
        """Bring the synced libraries level with the server after a time we did not listen
        (start, reconnect, wake, idle); return the changes held back by playback, for the
        event buffer.

        Only the service loop calls it, one run at a time (requests fold there).
        ConnectionLost, AuthRejected and StoreBusy pass through; the watermark stays where
        it was.
        A failed or stopped run stays in ``catch_up_pending`` for the service loop. A run
        fails also when one library failed (``catch_up_failed``): the others finished and
        moved their watermarks, that one is retried.
        """
        self._stopped = False        # this run covers whatever an earlier one left pending
        self._failed = False
        try:
            held, whole = self._catch_up_once(reason)
        except _Aborted:
            LOG.info("catch-up (%s) of %s stopped", reason, self._conn.id)
            self._stopped = True          # pending: the next start covers it
            return {}
        except BaseException:
            self._failed = True
            raise
        self._failed = not whole
        return held

    @property
    def catch_up_failed(self) -> bool:
        """The last run failed, in full or in one library."""
        return self._failed

    @property
    def catch_up_pending(self) -> bool:
        """The last run was stopped or failed: the service loop calls catch_up again once
        the connection is back."""
        return self._stopped or self._failed

    def _catch_up_once(self, reason: str) -> Tuple[Changes, bool]:
        """One run over the synced libraries; False when a library failed (it keeps its
        watermark, the others go on)."""
        synced = set(self._synced())
        if not synced:
            return {}, True
        cid = self._conn.id
        LOG.info("catch-up (%s) of %s", reason, cid)
        self._fresh_failures = set()
        self._run_failed = set()
        self._play_states_failed = False
        self._play_states_now = self._play_states_due(reason)
        if self._play_states_now:
            self._play_states_at = self._clock.now()
        every = self._server.libraries()
        library_ids = {lib.id for lib in every}
        libraries = [lib for lib in every
                     if lib.id in synced and lib.collection_type in _CATCH_UP_KINDS
                     and lib.collection_type in self._types]
        # the date of the first answer: whatever changes after it is in the next delta
        started = self._server.server_date() or self._clock.now()
        held: Changes = {}
        listed: Dict[str, str] = {}   # item id -> library, from the id lists of step 3
        whole = True
        for library in libraries:
            self._check_abort()     # the watermarks of the rest stay where they were
            watermark = self._mapping.watermark(cid, library.id)
            if watermark is None:
                LOG.info("library %s has no finished first sync", library.name)
                continue
            try:
                library_held, complete = self._catch_up_library(library, watermark, listed,
                                                                library_ids)
            except (ConnectionLost, AuthRejected, StoreBusy, _Aborted):
                raise
            except ServerRefused as error:
                LOG.warning("catch-up of library %s: %s", library.name, error)
                whole = False
                continue
            except Exception:
                LOG.exception("catch-up of library %s failed", library.name)
                whole = False
                continue
            if library_held or not complete:
                held.update(library_held)  # not done: the next run covers it again
                continue
            with self._mapping.batch():
                self._mapping.set_watermark(cid, library.id, started)
        self._retry_failures(listed, skip=self._fresh_failures)
        self._flush_signal()
        return held, whole and not self._play_states_failed

    def _catch_up_library(self, library: Library, watermark: datetime,
                          listed: Dict[str, str], library_ids: Set[str]
                          ) -> Tuple[Changes, bool]:
        """Steps 1 to 3 for one library: the changes held back, and False when a window
        of the delta was skipped (the watermark must stay)."""
        since = sync_plan.since(watermark)
        groups = _CATCH_UP_KINDS[library.collection_type]
        library_held: Changes = {}
        complete = True
        for kinds in groups:
            held_now, whole = self._delta(library, kinds, since)
            library_held.update(held_now)
            complete = complete and whole
        if self._play_states_now:
            self._play_states(library)
        for index, kinds in enumerate(groups):
            self._check_abort()
            library_held.update(self._reconcile(library, kinds, listed, library_ids,
                                                failures=index == 0))
        return library_held, complete

    def _delta(self, library: Library, kinds: Sequence[ItemKind],
               since: Optional[datetime]) -> Tuple[Changes, bool]:
        """Step 1: write what was saved on the server since ``since``. False: a window the
        server refused was skipped, so the watermark must stay."""
        held: Changes = {}
        start = 0
        total: Optional[int] = None
        whole = True
        while True:
            self._check_abort()
            items, total, size, skipped, unread = self._listed_page(library.id, kinds, start,
                                                                    total, since=since)
            if not size:
                return held, whole
            self._record_refused(unread, library.id)
            whole = whole and not skipped
            if gate.may_write_metadata(self._state()):
                own = self._own_sets(items, library.id)
                if self._write_with_parents(own, library.id).written:
                    self._unsignalled = True
            else:
                for item in items:
                    if item.id:
                        ref = ItemRef(self._conn.id, item.id)
                        held[ref] = Change(ref, ChangeKind.UPDATED)
            start += size
            if start >= total:
                return held, whole

    def _write_with_parents(self, items: List[ServerItem], library_id: str,
                            then: Optional[Callable[[], None]] = None, *,
                            tick: Optional[Callable[[str], None]] = None) -> SyncReport:
        """Write ``items`` with the series and seasons of their episodes, and the albums of
        their songs, that are neither mapped nor among them: one transaction."""
        cid = self._conn.id
        ids = {item.id for item in items}
        missing: List[str] = []
        for item in items:
            for parent in item.parent_ids:
                if (parent not in ids and parent not in missing
                        and parent not in self._run_failed
                        and self._mapping.get_item(ItemRef(cid, parent)) is None):
                    missing.append(parent)
        if missing:
            # a parent the server fails to give leaves its episodes to the writer's fallback
            fetched, unread = self._fetch_readable(library_id, missing)
            self._run_failed.update(unread)        # one try per run, not one per page
            items = items + fetched
        return self._write(items, library_id, then, tick=tick)

    def _play_states(self, library: Library) -> None:
        """Step 2: every play state of the library, through ``apply`` (gate, echoes, and
        only what differs from the mapping reaches Kodi). Jellyfin cannot list the play
        states changed since a time: minDateLastSavedForUser filters by the item's save
        date, so a play state changed while Kodi was off would never arrive. A page the
        server refuses is skipped and fails the run (a retry comes); the watermark is not
        held for it, it serves step 1 only.

        User data alone is never held; the playing item's is skipped as in apply.
        """
        kinds = _USER_DATA_KINDS[library.collection_type]
        start = 0
        total: Optional[int] = None
        while total is None or start < total:
            self._check_abort()
            try:
                states, size, total = self._server.play_states(library.id, kinds, start,
                                                               PLAY_STATE_PAGE)
            except ServerRefused as error:
                LOG.warning("play states of %s from %d: %s; skipped", library.name, start,
                            error)
                self._play_states_failed = True
                if total is None:
                    total = self._server.count(library.id, kinds)
                start += PLAY_STATE_PAGE
                continue
            if not size:
                return
            self.apply({ItemRef(self._conn.id, item_id): Change(
                ItemRef(self._conn.id, item_id), ChangeKind.USERDATA, state)
                for item_id, state in states.items()})
            start += size

    def _play_states_due(self, reason: str) -> bool:
        """The full play state listing runs at every catch-up but these: ``idle`` (the
        websocket was up and told every change) and ``socket down`` (every 2 min) more
        often than every PLAY_STATE_EVERY."""
        if reason == "idle":
            return False
        if reason == "socket down" and self._play_states_at is not None and (
                self._clock.now() - self._play_states_at < PLAY_STATE_EVERY):
            return False
        return True

    def _reconcile(self, library: Library, kinds: Sequence[ItemKind],
                   listed: Dict[str, str], library_ids: Set[str], *,
                   failures: bool = True) -> Changes:
        """Step 3, for one group of ``kinds``: when the counts differ, diff ids and etags;
        removals and writes go the way of live changes. Failed items are left to the retry.
        The ids listed go into ``listed`` (item id -> library), so the retry places them
        without listing again. ``failures``: this group counts the unmapped failed items
        (they have no kind)."""
        cid = self._conn.id
        types = {_KODI_TYPES[kind] for kind in kinds}
        local = {i: entry for i, entry in self._mapping.items_of(cid, library.id).items()
                 if entry[0].kodi_type in types}
        # items that keep failing are on the server but not here; they alone are no reason
        # to list the library
        expected = len(local) + (
            self._mapping.unmapped_failures(cid, library.id) if failures else 0)
        sets = tuple(kinds) == _SETS
        # collections this library lists that another synced library keeps (_own_sets), as
        # the last listing found them: they alone are no reason to list again
        shared_key = shared_sets_key(cid, library.id)
        if sets:
            expected += int(self._mapping.meta_get(shared_key) or 0)
        # albums left out for want of a song are on the server but not here; they alone
        # are no reason to list the library either
        albums = ItemKind.MUSIC_ALBUM in kinds
        empty = self._noted_empty(library.id) if albums else set()
        expected += len(empty - set(local))
        if self._server.count(library.id, kinds) == expected:
            return {}
        server = self._server.id_etags(library.id, kinds)
        if empty - set(server):     # gone from the server: no longer noted
            self._mapping.meta_set(empty_albums_key(cid, library.id),
                                   ",".join(sorted(empty & set(server))))
        if sets:
            own = set(server) - self._mapped_elsewhere(list(server), library.id)
            self._mapping.meta_set(shared_key, str(len(server) - len(own)))
            server = {i: etag for i, etag in server.items() if i in own}
        listed.update((item_id, library.id) for item_id in server)
        found = sync_plan.diff(server, {i: etag for i, (_, etag) in local.items()})
        removed = set(found.removed)
        if removed:
            # the listing is paged: an id that fell between two pages is still there,
            # unless it moved to another library
            fetched, unread = self._fetch_readable(library.id, sorted(removed))
            removed -= set(unread)  # not confirmed gone: kept, the next run checks again
            outside = self._outside(library.id, fetched, library_ids)
            if outside:
                # Ancestors names one library per item: one in two libraries must also be
                # missing from a second listing
                again = self._server.id_etags(library.id, kinds)
                listed.update((item_id, library.id) for item_id in again)
                outside -= set(again)
            removed -= {item.id for item in fetched} - outside
        failed = {ref.item_id for ref, _ in self._mapping.failures(cid)}
        changes: Changes = {}
        for item_id in sorted(removed):
            ref = ItemRef(cid, item_id)
            changes[ref] = Change(ref, ChangeKind.REMOVED)
        # a noted album comes along with its first song, not alone
        for item_id in sorted((found.added - failed - empty) | found.changed):
            ref = ItemRef(cid, item_id)
            changes[ref] = Change(ref, ChangeKind.UPDATED)
        if not changes:
            return {}
        LOG.info("library %s: %d on the server, %d here; %d to remove, %d to write",
                 library.name, len(server), len(local), len(removed),
                 len(changes) - len(removed))
        # R21: a collection is not checked for a move
        moved = (set() if tuple(kinds) == _SETS
                 else self._moved_here(library, kinds, sorted(found.added)))
        return self._apply(changes, {item_id: library.id for item_id in server}, moved=moved)

    def _moved_here(self, library: Library, kinds: Sequence[ItemKind],
                    ids: Sequence[str]) -> Set[str]:
        """Those ``ids`` listed in ``library`` that are mapped in another synced library
        which no longer lists them: they moved here. An item in both stays where it is."""
        synced = set(self._synced())
        elsewhere = {i: lib for i, lib in self._mapping.libraries_of(self._conn.id, ids).items()
                     if lib != library.id and lib in synced}
        moved: Set[str] = set()
        for other in sorted(set(elsewhere.values())):
            still = self._server.id_etags(other, kinds)
            moved.update(i for i, lib in elsewhere.items() if lib == other and i not in still)
        return moved

    def _outside(self, library_id: str, items: List[ServerItem],
                 library_ids: Set[str]) -> Set[str]:
        """Ids of ``items`` that moved from ``library_id`` to another of the connection's
        ``library_ids``: only when their ancestors name that other library and not this one.

        One ancestor lookup per movie or series, cached for this call; seasons and episodes
        follow their series. Kept: boxsets (R21), items whose ancestors name no library,
        and items whose lookup the server refused (checked again on the next run).
        """
        others = set(library_ids) - {library_id}
        ancestors: Dict[str, List[str]] = {}
        outside: Set[str] = set()
        for item in items:
            if item.kind in _OWN_ANCESTORS:
                top = item.id
            elif item.kind in _SERIES_ANCESTORS:
                top = item.series_id
            elif item.kind is ItemKind.AUDIO:
                top = item.album_id
            else:
                continue
            if not top:
                continue
            if top not in ancestors:
                try:
                    ancestors[top] = self._server.ancestor_ids(top)
                except ServerRefused as error:
                    LOG.warning("ancestors of %s not read, kept: %s", top, error)
                    ancestors[top] = []
            found = set(ancestors[top])
            if library_id not in found and found & others:
                outside.add(item.id)
        return outside

    def retry_failed(self) -> Tuple[int, int]:
        """Fetch every failed item again and write it (the caller checks the gate).
        Returns (written, still failing)."""
        before = {f.ref.item_id for f in self._mapping.failed_items(self._conn.id)}
        self._retry_failures({}, gated=False)
        left = {f.ref.item_id for f in self._mapping.failed_items(self._conn.id)}
        written = [i for i in before - left
                   if self._mapping.get_item(ItemRef(self._conn.id, i)) is not None]
        return len(written), len(left)

    def _retry_failures(self, listed: Dict[str, str], gated: bool = True,
                        skip: Optional[Set[str]] = None) -> None:
        """Fetch failed items again and write them; forget those the server no longer
        has in a synced library. ``listed`` places unmapped ones (item id -> library),
        else the library their failure recorded. Ids in ``skip`` just failed: left alone.
        ``gated`` (a catch-up): only items whose retry is due (FailedItem.retry_due)."""
        now = self._clock.now()
        failed = [f for f in self._mapping.failed_items(self._conn.id)
                  if f.ref.item_id not in (skip or ()) and (not gated or f.retry_due(now))]
        refs = [f.ref for f in failed]
        if not refs or (gated and not gate.may_write_metadata(self._state())):
            return
        # a library listed in this run that lacks the item proves its recorded one stale
        usable = set(self._synced()) - set(listed.values())
        hint = {f.ref.item_id: f.library_id for f in failed if f.library_id in usable}
        hint.update(listed)
        try:
            plan = self._resolve(refs, hint)
            self._update(plan)
        except ServerRefused as error:    # one item may fail the batch
            LOG.warning("retry of %d failed items: %s; one by one", len(refs), error)
            self._retry_one_by_one(failed, hint)
            return
        stale = [ref for ref in refs if ref.item_id not in plan.seen]
        if stale:
            with self._mapping.batch():
                for ref in stale:
                    self._mapping.clear_failure(ref)

    def _retry_one_by_one(self, failed: Sequence[FailedItem], hint: Dict[str, str]) -> None:
        """A server error for one item must not keep the others from their retry. The
        failing one counts a try; one the server no longer returns is forgotten."""
        for item in failed:
            self._check_abort()
            try:
                plan = self._resolve([item.ref], hint)
                self._update(plan)
            except ServerRefused as error:
                LOG.warning("item %s failed again: %s", item.ref.item_id, error)
                with self._mapping.batch():
                    self._mapping.fail(item.ref, str(error), name=item.name,
                                       library_id=item.library_id, at=self._clock.now())
                continue
            if item.ref.item_id not in plan.seen:
                with self._mapping.batch():
                    self._mapping.clear_failure(item.ref)

    # drift

    def repair_drift(self) -> Changes:
        """At service start and after Kodi's clean: make Kodi's rows and the mapping agree.

        Rows of ours (by their play URL or path prefix) that the mapping does not know are
        left from a crash between a Kodi commit and its mapping batch (R9): removed.
        Mapped items whose row is gone (Kodi's clean library) are dropped from the mapping
        and fetched again. Our albums without an album artist or without a song, and our
        songs without an artist, which Kodi cannot open (another add-on deleted an artist
        row we link, or 0.3.1 wrote an album before its songs), are written again into the
        same rows; an album still without a song then goes. Once per service start our
        movies written before v0.2.1 get their parent path. Returns the changes held back
        by playback.
        """
        if not self._hold_for_playback():
            return {}
        cid = self._conn.id
        # first, every run: a row 0.3.0 wrote is not ours by URL until it moved, and Kodi's
        # clean (this repair runs after it) deletes our path rows with content
        self._fix_paths()
        mapped = self._mapping.items_of(cid)
        known = {(kref.kodi_type, kref.kodi_id) for kref, _ in mapped.values()}
        # the reads take no write lock: Kodi's readers and its writer go on meanwhile
        with self._store.reading() as reader:
            strays = [kref for kref in reader.own_rows(cid)
                      if (kref.kodi_type, kref.kodi_id) not in known]
        strays.sort(key=lambda k: removal_rank(k.kodi_type))
        parents = 0
        removed = 0
        if strays or not self._parents_set:
            with self._store.transaction() as tx:
                for kref in strays:
                    try:
                        with tx.item("%s %d" % (kref.kodi_type, kref.kodi_id)):
                            if not tx.exists(kref):     # gone since it was read
                                continue
                            tx.remove(kref)
                    except ItemError as error:
                        LOG.warning("stray %s %d not removed: %s", kref.kodi_type,
                                    kref.kodi_id, error)
                        continue
                    removed += 1
                # a step of its own: a write that stays in this transaction
                parents = 0 if self._parents_set else tx.set_movie_parents(cid)
        # a type this instance does not sync (no music DB this start) keeps its mapping
        synced_types = {_KODI_TYPES[kind] for kind in _ALL_KINDS
                        if _library_type(kind) in self._types}
        # after the removals, so mapped rows they took along are fetched again too; a row
        # Kodi deletes after this read is found by the next repair. A row that plays another
        # item's URL (Kodi reused the id) is not this item's either (I4).
        # One statement per type, not one per item (every start, before the sockets).
        checked = {item_id: kref for item_id, (kref, _) in mapped.items()
                   if kref.kodi_type in synced_types}
        with self._store.reading() as reader:
            present = reader.existing(cid, checked)
            unlinked = reader.unlinked(cid, {i: k for i, k in checked.items() if i in present})
        gone = [ItemRef(cid, item_id) for item_id in sorted(checked) if item_id not in present]
        self._parents_set = True
        if parents:
            LOG.info("drift: %d movies of ours got a parent path", parents)
        if removed:
            LOG.info("drift: %d rows of ours without mapping removed", removed)
            self._unsignalled = True
        if unlinked:
            LOG.info("drift: %d albums and songs of ours Kodi cannot open, writing them again",
                     len(unlinked))
            self._rewrite(sorted(unlinked))
        if not gone:
            self._flush_signal()
            return {}
        LOG.info("drift: %d mapped items lost their row, fetching them again", len(gone))
        with self._mapping.batch():
            for ref in gone:
                self._mapping.drop_item(ref)
        return self.apply({ref: Change(ref, ChangeKind.UPDATED) for ref in gone})

    def _rewrite(self, item_ids: Sequence[str]) -> None:
        """Fetch mapped items again and write them into their rows whatever their etags
        say. One the server refuses or no longer has stays as it is: the next repair, or a
        catch-up, comes back to it."""
        cid = self._conn.id
        libraries = self._mapping.libraries_of(cid, item_ids)
        by_library: Dict[str, List[str]] = {}
        for item_id in item_ids:
            if item_id in libraries:
                by_library.setdefault(libraries[item_id], []).append(item_id)
        for library_id, ids in sorted(by_library.items()):
            items, unread = self._fetch_readable(library_id, ids)
            for item_id, error in sorted(unread.items()):
                LOG.warning("drift: %s not read again: %s", item_id, error)
            if self._write(items, library_id, None, force=True).written:
                self._unsignalled = True

    def _fix_paths(self) -> None:
        """Move the connection's 0.3.0 play URLs to their kind folder and its series rows and
        library tops under show/, and write back the path rows with content Kodi's clean
        deleted. A write transaction only when there is something to write; StoreBusy goes
        to the caller, the next run tries again."""
        cid = self._conn.id
        with self._store.reading() as reader:
            due = reader.paths_due(cid)
        moved = shows = restored = 0
        if due:
            with self._store.transaction() as tx:
                moved = tx.move_play_urls(cid)
                shows = tx.move_show_paths(cid)
                restored = tx.restore_content_paths(cid)
        self._paths_checked = True
        if moved:
            LOG.info("drift: %d files of ours moved to their kind folder", moved)
        if shows:
            LOG.info("drift: %d show paths of ours moved under show/", shows)
        if restored:
            LOG.info("drift: %d path rows of ours restored", restored)
        if moved or shows or restored:
            self._unsignalled = True

    def _paths_first(self) -> None:
        """Before the first write of this start: a 0.3.0 row a write meets before the
        start's repair ran (its DB was busy) would get a second row next to it."""
        if not self._paths_checked:
            self._fix_paths()

    # item writes

    def refresh(self, ref: ItemRef) -> bool:
        """Fetch one item again and write it whatever its etag says (the caller checks the
        gate): the context menu's "refresh metadata". A series comes with its seasons and
        episodes. False when the item is not mapped or the server no longer has it."""
        library_id = self._mapping.libraries_of(self._conn.id, [ref.item_id]).get(ref.item_id)
        if library_id is None:
            return False
        items = self._fetch(library_id, [ref.item_id])
        if not items:
            return False
        if items[0].kind is ItemKind.SERIES:
            report = self._write_series(items[0], library_id, None, force=True)
        else:
            report = self._write(items, library_id, None, force=True)
        if report.written:
            self._unsignalled = True
        self._flush_signal()
        return True

    def _write(self, items: List[ServerItem], library_id: str,
               then: Optional[Callable[[], None]], *, force: bool = False,
               relocate: Optional[Set[str]] = None,
               tick: Optional[Callable[[str], None]] = None) -> SyncReport:
        """Write ``items`` in one transaction, each item isolated; skip unchanged etags.

        Network reads (boxset members) happen before the transaction opens; mapping writes
        go into one mapping batch after it commits (R9). ``then`` runs inside that batch (a
        page's progress). ``tick`` runs with the item id after each item of the
        transaction, written or failed. ``force`` skips the etag check; so does an id in ``relocate``
        (moved to ``library_id``). An album the transaction leaves without a song is taken
        out again before it commits (_take_out_empty)."""
        artists = [i for i in items if i.kind is ItemKind.MUSIC_ARTIST]
        if artists and len(artists) < len(items):
            # an artist row is held by its item's mapping row (M2), written only after the
            # commit (R9): artists go first, so an album or song of the same flush that
            # lets go of that row does not delete it
            rest = [i for i in items if i.kind is not ItemKind.MUSIC_ARTIST]
            return (self._write(artists, library_id, None, force=force, relocate=relocate,
                               tick=tick)
                    + self._write(rest, library_id, then, force=force, relocate=relocate,
                               tick=tick))
        cid = self._conn.id
        failures: List[Tuple[ItemRef, str, str]] = []     # ref, error, name
        failed = 0
        names = {i.id: i.name for i in items if i.id}
        todo: List[Tuple[MediaItem, Optional[KodiRef]]] = []
        unchanged: List[ItemRef] = []       # delivered, nothing to write
        for server_item in items:
            item = server_item.item
            if item is None:                # one odd item never fails the batch
                failed += 1
                if server_item.id:
                    failures.append((ItemRef(cid, server_item.id), server_item.error,
                                     server_item.name))
                else:
                    LOG.warning("item without id skipped: %s", server_item.error)
                continue
            if item.library_id != library_id:   # fetched by id: placed by the caller
                item = replace(item, library_id=library_id)
            known = self._mapping.get_item(item.ref)
            if (not force and known is not None and item.etag and known[1] == item.etag
                    and item.ref.item_id not in (relocate or ())):
                unchanged.append(item.ref)
                continue
            todo.append((item, known[0] if known else None))
        todo = self._keep_queued(todo)
        todo.sort(key=lambda entry: _RANK[entry[0].kind])
        members: Dict[str, List[str]] = {}
        for entry in list(todo):
            item = entry[0]
            if item.kind is not ItemKind.BOXSET:
                continue
            try:
                members[item.ref.item_id] = self._member_ids(library_id, item.ref.item_id)
            except ServerRefused as error:   # the server refuses this collection's movies
                failed += 1
                failures.append((item.ref, str(error), names.get(item.ref.item_id, item.title)))
                self._fresh_failures.add(item.ref.item_id)
                todo.remove(entry)

        written: List[Tuple[MediaItem, KodiRef]] = []
        emptied: List[ItemRef] = []
        if todo:
            self._paths_first()
            local: Dict[str, KodiRef] = {}
            with self._store.transaction() as tx:
                for item, existing in todo:
                    parent = self._parent(item, local)
                    set_members = self._krefs(members.get(item.ref.item_id, ()), local)
                    try:
                        with tx.item(item.ref.item_id):
                            kref = tx.upsert(item, existing, parent, members=set_members)
                    except ItemError as error:
                        failed += 1
                        failures.append((item.ref, str(error),
                                         names.get(item.ref.item_id, item.title)))
                        if tick is not None:
                            tick(item.ref.item_id)
                        continue
                    local[item.ref.item_id] = kref
                    written.append((item, kref))
                    if tick is not None:
                        tick(item.ref.item_id)
                before = len(failures)
                written, emptied = self._take_out_empty(tx, written, failures)
                failed += len(failures) - before

        retried = ({ref.item_id for ref, _ in self._mapping.failures(cid)}
                   if written or unchanged or emptied else set())
        # a failure the server now delivers unchanged is no longer failing
        cleared = [ref for ref in unchanged if ref.item_id in retried]
        kept_albums = {item.ref.item_id for item, _ in written
                       if item.kind is ItemKind.MUSIC_ALBUM}
        notes = self._album_notes(library_id, kept_albums, emptied)
        # an album that was here before goes from Kodi and the mapping
        dropped = [ref for ref in emptied if self._mapping.get_item(ref) is not None]
        if dropped:
            self._unsignalled = True
        if not (written or failures or then or cleared or dropped or notes):
            return SyncReport(0, failed, 0)
        with self._mapping.batch():
            for ref in dropped:
                self._mapping.drop_item(ref)
            self._write_notes(notes)
            for ref in cleared:
                self._mapping.clear_failure(ref)
            for ref in emptied:         # noted instead: not retried
                if ref.item_id in retried:
                    self._mapping.clear_failure(ref)
            for item, kref in written:
                self._mapping.put_item(item.ref, library_id, kref, item.etag, item.user_data,
                                       kodi_db=kodi_db_of(kref.kodi_type),
                                       runtime_seconds=item.runtime_seconds)
                if item.ref.item_id in retried:
                    self._mapping.clear_failure(item.ref)
            for ref, error, name in failures:
                LOG.warning("item %s failed: %s", ref.item_id, error)
                self._run_failed.add(ref.item_id)
                self._mapping.fail(ref, error, name=name, library_id=library_id,
                                   at=self._clock.now())
            if then is not None:
                then()
        if written and self._images is not None:
            self._art_pending.extend(item for item, _ in written)
        return SyncReport(len(written), failed, 0)

    def _precache(self) -> None:
        """The art of what was written since the last signal into Kodi's cache, after Kodi
        heard of it; stops for an abort, IPC work or a video (spec 2026-12-19-art-precache)."""
        items, self._art_pending = self._art_pending, []
        if not items or self._images is None or not self._preload():
            return
        report = precache(items, self._images, self._precache_stops, self._clock.monotonic)
        if report.images:
            LOG.info("%s", report.line())

    def _precache_stops(self) -> bool:
        # IPC work waiting stops the images in every path, also where the sync itself does
        # not give way to it (drift repair, a page burst, refresh): they are cached when drawn
        return (self._aborted() or getattr(self._clock, "interrupt", False)
                or not gate.may_write_metadata(self._state()))

    def _take_out_empty(self, tx: LibraryTxn, written: List[Tuple[MediaItem, KodiRef]],
                        failures: List[Tuple[ItemRef, str, str]]
                        ) -> Tuple[List[Tuple[MediaItem, KodiRef]], List[ItemRef]]:
        """Kodi cannot open an album without a song (its GetAlbum fails and the info
        dialog waits for ever). Before the commit, these albums are removed again:
        - one written in this transaction that ends it without a song, because its songs
          are not written yet or all failed; when that removal fails, the album is a
          failure (appended to ``failures``), so its retry takes it out;
        - a mapped one whose last song this transaction moved to another album or
          removed (_take_out_left).
        Returns the written items left and the refs of the albums taken out."""
        kept: List[Tuple[MediaItem, KodiRef]] = []
        emptied: List[ItemRef] = []
        for item, kref in written:
            if item.kind is ItemKind.MUSIC_ALBUM:
                try:
                    with tx.item(item.ref.item_id):
                        if tx.empty_album(kref):
                            tx.remove(kref)
                            LOG.info("album %s has no song in Kodi yet, left out",
                                     item.ref.item_id)
                            emptied.append(item.ref)
                            continue
                except ItemError as error:
                    failures.append((item.ref, "without songs, not taken out: %s" % error,
                                     item.title))
                    continue
            kept.append((item, kref))
        emptied += self._take_out_left(tx, {r.item_id for r in emptied})
        return kept, emptied

    def _take_out_left(self, tx: LibraryTxn, done: Set[str]) -> List[ItemRef]:
        """The mapped albums of this connection a song of this transaction left without a
        song, removed again; one whose removal fails stays (the drift repair finds it)."""
        out: List[ItemRef] = []
        for kref in tx.left_albums():
            ref = self._mapping.ref_for_kodi("album", kref.kodi_id)
            if ref is None or ref.connection_id != self._conn.id or ref.item_id in done:
                continue
            try:
                with tx.item(ref.item_id):
                    if not tx.empty_album(kref):
                        continue
                    tx.remove(kref)
            except ItemError as error:
                LOG.warning("album %s left without songs, not taken out: %s",
                            ref.item_id, error)
                continue
            LOG.info("album %s lost its last song, left out", ref.item_id)
            out.append(ref)
        return out

    def _album_notes(self, library_id: str, kept: Set[str],
                     emptied: Sequence[ItemRef]) -> Dict[str, Set[str]]:
        """The noted albums (empty_albums_key) to store, per library whose set changes:
        albums written and kept leave ``library_id``'s, those taken out join their mapped
        library's (``library_id`` when not mapped)."""
        if not kept and not emptied:
            return {}
        libraries = self._mapping.libraries_of(self._conn.id, [r.item_id for r in emptied])
        changes: Dict[str, Tuple[Set[str], Set[str]]] = (
            {library_id: (set(kept), set())} if kept else {})
        for ref in emptied:
            lib = libraries.get(ref.item_id, library_id)
            changes.setdefault(lib, (set(), set()))[1].add(ref.item_id)
        notes: Dict[str, Set[str]] = {}
        for lib, (leave, join) in changes.items():
            noted = self._noted_empty(lib)
            now = (noted - leave) | join
            if now != noted:
                notes[lib] = now
        return notes

    def _write_notes(self, notes: Dict[str, Set[str]]) -> None:
        """_album_notes inside a mapping batch the caller holds."""
        for lib, ids in sorted(notes.items()):
            self._mapping.meta_set(empty_albums_key(self._conn.id, lib), ",".join(sorted(ids)))

    def _noted_empty(self, library_id: str) -> Set[str]:
        """The albums of ``library_id`` left out for want of a song (empty_albums_key)."""
        value = self._mapping.meta_get(empty_albums_key(self._conn.id, library_id)) or ""
        return {i for i in value.split(",") if i}

    def _member_ids(self, library_id: str, set_id: str) -> List[str]:
        ids: List[str] = []
        start = 0
        while True:
            items, total = self._server.items(library_id, [ItemKind.MOVIE], start, PAGE_SIZE,
                                              parent_id=set_id)
            ids.extend(i.id for i in items if i.id)
            start += len(items)
            if not items or start >= total:
                return ids

    def _kref(self, item_id: Optional[str], local: Dict[str, KodiRef]) -> Optional[KodiRef]:
        if not item_id:
            return None
        if item_id in local:
            return local[item_id]
        known = self._mapping.get_item(ItemRef(self._conn.id, item_id))
        return known[0] if known else None

    def _krefs(self, item_ids: Sequence[str], local: Dict[str, KodiRef]) -> List[KodiRef]:
        found = (self._kref(i, local) for i in item_ids)
        return [k for k in found if k is not None]

    def _parent(self, item: MediaItem, local: Dict[str, KodiRef]) -> Optional[KodiRef]:
        if item.kind is ItemKind.SEASON:
            return self._kref(item.series_id, local)
        if item.kind is ItemKind.EPISODE:
            # without a mapped season the writer files the episode by its season number
            return self._kref(item.season_id, local) or self._kref(item.series_id, local)
        if item.kind is ItemKind.AUDIO:
            # without a mapped album the writer refuses a song that names one
            return self._kref(item.album_id, local)
        return None


def _library_type(kind: ItemKind) -> str:
    """The library type whose catch-up compares ``kind``."""
    return next(t for t, groups in _CATCH_UP_KINDS.items()
                if any(kind in group for group in groups))


def _top_kinds(collection_type: str) -> Tuple[ItemKind, ...]:
    """What a library of ``collection_type`` is asked for to place a new top item."""
    return _LISTED_KINDS.get(collection_type, (ItemKind.MOVIE, ItemKind.SERIES))


def _same_play_state(a: UserData, b: Optional[UserData]) -> bool:
    """The part of user data the mapping keeps (played, play count, position)."""
    return b is not None and (a.played, a.play_count, a.position_seconds) == (
        b.played, b.play_count, b.position_seconds)


def _children(kref: KodiRef, mapped: Dict[str, KodiRef], gone: Set[str]) -> Dict[str, KodiRef]:
    """Mapped rows to remove along with ``kref``: a series' seasons and episodes (they share
    its path, R10)."""
    if kref.kodi_type == "tvshow" and kref.path_id is not None:
        kinds = ("season", "episode")
        return {i: k for i, k in mapped.items() if i not in gone and k.kodi_type in kinds
                and k.path_id == kref.path_id}
    return {}


class _Libraries:
    """Which synced library an item belongs to: from the mapping, else from the server.

    The mapping is asked only for the ids at hand (``look_up``), never read whole.
    Jellyfin drops the parent next to ``ids`` (R2), so a new item's library is found in the
    id lists of the synced libraries, fetched once per flush and only when needed.
    """

    def __init__(self, server: MediaServer, mapping: MappingStore, cid: str,
                 synced: Sequence[str], hint: Optional[Dict[str, str]] = None, *,
                 moved: Optional[Set[str]] = None,
                 types: Optional[Collection[str]] = None) -> None:
        self._server = server
        self._mapping = mapping
        self._cid = cid
        self._synced = synced
        self._lib_of: Dict[str, str] = {}   # mapped item id -> its synced library
        self._looked: Set[str] = set()
        self._hint = hint or {}   # item id -> library, known already (a catch-up's id list)
        self._moved = moved or set()    # mapped ids the hint places all the same
        self.relocated: Set[str] = set()    # moved ids placed away from their mapped library
        self._listed: Dict[Tuple[ItemKind, ...], Dict[str, str]] = {}   # kinds -> id -> lib
        self._types: Optional[Dict[str, str]] = None   # library id -> its type, read once
        # the library types synced; None: all of them (no type to read)
        self._only = (None if types is None or set(SYNCED_TYPES) <= set(types)
                      else frozenset(types))

    def look_up(self, item_ids: Iterable[Optional[str]]) -> None:
        """Read from the mapping the libraries of those ``item_ids`` not read yet."""
        new = [i for i in dict.fromkeys(item_ids) if i and i not in self._looked]
        if not new:
            return
        self._looked.update(new)
        synced = set(self._synced)
        found = self._mapping.libraries_of(self._cid, new)
        self._lib_of.update((i, lib) for i, lib in found.items()
                            if lib in synced and self._usable(lib))

    def mapped(self, item_id: Optional[str]) -> Optional[str]:
        """The synced library ``item_id`` is mapped in, if any."""
        if not item_id:
            return None
        self.look_up([item_id])
        return self._lib_of.get(item_id)

    def _type_of(self) -> Dict[str, str]:
        if self._types is None:
            self._types = {lib.id: lib.collection_type for lib in self._server.libraries()}
        return self._types

    def _usable(self, lib: Optional[str]) -> bool:
        """``lib`` is of a library type synced here."""
        return self._only is None or self._type_of().get(lib or "") in self._only

    def of(self, item: ServerItem) -> Optional[str]:
        lib = self._of(item)
        return lib if lib is not None and self._usable(lib) else None

    def _of(self, item: ServerItem) -> Optional[str]:
        item_id = item.id
        if item_id in self._moved and item_id in self._hint:
            if self._hint[item_id] != self.mapped(item_id):
                self.relocated.add(item_id)
            return self._hint[item_id]
        lib = self.mapped(item_id)
        if lib is not None:
            return lib
        key = item_id
        if item.kind in _SERIES_ANCESTORS or item.kind is ItemKind.AUDIO:
            # an episode goes by its series, a song by its album
            key = item.album_id if item.kind is ItemKind.AUDIO else item.series_id
            lib = self.mapped(key)
            if lib is not None:
                return lib
            if item_id in self._hint:   # a failure recorded with its library
                return self._hint[item_id]
        if not key:
            return None
        if key in self._hint:
            return self._hint[key]
        kinds = _SETS if item.kind is ItemKind.BOXSET else _TOP_KINDS
        if kinds not in self._listed:
            # a collection in two synced libraries goes to the first that lists it
            found: Dict[str, str] = {}
            for lib, lib_kinds in self._listing(kinds):
                for listed in self._server.id_etags(lib, lib_kinds):
                    found.setdefault(listed, lib)
            self._listed[kinds] = found
        return self._listed[kinds].get(key)

    def _listing(self, kinds: Tuple[ItemKind, ...]
                 ) -> List[Tuple[str, Tuple[ItemKind, ...]]]:
        """The synced libraries to list for ``kinds``, each with the kinds to ask it for:
        collections only where a first sync and a catch-up list them too (movies
        libraries); music videos only in a music videos library, which is asked for
        nothing else."""
        types = self._type_of()
        synced = [lib for lib in self._synced if self._usable(lib)]
        if kinds == _SETS:
            return [(lib, _SETS) for lib in synced
                    if _SETS in _CATCH_UP_KINDS.get(types.get(lib, ""), ())]
        return [(lib, _top_kinds(types.get(lib, ""))) for lib in synced]

    def is_mapped(self, item_id: Optional[str]) -> bool:
        return self.mapped(item_id) is not None


class _Plan:
    """Updated items of one flush, by synced library."""

    def __init__(self, synced: Sequence[str], libraries: "_Libraries") -> None:
        self.synced = synced
        self._libraries = libraries
        self.mapped: Dict[str, List[str]] = {}    # library -> mapped item ids
        self.items: Dict[str, List[ServerItem]] = {}  # library -> fetched items to write
        self._seen: Set[str] = set()

    @property
    def count(self) -> int:
        """Mapped refs plus new items found in a synced library (before parents)."""
        return (sum(len(ids) for ids in self.mapped.values())
                + sum(len(items) for items in self.items.values()))

    def libraries(self) -> Set[str]:
        return set(self.mapped) | set(self.items)

    @property
    def relocated(self) -> Set[str]:
        """Mapped ids placed in another library than their mapped one (moved)."""
        return set(self._libraries.relocated)

    @property
    def seen(self) -> Set[str]:
        """Ids of the fetched items placed in a synced library."""
        return set(self._seen)

    def add(self, items: List[ServerItem]) -> None:
        self._libraries.look_up(i for item in items for i in (item.id, item.series_id))
        for item in items:
            if not item.id or item.id in self._seen:
                continue
            lib = self._libraries.of(item)
            if lib is None:
                LOG.debug("item %s is in no synced library", item.id)
                continue
            self._seen.add(item.id)
            self.items.setdefault(lib, []).append(item)

    def missing_parents(self) -> List[str]:
        """Series and seasons of fetched episodes and seasons that are neither mapped nor
        fetched: they are written in the same transaction, before their children."""
        missing: List[str] = []
        self._libraries.look_up(parent for items in self.items.values() for item in items
                                for parent in item.parent_ids)
        for items in self.items.values():
            for item in items:
                for parent in item.parent_ids:
                    known = (self._libraries.is_mapped(parent) or parent in self._seen
                             or parent in missing)
                    if not known:
                        missing.append(parent)
        return missing


class _Run:
    """State of one library's first sync that must survive an interrupted run.

    The start moment becomes the watermark: a resumed run keeps the first run's moment, so
    the next delta also covers what changed on pages written before the interruption.
    """

    def __init__(self, mapping: MappingStore, cid: str, lib: str) -> None:
        self._mapping = mapping
        self._key = first_sync_key(cid, lib)
        self.started: Optional[datetime] = None
        # set by an earlier run that did not finish, even one that stopped in page 0;
        # older versions stored "<moment>|<fresh>"
        saved = (mapping.meta_get(self._key) or "").split("|")[0]
        if saved:
            self.started = dates.parse(saved)

    def note_start(self, moment: datetime) -> None:
        if self.started is None:
            self.started = moment
            utc = moment.astimezone(timezone.utc)
            self._mapping.meta_set(self._key, utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ"))

    def finish(self) -> None:
        self._mapping.meta_set(self._key, "")
