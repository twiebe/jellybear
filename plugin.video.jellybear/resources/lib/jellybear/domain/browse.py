"""Browse mode's shared types: one list entry, one listing, and how a listing travels."""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, replace
from typing import Dict, Iterable, Optional, Tuple

from jellybear.domain.model import Library, Stream

PAGE_SIZE = 200
BROWSE_TYPES = ("movies", "tvshows", "music", "musicvideos", "homevideos", "")   # "" = mixed content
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
    title: str = ""                 # the folder's name, "" when unknown


def content_of(entries: Iterable[BrowseEntry]) -> str:
    """The Kodi container content: the most common media (the first seen wins a tie); plain
    folders give ``files``."""
    counts = Counter(_CONTENT.get(e.media) or ("files" if e.folder and not e.media else "videos")
                     for e in entries)
    return counts.most_common(1)[0][0] if counts else "videos"


# Properties the router reads to show only the playlists that fit the chosen libraries.
# They are not Kodi names; an answer without them (an older service) is not filtered.
COLLECTION_TYPE = "jb_collection_type"      # of a view entry
MEDIA_TYPE = "jb_media_type"                # of a playlist entry: Jellyfin MediaType
_COUNT_KEYS = {"audio": "jb_count_audio", "video": "jb_count_video", "other": "jb_count_other"}
_VIDEO_COLLECTIONS = ("movies", "tvshows", "musicvideos", "homevideos", "")


def view_entry(library: Library, connection_id: str) -> BrowseEntry:
    return BrowseEntry(connection_id, library.id, "CollectionFolder", library.name, True, "",
                       {}, (0.0, 0.0), {}, (), {COLLECTION_TYPE: library.collection_type})


def media_class(media_type: str) -> str:
    return {"Audio": "audio", "Video": "video"}.get(media_type, "other")


def playlists_entry(connection_id: str, count: int,
                    by_media: Optional[Dict[str, int]] = None) -> BrowseEntry:
    props = {"count": str(count)}
    if by_media is not None:
        props.update({key: str(by_media.get(name, 0)) for name, key in _COUNT_KEYS.items()})
    return BrowseEntry(connection_id, "playlists", "Playlists", "Playlists", True, "",
                       {}, (0.0, 0.0), {}, (), props)


def chosen_kinds(views: Iterable[BrowseEntry], chosen) -> Optional[Tuple[bool, bool, bool]]:
    """(music, video, any) of the chosen view entries; None when a view carries no collection
    type (an older service answered): then nothing is filtered."""
    music = video = anything = False
    for view in views:
        if view.kind != "CollectionFolder":
            continue
        if COLLECTION_TYPE not in view.properties:
            return None
        if view.item_id in chosen:
            kind = view.properties[COLLECTION_TYPE]
            anything = True
            music = music or kind == "music"
            video = video or kind in _VIDEO_COLLECTIONS
    return music, video, anything


def _fits(media: str, kinds: Tuple[bool, bool, bool]) -> bool:
    music, video, anything = kinds
    return music if media == "audio" else video if media == "video" else anything


def fitting_playlists(entry: BrowseEntry, kinds) -> Optional[BrowseEntry]:
    """The root's playlists entry with its count of the fitting playlists, None when none fit;
    unchanged when it carries no counts or ``kinds`` is None."""
    if kinds is None or _COUNT_KEYS["audio"] not in entry.properties:
        return entry
    total = sum(int(entry.properties.get(key) or 0) for name, key in _COUNT_KEYS.items()
                if _fits(name, kinds))
    if not total:
        return None
    return replace(entry, properties=dict(entry.properties, count=str(total)))


def fitting_items(entries: Iterable[BrowseEntry], kinds) -> list:
    """The playlists of the folder that fit; one without a media type property is kept."""
    if kinds is None:
        return list(entries)
    return [e for e in entries
            if MEDIA_TYPE not in e.properties or _fits(media_class(e.properties[MEDIA_TYPE]), kinds)]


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
    return json.dumps({"content": listing.content, "title": listing.title,
                       "entries": [_entry_dict(e) for e in listing.entries]})


def listing_from_json(text: str) -> Listing:
    data = json.loads(text)
    return Listing(data["content"], tuple(_entry_from(e) for e in data["entries"]),
                   data.get("title") or "")
