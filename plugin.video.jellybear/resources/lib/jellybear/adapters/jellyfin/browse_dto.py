"""Jellyfin items to browse entries."""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from jellybear.adapters.jellyfin import dto
from jellybear.adapters.jellyfin.artwork import ArtUrls
from jellybear.domain import dates
from jellybear.domain.browse import MEDIA_TYPE, BrowseEntry
from jellybear.domain.errors import ItemError
from jellybear.domain.model import Stream

_MEDIA = {
    "Movie": "movie", "Series": "tvshow", "Season": "season", "Episode": "episode",
    "BoxSet": "set", "MusicVideo": "musicvideo", "Audio": "song", "MusicAlbum": "album",
    "MusicArtist": "artist", "Video": "video",
}
_COUNTED = ("Series", "Season", "BoxSet")
_STREAM_KINDS = {"Video": "video", "Audio": "audio", "Subtitle": "subtitle"}
_DTS_PROFILES = (("DTS-HD MA", "dtshd_ma"), ("DTS-HD HRA", "dtshd_hra"))
# the scraper id Kodi takes as the item's own: as its scrapers have it, the rest as found
_ID_ORDER = ("imdb", "tmdb", "tvdb")
_ID_FIRST = {"Series": ("tvdb", "tmdb", "imdb"), "Season": ("tvdb", "tmdb", "imdb"),
             "Episode": ("tvdb", "tmdb", "imdb")}


def _codec(stream: dict) -> str:
    codec = (stream.get("Codec") or "").lower()
    if codec == "dts":
        profile = stream.get("Profile") or ""
        for prefix, name in _DTS_PROFILES:
            if profile.startswith(prefix):
                return name
    return codec


def _streams(raw: dict, runtime: int) -> tuple:
    sources = raw.get("MediaSources") or []
    found = (sources[0].get("MediaStreams") if sources else None) or raw.get("MediaStreams") or []
    out = []
    for s in found:
        kind = _STREAM_KINDS.get(s.get("Type"))
        if not kind:
            continue
        is_video = kind == "video"
        out.append(Stream(
            kind=kind,
            codec=_codec(s),
            width=(s.get("Width") or 0) if is_video else 0,
            height=(s.get("Height") or 0) if is_video else 0,
            aspect=dto._aspect(s) if is_video else 0.0,
            duration=runtime,
            channels=s.get("Channels") or 0,
            language=s.get("Language") or "",
            hdr=dto._hdr(s.get("VideoRangeType")) if is_video else "",
        ))
    return tuple(out)


def _counts(raw: dict) -> Dict[str, str]:
    total = raw.get("RecursiveItemCount")
    if raw.get("Type") not in _COUNTED or total is None:
        return {}
    props = {"TotalEpisodes": str(total), "NumEpisodes": str(total)}
    if raw.get("Type") == "Series" and raw.get("ChildCount") is not None:
        props["TotalSeasons"] = str(raw["ChildCount"])
    unplayed = (raw.get("UserData") or {}).get("UnplayedItemCount")
    if unplayed is not None:
        props["WatchedEpisodes"] = str(max(total - unplayed, 0))
        props["UnWatchedEpisodes"] = str(unplayed)
    return props


def _ids(raw: dict, kind: Optional[str]) -> Tuple[Dict[str, str], str]:
    """The provider ids, lower-case names, and the one Kodi takes as the item's default."""
    ids = {str(k).lower(): str(v) for k, v in (raw.get("ProviderIds") or {}).items()
           if k and v}
    first = next((k for k in _ID_FIRST.get(kind or "", _ID_ORDER) if k in ids), "")
    return ids, first or (sorted(ids)[0] if ids else "")


def _people(raw: dict, art: ArtUrls) -> Dict[str, list]:
    """Cast (name, role, thumb) in the server's order, directors and writers by name."""
    cast: List[list] = []
    directors: List[str] = []
    writers: List[str] = []
    for p in raw.get("People") or []:
        name = p.get("Name") or ""
        if not name:
            continue
        kind = p.get("Type")
        if kind == "Actor":
            cast.append([name, p.get("Role") or "", art.person(p) or ""])
        elif kind == "Director" and name not in directors:
            directors.append(name)
        elif kind == "Writer" and name not in writers:
            writers.append(name)
    found = {"cast": cast, "director": directors, "writer": writers}
    return {k: v for k, v in found.items() if v}


def _info(raw: dict, kind: Optional[str], runtime: int) -> Dict[str, object]:
    user = raw.get("UserData") or {}
    premiered = dates.parse(raw.get("PremiereDate"))
    is_episode, is_season = kind == "Episode", kind == "Season"
    artists = raw.get("Artists") or []
    values: Dict[str, object] = {
        "plot": raw.get("Overview"),
        "year": raw.get("ProductionYear"),
        "premiered": premiered.strftime("%Y-%m-%d") if premiered else None,
        "genres": list(raw.get("Genres") or []),
        "studios": [s["Name"] for s in raw.get("Studios") or [] if s.get("Name")],
        "mpaa": raw.get("OfficialRating"),
        "rating": raw.get("CommunityRating"),
        "duration": runtime or None,
        "tvshowtitle": raw.get("SeriesName") if is_episode or is_season else None,
        "season": raw.get("ParentIndexNumber") if is_episode else (
            raw.get("IndexNumber") if is_season else None),
        "episode": raw.get("IndexNumber") if is_episode else None,
        "artist": (artists[0] if artists else None) or raw.get("AlbumArtist"),
        "album": raw.get("Album"),
        "tracknumber": raw.get("IndexNumber") if kind == "Audio" else None,
        "lastplayed": dates.to_kodi(dates.parse(user.get("LastPlayedDate"))),
        "dateadded": dates.to_kodi(dates.parse(raw.get("DateCreated"))),
        "originaltitle": raw.get("OriginalTitle"),
        "tagline": dto._first(raw.get("Taglines")),
        "tag": list(raw.get("Tags") or []),
        "country": list(raw.get("ProductionLocations") or []),
        "votes": int(raw.get("VoteCount") or 0) or None,
        "trailer": dto._trailer(raw),
    }
    ids, default = _ids(raw, kind)
    if ids:
        values["uniqueids"] = ids
        values["uniqueid_default"] = default
    info = {k: v for k, v in values.items() if v not in (None, "", [])}
    # the sync's rule (signal.apply_user_data): Jellyfin counts plays of unplayed items too
    info["playcount"] = max(int(user.get("PlayCount") or 0), 1) if user.get("Played") else 0
    if raw.get("CanDelete") is True:    # the user's right on the server; no tag reads it
        info["can_delete"] = True
    return info


def _properties(raw: dict, kind: str) -> Dict[str, str]:
    props = _counts(raw)
    if kind == "Playlist":      # which libraries a playlist fits (the router filters by it)
        props[MEDIA_TYPE] = str(raw.get("MediaType") or "")
    return props


def to_entry(raw: dict, connection_id: str, art: ArtUrls) -> BrowseEntry:
    item_id = raw.get("Id")
    if not item_id:
        raise ItemError("item without an id")
    kind = raw.get("Type") or ""
    ticks = raw.get("RunTimeTicks") or raw.get("CumulativeRunTimeTicks")
    total = dto._seconds(ticks)
    user = raw.get("UserData") or {}
    return BrowseEntry(
        connection_id=connection_id,
        item_id=item_id,
        kind=kind,
        title=raw.get("Name") or "",
        folder=bool(raw.get("IsFolder")),
        media=_MEDIA.get(kind, ""),
        info=dict(_info(raw, kind, int(total)), **_people(raw, art)),
        resume=(dto._seconds(user.get("PlaybackPositionTicks")), total),
        art=art.for_item(raw),
        streams=_streams(raw, int(total)),
        properties=_properties(raw, kind),
    )
