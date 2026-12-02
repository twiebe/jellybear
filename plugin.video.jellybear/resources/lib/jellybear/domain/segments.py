"""Which media segments the skin shows a button for and which Jellybear skips itself."""
from __future__ import annotations

from typing import Dict, List, Tuple

from .model import Segment, SegmentKind, SegmentMode

DEFAULT_MODES: Dict[SegmentKind, SegmentMode] = {
    SegmentKind.INTRO: SegmentMode.BUTTON,
    SegmentKind.RECAP: SegmentMode.BUTTON,
    SegmentKind.OUTRO: SegmentMode.BUTTON,
    SegmentKind.PREVIEW: SegmentMode.NOTHING,
    SegmentKind.COMMERCIAL: SegmentMode.SKIP,
}
# A segment that ends this close to the end of the file is skipped to the end.
END_MARGIN = 1.0


def decide(segs: List[Segment], modes: Dict[SegmentKind, SegmentMode],
           skin_handles: bool) -> Tuple[List[Segment], List[Segment]]:
    """``(for_skin, auto_skip)``. BUTTON goes to the skin only when it shows the buttons
    itself, SKIP to auto-skip, NOTHING nowhere. A kind missing in ``modes`` takes its
    default; empty or reversed segments are dropped.
    """
    for_skin: List[Segment] = []
    auto_skip: List[Segment] = []
    for seg in segs:
        if seg.end <= seg.start:
            continue
        mode = modes.get(seg.kind, DEFAULT_MODES[seg.kind])
        if mode is SegmentMode.BUTTON and skin_handles:
            for_skin.append(seg)
        elif mode is SegmentMode.SKIP:
            auto_skip.append(seg)
    return for_skin, auto_skip


def skip_target(seg: Segment, runtime: float) -> float:
    """Where a skip of ``seg`` goes: its end, or ``runtime`` when it ends at the end of the
    file (the caller then lets the file end). Without a runtime, the end.
    """
    if runtime > 0 and seg.end >= runtime - END_MARGIN:
        return runtime
    return seg.end
