"""Collecting server changes into one coalesced flush: after a quiet spell, or at the latest."""
from __future__ import annotations

import threading
from typing import Callable, Dict, Optional

from ..domain.events import Change, coalesce
from ..domain.model import ItemRef
from ..ports.clock import Clock

Changes = Dict[ItemRef, Change]


class EventBuffer:
    """``flush`` runs ``quiet_s`` after the last change or ``max_s`` after the first one.

    A dict returned by ``flush`` holds changes it could not apply yet (metadata during
    playback); they go back into the buffer and are retried at the next flush window.

    ``add`` comes from the websocket thread, ``tick`` from the service loop. ``flush`` runs
    outside the lock, so changes added meanwhile wait for the next window.
    """

    def __init__(self, flush: Callable[[Changes], Optional[Changes]], clock: Clock,
                 quiet_s: float = 2.0, max_s: float = 10.0) -> None:
        self._flush = flush
        self._clock = clock
        self._quiet = quiet_s
        self._max = max_s
        self._pending: Changes = {}
        self._first = 0.0
        self._last = 0.0
        self._lock = threading.Lock()

    def add(self, change: Change) -> None:
        with self._lock:
            now = self._clock.monotonic()
            if not self._pending:
                self._first = now
            self._last = now
            self._merge({change.ref: change}, newer=True)

    def tick(self) -> None:
        """Called every 0.5 s by the service loop."""
        with self._lock:
            if not self._pending:
                return
            now = self._clock.monotonic()
            if now - self._last < self._quiet and now - self._first < self._max:
                return
            batch, self._pending = self._pending, {}
        try:
            held = self._flush(batch)
        except Exception:
            self._requeue(batch)
            raise
        if isinstance(held, dict) and held:
            self._requeue(held)

    def _requeue(self, changes: Changes) -> None:
        with self._lock:
            if not self._pending:
                self._first = self._last = self._clock.monotonic()
            self._merge(changes, newer=False)

    def _merge(self, changes: Changes, newer: bool) -> None:
        for ref, change in changes.items():
            old = self._pending.get(ref)
            if old is None:
                self._pending[ref] = change
            else:
                ordered = [old, change] if newer else [change, old]
                self._pending[ref] = coalesce(ordered)[ref]
