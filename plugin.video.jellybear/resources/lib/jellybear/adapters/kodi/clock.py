"""Clock over xbmc.Monitor: waits end early when Kodi asks the add-on to quit."""
from __future__ import annotations

import time
from datetime import datetime, timezone


class KodiClock:
    def __init__(self, monitor) -> None:
        self._monitor = monitor     # an xbmc.Monitor; any thread may wait on it

    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def monotonic(self) -> float:
        return time.monotonic()

    def wait(self, seconds: float) -> bool:
        if seconds <= 0:
            return bool(self._monitor.abortRequested())
        return bool(self._monitor.waitForAbort(seconds))
