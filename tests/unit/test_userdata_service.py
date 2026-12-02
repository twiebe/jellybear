"""What the user changes in Kodi's library goes to the server: a reset resume point and the
watched state. Ported from jellyfin-kodi tests/test_resume_reset.py."""
from datetime import timedelta

import pytest

from jellybear.adapters.mapping.store import SqliteMappingStore
from jellybear.app.playback_reporter import PlaybackState
from jellybear.app.userdata_service import QUIET_SECONDS, UserDataService
from jellybear.domain.errors import AuthRejected, ConnectionLost, ServerRefused
from jellybear.domain.model import Connection, ItemRef, KodiRef, QueuedUserData, UserData
from fakes import FakeClock, FakeMediaServer, FakeSignal, GuardedMapping

MOVIE = ItemRef("c1", "abc")
MOVIE_KREF = KodiRef("movie", 7, 70, 700)
MVIDEO = ItemRef("c1", "mv1")
MVIDEO_KREF = KodiRef("musicvideo", 5, 50, 500)
STARTED = UserData(False, 0, 300.0, None, False)      # the server's resume point: 300 s
WATCHED = UserData(True, 1, 0.0, None, False)


class _Store:
    in_transaction = False


class EchoSignal(FakeSignal):
    def __init__(self):
        super().__init__()
        self.echoes = set()

    def is_echo(self, kodi_type, kodi_id):
        if (kodi_type, kodi_id) in self.echoes:
            self.echoes.discard((kodi_type, kodi_id))
            return True
        return False


class Kodi:
    """Kodi's JSON-RPC: details of movie 7 and episodes 20-29; ``resume``/``playcount`` of each."""

    def __init__(self):
        self.resume = {}
        self.playcount = {}
        self.calls = []

    def __call__(self, method, **params):
        self.calls.append((method, params))
        media = method[len("VideoLibrary.Get"):-len("Details")].lower()
        kodi_id = params[media + "id"]
        return {media + "details": {
            "resume": {"position": self.resume.get(kodi_id, 0.0), "total": 600.0},
            "playcount": self.playcount.get(kodi_id, 0)}}


class Rig:
    def __init__(self):
        self.clock = FakeClock()
        self.server = FakeMediaServer()
        self.mapping = GuardedMapping(_Store())
        self.signal = EchoSignal()
        self.kodi = Kodi()
        self.state = PlaybackState(self.clock)
        self.service = UserDataService(self.mapping, lambda cid: self.server, self.signal,
                                       self.kodi, clock=self.clock,
                                       played_lately=self.state.played_lately)
        self.mapping.put_item(MOVIE, "lib", MOVIE_KREF, "e1", STARTED, kodi_db="video")
        self.mapping.put_item(MVIDEO, "mvlib", MVIDEO_KREF, "e1", STARTED, kodi_db="video")
        for n in range(20, 30):
            self.mapping.put_item(ItemRef("c1", "ep%s" % n), "lib",
                                  KodiRef("episode", n, n * 10, 200), "e1", STARTED,
                                  kodi_db="video")

    def update(self, data):
        self.service.on_kodi_update(data)

    def settle(self):
        """The service loop ticks on until Kodi has been quiet long enough."""
        self.clock.advance(QUIET_SECONDS)
        self.service.tick()

    def sent(self):
        return [c for c in self.server.calls if c[0] in ("set_user_data", "unmark_played")]


@pytest.fixture
def rig():
    return Rig()


def _http_error(status):
    return ServerRefused(status, "%s refused" % status)


def test_a_reset_resume_point_goes_to_the_server(rig):
    rig.update({"id": 7, "type": "movie"})
    rig.settle()
    assert rig.sent() == [("set_user_data", "abc", 0, None)]
    # the next compare knows the server has no resume point any more
    assert rig.mapping.user_data_of(MOVIE).position_seconds == 0.0
    rig.update({"id": 7, "type": "movie"})
    rig.settle()
    assert len(rig.sent()) == 1


def test_musicvideo_resume_reset_goes_to_the_server(rig):
    rig.update({"item": {"type": "musicvideo", "id": 5}})
    rig.settle()
    assert rig.sent() == [("set_user_data", "mv1", 0, None)]
    assert rig.kodi.calls == [("VideoLibrary.GetMusicVideoDetails", {
        "musicvideoid": 5, "properties": rig.kodi.calls[0][1]["properties"]})]
    assert rig.mapping.user_data_of(MVIDEO).position_seconds == 0.0


def test_musicvideo_echo_is_dropped(rig):
    rig.signal.echoes.add(("musicvideo", 5))
    rig.update({"item": {"type": "musicvideo", "id": 5}})
    rig.settle()
    assert rig.sent() == []


def test_musicvideo_reset_queued_while_down(rig):
    rig.server.fail_on["set_user_data"] = ConnectionLost("offline")
    rig.update({"item": {"type": "musicvideo", "id": 5}})
    rig.settle()
    assert rig.mapping.queued_user_data("c1") == [
        QueuedUserData(MVIDEO, None, 0, rig.clock.now())]
    rig.server.user_datas["mv1"] = {"LastPlayedDate": _later(-3600)}
    assert rig.service.flush_queued("c1") == 1
    assert ("set_user_data", "mv1", 0, None) in rig.server.calls
    assert rig.mapping.queued_user_data("c1") == []


def test_foreign_musicvideo_update_ignored(rig):
    rig.update({"item": {"type": "musicvideo", "id": 99}})
    rig.settle()
    assert rig.server.calls == []
    assert rig.mapping.queued_user_data("c1") == []


def test_the_item_form_without_a_play_count_is_a_reset_too(rig):
    rig.update({"item": {"id": 7, "type": "movie"}})
    rig.settle()
    assert rig.sent() == [("set_user_data", "abc", 0, None)]


def test_the_monitor_callback_does_not_wait_for_the_server(rig):
    rig.update({"id": 7, "type": "movie"})
    assert rig.server.calls == [] and rig.kodi.calls == []
    rig.settle()
    assert rig.sent() == [("set_user_data", "abc", 0, None)]


def test_kodi_is_asked_after_its_transaction(rig):
    # A season's reset is announced per episode before Kodi commits it: the old resume point
    # is still there when the announcement comes
    rig.kodi.resume[21] = 290.0
    rig.update({"id": 21, "type": "episode"})
    rig.service.tick()                      # not quiet yet: Kodi is not asked
    assert rig.kodi.calls == []
    rig.kodi.resume[21] = 0.0
    rig.settle()
    assert rig.sent() == [("set_user_data", "ep21", 0, None)]


def test_announcements_keep_the_quiet_period_going(rig):
    for n in range(20, 26):
        rig.clock.advance(QUIET_SECONDS / 2)
        rig.update({"item": {"id": n, "type": "episode"}})
        rig.service.tick()
    assert rig.kodi.calls == []
    rig.settle()
    assert sorted(c[1] for c in rig.sent()) == ["ep%s" % n for n in range(20, 26)]


def test_a_scan_s_updates_are_left_alone(rig):
    rig.update({"item": {"id": 7, "type": "movie"}, "transaction": True})
    rig.settle()
    assert rig.kodi.calls == [] and rig.sent() == []


def test_nothing_is_sent_when_the_server_has_no_resume_point_either(rig):
    # e.g. edited details of a movie nobody started
    rig.mapping.set_user_data(MOVIE, UserData(False, 0, 0.0, None, False))
    rig.update({"id": 7, "type": "movie"})
    rig.settle()
    assert rig.sent() == []


def test_a_resume_point_kodi_still_has_is_not_sent(rig):
    # Kodi's own resume point after a playback, or edited details of a started movie: the
    # server knows it from the playback report or the sync, Kodi's value is shifted by the
    # jump back
    rig.kodi.resume[7] = 290.0
    rig.update({"id": 7, "type": "movie"})
    rig.settle()
    assert rig.sent() == []


def test_our_own_echo_is_not_sent_back(rig):
    rig.signal.echoes.add(("movie", 7))
    rig.update({"item": {"id": 7, "type": "movie"}, "playcount": 1})
    rig.settle()
    assert rig.kodi.calls == [] and rig.sent() == []


def test_our_own_playback_is_left_to_the_playback_report(rig):
    rig.state.playing = MOVIE
    rig.update({"id": 7, "type": "movie"})
    rig.settle()
    assert rig.sent() == []
    # and for a while after its stop, when Kodi saves its own play state
    rig.state.note_own(MOVIE)
    rig.state.playing = None
    rig.update({"item": {"id": 7, "type": "movie"}, "playcount": 1})
    rig.settle()
    assert rig.sent() == []


def test_items_of_other_sources_and_other_types_are_left_alone(rig):
    rig.update({"id": 8, "type": "movie"})
    rig.update({"id": 7, "type": "tvshow"})
    rig.settle()
    assert rig.sent() == [] and rig.kodi.calls == []



def test_an_update_of_a_row_kodi_gave_to_another_source_sends_nothing(rig):
    """I4: the mapped movie's row was removed in Kodi and its id reused (PlexKodiConnect):
    the user's change there is not ours to send, and the mapping row counts as drift."""
    rig.signal.owners[("movie", 7)] = None
    rig.kodi.playcount[7] = 1
    rig.update({"item": {"id": 7, "type": "movie"}, "playcount": 1})
    rig.settle()
    assert rig.server.calls == [] and rig.kodi.calls == []
    assert rig.mapping.queued_user_data("c1") == []
    assert rig.mapping.user_data_of(MOVIE) == STARTED
    assert rig.signal.take_drift() is True


def test_two_mapping_rows_on_one_kodi_row_send_the_owner_s_change_only(rig):
    """The file decides which mapped item owns the row; ref_for_kodi would pick "abc"."""
    newer = ItemRef("c1", "zzz")
    rig.mapping.put_item(newer, "lib", MOVIE_KREF, "e1", STARTED, kodi_db="video")
    rig.signal.owners[("movie", 7)] = newer
    rig.update({"id": 7, "type": "movie"})
    rig.settle()
    assert rig.sent() == [("set_user_data", "zzz", 0, None)]
    assert rig.mapping.user_data_of(MOVIE) == STARTED
    assert rig.signal.take_drift() is True      # "abc" names a row not its own

def test_a_play_count_still_sets_the_watched_state(rig):
    rig.mapping.set_user_data(MOVIE, WATCHED)
    rig.update({"item": {"id": 7, "type": "movie"}, "playcount": 0})
    rig.settle()
    assert rig.sent() == [("set_user_data", "abc", 0, False)]
    assert rig.mapping.user_data_of(MOVIE).played is False


def test_marked_watched_in_kodi_goes_to_the_server(rig):
    rig.kodi.playcount[7] = 1
    rig.update({"item": {"id": 7, "type": "movie"}, "playcount": 1})
    rig.settle()
    assert rig.sent() == [("set_user_data", "abc", 0, True)]
    ud = rig.mapping.user_data_of(MOVIE)
    assert (ud.played, ud.play_count, ud.position_seconds) == (True, 1, 0.0)


@pytest.mark.parametrize("data", (None, {}, {"type": "movie"}, {"item": None}, "text",
                                  {"id": "x", "type": "movie"}))
def test_invalid_updates_are_dropped(rig, data):
    rig.update(data)
    rig.settle()
    assert rig.sent() == [] and rig.kodi.calls == []


@pytest.mark.parametrize("error", (_http_error(400), ValueError("broken")))
def test_a_refused_reset_is_logged_not_raised(rig, error):
    rig.server.fail_on["set_user_data"] = error
    rig.update({"id": 7, "type": "movie"})
    rig.settle()
    assert rig.sent() == [("set_user_data", "abc", 0, None)]
    # the server still has its resume point: the next reset tries again
    assert rig.mapping.user_data_of(MOVIE).position_seconds == 300.0
    assert rig.mapping.queued_user_data("c1") == []


def _down(rig, error=None):
    """A reset of MOVIE while the server is unreachable: it waits in the queue."""
    rig.server.fail_on["set_user_data"] = error or ConnectionLost("offline")
    rig.update({"id": 7, "type": "movie"})
    rig.settle()
    assert len(rig.mapping.queued_user_data("c1")) == 1
    rig.server.calls.clear()


def _later(seconds):
    return (FakeClock().now() + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.0000000Z")


@pytest.mark.parametrize("error", (ConnectionLost("offline"), AuthRejected("401"),
                                   _http_error(500), _http_error(503)))
def test_reset_while_server_down_is_queued(rig, error):
    rig.server.fail_on["set_user_data"] = error
    rig.update({"id": 7, "type": "movie"})
    rig.settle()
    assert rig.sent() == [("set_user_data", "abc", 0, None)]
    # R24: Kodi's clock
    assert rig.mapping.queued_user_data("c1") == [
        QueuedUserData(MOVIE, None, 0, rig.clock.now())]
    # the local state is the reset: a catch-up sees no difference, the queue protects it
    assert rig.mapping.user_data_of(MOVIE).position_seconds == 0.0


def test_a_watched_state_while_server_down_is_queued_with_its_play_count(rig):
    rig.kodi.playcount[7] = 1
    rig.server.fail_on["set_user_data"] = ConnectionLost("offline")
    rig.update({"item": {"id": 7, "type": "movie"}, "playcount": 1})
    rig.settle()
    assert rig.mapping.queued_user_data("c1") == [
        QueuedUserData(MOVIE, True, 1, rig.clock.now())]
    ud = rig.mapping.user_data_of(MOVIE)
    assert (ud.played, ud.play_count, ud.position_seconds) == (True, 1, 0.0)


def test_a_queued_reset_is_sent_by_the_flush(rig):
    _down(rig)
    rig.server.user_datas["abc"] = {"LastPlayedDate": _later(-3600)}   # before the reset
    assert rig.service.flush_queued("c1") == 1
    assert rig.server.calls == [("user_data", "abc"), ("set_user_data", "abc", 0, None)]
    assert rig.mapping.queued_user_data("c1") == []
    assert rig.service.flush_queued("c1") == 0
    assert len(rig.server.calls) == 2


def test_queued_reset_dropped_when_played_elsewhere_later(rig):
    _down(rig)
    rig.clock.advance(600)
    # played on another device after the reset: that newer state wins (Review Focus 4)
    rig.server.user_datas["abc"] = {"LastPlayedDate": _later(300),
                                    "PlaybackPositionTicks": 1200 * 10 ** 7}
    assert rig.service.flush_queued("c1") == 0
    assert rig.server.calls == [("user_data", "abc")]
    assert rig.mapping.queued_user_data("c1") == []


@pytest.mark.parametrize("status", (403, 404))
def test_refused_queued_reset_uses_the_played_route_and_is_dropped(rig, status):
    _down(rig)
    rig.server.fail_on["set_user_data"] = _http_error(status)
    assert rig.service.flush_queued("c1") == 1
    assert rig.sent() == [("set_user_data", "abc", 0, None), ("unmark_played", "abc")]
    assert rig.mapping.queued_user_data("c1") == []


def test_a_queued_entry_the_server_refuses_otherwise_is_dropped(rig):
    _down(rig)
    rig.server.fail_on["set_user_data"] = _http_error(400)
    assert rig.service.flush_queued("c1") == 0
    assert rig.mapping.queued_user_data("c1") == []


def test_a_reset_played_elsewhere_brings_that_play_state_to_kodi(rig):
    # the websocket's user data of this item was skipped while the reset waited: the newer
    # state the flush read is applied here as an incoming change would be
    _down(rig)
    rig.clock.advance(600)
    rig.server.user_datas["abc"] = {"LastPlayedDate": _later(300), "PlayCount": 0,
                                    "PlaybackPositionTicks": 1200 * 10 ** 7}
    rig.service.flush_queued("c1")
    assert [(k, ud.position_seconds) for k, ud, _ in rig.signal.user_data] == [
        (MOVIE_KREF, 1200.0)]
    assert rig.mapping.user_data_of(MOVIE).position_seconds == 1200.0


def test_a_reset_played_elsewhere_while_it_plays_here_is_left_to_the_playback(rig):
    _down(rig)
    rig.server.user_datas["abc"] = {"LastPlayedDate": _later(300),
                                    "PlaybackPositionTicks": 1200 * 10 ** 7}
    rig.state.playing = MOVIE
    rig.service.flush_queued("c1")
    assert rig.signal.user_data == []
    assert rig.mapping.queued_user_data("c1") == []


def test_our_own_kept_stop_report_does_not_count_as_played_elsewhere(rig):
    # the stop report was kept, then the user reset the resume point. flush_kept sent the
    # report just now: its LastPlayedDate is ours and older than the reset
    _down(rig)
    stopped = UserData(False, 0, 500.0, None, False)
    rig.mapping.set_user_data(MOVIE, stopped)       # what the kept report's delivery wrote
    rig.server.user_datas["abc"] = {"LastPlayedDate": _later(300),
                                    "PlaybackPositionTicks": 500 * 10 ** 7}
    reported = {MOVIE: rig.clock.now() - timedelta(seconds=60)}     # stopped before the reset
    assert rig.service.flush_queued("c1", reported=reported) == 1
    assert rig.sent() == [("set_user_data", "abc", 0, None)]
    assert ("user_data", "abc") not in rig.server.calls
    # the delivery of the report put its position into Kodi: the reset goes back there
    assert [(k, ud.position_seconds) for k, ud, _ in rig.signal.user_data] == [
        (MOVIE_KREF, 0.0)]
    assert rig.mapping.user_data_of(MOVIE).position_seconds == 0.0


def test_our_kept_stop_report_after_the_reset_counts_as_a_newer_play(rig):
    _down(rig)
    rig.server.user_datas["abc"] = {"LastPlayedDate": _later(300),
                                    "PlaybackPositionTicks": 500 * 10 ** 7}
    reported = {MOVIE: rig.clock.now() + timedelta(seconds=60)}     # stopped after it
    assert rig.service.flush_queued("c1", reported=reported) == 0
    assert rig.sent() == []
    assert rig.mapping.user_data_of(MOVIE).position_seconds == 500.0
    assert rig.mapping.queued_user_data("c1") == []


def test_a_queued_entry_of_an_item_removed_meanwhile_is_dropped_unsent(rig):
    _down(rig)
    rig.mapping.drop_item(MOVIE)
    rig.server.fail_on["user_data"] = _http_error(404)
    assert rig.service.flush_queued("c1") == 0
    assert rig.server.calls == []
    assert rig.mapping.queued_user_data("c1") == []


def test_a_kodi_row_gone_while_played_elsewhere_drops_the_entry(rig):
    """The user removed the movie in Kodi: the newer play state finds no row there."""
    _down(rig)
    rig.clock.advance(600)
    rig.server.user_datas["abc"] = {"LastPlayedDate": _later(300),
                                    "PlaybackPositionTicks": 1200 * 10 ** 7}
    rig.signal.gone = {MOVIE_KREF.kodi_id}
    assert rig.service.flush_queued("c1") == 0
    assert rig.mapping.queued_user_data("c1") == []
    assert rig.mapping.user_data_of(MOVIE).position_seconds == 0.0      # left as it was



def test_a_newer_play_state_is_not_written_on_a_row_kodi_gave_away(rig):
    _down(rig)
    rig.clock.advance(600)
    rig.server.user_datas["abc"] = {"LastPlayedDate": _later(300),
                                    "PlaybackPositionTicks": 1200 * 10 ** 7}
    rig.signal.owners[("movie", 7)] = None
    assert rig.service.flush_queued("c1") == 0
    assert rig.signal.user_data == []
    assert rig.mapping.user_data_of(MOVIE).position_seconds == 0.0      # left as it was
    assert rig.signal.take_drift() is True

def test_a_kodi_row_gone_after_delivery_is_not_sent_again(rig):
    _down(rig)
    rig.mapping.set_user_data(MOVIE, UserData(False, 0, 500.0, None, False))
    rig.signal.gone = {MOVIE_KREF.kodi_id}
    reported = {MOVIE: rig.clock.now() - timedelta(seconds=60)}
    assert rig.service.flush_queued("c1", reported=reported) == 1
    assert rig.mapping.queued_user_data("c1") == []
    rig.server.calls.clear()
    assert rig.service.flush_queued("c1") == 0
    assert rig.sent() == []


@pytest.mark.parametrize("call", ("user_data", "set_user_data"))
def test_a_local_error_keeps_the_queued_entry(rig, call):
    _down(rig)
    rig.server.fail_on[call] = ValueError("a bug of ours")
    assert rig.service.flush_queued("c1") == 0
    assert len(rig.mapping.queued_user_data("c1")) == 1
    assert rig.service.flush_queued("c1") == 1


@pytest.mark.parametrize("error", (ConnectionLost("offline"), _http_error(502)))
def test_a_lost_server_stops_the_flush_and_keeps_the_rest(rig, error):
    for n in (20, 21, 22):
        rig.server.fail_on["set_user_data"] = ConnectionLost("offline")
        rig.update({"id": n, "type": "episode"})
        rig.settle()
    assert [q.ref.item_id for q in rig.mapping.queued_user_data("c1")] == ["ep20", "ep21",
                                                                           "ep22"]
    rig.server.calls.clear()
    # ep20 goes, ep21 meets the lost server: ep21 and ep22 stay for the next flush
    rig.server.fail[3] = error
    assert rig.service.flush_queued("c1") == 1
    assert [c[:2] for c in rig.server.calls] == [("user_data", "ep20"),
                                                 ("set_user_data", "ep20"),
                                                 ("user_data", "ep21")]
    assert [q.ref.item_id for q in rig.mapping.queued_user_data("c1")] == ["ep21", "ep22"]


def test_a_change_the_server_gets_replaces_the_queued_one(rig):
    _down(rig)
    rig.kodi.playcount[7] = 1
    rig.update({"item": {"id": 7, "type": "movie"}, "playcount": 1})
    rig.settle()
    assert rig.sent() == [("set_user_data", "abc", 0, True)]
    assert rig.mapping.queued_user_data("c1") == []


def test_queued_entries_survive_a_restart(tmp_path):
    path = str(tmp_path / "jellybear.db")
    clock, server, kodi = FakeClock(), FakeMediaServer(), Kodi()
    server.fail_on["set_user_data"] = ConnectionLost("offline")

    def service(mapping):
        return UserDataService(mapping, lambda cid: server, EchoSignal(), kodi, clock=clock,
                               played_lately=lambda ref: False)

    mapping = SqliteMappingStore(path)
    mapping.save_connection(Connection("c1", "srv", "http://jf:8096", "Jelly", "u1", "ann",
                                       True, "dev"))
    mapping.put_item(MOVIE, "lib", MOVIE_KREF, "e1", STARTED, kodi_db="video")
    first = service(mapping)
    first.on_kodi_update({"id": 7, "type": "movie"})
    clock.advance(QUIET_SECONDS)
    first.tick()
    mapping.close()

    mapping = SqliteMappingStore(path)
    server.calls.clear()
    assert service(mapping).flush_queued() == 1
    assert server.calls[-1] == ("set_user_data", "abc", 0, None)
    assert mapping.queued_user_data("c1") == []
    mapping.close()


@pytest.mark.parametrize("status", (403, 404))
def test_a_refused_user_data_route_marks_it_played_again(rig, status):
    # 403: a user without "EnableUserPreferenceAccess"; 404: no user data route. Here the
    # fallback is unmark_played: it removes the watched state and the resume point with it.
    rig.mapping.set_user_data(MOVIE, UserData(True, 1, 300.0, None, False))
    rig.server.fail_on["set_user_data"] = _http_error(status)
    rig.update({"item": {"id": 7, "type": "movie"}, "playcount": 0})
    rig.settle()
    assert rig.sent() == [("set_user_data", "abc", 0, False), ("unmark_played", "abc")]
    ud = rig.mapping.user_data_of(MOVIE)
    assert (ud.played, ud.position_seconds) == (False, 0.0)


@pytest.mark.parametrize("status", (403, 404))
def test_a_refused_reset_of_an_unwatched_item_goes_over_the_played_route(rig, status):
    # the fork's (False, "DELETE"): unwatched stays unwatched, the resume point goes
    rig.server.fail_on["set_user_data"] = _http_error(status)
    rig.update({"id": 7, "type": "movie"})
    rig.settle()
    assert rig.sent() == [("set_user_data", "abc", 0, None), ("unmark_played", "abc")]
    ud = rig.mapping.user_data_of(MOVIE)
    assert (ud.played, ud.position_seconds) == (False, 0.0)


@pytest.mark.parametrize("status", (403, 404))
def test_a_refused_reset_of_a_watched_item_is_logged_only(rig, status):
    # it would need mark_played; unmark_played would lose the watched state
    rig.mapping.set_user_data(MOVIE, UserData(True, 1, 300.0, None, False))
    rig.kodi.playcount[7] = 1
    rig.server.fail_on["set_user_data"] = _http_error(status)
    rig.update({"id": 7, "type": "movie"})
    rig.settle()
    assert rig.sent() == [("set_user_data", "abc", 0, None)]
    ud = rig.mapping.user_data_of(MOVIE)
    assert (ud.played, ud.position_seconds) == (True, 300.0)


def test_a_failed_reset_leaves_the_other_episodes_to_go(rig):
    rig.server.fail[1] = ValueError("broken")
    for n in (20, 21, 22):
        rig.update({"id": n, "type": "episode"})
    rig.settle()
    assert [c[1] for c in rig.sent()] == ["ep20", "ep21", "ep22"]


def test_the_worker_survives_anything(rig, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("broken")

    rig.update({"id": 7, "type": "movie"})
    monkeypatch.setattr(rig.mapping, "refs_for_kodi", broken)
    rig.settle()                            # logged, not raised
    monkeypatch.undo()
    rig.settle()
    assert rig.sent() == []                 # the broken batch is gone, not retried forever
    rig.update({"id": 7, "type": "movie"})
    rig.settle()
    assert rig.sent() == [("set_user_data", "abc", 0, None)]
