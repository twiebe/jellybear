"""Shared domain types."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import TYPE_CHECKING, Dict, Optional, Tuple, Union

if TYPE_CHECKING:
    from .music import MusicItem


class Mode(Enum):
    SYNC = "sync"
    BROWSE = "browse"
    OFF = "off"


class ItemKind(Enum):
    MOVIE = "Movie"
    MUSIC_VIDEO = "MusicVideo"
    SERIES = "Series"
    SEASON = "Season"
    EPISODE = "Episode"
    BOXSET = "BoxSet"
    MUSIC_ARTIST = "MusicArtist"
    MUSIC_ALBUM = "MusicAlbum"
    AUDIO = "Audio"


class SegmentKind(Enum):
    INTRO = "intro"
    RECAP = "recap"
    OUTRO = "outro"
    PREVIEW = "preview"
    COMMERCIAL = "commercial"


class SegmentMode(Enum):
    BUTTON = "button"
    SKIP = "skip"
    NOTHING = "nothing"


@dataclass(frozen=True)
class Connection:
    id: str
    server_id: str
    server_url: str
    server_name: str
    user_id: str
    user_name: str
    verify_tls: bool
    device_id: str
    name: str = ""      # the user's name for it; "" is the automatic one


@dataclass(frozen=True)
class Library:
    id: str
    name: str
    collection_type: str  # "movies" | "tvshows" | ...


@dataclass(frozen=True)
class LibraryChoice:
    server_id: str
    library_id: str
    connection_id: str
    mode: Mode


@dataclass(frozen=True)
class ItemRef:
    connection_id: str
    item_id: str


@dataclass(frozen=True)
class UserData:
    played: bool
    play_count: int
    position_seconds: float
    last_played: Optional[datetime]
    favorite: bool


# a failed item "keeps failing" from this many tries on (shown to the user)
FAILED_SHOWN_TRIES = 2


# how long a catch-up leaves a failed item alone after its last try, by its tries (the
# last applies from there on); "Erneut versuchen" retries all at once
RETRY_AFTER = (timedelta(0), timedelta(minutes=15), timedelta(hours=1), timedelta(hours=6))


@dataclass(frozen=True)
class FailedItem:
    ref: ItemRef
    name: str
    library_id: str
    error: str
    tries: int
    last_try: Optional[datetime] = field(default=None, compare=False)

    def retry_due(self, now: datetime) -> bool:
        """Whether a catch-up at ``now`` tries the item again. A last try in the future
        (a clock set back) is due."""
        if self.last_try is None or self.last_try > now:
            return True
        wait = RETRY_AFTER[min(max(self.tries, 1), len(RETRY_AFTER)) - 1]
        return now - self.last_try >= wait


@dataclass(frozen=True)
class QueuedUserData:
    ref: ItemRef
    played: Optional[bool]  # None: only the resume point was reset
    play_count: int
    queued_at: datetime     # position is always 0 (a reset)


@dataclass(frozen=True)
class Person:
    name: str
    role: str
    kind: str  # Actor | Director | Writer | Artist
    thumb: Optional[str]


@dataclass(frozen=True)
class Stream:
    kind: str  # video | audio | subtitle
    codec: str
    width: int
    height: int
    aspect: float
    duration: int
    channels: int
    language: str
    hdr: str


@dataclass(frozen=True)
class MediaItem:
    ref: ItemRef
    kind: ItemKind
    library_id: str
    etag: str
    title: str
    sort_title: str
    original_title: str
    plot: str
    tagline: str
    year: Optional[int]
    premiered: Optional[str]
    runtime_seconds: int
    rating: Optional[float]
    votes: int
    mpaa: str
    genres: Tuple[str, ...]
    studios: Tuple[str, ...]
    countries: Tuple[str, ...]
    people: Tuple[Person, ...]
    unique_ids: Dict[str, str]
    artwork: Dict[str, str]
    trailer: str
    user_data: UserData
    series_id: Optional[str]
    season_id: Optional[str]
    season_number: Optional[int]
    episode_number: Optional[int]
    date_added: str
    streams: Tuple[Stream, ...]
    album: str = ""
    track: Optional[int] = None


@dataclass(frozen=True)
class KodiRef:
    kodi_type: str
    kodi_id: int
    file_id: Optional[int]
    path_id: Optional[int]


# The one order in which Kodi rows are removed: children before parents. Music comes after
# every video type, so a chunk with both switches the routed store once (M8).
REMOVE_RANK = {"episode": 0, "season": 1, "tvshow": 2, "movie": 3, "musicvideo": 3, "set": 4,
               "song": 5, "album": 6, "artist": 7}


def removal_rank(kodi_type: str) -> int:
    return REMOVE_RANK.get(kodi_type, 3)


@dataclass(frozen=True)
class Segment:
    kind: SegmentKind
    start: float
    end: float


DIRECT = "DirectStream"
TRANSCODE = "Transcode"


@dataclass(frozen=True)
class PlaySource:
    """What Kodi opens to play an item: the stream and external subtitle URLs, ready for
    Kodi (credentials and Kodi's protocol options included), and the server's play session.
    ``method`` is DIRECT or TRANSCODE."""
    url: str
    subtitles: Tuple[str, ...]
    play_session_id: str
    method: str
    media_source_id: str


@dataclass(frozen=True)
class ServerItem:
    """One item as the server lists it for the sync. ``item`` is None when it could not be
    read (``error`` says why); the rest is there all the same, for placing the item and
    for the failure list.

    ``kind`` is None for a type Jellybear does not know; ``name`` is what a failure line
    calls the item ("Series: Name" for episodes and seasons); ``series_id`` is set for
    episodes and seasons, ``season_id`` for episodes."""
    id: str
    kind: Optional[ItemKind]
    name: str
    series_id: Optional[str]
    season_id: Optional[str]
    user_data: Optional[UserData]   # None when the item could not be read
    item: Optional[Union[MediaItem, "MusicItem"]]
    error: str = ""
    album_id: Optional[str] = None

    @property
    def parent_ids(self) -> Tuple[str, ...]:
        """The series and season an episode or season hangs on, or the album of a song."""
        return tuple(i for i in (self.series_id, self.season_id, self.album_id) if i)
