"""Kodi's user bookmarks of our items, kept on the server too (docs/research/bookmarks.md).

- Before Kodi plays (the IPC resolve, ``before_play``): the item's bookmarks are merged and
  written under the URL Kodi is about to play, so the dialog and Kodi's markers find them.
- While it plays (``started``): the playing file's bookmarks are read once, as they were
  when the user could start changing them.
- After the stop (``stopped``): Kodi's bookmarks of the item are merged and the server
  document gets the result.
- At service start (``catch_up_once``): bookmarks added while the service did not see it (a
  stop it missed, the first start with this feature) go to the server, in one POST.

All of it runs on one bookmark worker thread, the only writer of bookmark rows in Kodi's
database and of bookmarks.db (docs/design.md, "Bookmarks"); a play waits for its job at most
``BEFORE_PLAY_WAIT`` and goes first in the queue. A job that reaches Kodi after its play's
deadline writes nothing into Kodi: the stop's sync does it.

Deletions are never inferred from what is missing, only taken as seen:

- Kodi: a user bookmark is deleted only in Kodi's bookmark dialog, and only for the file
  playing (``CGUIDialogVideoBookmarks::Delete`` and ``ClearBookmarks`` on
  ``CurrentFileItem().GetDynPath()``, Kodi 21 and 22; every other ``ClearBookMarksOfFile``
  takes the resume point). So a second counts as deleted here only when it was in the
  playing file when our session started and is gone at its stop, from the same files row
  (idFile). Everything else Kodi holds only adds: a reset or new database, a missed stop,
  rows Kodi made anew. A replay that resolves before the last play's sync ran takes that
  play's deletions along; stop syncs go ahead of later plays in the queue.
- Server: a key missing from the document counts as deleted only when that key's base was
  merged with this very document, known by the id in ``bookmarks.MARKER``. Another id or
  none (a new, reset or restored document, one of 0.4.1~beta3 or older) only adds for that
  key; its base then records the document's id (one is made for a document without).

One sync of a key, for every item id of it (versions of a title, an id Jellyfin replaced):
local = (base - deleted here) | (what Kodi holds that the base does not); server likewise;
three-way merge; POST if the server differs, read back (another box in between: merge again,
POST once more); then single rows into every file of the key's live ids and the URL about to
play; rows of ids the server no longer has are taken over and go. Only then the base is
kept, so a run that fails anywhere before is seen again by the next one.

An item the server cannot key now (an episode without its series) is left out of the run,
neither synced nor taken as gone. Nothing here ever fails playback: every error ends in the
log.
"""
from __future__ import annotations

import itertools
import queue
import threading
import uuid
from dataclasses import dataclass, field
from typing import Callable, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

from .. import log
from ..domain import bookmarks as B
from ..domain.model import ItemRef

_LOG = log.get("bookmarks")

ITEM_TTL = 600.0        # seconds an item's key and images are kept in memory
BEFORE_PLAY_WAIT = 2.0  # the most a play waits for its bookmarks
READY_WAIT = 10.0       # the most a catch-up waits for its connection to be set up
PLAY, LATER = 0, 1      # job priorities: a play first

FileKey = Tuple[str, str]
_NONE: FrozenSet[int] = frozenset()


class ServerMoved(RuntimeError):
    """The server document changed again between our POST and the read-back."""


@dataclass
class _Plan:
    """One key's sync."""
    key: str
    requested: List[str] = field(default_factory=list)
    items: Dict[str, B.BookmarkItem] = field(default_factory=dict)
    urls: List[Tuple[str, str]] = field(default_factory=list)       # (item id, url)
    gone: Set[str] = field(default_factory=set)
    snapshot: dict = field(default_factory=dict)
    base: FrozenSet[int] = _NONE
    local: FrozenSet[int] = _NONE
    merged: FrozenSet[int] = _NONE
    doc_id: str = ""                          # the server document merged with


@dataclass
class _Session:
    """One play of ours: its item, URL, and the playing file's seconds at its start."""
    ref: ItemRef
    url: str
    seen: Optional[FrozenSet[int]] = None     # None: not read (no file then, or off)
    file_id: Optional[int] = None             # Kodi's idFile of the playing file then


class _Worker:
    """One daemon thread running jobs by priority, then in order, until ``stop``.

    Kodi waits for every thread of the service before it quits, and a thread blocked in
    ``get()`` never sees the SystemExit Kodi sends: the service stops it (``stop``)."""

    def __init__(self) -> None:
        self._jobs: "queue.PriorityQueue" = queue.PriorityQueue()
        self._order = itertools.count()
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self._pending = 0
        self._thread: Optional[threading.Thread] = None
        self._closed = False        # no new jobs: the service stops
        self._dropping = False      # the stop's time is up: jobs not begun are left

    def submit(self, priority: int, job: Callable[[], None]) -> threading.Event:
        done = threading.Event()
        with self._lock:
            if self._closed:
                done.set()
                return done
            self._pending += 1
            if self._thread is None:
                self._start()
        self._jobs.put((priority, next(self._order), job, done))
        return done

    def wait_idle(self, timeout: float) -> bool:
        with self._lock:
            return self._idle.wait_for(lambda: self._pending == 0, timeout)

    def stop(self, timeout: float) -> bool:
        """Takes no new job and ends the thread once the queued play jobs (a stop's sync)
        ran, within ``timeout``; after it, jobs not begun are left (their bases stay as
        they were, the next start sees them again) and a running one ends on its own.
        Whether the thread ended in time."""
        with self._lock:
            self._closed = True
            thread = self._thread
        if thread is None:
            return True
        self._jobs.put((LATER, -1, None, None))     # after every play job, before the rest
        thread.join(timeout)
        self._dropping = True
        return not thread.is_alive()

    def _start(self) -> None:
        """Under the lock."""
        self._thread = threading.Thread(target=self._run, name="jellybear-bookmarks",
                                        daemon=True)
        self._thread.start()

    def _run(self) -> None:
        """Until ``stop``, or a job raises SystemExit or KeyboardInterrupt. A thread that
        ends with jobs still due hands them to a new one unless stopped: a submit that came
        while it was ending saw a thread and started none."""
        try:
            while True:
                _, _, job, done = self._jobs.get()
                if job is None:
                    break
                try:
                    if not self._dropping:
                        job()
                except (SystemExit, KeyboardInterrupt):
                    raise
                except BaseException:
                    _LOG.exception("bookmark job failed")
                finally:
                    done.set()
                    with self._lock:
                        self._pending -= 1
                        if not self._pending:
                            self._idle.notify_all()
        except (SystemExit, KeyboardInterrupt):
            pass
        finally:
            _LOG.info("bookmark worker ends")
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None
                    if self._closed:
                        self._drop_left()
                    elif self._pending:
                        self._start()

    def _drop_left(self) -> None:
        """Under the lock, once stopped: the jobs no thread will run are done."""
        while True:
            try:
                _, _, job, done = self._jobs.get_nowait()
            except queue.Empty:
                break
            if job is not None:
                done.set()
                self._pending -= 1
        if not self._pending:
            self._idle.notify_all()


class BookmarkService:
    def __init__(self, server_of: Callable[[str], object], connection_of: Callable[[str], object],
                 base, enabled: Callable[[], bool], thumb_exists: Callable[[str], bool],
                 monotonic: Callable[[], float], for_kodi: Callable[[str, bool], str],
                 kodi=None) -> None:
        """``kodi`` (KodiBookmarks) may come later, once Kodi's video DB opened; until then
        nothing syncs. ``for_kodi(url, verify_tls)`` adds Kodi's protocol options."""
        self._server_of = server_of
        self._connection_of = connection_of
        self._base = base
        self._enabled = enabled
        self._thumb_exists = thumb_exists
        self._monotonic = monotonic
        self._for_kodi = for_kodi
        self.kodi = kodi
        self._worker = _Worker()
        self._items: Dict[Tuple[str, str], Tuple[B.BookmarkItem, float]] = {}
        self._session: Optional[_Session] = None
        self._caught_up: Set[str] = set()
        self._stopping = threading.Event()

    def bind(self, server_of: Callable[[str], object],
             connection_of: Callable[[str], object]) -> None:
        self._server_of, self._connection_of = server_of, connection_of

    # entry points, on any thread; the work runs on the worker

    def before_play(self, connection_id: str, item_id: str, url: str,
                    wait: float = BEFORE_PLAY_WAIT) -> None:
        """On the IPC thread, before the URL goes to Kodi: waits at most ``wait``."""
        if not self._on():
            return
        deadline = self._monotonic() + wait
        wanted = {item_id.lower(): url}
        # a replay of the item whose stop the loop has not handled yet: its deletions
        session = self._session
        if session is None or session.ref.connection_id != connection_id or \
                session.ref.item_id.lower() != item_id.lower():
            session = None
        done = self._worker.submit(PLAY, lambda: self._guarded(
            "before play", lambda: self._sync(connection_id, wanted, deadline=deadline,
                                              session=session)))
        if not done.wait(wait):
            _LOG.info("bookmarks of %s not ready before play", item_id)

    def started(self, ref: ItemRef, resolved, runtime: float) -> None:
        """On the playback worker: queues the read of the playing file (after the play's
        own sync, which goes first) and returns at once."""
        session = _Session(ref, getattr(resolved, "url", "") or "")
        self._session = session
        if self._on() and session.url:
            self._worker.submit(PLAY, lambda: self._guarded(
                "at start", lambda: self._observe(session)))

    def position(self, seconds: float) -> None:
        pass

    def stopped(self) -> None:
        """On the playback worker: queues the sync and returns at once, ahead of plays
        queued later (a replay must not write back what this play deleted)."""
        session, self._session = self._session, None
        if session is None or not self._on():
            return
        cid, wanted = session.ref.connection_id, {session.ref.item_id.lower(): session.url}
        self._worker.submit(PLAY, lambda: self._guarded(
            "after stop", lambda: self._sync(cid, wanted, session=session)))

    def catch_up_once(self, connection_id: str) -> None:
        """A catch-up, once per connection while the service runs; a failed one (server not
        reachable) is tried again with the next set-up of the connection."""
        if not self._on() or connection_id in self._caught_up:
            return
        if self._connection_of(connection_id) is not None:
            self._worker.submit(LATER, lambda: self._catch_up(connection_id))
            return

        def when_ready() -> None:
            # make_parts runs before the service hands out the connection
            for _ in range(int(READY_WAIT / 0.1)):
                if self._connection_of(connection_id) is not None:
                    break
                if self._stopping.wait(0.1):
                    return
            self._worker.submit(LATER, lambda: self._catch_up(connection_id))
        threading.Thread(target=when_ready, name="jellybear-bookmarks-ready",
                         daemon=True).start()

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """Whether every queued job finished within ``timeout`` (tests)."""
        return self._worker.wait_idle(timeout)

    def stop(self, timeout: float) -> None:
        """At the service's stop: a stop's sync still queued gets up to ``timeout``, then
        the worker thread ends, so Kodi can quit (it waits for every thread of ours)."""
        self._stopping.set()
        if not self._worker.stop(timeout):
            _LOG.info("bookmark worker still busy at the stop: queued jobs left")

    # on the worker

    def _on(self) -> bool:
        return self.kodi is not None and self._enabled()

    def _guarded(self, what: str, run: Callable[[], None]) -> bool:
        try:
            run()
            return True
        except Exception:
            _LOG.exception("bookmarks not synced %s", what)
            return False

    def _observe(self, session: _Session) -> None:
        if not self._on():
            return
        conn = self._connection(session.ref.connection_id)
        playing = B.kodi_file_key(session.url)
        stream = self.kodi.snapshot(conn.server_url, [session.ref.item_id]).get(playing)
        if stream is not None:
            session.seen, session.file_id = _seconds(stream.marks), stream.file_id

    def _catch_up(self, cid: str) -> None:
        if self._guarded("at start", lambda: self._catch_up_run(cid)):
            self._caught_up.add(cid)

    def _catch_up_run(self, cid: str) -> None:
        """Items whose Kodi files hold seconds their base lacks (no deletions: none was
        seen)."""
        if not self._on():
            raise RuntimeError("bookmarks off")
        conn = self._connection(cid)
        due: Set[str] = set()
        for stream in self.kodi.snapshot(conn.server_url).values():
            local = _seconds(stream.marks)
            key = self._base.key_of(cid, stream.item_id)
            if local - (self._base.base(cid, key) if key is not None else _NONE):
                due.add(stream.item_id)
        if due:
            self._sync(cid, {i: "" for i in due})
            _LOG.info("bookmarks of %d item(s) caught up", len(due))

    def _connection(self, cid: str):
        conn = self._connection_of(cid)
        if conn is None:
            raise LookupError("connection %s not set up" % cid)
        return conn

    def _sync(self, cid: str, wanted: Dict[str, str], deadline: Optional[float] = None,
              session: Optional[_Session] = None) -> None:
        if not self._on():
            return
        conn = self._connection(cid)
        plans: Dict[str, _Plan] = {}
        for item in self._lookup(cid, sorted(wanted)):
            if not item.key:
                _LOG.info("bookmarks of %s left out: the server did not tell its series",
                          item.item_id)
                continue
            plan = plans.setdefault(item.key, _Plan(item.key))
            plan.requested.append(item.item_id)
            plan.items[item.item_id] = item
            if wanted.get(item.item_id):
                plan.urls.append((item.item_id, wanted[item.item_id]))
        if not plans:
            return                      # gone from the server: its rows wait for its key
        for plan in plans.values():
            self._gather(cid, conn, plan, session)
        self._settle(cid, list(plans.values()))
        for plan in plans.values():
            if deadline is not None and self._monotonic() > deadline:
                _LOG.info("bookmarks of %s: play started, left to its stop", plan.key)
                return
            self._guarded("into Kodi", lambda: self._write(cid, conn, plan))

    def _lookup(self, cid: str, item_ids: List[str]) -> List[B.BookmarkItem]:
        now = self._monotonic()
        found, missing = [], []
        for item_id in item_ids:
            cached = self._items.get((cid, item_id))
            if cached is not None and now - cached[1] < ITEM_TTL:
                found.append(cached[0])
            else:
                missing.append(item_id)
        if missing:
            for item in self._server_of(cid).bookmark_items(missing):
                self._items[(cid, item.item_id)] = (item, now)
                found.append(item)
        return found

    def _gather(self, cid: str, conn, plan: _Plan, session: Optional[_Session]) -> None:
        """Every live id of the key, its Kodi files, and the local side of the merge."""
        others = self._base.ids_of(cid, plan.key) - set(plan.items)
        if others:
            alive = {i.item_id: i for i in self._server_of(cid).bookmark_items(sorted(others))}
            for item_id, item in alive.items():
                if item.key == plan.key:
                    plan.items[item_id] = item
                elif item.key:
                    self._base.note(cid, item_id, item.key)
                # no key this time: not gone, not part of this run
            plan.gone = others - set(alive)
        for item_id in plan.items:
            self._base.note(cid, item_id, plan.key)
        plan.snapshot = self.kodi.snapshot(conn.server_url, set(plan.items) | plan.gone)
        plan.base = self._base.base(cid, plan.key)
        held: Set[int] = set()
        for stream in plan.snapshot.values():
            held |= _seconds(stream.marks)
        deleted: FrozenSet[int] = _NONE
        if session is not None and session.seen is not None and \
                session.ref.item_id.lower() in plan.items:
            playing = plan.snapshot.get(B.kodi_file_key(session.url))
            if playing is not None and playing.file_id == session.file_id:
                deleted = session.seen - _seconds(playing.marks)
        plan.local = frozenset((plan.base - deleted) | (held - plan.base))

    def _settle(self, cid: str, plans: List[_Plan]) -> None:
        """Merge with the server and POST what changed; raises when it did not stick."""
        server = self._server_of(cid)
        known = {p.key: self._base.doc_of(cid, p.key) for p in plans}

        def merge_with(raw) -> Tuple[Dict[str, FrozenSet[int]], str]:
            doc = dict(B.from_prefs(raw))
            found = B.doc_id(raw)
            doc_id = found or uuid.uuid4().hex
            for p in plans:
                on_server = doc.get(p.key, _NONE)
                if found is None or found != known[p.key]:
                    on_server = on_server | p.base      # not merged with it yet: adds only
                p.merged = B.merge(p.base, p.local, on_server)
                p.doc_id = doc_id
            return doc, doc_id

        raw = server.bookmark_prefs()
        doc, doc_id = merge_with(raw)
        if B.doc_id(raw) == doc_id and all(p.merged == doc.get(p.key, _NONE) for p in plans):
            return
        for attempt in (1, 2):
            for p in plans:
                doc[p.key] = p.merged
            server.set_bookmark_prefs(B.to_prefs(doc, doc_id))
            raw = server.bookmark_prefs()
            back = dict(B.from_prefs(raw))
            if B.doc_id(raw) == doc_id and all(back.get(p.key, _NONE) == p.merged
                                               for p in plans):
                for p in plans:
                    _LOG.info("bookmarks of %s on the server: %s", p.key,
                              B.encode(p.merged) or "none")
                return
            if attempt == 2:
                raise ServerMoved("bookmarks document changed during the sync")
            doc, doc_id = merge_with(raw)

    def _write(self, cid: str, conn, plan: _Plan) -> None:
        targets: Dict[FileKey, str] = {f: s.item_id for f, s in plan.snapshot.items()
                                       if s.item_id in plan.items}
        for item_id, url in plan.urls:
            targets.setdefault(B.kodi_file_key(url), item_id)
        if not targets and plan.merged:
            first = plan.requested[0]
            url = self._for_kodi(B.direct_url(conn.server_url, first), conn.verify_tls)
            targets[B.kodi_file_key(url)] = first
        thumbs = dict(self._base.thumbs(cid, plan.key))
        for stream in plan.snapshot.values():
            for m in stream.marks:
                if B.kodi_thumb(m.thumb):
                    thumbs.setdefault(int(m.seconds), m.thumb)
        for f, item_id in sorted(targets.items()):
            current = _seconds(plan.snapshot[f].marks) if f in plan.snapshot else _NONE
            add, remove = plan.merged - current, current - plan.merged
            if add or remove:
                item = plan.items[item_id]
                self.kodi.apply(f[0], f[1], [self._mark(conn, item, s, thumbs.get(s, ""))
                                             for s in sorted(add)], remove)
        if plan.gone:
            self.kodi.wipe(conn.server_url, plan.gone)
            _LOG.info("bookmarks of %s taken over from %s", plan.key,
                      ", ".join(sorted(plan.gone)))
        self._base.commit(cid, plan.key, plan.merged, plan.doc_id, plan.gone, thumbs)

    def _mark(self, conn, item: B.BookmarkItem, second: int, kodi_thumb: str) -> B.Mark:
        thumb = kodi_thumb if kodi_thumb and self._thumb_exists(kodi_thumb) else ""
        if not thumb:
            thumb = B.thumb_for(second, item, conn.server_url)
            thumb = self._for_kodi(thumb, conn.verify_tls) if thumb else ""
        return B.Mark(second, item.runtime, thumb)


def _seconds(marks: Iterable) -> FrozenSet[int]:
    return frozenset(int(m.seconds) for m in marks)
