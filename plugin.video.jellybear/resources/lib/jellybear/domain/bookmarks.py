"""Kodi's user bookmarks of a Jellyfin item, kept on the server (research prototype).

Kodi files a user bookmark under the URL it plays, not under the library row: for an item
of ours that is the stream URL the plugin resolved, which its database keeps without the
query, e.g. path ``http://host:8096/Videos/<id>/`` and file ``stream`` (direct play) or
``master.m3u8`` (transcode). The server keeps one list of whole seconds per item in the
user's DisplayPreferences (``CustomPrefs``), keyed by ``stable_key``: the item id changes
when Jellyfin re-creates an item (file moved), its provider ids do not. See
docs/research/bookmarks.md.
"""
from __future__ import annotations

import re
from typing import AbstractSet, Dict, FrozenSet, Iterable, Mapping, Optional

PREFS_ID = "jellybear-bookmarks"
PREFS_CLIENT = "jellybear"

_ITEM_ID = re.compile(r"^[0-9a-f]{32}$")
# a key of ours: kind/source/value[/SSSEEE], see stable_key
_KEY = re.compile(r"^(movie|episode|musicvideo|video)/(tmdb|imdb|tvdb|custom|series|id)/[^/]+(/\d{6})?$")
# the directory Kodi files a stream of ours under; the host part is checked by the caller
_STREAM_DIR = re.compile(r"/videos/([0-9a-f]{32})/(?:\|.*)?$", re.IGNORECASE)


def encode(seconds: Iterable[float]) -> str:
    """``"106,331"``: whole seconds, ascending, once each."""
    return ",".join(str(s) for s in sorted({int(s) for s in seconds if s >= 0}))


def decode(value: Optional[str]) -> FrozenSet[int]:
    """The seconds of a stored value; parts that are no number are left out."""
    found = set()
    for part in (value or "").split(","):
        part = part.strip()
        if part.isdigit():
            found.add(int(part))
    return frozenset(found)


def stable_key(kind: str, item_id: str, provider_ids: Mapping[str, str],
               series_id: str = "", series_provider_ids: Mapping[str, str] = None,
               season: Optional[int] = None, episode: Optional[int] = None) -> str:
    """The key an item's bookmarks go under, after Jellyfin's own ``GetUserDataKeys()[0]``
    (12.3 ``Video.GetUserDataKeys``, ``Episode.GetUserDataKeys``, ``Series.GetUserDataKeys``):

    - a movie, music video or video: Tmdb, else Imdb, else the item id;
    - an episode with season and number: the series' Custom, else Tvdb, else Imdb id, else
      the series id, each with ``SSSEEE``; without numbers the item id.

    Jellyfin carries watched state over a re-created item by the same key. The kind goes in
    front, so a movie's Tmdb id and a show's cannot meet. Jellyfin's ``UserData.Key`` in an
    answer is no substitute: after a write it can name the item id (its cache keeps the last
    key it wrote, ``UserDataManager.SaveUserData``)."""
    ids = {k.lower(): v for k, v in (provider_ids or {}).items() if v}
    if kind == "episode":
        sids = {k.lower(): v for k, v in (series_provider_ids or {}).items() if v}
        if season is not None and episode is not None and (series_id or sids):
            suffix = "%03d%03d" % (season, episode)
            for source in ("custom", "tvdb", "imdb"):
                if sids.get(source):
                    return "episode/%s/%s/%s" % (source, sids[source], suffix)
            return "episode/series/%s/%s" % (series_id.lower(), suffix)
        return "episode/id/%s" % item_id.lower()
    for source in ("tmdb", "imdb"):
        if ids.get(source):
            return "%s/%s/%s" % (kind, source, ids[source])
    return "%s/id/%s" % (kind, item_id.lower())


def from_prefs(custom_prefs: Mapping[str, Optional[str]]) -> Dict[str, FrozenSet[int]]:
    """The keys and seconds in a CustomPrefs answer. The server adds keys of its own
    (``tvhome``, ``skipBackLength`` ...); only ours count (``stable_key``, or an item id as
    the first prototype wrote)."""
    return {key: decode(value) for key, value in custom_prefs.items()
            if (_KEY.match(key) or _ITEM_ID.match(key)) and decode(value)}


def to_prefs(marks: Mapping[str, AbstractSet[int]]) -> Dict[str, str]:
    """CustomPrefs for a POST; an item without seconds drops out (the POST replaces all)."""
    return {item: encode(seconds) for item, seconds in sorted(marks.items()) if seconds}


def merge(base: AbstractSet[int], local: AbstractSet[int],
          server: AbstractSet[int]) -> FrozenSet[int]:
    """Three-way merge of one item: ``base`` is what both sides held after the last sync.
    A second added on either side is kept, one removed on either side goes."""
    return frozenset((base & local & server) | (local - base) | (server - base))


def item_of_stream_dir(server_url: str, kodi_path: str) -> Optional[str]:
    """The item id of a Kodi ``path.strPath`` that holds a stream of ``server_url``."""
    base = server_url.rstrip("/") + "/"
    if not kodi_path.lower().startswith(base.lower()):
        return None
    match = _STREAM_DIR.search(kodi_path[len(base) - 1:])
    return match.group(1).lower() if match else None


def kodi_crc(text: str) -> str:
    """Kodi's ``Crc32::ComputeFromLowerCase`` (MSB first, polynomial 0x04C11DB7, start
    0xFFFFFFFF, no final xor), as eight hex digits: the name Kodi 21 gives a bookmark thumb
    is ``<crc of the playing plugin path>_<seconds>.jpg``."""
    crc = 0xFFFFFFFF
    for byte in text.lower().encode("utf-8"):
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04C11DB7) if crc & 0x80000000 else crc << 1
            crc &= 0xFFFFFFFF
    return "%08x" % crc
