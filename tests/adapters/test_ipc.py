import xbmcgui

from jellybear.adapters.kodi import ipc
import pytest


@pytest.fixture
def server():
    seen = []
    s = ipc.IpcServer(lambda msg: (seen.append(msg), {"ok": True, "echo": msg})[1])
    s.start()
    s.seen = seen
    yield s
    s.stop()


def test_ipc_round_trip_and_rejects_bad_token(server):
    win = xbmcgui.Window(10000)
    assert win.getProperty("jellybear.ipc.port") == str(server.port)
    assert win.getProperty("jellybear.ipc.token")
    assert ipc.request({"op": "ping"}) == {"ok": True, "echo": {"op": "ping"}}
    # raw request with wrong token
    win.setProperty("jellybear.ipc.token", "wrong")
    assert ipc.request({"op": "ping"}) == {"ok": False, "error": "denied"}
    assert server.seen == [{"op": "ping"}]


def test_handler_error_gives_error_answer():
    def boom(msg):
        raise ValueError("x")
    s = ipc.IpcServer(boom)
    s.start()
    try:
        assert ipc.request({"op": "a"})["ok"] is False
    finally:
        s.stop()


def test_request_without_service_raises():
    with pytest.raises(ipc.IpcError):
        ipc.request({"op": "x"})


def test_stop_closes_port_and_clears_properties(server):
    server.stop()
    assert xbmcgui.Window(10000).getProperty("jellybear.ipc.port") == ""
    with pytest.raises(ipc.IpcError):
        ipc.request({"op": "x"}, timeout=1)


def test_resolve_handler():
    from jellybear.app.playback_service import Resolved

    class Svc:
        def resolve(self, c, i):
            return Resolved("u", [], "p", "DirectStream", "m")
    out = ipc.resolve_handler(Svc())({"op": "resolve", "connection_id": "c", "item_id": "i"})
    assert out["ok"] and Resolved.from_json(out["resolved"]).url == "u"
    assert ipc.resolve_handler(Svc())({"op": "zzz"})["ok"] is False
    seen = []
    ipc.resolve_handler(Svc(), lambda *a: seen.append(a))(
        {"op": "resolve", "connection_id": "c", "item_id": "i"})
    assert seen == [("c", "i", "u")]


def _raw(server, payload, half_close=True):
    import socket
    with socket.create_connection(("127.0.0.1", server.port), timeout=3) as s:
        s.sendall(payload)
        if half_close:
            s.shutdown(socket.SHUT_WR)
        return s.makefile("rb").readline()


@pytest.mark.parametrize("payload", [
    b'{"op": "ping"}\n', b"not json\n", b"[1, 2]\n", b'"str"\n', b"\n"])
def test_bad_requests_are_refused(server, payload):
    import json
    answer = json.loads(_raw(server, payload))
    assert answer["ok"] is False
    assert server.seen == []


def test_oversized_line_refused(server, monkeypatch):
    import json
    monkeypatch.setattr(ipc, "_MAX_LINE", 64)
    answer = json.loads(_raw(server, b'{"token": "' + b"a" * 500 + b'"}\n'))
    assert answer["ok"] is False


def test_silent_client_is_dropped(monkeypatch):
    import socket
    monkeypatch.setattr(ipc, "READ_TIMEOUT", 0.2)
    s = ipc.IpcServer(lambda m: {"ok": True})
    s.start()
    try:
        with socket.create_connection(("127.0.0.1", s.port), timeout=3) as c:
            c.sendall(b"{")  # no newline, then silence
            data = c.makefile("rb").read()  # returns when the server closes
        assert b'"ok": false' in data
    finally:
        s.stop()


def test_large_answer_passes_ipc():
    big = "x" * (5 << 20)
    s = ipc.IpcServer(lambda msg: {"ok": True, "blob": big})
    s.start()
    try:
        answer = ipc.request({"op": "big"}, timeout=10, max_answer=ipc.MAX_BROWSE_ANSWER)
        assert answer["blob"] == big
        with pytest.raises(ipc.IpcError):       # the default cap still refuses it
            ipc.request({"op": "big"}, timeout=10)
    finally:
        s.stop()


def test_requests_stay_capped():
    seen = []
    s = ipc.IpcServer(lambda msg: (seen.append(msg), {"ok": True})[1])
    s.start()
    try:
        assert ipc.request({"op": "x", "pad": "y" * (2 << 20)}) == {"ok": False, "error": "bad request"}
        assert seen == []
    finally:
        s.stop()


def test_request_without_service_is_service_down():
    with pytest.raises(ipc.IpcServiceDown):
        ipc.request({"op": "x"})


def test_refused_connection_is_service_down():
    import socket
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()                                # nobody listens there now
    win = xbmcgui.Window(10000)
    win.setProperty(ipc.PORT_PROP, str(port))
    win.setProperty(ipc.TOKEN_PROP, "t")
    try:
        with pytest.raises(ipc.IpcServiceDown):
            ipc.request({"op": "x"}, timeout=1)
    finally:
        win.clearProperty(ipc.PORT_PROP)
        win.clearProperty(ipc.TOKEN_PROP)


def test_a_slow_answer_is_a_timeout_not_service_down():
    import threading
    release = threading.Event()
    s = ipc.IpcServer(lambda msg: (release.wait(5), {"ok": True})[1])
    s.start()
    try:
        with pytest.raises(ipc.IpcTimeout) as caught:
            ipc.request({"op": "slow"}, timeout=0.2)
        assert isinstance(caught.value, ipc.IpcError)
        assert not isinstance(caught.value, ipc.IpcServiceDown)
    finally:
        release.set()
        s.stop()
