"""Jellyfin music items (artists, albums, songs) to domain types."""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from jellybear.adapters.jellyfin.artwork import ArtUrls
from jellybear.adapters.jellyfin.dto import _kind, _text, to_user_data
from jellybear.domain import dates
from jellybear.domain.errors import ItemError
from jellybear.domain.model import ItemKind, ItemRef, ServerItem
from jellybear.domain.music import MUSIC_KINDS, MusicItem

_TICKS = 10_000_000
MUSIC_TYPES = ("MusicArtist", "MusicAlbum", "Audio")
_MUSICBRAINZ = {"MusicBrainzArtist": "artist", "MusicBrainzAlbum": "album",
                "MusicBrainzReleaseGroup": "releasegroup", "MusicBrainzTrack": "track"}


def _names(raw: dict, items_key: str, plain_key: str) -> Tuple[str, ...]:
    """Names of ``items_key`` (a list of {Name, Id}), else of the ``plain_key`` fallback."""
    items = raw.get(items_key)
    if items:
        if not isinstance(items, list):
            raise ItemError("%s is not a list" % items_key)
        return tuple(i["Name"] for i in items if i.get("Name"))
    plain = raw.get(plain_key)
    if isinstance(plain, str):
        return (plain,) if plain else ()
    return tuple(n for n in plain or () if n)


def _audio(raw: dict) -> Tuple[int, int, int]:
    """Bitrate, sample rate and channels of the first media source."""
    sources = raw.get("MediaSources") or []
    if not sources:
        return 0, 0, 0
    streams = sources[0].get("MediaStreams") or []
    stream = next((s for s in streams if s.get("Type") == "Audio"), {})
    return (int(sources[0].get("Bitrate") or 0), int(stream.get("SampleRate") or 0),
            int(stream.get("Channels") or 0))


def _release_date(raw: dict, year: Optional[int]) -> Optional[str]:
    premiere = dates.parse(raw.get("PremiereDate"))
    if premiere:
        return premiere.strftime("%Y-%m-%d")
    return "%04d" % year if year else None


def to_music_item(raw: dict, connection_id: str, library_id: str, art: ArtUrls) -> MusicItem:
    try:
        kind = ItemKind(raw.get("Type"))
        item_id = raw["Id"]
    except (ValueError, KeyError) as error:
        raise ItemError("unsupported item: %r" % (error,)) from error
    if kind not in MUSIC_KINDS:
        raise ItemError("not a music item: %s" % kind.value)
    title = raw.get("Name") or ""
    is_song = kind is ItemKind.AUDIO
    album_artists = _names(raw, "AlbumArtists", "AlbumArtist")
    if kind is ItemKind.MUSIC_ARTIST:
        artists = (title,)
    elif is_song:
        artists = _names(raw, "ArtistItems", "Artists")
    else:
        artists = album_artists
    year = raw.get("ProductionYear") or None
    brainz: Dict[str, str] = {}
    for key, value in (raw.get("ProviderIds") or {}).items():
        if value and key in _MUSICBRAINZ:
            brainz[_MUSICBRAINZ[key]] = str(value)
    bitrate, sample_rate, channels = _audio(raw)
    return MusicItem(
        ref=ItemRef(connection_id, item_id),
        kind=kind,
        library_id=library_id,
        etag=raw.get("Etag") or "",
        title=title,
        sort_title=raw.get("SortName") or title,
        plot=raw.get("Overview") or "",
        year=year,
        release_date=_release_date(raw, year),
        runtime_seconds=int((raw.get("RunTimeTicks") or 0) / _TICKS),
        rating=raw.get("CommunityRating"),
        genres=tuple(raw.get("Genres") or ()),
        artists=artists,
        album_artists=album_artists if is_song else (),
        album_id=(raw.get("AlbumId") or None) if is_song else None,
        album_title=(raw.get("Album") or "") if is_song else "",
        track=raw.get("IndexNumber") if is_song else None,
        disc=raw.get("ParentIndexNumber") if is_song else None,
        musicbrainz=brainz,
        artwork=art.music(raw),
        user_data=to_user_data(raw.get("UserData") or {}),
        date_added=dates.to_kodi(dates.parse(raw.get("DateCreated"))) or "",
        bitrate=bitrate,
        sample_rate=sample_rate,
        channels=channels,
    )


def _name(raw: dict) -> str:
    """What the error line calls an item: "Album: Song" for a song with an album."""
    name = _text(raw.get("Name"))
    album = _text(raw.get("Album"))
    if raw.get("Type") == "Audio" and album and name:
        return "%s: %s" % (album, name)
    return name or _text(raw.get("Id"))


def to_server_item(raw: Any, connection_id: str, library_id: str, art: ArtUrls) -> ServerItem:
    """Like ``dto.to_server_item``: nothing of one item raises."""
    try:
        user_data = to_user_data(raw.get("UserData") or {})
        item: Optional[MusicItem] = to_music_item(raw, connection_id, library_id, art)
        error = ""
    except Exception as exc:        # one odd item never fails the batch
        user_data, item, error = None, None, str(exc) or type(exc).__name__
    if not isinstance(raw, dict):
        return ServerItem("", None, "", None, None, None, None, error)
    kind = item.kind if item is not None else _kind(raw.get("Type"))
    return ServerItem(
        id=_text(raw.get("Id")),
        kind=kind,
        name=_name(raw),
        series_id=None,
        season_id=None,
        user_data=user_data,
        item=item,
        error=error,
        album_id=(_text(raw.get("AlbumId")) or None) if kind is ItemKind.AUDIO else None,
    )
