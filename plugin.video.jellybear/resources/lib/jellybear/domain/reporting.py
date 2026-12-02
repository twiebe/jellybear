"""Playback reporting: player events in, Jellyfin session reports out.

The rules are jellyfin-kodi's (fork tests test_playback_reporting.py):
- the stop reports the last tracked position, never a negative one;
- a stop report the server refused (400) is dropped, sending it again is refused again;
- a stop report that failed otherwise is kept until it is sent or refused: again at every
  start, at a flush once its backoff ran out, and at flush_kept (connection back).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Dict, List, Optional, Protocol, Tuple

from .errors import JellybearError, ServerRefused
from .model import ItemRef

if TYPE_CHECKING:
    from ..ports.clock import Clock
    from ..ports.media_server import MediaServer

TICKS_PER_SECOND = 10_000_000
PROGRESS_SECONDS = 10.0
RETRY_SECONDS = 30.0        # first backoff of a kept stop report, doubled per failure
MAX_RETRY_SECONDS = 600.0
MAX_KEPT = 20               # the oldest kept stop report goes beyond that
REFUSED = 400

# a child of the "jellybear" logger: jellybear.log gives that one Kodi's handler and mask
_LOG = logging.getLogger("jellybear.reporting")


def ticks(seconds: float) -> int:
    """Jellyfin ticks; Kodi's clock is slightly negative until the audio is up."""
    return max(int(seconds * TICKS_PER_SECOND), 0)


class PlaySession(Protocol):
    """What a report needs of a resolved playback (app.playback_service.Resolved)."""

    media_source_id: str
    play_session_id: str
    method: str


def _status(error: Exception) -> Optional[int]:
    """The HTTP status of a refused request, None for other errors."""
    return error.status if isinstance(error, ServerRefused) else None


@dataclass
class _Session:
    ref: ItemRef
    media_source_id: str
    play_session_id: str
    method: str
    runtime: float
    position: float
    paused: bool = False
    reported_at: float = 0.0

    def body(self) -> dict:
        return {"ItemId": self.ref.item_id, "MediaSourceId": self.media_source_id,
                "PlaySessionId": self.play_session_id, "PositionTicks": ticks(self.position),
                "IsPaused": self.paused, "PlayMethod": self.method}


@dataclass
class _KeptStop:
    ref: ItemRef
    runtime: float
    body: dict
    due: float
    backoff: float
    stopped_at: datetime        # Kodi's clock: the queued play state compares with it


class Reporter:
    def __init__(self, server: "MediaServer", clock: "Clock") -> None:
        self._server = server
        self._clock = clock
        self._session: Optional[_Session] = None
        self._kept: List[_KeptStop] = []
        self._stopped: List[Tuple[ItemRef, float]] = []
        self._kept_sent: Dict[ItemRef, datetime] = {}

    @property
    def playing(self) -> Optional[ItemRef]:
        return self._session.ref if self._session else None

    def started(self, ref: ItemRef, resolved: PlaySession, position: float,
                runtime: float) -> None:
        self.flush(force=True)
        self.stopped(None)
        self._session = _Session(ref, resolved.media_source_id, resolved.play_session_id,
                                 resolved.method, runtime, position)
        self._report("start", self._server.report_start)

    def tick(self, position: float, paused: bool) -> None:
        """Called about every second: track the position, report progress every 10 s."""
        s = self._session
        if s is None:
            return
        s.position, s.paused = position, paused
        if self._clock.monotonic() - s.reported_at >= PROGRESS_SECONDS:
            self._report("progress", self._server.report_progress)

    def paused(self, position: Optional[float] = None) -> None:
        self._change(position, True)

    def resumed(self, position: Optional[float] = None) -> None:
        self._change(position, False)

    def seeked(self, position: Optional[float] = None) -> None:
        self._change(position, None)

    def stopped(self, position: Optional[float] = None) -> None:
        """``position`` None: the last tracked one (Kodi has none in the stop callback)."""
        s, self._session = self._session, None
        if s is None:
            return
        if position is not None:
            s.position = position
        self._send_stop(s.ref, s.runtime, s.body(), kept=None)

    def ended(self) -> None:
        self.stopped(None)

    def flush(self, force: bool = False) -> None:
        """Send kept stop reports again: those whose backoff ran out, or all with ``force``."""
        now = self._clock.monotonic()
        due = [k for k in self._kept if force or now >= k.due]
        self._kept = [k for k in self._kept if not (force or now >= k.due)]
        for k in due:
            self._send_stop(k.ref, k.runtime, k.body, kept=k)

    def flush_kept(self) -> None:
        """The connection is back: send every kept stop report now."""
        self.flush(force=True)

    def take_stopped(self) -> List[Tuple[ItemRef, float]]:
        """(item, runtime) of the stop reports the server took since the last call."""
        done, self._stopped = self._stopped, []
        return done

    def take_kept_sent(self) -> Dict[ItemRef, datetime]:
        """The items of kept stop reports the server took since the last call, with the
        time of their stop (the latest one per item)."""
        done, self._kept_sent = self._kept_sent, {}
        return done

    def _change(self, position: Optional[float], paused: Optional[bool]) -> None:
        s = self._session
        if s is None:
            return
        if position is not None:
            s.position = position
        if paused is not None:
            s.paused = paused
        self._report("progress", self._server.report_progress)

    def _report(self, what: str, send) -> None:
        s = self._session
        s.reported_at = self._clock.monotonic()
        try:
            send(s.body())
        except Exception as error:  # the next report comes in 10 s anyway
            if _expected(error):
                _LOG.warning("%s report for %s failed: %s", what, s.ref.item_id,
                             type(error).__name__)
            else:
                _LOG.error("%s report for %s failed", what, s.ref.item_id, exc_info=True)

    def _send_stop(self, ref: ItemRef, runtime: float, body: dict,
                   kept: Optional[_KeptStop]) -> None:
        try:
            self._server.report_stop(body)
        except Exception as error:
            if not _expected(error):
                _LOG.error("stop report for %s failed, dropped", ref.item_id, exc_info=True)
            elif _status(error) == REFUSED:
                _LOG.warning("the server refused the stop report for %s", ref.item_id)
            else:
                self._keep(ref, runtime, body, kept, type(error).__name__)
            return
        self._stopped.append((ref, runtime))
        if kept is not None:
            known = self._kept_sent.get(ref)
            if known is None or kept.stopped_at > known:
                self._kept_sent[ref] = kept.stopped_at

    def _keep(self, ref: ItemRef, runtime: float, body: dict, kept: Optional[_KeptStop],
              why: str) -> None:
        backoff = RETRY_SECONDS if kept is None else min(kept.backoff * 2, MAX_RETRY_SECONDS)
        _LOG.info("stop report for %s failed (%s), kept", ref.item_id, why)
        stopped_at = self._clock.now() if kept is None else kept.stopped_at
        self._kept.append(_KeptStop(ref, runtime, body, self._clock.monotonic() + backoff,
                                    backoff, stopped_at))
        if len(self._kept) > MAX_KEPT:
            gone = self._kept.pop(0)
            _LOG.warning("too many kept stop reports, dropped %s", gone.ref.item_id)


def _expected(error: Exception) -> bool:
    """A server or network failure, not a bug: the adapters raise our own errors."""
    return isinstance(error, JellybearError)
