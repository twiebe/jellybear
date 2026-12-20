from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .model import ItemRef

STOP_GRACE_SECONDS = 5
IDLE_SECONDS = 120


@dataclass(frozen=True)
class KodiState:
    video_playing: bool
    playing: Optional[ItemRef]
    modal_dialog: bool
    idle_seconds: int
    screensaver: bool
    seconds_since_stop: float


def may_write_metadata(s: KodiState) -> bool:
    return not s.video_playing and s.seconds_since_stop >= STOP_GRACE_SECONDS


def may_apply_user_data(s: KodiState, ref: ItemRef) -> bool:
    return s.playing != ref


def may_signal(s: KodiState) -> bool:
    return not s.video_playing and not s.modal_dialog


def may_show_progress(s: KodiState) -> bool:
    """The background bar sits in a corner: also over an info page or a dialog."""
    return not s.video_playing


def is_idle(s: KodiState) -> bool:
    return not s.video_playing and (s.idle_seconds >= IDLE_SECONDS or s.screensaver)
