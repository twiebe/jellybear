"""Jellyfin websocket: library and user-data change events, with keepalive and reconnect.

Runs on its own thread and only calls the injected callbacks (which enqueue); it never
touches a store.
"""
from __future__ import annotations

import json
import ssl
import threading
from typing import Callable, Iterator, List, Optional
from urllib.parse import quote

import websocket as _ws

from ... import log
from ...domain.events import Change, ChangeKind
from ...domain.model import ItemRef
from ...ports.clock import Clock
from . import dto

_log = log.get("websocket")

_BACKOFF = (1, 2, 5, 10, 30)
_SLICE = 0.5  # reconnect waits are cut in slices so stop() is noticed within a second


def backoff() -> Iterator[int]:
    """1, 2, 5, 10, 30, then 60 forever."""
    for seconds in _BACKOFF:
        yield seconds
    while True:
        yield 60


def _norm(guid: Optional[str]) -> str:
    return (guid or "").replace("-", "").lower()


class ServerSocket:
    def __init__(self, base_url: str, token: str, device_id: str, verify_tls: bool,
                 connection_id: str, on_change: Callable[[Change], None],
                 on_state: Callable[[bool], None], on_restart: Callable[[], None],
                 clock: Clock, user_id: Optional[str] = None,
                 on_rejected: Optional[Callable[[], None]] = None) -> None:
        base = base_url.rstrip("/")
        if base.startswith("https://"):
            base = "wss://" + base[len("https://"):]
        elif base.startswith("http://"):
            base = "ws://" + base[len("http://"):]
        self._url = "%s/socket?ApiKey=%s&deviceId=%s" % (base, quote(token, safe=""),
                                                         quote(device_id, safe=""))
        self._token = token
        self._sslopt = None if verify_tls else {"cert_reqs": ssl.CERT_NONE}
        self._connection_id = connection_id
        self._on_change = on_change
        self._on_state = on_state
        self._on_restart = on_restart
        self._on_rejected = on_rejected
        self._tag = "websocket of %s" % connection_id   # two sockets share one log
        self._refused = 0               # status of the last handshake the server turned down
        self._rejected = False          # the token is dead: no more handshakes with it
        self._clock = clock
        self._user_id = _norm(user_id)
        self._stopped = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._app = None
        self._backoff = backoff()
        self._connected = False
        self._keepalive_stop: Optional[threading.Event] = None
        self._keepalive: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._last_rx = clock.monotonic()

    @property
    def url(self) -> str:
        return self._url

    def _masked(self, text: object) -> str:
        return log.mask(str(text), [self._token])

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="jellybear-ws", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopped.set()
        self._stop_keepalive()
        app = self._app
        if app is not None:
            app.keep_running = False
            sock = getattr(app, "sock", None)
            if sock is not None:
                try:
                    sock.abort()
                except Exception:
                    pass
            stop_ping = getattr(app, "stop_ping", None)
            if stop_ping is not None:
                stop_ping.set()
            try:
                app.close()
            except Exception:
                pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(1.0)

    # --- thread ---

    def _run(self) -> None:
        while not self._stopped.is_set():
            app = _ws.WebSocketApp(self._url, on_open=self._on_open, on_message=self._on_msg,
                                   on_error=self._on_error, on_close=self._on_close)
            self._app = app
            if self._stopped.is_set():
                break
            try:
                # No ping_timeout: Kestrel sends an unsolicited pong every 2 minutes, which
                # websocket-client reads as a late answer and drops the link. The keepalive
                # loop watches for silence instead.
                app.run_forever(sslopt=self._sslopt, ping_interval=30)
            except Exception as error:
                _log.warning("%s failed: %s", self._tag, self._masked(error))
            self._stop_keepalive()
            self._set_state(False)
            if self._stopped.is_set() or self._rejected:
                break
            delay = next(self._backoff)
            if self._refused:
                _log.warning("%s: handshake %d, again in %d s", self._tag, self._refused, delay)
                self._refused = 0
            else:
                _log.info("%s: again in %d s", self._tag, delay)
            if self._pause(delay):
                break

    def _pause(self, seconds: float) -> bool:
        """Wait between reconnects. True when stopped or aborted."""
        left = float(seconds)
        while left > 0:
            step = min(_SLICE, left)
            if self._clock.wait(step) or self._stopped.is_set():
                return True
            left -= step
        return self._stopped.is_set()

    def _set_state(self, up: bool) -> None:
        if self._connected == up:
            return
        self._connected = up
        self._on_state(up)

    # --- websocket-client callbacks ---

    def _on_open(self, ws) -> None:
        _log.info("%s open", self._tag)
        self._last_rx = self._clock.monotonic()
        self._backoff = backoff()
        self._set_state(True)

    def _on_error(self, ws, error) -> None:
        _log.warning("%s error: %s", self._tag, self._masked(error))
        status = getattr(error, "status_code", None) if isinstance(
            error, _ws.WebSocketBadStatusException) else None
        if status in (401, 403):
            # Jellyfin answers an unknown or revoked token on /socket with 403: retrying
            # cannot help, a new sign-in builds a new socket
            if not self._rejected:
                self._rejected = True
                _log.warning("%s: token rejected (%d), waiting for a new sign-in",
                             self._tag, status)
                if self._on_rejected is not None:
                    self._on_rejected()
        elif isinstance(status, int):
            self._refused = status

    def _on_close(self, ws, code=None, reason=None) -> None:
        _log.info("%s closed", self._tag)
        self._set_state(False)

    def _on_msg(self, ws, message) -> None:
        self._last_rx = self._clock.monotonic()
        self._on_message(message)

    # --- messages ---

    def _on_message(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except (ValueError, TypeError):
            _log.debug("ignoring unparsable websocket message")
            return
        if not isinstance(msg, dict):
            _log.debug("ignoring websocket message that is not an object")
            return
        kind = msg.get("MessageType")
        data = msg.get("Data")
        try:
            if kind == "ForceKeepAlive":
                self._start_keepalive(data)
            elif kind == "LibraryChanged":
                self._library_changed(data)
            elif kind == "UserDataChanged":
                self._user_data_changed(data)
            elif kind in ("ServerRestarting", "ServerShuttingDown"):
                self._on_restart()
        except Exception as error:      # never raise into websocket-client
            _log.warning("%s message %s failed: %s", self._tag, kind, self._masked(error))

    def _library_changed(self, data: object) -> None:
        if not isinstance(data, dict):
            _log.debug("ignoring LibraryChanged without an object")
            return
        for key, change_kind in (("ItemsAdded", ChangeKind.UPDATED),
                                 ("ItemsUpdated", ChangeKind.UPDATED),
                                 ("ItemsRemoved", ChangeKind.REMOVED)):
            ids = data.get(key)
            if not isinstance(ids, list):
                if ids:
                    _log.debug("ignoring %s that is not a list", key)
                continue
            for item_id in ids:
                if not item_id or not isinstance(item_id, str):
                    continue
                self._on_change(Change(ItemRef(self._connection_id, str(item_id)), change_kind))

    def _user_data_changed(self, data: object) -> None:
        if not isinstance(data, dict):
            _log.debug("ignoring UserDataChanged without an object")
            return
        if self._user_id and _norm(data.get("UserId")) != self._user_id:
            return
        entries = data.get("UserDataList")
        if not isinstance(entries, list):
            if entries:
                _log.debug("ignoring UserDataList that is not a list")
            return
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            item_id = entry.get("ItemId")
            if not item_id or not isinstance(item_id, str):
                continue
            self._on_change(Change(ItemRef(self._connection_id, str(item_id)),
                                   ChangeKind.USERDATA, dto.to_user_data(entry)))

    # --- keepalive ---

    def _start_keepalive(self, seconds) -> None:
        try:
            interval = float(seconds) / 2
        except (TypeError, ValueError):
            return
        if interval <= 0:
            return
        with self._lock:
            self._stop_keepalive_locked()
            halt = threading.Event()
            app = self._app
            thread = threading.Thread(target=self._keepalive_loop, args=(app, interval, halt),
                                      name="jellybear-ws-keepalive", daemon=True)
            self._keepalive_stop, self._keepalive = halt, thread
            thread.start()

    def _keepalive_loop(self, app, interval: float, halt: threading.Event) -> None:
        payload = json.dumps({"MessageType": "KeepAlive"})
        while not halt.is_set() and not self._stopped.is_set():
            if self._clock.wait(interval) or halt.is_set():
                return
            silent = self._clock.monotonic() - self._last_rx
            if silent > 2 * interval + 10:
                if not halt.is_set() and not self._stopped.is_set():
                    _log.info("%s silent for %d s, reconnecting", self._tag, silent)
                    try:
                        app.close()     # this loop's own app, never a newer one
                    except Exception as error:
                        _log.debug("%s close failed: %s", self._tag, self._masked(error))
                return
            try:
                app.send(payload)
            except Exception as error:
                # a half-open link would otherwise stay up, unwatched, until TCP gives up
                _log.info("%s keepalive failed, reconnecting: %s", self._tag, self._masked(error))
                if not halt.is_set() and not self._stopped.is_set():
                    try:
                        app.close()     # this loop's own app, never a newer one
                    except Exception as close_error:
                        _log.debug("%s close failed: %s", self._tag, self._masked(close_error))
                return

    def _stop_keepalive(self) -> None:
        with self._lock:
            self._stop_keepalive_locked()

    def _stop_keepalive_locked(self) -> None:
        if self._keepalive_stop is not None:
            self._keepalive_stop.set()
        self._keepalive_stop = self._keepalive = None
