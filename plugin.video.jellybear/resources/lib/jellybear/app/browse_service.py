"""Browse listings for the plugin, served from a small cache. No DB writes."""
from __future__ import annotations

import re
import threading
from collections import OrderedDict
from typing import Callable, Dict, Tuple

from .. import log
from ..domain.browse import (
    BROWSE_TYPES, PAGE_SIZE, Listing, content_of, listing_to_json,
    playlists_entry, view_entry,
)
from ..domain.errors import AuthRejected, ConnectionLost, ServerRefused
from ..ports.browse_source import BrowseSource
from ..ports.clock import Clock

_LOG = log.get("app.browse")
_ID = r"[A-Za-z0-9_-]+"
_CHILDREN = re.compile(r"children/(%s)\Z" % _ID)
_PLAYLIST = re.compile(r"playlist/(%s)\Z" % _ID)

_PLAYLISTS = "playlists"
MAX_ENTRIES = 5000      # cache bound: entries over all listings, not listings
DOWN_SECONDS = 30.0     # a server that just failed answers "unreachable" at once this long


class UnknownConnection(KeyError):
    """The connection id is not known."""


class BadBrowsePath(ValueError):
    """The path or start is not one browse serves."""


_Key = Tuple[str, str, int]


class BrowseService:
    def __init__(self, sources: Callable[[str], BrowseSource], clock: Clock, *,
                 ttl: float = 600.0, size: int = MAX_ENTRIES) -> None:
        self._sources = sources
        self._clock = clock
        self._ttl = ttl
        self._size = size                   # entries over all cached listings
        self._entries = 0
        self._lock = threading.Lock()       # guards the cache, generations and down marks only
        self._cache: "OrderedDict[_Key, Tuple[float, Listing]]" = OrderedDict()
        self._generation: Dict[str, int] = {}
        self._down: Dict[str, float] = {}   # connection id: monotonic time of its ConnectionLost
        self._epoch = 0                     # bumped by clear()

    def listing(self, connection_id: str, path: str, start: int = 0) -> Listing:
        children = _CHILDREN.match(path)
        playlist = _PLAYLIST.match(path)
        if start < 0 or (start != 0 and not children) or not (
                children or playlist or path in ("views", "playlists")):
            raise BadBrowsePath("bad browse path: %r start %r" % (path, start))
        # before the lookup: a source swapped in after it drops, and its old answer is not kept
        with self._lock:
            token = (self._epoch, self._generation.get(connection_id, 0))
        try:
            source = self._sources(connection_id)
        except KeyError as error:
            raise UnknownConnection(connection_id) from error
        key = (connection_id, path, start)
        with self._lock:
            now = self._clock.monotonic()
            hit = self._cache.get(key)
            if hit is not None:
                if now - hit[0] < self._ttl:
                    self._cache.move_to_end(key)
                    return hit[1]
                self._forget(key)
            lost = self._down.get(connection_id)
            if lost is not None and now - lost < DOWN_SECONDS:
                raise ConnectionLost("down a moment ago")
        try:
            result = self._fetch(source, connection_id, path, start, children, playlist)
        except ConnectionLost:
            with self._lock:
                if token == (self._epoch, self._generation.get(connection_id, 0)):
                    self._down[connection_id] = self._clock.monotonic()
            raise
        with self._lock:
            # a drop() or clear() during the fetch makes this answer stale: hand it out, do not keep it
            # one listing over the bound alone is handed out, not kept: it would push out
            # every other listing and stay resident until the next insert
            if token == (self._epoch, self._generation.get(connection_id, 0)) \
                    and _cost(result) <= self._size:
                now = self._clock.monotonic()
                for old in [k for k, (at, _) in self._cache.items() if now - at >= self._ttl]:
                    self._forget(old)
                if key in self._cache:
                    self._forget(key)
                self._cache[key] = (now, result)
                self._entries += _cost(result)
                while self._entries > self._size:
                    self._forget(next(iter(self._cache)))
        return result

    def drop(self, connection_id: str) -> None:
        with self._lock:
            self._generation[connection_id] = self._generation.get(connection_id, 0) + 1
            self._down.pop(connection_id, None)
            for key in [k for k in self._cache if k[0] == connection_id]:
                self._forget(key)

    def drop_item(self, connection_id: str, item_id: str) -> None:
        """Play state of one item changed: drop the connection's listings that hold it.
        The others stay. A fetch under way may predate the change, whether or not it would
        hold the item, so none of them is kept."""
        if not item_id:
            return
        with self._lock:
            self._generation[connection_id] = self._generation.get(connection_id, 0) + 1
            hit = [k for k, (_, listing) in self._cache.items()
                   if k[0] == connection_id and any(e.item_id == item_id for e in listing.entries)]
            for key in hit:
                self._forget(key)

    def clear(self) -> None:
        with self._lock:
            self._epoch += 1
            self._cache.clear()
            self._entries = 0
            self._down.clear()

    def _forget(self, key: _Key) -> None:
        """Remove one listing and its entries from the count. The caller holds the lock."""
        self._entries -= _cost(self._cache.pop(key)[1])

    @staticmethod
    def _fetch(source: BrowseSource, cid: str, path: str, start: int, children, playlist) -> Listing:
        if children:
            entries, total = source.children(children.group(1), start, PAGE_SIZE)
            more = start + PAGE_SIZE
            return Listing(content_of(entries), tuple(entries), more if more < total else None)
        if playlist:
            entries = source.playlist_items(playlist.group(1))
            return Listing(content_of(entries), tuple(entries))
        views = source.views()
        if path == "playlists":
            lists = _playlists(source, views)
            return Listing(content_of(lists), tuple(lists))
        entries = [view_entry(v, cid) for v in views
                   if v.collection_type in BROWSE_TYPES]
        lists = _playlists(source, views)
        if lists:
            entries.append(playlists_entry(cid, len(lists)))
        return Listing(content_of(entries), tuple(entries))


def _cost(listing: Listing) -> int:
    return max(1, len(listing.entries))     # an empty listing still takes a slot


def _playlists(source: BrowseSource, views) -> list:
    for view in views:
        if view.collection_type == _PLAYLISTS:
            return list(source.playlists(view.id))
    return []


def ipc_handler(service: BrowseService) -> Callable[[dict], dict]:
    def handle(request: dict) -> dict:
        cid, path, start = request.get("connection_id"), request.get("path"), request.get("start", 0)
        if (not isinstance(cid, str) or not isinstance(path, str) or isinstance(start, bool)
                or not isinstance(start, int) or start < 0):
            return {"ok": False, "error": "bad request"}
        try:
            return {"ok": True, "listing": listing_to_json(service.listing(cid, path, start))}
        except BadBrowsePath:
            return {"ok": False, "error": "bad request"}
        except UnknownConnection:
            return {"ok": False, "error": "unknown connection"}
        except (ConnectionLost, AuthRejected):
            return {"ok": False, "error": "unreachable"}
        except ServerRefused as exc:
            _LOG.warning("browse %s refused with status %s", path, exc.status)
            return {"ok": False, "error": "refused"}
        except Exception:       # a bug must not kill the IPC answer
            _LOG.exception("browse %s failed", path)
            return {"ok": False, "error": "refused"}
    return handle
