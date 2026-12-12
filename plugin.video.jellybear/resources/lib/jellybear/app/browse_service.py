"""Browse listings for the plugin, served from a small cache. No DB writes."""
from __future__ import annotations

import re
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import replace
from typing import Callable, Dict, List, Optional, Tuple

from .. import log
from ..domain.browse import (
    BROWSE_TYPES, MEDIA_TYPE, Listing, content_of, listing_to_json, media_class,
    playlists_entry, view_entry,
)
from ..domain.errors import AuthRejected, ConnectionLost, ServerRefused
from ..ports.browse_source import BrowseSource
from ..ports.clock import Clock
from ..ports.playlist_types import PlaylistTypes

_LOG = log.get("app.browse")
_ID = r"[A-Za-z0-9_-]+"
_CHILDREN = re.compile(r"children/(%s)\Z" % _ID)
_PLAYLIST = re.compile(r"playlist/(%s)\Z" % _ID)
# one title, for the player when Kodi starts it by its URL alone (router._resolve_to_kodi)
_ITEM = re.compile(r"item/(%s)\Z" % _ID)

_PLAYLISTS = "playlists"
MAX_ENTRIES = 10000     # cache bound: entries over all listings, not listings (a folder is whole)
MAX_NAMES = 5000        # folder names remembered for the heading of their own listing
DOWN_SECONDS = 30.0     # a server that just failed answers "unreachable" at once this long
_UNTYPED = ("", "Unknown")  # playlists from before Jellyfin 10.8 (m3u) or made without a type
TYPE_READERS = 4        # first items of untyped playlists asked at the same time
TYPE_SECONDS = 10.0     # all of them, well inside the plugin's wait for a listing


class UnknownConnection(KeyError):
    """The connection id is not known."""


class BadBrowsePath(ValueError):
    """The path is not one browse serves."""


_Key = Tuple[str, str]


class BrowseService:
    def __init__(self, sources: Callable[[str], BrowseSource], clock: Clock, *,
                 ttl: float = 600.0, size: int = MAX_ENTRIES,
                 playlist_types: Optional[PlaylistTypes] = None) -> None:
        self._sources = sources
        self._types = playlist_types
        self._clock = clock
        self._ttl = ttl
        self._size = size                   # entries over all cached listings
        self._entries = 0
        self._lock = threading.Lock()       # guards the cache, generations and down marks only
        self._cache: "OrderedDict[_Key, Tuple[float, Listing]]" = OrderedDict()
        self._generation: Dict[str, int] = {}
        self._down: Dict[str, float] = {}   # connection id: monotonic time of its ConnectionLost
        self._epoch = 0                     # bumped by clear()
        # (connection id, item id): the name a listed folder had, for its own listing's heading
        self._names: "OrderedDict[_Key, str]" = OrderedDict()

    def listing(self, connection_id: str, path: str) -> Listing:
        children = _CHILDREN.match(path)
        playlist = _PLAYLIST.match(path)
        if _ITEM.match(path):
            return self._item(connection_id, _ITEM.match(path).group(1))
        if not (children or playlist or path in ("views", "playlists")):
            raise BadBrowsePath("bad browse path: %r" % (path,))
        # before the lookup: a source swapped in after it drops, and its old answer is not kept
        with self._lock:
            token = (self._epoch, self._generation.get(connection_id, 0))
        try:
            source = self._sources(connection_id)
        except KeyError as error:
            raise UnknownConnection(connection_id) from error
        key = (connection_id, path)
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
            result = self._fetch(source, connection_id, path, children, playlist)
            result = self._titled(source, connection_id, result, children or playlist)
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

    def _item(self, connection_id: str, item_id: str) -> Listing:
        """Uncached: read once per play, and its watched state must be the server's now."""
        try:
            source = self._sources(connection_id)
        except KeyError as error:
            raise UnknownConnection(connection_id) from error
        entries = source.item(item_id)
        return Listing(content_of(entries), tuple(entries))

    def _titled(self, source: BrowseSource, cid: str, result: Listing, match) -> Listing:
        """The listing with its folder's name; the names of the folders it lists are kept
        for theirs. A name never seen is asked of the server (a favourite or widget opens a
        folder without its parent); one it does not give leaves the heading to Kodi."""
        with self._lock:
            for entry in result.entries:
                if entry.folder and entry.title:
                    self._names[(cid, entry.item_id)] = entry.title
                    self._names.move_to_end((cid, entry.item_id))
            while len(self._names) > MAX_NAMES:
                self._names.popitem(last=False)
            title = self._names.get((cid, match.group(1)), "") if match else ""
        if match and not title:
            try:
                title = source.name(match.group(1))
            except (ConnectionLost, AuthRejected):
                raise
            except Exception as error:      # the listing without a heading
                _LOG.info("name of %s not read: %s", match.group(1), type(error).__name__)
        return Listing(result.content, result.entries, title or "")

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

    def _fetch(self, source: BrowseSource, cid: str, path: str, children, playlist) -> Listing:
        if children:
            entries = source.children(children.group(1))
            return Listing(content_of(entries), tuple(entries))
        if playlist:
            entries = source.playlist_items(playlist.group(1))
            return Listing(content_of(entries), tuple(entries))
        views = source.views()
        lists = self._typed(source, cid, _playlists(source, views))
        if path == "playlists":
            return Listing(content_of(lists), tuple(lists))
        entries = [view_entry(v, cid) for v in views
                   if v.collection_type in BROWSE_TYPES]
        if lists:
            counts: Dict[str, int] = {}
            for item in lists:
                kind = media_class(item.properties.get(MEDIA_TYPE, ""))
                counts[kind] = counts.get(kind, 0) + 1
            entries.append(playlists_entry(cid, len(lists), counts))
        return Listing(content_of(entries), tuple(entries))


    def _typed(self, source: BrowseSource, cid: str, lists: List) -> List:
        """The playlists, those the server sends without a media type typed by their first
        item. The server cannot be told the type afterwards, so it is kept in the profile."""
        if self._types is None:
            return lists
        types = self._types
        known: Dict[str, str] = {}
        ask: List[str] = []
        for entry in lists:
            if entry.properties.get(MEDIA_TYPE, "") in _UNTYPED:
                stored = types.get("%s/%s" % (cid, entry.item_id))
                if stored:
                    known[entry.item_id] = stored
                elif entry.item_id not in ask:
                    ask.append(entry.item_id)
        if ask:
            found = _first_types(source, ask)
            types.put({"%s/%s" % (cid, pid): kind for pid, kind in found.items()})
            known.update(found)
        if not known:
            return lists
        return [replace(e, properties=dict(e.properties, **{MEDIA_TYPE: known[e.item_id]}))
                if e.item_id in known and e.properties.get(MEDIA_TYPE, "") in _UNTYPED else e
                for e in lists]


def _first_types(source: BrowseSource, ids: List[str],
                 seconds: float = TYPE_SECONDS) -> Dict[str, str]:
    """Playlist id: media type of its first item; an empty playlist, a failed read and one
    not read within ``seconds`` are left out (asked again with the next listing)."""
    def read(pid: str) -> Tuple[str, str]:
        try:
            return pid, source.first_media_type(pid)
        except Exception as error:      # the playlist stays untyped and is shown
            _LOG.info("type of playlist %s not read: %s", pid, type(error).__name__)
            return pid, ""
    pool = ThreadPoolExecutor(max_workers=min(TYPE_READERS, len(ids)))
    try:
        futures = [pool.submit(read, pid) for pid in ids]
        done, late = wait(futures, timeout=seconds)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)     # a read under way runs out alone
    if late:
        _LOG.info("%d playlist types left for the next listing", len(late))
    pairs = [f.result() for f in done]
    return {pid: kind for pid, kind in pairs if kind not in _UNTYPED}


def _cost(listing: Listing) -> int:
    return max(1, len(listing.entries))     # an empty listing still takes a slot


def _playlists(source: BrowseSource, views) -> list:
    for view in views:
        if view.collection_type == _PLAYLISTS:
            return list(source.playlists(view.id))
    return []


def ipc_handler(service: BrowseService) -> Callable[[dict], dict]:
    def handle(request: dict) -> dict:
        cid, path = request.get("connection_id"), request.get("path")
        if not isinstance(cid, str) or not isinstance(path, str):
            return {"ok": False, "error": "bad request"}
        try:
            return {"ok": True, "listing": listing_to_json(service.listing(cid, path))}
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
