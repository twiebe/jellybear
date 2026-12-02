from jellybear.app.playback_service import Resolved
from jellybear.domain.errors import ConnectionLost, ServerRefused
from jellybear.domain.model import ItemRef
from jellybear.domain.reporting import MAX_KEPT, Reporter
from fakes import FakeClock, FakeMediaServer

REF = ItemRef("c1", "item")
RESOLVED = Resolved("http://srv/Videos/item/stream", [], "session", "DirectStream", "source")


def _http_error(status):
    return ServerRefused(status, str(status))


def _reporter(position=0.0):
    server, clock = FakeMediaServer(), FakeClock()
    reporter = Reporter(server, clock)
    reporter.started(REF, RESOLVED, position, 600.0)
    return reporter, server, clock


def _ticks(server, name):
    return [body["PositionTicks"] for _, body in server.reports(name)]


def test_start_report_carries_the_session():
    reporter, server, _ = _reporter(position=12.5)
    (name, body), = server.reports()
    assert name == "report_start"
    assert body == {"ItemId": "item", "MediaSourceId": "source", "PlaySessionId": "session",
                    "PositionTicks": 125000000, "IsPaused": False, "PlayMethod": "DirectStream"}
    assert reporter.playing == REF


def test_progress_every_10s_and_on_pause_and_seek():
    reporter, server, clock = _reporter()
    for second in range(1, 21):
        clock.advance(1)
        reporter.tick(float(second), False)
    assert _ticks(server, "report_progress") == [100000000, 200000000]

    clock.advance(1)
    reporter.paused(21.0)
    clock.advance(1)
    reporter.resumed(21.0)
    clock.advance(1)
    reporter.seeked(300.0)
    progress = [b for _, b in server.reports("report_progress")]
    assert [(b["PositionTicks"], b["IsPaused"]) for b in progress[2:]] == [
        (210000000, True), (210000000, False), (3000000000, False)]

    # the seek restarts the 10 s window
    for _ in range(9):
        clock.advance(1)
        reporter.tick(301.0, False)
    assert len(server.reports("report_progress")) == 5


def test_progress_while_paused_says_so():
    reporter, server, clock = _reporter()
    reporter.paused(5.0)
    clock.advance(10)
    reporter.tick(5.0, True)
    assert [b["IsPaused"] for _, b in server.reports("report_progress")] == [True, True]


# The 10 second progress report lagged behind, stop sent a position up to 10 s old
def test_stop_reports_the_last_tracked_position():
    reporter, server, clock = _reporter()
    clock.advance(10)
    reporter.tick(215.0, False)       # progress report at 215
    clock.advance(1)
    reporter.tick(221.9, False)       # tracked, not reported
    reporter.stopped(None)            # Kodi no longer knows the position in the stop callback

    assert _ticks(server, "report_progress") == [2150000000]
    assert _ticks(server, "report_stop") == [2219000000]
    assert reporter.playing is None


def test_stop_with_a_position_reports_that_position():
    reporter, server, _ = _reporter()
    reporter.tick(10.0, False)
    reporter.stopped(42.0)
    assert _ticks(server, "report_stop") == [420000000]


# Kodi's clock is slightly negative until the audio is up; Jellyfin refuses that
def test_stop_never_reports_a_negative_position():
    reporter, server, _ = _reporter(position=-0.076)
    reporter.tick(-0.076, False)
    reporter.stopped(None)
    assert _ticks(server, "report_start") == [0]
    assert _ticks(server, "report_stop") == [0]


# The item stayed in played: every later start repeated the refused report and failed
def test_a_refused_stop_report_is_not_repeated():
    reporter, server, clock = _reporter()
    server.fail_on["report_stop"] = _http_error(400)
    reporter.stopped(30.0)

    assert reporter.take_stopped() == []
    clock.advance(60)
    reporter.flush()
    reporter.started(ItemRef("c1", "next"), RESOLVED, 0.0, 600.0)
    assert len(server.reports("report_stop")) == 1


def test_a_stop_report_that_failed_otherwise_is_kept():
    for error in (_http_error(500), ConnectionLost("down")):
        reporter, server, clock = _reporter()
        server.fail_on["report_stop"] = error
        reporter.stopped(30.0)
        assert reporter.take_stopped() == []

        reporter.flush()                       # not due yet
        assert len(server.reports("report_stop")) == 1
        clock.advance(30)
        reporter.flush()

        stops = [b for _, b in server.reports("report_stop")]
        assert len(stops) == 2 and stops[0] == stops[1]
        assert reporter.take_stopped() == [(REF, 600.0)]


def test_a_kept_stop_report_is_sent_until_the_server_takes_it():
    # fork rule: kept until sent or refused; again at every start and after a backoff
    reporter, server, clock = _reporter()
    server.fail = {n: ConnectionLost("down") for n in range(2, 6)}   # calls 2..5 fail
    reporter.stopped(30.0)                                   # 2: kept, due in 30 s
    clock.advance(30)
    reporter.flush()                                         # 3: kept, backoff 60 s
    clock.advance(30)
    reporter.flush()                                         # not due
    assert len(server.reports("report_stop")) == 2
    reporter.started(ItemRef("c1", "next"), RESOLVED, 0.0, 300.0)   # 4: at the start
    reporter.flush_kept()                                    # 6: connection back
    stops = [b for _, b in server.reports("report_stop")]
    assert len(stops) == 4 and all(b == stops[0] for b in stops)
    assert reporter.take_stopped() == [(REF, 600.0)]
    clock.advance(3600)
    reporter.flush()
    assert len(server.reports("report_stop")) == 4


def test_a_kept_stop_report_refused_later_is_dropped():
    reporter, server, clock = _reporter()
    server.fail_on["report_stop"] = ConnectionLost("down")
    reporter.stopped(30.0)
    server.fail_on["report_stop"] = _http_error(400)
    reporter.flush_kept()
    reporter.flush_kept()
    assert len(server.reports("report_stop")) == 2
    assert reporter.take_stopped() == []


def test_kept_stop_reports_are_capped():
    server, clock = FakeMediaServer(), FakeClock()
    down = [True]
    sent = []

    def report_stop(body):
        if down[0]:
            raise ConnectionLost("down")
        sent.append(body["ItemId"])

    server.report_stop = report_stop
    reporter = Reporter(server, clock)
    for n in range(MAX_KEPT + 5):
        reporter.started(ItemRef("c1", "i%d" % n), RESOLVED, 0.0, 60.0)
        reporter.stopped(1.0)
    down[0] = False
    reporter.flush_kept()
    assert sent == ["i%d" % n for n in range(5, MAX_KEPT + 5)]   # the oldest went


def test_a_stop_report_failing_on_a_bug_is_not_kept():
    reporter, server, _ = _reporter()
    server.fail_on["report_stop"] = TypeError("bug")
    reporter.stopped(30.0)
    reporter.flush_kept()
    assert len(server.reports("report_stop")) == 1


def test_the_next_start_sends_a_kept_stop_report_first():
    reporter, server, _ = _reporter()
    server.fail_on["report_stop"] = ConnectionLost("down")
    reporter.stopped(30.0)
    reporter.started(ItemRef("c1", "next"), RESOLVED, 0.0, 300.0)
    assert [n for n, _ in server.reports()] == [
        "report_start", "report_stop", "report_stop", "report_start"]
    assert reporter.take_stopped() == [(REF, 600.0)]


def test_a_new_start_stops_the_previous_item():
    reporter, server, _ = _reporter()
    reporter.tick(50.0, False)
    reporter.started(ItemRef("c1", "next"), RESOLVED, 0.0, 300.0)
    assert _ticks(server, "report_stop") == [500000000]
    assert reporter.take_stopped() == [(REF, 600.0)]
    assert reporter.playing == ItemRef("c1", "next")


def test_ended_reports_the_last_tracked_position():
    reporter, server, _ = _reporter()
    reporter.tick(599.0, False)
    reporter.ended()
    assert _ticks(server, "report_stop") == [5990000000]
    assert reporter.take_stopped() == [(REF, 600.0)]
    assert reporter.take_stopped() == []


def test_failed_start_and_progress_reports_do_not_raise():
    server, clock = FakeMediaServer(), FakeClock()
    server.fail_on["report_start"] = ConnectionLost("down")
    server.fail_on["report_progress"] = _http_error(500)
    reporter = Reporter(server, clock)
    reporter.started(REF, RESOLVED, 0.0, 600.0)
    reporter.paused(1.0)
    reporter.stopped(None)
    assert _ticks(server, "report_stop") == [10000000]


def test_events_without_a_playback_do_nothing():
    server = FakeMediaServer()
    reporter = Reporter(server, FakeClock())
    reporter.tick(5.0, False)
    reporter.paused(5.0)
    reporter.resumed(5.0)
    reporter.seeked(5.0)
    reporter.stopped(5.0)
    reporter.ended()
    assert server.calls == []


def test_reporting_lines_go_to_kodi_masked_with_the_prefix():
    import xbmc
    from jellybear import log
    from jellybear.domain import reporting
    log.install_mask(lambda: ["tok-SECRET"])
    try:
        reporting._LOG.info("stop report for x failed (%s), kept", "ApiKey=tok-SECRET")
    finally:
        log.install_mask(None)
    line, level = xbmc.LOGGED[-1]
    assert line == "[jellybear] jellybear.reporting: stop report for x failed (ApiKey=***), kept"
    assert level == xbmc.LOGINFO



def test_the_domain_stays_free_of_kodi():
    import ast
    import inspect
    from jellybear.domain import reporting
    tree = ast.parse(inspect.getsource(reporting))
    names = {a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
             for a in n.names}
    modules = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert "log" not in names and "xbmc" not in names and "jellybear.log" not in modules
