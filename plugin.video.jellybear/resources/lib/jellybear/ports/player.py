"""What the playback worker needs from Kodi's player, and the events its callbacks queue."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, List, Optional, Protocol

from ..domain.model import ItemRef, Segment

if TYPE_CHECKING:
    from ..app.playback_service import Resolved


class EventKind(Enum):
    STARTED = "started"
    PAUSED = "paused"
    RESUMED = "resumed"
    SEEKED = "seeked"
    STOPPED = "stopped"
    ENDED = "ended"


@dataclass(frozen=True)
class PlayerEvent:
    """One player callback. STARTED carries what Kodi said about the item at that moment."""

    kind: EventKind
    file: str = ""
    session: str = ""                  # jellybear.session property: Resolved JSON
    ref: Optional[ItemRef] = None      # ours: by the plugin URL, played or as property
    video: bool = False
    position: Optional[float] = None   # SEEKED: the seek target in seconds


class PlayerPort(Protocol):
    """Kodi's player as seen from the worker thread; None while nothing plays."""

    def is_playing_video(self) -> bool: ...
    def playing_file(self) -> Optional[str]: ...
    def session(self) -> Optional[str]: ...
    def position(self) -> Optional[float]: ...
    def runtime(self) -> Optional[float]: ...
    def seek(self, seconds: float) -> None: ...


class PlaybackListener(Protocol):
    """Told about our own playback only (segments), on the worker thread."""

    def started(self, ref: ItemRef, resolved: "Resolved", runtime: float) -> None: ...
    def position(self, seconds: float) -> None:
        """About every second while the item plays (the worker's tick)."""
    def stopped(self) -> None: ...


class SkinPort(Protocol):
    """The skin's segment buttons (adapters/kodi/skin_contract.py)."""

    def handles(self) -> bool: ...
    def publish(self, item_id: str, for_skin: List[Segment]) -> None: ...
    def clear_if_ours(self) -> None: ...
