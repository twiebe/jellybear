"""Browse mode's shared types: one list entry, one listing, and how a listing travels."""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from typing import Dict, Iterable, Optional, Tuple

from jellybear.domain.model import Library, Stream

PAGE_SIZE = 200
BROWSE_TYPES = ("movies", "tvshows", "music", "musicvideos", "")   # "" = mixed content
HIDDEN_TYPES = ("playlists",)

_CONTENT = {
    "movie": "movies", "set": "movies", "tvshow": "tvshows", "season": "seasons",
    "episode": "episodes", "musicvideo": "musicvideos", "song": "songs", "album": "albums",
    "artist": "artists", "video": "videos",
}


@dataclass(frozen=True)
class BrowseEntry:
    connection_id: str
    item_id: str
    kind: str                       # Jellyfin Type, or "Playlists" for a connection's playlists folder
    title: str
    folder: bool
    media: str                      # Kodi mediatype, "" for none
    info: Dict[str, object]
    resume: Tuple[float, float]     # position, total seconds
    art: Dict[str, str]
    streams: Tuple[Stream, ...]
    properties: Dict[str, str]      # episode counts of a folder


@dataclass(frozen=True)
class Listing:
    content: str
    entries: Tuple[BrowseEntry, ...]
    next_start: Optional[int] = None    # where the next page starts; None on the last page


def content_of(entries: Iterable[BrowseEntry]) -> str:
    """The Kodi container content: the most common media (the first seen wins a tie); plain
    folders give ``files``."""
    counts = Counter(_CONTENT.get(e.media) or ("files" if e.folder and not e.media else "videos")
                     for e in entries)
    return counts.most_common(1)[0][0] if counts else "videos"


def view_entry(library: Library, connection_id: str) -> BrowseEntry:
    return BrowseEntry(connection_id, library.id, "CollectionFolder", library.name, True, "",
                       {}, (0.0, 0.0), {}, (), {})


def playlists_entry(connection_id: str, count: int) -> BrowseEntry:
    return BrowseEntry(connection_id, "playlists", "Playlists", "Playlists", True, "",
                       {}, (0.0, 0.0), {}, (), {"count": str(count)})


def _entry_dict(entry: BrowseEntry) -> dict:
    return {
        "connection_id": entry.connection_id, "item_id": entry.item_id, "kind": entry.kind,
        "title": entry.title, "folder": entry.folder, "media": entry.media, "info": entry.info,
        "resume": list(entry.resume), "art": entry.art,
        "streams": [vars(s) for s in entry.streams], "properties": entry.properties,
    }


def _entry_from(data: dict) -> BrowseEntry:
    return BrowseEntry(
        data["connection_id"], data["item_id"], data["kind"], data["title"], data["folder"],
        data["media"], data["info"], (data["resume"][0], data["resume"][1]), data["art"],
        tuple(Stream(**s) for s in data["streams"]), data["properties"])


def listing_to_json(listing: Listing) -> str:
    return json.dumps({"content": listing.content, "next_start": listing.next_start,
                       "entries": [_entry_dict(e) for e in listing.entries]})


def listing_from_json(text: str) -> Listing:
    data = json.loads(text)
    return Listing(data["content"], tuple(_entry_from(e) for e in data["entries"]),
                   data["next_start"])
