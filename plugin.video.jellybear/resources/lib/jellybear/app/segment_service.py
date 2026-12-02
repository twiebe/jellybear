"""Media segments of our playback: buttons for the skin, auto-skip from the position tick.

A PlaybackListener of the PlaybackWorker, so it runs on the worker thread (R12).
"""
from __future__ import annotations

from typing import Callable, Dict, List, Optional, Set

from .. import log
from ..domain import segments
from ..domain.model import ItemRef, Segment, SegmentKind, SegmentMode
from ..ports.media_server import MediaServer
from ..ports.player import PlayerPort, SkinPort
from .playback_service import Resolved

_LOG = log.get("segments")
# A skip to the end of the file seeks this far before the end and lets the file end there:
# Kodi then counts it watched and plays the next item of the playlist; a stop or playnext
# would leave a resume point, and a seek into the last second ends the file mid-seek.
END_SEEK = 3.0


class SegmentService:
    def __init__(self, servers: Callable[[str], MediaServer], skin: SkinPort,
                 player: PlayerPort,
                 modes: Callable[[], Dict[SegmentKind, SegmentMode]] =
                 lambda: dict(segments.DEFAULT_MODES)) -> None:
        self._servers = servers
        self._skin = skin
        self._player = player
        self._modes = modes
        self._auto: List[Segment] = []
        self._skipped: Set[int] = set()
        self._runtime = 0.0

    def started(self, ref: ItemRef, resolved: Resolved, runtime: float) -> None:
        self._forget()
        self._skin.clear_if_ours()      # the item before's buttons go before the fetch
        try:
            segs = self._servers(ref.connection_id).segments(ref.item_id)
        except Exception:
            _LOG.exception("segments of %s failed", ref.item_id)
            segs = []
        for_skin, auto = segments.decide(segs, self._modes(), self._skin.handles())
        self._skin.publish(ref.item_id, for_skin)
        self._auto, self._runtime = auto, runtime or 0.0
        _LOG.info("segments of %s: %d for the skin, %d to skip", ref.item_id,
                  len(for_skin), len(auto))

    def position(self, seconds: float) -> None:
        for index, seg in enumerate(self._auto):
            if index in self._skipped or not seg.start <= seconds < seg.end:
                continue
            self._skipped.add(index)    # at most once, also when the user goes back
            self._skip(seg)
            return

    def stopped(self) -> None:
        self._forget()
        self._skin.clear_if_ours()

    def _skip(self, seg: Segment) -> None:
        runtime = self._runtime_now()
        target = segments.skip_target(seg, runtime)
        if runtime > 0 and target >= runtime:
            self._skin.clear_if_ours()  # no button of this item while the file ends
            target = max(runtime - END_SEEK, seg.start)
            _LOG.info("skipped %s to %.1f, the file ends there", seg.kind.value, target)
        else:
            _LOG.info("skipped %s to %.1f", seg.kind.value, target)
        self._player.seek(target)

    def _runtime_now(self) -> float:
        runtime: Optional[float] = self._player.runtime()
        return runtime if runtime else self._runtime

    def _forget(self) -> None:
        self._auto, self._skipped, self._runtime = [], set(), 0.0
