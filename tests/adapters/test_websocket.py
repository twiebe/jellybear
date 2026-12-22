import json
import threading
import time

import pytest

import xbmc

from jellybear.adapters.jellyfin import websocket as ws_mod
from jellybear.adapters.jellyfin.websocket import ServerSocket, backoff
from jellybear.domain.events import ChangeKind
from jellybear.domain.model import ItemRef
from fakes import FakeClock

USER = "0a1b2c3d-0000-0000-0000-000000000001"


class FakeApp:
    instances = []

    def __init__(self, url, **cbs):
        self.url, self.cbs = url, cbs
        self.sent, self.kwargs = [], None
        self.keep_running = True
        self.sock = None
        self.release = threading.Event()
        FakeApp.instances.append(self)

    def run_forever(self, **kwargs):
        self.kwargs = kwargs
        self.release.wait(5)

    def send(self, payload):
        self.sent.append(payload)

    def close(self):
        self.release.set()


@pytest.fixture(autouse=True)
def patched(monkeypatch):
    FakeApp.instances = []
    monkeypatch.setattr(ws_mod._ws, "WebSocketApp", FakeApp)


def make(clock=None, verify=True, token="SECRET", base="https://srv:8920/"):
    got = {"changes": [], "states": [], "restarts": 0, "rejected": 0}
    sock = ServerSocket(base, token, "dev 1", verify, "c1", got["changes"].append,
                        got["states"].append,
                        lambda: got.__setitem__("restarts", got["restarts"] + 1),
                        clock or FakeClock(), user_id=USER,
                        on_rejected=lambda: got.__setitem__("rejected", got["rejected"] + 1))
    return sock, got


def msg(kind, data):
    return json.dumps({"MessageType": kind, "Data": data})


def test_url_uses_apikey_not_api_key():
    sock, _ = make()
    assert sock.url == "wss://srv:8920/socket?ApiKey=SECRET&deviceId=dev%201"
    assert "api_key" not in sock.url
    assert make(base="http://h:8096")[0].url.startswith("ws://h:8096/socket?")


def test_library_changed_to_changes():
    sock, got = make()
    sock._on_message(msg("LibraryChanged", {"ItemsAdded": ["a"], "ItemsUpdated": ["b"],
                                            "ItemsRemoved": ["c"], "FoldersAddedTo": ["x"]}))
    assert [(c.ref, c.kind) for c in got["changes"]] == [
        (ItemRef("c1", "a"), ChangeKind.UPDATED), (ItemRef("c1", "b"), ChangeKind.UPDATED),
        (ItemRef("c1", "c"), ChangeKind.REMOVED)]


def test_user_data_changed_carries_full_user_data():
    sock, got = make()
    sock._on_message(msg("UserDataChanged", {"UserId": USER, "UserDataList": [
        {"ItemId": "m1", "Played": True, "PlayCount": 2, "PlaybackPositionTicks": 50 * 10 ** 7,
         "IsFavorite": True}]}))
    (change,) = got["changes"]
    assert change.ref == ItemRef("c1", "m1") and change.kind is ChangeKind.USERDATA
    ud = change.user_data
    assert (ud.played, ud.play_count, ud.position_seconds, ud.favorite) == (True, 2, 50.0, True)


def test_other_users_user_data_is_ignored():
    sock, got = make()
    sock._on_message(msg("UserDataChanged", {"UserId": "ffffffff-0000-0000-0000-000000000009",
                                             "UserDataList": [{"ItemId": "m1"}]}))
    assert got["changes"] == []


def test_restart_messages_call_on_restart():
    sock, got = make()
    sock._on_message(msg("ServerRestarting", None))
    sock._on_message(msg("ServerShuttingDown", None))
    sock._on_message("not json")
    assert got["restarts"] == 2


class CountdownClock(FakeClock):
    def __init__(self, ticks):
        super().__init__()
        self.ticks = ticks
        self.done = threading.Event()

    def wait(self, seconds):
        self.waits.append(seconds)
        self.ticks -= 1
        if self.ticks < 0:
            self.done.set()
            return True
        return False


def test_keepalive_at_half_the_interval():
    clock = CountdownClock(2)
    sock, _ = make(clock)
    app = FakeApp("u")
    sock._app = app
    sock._on_message(msg("ForceKeepAlive", 60))
    assert clock.done.wait(2)
    assert clock.waits[:3] == [30.0, 30.0, 30.0]
    assert app.sent == [json.dumps({"MessageType": "KeepAlive"})] * 2


def test_backoff_sequence():
    b = backoff()
    assert [next(b) for _ in range(7)] == [1, 2, 5, 10, 30, 60, 60]


def wait_for(cond, timeout=2):
    end = time.time() + timeout
    while time.time() < end and not cond():
        time.sleep(0.005)
    return cond()


def test_stop_returns_within_one_second():
    sock, got = make()
    sock.start()
    assert wait_for(lambda: FakeApp.instances and FakeApp.instances[0].kwargs)
    FakeApp.instances[0].cbs["on_open"](None)
    t0 = time.time()
    sock.stop()
    assert time.time() - t0 < 1
    assert FakeApp.instances[0].keep_running is False
    assert got["states"] == [True, False]
    assert not sock._thread.is_alive()


def test_reconnect_backoff_resets_after_open_and_state_reported():
    clock = FakeClock()
    sock, got = make(clock, verify=False)
    sock.start()
    for n in range(1, 4):  # three failures before any open
        assert wait_for(lambda: len(FakeApp.instances) >= n)
        FakeApp.instances[n - 1].close()
    assert wait_for(lambda: len(FakeApp.instances) >= 4)
    assert FakeApp.instances[0].kwargs["sslopt"] == {"cert_reqs": ws_mod.ssl.CERT_NONE}
    FakeApp.instances[3].cbs["on_open"](None)
    FakeApp.instances[3].close()
    assert wait_for(lambda: len(FakeApp.instances) >= 5)
    sock.stop()
    assert got["states"] == [True, False]
    # waits run in 0.5 s slices: 1 + 2 + 5, then reset to 1 after the successful open
    assert len(clock.waits) >= 2 + 4 + 10 + 2 and set(clock.waits) == {0.5}
    assert sum(clock.waits[:16]) == 8 and sum(clock.waits[16:18]) == 1


def test_token_never_in_logs(caplog):
    sock, _ = make()
    assert "SECRET" not in sock._masked("failed https://x/socket?ApiKey=SECRET")


@pytest.mark.parametrize("kind,data", [
    ("LibraryChanged", ["a"]),
    ("LibraryChanged", "x"),
    ("LibraryChanged", {"ItemsAdded": "x", "ItemsUpdated": 5, "ItemsRemoved": {"a": 1}}),
    ("LibraryChanged", {"ItemsAdded": [None, ""]}),
    ("UserDataChanged", [{"ItemId": "a"}]),
    ("UserDataChanged", {"UserDataList": "x"}),
    ("UserDataChanged", {"UserDataList": [1, None, "a", ["b"]]}),
    ("UserDataChanged", {"UserId": USER, "UserDataList": {"ItemId": "a"}}),
    ("UserDataChanged", {"UserId": USER, "UserDataList": [{"ItemId": 5}, {"ItemId": ["a"]}]}),
    ("LibraryChanged", {"ItemsAdded": [5, ["a"], {"a": 1}]}),
    ("ForceKeepAlive", [1]),
])
def test_odd_websocket_payloads_are_ignored(kind, data):
    sock, got = make()
    sock._on_message(msg(kind, data))
    assert got["changes"] == []


@pytest.mark.parametrize("raw", ["[1]", "5", "null", '"x"', "{", b"\xff"])
def test_odd_websocket_messages_are_ignored(raw):
    sock, got = make()
    sock._on_message(raw)
    assert got["changes"] == [] and got["restarts"] == 0


def test_good_entries_survive_odd_neighbours():
    sock, got = make()
    sock._on_message(msg("UserDataChanged", {"UserId": USER, "UserDataList": [
        1, {"ItemId": "a", "Played": True, "PlayCount": 1}, None]}))
    assert [c.ref for c in got["changes"]] == [ItemRef("c1", "a")]


def test_a_handler_error_never_reaches_websocket_client():
    sock, got = make()
    sock._on_change = lambda change: 1 / 0
    sock._on_msg(None, msg("LibraryChanged", {"ItemsAdded": ["a"]}))
    assert any("failed" in m and level == xbmc.LOGWARNING for m, level in xbmc.LOGGED)


def test_run_forever_has_no_ping_timeout():
    sock, _ = make()
    sock.start()
    assert wait_for(lambda: FakeApp.instances and FakeApp.instances[0].kwargs)
    kwargs = FakeApp.instances[0].kwargs
    sock.stop()
    assert kwargs["ping_interval"] == 30 and "ping_timeout" not in kwargs


def _silence_setup(clock):
    sock, _ = make(clock)
    app = FakeApp("u")
    sock._app = app
    sock._on_open(None)
    return sock, app


def test_silent_connection_is_closed_after_two_intervals_plus_ten(monkeypatch):
    clock = FakeClock()
    sock, app = _silence_setup(clock)
    lines = []
    monkeypatch.setattr(ws_mod._log, "info", lambda fmt, *a: lines.append(fmt % a))
    halt = threading.Event()
    done = threading.Thread(target=sock._keepalive_loop, args=(app, 30.0, halt))
    done.start()
    done.join(2)
    assert not done.is_alive()
    # 30 s waits, nothing received: sends at 30 and 60, closes at 90 (> 70)
    assert len(app.sent) == 2
    assert app.release.is_set()
    assert lines == ["websocket of c1 silent for 90 s, reconnecting"]


def test_messages_keep_the_connection_alive():
    clock = FakeClock()
    sock, app = _silence_setup(clock)
    real_wait = clock.wait
    state = {"n": 0}

    def wait(seconds):
        state["n"] += 1
        if state["n"] > 20:
            return True
        r = real_wait(seconds)
        sock._on_msg(None, msg("KeepAlive", None))
        return r

    clock.wait = wait
    sock._keepalive_loop(app, 30.0, threading.Event())
    assert not app.release.is_set()
    assert len(app.sent) == 20


def test_a_failed_keepalive_closes_its_connection():
    """A send that fails ends the watchdog: without a close a half-open link would stay up,
    unwatched, until TCP gave up."""
    clock = FakeClock()
    sock, app = _silence_setup(clock)
    app.send = lambda payload: 1 / 0
    sock._keepalive_loop(app, 30.0, threading.Event())
    assert app.release.is_set()


def test_a_failed_keepalive_after_stop_closes_nothing():
    clock = FakeClock()
    sock, app = _silence_setup(clock)
    halt = threading.Event()

    def send(payload):
        halt.set()
        raise OSError("gone")

    app.send = send
    sock._keepalive_loop(app, 30.0, halt)
    assert not app.release.is_set()


def test_old_keepalive_never_closes_a_new_app():
    clock = FakeClock()
    sock, old = _silence_setup(clock)
    halt = threading.Event()
    real_mono = clock.monotonic
    state = {"n": 0}

    def mono():
        state["n"] += 1
        if state["n"] == 3:     # replaced right after a wait, before the silence check
            halt.set()
            sock._app = FakeApp("u2")
            clock.advance(500)
        return real_mono()

    clock.monotonic = mono
    sock._keepalive_loop(old, 30.0, halt)
    assert not old.release.is_set() and not sock._app.release.is_set()


def test_stop_during_silence_closes_nothing_via_the_watchdog(monkeypatch):
    clock = FakeClock()
    sock, app = _silence_setup(clock)
    lines = []
    monkeypatch.setattr(ws_mod._log, "info", lambda fmt, *a: lines.append(fmt % a))
    real_mono = clock.monotonic
    state = {"n": 0}

    def mono():
        state["n"] += 1
        if state["n"] == 3:     # stop() lands while the connection is already silent
            sock._stopped.set()
            clock.advance(500)
        return real_mono()

    clock.monotonic = mono
    sock._keepalive_loop(app, 30.0, threading.Event())
    assert not app.release.is_set() and lines == []


class RefusedApp(FakeApp):
    """A handshake the server answers with ``status``; run_forever reports it and returns."""
    status = 403

    def run_forever(self, **kwargs):
        self.cbs["on_error"](self, ws_mod._ws.WebSocketBadStatusException(
            "Handshake status %d x ApiKey=SECRET" % self.status, self.status))
        self.cbs["on_close"](self, None, None)


@pytest.fixture
def lines(monkeypatch):
    """Every line the websocket logger writes (it does not propagate to caplog)."""
    import logging
    got = []

    class Keep(logging.Handler):
        def emit(self, record):
            got.append(record.getMessage())
    handler = Keep(logging.DEBUG)
    monkeypatch.setattr(ws_mod._log, "handlers", [handler])
    monkeypatch.setattr(ws_mod._log, "level", logging.DEBUG)
    return got


def _refused(monkeypatch, status):
    monkeypatch.setattr(RefusedApp, "status", status)
    monkeypatch.setattr(ws_mod._ws, "WebSocketApp", RefusedApp)


@pytest.mark.parametrize("status", [401, 403])
def test_handshake_rejection_reports_the_token_once_and_stops_retrying(monkeypatch, status, lines):
    _refused(monkeypatch, status)
    clock = FakeClock()
    sock, got = make(clock)
    sock.start()
    sock._thread.join(2)
    assert not sock._thread.is_alive()
    assert got["rejected"] == 1 and len(FakeApp.instances) == 1 and clock.waits == []
    assert "SECRET" not in " ".join(lines)
    assert "websocket of c1: token rejected (%d), waiting for a new sign-in" % status in lines


def test_other_handshake_status_keeps_the_backoff(monkeypatch, lines):
    _refused(monkeypatch, 503)
    sock, got = make(FakeClock())
    sock.start()
    assert wait_for(lambda: len(FakeApp.instances) >= 3)
    sock.stop()
    assert got["rejected"] == 0
    assert "websocket of c1: handshake 503, again in 1 s" in lines
    assert "websocket of c1: handshake 503, again in 2 s" in lines


def test_websocket_lines_name_the_connection(lines):
    sock, _ = make()
    sock._on_open(None)
    sock._on_error(None, OSError("boom ApiKey=SECRET"))
    sock._on_close(None)
    assert "websocket of c1 open" in lines and "websocket of c1 closed" in lines
    assert any(l.startswith("websocket of c1 error: boom") for l in lines)
    assert "SECRET" not in " ".join(lines)


class DeadApp(FakeApp):
    def run_forever(self, **kwargs):
        raise OSError("refused ApiKey=SECRET")


def test_a_failed_attempt_without_status_logs_the_next_delay(monkeypatch, lines):
    monkeypatch.setattr(ws_mod._ws, "WebSocketApp", DeadApp)
    sock, _ = make(FakeClock())
    sock.start()
    assert wait_for(lambda: len(FakeApp.instances) >= 2)
    sock.stop()
    assert any(l.startswith("websocket of c1 failed: refused") for l in lines)
    assert "websocket of c1: again in 1 s" in lines
    assert "SECRET" not in " ".join(lines)


def test_every_websocket_line_names_the_connection(lines):
    sock, _ = make()
    sock._on_message(msg("ServerRestarting", None))
    sock._on_message(msg("LibraryChanged", {"ItemsAdded": ["a"]}))
    sock._on_message("not json")
    sock._on_restart = lambda: 1 / 0
    sock._on_message(msg("ServerRestarting", None))
    app = FakeApp("u")
    app.close = lambda: 1 / 0
    sock._clock = FakeClock()
    sock._last_rx = -1000
    sock._keepalive_loop(app, 1.0, threading.Event())
    ok = FakeApp("u")
    ok.send = lambda p: 1 / 0
    sock._last_rx = sock._clock.monotonic()
    sock._keepalive_loop(ok, 1.0, threading.Event())
    assert not [l for l in lines if "ignoring" not in l and not l.startswith("websocket of c1")]
