"""Kodi's user bookmarks of our items, kept on the server too (docs/research/bookmarks.md).

- Before Kodi plays (the IPC resolve, ``before_play``): the item's bookmarks are merged and
  written under the URL Kodi is about to play, so the dialog and Kodi's markers find them.
- After a stop (``stopped`` as a playback listener, on the loop thread): Kodi's bookmarks
  of the item are merged and the server document gets the result.
- At service start (``catch_up``): bookmarks that changed while the service did not see it
  (a stop it missed, the first start with this feature) go to the server.

Each sync is a three-way merge per item key with the base this box kept, so an addition on
either side stays and a removal on either side goes. The key survives a re-created item
(``stable_key``); Kodi rows of an id the server no longer has are taken over by the item
with the same key and then removed. Nothing here ever fails playback: every error ends in
the log.
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from .. import log
from ..domain import bookmarks as B
from ..domain.model import ItemRef

_LOG = log.get("bookmarks")

ITEM_TTL = 600.0        # seconds an item's key and images are kept in memory
BEFORE_PLAY_WAIT = 2.0  # the most a play waits for its bookmarks
READY_WAIT = 10.0       # the most a catch-up waits for its connection to be set up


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
        self._lock = threading.Lock()
        self._items: Dict[Tuple[str, str], Tuple[B.BookmarkItem, float]] = {}
        self._playing: Optional[Tuple[ItemRef, str]] = None
        self._caught_up: Set[str] = set()

    def bind(self, server_of: Callable[[str], object],
             connection_of: Callable[[str], object]) -> None:
        self._server_of, self._connection_of = server_of, connection_of

    # entry points

    def before_play(self, connection_id: str, item_id: str, url: str,
                    wait: float = BEFORE_PLAY_WAIT) -> None:
        """On the IPC thread, before the URL goes to Kodi: at most ``wait`` seconds, the
        sync goes on in the background after that."""
        if not self._on():
            return
        worker = threading.Thread(target=self.sync, args=(connection_id, item_id, url),
                                  name="jellybear-bookmarks", daemon=True)
        worker.start()
        worker.join(wait)
        if worker.is_alive():
            _LOG.info("bookmarks of %s not ready before play, finishing later", item_id)

    def started(self, ref: ItemRef, resolved, runtime: float) -> None:
        self._playing = (ref, getattr(resolved, "url", "") or "")

    def position(self, seconds: float) -> None:
        pass

    def stopped(self) -> None:
        playing, self._playing = self._playing, None
        if playing is not None:
            self.sync(playing[0].connection_id, playing[0].item_id, playing[1])

    def catch_up(self, connection_id: str) -> bool:
        """Kodi's bookmarks of this server that differ from the base go to the server.
        False when it failed."""
        if not self._on():
            return False
        try:
            with self._lock:
                self._catch_up(connection_id)
            return True
        except Exception:
            _LOG.exception("bookmarks of %s not caught up", connection_id)
            return False

    def catch_up_once(self, connection_id: str) -> None:
        """``catch_up`` in the background, once per connection while the service runs; a
        failed run (server not reachable) is tried again with the next connection set-up."""
        if not self._on() or connection_id in self._caught_up:
            return

        def run() -> None:
            # make_parts runs before the service hands out the connection
            for _ in range(int(READY_WAIT / 0.1)):
                if self._connection_of(connection_id) is not None:
                    break
                time.sleep(0.1)
            if self.catch_up(connection_id):
                self._caught_up.add(connection_id)
        threading.Thread(target=run, name="jellybear-bookmarks-catch-up", daemon=True).start()

    def sync(self, connection_id: str, item_id: str, url: str = "") -> None:
        if not self._on():
            return
        try:
            with self._lock:
                self._sync(connection_id, item_id.lower(), url)
        except Exception:
            _LOG.exception("bookmarks of %s not synced", item_id)

    # the work, under the lock

    def _on(self) -> bool:
        return self.kodi is not None and self._enabled()

    def _catch_up(self, cid: str) -> None:
        conn = self._connection_of(cid)
        if conn is None:
            raise LookupError("connection %s not set up" % cid)
        rows = self.kodi.read(conn.server_url)
        if not rows:
            return
        unknown = sorted(i for i in rows if self._base.key_of(cid, i) is None)
        due = {item.item_id for item in self._fetch(cid, unknown)}
        for item_id in rows:
            key = self._base.key_of(cid, item_id)
            if key is not None and _seconds(rows[item_id]) != self._base.base(cid, key):
                due.add(item_id)
        if not due:
            return
        doc = _Doc(self._server_of(cid))
        for item_id in sorted(due):
            self._sync(cid, item_id, "", doc)
        doc.save()
        _LOG.info("bookmarks of %d item(s) caught up", len(due))

    def _sync(self, cid: str, item_id: str, url: str, doc: Optional["_Doc"] = None) -> None:
        conn = self._connection_of(cid)
        if conn is None:
            return
        item = self._item(cid, item_id)
        if item is None:
            return                      # gone from the server: its rows wait for its key
        key = item.key
        self._base.note(cid, item_id, key)
        ids = self._base.ids_of(cid, key) | {item_id}
        rows = self.kodi.read(conn.server_url, ids)
        others = sorted(i for i in rows if i != item_id)
        gone: Set[str] = set()
        if others:
            gone = set(others) - {i.item_id for i in self._fetch(cid, others)}
        own = rows.get(item_id, [])
        taken = [m for i in sorted(gone) for m in rows[i]]
        base = self._base.base(cid, key)
        if own or taken or self.kodi.known(conn.server_url, ids):
            local = _seconds(own) | _seconds(taken)
        else:
            local = base                # Kodi lost the rows: nothing was deleted here
        single = doc is None
        doc = doc or _Doc(self._server_of(cid))
        on_server = doc.get(key)
        merged = B.merge(base, local, on_server)
        if merged != on_server:
            doc.put(key, merged)
            _LOG.info("bookmarks of %s on the server: %s", key, B.encode(merged) or "none")
        if single:
            doc.save()
        kodi_thumbs = dict(self._base.thumbs(cid, key))
        for m in list(own) + taken:
            if B.kodi_thumb(m.thumb):
                kodi_thumbs.setdefault(int(m.seconds), m.thumb)
        marks = self._marks(conn, item, merged, kodi_thumbs, own)
        for path, name in self._targets(conn, item_id, own, url, bool(merged)):
            current = sorted((int(m.seconds), m.thumb) for m in own
                             if (m.path, m.name) == (path, name))
            if current != [(int(m.seconds), m.thumb) for m in marks]:
                self.kodi.replace(path, name, marks)
        if gone:
            self.kodi.wipe(conn.server_url, gone)
            self._base.forget_ids(cid, gone)
            _LOG.info("bookmarks of %s taken over from %s", item_id, ", ".join(sorted(gone)))
        self._base.set_base(cid, key, merged)
        self._base.remember_thumbs(cid, key, {s: t for s, t in kodi_thumbs.items()
                                              if s in merged}, keep=merged)

    def _marks(self, conn, item: B.BookmarkItem, merged: Iterable[int],
               kodi_thumbs: Dict[int, str], own) -> list:
        total = item.runtime or max([m.total for m in own] or [0.0])
        marks = []
        for second in sorted(merged):
            thumb = kodi_thumbs.get(second, "")
            if not (thumb and self._thumb_exists(thumb)):
                thumb = B.thumb_for(second, item, conn.server_url)
                thumb = self._for_kodi(thumb, conn.verify_tls) if thumb else ""
            marks.append(B.Mark(second, total, thumb))
        return marks

    def _targets(self, conn, item_id: str, own, url: str, any_marks: bool) -> List[Tuple[str, str]]:
        """Every stream row of the item that has bookmarks, and the URL about to play; with
        neither, the direct-play URL, where a later play looks first."""
        targets = {(m.path, m.name) for m in own}
        if url:
            targets.add(B.kodi_file_key(url))
        elif not targets and any_marks:
            targets.add(B.kodi_file_key(self._for_kodi(B.direct_url(conn.server_url, item_id),
                                                 conn.verify_tls)))
        return sorted(targets)

    def _item(self, cid: str, item_id: str) -> Optional[B.BookmarkItem]:
        cached = self._items.get((cid, item_id))
        if cached is not None and self._monotonic() - cached[1] < ITEM_TTL:
            return cached[0]
        found = self._fetch(cid, [item_id])
        return found[0] if found else None

    def _fetch(self, cid: str, item_ids: List[str]) -> List[B.BookmarkItem]:
        if not item_ids:
            return []
        items = self._server_of(cid).bookmark_items(item_ids)
        now = self._monotonic()
        for item in items:
            self._items[(cid, item.item_id)] = (item, now)
        return items


class _Doc:
    """The server document, read once and written once per sync run."""

    def __init__(self, server) -> None:
        self._server = server
        self._prefs: Optional[Dict[str, frozenset]] = None
        self._dirty = False

    def _load(self) -> Dict[str, frozenset]:
        if self._prefs is None:
            self._prefs = dict(B.from_prefs(self._server.bookmark_prefs()))
        return self._prefs

    def get(self, key: str) -> frozenset:
        return frozenset(self._load().get(key, frozenset()))

    def put(self, key: str, seconds) -> None:
        self._load()[key] = frozenset(seconds)
        self._dirty = True

    def save(self) -> None:
        if self._dirty:
            self._server.set_bookmark_prefs(B.to_prefs(self._load()))
            self._dirty = False


def _seconds(marks) -> frozenset:
    return frozenset(int(m.seconds) for m in marks)
