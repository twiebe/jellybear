import queue
from datetime import datetime, timedelta, timezone

import xbmc
import xbmcgui

from jellybear.adapters.kodi.monitor import KodiMonitor
from jellybear.adapters.kodi.player import KodiPlayer
from jellybear.app.playback_reporter import (OWN_PLAYBACK_SECONDS, START_WAIT_SECONDS,
                                            PlaybackState, PlaybackWorker)
from jellybear.app.playback_service import Resolved
from jellybear.app.userdata_service import UserDataService
from jellybear.domain.errors import ConnectionLost
from jellybear.domain.reporting import RETRY_SECONDS
from jellybear.domain.model import ItemRef, KodiRef, UserData
from jellybear.ports.player import EventKind
from fakes import FakeClock, FakeMediaServer, FakeSignal, GuardedMapping

PLUGIN = "plugin://plugin.video.jellybear/play/c1/"
REF = ItemRef("c1", "item")
KREF = KodiRef("movie", 7, 70, 700)
RESOLVED = Resolved("http://srv/Videos/item/stream?ApiKey=t", [], "session", "DirectStream",
                    "source")
PKC_FILE = "plugin://plugin.video.plexkodiconnect/movies/?plex_id=12&mode=play"


class _Store:
    in_transaction = False


class _Listener:
    def __init__(self):
        self.calls = []

    def started(self, ref, resolved, runtime):
        self.calls.append(("started", ref, resolved, runtime))

    def position(self, seconds):
        self.calls.append(("position", seconds))

    def stopped(self):
        self.calls.append(("stopped",))


class Rig:
    """KodiPlayer on a queue, the worker on the other end, as the service loop drives it."""

    def __init__(self):
        self.events = queue.Queue()
        self.player = KodiPlayer(self.events)
        self.server = FakeMediaServer()
        self.clock = FakeClock()
        self.mapping = GuardedMapping(_Store())
        self.signal = FakeSignal()
        self.state = PlaybackState(self.clock)
        self.listener = _Listener()
        self.worker = PlaybackWorker(lambda cid: self.server, self.mapping, self.signal,
                                     self.player, self.clock, self.state,
                                     listeners=[self.listener])

    def play(self, file, session=None, path=None, time=0.0, total=600.0):
        self.player.playing, self.player.file = True, file
        self.player.time, self.player.total = time, total
        self.player.item = xbmcgui.ListItem(path=file)
        if session is not None:
            self.player.item.setProperty("jellybear.session", session)
        if path is not None:
            self.player.item.setProperty("jellybear.path", path)
        self.player.onAVStarted()

    def stop(self):
        self.player.playing = False
        self.player.onPlayBackStopped()

    def run(self):
        """The service loop: drain the queue, then one tick."""
        while not self.events.empty():
            self.worker.handle(self.events.get_nowait())
        self.worker.tick()

    def reports(self, name=None):
        return [n for n, _ in self.server.reports(name)]


def test_started_returns_at_once_for_playback_of_other_addons(monkeypatch):
    # Without the session property, add-on paths cannot be a Jellybear item. Waiting for it
    # in the callback stalls every other add-on's callbacks.
    sleeps = []
    monkeypatch.setattr(xbmc, "sleep", sleeps.append, raising=False)
    rig = Rig()
    rig.play(PKC_FILE)

    assert sleeps == []
    (event,) = list(rig.events.queue)
    assert event.kind is EventKind.STARTED and event.file == PKC_FILE
    rig.run()
    assert rig.server.calls == [] and rig.listener.calls == []
    for _ in range(int(START_WAIT_SECONDS) + 2):   # nothing waits for an item either
        rig.clock.advance(1)
        rig.run()
    assert rig.server.calls == [] and rig.listener.calls == []


def test_foreign_playback_is_ignored():
    # a PKC file plays -> no reports, no segment work; the gate still sees a video
    rig = Rig()
    rig.play(PKC_FILE, time=30.0)
    rig.run()
    assert rig.state.video_playing and rig.state.playing is None
    rig.player.onPlayBackPaused()
    rig.player.onPlayBackSeek(90000, 60000)
    rig.clock.advance(20)
    rig.run()
    rig.stop()
    rig.run()
    assert rig.server.calls == [] and rig.listener.calls == []
    assert rig.signal.user_data == []
    assert not rig.state.video_playing
    assert rig.state.seconds_since_stop() == 0


def test_library_item_is_known_by_its_plugin_url():
    rig = Rig()
    rig.play(PLUGIN + "item", session=RESOLVED.to_json(), time=5.0, total=600.0)
    rig.run()
    (name, body), = rig.server.reports()
    assert name == "report_start"
    assert (body["ItemId"], body["PlaySessionId"], body["PositionTicks"]) == (
        "item", "session", 50000000)
    assert rig.state.playing == REF and rig.state.video_playing
    # the first tick right after the start already passes the position on (auto-skip)
    assert rig.listener.calls == [("started", REF, RESOLVED, 600.0), ("position", 5.0)]


def test_listeners_hear_the_position_of_our_item_only_while_it_plays():
    rig = Rig()
    rig.play(PLUGIN + "item", session=RESOLVED.to_json(), time=5.0)
    rig.run()
    rig.player.time = 6.0
    rig.run()
    rig.player.file = PKC_FILE              # the playlist moved on before its events
    rig.run()
    assert [c for c in rig.listener.calls if c[0] == "position"] == [
        ("position", 5.0), ("position", 6.0)]


def test_own_playback_is_remembered_for_a_while_after_its_stop():
    rig = Rig()
    rig.play(PLUGIN + "item", session=RESOLVED.to_json())
    rig.run()
    assert rig.state.played_lately(REF)
    rig.stop()
    rig.run()
    rig.clock.advance(OWN_PLAYBACK_SECONDS - 1)
    assert rig.state.played_lately(REF)
    assert not rig.state.played_lately(ItemRef("c1", "other"))
    rig.clock.advance(2)
    assert not rig.state.played_lately(REF)


def test_resolved_url_is_known_by_its_properties():
    rig = Rig()
    rig.play(RESOLVED.url, session=RESOLVED.to_json(), path=PLUGIN + "item")
    rig.run()
    assert rig.reports() == ["report_start"]
    assert rig.state.playing == REF


def test_library_item_without_the_property_waits_on_ticks_then_reports():
    rig = Rig()
    rig.play(PLUGIN + "item")
    rig.run()
    assert rig.reports() == []
    rig.player.item.setProperty("jellybear.session", RESOLVED.to_json())
    rig.clock.advance(1)
    rig.run()
    (_, body), = rig.server.reports()
    assert body["PlaySessionId"] == "session"


def test_library_item_without_any_session_reports_without_one():
    rig = Rig()
    rig.play(PLUGIN + "item")
    for _ in range(int(START_WAIT_SECONDS) + 1):
        rig.run()
        rig.clock.advance(1)
    (name, body), = rig.server.reports()
    assert name == "report_start"
    assert (body["ItemId"], body["MediaSourceId"], body["PlaySessionId"]) == (
        "item", "item", "")


def test_stop_while_waiting_for_the_item_aborts_started():
    rig = Rig()
    rig.play(PLUGIN + "item")
    rig.run()
    rig.stop()
    rig.run()
    for _ in range(int(START_WAIT_SECONDS) + 2):
        rig.clock.advance(1)
        rig.run()
    assert rig.server.calls == [] and rig.listener.calls == []
    assert rig.state.playing is None


def test_next_started_while_waiting_aborts_the_previous_started():
    rig = Rig()
    rig.play(PLUGIN + "first")
    rig.run()
    second = Resolved("http://srv/Videos/second/stream", [], "s2", "Transcode", "ms2")
    rig.play(PLUGIN + "second", session=second.to_json())
    rig.run()
    for _ in range(int(START_WAIT_SECONDS) + 2):
        rig.clock.advance(1)
        rig.run()
    starts = [b for _, b in rig.server.reports("report_start")]
    assert [(b["ItemId"], b["PlaySessionId"], b["PlayMethod"]) for b in starts] == [
        ("second", "s2", "Transcode")]
    assert rig.reports("report_stop") == []


def test_ticks_track_the_position_and_report_progress():
    rig = Rig()
    rig.play(PLUGIN + "item", session=RESOLVED.to_json())
    rig.run()
    for second in range(1, 13):
        rig.player.time = float(second)
        rig.clock.advance(1)
        rig.run()
    rig.stop()
    rig.run()
    progress = [b["PositionTicks"] for _, b in rig.server.reports("report_progress")]
    stop = [b["PositionTicks"] for _, b in rig.server.reports("report_stop")]
    assert progress == [100000000]
    assert stop == [120000000]        # the last tracked second, not the last progress


def _stop_ticks(rig):
    return [b["PositionTicks"] for _, b in rig.server.reports("report_stop")]


def test_the_next_files_position_is_not_the_ended_items():
    # the playlist moved on before A's end was drained: B's 3 s are not A's stop position
    rig = Rig()
    rig.play(PLUGIN + "a", session=RESOLVED.to_json(), time=2790.0)
    rig.run()
    rig.player.file, rig.player.time = "http://other/next", 3.0
    rig.worker.tick()
    rig.player.onPlayBackEnded()
    rig.run()
    assert _stop_ticks(rig) == [27900000000]


def test_track_position_ignores_files_of_other_addons():
    rig = Rig()
    rig.play(PLUGIN + "item", session=RESOLVED.to_json(), time=50.0)
    rig.run()
    rig.player.file, rig.player.time = PKC_FILE, 500.0
    rig.clock.advance(20)
    rig.worker.tick()
    rig.player.onPlayBackPaused()
    rig.run()
    rig.stop()
    rig.run()
    assert _stop_ticks(rig) == [500000000]
    assert [b["PositionTicks"] for _, b in rig.server.reports("report_progress")] == [
        500000000]


def test_the_item_counts_as_playing_while_its_session_is_awaited():
    rig = Rig()
    rig.play(PLUGIN + "item")
    rig.run()
    assert rig.state.playing == REF and rig.reports() == []
    rig.player.file = PKC_FILE        # it went before its session showed up
    rig.run()
    assert rig.state.playing is None


def test_kept_stop_reports_go_out_when_the_connection_is_back():
    rig = Rig()
    rig.mapping.put_item(REF, "lib", KREF, "e1", UserData(False, 0, 0.0, None, False),
                         kodi_db="video")
    rig.server.fail_on["report_stop"] = ConnectionLost("down")
    rig.play(PLUGIN + "item", session=RESOLVED.to_json())
    rig.run()
    rig.stop()
    rig.run()
    stopped = rig.clock.now()
    rig.clock.advance(5)
    rig.worker.flush_kept("c1")
    assert rig.reports("report_stop") == ["report_stop", "report_stop"]
    assert len(rig.signal.user_data) == 1
    # the items whose kept report went, with the time of their stop (Task 9)
    assert rig.worker.take_reported("c1") == {REF: stopped}


def _with_userdata(rig):
    rig.mapping.put_item(REF, "lib", KREF, "e1", UserData(False, 0, 0.0, None, False),
                         kodi_db="video")
    return UserDataService(rig.mapping, lambda cid: rig.server, rig.signal,
                           lambda *a, **kw: {}, clock=rig.clock,
                           played_lately=lambda ref: False)


def _kept_stop(rig, at=500.0):
    """A playback whose stop report the server did not take."""
    rig.server.fail_on["report_stop"] = ConnectionLost("down")
    rig.play(PLUGIN + "item", session=RESOLVED.to_json(), time=at)
    rig.run()
    rig.stop()
    rig.run()
    assert rig.reports("report_stop")[-1:] == ["report_stop"]


def _sent_on_backoff(rig, at=500.0, wait=RETRY_SECONDS):
    """The server's answer after the kept report, then its backoff runs out."""
    rig.server.user_datas["item"] = {
        "PlaybackPositionTicks": int(at * 10 ** 7),
        "LastPlayedDate": (rig.clock.now() + timedelta(seconds=wait)).strftime(
            "%Y-%m-%dT%H:%M:%S.0000000Z")}
    before = len(rig.reports("report_stop"))
    rig.clock.advance(wait)
    rig.run()
    assert len(rig.reports("report_stop")) == before + 1
    assert rig.mapping.user_data_of(REF).position_seconds == at     # the report's delivery


def test_a_kept_report_sent_on_its_backoff_does_not_undo_a_queued_reset():
    # played, stop report kept (server down), then the resume point reset in Kodi (queued).
    # The kept report goes out by its own backoff in tick(); its LastPlayedDate is ours, so
    # the next queue flush still sends the reset, and Kodi keeps it.
    rig = Rig()
    userdata = _with_userdata(rig)
    _kept_stop(rig)
    rig.clock.advance(OWN_PLAYBACK_SECONDS)
    rig.mapping.queue_user_data(REF, None, 0, rig.clock.now())      # the reset, queued
    _sent_on_backoff(rig)

    reported = rig.worker.take_reported("c1")
    assert list(reported) == [REF]
    assert userdata.flush_queued("c1", reported=reported) == 1
    assert ("set_user_data", "item", 0, None) in rig.server.calls
    assert rig.signal.user_data[-1][1].position_seconds == 0.0
    assert rig.mapping.user_data_of(REF).position_seconds == 0.0
    assert rig.worker.take_reported("c1") == {}


def test_a_kept_stop_of_a_playback_after_the_reset_wins():
    # reset first (queued), then played and stopped with the report kept: that stop is the
    # newer change. Its report is ours, but younger than the reset: the reset is dropped.
    rig = Rig()
    userdata = _with_userdata(rig)
    rig.mapping.queue_user_data(REF, None, 0, rig.clock.now())
    rig.clock.advance(60)
    _kept_stop(rig, at=200.0)
    _sent_on_backoff(rig, at=200.0)

    reported = rig.worker.take_reported("c1")
    assert userdata.flush_queued("c1", reported=reported) == 0
    assert ("set_user_data", "item", 0, None) not in rig.server.calls
    assert rig.mapping.user_data_of(REF).position_seconds == 200.0
    assert rig.mapping.queued_user_data("c1") == []


def test_a_stop_kept_again_keeps_the_time_of_the_stop():
    rig = Rig()
    _with_userdata(rig)
    _kept_stop(rig)
    stopped = rig.clock.now()
    rig.server.fail_on["report_stop"] = ConnectionLost("still down")
    rig.clock.advance(RETRY_SECONDS)
    rig.run()                                   # the first retry fails: kept again
    assert rig.worker.take_reported("c1") == {}
    _sent_on_backoff(rig, wait=2 * RETRY_SECONDS)            # the doubled backoff
    assert rig.worker.take_reported("c1") == {REF: stopped}


def test_reported_refs_are_taken_per_connection():
    rig = Rig()
    other = ItemRef("c2", "item")
    for ref in (REF, other):
        rig.mapping.put_item(ref, "lib", KREF, "e1", UserData(False, 0, 0.0, None, False),
                             kodi_db="video")
        rig.server.fail_on["report_stop"] = ConnectionLost("down")
        rig.play("plugin://plugin.video.jellybear/play/%s/item" % ref.connection_id,
                 session=RESOLVED.to_json())
        rig.run()
        rig.stop()
        rig.run()
    rig.clock.advance(RETRY_SECONDS)
    rig.run()
    assert list(rig.worker.take_reported("c1")) == [REF]
    assert list(rig.worker.take_reported()) == [other]
    assert rig.worker.take_reported() == {}


def test_pause_resume_and_seek_report_at_once():
    rig = Rig()
    rig.play(PLUGIN + "item", session=RESOLVED.to_json(), time=40.0)
    rig.run()
    rig.player.onPlayBackPaused()
    rig.player.onPlayBackResumed()
    rig.player.onPlayBackSeek(90000, 50000)
    rig.run()
    progress = [b for _, b in rig.server.reports("report_progress")]
    assert [(b["PositionTicks"], b["IsPaused"]) for b in progress] == [
        (400000000, True), (400000000, False), (900000000, False)]


def test_user_data_written_to_kodi_after_stop():
    rig = Rig()
    ud = UserData(False, 0, 0.0, None, False)
    rig.mapping.put_item(REF, "lib", KREF, "e1", ud, kodi_db="video", runtime_seconds=5400.0)
    rig.server.user_datas["item"] = {"Played": True, "PlayCount": 2,
                                     "PlaybackPositionTicks": 0,
                                     "LastPlayedDate": "2026-03-01T20:00:00.0000000Z"}
    rig.play(PLUGIN + "item", session=RESOLVED.to_json(), total=5399.5)
    rig.run()
    rig.stop()
    rig.run()

    played = UserData(True, 2, 0.0, datetime(2026, 3, 1, 20, 0, tzinfo=timezone.utc), False)
    assert rig.signal.user_data == [(KREF, played, 5400.0)]
    assert rig.mapping.user_data_of(REF).play_count == 2
    assert ("set_user_data", 0) in rig.mapping.writes
    assert rig.state.playing is None and not rig.state.video_playing
    assert rig.listener.calls[-1] == ("stopped",)


def test_user_data_after_ended_uses_the_player_runtime_when_none_is_mapped():
    rig = Rig()
    rig.mapping.put_item(REF, "lib", KREF, "e1", UserData(False, 0, 0.0, None, False),
                         kodi_db="video")
    rig.server.user_datas["item"] = {"Played": True, "PlayCount": 1}
    rig.play(PLUGIN + "item", session=RESOLVED.to_json(), total=600.0)
    rig.run()
    rig.player.playing = False
    rig.player.onPlayBackEnded()
    rig.run()
    assert [(k, total) for k, _, total in rig.signal.user_data] == [(KREF, 600.0)]


def test_unmapped_items_get_no_kodi_write():
    rig = Rig()
    rig.play(PLUGIN + "item", session=RESOLVED.to_json())
    rig.run()
    rig.stop()
    rig.run()
    assert rig.reports() == ["report_start", "report_stop"]
    assert rig.signal.user_data == []


def test_no_user_data_write_while_the_stop_report_is_pending():
    rig = Rig()
    rig.mapping.put_item(REF, "lib", KREF, "e1", UserData(False, 0, 0.0, None, False),
                         kodi_db="video")
    rig.server.fail_on["report_stop"] = ConnectionLost("down")
    rig.play(PLUGIN + "item", session=RESOLVED.to_json())
    rig.run()
    rig.stop()
    rig.run()
    assert rig.signal.user_data == []      # the server has not heard of the stop yet
    rig.clock.advance(60)
    rig.run()
    assert rig.reports("report_stop") == ["report_stop", "report_stop"]
    assert len(rig.signal.user_data) == 1


def test_the_worker_survives_a_failing_user_data_read():
    rig = Rig()
    rig.mapping.put_item(REF, "lib", KREF, "e1", UserData(False, 0, 0.0, None, False),
                         kodi_db="video")
    rig.server.fail_on["user_data"] = RuntimeError("boom")
    rig.play(PLUGIN + "item", session=RESOLVED.to_json())
    rig.run()
    rig.stop()
    rig.run()
    rig.play(PLUGIN + "item", session=RESOLVED.to_json())
    rig.run()
    assert rig.reports() == ["report_start", "report_stop", "report_start"]


def test_seconds_since_stop_counts_from_the_stop():
    rig = Rig()
    assert rig.state.seconds_since_stop() > 3600
    rig.play(PLUGIN + "item", session=RESOLVED.to_json())
    rig.run()
    rig.stop()
    rig.run()
    rig.clock.advance(4)
    assert rig.state.seconds_since_stop() == 4


def test_player_getters_survive_kodi_playing_nothing():
    events = queue.Queue()
    player = KodiPlayer(events)
    assert (player.playing_file(), player.session(), player.position(), player.runtime()) == (
        None, None, None, None)
    assert not player.is_playing_video()
    player.onAVStarted()              # Player.OnAVChange after a stop
    assert events.empty()


def _monitor():
    events = queue.Queue()
    return KodiMonitor(events), events


def test_stop_does_not_block_the_callback(monkeypatch):
    # Sleeping in onNotification holds up the callbacks of every other add-on
    # (a skin script waiting for the stop) until the sleep is over.
    sleeps = []
    monkeypatch.setattr(xbmc, "sleep", sleeps.append, raising=False)
    monitor, events = _monitor()
    monitor.onNotification("xbmc", "Player.OnStop", '{"end": false}')
    assert sleeps == []
    assert list(events.queue) == []     # the player callbacks report playback; nobody reads these


def test_monitor_passes_on_what_the_service_needs():
    monitor, events = _monitor()
    for sender, method in (("xbmc", "VideoLibrary.OnUpdate"), ("xbmc", "System.OnWake"),
                           ("xbmc", "VideoLibrary.OnCleanFinished"),
                           ("xbmc", "VideoLibrary.OnRemove"), ("xbmc", "AudioLibrary.OnRemove"),
                           ("xbmc", "Player.OnPlay"), ("plugin.video.jellybear", "Other.sync"),
                           ("xbmc", "VideoLibrary.OnScanFinished"),
                           ("plugin.video.plexkodiconnect", "Other.plex"),
                           ("xbmc", "GUI.OnScreensaverActivated")):
        monitor.onNotification(sender, method, "{}")
    assert [n.method for n in events.queue] == [
        "VideoLibrary.OnUpdate", "System.OnWake", "VideoLibrary.OnCleanFinished",
        "VideoLibrary.OnRemove", "AudioLibrary.OnRemove", "Other.sync"]


def test_monitor_abort_is_kodis():
    monitor, _ = _monitor()
    assert not monitor.abortRequested()
    monitor.aborted = True
    assert monitor.abortRequested()


def test_seek_goes_to_kodi_and_is_harmless_after_a_stop():
    rig = Rig()
    rig.play(PLUGIN + "item", session=RESOLVED.to_json(), time=5.0)
    rig.player.seek(135.5)
    assert rig.player.time == 135.5
    rig.player.playing = False
    rig.player.seekTime = lambda seconds: rig.player._check()
    rig.player.seek(10.0)                   # Kodi raises while nothing plays: dropped
