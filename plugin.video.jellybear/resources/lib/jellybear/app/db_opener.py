"""Opening Kodi's databases for the service: a locked one is tried again, not refused (I3).

Kodi's DB may be locked when the service starts (PlexKodiConnect commits a batch, Kodi
cleans or runs VACUUM). That is no unknown schema: the service starts without the stores
and the loop asks ``due()`` / ``try_open()`` until they open. Playback reporting, IPC and
browse never wait for it.
"""
from __future__ import annotations

from typing import Callable, Generic, Optional, TypeVar

from .. import log
from ..ports.clock import Clock
from ..ports.library_store import StoreBusy
from .service_loop import BUSY_PAUSE

_LOG = log.get("service")
_T = TypeVar("_T")

START_WINDOW = 60.0     # a lock at start is tried every START_STEP for this long,
START_STEP = 2.0        # then every BUSY_PAUSE until Kodi lets go


class KodiDbOpener(Generic[_T]):
    """``open_dbs`` opens and wires Kodi's DBs once; it raises StoreBusy while one of them
    is locked (and leaves nothing open then). Every other outcome, also a refused schema,
    is final and returned as it is. Any other error is tried again like busy (after
    BUSY_PAUSE); ``open_dbs`` leaves nothing open then either."""

    def __init__(self, open_dbs: Callable[[], _T], clock: Clock) -> None:
        self._open_dbs = open_dbs
        self._clock = clock
        self._first_busy: Optional[float] = None
        self._next = 0.0
        self.pending = True             # not opened (or refused) yet
        self._said_long = False
        self._said_error = False

    def due(self) -> bool:
        return self.pending and self._clock.monotonic() >= self._next

    def try_open(self) -> Optional[_T]:
        """One try now: what ``open_dbs`` gave, or None while Kodi's DB is locked."""
        now = self._clock.monotonic()
        try:
            opened = self._open_dbs()
        except StoreBusy as exc:
            if self._first_busy is None:
                self._first_busy = now
            if now - self._first_busy < START_WINDOW:
                self._next = now + START_STEP
                _LOG.info("Kodi's database is busy, sync waits for it: %s", exc)
            else:
                self._next = now + BUSY_PAUSE
                if not self._said_long:
                    self._said_long = True
                    _LOG.warning("Kodi's database still busy after %d s, sync waits for it;"
                                 " again every %d s: %s", START_WINDOW, BUSY_PAUSE, exc)
            return None
        except Exception:   # never into the loop: sync stays off, tried again later
            self._next = now + BUSY_PAUSE
            if not self._said_error:
                self._said_error = True
                _LOG.exception("Kodi's database could not be opened, again every %d s",
                               BUSY_PAUSE)
            return None
        self.pending = False
        if self._first_busy is not None:
            _LOG.info("Kodi's database opened after %d s busy", now - self._first_busy)
        return opened
