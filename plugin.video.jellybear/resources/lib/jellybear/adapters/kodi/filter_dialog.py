"""Jellybear's own browse filter for every skin: a list of the folder's groups, a multiselect
per group, then the folder again with the filter (docs/browse-filter.md)."""
from __future__ import annotations

from typing import Callable, Dict, Optional, Sequence

from jellybear import strings
from jellybear.domain.browse import Listing
from jellybear.domain.browse_filter import Filter, Offer, apply

_GROUP_LABELS = {
    "watched": strings.FILTER_WATCHED, "genre": strings.FILTER_GENRE,
    "res": strings.FILTER_RES, "hdr": strings.FILTER_HDR, "audio": strings.FILTER_AUDIO,
    "channels": strings.FILTER_CHANNELS, "studio": strings.FILTER_STUDIO,
}
# value labels: an int is a string id, a str is the same in every language
_VALUE_LABELS: Dict[str, Dict[str, object]] = {
    "watched": {"unwatched": strings.FILTER_UNWATCHED, "inprogress": strings.FILTER_INPROGRESS,
                "watched": strings.FILTER_SEEN},
    "res": {"2160": "4K", "1080": "1080p", "720": "720p", "480": "SD"},
    "hdr": {"sdr": "SDR", "hdr": strings.FILTER_HDR_ANY, "hdr10": "HDR10",
            "hdr10plus": "HDR10+", "dolbyvision": "Dolby Vision", "hlg": "HLG"},
    "audio": {"truehd": "Dolby TrueHD", "dtshd": "DTS-HD", "dts": "DTS",
              "eac3": "Dolby Digital Plus", "ac3": "Dolby Digital", "aac": "AAC",
              "flac": "FLAC", "opus": "Opus", "mp3": "MP3", "pcm": "PCM"},
    "channels": {"8": "7.1", "6": "5.1", "2": strings.FILTER_STEREO},
}


def value_label(group: str, value: str, get: Callable[[int], str]) -> str:
    label = _VALUE_LABELS.get(group, {}).get(value, value)
    return get(label) if isinstance(label, int) else str(label)


def group_line(offer: Offer, group: str, chosen: Filter, get: Callable[[int], str]) -> str:
    values = chosen.get(group, ())
    summary = ", ".join(value_label(group, v, get) for v in values) or get(strings.FILTER_ANY)
    return "%s: %s" % (get(_GROUP_LABELS[group]), summary)


def choose(offer: Offer, whole: Listing, dialog,
           get: Callable[[int], str] = strings.get) -> Optional[Filter]:
    """The filter the user builds, starting from the one in force; None when they back out.
    The first line shows the folder with it (and how many titles that leaves), the last one,
    while a filter is set, clears it."""
    chosen: Filter = dict(offer.chosen)
    at = 0
    while True:
        count = len(apply(whole, chosen).entries)
        lines = [get(strings.FILTER_SHOW).format(count=count)]
        lines += [group_line(offer, g, chosen, get) for g in offer.groups]
        if any(chosen.values()):
            lines.append(get(strings.FILTER_CLEAR))
        at = dialog.select(get(strings.FILTER_HEADING), lines, preselect=at)
        if at < 0:
            return None
        if at == 0:
            return {g: v for g, v in chosen.items() if v}
        if at > len(offer.groups):
            return {}
        group = offer.groups[at - 1]
        values: Sequence[str] = offer.values(group)
        if not values:
            continue
        marked = [i for i, v in enumerate(values) if v in chosen.get(group, ())]
        picked = dialog.multiselect(get(_GROUP_LABELS[group]),
                                    [value_label(group, v, get) for v in values],
                                    preselect=marked)
        if picked is not None:
            chosen[group] = tuple(values[i] for i in sorted(picked))
