"""What the art precacher shows (docs/superpowers/specs/2026-12-19-art-precache-workers-design.md):
Kodi's background bar for a big run, shared with the sync's bar, and Home window properties
for skins. Runs on the service loop only.
"""
from __future__ import annotations

from typing import Callable, Dict, Optional, Tuple

from ..domain import gate
from ..domain.gate import KodiState

ART_PROGRESS_MIN = 100      # missing images a run needs before the bar shows
INTERVAL = 1.0              # seconds between two updates
PREFIX = "jellybear.precache."


class ArtProgress:
    def __init__(self, precacher, ui, window, state: Callable[[], KodiState],
                 text: Callable[[int, int], str], title: str,
                 monotonic: Callable[[], float]) -> None:
        """``window``: Kodi's Home window (setProperty/clearProperty); ``text(done,
        total)``: the count as the bar shows it."""
        self._precacher = precacher
        self._ui = ui
        self._window = window
        self._state = state
        self._text = text
        self._title = title
        self._monotonic = monotonic
        self._at: Optional[float] = None
        self._shown = False
        self._props: Dict[str, str] = {}

    def note(self) -> str:
        """The count for the sync's own bar, or nothing for a small run or none."""
        snap = self._snap()
        return self._text(*snap) if snap and snap[1] >= ART_PROGRESS_MIN else ""

    def tick(self, sync_showing: bool) -> None:
        now = self._monotonic()
        if self._at is not None and now - self._at < INTERVAL:
            return
        self._at = now
        snap = self._snap()
        self._properties(snap)
        if sync_showing:
            self._shown = False         # the sync's bar is the one dialog now
            return
        if snap is None or snap[1] < ART_PROGRESS_MIN or not gate.may_show_progress(self._state()):
            self._close()
            return
        done, total = snap
        self._ui.progress(self._title, min(100, done * 100 // total), self._text(done, total))
        self._shown = True

    def _snap(self) -> Optional[Tuple[int, int]]:
        snap = self._precacher.progress()
        return snap if snap and snap[1] > 0 else None

    def _close(self) -> None:
        if self._shown:
            self._ui.progress_close()
            self._shown = False

    def _properties(self, snap: Optional[Tuple[int, int]]) -> None:
        props: Dict[str, str] = {}
        if snap is not None:
            done, total = snap
            props = {"active": "true", "done": str(done), "total": str(total),
                     "percent": str(min(100, done * 100 // total))}
        for key in set(self._props) - set(props):
            self._window.clearProperty(PREFIX + key)
        for key, value in props.items():
            if self._props.get(key) != value:
                self._window.setProperty(PREFIX + key, value)
        self._props = props
