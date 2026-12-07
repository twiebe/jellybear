"""Jellyfin API items to domain types."""
from __future__ import annotations

from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

from jellybear.adapters.jellyfin.artwork import ArtUrls
from jellybear.domain import dates
from jellybear.domain.errors import ItemError
from jellybear.domain.music import MUSIC_KINDS
from jellybear.domain.model import (
    ItemKind, ItemRef, MediaItem, Person, Segment, SegmentKind, ServerItem, Stream, UserData,
)

_TICKS = 10_000_000
_PERSON_KINDS = ("Actor", "Director", "Writer")
_SEGMENT_KINDS = {
    "Intro": SegmentKind.INTRO,
    "Recap": SegmentKind.RECAP,
    "Outro": SegmentKind.OUTRO,
    "Preview": SegmentKind.PREVIEW,
    "Commercial": SegmentKind.COMMERCIAL,
}
_STREAM_KINDS = {"Video": "video", "Audio": "audio", "Subtitle": "subtitle"}


def _seconds(ticks: Any) -> float:
    return (ticks or 0) / _TICKS


def _first(values: Any) -> str:
    return values[0] if values else ""


def _hdr(range_type: Optional[str]) -> str:
    value = (range_type or "").upper()
    if value.startswith("DOVI"):
        return "dolbyvision"
    if value.startswith("HDR10"):
        return "hdr10"
    if value == "HLG":
        return "hlg"
    return ""


def _trailer(raw: dict) -> str:
    trailers = raw.get("RemoteTrailers") or []
    url = (trailers[0].get("Url") if trailers else "") or ""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.endswith("youtube.com"):
        video = (parse_qs(parsed.query).get("v") or [""])[0]
    elif host == "youtu.be":
        video = parsed.path.lstrip("/")
    else:
        return url
    if not video:
        return url
    return "plugin://plugin.video.youtube/play/?video_id=" + video


def _aspect(stream: dict) -> float:
    ratio = stream.get("AspectRatio") or ""
    if ":" in ratio:
        try:
            num, den = ratio.split(":", 1)
            if float(den):
                return round(float(num) / float(den), 4)
        except ValueError:
            pass
    width, height = stream.get("Width") or 0, stream.get("Height") or 0
    return round(width / height, 4) if width and height else 0.0


def _streams(raw: dict, runtime: int) -> tuple:
    sources = raw.get("MediaSources") or []
    raw_streams = (sources[0].get("MediaStreams") if sources else None) or raw.get("MediaStreams") or []
    out = []
    for s in raw_streams:
        kind = _STREAM_KINDS.get(s.get("Type"))
        if not kind:
            continue
        is_video = kind == "video"
        out.append(Stream(
            kind=kind,
            codec=(s.get("Codec") or "").lower(),
            width=(s.get("Width") or 0) if is_video else 0,
            height=(s.get("Height") or 0) if is_video else 0,
            aspect=_aspect(s) if is_video else 0.0,
            duration=runtime,
            channels=s.get("Channels") or 0,
            language=s.get("Language") or "",
            hdr=_hdr(s.get("VideoRangeType")) if is_video else "",
        ))
    return tuple(out)


def to_user_data(raw_user_data: dict) -> UserData:
    raw = raw_user_data or {}
    return UserData(
        played=bool(raw.get("Played")),
        play_count=int(raw.get("PlayCount") or 0),
        position_seconds=_seconds(raw.get("PlaybackPositionTicks")),
        last_played=dates.parse(raw.get("LastPlayedDate")),
        favorite=bool(raw.get("IsFavorite")),
    )


def to_play_states(raw_items: Any) -> Dict[str, UserData]:
    """Item id -> play state of an /Items answer. An item whose user data is missing or
    cannot be read is left out: it is never reset to unplayed."""
    states = {}
    for raw in raw_items or []:
        try:
            if raw.get("Id") and raw.get("UserData") is not None:
                states[str(raw["Id"])] = to_user_data(raw["UserData"])
        except Exception:               # one odd item never fails the page
            continue
    return states


def to_segments(raw: List[dict]) -> List[Segment]:
    out = []
    for s in raw or []:
        kind = _SEGMENT_KINDS.get(s.get("Type"))
        if kind is None:
            continue
        out.append(Segment(kind, _seconds(s.get("StartTicks")), _seconds(s.get("EndTicks"))))
    return out


def _artists(raw: dict) -> tuple:
    names = [a.get("Name") for a in raw.get("ArtistItems") or []] or list(raw.get("Artists") or [])
    out: List[Person] = []
    for name in names:
        if name and name not in [p.name for p in out]:
            out.append(Person(name, "", "Artist", None))
    return tuple(out)


def to_media_item(raw: dict, connection_id: str, library_id: str, art: ArtUrls) -> MediaItem:
    try:
        kind = ItemKind(raw.get("Type"))
        item_id = raw["Id"]
    except (ValueError, KeyError) as error:
        raise ItemError("unsupported item: %r" % (error,)) from error
    if kind in MUSIC_KINDS:
        raise ItemError("music item %s: not a video item" % item_id)
    title = raw.get("Name") or ""
    runtime = int(_seconds(raw.get("RunTimeTicks") or raw.get("CumulativeRunTimeTicks")))
    premiere = dates.parse(raw.get("PremiereDate"))
    ids = {k.lower(): str(v) for k, v in (raw.get("ProviderIds") or {}).items() if v}
    people = tuple(
        Person(p.get("Name") or "", p.get("Role") or "", p["Type"], art.person(p))
        for p in raw.get("People") or [] if p.get("Type") in _PERSON_KINDS
    )
    is_musicvideo = kind is ItemKind.MUSIC_VIDEO
    if is_musicvideo:
        people += _artists(raw)
    studios = tuple(s["Name"] for s in raw.get("Studios") or [] if s.get("Name"))
    is_episode = kind is ItemKind.EPISODE
    is_season = kind is ItemKind.SEASON
    season_number = raw.get("ParentIndexNumber") if is_episode else (
        raw.get("IndexNumber") if is_season else None)
    created = dates.to_kodi(dates.parse(raw.get("DateCreated"))) or ""
    return MediaItem(
        ref=ItemRef(connection_id, item_id),
        kind=kind,
        library_id=library_id,
        etag=raw.get("Etag") or "",
        title=title,
        sort_title=raw.get("SortName") or title,
        original_title=raw.get("OriginalTitle") or "",
        plot=raw.get("Overview") or "",
        tagline=_first(raw.get("Taglines")),
        year=raw.get("ProductionYear") or None,
        premiered=premiere.strftime("%Y-%m-%d") if premiere else None,
        runtime_seconds=runtime,
        rating=raw.get("CommunityRating"),
        votes=int(raw.get("VoteCount") or 0),
        mpaa=raw.get("OfficialRating") or "",
        genres=tuple(raw.get("Genres") or ()),
        studios=studios,
        countries=tuple(raw.get("ProductionLocations") or ()),
        people=people,
        unique_ids=ids,
        artwork=art.for_item(raw),
        trailer=_trailer(raw),
        user_data=to_user_data(raw.get("UserData") or {}),
        series_id=raw.get("SeriesId") if (is_episode or is_season) else None,
        season_id=raw.get("SeasonId") if is_episode else None,
        season_number=season_number,
        episode_number=raw.get("IndexNumber") if is_episode else None,
        date_added=created,
        streams=_streams(raw, runtime),
        album=(raw.get("Album") or "") if is_musicvideo else "",
        track=raw.get("IndexNumber") if is_musicvideo else None,
    )


def _display_name(raw: dict) -> str:
    """What the error line calls an item: "Series: Name" for episodes and seasons."""
    name = _text(raw.get("Name"))
    series = _text(raw.get("SeriesName"))
    if raw.get("Type") in ("Episode", "Season") and series and name:
        return "%s: %s" % (series, name)
    return name or _text(raw.get("Id"))


def to_server_item(raw: Any, connection_id: str, library_id: str, art: ArtUrls) -> ServerItem:
    """``raw`` for the sync. Nothing of one item raises: an item that cannot be converted
    comes with its error, and with what of its id, kind and name could be read, so it is
    booked as failed alone."""
    if isinstance(raw, dict) and _kind(raw.get("Type")) in MUSIC_KINDS:
        from jellybear.adapters.jellyfin import music_dto     # music_dto builds on this module
        return music_dto.to_server_item(raw, connection_id, library_id, art)
    try:
        user_data = to_user_data(raw.get("UserData") or {})
        item: Optional[MediaItem] = to_media_item(raw, connection_id, library_id, art)
        error = ""
    except Exception as exc:        # one odd item never fails the batch
        user_data, item, error = None, None, str(exc) or type(exc).__name__
    if not isinstance(raw, dict):
        return ServerItem("", None, "", None, None, None, None, error)
    kind = item.kind if item is not None else _kind(raw.get("Type"))
    is_episode = kind is ItemKind.EPISODE
    return ServerItem(
        id=_text(raw.get("Id")),
        kind=kind,
        name=_display_name(raw),
        series_id=(_text(raw.get("SeriesId")) or None) if is_episode or kind is ItemKind.SEASON
        else None,
        season_id=(_text(raw.get("SeasonId")) or None) if is_episode else None,
        user_data=user_data,
        item=item,
        error=error,
    )


def _kind(value: Any) -> Optional[ItemKind]:
    try:
        return ItemKind(value)
    except (ValueError, TypeError):
        return None


def _text(value: Any) -> str:
    """A string field of a raw that may hold anything."""
    return value if isinstance(value, str) else ""
