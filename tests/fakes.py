"""Hand-written fakes shared by tests."""
from __future__ import annotations

import copy
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Sequence, Set, Tuple

from jellybear.adapters.jellyfin import dto
from jellybear.adapters.jellyfin.artwork import ArtUrls
from jellybear.adapters.mapping.store import SqliteMappingStore
from jellybear.domain import dates
from jellybear.domain.errors import ItemError, NotOurRow, ServerRefused
from jellybear.domain.jellyfin_kodi import JfkMissing, JfkUnreadable
from jellybear.domain.model import ItemKind, ItemRef, KodiRef, Library, ServerItem, UserData
from jellybear.domain.deleting import Target
from jellybear.domain.playlists import Playlist
from jellybear.ports.library_store import StoreBusy


class FakeClock:
    """Time moves only through wait() and advance()."""

    def __init__(self) -> None:
        self._mono = 1000.0
        self._now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.abort = False
        self.waits = []

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._mono

    def advance(self, seconds: float) -> None:
        self._mono += seconds
        self._now += timedelta(seconds=seconds)

    def wait(self, seconds: float) -> bool:
        if seconds > 0:             # wait(0) only asks whether Kodi aborts
            self.waits.append(seconds)
        if not self.abort:
            self.advance(seconds)
        return self.abort


SERVER_DATE = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)

_KODI_TYPES = {ItemKind.MOVIE: "movie", ItemKind.SERIES: "tvshow", ItemKind.SEASON: "season",
               ItemKind.EPISODE: "episode", ItemKind.BOXSET: "set",
               ItemKind.MUSIC_VIDEO: "musicvideo",
               ItemKind.MUSIC_ARTIST: "artist", ItemKind.MUSIC_ALBUM: "album",
               ItemKind.AUDIO: "song"}


def raw_item(item_id: str, kind: str = "Movie", created: str = "2026-01-01T00:00:00Z",
             etag: str = "e1", **extra) -> dict:
    raw = {"Id": item_id, "Type": kind, "Name": "Title " + item_id, "Etag": etag,
           "DateCreated": created, "RunTimeTicks": 60 * 10 ** 7}
    raw.update(extra)
    return raw


def write_items(sync, items, library_id):
    """Write server items through the sync service's page writer (the one place tests
    reach for it)."""
    return sync._write(items, library_id, None)


def server_items(raws: Sequence[dict], connection_id: str = "c1", library_id: str = "",
                 server_url: str = "http://jf:8096") -> List[ServerItem]:
    """Raw Jellyfin items as the adapter hands them to the sync."""
    art = ArtUrls(server_url, 1080)
    return [dto.to_server_item(r, connection_id, library_id, art) for r in raws]


def http_error(status: int) -> ServerRefused:
    return ServerRefused(status, "%d error" % status)


class FakeMediaServer:
    """Jellyfin in memory. ``fail`` maps a call number (1-based) to an exception. It keeps
    raw items and answers as the adapter does, with items of ``connection_id``."""

    def __init__(self, date: Optional[datetime] = SERVER_DATE, connection_id: str = "c1",
                 server_url: str = "http://jf:8096") -> None:
        self.connection_id = connection_id
        self.server_url = server_url
        self.raws: Dict[str, List[dict]] = {}       # library id -> items of every kind
        self.children: Dict[str, List[dict]] = {}   # boxset id -> member movies
        self.show_seasons: Dict[str, List[dict]] = {}
        self.show_episodes: Dict[str, List[dict]] = {}
        self.calls: List[tuple] = []
        self.queries: List[dict] = []                # items() filters, one per call
        self.fail: Dict[int, Exception] = {}
        self.fail_on: Dict[str, Exception] = {}     # first call of that name raises
        self.date = date
        self.libs: List[Library] = []
        self.user_datas: Dict[str, dict] = {}       # item id -> raw UserData
        self.segment_raws: Dict[str, List[dict]] = {}   # item id -> MediaSegments Items
        self.favorites: Set[str] = set()
        self.refreshed: List[str] = []
        # item id -> ids, nearest first; missing: the first library that lists it. Like
        # Jellyfin it names one library only, also for an item in two libraries.
        self.ancestors: Dict[str, List[str]] = {}
        self.ancestor_errors: Dict[str, Exception] = {}   # item id -> raised by ancestor_ids
        self.id_errors: Dict[str, Exception] = {}   # item id -> raised by items(ids=…) with it
        # start index -> raised by every listed page (items under a library) from there
        self.page_errors: Dict[int, Exception] = {}
        # start index -> raised by the play state pages only
        self.user_page_errors: Dict[int, Exception] = {}
        self.series_errors: Dict[str, Exception] = {}   # series id -> raised by its episodes
        self.member_errors: Dict[str, Exception] = {}   # boxset id -> raised by its members
        self.refuse_refresh = False                  # a non-admin: refresh answers 403
        # playlist id -> (name, media type, item ids); ``locked``: another user's, 403
        self.lists: Dict[str, Tuple[str, str, List[str]]] = {}
        self.locked: Set[str] = set()
        self.kids: Dict[str, List[str]] = {}         # folder id -> child ids, server order
        # item id -> (title, can delete, count); missing: "Title", not deletable, 0
        self.targets: Dict[str, Tuple[str, bool, int]] = {}
        self.below: Dict[str, List[str]] = {}        # folder id -> every id below it
        self.deleted: List[str] = []

    def _call(self, *call) -> None:
        self.calls.append(call)
        error = self.fail.pop(len(self.calls), None) or self.fail_on.pop(call[0], None)
        if error is not None:
            raise error

    def items(self, library_id: str, kinds: Sequence[ItemKind], start: int, limit: int,
              since: Optional[datetime] = None,
              ids: Optional[Sequence[str]] = None,
              parent_id: Optional[str] = None) -> Tuple[List[ServerItem], int]:
        self._call("items", library_id, tuple(k.value for k in kinds), start, limit, parent_id)
        self.queries.append({"library": library_id, "kinds": tuple(k.value for k in kinds),
                             "since": since,
                             "ids": tuple(ids) if ids is not None else None})
        if ids is not None:
            for item_id in ids:
                if item_id in self.id_errors:
                    raise self.id_errors[item_id]
        elif parent_id:
            if parent_id in self.member_errors:
                raise self.member_errors[parent_id]
        elif start in self.page_errors:
            raise self.page_errors[start]
        raws, total = self._listing(library_id, kinds, start, limit, since, ids, parent_id)
        return self._items(raws, library_id), total

    def _items(self, raws: Sequence[dict], library_id: str = "") -> List[ServerItem]:
        return server_items(raws, self.connection_id, library_id, self.server_url)

    def _listing(self, library_id, kinds, start, limit, since, ids, parent_id):
        if ids is not None:
            # R2: with ids Jellyfin drops the parent, so the library does not filter
            seen = {}
            for raws in self.raws.values():
                for r in raws:
                    seen.setdefault(r["Id"], r)
            pool = list(seen.values())
        elif parent_id:
            pool = self.children.get(parent_id, [])
        else:
            pool = self.raws.get(library_id, [])
        wanted = _listed_kinds(kinds) if ids is None and not parent_id else {
            k.value for k in kinds}
        found = [r for r in pool if r["Type"] in wanted and (ids is None or r["Id"] in ids)
                 and _saved_since(r, "DateLastSaved", since)]
        found.sort(key=lambda r: (r.get("DateCreated", ""), r.get("Name", "")), reverse=True)
        return [copy.deepcopy(r) for r in found[start:start + limit]], len(found)

    def page_ids(self, library_id: str, kinds: Sequence[ItemKind], start: int, limit: int,
                 since: Optional[datetime] = None) -> Tuple[List[str], int]:
        self._call("page_ids", library_id, tuple(k.value for k in kinds), start, limit)
        raws, total = self._listing(library_id, kinds, start, limit, since, None, None)
        return [r["Id"] for r in raws], total

    def play_states(self, library_id: str, kinds: Sequence[ItemKind], start: int,
                    limit: int) -> Tuple[Dict[str, UserData], int, int]:
        self._call("play_states", library_id, tuple(k.value for k in kinds), start, limit)
        if start in self.user_page_errors:
            raise self.user_page_errors[start]
        everything, total = self._listing(library_id, kinds, 0, 10 ** 9, None, None, None)
        raws = everything[::-1][start:start + limit]       # oldest first
        # Jellyfin answers every item with its user data (unplayed when it has none)
        return dto.to_play_states([dict(r, UserData=r.get("UserData") or {})
                                   for r in raws]), len(raws), total

    def count(self, library_id: str, kinds: Sequence[ItemKind]) -> int:
        self._call("count", library_id, tuple(k.value for k in kinds))
        wanted = _listed_kinds(kinds)
        return len([r for r in self.raws.get(library_id, []) if r["Type"] in wanted])

    def id_etags(self, library_id: str, kinds: Sequence[ItemKind]) -> Dict[str, str]:
        self._call("id_etags", library_id, tuple(k.value for k in kinds))
        wanted = _listed_kinds(kinds)
        return {r["Id"]: r.get("Etag", "") for r in self.raws.get(library_id, [])
                if r["Type"] in wanted}

    def libraries(self) -> List[Library]:
        self._call("libraries")
        return list(self.libs)

    def seasons(self, series_id: str) -> List[ServerItem]:
        self._call("seasons", series_id)
        return self._items(self.show_seasons.get(series_id, []))

    def episodes(self, series_id: str) -> List[ServerItem]:
        self._call("episodes", series_id)
        if series_id in self.series_errors:
            raise self.series_errors[series_id]
        return self._items(self.show_episodes.get(series_id, []))

    def server_date(self) -> Optional[datetime]:
        return self.date

    def report_start(self, body: dict) -> None:
        self._call("report_start", body)

    def report_progress(self, body: dict) -> None:
        self._call("report_progress", body)

    def report_stop(self, body: dict) -> None:
        self._call("report_stop", body)

    def user_data(self, item_id: str):
        self._call("user_data", item_id)
        return dto.to_user_data(self.user_datas.get(item_id, {}))

    def menu_state(self, item_id: str):
        self._call("menu_state", item_id)
        return (dto.to_user_data(self.user_datas.get(item_id, {})),
                self.targets.get(item_id, ("Title", False, 0))[1])

    def set_user_data(self, item_id: str, position_ticks: int,
                      played: Optional[bool] = None) -> None:
        self._call("set_user_data", item_id, position_ticks, played)

    def unmark_played(self, item_id: str) -> None:
        self._call("unmark_played", item_id)

    def set_favorite(self, item_id: str, favorite: bool) -> None:
        self._call("set_favorite", item_id, favorite)
        (self.favorites.add if favorite else self.favorites.discard)(item_id)

    def playlists(self) -> List[Playlist]:
        self._call("playlists")
        return [Playlist(i, n, m) for i, (n, m, _) in self.lists.items()]

    def playlist_item_ids(self, playlist_id: str) -> List[str]:
        self._call("playlist_item_ids", playlist_id)
        if playlist_id in self.locked:
            raise http_error(403)
        return list(self.lists[playlist_id][2])

    def create_playlist(self, name: str, media_type: str) -> str:
        self._call("create_playlist", name, media_type)
        new = "pl%d" % (len(self.lists) + 1)
        self.lists[new] = (name, media_type, [])
        return new

    def remove_from_playlist(self, playlist_id: str, item_ids: Sequence[str]) -> None:
        self._call("remove_from_playlist", playlist_id, tuple(item_ids))
        ids = self.lists[playlist_id][2]
        ids[:] = [i for i in ids if i not in item_ids]

    def add_to_playlist(self, playlist_id: str, item_ids: Sequence[str]) -> None:
        self._call("add_to_playlist", playlist_id, tuple(item_ids))
        if playlist_id in self.locked:
            raise http_error(403)
        self.lists[playlist_id][2].extend(item_ids)

    def child_ids(self, folder_id: str) -> List[str]:
        self._call("child_ids", folder_id)
        return list(self.kids.get(folder_id, []))

    def delete_target(self, item_id: str) -> Target:
        self._call("delete_target", item_id)
        return Target(*self.targets.get(item_id, ("Title", False, 0)))

    def descendant_ids(self, item_id: str) -> List[str]:
        self._call("descendant_ids", item_id)
        return list(self.below.get(item_id, []))

    def delete_item(self, item_id: str) -> None:
        self._call("delete_item", item_id)
        self.deleted.append(item_id)

    def refresh(self, item_id: str) -> None:
        self._call("refresh", item_id)
        if self.refuse_refresh:
            raise http_error(403)
        self.refreshed.append(item_id)

    def ancestor_ids(self, item_id: str) -> List[str]:
        self._call("ancestor_ids", item_id)
        if item_id in self.ancestor_errors:
            raise self.ancestor_errors[item_id]
        if item_id in self.ancestors:
            return list(self.ancestors[item_id])
        for library_id, raws in self.raws.items():
            series = [r["Id"] for r in raws if r["Type"] == "Series"]
            episodes = [e for sid in series for e in self.show_episodes.get(sid, [])]
            if any(r["Id"] == item_id for r in raws + episodes):
                return [library_id]
        return []

    def segments(self, item_id: str):
        self._call("segments", item_id)
        return dto.to_segments(self.segment_raws.get(item_id, []))

    def reports(self, name: Optional[str] = None) -> List[tuple]:
        """The report_* calls, or those of one name, as (name, body)."""
        return [c for c in self.calls if c[0].startswith("report_")
                and (name is None or c[0] == name)]


def _listed_kinds(kinds: Sequence[ItemKind]) -> Set[str]:
    """The types Jellyfin lists under a library parent: a collection is no child of the
    library, so it comes only when BoxSet is the one type asked for (then the library's
    collections are those that hold one of its movies; ``raws`` keeps them per library)."""
    wanted = {k.value for k in kinds}
    if len(wanted) > 1:
        wanted.discard(ItemKind.BOXSET.value)
    return wanted


def _saved_since(raw: dict, key: str, since: Optional[datetime]) -> bool:
    """Jellyfin's minDateLastSaved filters: a raw without the date never matches."""
    if since is None:
        return True
    saved = dates.parse(raw.get(key))
    return saved is not None and saved >= since


class FakeLibraryStore:
    """Kodi's video DB as a dict of item id -> row; transactions and savepoints copy it."""

    def __init__(self, broken: Sequence[str] = ()) -> None:
        self.rows: Dict[str, dict] = {}
        self.broken = set(broken)
        self.busy: set = set()      # item ids whose upsert finds Kodi's DB locked (StoreBusy)
        self.busy_from_commit: Optional[int] = None    # transactions after that many: busy
        self.in_transaction = False
        self.commits = 0
        self.order: List[str] = []   # item ids in the order they were upserted and committed
        self.removals: List[tuple] = []  # (kref, children) per committed remove call
        self.art_calls: List[tuple] = []        # (kref, widths) per committed rewrite_art
        self.actor_art_calls: List[tuple] = []  # (widths, after, limit) per committed page
        self.verify_ofs: List[object] = []      # verify_of of each committed rewrite call
        self.actors = 0                         # actors of ours; rewrite_actor_art pages them
        self.broken_art: set = set()            # kodi ids whose rewrite_art raises
        self.extra_removed: Dict[KodiRef, List[KodiRef]] = {}  # what remove() also took
        self.reads = 0                          # reading() contexts opened
        # jellyfin-kodi removal: jellyfin ids gone (committed), (jellyfin_id, direct_paths)
        # per committed remove_jellyfin_kodi call, one entry per committed sweep; a sweep
        # returns the next value of jfk_shared (0 once empty)
        # (``broken`` and ``busy`` above are also keyed by jellyfin id: remove_jellyfin_kodi
        # fails or finds Kodi's DB locked for those ids)
        self.jfk_gone: Set[str] = set()
        self.jfk_calls: List[tuple] = []
        self.jfk_sweeps: List[int] = []
        self.jfk_shared: List[int] = []
        self.txn_reads: List[str] = []          # reads done inside a write transaction
        # connection ids with 0.3.0 play URLs to move or path rows Kodi's clean deleted;
        # steps: paths_due, move, move_shows, restore, own_rows, existing and upsert in call
        # order
        self.due_paths: Set[str] = set()
        self.steps: List[str] = []
        self.art: List[str] = []                # what art_urls lists, any prefix
        self.art_prefixes: List[str] = []       # prefix per art_urls call
        self._ids = 0

    @contextmanager
    def transaction(self):
        assert not self.in_transaction, "nested transaction"
        if self.busy_from_commit is not None and self.commits >= self.busy_from_commit:
            raise StoreBusy("Kodi video DB stays locked")
        txn = _FakeTxn(self, copy.deepcopy(self.rows))
        self.in_transaction = True
        try:
            yield txn
        finally:
            self.in_transaction = False
        self.rows = txn.rows
        self.order.extend(txn.order)
        self.removals.extend(txn.removals)
        self.art_calls.extend(txn.art_calls)
        self.actor_art_calls.extend(txn.actor_art_calls)
        self.verify_ofs.extend(txn.verify_ofs)
        self.jfk_gone |= txn.jfk_gone
        self.jfk_calls.extend(txn.jfk_calls)
        self.jfk_sweeps.extend(txn.jfk_sweeps)
        self.due_paths -= txn.paths_done
        self.commits += 1

    @contextmanager
    def reading(self):
        """Reads outside a write transaction: of the committed rows, as Kodi's DB."""
        self.reads += 1
        yield _FakeTxn(self, self.rows, reader=True)

    def next_id(self) -> int:
        self._ids += 1
        return self._ids


class _FakeTxn:
    def __init__(self, store: FakeLibraryStore, rows: Dict[str, dict],
                 reader: bool = False) -> None:
        self._store = store
        self.rows = rows
        self._reader = reader       # a reading() view: only reads are allowed
        self.order: List[str] = []
        self.removals: List[tuple] = []
        self.art_calls: List[tuple] = []        # (kref, widths) per rewrite_art
        self.actor_art_calls: List[tuple] = []
        self.verify_ofs: List[object] = []
        self.jfk_gone: Set[str] = set()
        self.jfk_calls: List[tuple] = []
        self.jfk_sweeps: List[int] = []
        self.paths_done: Set[str] = set()
        self.left: List[KodiRef] = []       # albums a song moved off or was removed from

    @contextmanager
    def item(self, name: str):
        rows, order = copy.deepcopy(self.rows), list(self.order)
        try:
            yield
        except Exception as exc:
            self.rows, self.order = rows, order
            if isinstance(exc, (ItemError, StoreBusy)):
                raise
            raise ItemError("%s: %s" % (name, exc)) from exc

    def upsert(self, item, existing: Optional[KodiRef], parent: Optional[KodiRef] = None, *,
               members: Sequence[KodiRef] = ()) -> KodiRef:
        assert not self._reader, "write through reading()"
        item_id = item.ref.item_id
        self._store.steps.append("upsert")
        if item_id in self._store.busy:
            raise StoreBusy("Kodi video DB stays locked")
        if item_id in self._store.broken:
            raise ItemError("%s: broken" % item_id)
        if item.kind is ItemKind.AUDIO and parent is None and getattr(item, "album_id", None):
            # like the music writer: a song whose album is not written fails alone
            raise ItemError("%s: album not synced: %s" % (item_id, item.album_id))
        # like the writer: a series row carries its path, its seasons and episodes share it
        if existing is None:
            kodi_id = self._store.next_id()
            path_id = kodi_id if item.kind is ItemKind.SERIES else (
                parent.path_id if parent is not None and item.kind in
                (ItemKind.SEASON, ItemKind.EPISODE) else None)
            existing = KodiRef(_KODI_TYPES[item.kind], kodi_id, None, path_id)
        kref = existing
        before = self.rows.get(item_id, {}).get("parent")
        if before is not None and before != parent and before.kodi_type == "album":
            self.left.append(before)
        self.rows[item_id] = {"item": item, "kref": kref, "parent": parent,
                              "members": tuple(members)}
        self.order.append(item_id)
        return kref

    def remove(self, kref: KodiRef, *, children: Sequence[KodiRef] = (),
               of: Optional[ItemRef] = None) -> List[KodiRef]:
        assert not self._reader, "write through reading()"
        if of is not None and not self._plays(kref, of):
            return []
        if any(r["kref"] == kref for i, r in self.rows.items() if i in self._store.broken):
            raise ItemError("broken")
        self.removals.append((kref, tuple(children)))
        # a set's members only leave the set; other children are removed with the parent
        gone = (kref,) if kref.kodi_type == "set" else (kref,) + tuple(children)
        for item_id in [i for i, r in self.rows.items() if r["kref"] in gone]:
            parent = self.rows[item_id].get("parent")
            if kref.kodi_type == "song" and parent is not None and parent.kodi_type == "album":
                self.left.append(parent)
            del self.rows[item_id]
        return list(self._store.extra_removed.get(kref, []))

    def _read(self, what: str) -> None:
        if not self._reader:
            self._store.txn_reads.append(what)

    def exists(self, kref: KodiRef, of: Optional[ItemRef] = None) -> bool:
        self._read("exists")
        if of is not None:
            return self._plays(kref, of)
        return any(r["kref"] == kref for r in self.rows.values())

    def existing(self, connection_id: str, items) -> Set[str]:
        self._read("existing")
        self._store.steps.append("existing")
        return {item_id for item_id, kref in items.items()
                if self.exists(kref, ItemRef(connection_id, item_id))}

    def empty_album(self, kref: KodiRef) -> bool:
        """An album row no song row hangs on."""
        self._read("empty_album")
        return (kref.kodi_type == "album"
                and not any(r.get("parent") == kref for r in self.rows.values()))

    def left_albums(self) -> List[KodiRef]:
        left, self.left = self.left, []
        return [k for k in dict.fromkeys(left) if self.exists(k) and self.empty_album(k)]

    def unlinked(self, connection_id: str, items) -> Set[str]:
        """Like the music writer, but without artist links: albums without a song."""
        self._read("unlinked")
        return {item_id for item_id, kref in items.items()
                if kref.kodi_type == "album" and self.exists(kref) and self.empty_album(kref)}

    def _plays(self, kref: KodiRef, of: ItemRef) -> bool:
        """The row of ``of`` is ``kref``: rows are kept by item id, or by connection id
        and item id."""
        return any(self.rows.get(key, {}).get("kref") == kref
                   for key in (of.item_id, of.connection_id + of.item_id))

    def art_urls(self, prefix: str) -> List[str]:
        self._store.art_prefixes.append(prefix)
        return list(self._store.art)

    def paths_due(self, connection_id: str) -> bool:
        self._store.steps.append("paths_due")
        return connection_id in self._store.due_paths

    def move_play_urls(self, connection_id: str) -> int:
        assert not self._reader, "write through reading()"
        self._store.steps.append("move")
        if connection_id not in self._store.due_paths:
            return 0
        self.paths_done.add(connection_id)
        return 1

    def move_show_paths(self, connection_id: str) -> int:
        assert not self._reader, "write through reading()"
        self._store.steps.append("move_shows")
        return 0

    def restore_content_paths(self, connection_id: str) -> int:
        assert not self._reader, "write through reading()"
        self._store.steps.append("restore")
        return 0

    def own_rows(self, connection_id: str) -> List[KodiRef]:
        """Rows without a connection id (as v0.1 tests add them) count as any connection's."""
        self._read("own_rows")
        self._store.steps.append("own_rows")
        return [r["kref"] for r in self.rows.values() if _cid(r) in (None, connection_id)]

    def set_movie_parents(self, connection_id: str) -> int:
        return 0

    def own_set_members(self, kref: KodiRef, connection_id: str) -> List[KodiRef]:
        """The movies of the connection the set's last write listed that are still here."""
        here = {r["kref"]: _cid(r) for r in self.rows.values()}
        members = [m for r in self.rows.values() if r["kref"] == kref
                   for m in r.get("members", ())]
        return [m for m in members if here.get(m, "") in (None, connection_id)]

    def own_connection_ids(self) -> List[str]:
        self._read("own_connection_ids")
        return sorted({c for c in map(_cid, self.rows.values()) if c is not None})

    def rewrite_art(self, kref, widths, verify_of=None) -> int:
        if kref.kodi_id in self._store.broken_art:
            raise ItemError("art broken")
        self.art_calls.append((kref, dict(widths)))
        self.verify_ofs.append(verify_of)
        return 1

    def remove_jellyfin_kodi(self, row, direct_paths: bool) -> bool:
        """A row whose jellyfin id is in ``broken`` fails, in ``busy`` finds Kodi's DB
        locked; a row already gone (committed or in this transaction) returns False."""
        assert not self._reader, "write through reading()"
        if row.jellyfin_id in self._store.busy:
            raise StoreBusy("Kodi video DB stays locked")
        if row.jellyfin_id in self._store.broken:
            raise ItemError("%s: broken" % row.jellyfin_id)
        self.jfk_calls.append((row.jellyfin_id, direct_paths))
        if row.jellyfin_id in self._store.jfk_gone or row.jellyfin_id in self.jfk_gone:
            return False
        self.jfk_gone.add(row.jellyfin_id)
        return True

    def sweep_jellyfin_kodi(self) -> int:
        assert not self._reader, "write through reading()"
        shared = self._store.jfk_shared.pop(0) if self._store.jfk_shared else 0
        self.jfk_sweeps.append(shared)
        return shared

    def rewrite_actor_art(self, widths, after: int = 0, limit: int = 100, verify_of=None):
        self.actor_art_calls.append((dict(widths), after, limit))
        self.verify_ofs.append(verify_of)
        last = min(after + limit, self._store.actors)
        return last - after, (last if last < self._store.actors else None)


def _cid(row: dict) -> Optional[str]:
    if "cid" in row:
        return row["cid"]
    item = row.get("item")
    return item.ref.connection_id if item is not None else None


class FakeJfkSource:
    """jellyfin-kodi's state: ``rows`` in removal order; ``unreadable`` makes rows() and
    fingerprint() raise JfkUnreadable. Records the order of rows()/fingerprint() reads."""

    def __init__(self, rows: Sequence = (), found: bool = True, fp: str = "fp1",
                 direct: bool = False) -> None:
        self.row_list = list(rows)
        self.is_found = found
        self.fp = fp
        self.direct = direct
        self.unreadable = False
        self.missing = False        # installed, but no jellyfin.db yet
        self.on = True              # enabled() answer
        self.reads: List[str] = []

    def found(self) -> bool:
        return self.is_found

    def rows(self) -> list:
        self.reads.append("rows")
        if self.missing:
            raise JfkMissing("no jellyfin.db")
        if self.unreadable:
            raise JfkUnreadable("jellyfin.db locked")
        return list(self.row_list)

    def fingerprint(self) -> str:
        self.reads.append("fingerprint")
        if self.missing:
            raise JfkMissing("no jellyfin.db")
        if self.unreadable:
            raise JfkUnreadable("jellyfin.db locked")
        return self.fp

    def direct_paths(self) -> bool:
        self.reads.append("direct_paths")
        return self.direct

    def enabled(self) -> bool:
        return self.on and self.is_found


class FakeSignal:
    def __init__(self) -> None:
        self.batches = 0
        self.user_data: List[tuple] = []
        self.ticks = 0
        self.gone: set = set()   # Kodi ids whose row Kodi no longer has
        # (kodi type, kodi id) -> the item whose URL Kodi's row plays, None: another
        # source's file. A row not listed plays the item it is asked about.
        self.owners: Dict[tuple, Optional[ItemRef]] = {}
        self.drift = False

    def apply_user_data(self, kref, ud, *, total=None, of) -> None:
        if kref.kodi_id in self.gone:
            self.drift = True
            raise NotOurRow("%s %d is gone" % (kref.kodi_type, kref.kodi_id))
        if self.owners.get((kref.kodi_type, kref.kodi_id), of) != of:
            self.drift = True
            raise NotOurRow("%s %d plays another file" % (kref.kodi_type, kref.kodi_id))
        self.user_data.append((kref, ud, total))

    def owner(self, kodi_type: str, kodi_id: int, refs) -> Optional[ItemRef]:
        key = (kodi_type, kodi_id)
        found = self.owners[key] if key in self.owners else (
            refs[0] if len(refs) == 1 else None)
        if found not in refs:
            found = None
        if found is None or len(refs) > 1:
            self.drift = True
        return found

    def take_drift(self) -> bool:
        drift, self.drift = self.drift, False
        return drift

    def batch_written(self) -> None:
        self.batches += 1

    def tick(self) -> None:
        self.ticks += 1

    def is_echo(self, kodi_type: str, kodi_id: int) -> bool:
        return False


class FakeUi:
    """Records every call. Dialog answers come from the scripted queues, in order.

    ``selects`` holds an index, a label substring or None (back); an empty queue is back.
    ``inputs`` and ``yesnos`` work the same way; an empty yesno queue takes the default.
    ``cancel_wait_after``: the wait dialog reports cancel after that many updates.
    """

    def __init__(self) -> None:
        self.shown: List[tuple] = []
        self.closed = 0
        self.calls: List[tuple] = []
        self.selects: List[object] = []
        self.inputs: List[str] = []
        self.yesnos: List[bool] = []
        self.asks: List[Optional[bool]] = []    # an empty queue is back (None)
        self.chooses: List[int] = []            # an empty queue is back (-1)
        self.marks: List[Optional[tuple]] = []  # ``marked`` of each select, parallel to its calls
        self.multiselects: List[Optional[list]] = []   # index lists; an empty queue is back
        self.cancel_wait_after: Optional[int] = None
        self._updates = 0

    def progress(self, title: str, percent: int, text: str) -> None:
        self.shown.append((title, percent, text))

    def progress_close(self) -> None:
        self.closed += 1

    def of(self, kind: str) -> List[tuple]:
        return [c for c in self.calls if c[0] == kind]

    def notify(self, message: str) -> None:
        self.calls.append(("notify", message))

    def ok(self, heading: str, text: str) -> None:
        self.calls.append(("ok", heading, text))

    def yesno(self, heading: str, text: str, default_yes: bool = False) -> bool:
        self.calls.append(("yesno", heading, text, default_yes))
        return self.yesnos.pop(0) if self.yesnos else default_yes

    def ask(self, heading: str, text: str, no_label: str, yes_label: str,
            default_yes: bool = False) -> Optional[bool]:
        self.calls.append(("ask", heading, text, no_label, yes_label, default_yes))
        return self.asks.pop(0) if self.asks else None

    def choose(self, heading: str, text: str, no_label: str, yes_label: str,
               custom_label: str, default_yes: bool = False) -> int:
        self.calls.append(("choose", heading, text, no_label, yes_label, custom_label,
                           default_yes))
        return self.chooses.pop(0) if self.chooses else -1

    def select(self, heading: str, options: Sequence[str], preselect: int = -1,
               disabled: Sequence[int] = (), marked: Optional[Sequence[int]] = None) -> int:
        self.calls.append(("select", heading, list(options), preselect, tuple(disabled)))
        self.marks.append(None if marked is None else tuple(marked))
        answer = self.selects.pop(0) if self.selects else None
        if answer is None:
            return -1
        if isinstance(answer, str):
            answer = next(i for i, o in enumerate(options) if answer in o)
        assert answer not in disabled, "picked a disabled entry"
        return answer

    def multiselect(self, heading: str, options: Sequence[str],
                    preselect: Sequence[int] = ()) -> Optional[List[int]]:
        self.calls.append(("multiselect", heading, list(options), list(preselect)))
        return self.multiselects.pop(0) if self.multiselects else None

    def gone(self) -> None:
        self.calls.append(("gone",))

    def refresh(self) -> None:
        self.calls.append(("refresh",))

    def input(self, heading: str, default: str = "", hidden: bool = False) -> str:
        self.calls.append(("input", heading, default, hidden))
        return self.inputs.pop(0) if self.inputs else ""

    def wait_open(self, heading: str, text: str) -> None:
        self.calls.append(("wait_open", heading, text))

    def wait_update(self, percent: int, text: str) -> bool:
        self.calls.append(("wait_update", percent, text))
        self._updates += 1
        return self.cancel_wait_after is not None and self._updates > self.cancel_wait_after

    def wait_close(self) -> None:
        self.calls.append(("wait_close",))


class GuardedMapping(SqliteMappingStore):
    """R9: no mapping write while the Kodi transaction is open. Records batches."""

    def __init__(self, store):
        super().__init__(":memory:")
        self._store = store
        self.batch_no = 0          # 0 = outside a batch
        self.batches = 0
        self.writes = []           # (method, batch number)
        self.items_of_calls = 0    # whole-library or whole-mapping reads

    @contextmanager
    def batch(self):
        assert not self._store.in_transaction, "mapping batch inside a Kodi transaction"
        self.batches += 1
        self.batch_no = self.batches
        try:
            with super().batch():
                yield
        finally:
            self.batch_no = 0

    def _guard(self, name="?"):
        assert not self._store.in_transaction, "mapping written inside a Kodi transaction"
        self.writes.append((name, self.batch_no))

    def put_item(self, *a, **kw):
        self._guard("put_item")
        super().put_item(*a, **kw)

    def set_user_data(self, *a, **kw):
        self._guard("set_user_data")
        super().set_user_data(*a, **kw)

    def drop_item(self, *a, **kw):
        self._guard("drop_item")
        super().drop_item(*a, **kw)

    def fail(self, *a, **kw):
        self._guard("fail")
        super().fail(*a, **kw)

    def clear_failure(self, *a, **kw):
        self._guard("clear_failure")
        super().clear_failure(*a, **kw)

    def clear_failures(self, *a, **kw):
        self._guard("clear_failures")
        super().clear_failures(*a, **kw)

    def queue_user_data(self, *a, **kw):
        self._guard("queue_user_data")
        super().queue_user_data(*a, **kw)

    def drop_queued_user_data(self, *a, **kw):
        self._guard("drop_queued_user_data")
        super().drop_queued_user_data(*a, **kw)

    def items_of(self, *a, **kw):
        self.items_of_calls += 1
        return super().items_of(*a, **kw)

    def set_progress(self, *a, **kw):
        self._guard("set_progress")
        super().set_progress(*a, **kw)

    def set_watermark(self, *a, **kw):
        self._guard("set_watermark")
        super().set_watermark(*a, **kw)

    def clear_watermark(self, *a, **kw):
        self._guard("clear_watermark")
        super().clear_watermark(*a, **kw)
