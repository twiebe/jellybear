"""Fake BrowseSource for browse service tests."""
from __future__ import annotations

import threading
from typing import Dict, List, Optional, Tuple

from jellybear.domain.browse import BrowseEntry
from jellybear.domain.model import Library


def make_entry(item_id: str, folder: bool = False, connection_id: str = "c1") -> BrowseEntry:
    return BrowseEntry(connection_id, item_id, "Folder" if folder else "Movie", item_id, folder,
                       "" if folder else "movie", {}, (0.0, 0.0), {}, (), {})


class FakeBrowseSource:
    def __init__(self, libraries: Optional[List[Library]] = None, total: int = 0,
                 playlists: Optional[List[BrowseEntry]] = None,
                 playlist_items: Optional[List[BrowseEntry]] = None) -> None:
        self.libraries = libraries if libraries is not None else []
        self.total = total
        self._playlists = playlists or []
        self._playlist_items = playlist_items or []
        self.calls: List[tuple] = []
        self.error: Optional[Exception] = None
        self.entered: Optional[threading.Event] = None   # set when a call starts
        self.gate: Optional[threading.Event] = None      # a call waits for it

    def _enter(self, *call) -> None:
        self.calls.append(call)
        if self.entered:
            self.entered.set()
        if self.gate:
            self.gate.wait(5)
        if self.error:
            raise self.error

    def views(self) -> List[Library]:
        self._enter("views")
        return list(self.libraries)

    def children(self, parent_id: str, start: int, limit: int) -> Tuple[List[BrowseEntry], int]:
        self._enter("children", parent_id, start, limit)
        stop = min(start + limit, self.total)
        return [make_entry("%s-%d" % (parent_id, i)) for i in range(start, stop)], self.total

    def playlists(self, view_id: str) -> List[BrowseEntry]:
        self._enter("playlists", view_id)
        return list(self._playlists)

    def playlist_items(self, playlist_id: str) -> List[BrowseEntry]:
        self._enter("playlist_items", playlist_id)
        return list(self._playlist_items)


def sources_of(mapping: Dict[str, FakeBrowseSource]):
    return lambda cid: mapping[cid]
