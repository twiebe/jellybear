"""settings.xml values through xbmcaddon."""
from __future__ import annotations

from typing import Dict, Optional

import xbmcaddon

from ...domain.model import SegmentKind, SegmentMode
from ...domain.segments import DEFAULT_MODES

# settings.xml list values of segments.*
_MODES = {0: SegmentMode.BUTTON, 1: SegmentMode.SKIP, 2: SegmentMode.NOTHING}


class KodiSettings:
    def segment_modes(self) -> Dict[SegmentKind, SegmentMode]:
        addon = xbmcaddon.Addon()
        modes = {}
        for kind in SegmentKind:
            try:
                value = int(addon.getSetting("segments." + kind.value))
            except ValueError:
                value = -1
            modes[kind] = _MODES.get(value, DEFAULT_MODES[kind])
        return modes

    def max_bitrate(self) -> Optional[int]:
        """playback.max_bitrate in bit/s; None for no limit (0, unset or unreadable)."""
        try:
            mbit = int(xbmcaddon.Addon().getSetting("playback.max_bitrate"))
        except ValueError:
            return None
        return mbit * 1_000_000 if mbit > 0 else None

    def offer_delete(self) -> bool:
        """context.delete: "Delete from server …" in the context menu; on unless set off."""
        return xbmcaddon.Addon().getSetting("context.delete") != "false"

    def backup_bookmarks(self) -> bool:
        """bookmarks.server: bookmarks kept on the server too; on unless set off."""
        return xbmcaddon.Addon().getSetting("bookmarks.server") != "false"

    def preload_images(self) -> bool:
        """library.preload_images: a sync puts the art of what it writes into Kodi's image
        cache; on unless set off."""
        return xbmcaddon.Addon().getSetting("library.preload_images") != "false"

    def preload_workers(self) -> int:
        """library.preload_workers: images loaded at once, 1-8, default 4."""
        try:
            workers = int(xbmcaddon.Addon().getSetting("library.preload_workers") or 4)
        except ValueError:
            return 4
        return min(8, max(1, workers))
