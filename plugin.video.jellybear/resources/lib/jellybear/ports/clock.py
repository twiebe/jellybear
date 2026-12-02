"""Time and abort-aware waiting, injectable for tests."""
from __future__ import annotations

from datetime import datetime
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime:
        """Current time, UTC, timezone-aware."""

    def monotonic(self) -> float: ...

    def wait(self, seconds: float) -> bool:
        """Sleep up to ``seconds``. True means Kodi asked to abort."""
