"""Deleting a title on the server from Kodi's context menu: what may be offered.

The server decides who may delete what (the item's CanDelete, from the user's policy and
the library), and it removes the files. A folder (series, season, album) goes with all its
titles.
"""
from __future__ import annotations

from dataclasses import dataclass

# Kodi media types that can be offered; an artist or a set is left out
KINDS = frozenset(("movie", "episode", "season", "tvshow", "musicvideo", "video", "song",
                   "album"))
FOLDERS = frozenset(("season", "tvshow", "album"))
SONG_FOLDERS = frozenset(("album",))


def offered(kodi_type: str) -> bool:
    return kodi_type in KINDS


@dataclass(frozen=True)
class Target:
    """What the server says about one item before it is deleted. ``count``: the titles a
    folder holds (episodes, songs), 0 for a single title."""
    title: str
    can_delete: bool
    count: int = 0
