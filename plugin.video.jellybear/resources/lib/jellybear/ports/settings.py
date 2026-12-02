"""The add-on's settings as the app reads them."""
from __future__ import annotations

from typing import Dict, Protocol

from ..domain.model import SegmentKind, SegmentMode


class Settings(Protocol):
    def segment_modes(self) -> Dict[SegmentKind, SegmentMode]:
        """What to do per segment kind, read fresh on every call."""
