"""Kodi's user bookmarks of a Jellyfin item, kept on the server (research prototype).

Kodi files a user bookmark under the URL it plays, not under the library row: for an item
of ours that is the stream URL the plugin resolved, which its database keeps without the
query, e.g. path ``http://host:8096/Videos/<id>/`` and file ``stream`` (direct play) or
``master.m3u8`` (transcode). The server keeps one list of whole seconds per item id in the
user's DisplayPreferences (``CustomPrefs``), see docs/research/bookmarks.md.
"""
from __future__ import annotations

import re
from typing import AbstractSet, Dict, FrozenSet, Iterable, Mapping, Optional

PREFS_ID = "jellybear-bookmarks"
PREFS_CLIENT = "jellybear"

_ITEM_ID = re.compile(r"^[0-9a-f]{32}$")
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


def from_prefs(custom_prefs: Mapping[str, Optional[str]]) -> Dict[str, FrozenSet[int]]:
    """The item ids and seconds in a CustomPrefs answer. The server adds keys of its own
    (``tvhome``, ``skipBackLength`` ...); only item ids count."""
    return {key: decode(value) for key, value in custom_prefs.items()
            if _ITEM_ID.match(key) and decode(value)}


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
