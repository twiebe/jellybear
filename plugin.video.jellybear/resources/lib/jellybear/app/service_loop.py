"""The service's one worker loop (R12).

The thread that calls ``run`` owns both sqlite connections and does all store and mapping
work. Websocket threads, Kodi's player and monitor callbacks and the IPC thread only put
onto ``commands`` (or into a connection's EventBuffer); the loop drains the queue every
CYCLE seconds:

    drain -> buffer.tick -> sync.tick -> signal.tick -> playback.tick -> userdata.tick
    -> timers -> the catch-ups requested meanwhile

Catch-up requests are folded at the queue: any number of them for a connection between two
drains make one run (Review Focus 5). Long work (first sync, catch-up) runs on this thread
between the ticks. Its abort checks and its waits for playback go through ``sync_clock``,
which keeps the player events and the playback worker going meanwhile and records socket
state and catch-up requests at once. Other commands, and the server calls of a reconnect,
wait for the loop; IPC work among them interrupts the first sync or catch-up at its next
page or series, and the loop asks for it again (R19). The run that resumes it does not give
way again.
"""
from __future__ import annotations

import json
import queue
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import partial
from typing import (Callable, Collection, Dict, Iterable, List, Optional, Sequence, Set, Tuple,
                    TypeVar)

from .. import log, strings
from ..domain import gate
from ..domain.errors import AuthRejected, ConnectionLost, ItemError
from ..domain.events import Change, ChangeKind
from ..domain.gate import KodiState
from ..domain.model import Connection, ItemRef, Library, Mode
from ..ports.clock import Clock
from ..ports.library_store import StoreBusy
from ..ports.mapping_store import MappingStore
from ..ports.media_server import MediaServer
from ..ports.player import PlayerEvent
from .connection_service import LEAVING_KEY, LOGOUT_TIMEOUT, remember_connections
from .event_buffer import EventBuffer
from .rebuild_service import take_strangers
from .sync_service import SYNCED_TYPES

_LOG = log.get("service")
_T = TypeVar("_T")

CYCLE = 0.5
# after a cycle that raised: 1, 5, 30, 60 s, then every 60 s; a good cycle starts over
ERROR_PAUSES = (1.0, 5.0, 30.0, 60.0)
BUSY_PAUSE = 10.0              # after Kodi's DB stayed locked: no store work meanwhile (M1)
IDLE_CATCH_UP = 15 * 60.0       # design 7.4: every 15 min, only while Kodi is idle
DOWN_CATCH_UP = 2 * 60.0        # every 2 min while the websocket is down
# after a first sync or catch-up failed with the socket up (a 5xx, say): 1, 2, 5, 15 min,
# then every 15 min; a run without failure starts over
FAILED_RETRY = (60.0, 120.0, 300.0, 900.0)
ART_RETRY = 60.0               # after a failed artwork page
REMOVAL_RETRY = 60.0            # after a failed removal of a connection's rows
RENEW_RETRY = 60.0              # ConnectionService.renew keeps its own backoff
RENEW_ASKED = 10.0              # a 401 the user met while signed out: sign in now, this often
KEPT_RETRY = 2 * 60.0           # without sync there is no reconnect to send kept reports;
                                # play state the server did not get goes on this beat too
# connections whose rebuild from the settings is not done yet: a rebuild stopped between
# chunks (Kodi quit) goes on at the next start
REBUILD_KEY = "rebuild.due"
STOP_SECONDS = 1.2              # sockets and workers together; the IPC server takes about 0.5 s
_MAX_DRAIN = 1000
# inside a first sync or catch-up these only set flags or requests: they run at once (a
# reconnect's server calls wait for the loop, see _socket_state)
_HEX_ID = re.compile(r"[0-9a-f]{32}")     # connection ids own_connection_ids lists (R20)
_AT_ONCE = frozenset(("socket", "restart", "catch_up"))
# IPC work the user waits for: deferred, it interrupts the running first sync or catch-up
_INTERRUPTS = frozenset(("connections_changed", "rebuild", "refresh", "retry_failed"))


@dataclass
class _RetryRun:
    """A retry of the failed items over the connections; kept while a busy DB cuts it."""

    done: Set[str] = field(default_factory=set)
    written: int = 0
    left: int = 0
    failed: int = 0


@dataclass(frozen=True)
class Command:
    """Work for the loop from another thread. ``op``: socket (value: (generation, up)),
    restart, socket_auth (value: generation), catch_up (value: reason), auth, rebuild,
    connections_changed, strangers (value: connection ids), deleted (value: item ids)."""

    op: str
    connection_id: str = ""
    value: object = None


@dataclass
class Parts:
    """What composition builds per connection; rebuilt when its token or its connection
    changes."""

    server: MediaServer
    sync: Optional[object] = None       # SyncService; None while sync is off
    socket: Optional[object] = None     # ServerSocket


@dataclass(frozen=True)
class Callbacks:
    """Handed to make_parts: the websocket's callbacks enqueue; ``sync_clock`` is the
    clock a SyncService waits on."""

    on_change: Callable[[Change], None]
    on_state: Callable[[bool], None]
    on_restart: Callable[[], None]
    on_rejected: Callable[[], None]
    sync_clock: Clock


MakeParts = Callable[[Connection, Callbacks], Parts]


@dataclass(frozen=True)
class KodiDbs:
    """Kodi's DBs as an open late in the loop gives them (db_opener.KodiDbOpener): what the
    Service takes at build time when they open at once. ``closers``: their connections."""
    sync_enabled: bool
    rebuild: object = None
    artwork: object = None
    synced_types: Collection[str] = SYNCED_TYPES
    closers: Sequence[Callable[[], None]] = ()
    sync_off_notice: bool = False
    music_off_notice: bool = False
    notice: int = strings.KODI_UNKNOWN      # the text of either notice


class Servers:
    """The current connection and server of each connection id, for every thread.

    ``server(cid)`` hands out a stand-in that always forwards to the newest server, so the
    playback worker keeps working after a token renewal rebuilt the connection.
    """

    def __init__(self) -> None:
        self._entries: Dict[str, Tuple[Connection, MediaServer]] = {}
        self._on_auth: Optional[Callable[[str, MediaServer], None]] = None
        self._on_drop: Optional[Callable[[str], None]] = None

    def watch_auth(self, on_auth: Callable[[str, MediaServer], None]) -> None:
        """``on_auth(cid, server)`` runs (on the caller's thread) when a call through a
        stand-in got AuthRejected; the exception still reaches the caller."""
        self._on_auth = on_auth

    def watch_drop(self, on_drop: Callable[[str], None]) -> None:
        """``on_drop(cid)`` runs (on the dropping thread) after a connection was dropped."""
        self._on_drop = on_drop

    def auth_rejected(self, cid: str, server: MediaServer) -> None:
        """A call on ``server`` got AuthRejected: tells the watcher (see watch_auth)."""
        if self._on_auth is not None:
            self._on_auth(cid, server)

    def set(self, conn: Connection, server: MediaServer) -> None:
        self._entries = dict(self._entries, **{conn.id: (conn, server)})

    def drop(self, cid: str) -> None:
        entries = dict(self._entries)
        entries.pop(cid, None)
        self._entries = entries
        if self._on_drop is not None:
            self._on_drop(cid)

    def connection(self, cid: str) -> Optional[Connection]:
        entry = self._entries.get(cid)
        return entry[0] if entry else None

    def current(self, cid: str) -> MediaServer:
        entry = self._entries.get(cid)
        if entry is None:
            raise ItemError("unknown connection")
        return entry[1]

    def server(self, cid: str) -> MediaServer:
        return _CurrentServer(self, cid)  # type: ignore[return-value]


class _CurrentServer:
    def __init__(self, servers: Servers, cid: str) -> None:
        self._servers = servers
        self._cid = cid

    def __getattr__(self, name: str):
        server = self._servers.current(self._cid)
        attr = getattr(server, name)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            try:
                return attr(*args, **kwargs)
            except AuthRejected:
                self._servers.auth_rejected(self._cid, server)
                raise
        return call


@dataclass
class _Runtime:
    conn: Connection
    parts: Parts
    buffer: EventBuffer
    connected: bool = False
    outage: bool = False                # "Server nicht erreichbar" shown for this outage
    auth_failed: bool = False
    down_since: float = 0.0
    last_attempt: float = 0.0           # last catch-up, successful or not
    failed: bool = False                # the last sync run failed (not as an outage)
    failures: int = 0                   # sync runs failed in a row: the retry's backoff
    last_renew: float = 0.0
    callbacks: Optional[Callbacks] = None
    leaving: bool = False               # removed: no socket, sync or timers; keeps its server
    token: Optional[str] = None         # the token its parts were built with
    generation: int = 0                 # of its parts; socket events of an older one are stale
    reconnected: bool = False           # socket up during a sync: capabilities, kept reports due
    busy: bool = False                  # Kodi's DB stayed locked in this sync run (M1)
    socket_on: bool = False             # its socket was started and not stopped since


class _SyncClock:
    """The clock of the SyncServices: a wait keeps the playback side of the loop going.

    ``interrupt``: IPC work waits. While ``yielding`` (a first sync or catch-up runs) a wait
    then answers True, as for Kodi's abort, so the run stops at its next check; a first sync
    keeps its page progress, a catch-up stays pending. Drift repair and a flush's page burst
    do not yield: the burst would start over at its first page.
    """

    def __init__(self, clock: Clock, pump: Callable[[], None]) -> None:
        self._clock = clock
        self._pump = pump
        self.interrupt = False
        self.yielding = False

    def now(self):
        return self._clock.now()

    def monotonic(self) -> float:
        return self._clock.monotonic()

    def wait(self, seconds: float) -> bool:
        self._pump()
        if self.interrupt and self.yielding:
            return True
        return self._clock.wait(seconds)


class Service:
    def __init__(self, *, commands: "queue.Queue", clock: Clock, mapping: MappingStore,
                 make_parts: MakeParts, servers: Servers, renew: Callable[..., bool],
                 playback, userdata, signal, state: Callable[[], KodiState],
                 notify: Callable[[str], None], text: Callable[[int], str] = strings.get,
                 sync_enabled: bool = True, rebuild=None, ipc=None,
                 resolve: Optional[Callable[[dict], dict]] = None,
                 closers: Sequence[Callable[[], None]] = (), sync_off_notice: bool = True,
                 keep: Sequence[object] = (), artwork=None,
                 token_of: Callable[[str], Optional[str]] = lambda cid: None,
                 forget: Callable[[str], None] = lambda cid: None,
                 drop_leftovers: Callable[[Iterable[str]], None] = lambda ids: None,
                 synced_types: Collection[str] = SYNCED_TYPES,
                 music_off_notice: bool = False, move=None,
                 ok: Callable[[str, str], None] = lambda heading, text: None,
                 move_enabled: Callable[[], bool] = lambda: False, opener=None,
                 off_text: int = strings.KODI_UNKNOWN,
                 stoppers: Sequence[Callable[[float], None]] = (),
                 precacher=None, art_progress=None) -> None:
        """``synced_types``: the library types the sync writes (music only with a music
        DB); ``music_off_notice``: tell the user once that music is off. ``move``: the
        MoveService of jellyfin-kodi's rows (None while sync is off); ``ok`` shows its
        advice while ``move_enabled`` (the add-on is still enabled). ``opener``: Kodi's DBs
        were locked at build time; the loop asks its ``due()`` and ``try_open()`` (a KodiDbs
        or None) until they open, sync off meanwhile. ``precacher``: the ArtPrecacher the
        loop gives the art URLs of a library sweep whenever its ``sweep_due``;
        ``art_progress``: its ArtProgress, ticked each cycle and inside a sync."""
        self._commands = commands
        self._clock = clock
        self._mapping = mapping
        self._make_parts = make_parts
        self._servers = servers
        self._renew = renew
        self._playback = playback
        self._userdata = userdata
        self._signal = signal
        self._state = state
        self._notify = notify
        self._text = text
        self._sync_enabled = sync_enabled
        self._rebuild = rebuild
        self._ipc = ipc
        self._resolve = resolve
        self._closers = list(closers)
        self._stoppers = list(stoppers)     # worker threads: stop(seconds) ends them in time
        self._sync_off_notice = sync_off_notice
        self._synced_types = frozenset(synced_types)
        self._music_off_notice = music_off_notice
        self._off_text = off_text       # what either off notice says
        self._keep = list(keep)         # Kodi calls back (player, monitor) while they live
        self._token_of = token_of
        self._forget = forget           # a connection's token and password
        self._drop_leftovers = drop_leftovers   # secrets copies of removed connections
        self._artwork = artwork
        self._move = move
        self._precacher = precacher
        self._art_progress = art_progress
        self._ok = ok
        self._move_enabled = move_enabled
        self._opener = opener
        self._move_due = False          # jellyfin-kodi's rows, same gate
        self._move_asked = False        # the user asked for the run in this Kodi session
        self._rts: Dict[str, _Runtime] = {}
        self._requests: Dict[str, str] = {}     # catch-up: cid -> first reason
        self._deferred: List[object] = []
        self._pumping = False
        self._unsynced_logged: set = set()      # (cid, library id) of unsupported types
        self._last_queued = 0.0     # kept stop reports, then queued play state (R23)
        # cid -> item -> stop time of its kept report the server took; kept while the item
        # has a queued play state, so a flush cut short does not lose it
        self._reported: Dict[str, Dict[ItemRef, datetime]] = {}
        self._removals_due = False      # removals held back by playback
        self._retry_due = False         # retry_failed asked for, runs once playback allows
        self._rebuild_due = False       # the settings' rebuild, same gate
        self._refresh_due: Set[ItemRef] = set()     # context menu refreshes, same gate
        self._drift_due = False         # Kodi cleaned its library: repair, same gate
        self._art_due = False           # artwork rewrite pages, one per cycle
        self._art_retry_at = 0.0
        self._removal_retry_at = 0.0    # a failed removal of a leaving connection, 0: none
        self._resumed: Set[str] = set()     # cids whose last sync gave way: the next one does not
        self._busy_until = 0.0          # Kodi's DB stayed locked: no store work until then
        self._retry_run: Optional[_RetryRun] = None     # a retry the lock cut short
        self._sync_clock = _SyncClock(clock, self._pump)
        # the playback side and IPC resolve call through Servers: a 401 there renews too
        servers.watch_auth(lambda cid, server: commands.put(Command("auth", cid, server)))

    @property
    def commands(self) -> "queue.Queue":
        return self._commands

    # life cycle

    def run(self) -> None:
        try:
            try:
                self.start()
            except Exception:           # M8: the loop goes on; what start missed is done
                _LOG.exception("service start failed, the loop goes on")
                self._after_failed_start()
            failures = 0
            while not self._clock.wait(0):
                try:
                    self.cycle()
                except Exception:       # M8: one error must not end sync, reports and IPC
                    failures += 1
                    pause = ERROR_PAUSES[min(failures, len(ERROR_PAUSES)) - 1]
                    _LOG.exception("service cycle failed, next in %d s", pause)
                else:
                    failures = 0
                    pause = CYCLE
                if self._clock.wait(pause):
                    break
        finally:
            self.stop()

    def start(self) -> None:
        self._last_queued = self._clock.monotonic()
        if self._ipc is not None:
            try:
                self._ipc.start()
            except Exception:
                _LOG.exception("IPC server did not start")
        if not self._sync_enabled and self._sync_off_notice:
            self._notify(self._text(self._off_text))
        elif self._sync_enabled and self._music_off_notice:
            self._notify(self._text(self._off_text))
        remember_connections(self._mapping)    # seeds the key on a file from before it
        stored = self._mapping.connections()
        try:
            self._drop_leftovers([conn.id for conn in stored])
        except Exception as exc:        # e.g. the lock: the next start or forget does it
            _LOG.warning("secrets leftovers not removed: %s", exc)
        leaving = set(self._leaving())
        for conn in stored:
            self._add(conn).leaving = conn.id in leaving
        self._remove_leaving()
        if self._sync_enabled:
            self._start_sync()

    def _start_sync(self) -> None:
        """The start's work on Kodi's DBs: at start, or once they open late."""
        self._remove_orphans()
        for rt in self._active():
            if self._store_busy():
                self._drift_due = True      # after the busy pause
            else:
                self._guard(rt, "drift repair",
                            lambda rt=rt: self._hold(rt, rt.parts.sync.repair_drift()),
                            busy=self._drift_again)
            self._drop_unsynced(rt)
        self._move_due = self._move is not None and self._move.due()    # a run Kodi's quit cut
        pending = self._rebuilds_due()
        if pending:                         # Kodi quit during a rebuild: it goes on as due
            self._rebuild_due = True        # work, and its fresh sync replaces the start sync
        for rt in self._active():
            if self._clock.wait(0):
                return
            self._start_socket(rt)
            if rt.conn.id not in pending:
                self._sync_start(rt, "start")

    def _open_late(self) -> None:
        """Kodi's DBs were locked at start: once they open, the service goes on as after a
        normal start; a schema found unknown then is told as at start."""
        if self._opener is None or not self._opener.due():
            return
        dbs = self._opener.try_open()
        if dbs is None:
            return
        self._closers[:0] = dbs.closers
        if not dbs.sync_enabled:
            self._opener = None
            if dbs.sync_off_notice:
                self._notify(self._text(dbs.notice))
            self._remove_leaving()          # without rows, as with sync off at start
            return
        # sync on before the opener goes: the IPC thread asks one or the other (M-4)
        self._sync_enabled = True
        self._rebuild, self._artwork = dbs.rebuild, dbs.artwork
        self._synced_types = frozenset(dbs.synced_types)
        self._opener = None
        if dbs.music_off_notice:
            self._notify(self._text(dbs.notice))
        for rt in self._rts.values():       # now with their sync service and socket
            rt.parts = self._make_parts(rt.conn, rt.callbacks)
            self._servers.set(rt.conn, rt.parts.server)
        self._removals_due = bool(self._leaving())     # held while the DBs were locked
        self._start_sync()

    def _after_failed_start(self) -> None:
        """Connections that start left without a socket get it and a sync request; the
        due flags of the removals and the drift repair make the loop redo the rest."""
        self._removals_due = self._drift_due = True
        try:    # a start that failed before its connections were added
            leaving = set(self._leaving())
            for conn in self._mapping.connections():
                if conn.id not in self._rts:
                    self._add(conn).leaving = conn.id in leaving
        except Exception:
            _LOG.exception("connections not loaded after the failed start")
        if not self._sync_enabled:
            return
        try:
            pending = self._rebuilds_due()
        except Exception:
            _LOG.exception("due rebuilds not read after the failed start")
            pending = set()
        if pending:                         # their rebuild's fresh sync replaces the start
            self._rebuild_due = True
        try:
            self._move_due = self._move is not None and self._move.due()
        except Exception:
            _LOG.exception("due jellyfin-kodi removal not read after the failed start")
        for rt in self._active():
            if not rt.socket_on:
                self._start_socket(rt)
                if rt.conn.id not in pending:
                    self._request(rt.conn.id, "start")

    def stop(self) -> None:
        sockets = [rt.parts.socket for rt in self._rts.values() if rt.parts.socket is not None]
        threads = [threading.Thread(target=_quietly, args=(s.stop,), daemon=True)
                   for s in sockets]
        threads += [threading.Thread(target=_quietly, args=(partial(stop, STOP_SECONDS),),
                                     daemon=True) for stop in self._stoppers]
        for t in threads:
            t.start()
        if self._ipc is not None:
            _quietly(self._ipc.stop)
        deadline = self._clock.monotonic() + STOP_SECONDS
        for t in threads:
            t.join(max(0.0, deadline - self._clock.monotonic()))
        if self._art_progress is not None:     # no bar or skin properties left behind
            _quietly(self._art_progress.close)
        for close in self._closers:
            _quietly(close)
        _LOG.info("service stopped")

    def cycle(self) -> None:
        self._sync_clock.interrupt = False     # the deferred IPC work runs now
        self._drain()
        for rt in list(self._rts.values()):
            self._reconnect(rt)
        if self._sync_enabled:
            for rt in self._active():
                if rt.parts.sync is None or rt.outage or rt.auth_failed:
                    continue
                if not self._store_busy():  # a buffer keeps its changes meanwhile
                    self._guard(rt, "changes", rt.buffer.tick)
                self._guard(rt, "sync tick", rt.parts.sync.tick)
        _quietly(self._signal.tick)
        self._playback.tick()
        self._userdata.tick()
        if self._signal.take_drift():   # a mapped row the play state found not its item's
            self._drift_due = True
        self._timers()
        self._run_requests()
        self._tick_art_progress()

    # IPC thread

    def handle_ipc(self, msg: dict) -> dict:
        """The IpcServer handler. "resolve" runs here on the IPC thread: it reads only the
        in-memory connections and the secrets file, no sqlite connection. The others are
        answered at once and done by the loop."""
        op = msg.get("op")
        if op == "resolve" and self._resolve is not None:
            return self._resolve(msg)     # a 401 is queued by Servers
        if op == "rebuild":
            if not self._sync_enabled:
                return {"ok": False, "error": "sync off"}
            self._commands.put(Command("rebuild"))
            return {"ok": True}
        if op == "retry_failed":
            if not self._sync_enabled:
                return {"ok": False, "error": "sync off"}
            self._commands.put(Command("retry_failed"))
            return {"ok": True}
        if op == "refresh_item":
            if not self._sync_enabled:
                return {"ok": False, "error": "sync off"}
            cid, item_id = msg.get("connection_id"), msg.get("item_id")
            if not (isinstance(cid, str) and cid and isinstance(item_id, str) and item_id):
                return {"ok": False, "error": "bad request"}
            self._commands.put(Command("refresh", cid, item_id))
            return {"ok": True}
        if op == "connections_changed":
            self._commands.put(Command("connections_changed"))
            return {"ok": True}
        if op == "item_deleted":
            return self._ipc_deleted(msg.get("connection_id"), msg.get("item_ids"))
        if op == "move_jellyfin_kodi":
            return self._ipc_move()
        if op == "remove_strangers":
            return self._ipc_strangers(msg.get("ids"))
        return {"ok": False, "error": "unknown op"}

    def _ipc_move(self) -> dict:
        if not self._sync_enabled or self._move is None:
            return {"ok": False, "error": "sync off"}
        self._commands.put(Command("move"))
        return {"ok": True}

    def _ipc_strangers(self, ids: object) -> dict:
        """The root's Yes to removing rows of ids this profile never knew (I5)."""
        if not (isinstance(ids, list) and ids
                and all(isinstance(cid, str) and _HEX_ID.fullmatch(cid) for cid in ids)):
            return {"ok": False, "error": "bad request"}
        if not self._sync_enabled and self._opener is None:
            return {"ok": False, "error": "sync off"}
        self._commands.put(Command("strangers", value=tuple(ids)))
        return {"ok": True}

    # the queue

    def _drain(self, defer: bool = False) -> None:
        if not defer and self._deferred:
            deferred, self._deferred = self._deferred, []
            for item in deferred:
                self._dispatch(item)
        for _ in range(_MAX_DRAIN):
            try:
                item = self._commands.get_nowait()
            except queue.Empty:
                return
            if defer and isinstance(item, Command) and item.op not in _AT_ONCE:
                self._deferred.append(item)
                if item.op in _INTERRUPTS:
                    self._sync_clock.interrupt = True
            else:
                self._dispatch(item)

    def _dispatch(self, item: object) -> None:
        try:
            if isinstance(item, PlayerEvent):
                self._playback.handle(item)
            elif isinstance(item, Command):
                self._command(item)
            elif hasattr(item, "method"):
                self._notification(item)
        except Exception:
            _LOG.exception("queued %s failed", type(item).__name__)

    def _pump(self) -> None:
        """Inside a sync service's abort check or wait: no store transaction is open, but
        the sync service is mid-run, so only the playback side runs and the commands that
        only set flags or requests; the others wait (_drain)."""
        if self._pumping:
            return
        self._pumping = True
        try:
            self._drain(defer=True)
            self._playback.tick()
            self._userdata.tick()
            self._tick_art_progress()
        finally:
            self._pumping = False

    def _tick_art_progress(self) -> None:
        if self._art_progress is None:
            return
        showing = any(getattr(rt.parts.sync, "showing", False) is True
                      for rt in self._rts.values())
        _quietly(lambda: self._art_progress.tick(showing))

    def _notification(self, note) -> None:
        if note.method == "VideoLibrary.OnUpdate":
            try:
                data = json.loads(note.data)
            except (TypeError, ValueError):
                _LOG.debug("unreadable OnUpdate")
                return
            self._userdata.on_kodi_update(data)
        elif note.method == "System.OnWake":
            for cid in self._rts:
                self._request(cid, "wake")
        elif note.method in ("VideoLibrary.OnCleanFinished", "AudioLibrary.OnCleanFinished"):
            # only a flag: several cleans in a row repair once, and _run_due waits for
            # the gate (this may arrive inside a sync's pump)
            self._drift_due = True
        elif note.method in ("VideoLibrary.OnRemove", "AudioLibrary.OnRemove"):
            self._kodi_removed(note.data)

    def _kodi_removed(self, data: str) -> None:
        """Kodi removed a row: "Remove from library", Kodi 21's manage versions. A mapped
        one is drift (I4): the repair drops its mapping row and fetches the item again, as
        after Kodi's clean. Our own removals write SQL, which Kodi does not announce; one
        announced anyway finds its mapping row gone already (R9) and is left alone."""
        try:
            payload = json.loads(data)
        except (TypeError, ValueError):
            _LOG.debug("unreadable OnRemove")
            return
        item = payload.get("item", payload) if isinstance(payload, dict) else None
        if not isinstance(item, dict):
            return
        kodi_type, kodi_id = item.get("type"), item.get("id")
        if not isinstance(kodi_type, str) or not isinstance(kodi_id, int):
            return
        if self._mapping.refs_for_kodi(kodi_type, kodi_id):
            _LOG.info("Kodi removed our %s %d: drift repair", kodi_type, kodi_id)
            self._drift_due = True

    def _command(self, cmd: Command) -> None:
        rt = self._rts.get(cmd.connection_id)
        if cmd.op == "socket" and rt is not None:
            generation, up = cmd.value      # type: ignore[misc]
            if generation == rt.generation and not rt.leaving:
                self._socket_state(rt, bool(up))
        elif cmd.op == "restart" and rt is not None:
            _LOG.info("server of %s restarts", rt.conn.id)
        elif cmd.op == "socket_auth" and rt is not None:
            # the websocket's handshake was refused: once per outage, and not for a socket
            # of an older token (its late 403 must not renew the new one)
            if cmd.value == rt.generation and not rt.leaving and not rt.auth_failed:
                if (not rt.last_renew
                        or self._clock.monotonic() - rt.last_renew >= RENEW_RETRY):
                    _LOG.info("websocket of %s: token rejected, signing in again", rt.conn.id)
                    self._auth_rejected(rt)
                else:
                    # a fresh token refused: a proxy in front of /socket, not a dead token
                    _LOG.warning("websocket of %s: refused with a fresh token, not signing in "
                                 "again", rt.conn.id)
        elif cmd.op == "catch_up" and rt is not None:
            self._request(rt.conn.id, str(cmd.value or "request"))
        elif cmd.op == "auth" and rt is not None and not rt.leaving:
            # once per outage; a 401 of a server replaced since is stale
            if cmd.value not in (None, rt.parts.server):
                pass
            elif not rt.auth_failed:
                self._auth_rejected(rt)
            elif self._clock.monotonic() - rt.last_renew >= RENEW_ASKED:
                # signed out and the user browses or plays: perhaps enabled again meanwhile
                self._auth_rejected(rt, now=True)
        elif cmd.op == "rebuild":
            if self._sync_enabled and self._rebuild is not None:
                self._mapping.meta_set(REBUILD_KEY, ",".join(rt.conn.id for rt in self._active()))
            self._rebuild_all()
        elif cmd.op == "retry_failed":
            self._retry_due = True
        elif cmd.op == "refresh":
            self._refresh_due.add(ItemRef(cmd.connection_id, str(cmd.value)))
        elif cmd.op == "deleted":
            rt = self._rts.get(cmd.connection_id)
            if rt is not None and not rt.leaving:
                for item_id in cmd.value:     # type: ignore[union-attr]
                    rt.buffer.add(Change(ItemRef(cmd.connection_id, item_id),
                                         ChangeKind.REMOVED))
        elif cmd.op == "connections_changed":
            self._reload()
        elif cmd.op == "strangers":
            self._take_strangers(cmd.value)    # type: ignore[arg-type]
        elif cmd.op == "move" and self._move is not None:
            self._move.request()
            self._move_due = self._move_asked = True

    # connections

    def _add(self, conn: Connection) -> _Runtime:
        cid = conn.id
        buffer = EventBuffer(lambda changes, cid=cid: self._apply(cid, changes), self._clock)
        callbacks = self._callbacks(cid, buffer, 0)
        token = self._token_of(cid)
        parts = self._make_parts(conn, callbacks)
        now = self._clock.monotonic()
        rt = _Runtime(conn, parts, buffer, down_since=now, last_attempt=now,
                      callbacks=callbacks, token=token)
        self._rts[cid] = rt
        self._servers.set(conn, parts.server)
        return rt

    def _callbacks(self, cid: str, buffer: EventBuffer, generation: int) -> Callbacks:
        """The socket's state carries the generation of the parts it was built for."""
        return Callbacks(
            on_change=buffer.add,
            on_state=lambda up: self._commands.put(Command("socket", cid, (generation, up))),
            on_restart=lambda: self._commands.put(Command("restart", cid)),
            on_rejected=lambda: self._commands.put(Command("socket_auth", cid, generation)),
            sync_clock=self._sync_clock)

    def _active(self) -> List[_Runtime]:
        return [rt for rt in self._rts.values() if not rt.leaving]

    def _leaving(self) -> List[str]:
        return [cid for cid in (self._mapping.meta_get(LEAVING_KEY) or "").split(",") if cid]

    def _apply(self, cid: str, changes):
        rt = self._rts.get(cid)
        if rt is None or rt.parts.sync is None:
            return None
        return rt.parts.sync.apply(changes)

    def _start_socket(self, rt: _Runtime) -> None:
        if self._sync_enabled and not rt.leaving and rt.parts.socket is not None:
            rt.socket_on = True
            _quietly(rt.parts.socket.start)

    def _stop_socket(self, rt: _Runtime) -> None:
        rt.socket_on = False
        if rt.parts.socket is not None:
            _quietly(rt.parts.socket.stop)
        if rt.connected:
            rt.connected = False
            rt.down_since = self._clock.monotonic()

    def _rebuild_parts(self, rt: _Runtime, conn: Optional[Connection] = None) -> None:
        """New token or changed connection: a new client, API, sync service and socket."""
        if rt.parts.socket is not None:
            _quietly(rt.parts.socket.stop)
        rt.socket_on = False
        rt.conn = conn or rt.conn
        rt.generation += 1
        rt.callbacks = self._callbacks(rt.conn.id, rt.buffer, rt.generation)
        rt.token = self._token_of(rt.conn.id)
        rt.parts = self._make_parts(rt.conn, rt.callbacks)
        rt.connected, rt.auth_failed = False, False
        rt.down_since = self._clock.monotonic()
        self._servers.set(rt.conn, rt.parts.server)
        self._start_socket(rt)

    def _reload(self) -> None:
        """Only a connection that changed, or whose token did, gets new parts; the others
        keep their socket. Added ones start, removed ones are marked leaving and go."""
        current = {c.id: c for c in self._mapping.connections()}
        leaving = set(self._leaving())
        for cid in [cid for cid in self._rts if cid not in current]:
            rt = self._rts.pop(cid)
            self._stop_socket(rt)
            self._servers.drop(cid)
        for cid, conn in current.items():
            rt = self._rts.get(cid)
            if rt is None:
                rt = self._add(conn)
                rt.leaving = cid in leaving
                self._start_socket(rt)
                continue
            was_leaving, rt.leaving = rt.leaving, cid in leaving
            if rt.leaving and was_leaving:
                continue    # a change now is a re-add in progress: the removal checks it
            if conn != rt.conn and replace(conn, name=rt.conn.name) == rt.conn:
                rt.conn = conn      # a rename only: the socket and the parts stay
                self._servers.set(conn, rt.parts.server)
            if conn != rt.conn or self._token_of(cid) != rt.token:
                self._rebuild_parts(rt, conn)
            elif rt.leaving:
                self._stop_socket(rt)
            elif was_leaving:
                self._start_socket(rt)
        self._remove_leaving()
        if not self._sync_enabled:
            return
        for rt in self._active():
            self._drop_unsynced(rt)
            self._sync_start(rt, "connections changed")

    def _rebuild_all(self) -> None:
        """The connections of REBUILD_KEY lose their rows and sync from scratch. One that
        stops before a chunk stays in the key and goes on when playback allows; one that
        fails stays there and is tried again on the removal timer (and at the next start)."""
        if not self._sync_enabled or self._rebuild is None:
            return
        due = self._rebuilds_due()
        left = [rt.conn.id for rt in self._active() if rt.conn.id in due]
        failed: List[str] = []
        for rt in self._active():
            cid = rt.conn.id
            if cid not in due:
                continue
            if self._store_busy():
                self._rebuild_due = True    # it stays in the key: after the busy pause
                return
            if not self._writable("_rebuild_due"):     # per connection: playback may start
                return
            busy: List[bool] = []
            ok, removed = self._guard(rt, "rebuild", lambda cid=cid: self._rebuild.rebuild(cid),
                                      busy=lambda: busy.append(True))
            if busy:                        # it stays in the key: after the busy pause
                self._rebuild_due = True
                return
            if not ok or removed is None:
                left.remove(cid)
                failed.append(cid)
                self._removal_retry_at = self._clock.monotonic() + REMOVAL_RETRY
                continue
            if not removed.done:
                self._rebuild_due = True
                return
            left.remove(cid)
            self._mapping.meta_set(REBUILD_KEY, ",".join(failed + left))
            self._sync_start(rt, "rebuild", fresh=True)
        self._mapping.meta_set(REBUILD_KEY, ",".join(failed))

    def _rebuilds_due(self) -> Set[str]:
        return {cid for cid in (self._mapping.meta_get(REBUILD_KEY) or "").split(",") if cid}

    def _writable(self, due: str) -> bool:
        """Whether Kodi rows may be written now. If not, the flag ``due`` is set and
        ``_timers`` runs that work once playback allows (R26: the one gate for all work
        held back by playback)."""
        if gate.may_write_metadata(self._state()):
            return True
        setattr(self, due, True)
        return False

    def _run_due(self) -> None:
        if self._artwork is not None and self._artwork.due():
            self._art_due = True
        if self._removal_retry_at and self._clock.monotonic() >= self._removal_retry_at:
            self._removal_retry_at = 0.0
            self._removals_due = True
            self._rebuild_due = self._rebuild_due or bool(self._rebuilds_due())
        work = (("_removals_due", self._removals), ("_rebuild_due", self._rebuild_all),
                ("_retry_due", self._retry_failed),
                ("_refresh_due", self._refreshes), ("_drift_due", self._repair_drift),
                ("_move_due", self._move_jellyfin_kodi), ("_art_due", self._art_page))
        if not any(getattr(self, due) for due, _ in work):
            return
        if not gate.may_write_metadata(self._state()):
            return
        for due, run in work:
            if getattr(self, due):
                if self._store_busy():
                    return                  # its flag and the ones after stay set
                # a bool flag is cleared here; a set of work (_refresh_due) empties itself
                # in its runner, so entries added meanwhile are not lost
                if isinstance(getattr(self, due), bool):
                    setattr(self, due, False)
                run()

    def _retry_failed(self) -> None:
        """The user asked to try the failed items again: one notice with the totals. A busy
        Kodi DB cuts it short; after the pause it goes on with the connections not done."""
        run, self._retry_run = self._retry_run or _RetryRun(), None
        for rt in self._active():
            if rt.parts.sync is None or rt.auth_failed or rt.conn.id in run.done:
                continue
            if self._store_busy():
                self._retry_run, self._retry_due = run, True
                return
            busy: List[bool] = []
            ok, result = self._guard(rt, "retry_failed", rt.parts.sync.retry_failed,
                                     busy=lambda: busy.append(True))
            if busy:
                self._retry_run, self._retry_due = run, True
                return
            run.done.add(rt.conn.id)
            if ok:
                run.written += result[0]    # type: ignore[index]
                run.left += result[1]       # type: ignore[index]
            else:
                run.failed += 1
        if run.done and run.failed == len(run.done):
            return                      # _guard said why
        if not (run.written or run.left):
            self._notify(self._text(strings.RETRY_NONE))
            return
        self._notify(self._text(strings.RETRY_DONE).format(ok=run.written, left=run.left))

    def _refreshes(self) -> None:
        """Rewrite the items the context menu asked for, now: the user waits for it."""
        again: Set[ItemRef] = set()
        while self._refresh_due:
            if self._store_busy():
                break                       # the rest wait for the busy pause
            ref = self._refresh_due.pop()
            rt = self._rts.get(ref.connection_id)
            if rt is None or rt.leaving or rt.parts.sync is None or rt.auth_failed:
                continue
            # a refresh lost to ConnectionLost is not queued again: the menu said "started",
            # and the server's own refresh reaches Kodi through LibraryChanged anyway. One
            # that found Kodi's DB locked goes again after the busy pause.
            self._guard(rt, "refresh", lambda rt=rt, ref=ref: rt.parts.sync.refresh(ref),
                        busy=lambda ref=ref: again.add(ref))
        self._refresh_due |= again

    def _repair_drift(self) -> None:
        """Kodi's clean deletes rows it cannot check, ours among them: write them back."""
        for rt in self._active():
            if rt.parts.sync is None or rt.auth_failed:
                continue
            if self._store_busy():
                self._drift_due = True      # all again after the pause: a repair only reads
                return                      # and writes back what is missing
            self._guard(rt, "drift repair",
                        lambda rt=rt: self._hold(rt, rt.parts.sync.repair_drift()),
                        busy=self._drift_again)

    def _drift_again(self) -> None:
        self._drift_due = True

    def _art_page(self) -> None:
        # step() waits for Kodi to be idle itself; a failing step is tried again later
        now = self._clock.monotonic()
        if now < self._art_retry_at or self._store_busy():
            self._art_due = True
            return
        try:
            self._artwork.step()
        except StoreBusy as exc:
            self._art_due = True            # again after the busy pause
            self._busy("artwork rewrite", exc)
        except Exception as exc:
            self._art_retry_at = now + ART_RETRY
            _LOG.warning("artwork rewrite failed, next try in %d s: %s", ART_RETRY, exc)

    def _move_jellyfin_kodi(self) -> None:
        """One attempt per pass: a run stopped before a chunk (playback, Kodi quits) or by
        a busy Kodi DB stays due and goes on after the gates; a failing one waits for the
        next start, its key still due."""
        try:
            moved = self._move.run()
        except StoreBusy as exc:
            self._move_due = True
            self._busy("removing jellyfin-kodi's rows", exc)
            return
        except Exception:
            _LOG.exception("removing jellyfin-kodi's rows failed, again at the next start")
            return
        if moved.gone:
            return
        if moved.unreadable:
            self._notify(self._text(strings.MOVE_UNREADABLE))
            return
        if not moved.done:
            self._move_due = True
            return
        enabled = self._move_enabled()
        # the count is titles: the shared rows that went with them are none
        text = self._text(strings.MOVE_ADVICE if enabled else strings.MOVE_DONE).format(
            count=moved.removed)
        if moved.kept > moved.no_music:
            text += " " + self._text(strings.MOVE_KEPT).format(
                count=moved.kept - moved.no_music)
        if moved.no_music:      # waiting for Kodi's music library, not for another try
            text += " " + self._text(strings.MOVE_KEPT_MUSIC).format(count=moved.no_music)
        # no blocking dialog over a video that started meanwhile, nor at Kodi's start for a
        # run resumed from the due key
        if enabled and self._move_asked and gate.may_write_metadata(self._state()):
            self._ok(self._text(strings.MOVE_ENTRY), text)
        else:
            self._notify(text)

    def _removals(self) -> None:
        self._remove_leaving()
        self._remove_orphans()
        for rt in self._active():
            self._drop_unsynced(rt)

    def _remove_leaving(self) -> None:
        """Connections the user removed (or a v0.1 setup replaced) go: their rows in Kodi,
        then the connection itself; its server logs it out and its secrets go (removing it
        in the dialog did that already). Without sync the Kodi rows stay until Kodi's
        database is supported again: the removal of orphans finds them by prefix."""
        added_again = False
        for cid in self._leaving():
            if cid not in self._leaving():  # R17: added again meanwhile
                continue
            if self._opener is not None:
                break                       # Kodi's DBs are locked: _open_late does it
            # per id: playback may start; nothing to wait for without Kodi rows to write
            if self._rebuild is not None and (self._store_busy()
                                              or not self._writable("_removals_due")):
                self._removals_due = True
                break
            rt = self._rts.get(cid)        # leaving: its socket is stopped already
            try:
                done = self._rebuild is None or self._rebuild.remove_rows(cid)
            except StoreBusy as exc:        # it stays leaving: after the busy pause
                self._busy("removing the connection %s" % cid, exc)
                self._removals_due = True
                break
            except Exception:
                _LOG.exception("removing the connection %s failed, next try in %d s", cid,
                               REMOVAL_RETRY)
                # still leaving: the timer tries again; added again: it stays
                self._removal_retry_at = self._clock.monotonic() + REMOVAL_RETRY
                added_again = added_again or cid not in self._leaving()
                continue
            if not done:                    # stopped before a chunk: it stays leaving
                self._removals_due = True
                break
            if not self._remove_identity(cid, rt):
                _LOG.info("connection %s was added again: kept", cid)
                # a setup still running clears the key and sends its own reload
                added_again = added_again or cid not in self._leaving()
                continue
            _LOG.info("connection %s removed", cid)
            self._rts.pop(cid, None)
            self._servers.drop(cid)
            if rt is None:
                self._forget_quietly(cid)
                continue
            try:                            # with its own device id and token
                rt.parts.server.logout(timeout=LOGOUT_TIMEOUT)
            except Exception as exc:        # best effort: the server may be gone
                _LOG.info("logout of %s failed: %s", cid, type(exc).__name__)
            if self._token_of(cid) == rt.token:     # else a new sign-in wrote its own
                self._forget_quietly(cid)
        if added_again:
            self._commands.put(Command("connections_changed"))

    def _forget_quietly(self, cid: str) -> None:
        """A locked secrets file keeps the secrets of a removed connection; the secrets
        leftovers of the next start go with them."""
        try:
            self._forget(cid)
        except OSError as exc:
            _LOG.warning("secrets of %s not forgotten: %s", cid, exc)

    def _remove_orphans(self) -> None:
        """Rows, mapping and secrets of connection ids no longer stored. A leaving
        connection is still stored, so it counts as known: its own removal logs it out."""
        if self._rebuild is None:
            return
        if self._store_busy():
            self._removals_due = True
            return
        if not self._writable("_removals_due"):
            return
        known = {c.id for c in self._mapping.connections()}
        try:
            if not self._rebuild.remove_orphans(known).done:
                self._removals_due = True   # stopped before a chunk
        except StoreBusy as exc:
            self._busy("removing rows of connections no longer stored", exc)
            self._removals_due = True
        except Exception:
            _LOG.exception("removing rows of connections no longer stored failed")

    def _take_strangers(self, ids: Sequence[str]) -> None:
        """Known from now on: the removal of orphans takes their rows, now or once playback
        allows; Kodi's DBs still locked, it runs once they open."""
        try:
            taken = take_strangers(self._mapping, ids)
        except Exception:
            _LOG.exception("rows of connections never known not taken")
            return
        _LOG.info("rows of %d connections never known: removed on request", len(taken))
        self._remove_orphans()

    def _remove_identity(self, cid: str, rt: Optional[_Runtime]) -> bool:
        """Under the write lock: the connection goes only if it still leaves and is the one
        stored when it was marked. A re-add always stores a new device id (and token)."""
        with self._mapping.batch():
            stored = next((c for c in self._mapping.connections() if c.id == cid), None)
            if cid not in self._leaving() or stored != (rt.conn if rt else None):
                return False
            self._mapping.remove_connection(cid)
            self._mapping.meta_set(LEAVING_KEY, ",".join(
                c for c in self._leaving() if c != cid))
        return True

    def _drop_unsynced(self, rt: _Runtime) -> None:
        """A library no longer on sync loses its rows in Kodi (and its watermark)."""
        if self._rebuild is None or rt.leaving:
            return
        cid = rt.conn.id
        dropped = False
        for choice in self._mapping.choices():
            if (choice.connection_id != cid or choice.mode is Mode.SYNC
                    or not self._mapping.items_of(cid, choice.library_id)):
                continue
            if self._store_busy():
                self._removals_due = True
                break
            if not self._writable("_removals_due"):
                return
            _LOG.info("library %s of %s is off: removing its items", choice.library_id, cid)
            busy: List[bool] = []
            ok, removed = self._guard(
                rt, "rebuild", lambda lib=choice.library_id: self._rebuild.rebuild(cid, lib),
                busy=lambda: busy.append(True))
            if busy:
                self._removals_due = True   # after the busy pause
                break
            if not ok or removed is None:
                continue
            dropped = dropped or bool(removed.rows)
            if not removed.done:
                self._removals_due = True   # stopped before a chunk
                break
        if dropped:
            _quietly(self._signal.batch_written)

    def _socket_state(self, rt: _Runtime, up: bool) -> None:
        if not up:
            if rt.connected:
                rt.connected = False
                rt.down_since = self._clock.monotonic()
            return
        if rt.connected:
            return                      # no reconnect, nothing to catch up
        rt.connected = True
        rt.outage = False               # the next outage gets its own notice
        rt.reconnected = True
        self._request(rt.conn.id, "reconnect")
        if not self._pumping:
            self._reconnect(rt)

    def _reconnect(self, rt: _Runtime) -> None:
        """The server calls of a reconnect. Never inside a sync's pump: a 401 there would
        sign in again and rebuild the parts under the running sync."""
        if not rt.reconnected:
            return
        rt.reconnected = False
        if not rt.connected or rt.auth_failed or rt.leaving:
            return                      # down again, or a new sign-in reports its own state
        self._guard(rt, "capabilities", rt.parts.server.capabilities)
        self._kept_then_queued([rt], rt.conn.id)

    # sync work

    def _synced(self, cid: str) -> List[str]:
        return [c.library_id for c in self._mapping.choices()
                if c.connection_id == cid and c.mode is Mode.SYNC]

    def _sync_start(self, rt: _Runtime, reason: str, fresh: bool = False) -> None:
        """R13: a synced library without watermark gets its (resuming) first sync; the
        others a catch-up.

        R19: a run that IPC work interrupted (or held back) asks for itself again. The run
        after an interrupt does not give way: an interrupted delta starts over, so repeated
        IPC work would starve it.
        """
        cid = rt.conn.id
        rt.last_attempt = self._clock.monotonic()
        synced = set(self._synced(cid))
        if not synced or rt.parts.sync is None or rt.leaving:
            return
        if self._sync_clock.interrupt:
            self._request(cid, "resume")    # held back: nothing ran yet
            return
        if self._store_busy():
            self._request(cid, "busy")      # nothing fetched that would meet the lock
            return
        resumed = cid in self._resumed
        self._resumed.discard(cid)
        if self._requests.get(cid) == "resume":
            del self._requests[cid]         # this run is the resume
        self._kept_then_queued([rt], cid)   # before the server's play state comes in
        rt.busy = False
        with self._yielding(not resumed):
            ok = self._sync_libraries(rt, reason, synced, fresh)
        if rt.busy:
            # M1: Kodi's DB stayed locked; no failure and no backoff, after the busy pause
            rt.busy = False
            self._request(cid, "busy")
            return
        rt.failed = not ok
        rt.failures = 0 if ok else rt.failures + 1
        if not ok:
            rt.last_attempt = self._clock.monotonic()   # the backoff counts from the failure
        if not resumed and self._sync_clock.interrupt:
            self._resumed.add(cid)
            self._request(cid, "resume")

    def _sync_libraries(self, rt: _Runtime, reason: str, synced: Set[str],
                        fresh: bool) -> bool:
        """False when a first sync or the catch-up failed. A library's failed first sync
        leaves the others' and the catch-up to run; an outage or a rejected token ends the
        run."""
        cid = rt.conn.id
        ok, libraries = self._guard(rt, "libraries", rt.parts.server.libraries)
        if not ok:
            return False
        libraries = [lib for lib in libraries
                     if lib.id in synced and self._supported(cid, lib)]
        new = [lib for lib in libraries
               if fresh or self._mapping.watermark(cid, lib.id) is None]
        failed = False
        for library in new:
            if self._clock.wait(0):
                return not failed
            ok, cut = self._first_sync(rt, library)
            if cut:
                return False                # the server is gone or refuses the token
            failed = failed or not ok
            if self._sync_clock.interrupt and self._sync_clock.yielding:
                return not failed           # gave way after this library's page
        if len(new) < len(libraries) and not self._clock.wait(0):
            failed = not self._catch_up(rt, reason) or failed
        return not failed

    @contextmanager
    def _yielding(self, on: bool):
        """Whether the first syncs and catch-up inside give way to IPC work (_SyncClock)."""
        was, self._sync_clock.yielding = self._sync_clock.yielding, on
        try:
            yield
        finally:
            self._sync_clock.yielding = was

    def _supported(self, cid: str, library: Library) -> bool:
        if library.collection_type in self._synced_types:
            return True
        if (cid, library.id) not in self._unsynced_logged:
            self._unsynced_logged.add((cid, library.id))
            _LOG.info("library %s (%s) is not synced in this version", library.name,
                      library.collection_type or "mixed")
        return False

    def _first_sync(self, rt: _Runtime, library: Library) -> Tuple[bool, bool]:
        """(ok, cut): ``cut`` when this first sync lost the server or its token, or Kodi's
        DB stayed locked."""
        cut = []

        def run() -> object:
            try:
                return rt.parts.sync.first_sync(library)
            except (ConnectionLost, AuthRejected, StoreBusy):
                cut.append(True)
                raise
        ok, _ = self._guard(rt, "first sync", run, busy=lambda: setattr(rt, "busy", True))
        if ok:
            rt.outage = False
        return ok, bool(cut)

    def _catch_up(self, rt: _Runtime, reason: str) -> bool:
        """False when it failed, in full or in one library."""
        rt.last_attempt = self._clock.monotonic()
        if reason == "start" and rt.connected:
            # the socket came up before this run began: the run covers what it missed.
            # An up during or after the run asks again; its delta ends where the run began.
            if self._requests.get(rt.conn.id) == "reconnect":
                del self._requests[rt.conn.id]
        ok, _ = self._guard(rt, "catch-up",
                            lambda: self._hold(rt, rt.parts.sync.catch_up(reason)),
                            busy=lambda: setattr(rt, "busy", True))
        if ok:
            rt.outage = False
        return ok and not rt.parts.sync.catch_up_failed

    def _ipc_deleted(self, cid, item_ids) -> dict:
        """Deleted on the server from the context menu: the synced rows go with the next
        flush, as if the server had announced it. Its later announcement finds nothing."""
        if not (isinstance(cid, str) and isinstance(item_ids, list)
                and all(isinstance(i, str) and i for i in item_ids)):
            return {"ok": False, "error": "bad request"}
        if self._sync_enabled:
            self._commands.put(Command("deleted", cid, tuple(item_ids)))
        return {"ok": True}

    def _hold(self, rt: _Runtime, held) -> None:
        """Changes held back by playback go into the buffer for a later flush."""
        for change in (held or {}).values():
            rt.buffer.add(change)

    def _request(self, cid: str, reason: str) -> None:
        self._requests.setdefault(cid, reason)

    def _run_requests(self) -> None:
        if self._store_busy():
            return                          # Kodi's DB is locked: they wait for the pause
        requests, self._requests = self._requests, {}
        if not self._sync_enabled:
            return
        for cid, reason in requests.items():
            if self._sync_clock.interrupt:
                self._request(cid, reason)      # R19: kept until the IPC work has run
                continue
            rt = self._rts.get(cid)
            if rt is None or rt.leaving or rt.parts.sync is None or rt.auth_failed:
                continue
            if self._clock.wait(0):
                return
            # R13 here too: a first sync cut short by an outage resumes on reconnect
            self._sync_start(rt, reason)

    def _kept_then_queued(self, rts: List[_Runtime], connection_id: Optional[str]) -> None:
        """Kept stop reports of ``connection_id`` (None: all), then the queued play state of
        ``rts``; always in this order. The play state queued is the later change: a stop
        report sent after it would overwrite it. The items whose kept report went, now or
        earlier on its own backoff, tell the queue that their newer LastPlayedDate is ours."""
        self._playback.flush_kept(connection_id)
        for ref, at in self._playback.take_reported(connection_id).items():
            pending = self._reported.setdefault(ref.connection_id, {})
            pending[ref] = max(at, pending.get(ref, at))
        for cid in [c for c in self._reported if c not in self._rts]:
            del self._reported[cid]         # a removed connection's
        for rt in rts:
            cid = rt.conn.id
            reported = self._pending_reported(cid)
            self._guard(rt, "queued play state",
                        lambda: self._userdata.flush_queued(cid, reported=reported))

    def _pending_reported(self, cid: str) -> Dict[ItemRef, datetime]:
        """The kept reports of ``cid`` whose item still has a queued play state."""
        pending = self._reported.pop(cid, None)
        if not pending:
            return {}
        queued = {q.ref for q in self._mapping.queued_user_data(cid)}
        pending = {ref: at for ref, at in pending.items() if ref in queued}
        if pending:
            self._reported[cid] = pending
        return dict(pending)

    def _timers(self) -> None:
        now = self._clock.monotonic()
        for rt in self._active():
            if rt.auth_failed and now - rt.last_renew >= RENEW_RETRY:
                self._auth_rejected(rt)     # also without sync: playback needs the token
        if now - self._last_queued >= KEPT_RETRY:
            # R23: sync on or off. Without sync there is no socket to say it is connected,
            # and no reconnect sends the kept stop reports: those of every connection go
            self._last_queued = now
            ready = [rt for rt in self._active()
                     if not rt.auth_failed and (rt.connected or not self._sync_enabled)]
            if self._sync_enabled:
                for rt in ready:
                    self._kept_then_queued([rt], rt.conn.id)
            else:
                self._kept_then_queued(ready, None)
        self._open_late()
        if not self._sync_enabled:
            return
        self._run_due()
        self._sweep_art()
        idle = None
        for rt in self._active():
            if rt.parts.sync is None or rt.auth_failed:
                continue
            cid = rt.conn.id
            if not rt.connected or rt.outage:
                if now - max(rt.last_attempt, rt.down_since) >= DOWN_CATCH_UP:
                    self._request(cid, "socket down")
                continue
            if rt.failed:
                # also a failed first sync: nothing else asks again while the socket is up
                delay = FAILED_RETRY[min(rt.failures, len(FAILED_RETRY)) - 1]
                if now - rt.last_attempt >= delay:
                    self._request(cid, "retry")
            elif rt.parts.sync.catch_up_pending:
                self._request(cid, "pending")
            elif now - rt.last_attempt >= IDLE_CATCH_UP:
                if idle is None:
                    idle = gate.is_idle(self._state())
                if idle:
                    self._request(cid, "idle")

    def _sweep_art(self) -> None:
        """Our library's art for the precacher: what Kodi's cache lacks is loaded, so a
        restart, a run ended by a dead server or art from before the feature are not lost."""
        now = self._clock.monotonic()
        if self._precacher is None or self._store_busy() or not self._precacher.sweep_due(now):
            return
        urls: List[str] = []
        try:
            for rt in self._active():
                if rt.parts.sync is not None:
                    urls += rt.parts.sync.art_urls()
        except StoreBusy as exc:
            self._busy("art sweep", exc)    # due again after the busy pause
            return
        except Exception as exc:
            _LOG.warning("art sweep failed: %s", exc)
            self._precacher.swept(now, failed=True)
            return
        self._precacher.swept(now)
        if urls:
            self._precacher.add(urls)

    # failures

    def _guard(self, rt: _Runtime, what: str, call: Callable[[], _T],
               busy: Optional[Callable[[], None]] = None) -> Tuple[bool, Optional[_T]]:
        """Run one piece of server work; a lost server or a rejected token is handled here.
        A failure gives (False, None).

        M1: Kodi's DB that stayed locked is no outage: no notice, the live buffer goes on.
        ``busy`` puts the work back for after the busy pause (a changes flush keeps its
        changes in the buffer by itself)."""
        try:
            return True, call()
        except StoreBusy as exc:
            self._busy("%s of %s" % (what, rt.conn.id), exc)
            if busy is not None:
                busy()
        except ConnectionLost as exc:
            _LOG.info("%s of %s: server unreachable (%s)", what, rt.conn.id,
                      type(exc).__name__)
            if not rt.outage:
                rt.outage = True
                self._notify(self._text(strings.SERVER_UNREACHABLE))
        except AuthRejected:
            _LOG.warning("%s of %s: token rejected", what, rt.conn.id)
            self._auth_rejected(rt)
        except Exception:
            _LOG.exception("%s of %s failed", what, rt.conn.id)
        return False, None

    def _busy(self, what: str, exc: StoreBusy) -> None:
        """M1: Kodi's DB stayed locked (its clean, its VACUUM, another add-on's sync). No
        store work waits on it again for BUSY_PAUSE: every step that would checks
        ``_store_busy`` first and leaves its work due."""
        self._busy_until = self._clock.monotonic() + BUSY_PAUSE
        _LOG.info("%s: %s; again in %d s", what, exc, BUSY_PAUSE)

    def _store_busy(self) -> bool:
        return self._clock.monotonic() < self._busy_until

    def _auth_rejected(self, rt: _Runtime, now: bool = False) -> None:
        rt.auth_failed = True
        rt.last_renew = self._clock.monotonic()
        try:
            renewed = self._renew(rt.conn.id, now=now)
        except Exception:
            _LOG.exception("re-login of %s failed", rt.conn.id)
            return
        if renewed:
            self._rebuild_parts(rt)
            self._request(rt.conn.id, "renewed")


def _quietly(call: Callable[[], object]) -> None:
    try:
        call()
    except Exception:
        _LOG.exception("%s failed", getattr(call, "__qualname__", "call"))
