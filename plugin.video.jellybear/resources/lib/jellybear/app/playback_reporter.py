"""The playback worker: player events from the queue, reports, then user data into Kodi.

Runs on the service loop's worker thread (R12): ``handle`` for each queued player event,
``tick`` about every second. Mapping and Kodi writes after a stop happen here.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Dict, Iterable, Optional

from .. import log
from ..domain.errors import NotOurRow
from ..domain.model import DIRECT, ItemRef
from ..domain.reporting import Reporter
from ..ports.clock import Clock
from ..ports.kodi_signal import KodiSignal
from ..ports.mapping_store import MappingStore
from ..ports.media_server import MediaServer
from ..ports.player import EventKind, PlaybackListener, PlayerEvent, PlayerPort
from .playback_service import Resolved

_LOG = log.get("playback")
# A library item plays by its plugin URL; its session property may show up a moment later.
START_WAIT_SECONDS = 10.0
# After our own playback Kodi saves its play state of the item; that update is not news.
OWN_PLAYBACK_SECONDS = 15.0


class PlaybackState:
    """What the gate needs to know about playback; the worker keeps it current."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self.video_playing = False
        self.playing: Optional[ItemRef] = None
        self._stopped_at: Optional[float] = None
        self._own: Optional[ItemRef] = None
        self._own_at = 0.0

    def seconds_since_stop(self) -> float:
        if self._stopped_at is None:
            return float("inf")
        return self._clock.monotonic() - self._stopped_at

    def note_own(self, ref: ItemRef) -> None:
        """Our playback of ``ref`` started or stopped just now."""
        self._own, self._own_at = ref, self._clock.monotonic()

    def played_lately(self, ref: ItemRef) -> bool:
        """``ref`` plays, or we played it less than OWN_PLAYBACK_SECONDS ago."""
        if ref == self.playing:
            return True
        return ref == self._own and \
            self._clock.monotonic() - self._own_at <= OWN_PLAYBACK_SECONDS

    def mark_started(self, video: bool) -> None:
        self.video_playing, self.playing = video, None

    def mark_stopped(self) -> None:
        self.video_playing, self.playing = False, None
        self._stopped_at = self._clock.monotonic()


@dataclass
class _Waiting:
    ref: ItemRef
    file: str
    since: float


class PlaybackWorker:
    def __init__(self, servers: Callable[[str], MediaServer], mapping: MappingStore,
                 signal: KodiSignal, player: PlayerPort, clock: Clock, state: PlaybackState,
                 listeners: Iterable[PlaybackListener] = ()) -> None:
        self._servers = servers
        self._mapping = mapping
        self._signal = signal
        self._player = player
        self._clock = clock
        self._state = state
        self._listeners = list(listeners)
        self._reporters: Dict[str, Reporter] = {}
        self._current: Optional[ItemRef] = None
        self._current_file = ""         # positions count only while this file plays
        self._paused = False
        self._waiting: Optional[_Waiting] = None
        # kept stop reports the server took (on their backoff, at a start, in flush_kept)
        # since the queue of play state last asked
        self._reported: Dict[ItemRef, datetime] = {}

    def handle(self, event: PlayerEvent) -> None:
        try:
            self._handle(event)
        except Exception:  # the worker outlives any one event
            _LOG.exception("player event %s failed", event.kind.value)

    def tick(self) -> None:
        try:
            self._tick()
        except Exception:
            _LOG.exception("playback tick failed")

    def _handle(self, event: PlayerEvent) -> None:
        kind = event.kind
        if kind is EventKind.STARTED:
            self._on_started(event)
            return
        if kind in (EventKind.STOPPED, EventKind.ENDED):
            self._on_stopped(kind)
            return
        if self._current is None:
            return
        reporter = self._reporter(self._current)
        if kind is EventKind.PAUSED:
            self._paused = True
            reporter.paused(self._position())
        elif kind is EventKind.RESUMED:
            self._paused = False
            reporter.resumed(self._position())
        elif kind is EventKind.SEEKED:
            reporter.seeked(event.position)

    def _on_started(self, event: PlayerEvent) -> None:
        self._waiting = None            # a newer start replaces one still waiting
        self._stop_current(ended=False)
        self._state.mark_started(event.video)
        ref = event.ref
        if ref is None:
            _LOG.debug("not our playback")   # a foreign URL may carry a token
            return
        resolved = _resolved(event.session)
        if resolved is not None:
            self._start(ref, event.file, resolved)
        else:
            self._waiting = _Waiting(ref, event.file, self._clock.monotonic())
            self._state.playing = ref

    def _on_stopped(self, kind: EventKind) -> None:
        self._waiting = None            # stopped before we knew the item: no report
        self._stop_current(ended=kind is EventKind.ENDED)
        self._state.mark_stopped()

    def _tick(self) -> None:
        for reporter in list(self._reporters.values()):
            reporter.flush()
            self._deliver(reporter)
        w = self._waiting
        if w is not None:
            if self._player.playing_file() != w.file:
                self._waiting = None
                self._state.playing = None
            else:
                resolved = _resolved(self._player.session() or "")
                if resolved is None and self._clock.monotonic() - w.since >= START_WAIT_SECONDS:
                    _LOG.info("no session for %s, reporting without one", w.ref.item_id)
                    resolved = Resolved(w.file, [], "", DIRECT, w.ref.item_id)
                if resolved is not None:
                    self._waiting = None
                    self._start(w.ref, w.file, resolved)
        if self._current is not None:
            position = self._position()
            if position is not None:
                self._reporter(self._current).tick(position, self._paused)
                for listener in self._listeners:
                    self._tell(listener.position, position)

    def flush_kept(self, connection_id: Optional[str] = None) -> None:
        """The connection is back (Task 22): send its kept stop reports, or all of them."""
        try:
            for cid, reporter in list(self._reporters.items()):
                if connection_id is None or cid == connection_id:
                    reporter.flush_kept()
                    self._deliver(reporter)
        except Exception:
            _LOG.exception("sending kept stop reports failed")

    def take_reported(self, connection_id: Optional[str] = None) -> Dict[ItemRef, datetime]:
        """The items of kept stop reports sent since the last call, of one connection (None:
        all), with the time of their stop (Kodi's clock); forget them here. A newer
        LastPlayedDate on the server from such a report is ours."""
        taken = {r: at for r, at in self._reported.items()
                 if connection_id is None or r.connection_id == connection_id}
        for ref in taken:
            del self._reported[ref]
        return taken

    def _position(self) -> Optional[float]:
        """The player's position, only while it still plays the current item's file.

        A playlist moves on before its events are drained: the next file's position is
        not the stopped item's.
        """
        if self._player.playing_file() != self._current_file:
            return None
        return self._player.position()

    def _start(self, ref: ItemRef, file: str, resolved: Resolved) -> None:
        runtime = self._player.runtime() or 0.0
        reporter = self._reporter(ref)
        reporter.started(ref, resolved, self._player.position() or 0.0, runtime)
        self._deliver(reporter)
        self._current, self._current_file, self._paused = ref, file, False
        self._state.playing = ref
        self._state.note_own(ref)
        for listener in self._listeners:
            self._tell(listener.started, ref, resolved, runtime)

    def _stop_current(self, ended: bool) -> None:
        ref, self._current = self._current, None
        if ref is None:
            return
        reporter = self._reporter(ref)
        if ended:
            reporter.ended()
        else:
            reporter.stopped(None)      # Kodi no longer has a position in the callback
        self._state.playing = None
        self._state.note_own(ref)
        for listener in self._listeners:
            self._tell(listener.stopped)
        self._deliver(reporter)

    @staticmethod
    def _tell(call: Callable, *args) -> None:
        """A failing listener costs neither the report nor the other listeners."""
        try:
            call(*args)
        except Exception:
            _LOG.exception("playback listener failed")

    def _reporter(self, ref: ItemRef) -> Reporter:
        reporter = self._reporters.get(ref.connection_id)
        if reporter is None:
            reporter = Reporter(self._servers(ref.connection_id), self._clock)
            self._reporters[ref.connection_id] = reporter
        return reporter

    def _deliver(self, reporter: Reporter) -> None:
        """The server took a stop: its user data is now the truth, also in Kodi."""
        stopped = reporter.take_stopped()
        for ref, at in reporter.take_kept_sent().items():
            self._reported[ref] = max(at, self._reported.get(ref, at))
        for ref, runtime in stopped:
            try:
                self._write_user_data(ref, runtime)
            except Exception:
                _LOG.exception("user data after the stop of %s failed", ref.item_id)

    def _write_user_data(self, ref: ItemRef, runtime: float) -> None:
        entry = self._mapping.get_item(ref)
        if entry is None:
            return                      # not in the Kodi library
        ud = self._servers(ref.connection_id).user_data(ref.item_id)
        total = self._mapping.runtime_of(ref) or runtime or None
        try:
            self._signal.apply_user_data(entry[0], ud, total=total, of=ref)
        except NotOurRow as error:      # the drift repair fetches the item again
            _LOG.warning("play state of %s not written in Kodi: %s", ref.item_id, error)
            return
        self._mapping.set_user_data(ref, ud)


def _resolved(session: str) -> Optional[Resolved]:
    if not session:
        return None
    try:
        return Resolved.from_json(session)
    except (ValueError, KeyError, TypeError):
        _LOG.warning("unreadable session property")
        return None
