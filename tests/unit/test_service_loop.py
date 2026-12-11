"""The service loop with fakes: one worker thread, commands from a queue (R12)."""
import dataclasses
import queue
from datetime import datetime, timedelta, timezone

import pytest

from fakes import FakeClock
from jellybear import log, strings
from jellybear.adapters.mapping.store import SqliteMappingStore
from jellybear.app.connection_service import KNOWN_KEY, LEAVING_KEY
from jellybear.app.rebuild_service import Removed
from jellybear.app.service_loop import (BUSY_PAUSE, CYCLE, DOWN_CATCH_UP, FAILED_RETRY,
                                       IDLE_CATCH_UP, KEPT_RETRY, REBUILD_KEY, REMOVAL_RETRY, RENEW_RETRY,
                                       Command, Parts, Servers, Service)
from jellybear.domain.errors import AuthRejected, ConnectionLost
from jellybear.domain.events import Change, ChangeKind
from jellybear.domain.gate import KodiState
from jellybear.domain.model import (Connection, ItemRef, KodiRef, Library, LibraryChoice, Mode,
                                    UserData)
from jellybear.ports.library_store import StoreBusy
from jellybear.ports.player import EventKind, PlayerEvent

CONN = Connection("c1", "srv", "http://jf:8096", "Jelly", "u1", "ann", True, "dev")
MOVIES = Library("lib-m", "Movies", "movies")
SHOWS = Library("lib-s", "Shows", "tvshows")
OTHER = Library("lib-o", "Books", "books")
WATERMARK = datetime(2026, 2, 1, tzinfo=timezone.utc)


class FakeSync:
    def __init__(self, log):
        self.log = log
        self.catch_up_pending = False
        self.catch_up_failed = False
        self.errors = []            # raised by catch_up, in order; None = success
        self.on_catch_up = None
        self.on_first_sync = None
        self.first_errors = []
        self.held = {}
        self.retry_result = (0, 0)
        self.retry_error = None
        self.refreshed = []
        self.refresh_error = None
        self.apply_errors = []      # raised by apply, in order
        self.drift_errors = []      # raised by repair_drift, in order
        self.calls = []             # this connection's entries of the log

    def _note(self, entry):
        self.log.append(entry)
        self.calls.append(entry)

    def repair_drift(self):
        self._note("repair_drift")
        if self.drift_errors:
            raise self.drift_errors.pop(0)
        return {}

    def first_sync(self, library):
        self._note(("first_sync", library.id))
        if self.on_first_sync:
            self.on_first_sync()
        if self.first_errors:
            raise self.first_errors.pop(0)

    def catch_up(self, reason):
        self._note(("catch_up", reason))
        if self.on_catch_up:
            self.on_catch_up()
        if self.errors:
            error = self.errors.pop(0)
            if error is not None:
                raise error
        held, self.held = self.held, {}
        return held

    def refresh(self, ref):
        self._note(("refresh", ref))
        self.refreshed.append(ref)
        if self.refresh_error:
            raise self.refresh_error
        return True

    def retry_failed(self):
        self._note("retry_failed")
        if self.retry_error:
            raise self.retry_error
        return self.retry_result

    def apply(self, changes):
        self._note(("apply", sorted(r.item_id for r in changes)))
        if self.apply_errors:
            raise self.apply_errors.pop(0)
        return {}

    def tick(self):
        self._note("sync.tick")


class FakeSocket:
    def __init__(self, log, callbacks):
        self.log = log
        self.callbacks = callbacks
        self.started = self.stopped = False

    def start(self):
        self.started = True
        self.log.append("socket.start")

    def stop(self):
        self.stopped = True
        self.log.append("socket.stop")


class FakeServer:
    def __init__(self, log, libraries, cid=""):
        self.log = log
        self.libs = libraries
        self.cid = cid
        self.capabilities_error = None
        self.logout_timeouts = []

    def logout(self, timeout=None):
        self.log.append(("logout", self.cid))
        self.logout_timeouts.append(timeout)

    def libraries(self):
        return list(self.libs)

    def capabilities(self):
        self.log.append("capabilities")
        if self.capabilities_error:
            raise self.capabilities_error


class FakePlayback:
    def __init__(self, log):
        self.log = log
        self.events = []
        self.sent = {}              # ref -> stop time of kept reports the server took

    def handle(self, event):
        self.events.append(event)
        self.log.append(("player", event.kind.value))

    def tick(self):
        self.log.append("playback.tick")

    def flush_kept(self, connection_id=None):
        self.log.append(("flush_kept", connection_id))

    def take_reported(self, connection_id=None):
        taken = {r: at for r, at in self.sent.items()
                 if connection_id is None or r.connection_id == connection_id}
        for r in taken:
            del self.sent[r]
        return taken


class FakeUserData:
    def __init__(self, log):
        self.log = log
        self.updates = []
        self.flushed = []           # (connection id, log length at the call)
        self.reported = []          # the reported refs of each flush
        self.flush_error = None

    def on_kodi_update(self, data):
        self.updates.append(data)

    def tick(self):
        self.log.append("userdata.tick")

    def flush_queued(self, connection_id=None, reported=()):
        # kept out of the log: many tests compare the whole log
        self.flushed.append((connection_id, len(self.log)))
        self.reported.append(dict(reported))
        if self.flush_error is not None:
            raise self.flush_error
        return 0


class FakeSignal:
    def __init__(self, log):
        self.log = log
        self.drift = False

    def take_drift(self):
        drift, self.drift = self.drift, False
        return drift

    def tick(self):
        self.log.append("signal.tick")

    def batch_written(self):
        self.log.append("signal.batch_written")


class FakeIpc:
    def __init__(self):
        self.started = self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


class FakeRebuild:
    def __init__(self, log):
        self.log = log
        self.orphans = []           # known ids of each remove_orphans call
        self.removed = 1            # what rebuild returns
        self.stops = []             # True: the next rebuild, remove_rows or remove_orphans
                                    # stops between chunks; empty: all finish
        self.on_stop = None         # called when one stops (playback started, say)

    def _done(self):
        if not (self.stops and self.stops.pop(0)):
            return True
        if self.on_stop:
            self.on_stop()
        return False

    def rebuild(self, connection_id, library_id=None):
        self.log.append(("rebuild", connection_id) if library_id is None
                        else ("rebuild", connection_id, library_id))
        return Removed(self.removed, self._done())

    def remove_rows(self, connection_id):
        self.log.append(("remove_rows", connection_id))
        return self._done()

    def remove_orphans(self, known):
        self.orphans.append(set(known))     # not in the log: most tests ignore it
        return Removed(0, self._done())


def idle(**kw):
    base = dict(video_playing=False, playing=None, modal_dialog=False, idle_seconds=0,
                screensaver=False, seconds_since_stop=999.0)
    base.update(kw)
    return KodiState(**base)


class Rig:
    def __init__(self, tmp_path, libraries=(MOVIES, SHOWS), watermarks=(MOVIES, SHOWS),
                 sync_enabled=True, connections=(CONN,), rebuild=None):
        self.log = []
        self.clock = FakeClock()
        self.commands = queue.Queue()
        self.mapping = SqliteMappingStore(str(tmp_path / "jellybear.db"))
        for conn in connections:
            self.mapping.save_connection(conn)
            for lib in libraries:
                if lib is not OTHER:
                    self.mapping.set_choice(LibraryChoice(conn.server_id, lib.id, conn.id, Mode.SYNC))
            for lib in watermarks:
                self.mapping.set_watermark(conn.id, lib.id, WATERMARK)
        self.libraries = list(libraries)
        self.syncs, self.sockets, self.servers_made = [], [], []
        self.notified = []
        self.renew_answers = []
        self.renewed = []
        self.renewed_now = []
        self.state = idle()
        self.playback = FakePlayback(self.log)
        self.userdata = FakeUserData(self.log)
        self.ipc = FakeIpc()
        self.closed = []
        self.servers = Servers()
        self.resolve_error = None
        self.on_sync = None
        self.rebuild = FakeRebuild(self.log) if rebuild is None else rebuild(self)
        self.rebuild.mapping = self.mapping
        self.tokens = {}
        self.parts_made = []        # connection id of each make_parts call
        self.leftovers = []         # configured ids of each drop_leftovers call
        self.leftovers_error = None
        self.service = Service(
            commands=self.commands, clock=self.clock, mapping=self.mapping,
            make_parts=self.make_parts, servers=self.servers, renew=self.renew,
            playback=self.playback, userdata=self.userdata, signal=FakeSignal(self.log),
            state=lambda: self.state, notify=self.notified.append, text=str,
            sync_enabled=sync_enabled, rebuild=self.rebuild if sync_enabled else None,
            ipc=self.ipc, resolve=self.resolve, closers=[lambda: self.closed.append("db")],
            token_of=self.tokens.get, forget=lambda cid: self.log.append(("forget", cid)),
            drop_leftovers=self.drop_leftovers, **self.service_kw())

    def service_kw(self):
        """More Service arguments, for rigs of other test modules."""
        return {}

    def make_parts(self, conn, callbacks):
        server = FakeServer(self.log, self.libraries, conn.id)
        self.servers_made.append(server)
        self.parts_made.append(conn.id)
        self.callbacks = callbacks
        sync = FakeSync(self.log)
        if self.on_sync:
            self.on_sync(sync)
        socket = FakeSocket(self.log, callbacks)
        self.syncs.append(sync)
        self.sockets.append(socket)
        return Parts(server, sync, socket)

    def drop_leftovers(self, configured):
        self.leftovers.append(sorted(configured))
        if self.leftovers_error:
            raise self.leftovers_error

    def renew(self, cid, now=False):
        self.renewed.append(cid)
        self.renewed_now.append(now)
        return self.renew_answers.pop(0) if self.renew_answers else False

    def resolve(self, msg):
        if self.resolve_error:
            raise self.resolve_error
        return {"ok": True, "resolved": "{}"}

    @property
    def sync(self):
        return self.syncs[-1]

    def started(self):
        self.service.start()
        self.log.clear()
        return self

    def socket_up(self, up=True):
        self.callbacks.on_state(up)

    def catch_ups(self):
        return [e for e in self.log if isinstance(e, tuple) and e[0] == "catch_up"]


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.mapping.close()


def unreachable():
    return str(strings.SERVER_UNREACHABLE)


# start-up


def test_start_repairs_drift_starts_the_socket_then_syncs(rig):
    rig.service.start()
    assert rig.ipc.started
    assert rig.log == ["repair_drift", "socket.start", ("flush_kept", CONN.id),
                       ("catch_up", "start")]


def test_start_drops_secrets_leftovers_of_connections_no_longer_stored(tmp_path):
    r = Rig(tmp_path, sync_enabled=False, connections=(CONN, C2))
    r.service.start()
    assert r.leftovers == [sorted([CONN.id, C2.id])]
    r.mapping.close()


def test_secrets_leftovers_that_cannot_be_dropped_do_not_stop_the_start(rig):
    rig.leftovers_error = OSError("secrets.json is locked by another process")
    rig.service.start()
    assert rig.log == ["repair_drift", "socket.start", ("flush_kept", CONN.id),
                       ("catch_up", "start")]


def test_library_without_watermark_gets_first_sync_not_catch_up(tmp_path):
    """R13: the first sync resumes from its progress; catch-up covers the rest."""
    r = Rig(tmp_path, libraries=(MOVIES, SHOWS, OTHER), watermarks=(MOVIES,))
    r.service.start()
    assert r.log == ["repair_drift", "socket.start", ("flush_kept", CONN.id),
                     ("first_sync", SHOWS.id), ("catch_up", "start")]
    r.mapping.close()


def test_no_catch_up_when_every_library_is_new(tmp_path):
    r = Rig(tmp_path, watermarks=())
    r.service.start()
    assert r.log == ["repair_drift", "socket.start", ("flush_kept", CONN.id),
                     ("first_sync", MOVIES.id), ("first_sync", SHOWS.id)]
    r.mapping.close()


def test_sync_off_has_no_socket_and_says_why(tmp_path):
    r = Rig(tmp_path, sync_enabled=False)
    r.service.start()
    r.service.cycle()
    assert r.notified == [str(strings.KODI_UNKNOWN)]
    assert r.catch_ups() == [] and "repair_drift" not in r.log
    assert "playback.tick" in r.log and "userdata.tick" in r.log
    assert r.servers.connection(CONN.id) == CONN
    r.mapping.close()


# the loop


def _leaving_with_rows(r):
    ref = ItemRef(CONN.id, "m1")
    r.mapping.fail(ref, "boom", name="Film", library_id=MOVIES.id)
    r.mapping.queue_user_data(ref, True, 1, WATERMARK)
    r.mapping.meta_set(LEAVING_KEY, CONN.id)


def _gone(r, cid):
    assert cid not in [c.id for c in r.mapping.connections()]
    assert [c for c in r.mapping.choices() if c.connection_id == cid] == []
    assert r.mapping.failed_items(cid) == [] and r.mapping.queued_user_data(cid) == []
    assert not r.mapping.meta_get(LEAVING_KEY)


def test_sync_off_still_removes_a_leaving_connection_at_start(tmp_path):
    # the Kodi rows wait for a supported database: the prefix orphan removal finds them
    r = Rig(tmp_path, sync_enabled=False)
    _leaving_with_rows(r)
    r.service.start()
    assert ("logout", CONN.id) in r.log and ("forget", CONN.id) in r.log
    assert not any(e[0] == "remove_rows" for e in r.log if isinstance(e, tuple))
    _gone(r, CONN.id)
    assert r.servers.connection(CONN.id) is None
    r.mapping.close()


def test_the_first_start_remembers_stored_and_leaving_connections_for_good(tmp_path):
    """M6: seeded once, before a leaving connection is removed; kept after removal."""
    r = Rig(tmp_path, sync_enabled=False, connections=(CONN, C2))
    _leaving_with_rows(r)
    r.service.start()
    _gone(r, CONN.id)
    assert sorted(r.mapping.meta_get(KNOWN_KEY).split(",")) == sorted([CONN.id, C2.id])
    r.mapping.close()


def test_sync_off_removes_a_connection_marked_leaving_meanwhile(tmp_path):
    r = Rig(tmp_path, sync_enabled=False, connections=(CONN, C2))
    r.service.start()
    r.state = playing()             # no Kodi rows to write: playback does not hold it
    _leaving_with_rows(r)
    r.service.handle_ipc({"op": "connections_changed"})
    r.service.cycle()
    _gone(r, CONN.id)
    assert ("forget", CONN.id) in r.log and ("forget", C2.id) not in r.log
    assert [c.id for c in r.mapping.connections()] == [C2.id]
    r.mapping.close()


def test_one_cycle_runs_the_ticks_in_order(rig):
    rig.started()
    rig.commands.put(PlayerEvent(EventKind.PAUSED))
    rig.service.cycle()
    assert rig.log == [("player", "paused"), "sync.tick", "signal.tick", "playback.tick",
                       "userdata.tick"]


def test_buffered_changes_flush_through_sync_apply(rig):
    rig.started()
    rig.callbacks.on_change(Change(ItemRef(CONN.id, "m1"), ChangeKind.UPDATED))
    rig.clock.advance(3)
    rig.service.cycle()
    assert ("apply", ["m1"]) in rig.log


def test_queued_catch_up_requests_fold_into_one_follow_up_run(rig):
    """Review Focus 5 under R12: the fold happens at the queue."""
    rig.started()
    for _ in range(5):
        rig.socket_up(False)
        rig.socket_up(True)
    rig.service.cycle()
    assert rig.catch_ups() == [("catch_up", "reconnect")]

    # five more reconnects while that catch-up runs: one follow-up run, not five
    def flap():
        rig.sync.on_catch_up = None
        for _ in range(5):
            rig.socket_up(False)
            rig.socket_up(True)
    rig.sync.on_catch_up = flap
    rig.socket_up(False)
    rig.socket_up(True)
    rig.service.cycle()
    rig.log.clear()
    rig.service.cycle()
    assert rig.catch_ups() == [("catch_up", "reconnect")]
    rig.log.clear()
    rig.service.cycle()
    assert rig.catch_ups() == []


def test_reconnect_posts_capabilities_and_sends_kept_reports(rig):
    rig.started()
    rig.socket_up()
    rig.service.cycle()
    assert rig.log.index("capabilities") < rig.log.index(("flush_kept", CONN.id))


def test_server_unreachable_once_per_outage_cleared_on_reconnect(rig):
    rig.started()
    rig.sync.errors = [ConnectionLost("a"), ConnectionLost("b"), ConnectionLost("c")]
    rig.commands.put(Command("catch_up", CONN.id, "test"))
    rig.service.cycle()
    rig.commands.put(Command("catch_up", CONN.id, "test"))
    rig.service.cycle()
    assert rig.notified == [unreachable()]
    rig.socket_up()                 # back: the reconnect catch-up hits the third error
    rig.service.cycle()
    assert rig.notified == [unreachable(), unreachable()]


def test_buffer_waits_while_the_server_is_unreachable(rig):
    rig.started()
    rig.sync.errors = [ConnectionLost("down")]
    rig.commands.put(Command("catch_up", CONN.id, "test"))
    rig.service.cycle()
    rig.callbacks.on_change(Change(ItemRef(CONN.id, "m1"), ChangeKind.UPDATED))
    rig.clock.advance(30)
    rig.service.cycle()
    assert not [e for e in rig.log if e[0] == "apply"]
    rig.socket_up()
    rig.service.cycle()
    assert ("apply", ["m1"]) in rig.log


def test_catch_up_every_2_min_while_the_socket_is_down(rig):
    rig.started()
    rig.socket_up(False)
    rig.service.cycle()
    rig.clock.advance(119)
    rig.service.cycle()
    assert rig.catch_ups() == []
    rig.clock.advance(1)
    rig.service.cycle()
    assert rig.catch_ups() == [("catch_up", "socket down")]


def test_catch_up_every_15_min_only_while_idle(rig):
    rig.started()
    rig.socket_up()
    rig.service.cycle()
    rig.log.clear()
    rig.clock.advance(900)
    rig.state = idle(idle_seconds=10)
    rig.service.cycle()
    assert rig.catch_ups() == []
    rig.state = idle(idle_seconds=300)
    rig.service.cycle()
    assert rig.catch_ups() == [("catch_up", "idle")]
    rig.log.clear()
    rig.clock.advance(60)
    rig.service.cycle()
    assert rig.catch_ups() == []


def test_pending_catch_up_runs_again_once_the_connection_is_back(rig):
    rig.started()
    rig.sync.catch_up_pending = True
    rig.service.cycle()
    assert rig.catch_ups() == []       # socket not up yet
    rig.socket_up()
    rig.service.cycle()
    rig.log.clear()
    rig.service.cycle()
    assert rig.catch_ups() == [("catch_up", "pending")]


def test_a_catch_up_failing_on_a_server_error_waits_before_the_next(rig):
    """A 5xx is no outage: the socket stays up. The pending catch-up must not run again
    every loop cycle, hammering the server."""
    rig.started()
    rig.socket_up()
    rig.service.cycle()
    rig.log.clear()
    rig.sync.errors = [RuntimeError("HTTP 500")]
    rig.sync.catch_up_pending = True
    rig.service.cycle()
    assert rig.catch_ups() == [("catch_up", "pending")]
    for _ in range(10):
        rig.clock.advance(1)
        rig.service.cycle()
    assert rig.catch_ups() == [("catch_up", "pending")]
    rig.clock.advance(FAILED_RETRY[0])
    rig.service.cycle()
    assert rig.catch_ups() == [("catch_up", "pending"), ("catch_up", "retry")]


def test_held_changes_go_back_into_the_buffer(rig):
    rig.started()
    ref = ItemRef(CONN.id, "m9")
    rig.sync.held = {ref: Change(ref, ChangeKind.UPDATED)}
    rig.commands.put(Command("catch_up", CONN.id, "test"))
    rig.service.cycle()
    rig.clock.advance(3)
    rig.service.cycle()
    assert ("apply", ["m9"]) in rig.log


def test_auth_rejected_renews_and_rebuilds_the_connection(rig):
    rig.started()
    old_socket = rig.sockets[-1]
    rig.sync.errors = [AuthRejected("401")]
    rig.renew_answers = [True]
    rig.commands.put(Command("catch_up", CONN.id, "test"))
    rig.service.cycle()
    assert rig.renewed == [CONN.id]
    assert old_socket.stopped and rig.sockets[-1].started and rig.sockets[-1] is not old_socket
    assert rig.servers.current(CONN.id) is rig.servers_made[-1]
    rig.service.cycle()
    assert ("catch_up", "renewed") in rig.log


def test_failed_renew_pauses_the_connection_and_retries_after_a_minute(rig):
    rig.started()
    rig.sync.errors = [AuthRejected("401")]
    rig.commands.put(Command("catch_up", CONN.id, "test"))
    rig.service.cycle()
    assert rig.renewed == [CONN.id]
    rig.commands.put(Command("catch_up", CONN.id, "again"))
    rig.clock.advance(30)
    rig.service.cycle()
    assert rig.renewed == [CONN.id] and ("catch_up", "again") not in rig.log
    rig.clock.advance(30)
    rig.renew_answers = [True]
    rig.service.cycle()
    assert rig.renewed == [CONN.id, CONN.id]
    assert len(rig.sockets) == 2


def test_kodi_notifications(rig):
    from jellybear.adapters.kodi.monitor import Notification
    rig.started()
    rig.commands.put(Notification("xbmc", "VideoLibrary.OnUpdate",
                                  '{"item": {"type": "movie", "id": 3}}'))
    rig.commands.put(Notification("xbmc", "VideoLibrary.OnUpdate", "not json"))
    rig.commands.put(Notification("xbmc", "System.OnWake", "null"))
    rig.service.cycle()
    assert rig.userdata.updates == [{"item": {"type": "movie", "id": 3}}]
    assert rig.catch_ups() == [("catch_up", "wake")]


def test_kodi_clean_repairs_drift_once_when_kodi_may_be_written(rig):
    """Kodi's clean may have deleted our rows: the drift repair writes them back."""
    from jellybear.adapters.kodi.monitor import Notification
    rig.started()
    rig.log.clear()
    rig.state = playing()
    for _ in range(2):
        rig.commands.put(Notification("xbmc", "VideoLibrary.OnCleanFinished", "null"))
    rig.service.cycle()
    assert "repair_drift" not in rig.log
    rig.state = idle(seconds_since_stop=5.0)
    rig.service.cycle()
    rig.service.cycle()
    assert rig.log.count("repair_drift") == 1



@pytest.mark.parametrize("method, data", [
    ("VideoLibrary.OnRemove", '{"type": "movie", "id": 3}'),
    ("VideoLibrary.OnRemove", '{"item": {"type": "movie", "id": 3}}'),
    ("AudioLibrary.OnRemove", '{"type": "song", "id": 3}')])
def test_kodi_removing_a_mapped_row_is_drift(rig, method, data):
    """I4: "Remove from library" in Kodi: the drift repair drops the mapping row and
    fetches the item again, as after Kodi's clean."""
    from jellybear.adapters.kodi.monitor import Notification
    kind = "song" if method.startswith("Audio") else "movie"
    rig.mapping.put_item(ItemRef(CONN.id, "m1"), MOVIES.id, KodiRef(kind, 3, 30, 300), "e1",
                         UserData(False, 0, 0.0, None, False),
                         kodi_db="music" if kind == "song" else "video")
    rig.started()
    rig.commands.put(Notification("xbmc", method, data))
    rig.service.cycle()
    assert rig.log.count("repair_drift") == 1


@pytest.mark.parametrize("data", ['{"type": "movie", "id": 4}', '{"type": "song", "id": 3}',
                                  "not json", "null", '{"type": "movie", "id": "3"}'])
def test_kodi_removing_a_row_we_do_not_map_is_left_alone(rig, data):
    from jellybear.adapters.kodi.monitor import Notification
    rig.mapping.put_item(ItemRef(CONN.id, "m1"), MOVIES.id, KodiRef("movie", 3, 30, 300), "e1",
                         UserData(False, 0, 0.0, None, False), kodi_db="video")
    rig.started()
    rig.commands.put(Notification("xbmc", "VideoLibrary.OnRemove", data))
    rig.service.cycle()
    assert "repair_drift" not in rig.log


def test_a_row_found_playing_another_file_is_drift(rig):
    """The play state paths found a mapped row that is not its item's any more."""
    rig.started()
    rig.service._signal.drift = True
    rig.service.cycle()
    assert rig.log.count("repair_drift") == 1
    rig.service.cycle()
    assert rig.log.count("repair_drift") == 1

def test_kodi_clean_repairs_drift_of_every_active_connection(tmp_path):
    from jellybear.adapters.kodi.monitor import Notification
    r = Rig(tmp_path, connections=(CONN, C2))
    r.started()
    for sync in r.syncs:
        sync.calls.clear()
    r.commands.put(Notification("xbmc", "VideoLibrary.OnCleanFinished", "null"))
    r.service.cycle()
    assert [s.calls.count("repair_drift") for s in r.syncs] == [1, 1]
    r.mapping.close()


def test_player_events_are_handled_while_a_first_sync_waits(tmp_path):
    """A first sync holds for playback in clock.wait: the worker keeps reporting."""
    r = Rig(tmp_path, watermarks=())

    def play():
        r.commands.put(PlayerEvent(EventKind.STARTED, file="f"))
        r.callbacks.sync_clock.wait(1.0)
        r.syncs[-1].on_first_sync = None
    r.make_parts_orig = r.make_parts

    def parts(conn, callbacks):
        p = r.make_parts_orig(conn, callbacks)
        p.sync.on_first_sync = play
        return p
    r.service._make_parts = parts
    r.service.start()
    first = r.log.index(("first_sync", MOVIES.id))
    assert r.log[first + 1] == ("player", "started")
    assert "playback.tick" in r.log[first:]
    r.mapping.close()


def test_commands_during_a_first_sync_wait_for_the_loop(tmp_path):
    r = Rig(tmp_path, watermarks=())
    r.make_parts_orig = r.make_parts

    def parts(conn, callbacks):
        p = r.make_parts_orig(conn, callbacks)

        def during():
            p.sync.on_first_sync = None
            r.commands.put(Command("rebuild"))
            callbacks.sync_clock.wait(1.0)
        p.sync.on_first_sync = during
        return p
    r.service._make_parts = parts
    r.service.start()
    assert ("rebuild", CONN.id) not in r.log
    r.service.cycle()
    assert ("rebuild", CONN.id) in r.log
    r.mapping.close()


# IPC


def test_ipc_rebuild_answers_at_once_and_runs_on_the_worker(rig):
    rig.started()
    assert rig.service.handle_ipc({"op": "rebuild"}) == {"ok": True}
    assert rig.log == []
    rig.service.cycle()
    assert rig.log[:4] == [("rebuild", CONN.id), ("flush_kept", CONN.id),
                           ("first_sync", MOVIES.id), ("first_sync", SHOWS.id)]


def test_ipc_rebuild_waits_for_playback(rig):
    rig.started()
    rig.state = playing()
    rig.service.handle_ipc({"op": "rebuild"})
    rig.service.cycle()
    assert ("rebuild", CONN.id) not in rig.log
    rig.state = idle(seconds_since_stop=5.0)
    rig.service.cycle()
    assert rig.log.count(("rebuild", CONN.id)) == 1


def test_ipc_rebuild_refused_without_sync(tmp_path):
    r = Rig(tmp_path, sync_enabled=False)
    r.service.start()
    assert r.service.handle_ipc({"op": "rebuild"})["ok"] is False
    r.mapping.close()


def test_ipc_resolve_runs_on_the_ipc_thread(rig):
    rig.started()
    assert rig.service.handle_ipc({"op": "resolve", "connection_id": CONN.id,
                                   "item_id": "m1"})["ok"] is True
    assert rig.commands.empty()


def test_rejected_token_off_the_worker_queues_a_renew(rig):
    """IPC resolve and the playback side call through Servers: a 401 there renews too."""
    rig.started()
    rig.servers_made[-1].capabilities_error = AuthRejected("401")
    with pytest.raises(AuthRejected):
        rig.servers.server(CONN.id).capabilities()
    assert rig.renewed == []                # not on the calling thread
    rig.renew_answers = [True]
    rig.service.cycle()
    assert rig.renewed == [CONN.id]


def test_a_401_the_user_meets_while_signed_out_signs_in_at_once(rig):
    """The account was disabled and is enabled again: the next browse or play signs in now,
    not after the wait (at most once per 10 s)."""
    rig.started()
    rig.sync.errors = [AuthRejected("401")]
    rig.commands.put(Command("catch_up", CONN.id, "test"))
    rig.service.cycle()
    assert rig.renewed == [CONN.id]
    rig.clock.advance(5)
    rig.commands.put(Command("auth", CONN.id, None))
    rig.service.cycle()
    assert rig.renewed == [CONN.id]                 # 5 s: not yet
    rig.clock.advance(5)
    rig.renew_answers = [True]
    rig.commands.put(Command("auth", CONN.id, None))
    rig.service.cycle()
    assert rig.renewed == [CONN.id, CONN.id] and rig.renewed_now == [False, True]
    assert len(rig.sockets) == 2


def test_a_401_of_a_replaced_server_is_stale(rig):
    rig.started()
    old = rig.servers_made[-1]
    old.capabilities_error = AuthRejected("401")
    stand_in = rig.servers.server(CONN.id)
    rig.renew_answers = [True]
    rig.commands.put(Command("auth", CONN.id, old))
    rig.service.cycle()                     # renewed: a new server
    with pytest.raises(AuthRejected):
        old.capabilities()
    rig.commands.put(Command("auth", CONN.id, old))
    rig.service.cycle()
    assert rig.renewed == [CONN.id]
    assert stand_in.libraries() == rig.libraries    # the stand-in follows the new one


def test_sync_off_retries_a_failed_renew(tmp_path):
    r = Rig(tmp_path, sync_enabled=False)
    r.service.start()
    r.commands.put(Command("auth", CONN.id))
    r.service.cycle()
    r.clock.advance(5)                      # a user's 401 within 10 s: no second sign-in
    r.commands.put(Command("auth", CONN.id))
    r.service.cycle()
    assert r.renewed == [CONN.id]
    r.clock.advance(55)
    r.renew_answers = [True]
    r.service.cycle()
    assert r.renewed == [CONN.id, CONN.id]
    assert r.servers.current(CONN.id) is r.servers_made[-1] and len(r.servers_made) == 2
    r.mapping.close()


def test_capabilities_only_on_a_real_reconnect(rig):
    rig.started()
    rig.socket_up()
    rig.service.cycle()
    rig.socket_up()                         # already up: no reconnect
    rig.service.cycle()
    assert rig.log.count("capabilities") == 1
    # the reconnect's, then the one before its catch-up
    assert rig.log.count(("flush_kept", CONN.id)) == 2
    assert rig.catch_ups() == [("catch_up", "reconnect")]


def test_interrupted_first_sync_resumes_on_reconnect(tmp_path):
    """R13 for every catch-up request, not only at start."""
    r = Rig(tmp_path, watermarks=())
    r.on_sync = lambda sync: setattr(sync, "first_errors", [ConnectionLost("gone")])
    r.service.start()
    assert r.notified == [unreachable()]
    r.socket_up()
    r.service.cycle()
    assert [e for e in r.log if e[0] == "first_sync"] == [
        ("first_sync", MOVIES.id), ("first_sync", MOVIES.id), ("first_sync", SHOWS.id)]
    assert r.catch_ups() == []              # no library has a watermark yet
    r.mapping.close()


def test_abort_during_a_first_sync_skips_the_catch_up(tmp_path):
    r = Rig(tmp_path, watermarks=(MOVIES,))

    def setup(sync):
        sync.on_first_sync = lambda: setattr(r.clock, "abort", True)
    r.on_sync = setup
    r.service.start()
    assert ("first_sync", SHOWS.id) in r.log and r.catch_ups() == []
    r.mapping.close()


def test_connections_changed_reloads_and_syncs(rig):
    rig.started()
    new = Connection("c2", "srv2", "http://other:8096", "Other", "u2", "bob", True, "dev")
    rig.mapping.save_connection(new)
    rig.mapping.set_choice(LibraryChoice("srv2", "lib-x", "c2", Mode.SYNC))
    rig.libraries.append(Library("lib-x", "New", "movies"))
    rig.service.handle_ipc({"op": "connections_changed"})
    rig.service.cycle()
    assert rig.servers.connection("c2") == new
    assert ("first_sync", "lib-x") in rig.log
    assert sum(1 for s in rig.sockets if s.started and not s.stopped) == 2


def test_a_rename_keeps_the_socket_and_the_parts(rig):
    rig.started()
    sockets = list(rig.sockets)
    conn = rig.mapping.connections()[0]
    rig.mapping.save_connection(dataclasses.replace(conn, name="Renamed"))
    rig.service.handle_ipc({"op": "connections_changed"})
    rig.service.cycle()
    assert rig.sockets == sockets and not any(sock.stopped for sock in rig.sockets)
    assert rig.servers.connection(conn.id).name == "Renamed"


def _map_movie(mapping, item_id="m1", lib=MOVIES):
    from jellybear.domain.model import KodiRef, UserData
    mapping.put_item(ItemRef(CONN.id, item_id), lib.id, KodiRef("movie", 1, 1, 1), "e1",
                     UserData(False, 0, 0.0, None, False), kodi_db="video")


def test_library_switched_off_is_rebuilt_on_connections_changed(rig):
    _map_movie(rig.mapping)
    rig.started()
    rig.mapping.set_choice(LibraryChoice("srv", MOVIES.id, CONN.id, Mode.OFF))
    rig.service.handle_ipc({"op": "connections_changed"})
    rig.service.cycle()
    assert ("rebuild", CONN.id, MOVIES.id) in rig.log
    assert ("rebuild", CONN.id, SHOWS.id) not in rig.log
    assert "signal.batch_written" in rig.log
    assert ("first_sync", MOVIES.id) not in rig.log


def test_a_library_off_whose_rebuild_removed_nothing_sends_no_signal(rig):
    _map_movie(rig.mapping)
    rig.started()
    rig.rebuild.removed = 0
    rig.mapping.set_choice(LibraryChoice("srv", MOVIES.id, CONN.id, Mode.OFF))
    rig.service.handle_ipc({"op": "connections_changed"})
    rig.service.cycle()
    assert ("rebuild", CONN.id, MOVIES.id) in rig.log
    assert "signal.batch_written" not in rig.log


def test_library_off_with_mapped_items_is_rebuilt_at_start(rig):
    _map_movie(rig.mapping)
    rig.mapping.set_choice(LibraryChoice("srv", MOVIES.id, CONN.id, Mode.OFF))
    rig.service.start()
    assert ("rebuild", CONN.id, MOVIES.id) in rig.log
    assert rig.log.index(("rebuild", CONN.id, MOVIES.id)) < rig.log.index(
        ("catch_up", "start"))


def test_sync_to_browse_removes_the_library_rows(rig):
    _map_movie(rig.mapping)
    rig.started()
    rig.mapping.set_choice(LibraryChoice("srv", MOVIES.id, CONN.id, Mode.BROWSE))
    rig.service.handle_ipc({"op": "connections_changed"})
    rig.service.cycle()
    assert ("rebuild", CONN.id, MOVIES.id) in rig.log
    assert ("first_sync", MOVIES.id) not in rig.log


def test_sync_to_browse_removes_a_mapped_song(tmp_path):
    from jellybear.domain.model import KodiRef, UserData
    r = Rig(tmp_path, libraries=(MOVIES, MUSIC), watermarks=())
    r.mapping.put_item(ItemRef(CONN.id, "s1"), MUSIC.id, KodiRef("song", 1, 1, 1), "e1",
                       UserData(False, 0, 0.0, None, False), kodi_db="music")
    r.started()
    r.mapping.set_choice(LibraryChoice("srv", MUSIC.id, CONN.id, Mode.BROWSE))
    r.service.handle_ipc({"op": "connections_changed"})
    r.service.cycle()
    assert ("rebuild", CONN.id, MUSIC.id) in r.log
    assert ("first_sync", MUSIC.id) not in r.log
    r.mapping.close()


def test_browse_to_sync_runs_a_first_sync(tmp_path):
    r = Rig(tmp_path, watermarks=(SHOWS,))
    r.mapping.set_choice(LibraryChoice("srv", MOVIES.id, CONN.id, Mode.BROWSE))
    r.service.start()
    assert ("first_sync", MOVIES.id) not in r.log
    r.mapping.set_choice(LibraryChoice("srv", MOVIES.id, CONN.id, Mode.SYNC))
    r.service.handle_ipc({"op": "connections_changed"})
    r.service.cycle()
    assert ("first_sync", MOVIES.id) in r.log
    r.service.stop()
    r.mapping.close()


def test_library_off_without_items_is_left_alone(rig):
    rig.mapping.set_choice(LibraryChoice("srv", MOVIES.id, CONN.id, Mode.OFF))
    rig.service.start()
    assert not [e for e in rig.log if isinstance(e, tuple) and e[0] == "rebuild"]


NEW = Connection("c2", "srv", "http://jf:8096", "Jelly", "u2", "bob", True, "dev")
C2 = Connection("c2", "srv2", "http://other:8096", "Other", "u2", "bob", True, "dev2")


def two(tmp_path):
    return Rig(tmp_path, connections=(CONN, C2))


def test_a_leaving_connection_is_removed_on_connections_changed(rig):
    rig.started()
    rig.mapping.save_connection(NEW)
    rig.mapping.set_choice(LibraryChoice("srv", MOVIES.id, CONN.id, Mode.OFF))
    rig.mapping.set_choice(LibraryChoice("srv", MOVIES.id, NEW.id, Mode.SYNC))
    rig.mapping.meta_set(LEAVING_KEY, CONN.id)
    first_socket = rig.sockets[0]

    rig.service.handle_ipc({"op": "connections_changed"})
    rig.service.cycle()

    assert rig.log.index(("remove_rows", CONN.id)) < rig.log.index(("logout", CONN.id)) \
        < rig.log.index(("forget", CONN.id))
    assert first_socket.stopped
    assert [c.id for c in rig.mapping.connections()] == [NEW.id]
    assert rig.servers.connection(CONN.id) is None
    assert ("first_sync", MOVIES.id) in rig.log
    assert not rig.mapping.meta_get(LEAVING_KEY)
    assert rig.log.index(("forget", CONN.id)) < rig.log.index(("first_sync", MOVIES.id))


def test_a_leaving_connection_left_behind_is_removed_at_start(rig):
    rig.mapping.save_connection(NEW)
    rig.mapping.meta_set(LEAVING_KEY, CONN.id)
    rig.service.start()
    assert rig.log[:3] == [("remove_rows", CONN.id), ("logout", CONN.id),
                           ("forget", CONN.id)]                # its socket never started
    assert [c.id for c in rig.mapping.connections()] == [NEW.id]
    assert "repair_drift" in rig.log and len(rig.syncs) == 2   # c1 made, then dropped
    assert not rig.mapping.meta_get(LEAVING_KEY)


def test_secrets_that_cannot_be_forgotten_do_not_stop_the_other_removals(tmp_path):
    c3 = Connection("c3", "srv3", "http://third:8096", "Third", "u3", "cy", True, "dev3")
    r = Rig(tmp_path, connections=(CONN, C2, c3))
    r.mapping.meta_set(LEAVING_KEY, ",".join((CONN.id, C2.id)))

    def forget(cid):
        if cid == CONN.id:
            raise OSError("secrets.json stays locked")
        r.log.append(("forget", cid))
    r.service._forget = forget
    r.service.start()
    assert ("remove_rows", C2.id) in r.log and ("forget", C2.id) in r.log
    assert [c.id for c in r.mapping.connections()] == [c3.id]
    assert not r.mapping.meta_get(LEAVING_KEY)
    r.mapping.close()


def test_a_failed_removal_stays_pending(rig):
    def broken(connection_id):
        raise RuntimeError("db locked")
    rig.rebuild.remove_rows = broken
    rig.mapping.meta_set(LEAVING_KEY, CONN.id)
    rig.service.start()
    assert rig.mapping.meta_get(LEAVING_KEY) == CONN.id
    assert not rig.sockets[0].started and rig.sync.calls == []   # still leaving


def test_a_failed_removal_is_tried_again_on_a_timer(rig):
    calls = []

    def once_broken(connection_id):
        calls.append(connection_id)
        if len(calls) == 1:
            raise RuntimeError("db locked")
        rig.log.append(("remove_rows", connection_id))
        return True
    rig.rebuild.remove_rows = once_broken
    rig.mapping.save_connection(NEW)
    rig.mapping.meta_set(LEAVING_KEY, CONN.id)
    rig.service.start()
    assert calls == [CONN.id]
    rig.clock.advance(REMOVAL_RETRY - 1)
    rig.service.cycle()
    assert calls == [CONN.id]                       # not every cycle
    rig.clock.advance(1)
    rig.service.cycle()
    assert calls == [CONN.id, CONN.id]
    assert [c.id for c in rig.mapping.connections()] == [NEW.id]
    assert not rig.mapping.meta_get(LEAVING_KEY)
    rig.clock.advance(REMOVAL_RETRY)
    rig.service.cycle()
    assert calls == [CONN.id, CONN.id]              # done: no further try


def test_a_connection_added_again_during_a_failed_removal_stays(rig):
    """The user adds c1 again while its removal runs; the removal then fails (R17)."""
    calls = []

    def readded_then_broken(connection_id):
        calls.append(connection_id)
        rig.mapping.meta_set(LEAVING_KEY, "")       # the plugin's setup, meanwhile
        raise RuntimeError("db locked")
    rig.rebuild.remove_rows = readded_then_broken
    rig.mapping.meta_set(LEAVING_KEY, CONN.id)
    rig.service.start()
    assert calls == [CONN.id]
    assert not rig.mapping.meta_get(LEAVING_KEY)
    assert [c.id for c in rig.mapping.connections()] == [CONN.id]
    assert rig.servers.connection(CONN.id) == CONN
    rig.service.cycle()
    assert rig.sockets[-1].started                  # it is a connection again
    assert ("catch_up", "connections changed") in rig.sync.calls
    rig.service.handle_ipc({"op": "connections_changed"})
    rig.service.cycle()
    rig.clock.advance(IDLE_CATCH_UP)
    rig.service.cycle()
    assert calls == [CONN.id]


def test_removal_rereads_the_key_and_keeps_ids_added_meanwhile(tmp_path):
    """R17: written back as the current value minus the removed ids."""
    r = two(tmp_path)
    calls = []

    def remove(connection_id):
        calls.append(connection_id)
        r.mapping.meta_set(LEAVING_KEY, "c1,c2")    # the user removes c2 meanwhile
        return True
    r.rebuild.remove_rows = remove
    r.mapping.meta_set(LEAVING_KEY, "c1")
    r.service.start()
    assert calls == ["c1"]
    assert r.mapping.meta_get(LEAVING_KEY) == "c2"
    r.mapping.close()


def test_unknown_ipc_op(rig):
    assert rig.service.handle_ipc({"op": "nope"})["ok"] is False


# stop


def test_stop_stops_sockets_and_ipc_and_closes_the_databases(rig):
    rig.service.start()
    rig.service.stop()
    assert all(s.stopped for s in rig.sockets)
    assert rig.ipc.stopped and rig.closed == ["db"]


def test_stop_gives_the_workers_the_stop_budget_alongside_the_sockets(tmp_path):
    from jellybear.app.service_loop import STOP_SECONDS
    asked = []

    class StopperRig(Rig):
        def service_kw(self):
            return {"stoppers": [asked.append]}
    rig = StopperRig(tmp_path)
    rig.service.start()
    rig.service.stop()
    assert asked == [STOP_SECONDS]
    assert all(s.stopped for s in rig.sockets) and rig.closed == ["db"]
    rig.mapping.close()


def test_run_stops_when_kodi_aborts(rig):
    rig.clock.abort = True
    rig.service.run()
    assert rig.ipc.stopped and rig.closed == ["db"]


def test_an_error_in_a_cycle_pauses_longer_while_it_keeps_failing(rig, monkeypatch):
    """M8: the loop goes on; 1, 5, 30, 60 s, then 60 s; a good cycle starts over."""
    import xbmc
    outcomes = [False] * 6 + [True, False, True]
    cycles = []

    def cycle():
        cycles.append(len(rig.clock.waits))
        if not outcomes:
            rig.clock.abort = True
            return
        if not outcomes.pop(0):
            raise OSError("disk full")
    monkeypatch.setattr(rig.service, "cycle", cycle)
    rig.service.run()
    assert rig.clock.waits == [1, 5, 30, 60, 60, 60, CYCLE, 1, CYCLE, CYCLE]
    assert len(cycles) == 10
    assert rig.ipc.stopped and rig.closed == ["db"]
    failed = [line for line, _ in xbmc.LOGGED if "cycle failed" in line]
    assert len(failed) == 7 and all("Traceback" in line and "disk full" in line
                                    for line in failed)


def test_a_library_type_v01_does_not_sync_is_skipped_and_logged_once(tmp_path):
    import xbmc
    r = Rig(tmp_path, libraries=(MOVIES, OTHER), watermarks=(MOVIES,))
    r.mapping.set_choice(LibraryChoice("srv", OTHER.id, CONN.id, Mode.SYNC))
    r.service.start()
    r.commands.put(Command("catch_up", CONN.id, "again"))
    r.service.cycle()
    assert ("first_sync", OTHER.id) not in r.log
    assert r.catch_ups() == [("catch_up", "start"), ("catch_up", "again")]
    lines = [line for line, _ in xbmc.LOGGED if OTHER.name in line and "not synced" in line]
    assert len(lines) == 1
    r.mapping.close()


# v0.2: removals wait for playback, reload only what changed


def playing():
    return idle(video_playing=True, seconds_since_stop=0.0)


def removals(rig):
    return [e for e in rig.log if isinstance(e, tuple) and e[0] == "remove_rows"]


def test_removal_waits_for_playback_then_runs(tmp_path):
    r = two(tmp_path).started()
    r.state = playing()
    r.mapping.meta_set(LEAVING_KEY, C2.id)
    r.service.handle_ipc({"op": "connections_changed"})
    r.service.cycle()
    assert removals(r) == []
    assert r.sockets[1].stopped                     # leaving: no socket meanwhile
    r.state = idle(seconds_since_stop=4.0)          # stopped 4 s ago
    r.service.cycle()
    assert removals(r) == []
    r.state = idle(seconds_since_stop=5.0)
    r.service.cycle()
    r.service.cycle()
    assert removals(r) == [("remove_rows", C2.id)]
    assert r.mapping.meta_get(LEAVING_KEY) == ""
    assert r.servers.connection(C2.id) is None
    r.mapping.close()


def test_library_off_waits_for_playback(rig):
    _map_movie(rig.mapping)
    rig.started()
    rig.state = playing()
    rig.mapping.set_choice(LibraryChoice("srv", MOVIES.id, CONN.id, Mode.OFF))
    rig.service.handle_ipc({"op": "connections_changed"})
    rig.service.cycle()
    assert ("rebuild", CONN.id, MOVIES.id) not in rig.log
    rig.state = idle(seconds_since_stop=5.0)
    rig.service.cycle()
    rig.service.cycle()
    assert rig.log.count(("rebuild", CONN.id, MOVIES.id)) == 1


def test_library_off_waits_for_playback_at_start(rig):
    _map_movie(rig.mapping)
    rig.mapping.set_choice(LibraryChoice("srv", MOVIES.id, CONN.id, Mode.OFF))
    rig.state = playing()
    rig.service.start()
    assert ("rebuild", CONN.id, MOVIES.id) not in rig.log
    rig.state = idle()
    rig.service.cycle()
    assert rig.log.count(("rebuild", CONN.id, MOVIES.id)) == 1


def test_leaving_connection_gets_no_sync_or_socket(tmp_path):
    r = two(tmp_path)
    r.mapping.meta_set(LEAVING_KEY, C2.id)
    r.state = playing()                             # its removal waits
    r.service.start()
    leaving_sync, leaving_socket = r.syncs[1], r.sockets[1]
    assert r.parts_made == [CONN.id, C2.id]        # it keeps its server for the logout
    assert r.servers.connection(C2.id) == C2
    assert not leaving_socket.started
    leaving_socket.callbacks.on_state(True)         # a stray event changes nothing
    leaving_socket.callbacks.on_change(Change(ItemRef(C2.id, "m1"), ChangeKind.UPDATED))
    r.commands.put(Command("catch_up", C2.id, "test"))
    for _ in range(3):
        r.clock.advance(IDLE_CATCH_UP)
        r.state = idle(video_playing=True, idle_seconds=999, seconds_since_stop=0.0)
        r.service.cycle()
    assert leaving_sync.calls == []
    assert removals(r) == []
    assert r.syncs[0].calls                         # the other one syncs
    r.mapping.close()


def test_reload_keeps_unchanged_connections(rig):
    rig.started()
    first_socket = rig.sockets[0]
    rig.mapping.save_connection(C2)
    rig.service.handle_ipc({"op": "connections_changed"})
    rig.service.cycle()
    assert not first_socket.stopped
    assert rig.parts_made == [CONN.id, C2.id]
    assert rig.sockets[1].started


def test_reload_rebuilds_a_changed_connection(rig):
    rig.started()
    first_socket = rig.sockets[0]
    moved = Connection(CONN.id, "srv", "http://jf2:8096", "Jelly", "u1", "ann", True, "dev")
    rig.mapping.save_connection(moved)
    rig.service.handle_ipc({"op": "connections_changed"})
    rig.service.cycle()
    assert first_socket.stopped and rig.sockets[-1].started
    assert rig.parts_made == [CONN.id, CONN.id]
    assert rig.servers.connection(CONN.id) == moved


def test_reload_rebuilds_a_connection_with_a_new_token(rig):
    rig.tokens[CONN.id] = "old"
    rig.started()
    first_socket = rig.sockets[0]
    rig.service.handle_ipc({"op": "connections_changed"})
    rig.service.cycle()
    assert not first_socket.stopped and rig.parts_made == [CONN.id]
    rig.tokens[CONN.id] = "new"                     # signed in again
    rig.service.handle_ipc({"op": "connections_changed"})
    rig.service.cycle()
    assert first_socket.stopped and rig.sockets[-1].started
    assert rig.parts_made == [CONN.id, CONN.id]
    assert rig.servers.current(CONN.id) is rig.servers_made[-1]


def test_a_renewal_records_the_new_token(rig):
    rig.tokens[CONN.id] = "old"
    rig.started()

    def renew(cid, now=False):
        rig.tokens[cid] = "new"
        return True
    rig.renew = renew
    rig.service._renew = renew
    rig.commands.put(Command("auth", CONN.id))
    rig.service.cycle()
    assert rig.parts_made == [CONN.id, CONN.id]
    rig.service.handle_ipc({"op": "connections_changed"})
    rig.service.cycle()
    assert rig.parts_made == [CONN.id, CONN.id]     # the renewed token is not "changed"


def test_stale_socket_down_after_rebuild_is_ignored(rig):
    rig.started()
    old_callbacks = rig.callbacks
    rig.tokens[CONN.id] = "new"
    rig.service.handle_ipc({"op": "connections_changed"})
    rig.service.cycle()
    rig.socket_up()                                 # the new socket is up
    rig.service.cycle()
    assert rig.service._rts[CONN.id].connected
    old_callbacks.on_state(False)                   # the old one closes late
    rig.service.cycle()
    assert rig.service._rts[CONN.id].connected
    rig.commands.put(Command("socket", CONN.id, (0, False)))
    rig.service.cycle()
    assert rig.service._rts[CONN.id].connected
    rig.socket_up(False)                            # the current one counts
    rig.service.cycle()
    assert not rig.service._rts[CONN.id].connected


def _up_before_the_start_catch_up(r):
    """The socket's up is dequeued after the socket starts and before the catch-up."""
    start = FakeSocket.start

    def start_and_up(sock):
        start(sock)
        sock.callbacks.on_state(True)
        r.service._drain()
    return start_and_up


def test_socket_up_before_the_start_catch_up_asks_for_no_reconnect_catch_up(tmp_path, monkeypatch):
    r = Rig(tmp_path)
    monkeypatch.setattr(FakeSocket, "start", _up_before_the_start_catch_up(r))
    r.service.start()
    r.service.cycle()
    r.service.cycle()
    assert r.catch_ups() == [("catch_up", "start")]
    assert r.service._rts[CONN.id].connected
    r.socket_up(False)                              # a later up after a down does count
    r.socket_up()
    r.service.cycle()
    assert r.catch_ups()[-1] == ("catch_up", "reconnect")
    r.mapping.close()


@pytest.mark.parametrize("flap", [False, True])
def test_socket_up_during_the_start_catch_up_still_gets_a_reconnect_catch_up(tmp_path, flap):
    r = Rig(tmp_path)

    def during():
        r.sync.on_catch_up = None
        r.socket_up()
        if flap:
            r.socket_up(False)
            r.socket_up()
        r.callbacks.sync_clock.wait(0)              # the pump takes the commands
    r.on_sync = lambda sync: setattr(sync, "on_catch_up", during)
    r.service.start()
    r.service.cycle()
    assert r.catch_ups() == [("catch_up", "start"), ("catch_up", "reconnect")]
    r.mapping.close()


# a token the websocket handshake refused

def test_socket_rejected_token_renews_and_rebuilds_the_socket(rig):
    rig.started()
    old = rig.sockets[-1]
    rig.renew_answers = [True]
    rig.callbacks.on_rejected()
    rig.service.cycle()
    assert rig.renewed == [CONN.id]
    assert old.stopped and len(rig.sockets) == 2 and rig.sockets[-1].started
    assert rig.service._rts[CONN.id].generation == 1


def test_socket_rejected_of_an_old_generation_is_ignored(rig):
    rig.started()
    old_callbacks = rig.callbacks
    rig.renew_answers = [True]
    rig.commands.put(Command("auth", CONN.id))
    rig.service.cycle()                             # renewed: generation 1
    old_callbacks.on_rejected()                     # the old socket's late 403
    rig.service.cycle()
    assert rig.renewed == [CONN.id]


def test_socket_rejected_without_a_password_asks_for_one_renew_per_outage(rig):
    rig.started()
    rig.callbacks.on_rejected()
    rig.service.cycle()
    rig.callbacks.on_rejected()                     # one outage, one renew
    rig.service.cycle()
    assert rig.renewed == [CONN.id]
    assert rig.service._rts[CONN.id].auth_failed


def test_socket_rejected_with_a_fresh_token_does_not_renew_in_a_loop(rig, monkeypatch):
    """A proxy that refuses /socket while HTTP works: every new socket is rejected too."""
    def reject(sock):
        sock.callbacks.on_rejected()
    monkeypatch.setattr(FakeSocket, "start", reject)
    rig.started()
    rig.renew_answers = [True] * 10
    rig.callbacks.on_rejected()
    for _ in range(5):
        rig.service.cycle()
    assert rig.renewed == [CONN.id] and len(rig.sockets) == 2
    rig.clock.advance(RENEW_RETRY)                  # the parked socket is not rebuilt by time
    rig.callbacks.on_rejected()
    rig.service.cycle()
    assert rig.renewed == [CONN.id, CONN.id]


# fix round: a removal guarded against re-add and playback


def test_a_connection_added_again_during_a_successful_removal_is_kept(rig):
    """A re-add always brings a new device id and token: the stored connection differs."""
    readded = Connection(CONN.id, "srv", "http://jf:8096", "Jelly", "u1", "ann", True, "dev-new")
    rig.tokens[CONN.id] = "old"

    def readd(connection_id):
        rig.log.append(("remove_rows", connection_id))
        rig.mapping.save_connection(readded)        # the plugin's setup, meanwhile
        rig.tokens[CONN.id] = "new"
        rig.mapping.meta_set(LEAVING_KEY, "")
        return True
    rig.rebuild.remove_rows = readd
    rig.mapping.meta_set(LEAVING_KEY, CONN.id)
    rig.service.start()
    assert ("remove_rows", CONN.id) in rig.log
    assert ("logout", CONN.id) not in rig.log and ("forget", CONN.id) not in rig.log
    assert rig.mapping.connections() == [readded]
    assert not rig.mapping.meta_get(LEAVING_KEY)
    rig.service.cycle()                             # the queued reload
    assert rig.servers.connection(CONN.id) == readded
    assert rig.sockets[-1].started and len(rig.parts_made) == 2


def test_a_re_add_not_yet_off_the_key_keeps_the_connection(rig):
    """The setup saves the connection before it clears the key."""
    readded = Connection(CONN.id, "srv", "http://jf:8096", "Jelly", "u1", "ann", True, "dev-new")

    def readd(connection_id):
        rig.log.append(("remove_rows", connection_id))
        rig.mapping.save_connection(readded)
        return True
    rig.rebuild.remove_rows = readd
    rig.mapping.meta_set(LEAVING_KEY, CONN.id)
    rig.service.start()
    assert rig.mapping.connections() == [readded]
    assert rig.mapping.meta_get(LEAVING_KEY) == CONN.id
    assert ("logout", CONN.id) not in rig.log and ("forget", CONN.id) not in rig.log
    assert rig.commands.empty()                     # no reload loop while the key lists it
    rig.service.handle_ipc({"op": "connections_changed"})   # a reload in that window
    rig.service.cycle()
    assert rig.mapping.connections() == [readded]
    assert ("logout", CONN.id) not in rig.log and len(rig.parts_made) == 1
    rig.mapping.meta_set(LEAVING_KEY, "")           # the setup finishes
    rig.service.handle_ipc({"op": "connections_changed"})
    rig.service.cycle()
    assert rig.servers.connection(CONN.id) == readded and rig.sockets[-1].started


def test_secrets_stay_when_the_token_changed_during_the_removal(rig):
    rig.tokens[CONN.id] = "old"

    def new_token(connection_id):
        rig.log.append(("remove_rows", connection_id))
        rig.tokens[CONN.id] = "new"
        return True
    rig.rebuild.remove_rows = new_token
    rig.mapping.meta_set(LEAVING_KEY, CONN.id)
    rig.service.start()
    assert rig.mapping.connections() == []
    assert ("logout", CONN.id) in rig.log and ("forget", CONN.id) not in rig.log


def test_the_gate_is_checked_before_each_removal(tmp_path):
    r = two(tmp_path)

    def rows(connection_id):
        r.log.append(("remove_rows", connection_id))
        r.state = playing()                         # playback starts after the first
        return True
    r.rebuild.remove_rows = rows
    r.mapping.meta_set(LEAVING_KEY, "c1,c2")
    r.service.start()
    assert removals(r) == [("remove_rows", "c1")]
    assert r.mapping.meta_get(LEAVING_KEY) == "c2"
    r.state = idle()
    r.service.cycle()
    assert removals(r) == [("remove_rows", "c1"), ("remove_rows", "c2")]
    assert r.mapping.meta_get(LEAVING_KEY) == ""
    r.mapping.close()


def test_a_leaving_connection_is_not_renewed(tmp_path):
    r = two(tmp_path)
    r.mapping.meta_set(LEAVING_KEY, C2.id)
    r.state = playing()
    r.service.start()
    r.commands.put(Command("auth", C2.id))
    r.service.cycle()
    assert r.renewed == []
    r.mapping.close()


def test_rebuild_all_skips_a_leaving_connection(tmp_path):
    r = two(tmp_path)
    r.mapping.meta_set(LEAVING_KEY, C2.id)

    def broken(connection_id):
        raise RuntimeError("db locked")
    r.rebuild.remove_rows = broken                  # c2 stays leaving
    r.service.start()
    r.service.handle_ipc({"op": "rebuild"})
    r.service.cycle()
    assert ("rebuild", CONN.id) in r.log and ("rebuild", C2.id) not in r.log
    r.mapping.close()


# v0.2: a long first sync gives way to IPC work


PAGES = 5


def paged(r, during=None):
    """First syncs of PAGES pages that check for an abort before each page, as SyncService
    does, and keep their progress in ``r.progress``. ``during(cid, page)`` runs after a
    page; a finished sync sets the watermark."""
    r.progress = {}
    make = r.make_parts

    def parts(conn, callbacks):
        p = make(conn, callbacks)

        def first_sync(library):
            key = (conn.id, library.id)
            while r.progress.get(key, 0) < PAGES:
                if callbacks.sync_clock.wait(0):
                    return
                r.progress[key] = page = r.progress.get(key, 0) + 1
                r.log.append(("page", conn.id, page))
                if during:
                    during(conn.id, page)
            r.mapping.set_watermark(conn.id, library.id, WATERMARK)
        p.sync.first_sync = first_sync
        return p
    r.service._make_parts = parts
    return r


def pages(r, cid=CONN.id):
    return [e[2] for e in r.log if isinstance(e, tuple) and e[:2] == ("page", cid)]


def once(call):
    done = []

    def run(*args):
        if not done:
            done.append(True)
            call(*args)
    return run


def test_connections_changed_during_first_sync_interrupts_it(tmp_path):
    """The sync stops after page 2; the next cycle runs the reload first, then resumes."""
    r = Rig(tmp_path, libraries=(MOVIES,), watermarks=())

    def during(cid, page):
        if page == 2:
            r.mapping.save_connection(C2)
            r.service.handle_ipc({"op": "connections_changed"})
    paged(r, during)
    r.service.start()
    assert pages(r) == [1, 2]
    assert r.servers.connection(C2.id) is None      # the reload waits for the page
    r.log.clear()
    r.service.cycle()
    assert r.servers.connection(C2.id) == C2
    assert r.log.index("socket.start") < r.log.index(("page", CONN.id, 3))
    assert pages(r) == [3, 4, 5]
    assert r.catch_ups() == []                      # the reload's run was the resume
    r.mapping.close()


def test_rebuild_during_first_sync_runs_after_the_page(tmp_path):
    r = Rig(tmp_path, libraries=(MOVIES,), watermarks=())
    rebuild_once = once(lambda: r.service.handle_ipc({"op": "rebuild"}))
    paged(r, lambda cid, page: page == 2 and rebuild_once())
    rebuild = r.rebuild.rebuild

    def clearing(cid, lib=None):                    # as RebuildService does
        r.progress.clear()
        r.mapping.clear_watermark(cid, MOVIES.id)
        return rebuild(cid, lib)
    r.rebuild.rebuild = clearing
    r.service.start()
    assert pages(r) == [1, 2] and ("rebuild", CONN.id) not in r.log
    r.service.cycle()
    assert r.log.index(("page", CONN.id, 2)) < r.log.index(("rebuild", CONN.id))
    assert pages(r) == [1, 2, 1, 2, 3, 4, 5]
    r.mapping.close()


def test_socket_state_during_first_sync_is_handled_at_once(tmp_path):
    """The state at once; capabilities and kept reports wait for the loop."""
    r = Rig(tmp_path, libraries=(MOVIES,), watermarks=())
    connected = []

    def during(cid, page):
        if page == 2:
            r.socket_up()
            r.commands.put(Command("restart", CONN.id))
            r.commands.put(Command("catch_up", CONN.id, "asked"))
        if page == 3:
            connected.append(r.service._rts[CONN.id].connected)
    paged(r, during)
    r.service.start()
    assert pages(r) == [1, 2, 3, 4, 5]              # nothing of it interrupts
    assert connected == [True]
    # the one flush_kept is that of the sync's start, before its first page
    assert "capabilities" not in r.log and r.log.count(("flush_kept", CONN.id)) == 1
    assert r.log.index(("flush_kept", CONN.id)) < r.log.index(("page", CONN.id, 1))
    r.service.cycle()
    assert r.log[r.log.index("capabilities") + 1] == ("flush_kept", CONN.id)
    assert r.catch_ups() == [("catch_up", "reconnect")]
    r.mapping.close()


def socket_up_at_page_2(r, error):
    def during(cid, page):
        if page == 2:
            r.servers_made[-1].capabilities_error = error
            r.socket_up()
    return paged(r, during)


def test_capabilities_rejected_during_first_sync_renews_after_it(tmp_path):
    r = socket_up_at_page_2(Rig(tmp_path, libraries=(MOVIES,), watermarks=()),
                            AuthRejected("401"))
    r.renew_answers = [True]
    r.service.start()
    assert pages(r) == [1, 2, 3, 4, 5]
    assert r.renewed == [] and r.parts_made == [CONN.id]    # no re-login under the sync
    r.service.cycle()
    assert r.renewed == [CONN.id] and r.parts_made == [CONN.id, CONN.id]
    r.service.cycle()
    assert r.renewed == [CONN.id]
    r.mapping.close()


def test_capabilities_unreachable_during_first_sync_waits_for_the_loop(tmp_path):
    r = socket_up_at_page_2(Rig(tmp_path, libraries=(MOVIES,), watermarks=()),
                            ConnectionLost("gone"))
    r.service.start()
    assert pages(r) == [1, 2, 3, 4, 5] and r.notified == []
    r.service.cycle()
    assert r.notified == [unreachable()]
    assert ("flush_kept", CONN.id) in r.log
    r.mapping.close()


def test_interrupt_does_not_stop_the_service(tmp_path):
    r = Rig(tmp_path, libraries=(MOVIES,), watermarks=())

    def during(cid, page):
        if page == 2:
            r.service.handle_ipc({"op": "connections_changed"})
        if page == PAGES:
            r.clock.abort = True
    paged(r, during)
    r.service.run()
    assert pages(r) == [1, 2, 3, 4, 5]
    assert r.ipc.stopped
    r.mapping.close()


def test_requests_wait_while_interrupted(tmp_path):
    """R19: retry_failed stops c1's first sync; c1's resume and c2's request run in the
    next cycle."""
    r = Rig(tmp_path, libraries=(MOVIES,), connections=(CONN, C2))
    retry_once = once(lambda: r.commands.put(Command("retry_failed")))
    paged(r, lambda cid, page: cid == CONN.id and page == 2 and retry_once())
    r.started()
    for cid in (CONN.id, C2.id):
        r.mapping.clear_watermark(cid, MOVIES.id)
        r.commands.put(Command("catch_up", cid, "asked"))
    r.service.cycle()
    assert pages(r) == [1, 2] and pages(r, C2.id) == []
    r.service.cycle()
    assert pages(r) == [1, 2, 3, 4, 5] and pages(r, C2.id) == [1, 2, 3, 4, 5]
    r.mapping.close()


def test_an_interrupted_catch_up_is_requested_again(rig):
    rig.started()

    def during():
        rig.commands.put(Command("retry_failed"))
        rig.callbacks.sync_clock.wait(0)
    rig.sync.on_catch_up = once(during)
    rig.commands.put(Command("catch_up", CONN.id, "asked"))
    rig.service.cycle()
    assert rig.catch_ups() == [("catch_up", "asked")]
    rig.service.cycle()
    assert rig.catch_ups() == [("catch_up", "asked"), ("catch_up", "resume")]


def test_a_resumed_catch_up_does_not_give_way_again(rig):
    """An interrupted delta starts over: IPC work every cycle must not starve it."""
    rig.started()
    answers = []

    def during():
        rig.commands.put(Command("retry_failed"))
        answers.append(rig.callbacks.sync_clock.wait(0))
    rig.sync.on_catch_up = during
    rig.commands.put(Command("catch_up", CONN.id, "asked"))
    for _ in range(3):
        rig.service.cycle()
    assert rig.catch_ups() == [("catch_up", "asked"), ("catch_up", "resume")]
    assert answers == [True, False]
    rig.sync.on_catch_up = None
    rig.commands.put(Command("catch_up", CONN.id, "again"))
    rig.service.cycle()
    rig.sync.on_catch_up = during
    rig.commands.put(Command("catch_up", CONN.id, "later"))
    rig.service.cycle()
    assert answers == [True, False, True]           # the next run gives way again


def test_drift_repair_does_not_give_way(rig):
    seen = []

    def setup(sync):
        def repair():
            rig.service.handle_ipc({"op": "rebuild"})
            seen.append(rig.callbacks.sync_clock.wait(0))
            return {}
        sync.repair_drift = repair
    rig.on_sync = setup
    rig.service.start()
    assert seen == [False]
    assert rig.catch_ups() == []                    # the rebuild comes first
    rig.service.cycle()
    assert ("rebuild", CONN.id) in rig.log


def test_a_re_add_still_reloads_when_playback_holds_the_next_removal(tmp_path):
    r = two(tmp_path)

    def rows(connection_id):
        r.log.append(("remove_rows", connection_id))
        r.mapping.meta_set(LEAVING_KEY, "c2")       # c1 added again meanwhile
        r.state = playing()                         # and playback starts
        return True
    r.rebuild.remove_rows = rows
    r.mapping.meta_set(LEAVING_KEY, "c1,c2")
    r.service.start()
    assert removals(r) == [("remove_rows", "c1")]
    assert Command("connections_changed") in list(r.commands.queue)
    r.mapping.close()


# v0.2: rows of connections that no longer exist (R20: 32-hex ids)

HEX1 = Connection("0123456789abcdef0123456789abcdef", "srv", "http://jf:8096", "Jelly", "u1",
                  "ann", True, "dev")
HEX2 = Connection("fedcba9876543210fedcba9876543210", "srv2", "http://other:8096", "Other",
                  "u2", "bob", True, "dev2")


def hex_rig(tmp_path):
    r = Rig(tmp_path, connections=(HEX1, HEX2))

    def remove_orphans(known):
        r.log.append(("remove_orphans", sorted(known)))
        return Removed(0, True)
    r.rebuild.remove_orphans = remove_orphans
    return r


def test_start_removes_orphans_before_drift_repair(tmp_path):
    r = hex_rig(tmp_path)
    r.service.start()
    orphans = r.log.index(("remove_orphans", sorted([HEX1.id, HEX2.id])))
    drifts = [i for i, e in enumerate(r.log) if e == "repair_drift"]
    assert len(drifts) == 2 and orphans < drifts[0]
    assert r.log[:orphans] == []
    r.mapping.close()


def test_orphans_go_after_a_leaving_connection_and_leaving_ids_count_as_known(tmp_path):
    r = hex_rig(tmp_path)
    r.mapping.meta_set(LEAVING_KEY, HEX2.id)
    r.service.start()
    assert r.log.index(("remove_rows", HEX2.id)) < r.log.index(("remove_orphans", [HEX1.id]))

    (tmp_path / "held").mkdir()
    r2 = hex_rig(tmp_path / "held")
    r2.mapping.meta_set(LEAVING_KEY, HEX2.id)

    def broken(cid):
        raise RuntimeError("db busy")
    r2.rebuild.remove_rows = broken            # still leaving: its rows are no orphans
    r2.service.start()
    assert ("remove_orphans", sorted([HEX1.id, HEX2.id])) in r2.log
    r.mapping.close()
    r2.mapping.close()


def test_orphan_removal_waits_for_playback(tmp_path):
    r = hex_rig(tmp_path)
    r.state = playing()
    r.service.start()
    assert not any(e[0] == "remove_orphans" for e in r.log if isinstance(e, tuple))
    r.state = idle()
    r.service.cycle()
    assert ("remove_orphans", sorted([HEX1.id, HEX2.id])) in r.log
    r.mapping.close()


def test_a_failed_orphan_removal_does_not_stop_the_start(tmp_path):
    r = hex_rig(tmp_path)

    def broken(known):
        raise RuntimeError("db busy")
    r.rebuild.remove_orphans = broken
    r.service.start()
    assert r.log.count("repair_drift") == 2 and r.catch_ups()
    r.mapping.close()


# play state the server did not get (Task 9)


def test_queued_reset_is_sent_on_the_next_sync_start(rig):
    rig.service.start()
    assert [cid for cid, _ in rig.userdata.flushed] == [CONN.id]
    assert rig.userdata.flushed[0][1] <= rig.log.index(("catch_up", "start"))
    # a reconnect's catch-up sends them first too
    rig.userdata.flushed.clear()
    rig.socket_up(False)
    rig.socket_up(True)
    rig.service.cycle()
    # the reconnect's, then the one right before its catch-up
    assert [cid for cid, _ in rig.userdata.flushed] == [CONN.id, CONN.id]
    assert rig.userdata.flushed[-1][1] == rig.log.index(("catch_up", "reconnect"))


def test_a_failed_flush_does_not_stop_the_sync(rig):
    rig.userdata.flush_error = RuntimeError("broken")
    rig.service.start()
    assert ("catch_up", "start") in rig.log


def test_a_rejected_token_in_the_flush_signs_in_again(rig):
    """R23: the flush goes through _guard."""
    rig.userdata.flush_error = AuthRejected("401")
    rig.service.start()
    assert rig.renewed == [CONN.id]


def test_queued_changes_are_flushed_every_kept_retry_while_connected(rig):
    rig.started()
    rig.socket_up()
    rig.service.cycle()
    rig.userdata.flushed.clear()
    rig.clock.advance(KEPT_RETRY - 1)
    rig.service.cycle()
    assert rig.userdata.flushed == []
    rig.clock.advance(1)
    rig.service.cycle()
    assert [cid for cid, _ in rig.userdata.flushed] == [CONN.id]
    # not while the socket is down (the catch-up's own flush aside)
    rig.socket_up(False)
    rig.service.cycle()
    rig.userdata.flushed.clear()
    rig.clock.advance(KEPT_RETRY)
    rig.sync.errors = [ConnectionLost("down")]
    rig.service.cycle()
    assert rig.catch_ups() and len(rig.userdata.flushed) == 1   # the catch-up's


def test_queued_changes_are_flushed_with_sync_off(tmp_path):
    r = Rig(tmp_path, sync_enabled=False)
    r.started()
    r.clock.advance(KEPT_RETRY)
    r.service.cycle()
    assert [cid for cid, _ in r.userdata.flushed] == [CONN.id]
    r.mapping.close()


def test_a_leaving_connection_gets_no_flush(tmp_path):
    r = two(tmp_path)
    r.mapping.meta_set(LEAVING_KEY, C2.id)
    r.state = playing()                             # its removal waits
    r.service.start()
    r.sockets[0].callbacks.on_state(True)
    r.sockets[1].callbacks.on_state(True)
    r.clock.advance(KEPT_RETRY)
    r.service.cycle()
    assert {cid for cid, _ in r.userdata.flushed} == {CONN.id}
    r.mapping.close()


M1, M2 = ItemRef(CONN.id, "m1"), ItemRef(CONN.id, "m2")
STOPPED = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _reset_queued(r, *refs):
    for ref in refs:
        r.mapping.queue_user_data(ref, None, 0, STOPPED + timedelta(seconds=60))


def _kept_first(r, kept=CONN.id, reported=None):
    """Each queue flush comes right after flush_kept and gets the kept reports sent."""
    assert r.userdata.flushed
    for (flushed_cid, at), got in zip(r.userdata.flushed, r.userdata.reported):
        assert flushed_cid == CONN.id
        assert at >= 1 and r.log[at - 1] == ("flush_kept", kept)
        assert got == ({M1: STOPPED} if reported is None else reported)


def _fresh(r):
    r.started()
    r.userdata.flushed.clear()
    r.userdata.reported.clear()


def test_kept_stop_reports_go_before_the_queue_with_sync_on(rig):
    _fresh(rig)
    _reset_queued(rig, M1)
    rig.playback.sent = {M1: STOPPED}
    rig.socket_up()
    rig.service.cycle()                         # the reconnect, then its catch-up
    assert ("catch_up", "reconnect") in rig.log
    _kept_first(rig)                            # the entry waits: so does its report
    rig.userdata.flushed.clear()
    rig.userdata.reported.clear()
    rig.clock.advance(KEPT_RETRY)
    rig.service.cycle()                         # the timer
    _kept_first(rig)


def test_kept_stop_reports_go_before_the_queue_with_sync_off(tmp_path):
    r = Rig(tmp_path, sync_enabled=False)
    _fresh(r)
    _reset_queued(r, M1)
    r.playback.sent = {M1: STOPPED}
    r.clock.advance(KEPT_RETRY)
    r.service.cycle()
    _kept_first(r, kept=None)                   # every connection's kept reports
    assert r.log.count(("flush_kept", None)) == 1
    r.mapping.close()


def test_a_reported_ref_is_kept_until_its_queue_entry_is_gone(rig):
    _fresh(rig)
    _reset_queued(rig, M1)
    other = ItemRef("c9", "x")
    # M2 has no queued entry: nothing to match it to
    rig.playback.sent = {M1: STOPPED, M2: STOPPED, other: STOPPED}
    rig.userdata.flush_error = ConnectionLost("down")      # the flush is cut short
    rig.socket_up()
    rig.service.cycle()
    assert rig.userdata.reported[0] == {M1: STOPPED}
    assert rig.playback.sent == {other: STOPPED}           # another connection's: not taken
    rig.userdata.flush_error = None
    rig.clock.advance(KEPT_RETRY)
    rig.service.cycle()
    assert rig.userdata.reported[-1] == {M1: STOPPED}      # the next flush still has it
    rig.mapping.drop_queued_user_data(M1)                  # sent
    rig.clock.advance(KEPT_RETRY)
    rig.service.cycle()
    assert rig.userdata.reported[-1] == {}


def test_a_later_kept_stop_of_the_same_item_wins(rig):
    _fresh(rig)
    _reset_queued(rig, M1)
    rig.playback.sent = {M1: STOPPED}
    rig.userdata.flush_error = ConnectionLost("down")
    rig.socket_up()
    rig.service.cycle()
    later = STOPPED + timedelta(seconds=120)
    rig.playback.sent = {M1: later}
    rig.userdata.flush_error = None
    rig.clock.advance(KEPT_RETRY)
    rig.service.cycle()
    assert rig.userdata.reported[-1] == {M1: later}


# artwork rewrite (Task 10)


class FakeArt:
    def __init__(self):
        self.pending, self.steps = True, 0

    def due(self):
        return self.pending

    def step(self):
        self.steps += 1
        self.pending = self.steps < 3
        return not self.pending


def test_artwork_steps_once_per_cycle_while_due(rig):
    art = rig.service._artwork = FakeArt()
    rig.service.start()
    seen = []
    for _ in range(5):
        rig.service.cycle()
        seen.append(art.steps)
    assert seen == [1, 2, 3, 3, 3]


def test_artwork_waits_while_a_video_plays(rig):
    art = rig.service._artwork = FakeArt()
    rig.service.start()
    rig.state = playing()
    rig.service.cycle()
    assert art.steps == 0
    rig.state = idle()
    rig.service.cycle()
    assert art.steps == 1


def test_a_failing_artwork_step_backs_off_and_logs_once(rig, caplog):
    art = rig.service._artwork = FakeArt()
    calls = []

    def failing():
        calls.append(1)
        raise RuntimeError("busy")

    art.step = failing
    rig.service.start()
    logger = log.get("service")         # does not propagate: hook the capture in
    logger.addHandler(caplog.handler)
    try:
        for _ in range(4):
            rig.service.cycle()
    finally:
        logger.removeHandler(caplog.handler)
    assert len(calls) == 1 and caplog.text.count("busy") == 1
    rig.clock.advance(120)
    rig.service.cycle()
    assert len(calls) == 2


def test_retry_answers_at_once_and_runs_for_each_synced_connection(tmp_path):
    r = two(tmp_path).started()
    r.syncs[0].retry_result, r.syncs[1].retry_result = (2, 1), (1, 0)
    assert r.service.handle_ipc({"op": "retry_failed"}) == {"ok": True}
    assert "retry_failed" not in r.log                  # the loop does the work
    r.service.cycle()
    assert r.log.count("retry_failed") == 2
    assert r.notified == [str(strings.RETRY_DONE)]      # one notice, summed
    r.log.clear()
    r.service.cycle()
    assert "retry_failed" not in r.log                  # once per request
    r.mapping.close()


def test_retry_with_sync_off_answers_sync_off(tmp_path):
    r = Rig(tmp_path, sync_enabled=False)
    assert r.service.handle_ipc({"op": "retry_failed"}) == {"ok": False, "error": "sync off"}
    assert r.commands.empty()
    r.mapping.close()


def test_retry_waits_for_playback_and_reports_the_result(rig):
    rig.started()
    rig.sync.retry_result = (3, 2)
    rig.state = playing()
    rig.service.handle_ipc({"op": "retry_failed"})
    rig.service.cycle()
    assert "retry_failed" not in rig.log and rig.notified == []
    rig.state = idle()
    rig.service.cycle()
    assert rig.log.count("retry_failed") == 1
    assert rig.notified == [str(strings.RETRY_DONE)]


def test_retry_formats_the_counts(tmp_path):
    r = Rig(tmp_path)
    r.service._text = lambda sid: "{ok} done, {left} left"
    r.started()
    r.sync.retry_result = (3, 2)
    r.service.handle_ipc({"op": "retry_failed"})
    r.service.cycle()
    assert r.notified == ["3 done, 2 left"]
    r.mapping.close()


def test_a_lost_server_does_not_lose_the_other_connections_retry(tmp_path):
    r = two(tmp_path).started()
    r.syncs[0].retry_error = ConnectionLost("gone")
    r.syncs[1].retry_result = (1, 0)
    r.service.handle_ipc({"op": "retry_failed"})
    r.service.cycle()
    assert r.log.count("retry_failed") == 2
    assert str(strings.SERVER_UNREACHABLE) in r.notified
    r.mapping.close()


def test_retry_with_nothing_to_retry_says_so(rig):
    rig.started()
    rig.service.handle_ipc({"op": "retry_failed"})
    rig.service.cycle()
    assert rig.notified == [str(strings.RETRY_NONE)]        # (0, 0) from the sync


def test_retry_with_no_synced_connection_says_so(tmp_path):
    r = Rig(tmp_path).started()
    r.service._rts[CONN.id].parts = Parts(r.servers_made[0], None, r.sockets[0])
    r.service.handle_ipc({"op": "retry_failed"})
    r.service.cycle()
    assert r.notified == [str(strings.RETRY_NONE)]
    r.mapping.close()


def test_retry_where_every_run_failed_gives_no_count(rig):
    rig.started()
    rig.sync.retry_error = ConnectionLost("gone")
    rig.service.handle_ipc({"op": "retry_failed"})
    rig.service.cycle()
    assert rig.notified == [str(strings.SERVER_UNREACHABLE)]


# item_deleted (the context menu deleted on the server)


def test_a_deleted_item_leaves_kodi_with_the_next_flush(rig):
    from jellybear.domain.events import ChangeKind
    rig.started()
    msg = {"op": "item_deleted", "connection_id": "c1", "item_ids": ["s1", "e1"]}
    assert rig.service.handle_ipc(msg) == {"ok": True}
    rig.service.cycle()
    pending = rig.service._rts["c1"].buffer._pending
    assert {r.item_id: c.kind for r, c in pending.items()} == {
        "s1": ChangeKind.REMOVED, "e1": ChangeKind.REMOVED}


def test_item_deleted_needs_ids_and_does_nothing_without_sync(tmp_path, rig):
    rig.started()
    assert rig.service.handle_ipc({"op": "item_deleted", "connection_id": "c1",
                                   "item_ids": [""]})["ok"] is False
    assert rig.service.handle_ipc({"op": "item_deleted", "connection_id": "c1"})["ok"] is False
    assert rig.commands.empty()
    (tmp_path / "off").mkdir()
    r = Rig(tmp_path / "off", sync_enabled=False)
    assert r.service.handle_ipc({"op": "item_deleted", "connection_id": "c1",
                                 "item_ids": ["m1"]}) == {"ok": True}
    assert r.commands.empty()
    r.mapping.close()


# refresh_item (the context menu)


def refresh_msg(item="m1", cid="c1"):
    return {"op": "refresh_item", "connection_id": cid, "item_id": item}


def test_refresh_item_answers_at_once_and_the_loop_rewrites(rig):
    rig.started()
    assert rig.service.handle_ipc(refresh_msg()) == {"ok": True}
    assert rig.sync.refreshed == []                    # the loop does the work
    rig.service.cycle()
    assert rig.sync.refreshed == [ItemRef("c1", "m1")]
    rig.service.cycle()
    assert len(rig.sync.refreshed) == 1                # once per request


def test_refresh_item_with_sync_off_answers_sync_off(tmp_path):
    r = Rig(tmp_path, sync_enabled=False)
    assert r.service.handle_ipc(refresh_msg()) == {"ok": False, "error": "sync off"}
    assert r.commands.empty()
    r.mapping.close()


def test_refresh_item_needs_ids(rig):
    rig.started()
    assert rig.service.handle_ipc({"op": "refresh_item"})["ok"] is False
    assert rig.service.handle_ipc(refresh_msg(item=""))["ok"] is False
    assert rig.commands.empty()


def test_refresh_waits_for_playback(rig):
    rig.started()
    rig.state = playing()
    rig.service.handle_ipc(refresh_msg())
    rig.service.cycle()
    assert rig.sync.refreshed == []
    rig.state = idle()
    rig.service.cycle()
    assert rig.sync.refreshed == [ItemRef("c1", "m1")]


def test_refresh_goes_to_the_items_connection_and_skips_a_leaving_one(tmp_path):
    r = two(tmp_path).started()
    r.service.handle_ipc(refresh_msg("a", "c2"))
    r.service.handle_ipc(refresh_msg("b", "c1"))
    r.service.cycle()
    assert r.syncs[0].refreshed == [ItemRef("c1", "b")]
    assert r.syncs[1].refreshed == [ItemRef("c2", "a")]
    r.service.handle_ipc(refresh_msg("z", "c2"))
    r.service.handle_ipc(refresh_msg("y", "nope"))
    r.service._rts["c2"].leaving = True
    r.service.cycle()
    assert len(r.syncs[1].refreshed) == 1
    r.mapping.close()


def test_a_lost_server_does_not_stop_the_other_refreshes(tmp_path):
    r = two(tmp_path).started()
    r.syncs[0].refresh_error = ConnectionLost("gone")
    r.service.handle_ipc(refresh_msg("a", "c1"))
    r.service.handle_ipc(refresh_msg("b", "c2"))
    r.service.cycle()
    assert r.syncs[1].refreshed == [ItemRef("c2", "b")]
    r.mapping.close()


def test_refresh_interrupts_a_running_catch_up_and_runs_after_it(rig):
    rig.started()
    seen = []

    def during():
        rig.commands.put(Command("refresh", CONN.id, "m1"))
        seen.append(rig.callbacks.sync_clock.wait(0))   # True: it gives way
        seen.append(list(rig.sync.refreshed))
    rig.sync.on_catch_up = once(during)
    rig.commands.put(Command("catch_up", CONN.id, "asked"))
    rig.service.cycle()
    assert seen == [True, []]
    rig.service.cycle()
    assert rig.sync.refreshed == [ItemRef("c1", "m1")]



def test_the_fallback_logout_waits_as_briefly_as_the_dialogs(rig):
    from jellybear.app.connection_service import LOGOUT_TIMEOUT
    rig.mapping.meta_set(LEAVING_KEY, CONN.id)
    rig.service.start()
    assert ("logout", CONN.id) in rig.log
    assert rig.servers_made[0].logout_timeouts == [LOGOUT_TIMEOUT]


# one library's failure never stops the others (I3)

MORE = Library("lib-m2", "More movies", "movies")


def test_a_failed_first_sync_leaves_the_next_first_sync_and_the_catch_up(tmp_path):
    r = Rig(tmp_path, libraries=(MOVIES, SHOWS, MORE), watermarks=(MORE,))
    r.on_sync = lambda sync: setattr(sync, "first_errors", [RuntimeError("HTTP 500")])
    r.service.start()
    assert [e for e in r.log if e[0] in ("first_sync", "catch_up")] == [
        ("first_sync", MOVIES.id), ("first_sync", SHOWS.id), ("catch_up", "start")]
    assert r.notified == []
    r.mapping.close()


def test_a_first_sync_cut_by_an_outage_still_stops_the_run(tmp_path):
    r = Rig(tmp_path, libraries=(MOVIES, SHOWS, MORE), watermarks=(MORE,))
    r.on_sync = lambda sync: setattr(sync, "first_errors", [ConnectionLost("gone")])
    r.service.start()
    assert [e for e in r.log if e[0] in ("first_sync", "catch_up")] == [
        ("first_sync", MOVIES.id)]
    r.mapping.close()


def _runs(r):
    return [e for e in r.log if isinstance(e, tuple) and e[0] in ("first_sync", "catch_up")]


def _cycle_for(r, seconds):
    for _ in range(int(seconds)):
        r.clock.advance(1)
        r.service.cycle()


def test_a_failing_catch_up_is_retried_after_1_2_5_15_minutes_then_every_15(rig):
    rig.started()
    rig.socket_up()
    rig.service.cycle()
    rig.sync.errors = [RuntimeError("HTTP 500")] * 6
    rig.commands.put(Command("catch_up", CONN.id, "test"))
    rig.service.cycle()
    rig.log.clear()
    times = []
    for _ in range(60 * 60):
        rig.clock.advance(1)
        rig.service.cycle()
        if rig.catch_ups():
            times.append(rig.clock.monotonic())
            rig.log.clear()
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert gaps[:4] == [120.0, 300.0, 900.0, 900.0]


def test_a_success_resets_the_retry_interval(rig):
    rig.started()
    rig.socket_up()
    rig.service.cycle()
    rig.sync.errors = [RuntimeError("HTTP 500"), RuntimeError("HTTP 500"), None,
                       RuntimeError("HTTP 500")]
    rig.commands.put(Command("catch_up", CONN.id, "test"))
    rig.service.cycle()                             # fails: 1 min
    _cycle_for(rig, FAILED_RETRY[0])                # fails: 2 min
    _cycle_for(rig, FAILED_RETRY[1])                # works
    rig.log.clear()
    rig.commands.put(Command("catch_up", CONN.id, "test"))
    rig.service.cycle()                             # fails again: 1 min, not 5
    rig.log.clear()
    _cycle_for(rig, FAILED_RETRY[0])
    assert rig.catch_ups() == [("catch_up", "retry")]


def test_a_catch_up_with_one_failed_library_is_retried_on_the_same_schedule(rig):
    rig.started()
    rig.socket_up()
    rig.service.cycle()

    def one_library_failed():
        rig.sync.catch_up_failed = True
        rig.sync.catch_up_pending = True
    rig.sync.on_catch_up = one_library_failed
    rig.commands.put(Command("catch_up", CONN.id, "test"))
    rig.service.cycle()
    rig.log.clear()
    _cycle_for(rig, FAILED_RETRY[0] - 1)
    assert rig.catch_ups() == []
    _cycle_for(rig, 1)
    assert rig.catch_ups() == [("catch_up", "retry")]


def test_a_failed_first_sync_with_the_socket_up_is_retried_on_the_schedule(tmp_path):
    r = Rig(tmp_path, watermarks=(SHOWS,))
    r.on_sync = lambda sync: setattr(sync, "first_errors", [RuntimeError("HTTP 500")] * 2)
    r.service.start()
    r.socket_up()
    r.service.cycle()                               # the reconnect's run fails too
    assert r.log.count(("first_sync", MOVIES.id)) == 2
    r.log.clear()
    r.state = idle(idle_seconds=0)                  # not idle: no idle catch-up
    _cycle_for(r, FAILED_RETRY[1] - 1)              # the second failure in a row
    assert ("first_sync", MOVIES.id) not in r.log
    _cycle_for(r, 1)
    assert ("first_sync", MOVIES.id) in r.log
    r.mapping.close()


def test_a_server_error_after_an_outage_leaves_the_other_libraries_going(tmp_path):
    """The outage notice of an earlier run is no reason to end this one."""
    r = Rig(tmp_path, libraries=(MOVIES, SHOWS, MORE), watermarks=(MORE,))
    r.on_sync = lambda sync: setattr(sync, "first_errors", [ConnectionLost("gone"),
                                                            RuntimeError("HTTP 500")])
    r.service.start()
    r.log.clear()
    _cycle_for(r, DOWN_CATCH_UP)                    # the socket-down retry
    assert _runs(r) == [("first_sync", MOVIES.id), ("first_sync", SHOWS.id),
                        ("catch_up", "socket down")]
    r.mapping.close()


def test_the_backoff_counts_from_the_end_of_a_failed_run(tmp_path):
    r = Rig(tmp_path, watermarks=())                # no catch-up to stamp the time

    def setup(sync):
        sync.first_errors = [RuntimeError("HTTP 500")] * 6
        sync.on_first_sync = lambda: r.clock.advance(300)     # a long first sync
    r.on_sync = setup
    r.service.start()
    r.socket_up()
    r.service.cycle()                               # the second failure: 2 min
    r.log.clear()
    _cycle_for(r, FAILED_RETRY[1] - 1)
    assert _runs(r) == []
    _cycle_for(r, 1)
    assert ("first_sync", MOVIES.id) in r.log
    r.mapping.close()


# v0.2.1: removals in short transactions stop between chunks (I4)

def stop_for_playback(rig, *stops):
    rig.rebuild.stops = list(stops)
    rig.rebuild.on_stop = lambda: setattr(rig, "state", playing())


def test_a_rebuild_stopped_between_chunks_goes_on_and_syncs_only_once_done(rig):
    rig.started()
    stop_for_playback(rig, True)
    rig.service.handle_ipc({"op": "rebuild"})
    rig.service.cycle()
    assert rig.log.count(("rebuild", CONN.id)) == 1
    assert not [e for e in rig.log if isinstance(e, tuple) and e[0] == "first_sync"]
    assert rig.mapping.meta_get(REBUILD_KEY) == CONN.id
    rig.state = idle()
    rig.service.cycle()
    assert rig.log.count(("rebuild", CONN.id)) == 2
    assert ("first_sync", MOVIES.id) in rig.log
    assert not rig.mapping.meta_get(REBUILD_KEY)


def test_a_rebuild_left_unfinished_goes_on_after_a_restart(tmp_path):
    """Kodi quit between two chunks: the next start finishes the rebuild."""
    r = two(tmp_path)
    r.mapping.meta_set(REBUILD_KEY, C2.id)
    r.service.start()
    r.service.cycle()
    assert ("rebuild", C2.id) in r.log and ("rebuild", CONN.id) not in r.log
    assert not r.mapping.meta_get(REBUILD_KEY)
    r.mapping.close()


def _c2_syncs(r):
    return [c for c in r.syncs[1].calls if isinstance(c, tuple)]


def test_a_pending_rebuild_is_due_work_and_replaces_the_start_sync(tmp_path):
    """A restart mid-rebuild must not run a full sync that the rebuild removes again."""
    r = two(tmp_path)
    r.mapping.meta_set(REBUILD_KEY, C2.id)
    r.service.start()
    assert _c2_syncs(r) == [] and ("rebuild", C2.id) not in r.log   # queued, not run in start
    assert ("catch_up", "start") in r.syncs[0].calls                 # the other one starts as usual
    r.service.cycle()
    assert _c2_syncs(r) == [("first_sync", MOVIES.id), ("first_sync", SHOWS.id)]   # once
    assert r.log.index(("rebuild", C2.id)) < r.log.index(("first_sync", MOVIES.id))
    assert ("rebuild", CONN.id) not in r.log
    assert not r.mapping.meta_get(REBUILD_KEY)
    r.mapping.close()


def test_a_pending_rebuild_held_by_playback_runs_later_with_one_fresh_sync(tmp_path):
    r = two(tmp_path)
    r.mapping.meta_set(REBUILD_KEY, C2.id)
    r.state = playing()
    r.service.start()
    r.service.cycle()
    assert ("rebuild", C2.id) not in r.log and _c2_syncs(r) == []
    assert r.mapping.meta_get(REBUILD_KEY) == C2.id
    r.state = idle()
    r.service.cycle()
    assert r.log.count(("rebuild", C2.id)) == 1
    assert _c2_syncs(r) == [("first_sync", MOVIES.id), ("first_sync", SHOWS.id)]
    assert not r.mapping.meta_get(REBUILD_KEY)
    r.mapping.close()


def test_a_rebuild_of_two_connections_keeps_only_the_one_not_done(tmp_path):
    r = two(tmp_path).started()
    stop_for_playback(r, False, True)
    r.service.handle_ipc({"op": "rebuild"})
    r.service.cycle()
    assert r.mapping.meta_get(REBUILD_KEY) == C2.id
    r.state = idle()
    r.service.cycle()
    assert r.log.count(("rebuild", CONN.id)) == 1 and r.log.count(("rebuild", C2.id)) == 2
    assert not r.mapping.meta_get(REBUILD_KEY)
    r.mapping.close()


def test_a_removal_stopped_between_chunks_keeps_the_connection_leaving(rig):
    rig.mapping.save_connection(NEW)
    rig.mapping.meta_set(LEAVING_KEY, CONN.id)
    stop_for_playback(rig, True)
    rig.service.start()
    assert removals(rig) == [("remove_rows", CONN.id)]
    assert rig.mapping.meta_get(LEAVING_KEY) == CONN.id
    assert CONN.id in [c.id for c in rig.mapping.connections()]
    assert ("logout", CONN.id) not in rig.log
    rig.state = idle()
    rig.service.cycle()
    assert removals(rig) == [("remove_rows", CONN.id)] * 2
    assert [c.id for c in rig.mapping.connections()] == [NEW.id]
    assert not rig.mapping.meta_get(LEAVING_KEY)


def test_a_library_off_stopped_between_chunks_goes_on(rig):
    _map_movie(rig.mapping)
    rig.started()
    stop_for_playback(rig, True)
    rig.mapping.set_choice(LibraryChoice("srv", MOVIES.id, CONN.id, Mode.OFF))
    rig.service.handle_ipc({"op": "connections_changed"})
    rig.service.cycle()
    assert rig.log.count(("rebuild", CONN.id, MOVIES.id)) == 1
    rig.state = idle()
    rig.service.cycle()
    assert rig.log.count(("rebuild", CONN.id, MOVIES.id)) == 2


def test_an_orphan_removal_stopped_between_chunks_goes_on(rig):
    stop_for_playback(rig, True)
    rig.service.start()
    assert len(rig.rebuild.orphans) == 1
    rig.state = idle()
    rig.service.cycle()
    assert len(rig.rebuild.orphans) == 2
    rig.service.cycle()
    assert len(rig.rebuild.orphans) == 2


# v0.2.1 fix round 1: a removal stopped part-way leaves no watermark (controller ruling)

def real_rebuild(stops):
    """RebuildService over a fake Kodi store, chunks of one; ``stops``: go_on answers."""
    from fakes import FakeLibraryStore
    from jellybear.app.rebuild_service import RebuildService
    from jellybear.domain.model import KodiRef, UserData

    def make(rig):
        store = FakeLibraryStore()
        for n, item_id in enumerate(("m1", "m2", "m3"), 1):
            kref = KodiRef("movie", n, n, 1)
            store.rows[item_id] = {"kref": kref, "cid": CONN.id}
            rig.mapping.put_item(ItemRef(CONN.id, item_id), MOVIES.id, kref, "e1",
                                 UserData(False, 0, 0.0, None, False), kodi_db="video")
        answers = list(stops)

        def go_on():
            if answers and not answers.pop(0):
                rig.state = playing()           # the stop: playback started
                return False
            return True
        service = RebuildService(store, rig.mapping, FakeSecrets(), FakeSignal(rig.log),
                                 go_on=go_on, chunk=1)
        service.store = store
        return service
    return make


class FakeSecrets:
    def ids(self):
        return []

    def forget(self, cid):
        pass


def first_syncs(rig):
    return [e for e in rig.log if isinstance(e, tuple) and e[0] == "first_sync"]


def test_a_connection_added_again_after_a_stopped_removal_syncs_from_scratch(tmp_path):
    r = Rig(tmp_path, rebuild=real_rebuild([True, False]))
    r.mapping.meta_set(LEAVING_KEY, CONN.id)
    r.service.start()
    assert len(r.mapping.items_of(CONN.id)) == 2            # stopped after one chunk
    assert r.mapping.meta_get(LEAVING_KEY) == CONN.id
    r.state = idle()
    r.mapping.meta_set(LEAVING_KEY, "")                     # the user adds it again (R17)
    r.service.handle_ipc({"op": "connections_changed"})
    r.service.cycle()
    assert ("first_sync", MOVIES.id) in first_syncs(r)      # R13: no watermark
    r.mapping.close()


def test_a_library_back_on_after_a_stopped_removal_syncs_from_scratch(tmp_path):
    r = Rig(tmp_path, rebuild=real_rebuild([True, False]))
    r.started()
    r.mapping.set_choice(LibraryChoice("srv", MOVIES.id, CONN.id, Mode.OFF))
    r.service.handle_ipc({"op": "connections_changed"})
    r.service.cycle()
    assert len(r.mapping.items_of(CONN.id)) == 2            # one chunk, then stopped
    r.state = idle()
    r.mapping.set_choice(LibraryChoice("srv", MOVIES.id, CONN.id, Mode.SYNC))
    r.log.clear()
    r.service.handle_ipc({"op": "connections_changed"})
    r.service.cycle()
    assert ("first_sync", MOVIES.id) in first_syncs(r)      # R13: no watermark
    r.mapping.close()


def test_a_failed_rebuild_is_tried_again_on_the_removal_timer(rig):
    rig.started()
    calls = []

    def once_broken(connection_id, library_id=None):
        calls.append(connection_id)
        if len(calls) == 1:
            raise RuntimeError("db locked")
        return Removed(1, True)
    rig.rebuild.rebuild = once_broken
    rig.service.handle_ipc({"op": "rebuild"})
    rig.service.cycle()
    assert calls == [CONN.id] and rig.mapping.meta_get(REBUILD_KEY) == CONN.id
    rig.clock.advance(REMOVAL_RETRY - 1)
    rig.service.cycle()
    assert calls == [CONN.id]
    rig.clock.advance(1)
    rig.service.cycle()
    assert calls == [CONN.id, CONN.id]
    assert not rig.mapping.meta_get(REBUILD_KEY)
    assert ("first_sync", MOVIES.id) in rig.log


# a busy Kodi database (M1): no outage; once one step met the lock, the store work waits
# BUSY_PAUSE, then goes on where it stopped


def busy():
    return StoreBusy("Kodi video DB stays locked")


def test_a_busy_kodi_database_is_no_outage_and_the_catch_up_comes_after_a_pause(rig):
    rig.started()
    rig.socket_up()
    rig.service.cycle()
    rig.sync.errors = [busy()]
    rig.commands.put(Command("catch_up", CONN.id, "test"))
    rig.service.cycle()
    assert rig.catch_ups()[-1] == ("catch_up", "test")
    assert rig.notified == []
    rig.log.clear()
    rig.clock.advance(BUSY_PAUSE - 1)
    rig.service.cycle()                 # no fetch from Jellyfin that meets the lock again
    assert rig.catch_ups() == []
    rig.clock.advance(1)
    rig.service.cycle()                 # not after FAILED_RETRY: after the busy pause
    assert rig.catch_ups() == [("catch_up", "busy")]
    rig.log.clear()
    rig.clock.advance(FAILED_RETRY[0])
    rig.service.cycle()
    assert rig.catch_ups() == []        # the run went through: nothing failed
    assert rig.notified == []


def test_a_busy_kodi_database_keeps_the_live_buffer_going(rig):
    rig.started()
    rig.socket_up()
    rig.service.cycle()
    rig.sync.errors = [busy()]
    rig.commands.put(Command("catch_up", CONN.id, "test"))
    rig.service.cycle()
    rig.callbacks.on_change(Change(ItemRef(CONN.id, "m1"), ChangeKind.UPDATED))
    rig.clock.advance(30)
    rig.service.cycle()
    assert ("apply", ["m1"]) in rig.log


def test_changes_a_busy_kodi_database_refused_are_applied_after_the_pause(rig):
    rig.started()
    rig.socket_up()
    rig.service.cycle()
    rig.sync.apply_errors = [busy()]
    rig.callbacks.on_change(Change(ItemRef(CONN.id, "m1"), ChangeKind.UPDATED))
    rig.clock.advance(30)
    rig.service.cycle()
    assert ("apply", ["m1"]) in rig.log and rig.notified == []
    rig.log.clear()
    rig.clock.advance(BUSY_PAUSE)
    rig.service.cycle()
    assert ("apply", ["m1"]) in rig.log
    assert rig.notified == []


def test_a_busy_kodi_database_leaves_the_other_buffers_for_after_the_pause(tmp_path):
    r = two(tmp_path).started()
    r.syncs[0].apply_errors = [busy()]
    r.service._rts[CONN.id].buffer.add(Change(ItemRef(CONN.id, "a"), ChangeKind.UPDATED))
    r.service._rts[C2.id].buffer.add(Change(ItemRef(C2.id, "b"), ChangeKind.UPDATED))
    r.clock.advance(30)
    r.service.cycle()
    applies = [e for e in r.log if isinstance(e, tuple) and e[0] == "apply"]
    assert applies == [("apply", ["a"])]           # the second buffer did not wait too
    r.log.clear()
    r.clock.advance(BUSY_PAUSE)
    r.service.cycle()
    applies = [e for e in r.log if isinstance(e, tuple) and e[0] == "apply"]
    assert sorted(applies) == [("apply", ["a"]), ("apply", ["b"])]
    r.mapping.close()


def test_a_busy_kodi_database_stops_a_first_sync_run_and_resumes_it(tmp_path):
    r = Rig(tmp_path, watermarks=())
    r.on_sync = lambda sync: setattr(sync, "first_errors", [busy()])
    r.service.start()
    assert first_syncs(r) == [("first_sync", MOVIES.id)]   # the others wait for the lock
    assert r.notified == []
    r.log.clear()
    r.service.cycle()
    assert first_syncs(r) == []
    r.clock.advance(BUSY_PAUSE)
    r.service.cycle()
    assert first_syncs(r) == [("first_sync", MOVIES.id), ("first_sync", SHOWS.id)]
    assert r.notified == []
    r.mapping.close()


def test_a_busy_kodi_database_leaves_the_rebuild_due_for_after_the_pause(rig):
    rig.started()
    calls = []

    def once_busy(connection_id, library_id=None):
        calls.append(connection_id)
        if len(calls) == 1:
            raise busy()
        return Removed(1, True)
    rig.rebuild.rebuild = once_busy
    rig.service.handle_ipc({"op": "rebuild"})
    rig.service.cycle()
    assert calls == [CONN.id] and rig.mapping.meta_get(REBUILD_KEY) == CONN.id
    rig.service.cycle()
    assert calls == [CONN.id]
    rig.clock.advance(BUSY_PAUSE)       # not after REMOVAL_RETRY
    rig.service.cycle()
    assert calls == [CONN.id, CONN.id]
    assert not rig.mapping.meta_get(REBUILD_KEY)
    assert rig.notified == []


def test_a_busy_kodi_database_leaves_a_removal_due_for_after_the_pause(rig):
    calls = []

    def once_busy(connection_id):
        calls.append(connection_id)
        if len(calls) == 1:
            raise busy()
        return True
    rig.rebuild.remove_rows = once_busy
    rig.mapping.save_connection(NEW)
    rig.mapping.meta_set(LEAVING_KEY, CONN.id)
    rig.service.start()
    assert calls == [CONN.id]
    assert rig.rebuild.orphans == []    # the orphans wait too
    rig.clock.advance(BUSY_PAUSE)
    rig.service.cycle()
    assert calls == [CONN.id, CONN.id]
    assert len(rig.rebuild.orphans) == 1
    assert [c.id for c in rig.mapping.connections()] == [NEW.id]
    assert rig.notified == []


def test_a_busy_kodi_database_leaves_orphans_due_for_after_the_pause(rig):
    calls = []

    def once_busy(known):
        calls.append(set(known))
        if len(calls) == 1:
            raise busy()
        return Removed(0, True)
    rig.rebuild.remove_orphans = once_busy
    rig.service.start()
    assert len(calls) == 1
    assert "repair_drift" not in rig.log            # it waits for the pause as well
    rig.clock.advance(BUSY_PAUSE)
    rig.service.cycle()
    assert len(calls) == 2
    assert rig.log.count("repair_drift") == 1
    rig.service.cycle()
    assert len(calls) == 2


def test_a_busy_kodi_database_stops_the_due_work_at_the_first_wait(rig):
    """One wait on the lock per pause: the jobs after it are not tried in that cycle."""
    from jellybear.adapters.kodi.monitor import Notification
    rig.started()
    rig.sync.retry_error = busy()
    rig.sync.drift_errors = [busy()]
    rig.commands.put(Notification("xbmc", "VideoLibrary.OnCleanFinished", "null"))
    rig.service.handle_ipc({"op": "retry_failed"})
    rig.service.handle_ipc(refresh_msg("m1"))
    rig.service.handle_ipc(refresh_msg("m2"))
    rig.service.cycle()
    assert rig.log.count("retry_failed") == 1       # retry runs first and meets the lock
    assert rig.sync.refreshed == [] and "repair_drift" not in rig.log
    assert rig.notified == []
    rig.sync.retry_error = None
    rig.sync.retry_result = (1, 0)
    rig.clock.advance(BUSY_PAUSE - 1)
    rig.service.cycle()
    assert rig.log.count("retry_failed") == 1
    rig.clock.advance(1)
    rig.service.cycle()                 # retry and both refreshes; drift meets the lock
    assert rig.log.count("retry_failed") == 2
    assert sorted(r.item_id for r in rig.sync.refreshed) == ["m1", "m2"]
    assert rig.log.count("repair_drift") == 1
    assert rig.notified == [str(strings.RETRY_DONE)]
    rig.clock.advance(BUSY_PAUSE)
    rig.service.cycle()
    assert rig.log.count("repair_drift") == 2
    rig.clock.advance(BUSY_PAUSE)
    rig.service.cycle()
    assert rig.log.count("retry_failed") == 2 and rig.log.count("repair_drift") == 2
    assert len(rig.sync.refreshed) == 2


def test_refreshes_after_a_busy_one_are_kept_for_after_the_pause(rig):
    rig.started()
    rig.sync.refresh_error = busy()
    rig.service.handle_ipc(refresh_msg("m1"))
    rig.service.handle_ipc(refresh_msg("m2"))
    rig.service.cycle()
    assert len(rig.sync.refreshed) == 1             # the second did not wait on the lock
    rig.sync.refresh_error = None
    rig.clock.advance(BUSY_PAUSE)
    rig.service.cycle()
    assert len(rig.sync.refreshed) == 3
    assert {r.item_id for r in rig.sync.refreshed[1:]} == {"m1", "m2"}


def test_a_retry_cut_by_a_busy_database_goes_on_and_tells_once(tmp_path):
    r = two(tmp_path)
    r.service._text = lambda sid: "{ok} done, {left} left"
    r.started()
    r.syncs[0].retry_result = (1, 0)
    r.syncs[1].retry_error = busy()
    r.service.handle_ipc({"op": "retry_failed"})
    r.service.cycle()
    assert r.notified == []
    r.syncs[1].retry_error = None
    r.syncs[1].retry_result = (2, 1)
    r.clock.advance(BUSY_PAUSE)
    r.service.cycle()
    assert r.syncs[0].calls.count("retry_failed") == 1     # done before the lock: not again
    assert r.syncs[1].calls.count("retry_failed") == 2
    assert r.notified == ["3 done, 1 left"]
    r.mapping.close()


def _run_once(rig, monkeypatch):
    def cycle():
        rig.clock.abort = True
    monkeypatch.setattr(rig.service, "cycle", cycle)
    rig.service.run()


def test_a_start_that_fails_before_any_connection_still_adds_them(rig, monkeypatch):
    from jellybear.app import service_loop

    def broken(mapping, ids=()):
        raise OSError("disk full")
    monkeypatch.setattr(service_loop, "remember_connections", broken)
    _run_once(rig, monkeypatch)
    assert CONN.id in rig.service._rts
    assert rig.sockets[0].started
    assert rig.service._requests == {CONN.id: "start"}


def test_a_failed_start_requests_no_start_sync_for_a_due_rebuild(tmp_path, monkeypatch):
    r = two(tmp_path)
    r.mapping.meta_set(REBUILD_KEY, CONN.id)

    def broken(rt):
        raise OSError("disk full")
    monkeypatch.setattr(r.service, "_drop_unsynced", broken)
    _run_once(r, monkeypatch)
    assert r.service._requests == {C2.id: "start"}  # the rebuild's own sync replaces it
    assert r.service._rebuild_due
    r.mapping.close()


def test_an_error_in_start_is_logged_and_the_loop_goes_on(rig, monkeypatch):
    """M8 for start: the service does not end; the connections still get their socket and
    a sync."""
    import xbmc

    def broken(rt):
        raise OSError("disk full")
    monkeypatch.setattr(rig.service, "_drop_unsynced", broken)
    cycles = []

    def cycle():
        cycles.append(True)
        rig.clock.abort = True
    monkeypatch.setattr(rig.service, "cycle", cycle)
    rig.service.run()
    assert cycles == [True]
    assert rig.sockets[0].started
    assert ("catch_up", "start") not in rig.log
    assert rig.service._requests == {CONN.id: "start"}
    assert any("start failed" in line and "Traceback" in line and "disk full" in line
               for line, _ in xbmc.LOGGED)


# v0.3: music

MUSIC = Library("lib-a", "Music", "music")


def music_rig(tmp_path, **kw):
    r = Rig(tmp_path, libraries=(MOVIES, MUSIC), watermarks=(), **kw)
    return r


def test_music_clean_sets_drift(rig):
    from jellybear.adapters.kodi.monitor import Notification
    rig.started()
    rig.log.clear()
    rig.commands.put(Notification("xbmc", "AudioLibrary.OnCleanFinished", "null"))
    rig.service.cycle()
    assert rig.log.count("repair_drift") == 1


def test_music_db_unknown_notifies_once(tmp_path):
    r = music_rig(tmp_path)
    r.service = Service(
        commands=r.commands, clock=r.clock, mapping=r.mapping, make_parts=r.make_parts,
        servers=r.servers, renew=r.renew, playback=r.playback, userdata=r.userdata,
        signal=FakeSignal(r.log), state=lambda: r.state, notify=r.notified.append,
        text=str, rebuild=r.rebuild, ipc=r.ipc, resolve=r.resolve,
        synced_types=("movies", "tvshows", "musicvideos"), music_off_notice=True)
    r.service.start()
    r.service.cycle()
    r.service.cycle()
    assert r.notified == [str(strings.KODI_UNKNOWN)]
    # the music library waits, the movies sync
    assert ("first_sync", MOVIES.id) in r.log
    assert ("first_sync", MUSIC.id) not in r.log
    r.mapping.close()


def test_music_synced_by_default(tmp_path):
    r = music_rig(tmp_path)
    r.service.start()
    assert ("first_sync", MUSIC.id) in r.log
    assert r.notified == []
    r.mapping.close()


def test_no_music_notice_while_sync_is_off(tmp_path):
    r = music_rig(tmp_path, sync_enabled=False)
    r.service._music_off_notice = True
    r.service.start()
    assert r.notified == [str(strings.KODI_UNKNOWN)]   # the one of sync off
    r.mapping.close()


def test_servers_tell_a_rejected_login_and_a_dropped_connection():
    from jellybear.app.service_loop import Servers
    servers, seen = Servers(), []
    servers.watch_auth(lambda cid, server: seen.append(("auth", cid, server)))
    servers.watch_drop(lambda cid: seen.append(("drop", cid)))
    servers.auth_rejected("c1", "srv")
    servers.drop("c1")
    servers.drop("c1")          # twice: nothing breaks, the watcher hears it again
    assert seen == [("auth", "c1", "srv"), ("drop", "c1"), ("drop", "c1")]


# v0.3 I5: rows of a former install removed on request (root entry, IPC op)

FORMER = "11111111111111111111111111111111"


class NoSecrets:
    def ids(self):
        return []

    def forget(self, cid):
        raise AssertionError("no secrets here")


def strangers_rig(tmp_path, **kw):
    """A real RebuildService over a fake store: HEX1 stored with a movie, FORMER (never
    known) with a movie and a song."""
    from fakes import FakeLibraryStore, FakeSignal as StoreSignal
    from jellybear.app.rebuild_service import RebuildService
    store = FakeLibraryStore()
    for n, (cid, kind) in enumerate(((HEX1.id, "movie"), (FORMER, "movie"), (FORMER, "song"))):
        store.rows["%s%d" % (cid, n)] = {"kref": KodiRef(kind, n + 1, None, None), "cid": cid}

    def make(r):
        r.store = store
        return RebuildService(store, r.mapping, NoSecrets(), StoreSignal())
    return Rig(tmp_path, connections=(HEX1,), rebuild=make, **kw)


def test_rows_of_a_former_install_go_on_request(tmp_path):
    from jellybear.app.rebuild_service import STRANGERS_KEY
    r = strangers_rig(tmp_path).started()
    assert r.mapping.meta_get(STRANGERS_KEY) == FORMER + ":2"       # counted at start
    assert sorted({row["cid"] for row in r.store.rows.values()}) == [HEX1.id, FORMER]

    assert r.service.handle_ipc({"op": "remove_strangers", "ids": [FORMER]}) == {"ok": True}
    assert len(r.store.rows) == 3                   # the worker does it
    r.service.cycle()

    assert [row["cid"] for row in r.store.rows.values()] == [HEX1.id]
    assert FORMER in r.mapping.meta_get(KNOWN_KEY).split(",")
    assert r.mapping.meta_get(STRANGERS_KEY) is None
    r.mapping.close()


def test_rows_of_a_former_install_wait_for_playback(tmp_path):
    from jellybear.app.rebuild_service import STRANGERS_KEY
    r = strangers_rig(tmp_path).started()
    r.state = playing()
    r.service.handle_ipc({"op": "remove_strangers", "ids": [FORMER]})
    r.service.cycle()
    assert len(r.store.rows) == 3
    assert r.mapping.meta_get(STRANGERS_KEY) is None   # the root entry goes at once
    r.state = idle(seconds_since_stop=5.0)
    r.service.cycle()
    assert len(r.store.rows) == 1
    r.mapping.close()


@pytest.mark.parametrize("msg", [
    {"op": "remove_strangers"}, {"op": "remove_strangers", "ids": []},
    {"op": "remove_strangers", "ids": FORMER}, {"op": "remove_strangers", "ids": [1]},
    {"op": "remove_strangers", "ids": ["c1"]}, {"op": "remove_strangers", "ids": [HEX2.id.upper()]}])
def test_remove_strangers_refuses_bad_ids(rig, msg):
    rig.started()
    assert rig.service.handle_ipc(msg) == {"ok": False, "error": "bad request"}
    assert rig.commands.empty()


def test_remove_strangers_refused_without_sync(tmp_path):
    r = Rig(tmp_path, sync_enabled=False)
    r.service.start()
    assert r.service.handle_ipc({"op": "remove_strangers", "ids": [FORMER]})["ok"] is False
    assert r.commands.empty()
    r.mapping.close()
