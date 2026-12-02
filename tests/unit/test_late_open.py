"""I3: Kodi's DB locked at service start. The service starts without the stores, the loop
opens them once the lock is gone and then does the start's sync work."""
import logging

import pytest

from jellybear import log, strings
from jellybear.app.db_opener import START_STEP, START_WINDOW, KodiDbOpener
from jellybear.app.service_loop import BUSY_PAUSE, KodiDbs, Parts
from jellybear.ports.library_store import StoreBusy
from test_service_loop import CONN, FakeRebuild, FakeServer, Rig, _leaving_with_rows


class LateRig(Rig):
    """A service built while Kodi's DB was locked: no sync parts until the open."""

    def __init__(self, tmp_path, outcomes, **kw):
        self.outcomes = list(outcomes)     # StoreBusy to raise, or the KodiDbs to give
        self.opened = False
        self.tries = 0
        super().__init__(tmp_path, sync_enabled=False, **kw)

    def service_kw(self):
        self.opener = KodiDbOpener(self.open_dbs, self.clock)
        return {"opener": self.opener, "sync_off_notice": False}

    def open_dbs(self):
        self.tries += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        self.opened = outcome.sync_enabled
        return outcome

    def make_parts(self, conn, callbacks):
        if self.opened:
            return super().make_parts(conn, callbacks)
        self.callbacks = callbacks
        return Parts(FakeServer(self.log, self.libraries, conn.id))

    def synced(self, **kw):
        kw.setdefault("rebuild", self.rebuild)
        kw.setdefault("closers", [lambda: self.closed.append("kodi")])
        return KodiDbs(True, **kw)


def busy():
    return StoreBusy("Kodi DB locked while reading version table: database is locked")


@pytest.fixture
def late(tmp_path):
    rigs = []

    def make(*outcomes, **kw):
        r = LateRig(tmp_path, outcomes, **kw)
        rigs.append(r)
        r.opener.try_open()         # build_service's first try
        return r
    yield make
    for r in rigs:
        r.mapping.close()


def test_the_opener_tries_often_for_a_minute_then_on_the_busy_pause(late, caplog):
    r = late(*([busy()] * 40))
    times = [r.clock.monotonic()]
    logger = log.get("service")         # does not propagate: hook the capture in
    logger.addHandler(caplog.handler)
    caplog.handler.setLevel(logging.INFO)
    try:
        while r.clock.monotonic() - times[0] < START_WINDOW + 3 * BUSY_PAUSE:
            r.clock.advance(0.5)
            if r.opener.due():
                assert r.opener.try_open() is None
                times.append(r.clock.monotonic())
    finally:
        logger.removeHandler(caplog.handler)
    steps = [b - a for a, b in zip(times, times[1:])]
    assert set(steps[:int(START_WINDOW / START_STEP) - 1]) == {START_STEP}
    assert steps[-3:] == [BUSY_PAUSE] * 3
    assert r.opener.pending
    assert sum("still busy" in m for m in caplog.messages) == 1
    assert any("busy, sync waits" in m for m in caplog.messages)


def test_a_busy_db_at_start_is_no_unknown_kodi(late):
    r = late(busy(), busy())
    r.service.start()
    r.service.cycle()
    assert r.notified == []
    assert r.sockets == [] and "repair_drift" not in r.log
    assert "playback.tick" in r.log and "userdata.tick" in r.log     # playback goes on
    assert r.ipc.started
    assert r.servers.connection(CONN.id) == CONN                     # resolve, browse
    assert r.service.handle_ipc({"op": "rebuild"})["ok"] is False


def test_the_loop_opens_the_db_once_free_and_does_the_start_work(late):
    r = late(busy(), busy())
    r.outcomes.append(r.synced())
    r.service.start()
    r.service.cycle()                       # not due yet
    assert r.tries == 1 and r.sockets == []
    r.clock.advance(START_STEP)
    r.service.cycle()                       # still locked
    assert r.tries == 2
    r.log.clear()
    r.clock.advance(START_STEP)
    r.service.cycle()                       # free: as after a normal start
    assert r.tries == 3 and not r.opener.pending
    assert r.log.index("repair_drift") < r.log.index("socket.start") \
        < r.log.index(("catch_up", "start"))
    assert [s.started for s in r.sockets] == [True]
    assert r.notified == []
    assert r.service.handle_ipc({"op": "rebuild"})["ok"] is True
    r.clock.advance(3600)
    r.service.cycle()
    assert r.tries == 3                     # never asked again
    r.service.stop()
    assert r.closed == ["kodi", "db"]       # Kodi's connections before jellybear.db


def test_a_mismatch_found_later_tells_the_user_once(late):
    r = late(busy(), KodiDbs(False, sync_off_notice=True))
    r.service.start()
    r.clock.advance(START_STEP)
    r.service.cycle()
    r.clock.advance(3600)
    r.service.cycle()
    assert r.notified == [str(strings.KODI_UNKNOWN)]
    assert r.sockets == [] and "repair_drift" not in r.log
    assert r.tries == 2


def test_music_unknown_found_later_tells_the_user_and_video_syncs(late):
    r = late(busy())
    r.outcomes.append(r.synced(music_off_notice=True))
    r.service.start()
    r.clock.advance(START_STEP)
    r.service.cycle()
    assert r.notified == [str(strings.KODI_UNKNOWN)]
    assert ("catch_up", "start") in r.log


def test_a_leaving_connection_waits_for_the_db_and_loses_its_rows(late):
    r = late(busy())
    r.outcomes.append(r.synced())
    _leaving_with_rows(r)
    r.service.start()
    assert ("forget", CONN.id) not in r.log         # its Kodi rows are still there
    r.clock.advance(START_STEP)
    r.service.cycle()
    assert ("remove_rows", CONN.id) in r.log and ("forget", CONN.id) in r.log


def test_a_first_try_that_opens_is_final():
    from fakes import FakeClock
    opener = KodiDbOpener(lambda: "dbs", FakeClock())
    assert opener.due()
    assert opener.try_open() == "dbs"
    assert not opener.pending and not opener.due()


def test_an_error_while_opening_backs_off_and_never_reaches_the_loop(late, caplog):
    logger = log.get("service")
    logger.addHandler(caplog.handler)
    try:
        r = late(RuntimeError("boom"), RuntimeError("boom"))   # build's try fails
        r.outcomes.append(r.synced())
        assert r.opener.pending and not r.opener.due()
        r.service.start()
        r.clock.advance(BUSY_PAUSE)
        r.service.cycle()               # fails again: logged, not raised
        assert r.tries == 2 and r.opener.pending
        r.clock.advance(BUSY_PAUSE)
        r.service.cycle()
    finally:
        logger.removeHandler(caplog.handler)
    assert r.tries == 3 and not r.opener.pending
    assert ("catch_up", "start") in r.log
    assert sum("could not be opened" in m for m in caplog.messages) == 1    # once


def test_a_strangers_yes_while_the_open_finishes_is_not_sync_off(late):
    """M-4: the IPC thread may ask between the opener's end and sync on."""
    r = late(busy())
    r.outcomes.append(r.synced(music_off_notice=True))
    answers = []

    def notify(text):                   # runs inside _open_late, as the IPC thread could
        answers.append(r.service.handle_ipc({"op": "remove_strangers", "ids": ["a" * 32]}))
    r.service._notify = notify
    r.service.start()
    r.clock.advance(START_STEP)
    r.service.cycle()
    assert answers == [{"ok": True}]
