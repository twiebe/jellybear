"""The segments of the playing item as Home window properties, for a skin with its own
skip buttons (the contract is written down in Nightcity's docs/segments.md).

``segments.<kind>.start``/``.end`` in seconds with dot decimals, the first segment of each
kind; ``segments.item``, the item they belong to; ``segments.provider``, this add-on. Once
they are set, ``NotifyAll(plugin.video.jellybear, segments)`` goes out, also without any
segment: the skin takes them then, so it never reads the segments of the item before as
those of the item now playing. ``segments.skin`` belongs to the skin: it names itself there
when it shows the buttons.
"""
from __future__ import annotations

from typing import Dict, List, Tuple

import xbmc

from ...domain.model import Segment, SegmentKind
from . import jsonrpc
from .signal import ADDON_ID

PREFIX = "segments."
PROVIDER = PREFIX + "provider"
ITEM = PREFIX + "item"
SKIN = PREFIX + "skin"
_OURS = [PROVIDER, ITEM] + [
    "%s%s.%s" % (PREFIX, kind.value, edge) for kind in SegmentKind for edge in ("start", "end")]


def _seconds(value: float) -> str:
    return "{:.3f}".format(value).rstrip("0").rstrip(".")


class SkinContract:
    def __init__(self, window) -> None:
        self._window = window

    def handles(self) -> bool:
        """Whether the active skin shows the skip buttons itself."""
        skin = self._window.getProperty(SKIN)
        return bool(skin) and skin == xbmc.getSkinDir()

    def publish(self, item_id: str, for_skin: List[Segment]) -> None:
        self._clear()
        first: Dict[SegmentKind, Tuple[float, float]] = {}
        for seg in for_skin:
            if seg.kind not in first or seg.start < first[seg.kind][0]:
                first[seg.kind] = (seg.start, seg.end)
        self._window.setProperty(PROVIDER, ADDON_ID)
        self._window.setProperty(ITEM, item_id)
        for kind, (start, end) in first.items():
            self._window.setProperty("%s%s.start" % (PREFIX, kind.value), _seconds(start))
            self._window.setProperty("%s%s.end" % (PREFIX, kind.value), _seconds(end))
        jsonrpc.call("JSONRPC.NotifyAll", sender=ADDON_ID, message="segments")

    def clear_if_ours(self) -> None:
        """Another add-on's properties (JellyCon, PlexKodiConnect) stay."""
        if self._window.getProperty(PROVIDER) == ADDON_ID:
            self._clear()

    def _clear(self) -> None:
        for key in _OURS:
            self._window.clearProperty(key)
