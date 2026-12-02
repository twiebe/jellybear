"""Music rows of the mapping: which Kodi database a row lives in."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple

from .model import ItemKind, ItemRef, UserData

KODI_DBS = ("video", "music")
MUSIC_KODI_TYPES = frozenset(("artist", "album", "song"))


def kodi_db_of(kodi_type: str) -> str:
    """The Kodi database a row of ``kodi_type`` lives in: "music" for artist, album and
    song, "video" for every other type (movie, tvshow, season, episode, set, musicvideo)."""
    return "music" if kodi_type in MUSIC_KODI_TYPES else "video"


MUSIC_KINDS = frozenset((ItemKind.MUSIC_ARTIST, ItemKind.MUSIC_ALBUM, ItemKind.AUDIO))


@dataclass(frozen=True)
class MusicItem:
    ref: ItemRef
    kind: ItemKind                 # one of MUSIC_KINDS
    library_id: str
    etag: str
    title: str
    sort_title: str
    plot: str                      # artist biography, album review, song comment
    year: Optional[int]
    release_date: Optional[str]    # "YYYY-MM-DD", else "YYYY", else None
    runtime_seconds: int
    rating: Optional[float]
    genres: Tuple[str, ...]
    artists: Tuple[str, ...]       # song: its artists; album: its album artists; artist: (title,)
    album_artists: Tuple[str, ...]  # song: its album's artists; else ()
    album_id: Optional[str]        # song: Jellyfin AlbumId
    album_title: str               # song: album name; else ""
    track: Optional[int]
    disc: Optional[int]
    musicbrainz: Dict[str, str]    # keys "artist", "album", "releasegroup", "track"
    artwork: Dict[str, str]        # Kodi art type -> URL, ready for Kodi (verifypeer included)
    user_data: UserData
    date_added: str                # Kodi date text
    bitrate: int                   # bit/s
    sample_rate: int
    channels: int
