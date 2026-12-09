"""The browse filter of docs/browse-filter.md: a folder URL's query as a filter, and the
filter over a listing that is already whole. Pure functions, no Kodi, no server.

The values of one group are OR, the groups AND. Keys and values are a public contract:
favourites and widgets keep them.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qsl, quote, urlencode

from jellybear.domain.browse import BrowseEntry, Listing

Filter = Dict[str, Tuple[str, ...]]

GROUP_ORDER = ("watched", "genre", "res", "hdr", "audio", "channels", "studio")
FREE = ("genre", "studio")          # their values are the folder's own names
FIXED: Dict[str, Tuple[str, ...]] = {
    "watched": ("unwatched", "inprogress", "watched"),
    "res": ("2160", "1080", "720", "480"),
    "hdr": ("sdr", "hdr", "hdr10", "hdr10plus", "dolbyvision", "hlg"),
    "audio": ("truehd", "dtshd", "dts", "eac3", "ac3", "aac", "flac", "opus", "mp3", "pcm"),
    "channels": ("8", "6", "2"),
}
_GROUPS_BY_CONTENT: Dict[str, Tuple[str, ...]] = {
    "movies": GROUP_ORDER,
    "tvshows": ("watched", "genre", "studio"),
    "episodes": ("watched",),
    "musicvideos": ("watched", "genre", "res", "hdr", "audio", "channels"),
    "albums": ("genre",),
    "artists": ("genre",),
    "songs": ("genre",),
}
# a codec as the server or Kodi 22 names it, to the family the filter offers
_AUDIO: Dict[str, Tuple[str, ...]] = {
    "truehd": ("truehd", "truehd_atmos"),
    "dtshd": ("dtshd_ma", "dtshd_hra", "dtshd_ma_x", "dtshd_ma_x_imax"),
    "dts": ("dca", "dts", "dts_es", "dts_96_24", "dts_express"),
    "eac3": ("eac3", "eac3_ddp_atmos"),
    "ac3": ("ac3",),
    "aac": ("aac", "aac_lc", "he_aac", "he_aac_v2", "aac_ssr", "aac_ltp"),
    "flac": ("flac",),
    "opus": ("opus",),
    "mp3": ("mp3",),
}
SEPARATOR = "|"                     # between the names of filter.genre and filter.studio


def groups(content: str) -> Tuple[str, ...]:
    """The groups that make sense for a folder of this content; () for none."""
    return _GROUPS_BY_CONTENT.get(content, ())


def parse(query: str) -> Filter:
    """A filter from a query string; unknown keys and values are left out, repeats once."""
    found: Dict[str, List[str]] = {}
    for key, value in parse_qsl(query.lstrip("?"), keep_blank_values=False):
        if key not in GROUP_ORDER:
            continue
        value = value.strip()
        if not value or (key in FIXED and value not in FIXED[key]):
            continue
        values = found.setdefault(key, [])
        if value not in values:
            values.append(value)
    return {k: _ordered(k, v) for k, v in found.items()}


def _ordered(group: str, values: Iterable[str]) -> Tuple[str, ...]:
    if group in FIXED:
        return tuple(v for v in FIXED[group] if v in values)
    return tuple(values)


def to_query(chosen: Filter) -> str:
    """The query string of a filter, groups in their fixed order; "" for none."""
    pairs = [(g, v) for g in GROUP_ORDER for v in chosen.get(g, ())]
    return urlencode(pairs, quote_via=quote)


def url(base: str, chosen: Filter) -> str:
    query = to_query(chosen)
    return base + "?" + query if query else base


def names(entries: Iterable[BrowseEntry], group: str) -> List[str]:
    """The genres or studios of a folder, each once, sorted without case."""
    key = "genres" if group == "genre" else "studios"
    seen: Dict[str, str] = {}
    for entry in entries:
        for name in entry.info.get(key) or ():
            if isinstance(name, str) and name.strip():
                seen.setdefault(name.casefold(), name)
    return sorted(seen.values(), key=str.casefold)


@dataclass(frozen=True)
class Offer:
    """What a filterable folder offers: its groups, the names of its free groups, both from
    the unfiltered folder, and the filter in force."""
    base: str
    groups: Tuple[str, ...]
    genres: Tuple[str, ...]
    studios: Tuple[str, ...]
    chosen: Filter

    def properties(self) -> Dict[str, str]:
        """The container properties of the contract."""
        props = {"filter.groups": ",".join(self.groups), "filter.base": self.base,
                 "filter.active": to_query(self.chosen)}
        if "genre" in self.groups:
            props["filter.genre"] = SEPARATOR.join(self.genres)
        if "studio" in self.groups:
            props["filter.studio"] = SEPARATOR.join(self.studios)
        return props

    def values(self, group: str) -> Tuple[str, ...]:
        if group == "genre":
            return self.genres
        if group == "studio":
            return self.studios
        return FIXED.get(group, ())


def offer(whole: Listing, base: str, chosen: Filter) -> Optional[Offer]:
    """The offer of a folder from its whole listing; None for a folder without a filter.
    Only the groups of its content stay in the filter in force."""
    kinds = groups(whole.content)
    if not kinds:
        return None
    kept = {g: v for g, v in chosen.items() if g in kinds and v}
    return Offer(base, kinds, tuple(names(whole.entries, "genre")),
                 tuple(names(whole.entries, "studio")), kept)


def apply(listing: Listing, chosen: Filter) -> Listing:
    """The listing with only the entries the filter keeps; groups that do not fit its
    content are left out."""
    wanted = {g: v for g, v in chosen.items() if g in groups(listing.content) and v}
    if not wanted:
        return listing
    kept = tuple(e for e in listing.entries if matches(e, wanted))
    return Listing(listing.content, kept, listing.title)


def matches(entry: BrowseEntry, chosen: Filter) -> bool:
    return all(_CHECKS[g](entry, values) for g, values in chosen.items() if values)


def _watched(entry: BrowseEntry, values: Tuple[str, ...]) -> bool:
    plays = int(entry.info.get("playcount") or 0)
    seen = _int(entry.properties.get("WatchedEpisodes"))
    left = _int(entry.properties.get("UnWatchedEpisodes"))
    started = entry.resume[0] > 0 or (seen > 0 and left > 0)
    state = {"unwatched": plays == 0, "inprogress": started, "watched": plays > 0}
    return any(state[v] for v in values)


def _named(key: str):
    def check(entry: BrowseEntry, values: Tuple[str, ...]) -> bool:
        have = {n.casefold() for n in entry.info.get(key) or () if isinstance(n, str)}
        return any(v.casefold() in have for v in values)
    return check


def _video(entry: BrowseEntry):
    return next((s for s in entry.streams if s.kind == "video"), None)


def resolution(width: int, height: int) -> str:
    """Kodi's resolution class of a picture (StreamDetails' VideoDimsToResolutionDescription),
    SD (Kodi's 480, 540 and 576) as "480" and 4K and above as "2160"; "" without a size."""
    if width <= 0 or height <= 0:
        return ""
    if width <= 1024 and height <= 576:
        return "480"
    if width <= 1280 and height <= 962:
        return "720"
    if width <= 1920 and height <= 1440:
        return "1080"
    return "2160"


def _res(entry: BrowseEntry, values: Tuple[str, ...]) -> bool:
    video = _video(entry)
    return video is not None and resolution(video.width, video.height) in values


def _hdr(entry: BrowseEntry, values: Tuple[str, ...]) -> bool:
    video = _video(entry)
    if video is None:
        return False
    kind = video.hdr or ""
    return any((v == "sdr" and not kind) or (v == "hdr" and bool(kind)) or v == kind
               for v in values)


def audio_family(codec: str) -> Optional[str]:
    codec = (codec or "").lower()
    if codec.startswith("pcm"):
        return "pcm"
    return next((f for f, names_ in _AUDIO.items() if codec in names_), None)


def _audio(entry: BrowseEntry, values: Tuple[str, ...]) -> bool:
    return any(audio_family(s.codec) in values for s in entry.streams if s.kind == "audio")


def _channels(entry: BrowseEntry, values: Tuple[str, ...]) -> bool:
    return any(str(s.channels) in values for s in entry.streams if s.kind == "audio")


def _int(value: object) -> int:
    try:
        return int(value or 0)          # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


_CHECKS = {
    "watched": _watched, "genre": _named("genres"), "studio": _named("studios"),
    "res": _res, "hdr": _hdr, "audio": _audio, "channels": _channels,
}
