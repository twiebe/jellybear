from datetime import datetime, timedelta, timezone

import pytest

from fakes import (SERVER_DATE, FakeClock, FakeLibraryStore, FakeMediaServer, FakeSignal,
                   FakeUi, GuardedMapping, http_error, raw_item, server_items, write_items)
from jellybear.app import sync_service
from jellybear.app.sync_service import SyncService
from jellybear.domain.errors import ConnectionLost, ServerRefused
from jellybear.domain.events import Change, ChangeKind
from jellybear.domain.gate import KodiState
from jellybear.domain.model import Connection, ItemRef, Library, LibraryChoice, Mode, UserData
from jellybear.ports.library_store import StoreBusy

CONN = Connection("c1", "srv", "http://jf:8096", "Jelly", "u1", "ann", True, "dev")
MOVIES = Library("lib-m", "Movies", "movies")
SHOWS = Library("lib-s", "Shows", "tvshows")
ELSEWHERE = Library("L9", "Elsewhere", "movies")   # on the server, not synced

WATERMARK = datetime(2026, 2, 1, 12, 0, tzinfo=timezone.utc)


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%S.0000000Z")


def saved(minutes):
    """DateLastSaved ``minutes`` after the watermark (negative: before it)."""
    return iso(WATERMARK + timedelta(minutes=minutes))


def st(**kw):
    base = dict(video_playing=False, playing=None, modal_dialog=False, idle_seconds=0,
                screensaver=False, seconds_since_stop=999.0)
    base.update(kw)
    return KodiState(**base)


def ref(item_id):
    return ItemRef(CONN.id, item_id)


class Rig:
    def __init__(self, libraries=(MOVIES, SHOWS), server=None):
        self.server = server or FakeMediaServer()
        self.server.libs = list(libraries)
        self.store = FakeLibraryStore()
        self.mapping = GuardedMapping(self.store)
        for lib in libraries:
            self.mapping.set_choice(LibraryChoice("srv", lib.id, CONN.id, Mode.SYNC))
            self.mapping.set_watermark(CONN.id, lib.id, WATERMARK)
        self.signal = FakeSignal()
        self.state = st()
        self.clock = FakeClock()
        self.sync = SyncService(CONN, self.server, self.store, self.mapping, self.signal,
                                FakeUi(), lambda: self.state, self.clock)

    def add(self, lib, *raws):
        self.server.raws.setdefault(lib.id, []).extend(raws)

    def seed(self, lib, *raws):
        """Put ``raws`` on the server and write them into Kodi as a sync would."""
        self.add(lib, *raws)
        write_items(self.sync, server_items(raws), lib.id)
        self.server.calls.clear()
        self.server.queries.clear()

    def replace(self, lib, raw):
        raws = self.server.raws[lib.id]
        raws[:] = [r for r in raws if r["Id"] != raw["Id"]] + [raw]

    def remove(self, lib, item_id):
        raws = self.server.raws[lib.id]
        raws[:] = [r for r in raws if r["Id"] != item_id]

    def etag(self, item_id):
        known = self.mapping.get_item(ref(item_id))
        return known[1] if known else None

    def mapped(self):
        return set(self.mapping.items_of(CONN.id))

    def calls(self, name):
        return [c for c in self.server.calls if c[0] == name]


def show(series="s1", season="se1", episodes=("e1",), **extra):
    raws = [raw_item(series, "Series", **extra),
            raw_item(season, "Season", SeriesId=series, IndexNumber=1, **extra)]
    raws += [raw_item(e, "Episode", SeriesId=series, SeasonId=season, ParentIndexNumber=1,
                      IndexNumber=n + 1, **extra)
             for n, e in enumerate(episodes)]
    return raws


@pytest.fixture(autouse=True)
def small_pages(monkeypatch):
    monkeypatch.setattr(sync_service, "PAGE_SIZE", 2)
    monkeypatch.setattr(sync_service, "PLAY_STATE_PAGE", 2)


def test_delta_uses_watermark_minus_5_min():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"), raw_item("m3"))
    rig.replace(MOVIES, raw_item("m1", etag="e2", DateLastSaved=saved(30)))
    rig.replace(MOVIES, raw_item("m3", etag="e2", DateLastSaved=saved(-10)))  # too old
    rig.add(MOVIES, raw_item("m2", DateLastSaved=saved(-3)))   # inside the safety window

    held = rig.sync.catch_up("test")

    assert held == {}
    delta = [q for q in rig.server.queries if q["since"] is not None]
    assert delta and {q["since"] for q in delta} == {WATERMARK - timedelta(minutes=5)}
    assert rig.etag("m1") == "e2"
    assert rig.etag("m2") == "e1"
    assert rig.etag("m3") == "e1"                 # outside the delta, count still matches
    assert rig.calls("id_etags") == []
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE
    assert rig.signal.batches == 1


def test_delta_writes_new_episode_with_its_parents():
    rig = Rig(libraries=(SHOWS,))
    rig.add(SHOWS, *show())
    episode = show(episodes=("e1", "e2"))[-1]
    episode["DateLastSaved"] = saved(1)
    rig.add(SHOWS, episode)

    rig.sync.catch_up("test")

    assert rig.mapped() == {"s1", "se1", "e1", "e2"}   # e1 comes from the count mismatch
    assert rig.store.rows["e2"]["parent"] == rig.mapping.get_item(ref("se1"))[0]


def test_user_data_since_goes_through_apply():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    played = {"Played": True, "PlayCount": 1, "PlaybackPositionTicks": 0}
    rig.replace(MOVIES, raw_item("m1", UserData=played))
    rig.replace(MOVIES, raw_item("m2", UserData={}))   # as mapped: nothing to write

    rig.sync.catch_up("test")

    assert [c[1:] for c in rig.calls("play_states")] == [
        (MOVIES.id, ("Movie",), 0, sync_service.PLAY_STATE_PAGE)]
    assert [(k.kodi_id, ud.played) for k, ud, _ in rig.signal.user_data] == [
        (rig.mapping.get_item(ref("m1"))[0].kodi_id, True)]
    assert rig.mapping.user_data_of(ref("m1")).played is True


def test_play_state_changed_while_kodi_was_off_arrives_at_the_catch_up():
    """Jellyfin 12 filters minDateLastSavedForUser by the item's save date, not by the
    user's play state: the catch-up lists every play state and applies what differs."""
    rig = Rig(libraries=(SHOWS,))
    rig.seed(SHOWS, *show(episodes=("e1", "e2", "e3")))
    rig.sync.catch_up("test")
    played = {"Played": True, "PlayCount": 1, "PlaybackPositionTicks": 0}
    resume = {"Played": False, "PlayCount": 0, "PlaybackPositionTicks": 600 * 10 ** 7}
    for episode in show(episodes=("e1", "e2", "e3"))[2:]:
        state = {"e1": played, "e2": resume}.get(episode["Id"])
        if state:                               # no date of the item changes
            rig.replace(SHOWS, dict(episode, UserData=state))
    rig.signal.user_data.clear()

    rig.sync.catch_up("start")

    names = {rig.mapping.get_item(ref(i))[0].kodi_id: i for i in ("e1", "e2", "e3")}
    assert sorted((names[k.kodi_id], ud.played, ud.position_seconds)
                  for k, ud, _ in rig.signal.user_data) == [
        ("e1", True, 0.0), ("e2", False, 600.0)]   # e3 unchanged: nothing written
    assert rig.mapping.user_data_of(ref("e1")).played is True


def test_user_data_for_a_kodi_row_that_is_gone_does_not_fail_the_catch_up():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"), raw_item("m3"))
    rig.signal.gone = {rig.mapping.get_item(ref("m1"))[0].kodi_id}
    played = {"Played": True, "PlayCount": 1, "PlaybackPositionTicks": 0}
    rig.replace(MOVIES, raw_item("m1", UserData=played))
    rig.replace(MOVIES, raw_item("m2", UserData=played))
    rig.remove(MOVIES, "m3")

    rig.sync.catch_up("test")

    assert rig.mapping.user_data_of(ref("m1")).played is False
    assert rig.mapping.user_data_of(ref("m2")).played is True
    assert rig.mapped() == {"m1", "m2"}                  # step 3 ran: m3 removed
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE


def test_a_refused_delta_page_still_applies_play_states_and_reconciles():
    """One bad item makes the server refuse every listed page holding it (I3)."""
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"), raw_item("m3"))
    played = {"Played": True, "PlayCount": 1, "PlaybackPositionTicks": 0}
    rig.replace(MOVIES, raw_item("m1", UserData=played))
    rig.replace(MOVIES, raw_item("m2", DateLastSaved=saved(2),
                                 UserData=played))
    rig.remove(MOVIES, "m3")
    rig.server.page_errors[0] = http_error(500)
    rig.server.id_errors["m2"] = http_error(500)

    rig.sync.catch_up("test")

    assert rig.mapping.user_data_of(ref("m1")).played is True
    assert rig.mapped() == {"m1", "m2"}                  # step 3 ran: m3 removed
    assert [(f.ref.item_id, f.tries) for f in rig.mapping.failed_items(CONN.id)] == [
        ("m2", 1)]                                       # one try per run, not per step
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE


def test_a_refused_play_state_page_is_skipped_and_fails_the_run():
    """The later pages still arrive; the run fails, so a retry comes; the watermark moves
    (it serves step 1 only)."""
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, *[raw_item("m%d" % i, created="2026-01-0%dT00:00:00Z" % (i + 1))
                       for i in range(5)])
    played = {"Played": True, "PlayCount": 1, "PlaybackPositionTicks": 0}
    for i in range(5):
        rig.replace(MOVIES, raw_item("m%d" % i, created="2026-01-0%dT00:00:00Z" % (i + 1),
                                     UserData=played))
    rig.server.user_page_errors[2] = http_error(500)     # the second page of two items

    rig.sync.catch_up("test")

    assert [i for i in ("m0", "m1", "m2", "m3", "m4")
            if rig.mapping.user_data_of(ref(i)).played] == ["m0", "m1", "m4"]
    assert rig.sync.catch_up_failed and rig.sync.catch_up_pending
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE


def test_idle_catch_up_leaves_play_states_to_the_websocket():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"))

    rig.sync.catch_up("idle")

    assert rig.calls("play_states") == []


def test_socket_down_lists_play_states_every_15_min_only():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"))

    rig.sync.catch_up("socket down")
    rig.clock.advance(2 * 60)
    rig.sync.catch_up("socket down")
    rig.clock.advance(13 * 60)
    rig.sync.catch_up("socket down")
    rig.sync.catch_up("reconnect")

    assert len(rig.calls("play_states")) == 3          # first, 15 min later, reconnect


def test_count_mismatch_triggers_id_etag_diff_and_removes():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"), raw_item("m3"))
    rig.seed(SHOWS, *show(episodes=("e1", "e2")))
    rig.remove(MOVIES, "m3")
    rig.add(MOVIES, raw_item("m4"))        # not in the delta: no DateLastSaved
    rig.replace(MOVIES, raw_item("m2", etag="e2"))
    rig.remove(SHOWS, "e2")

    rig.sync.catch_up("test")

    assert [c[1] for c in rig.calls("id_etags")] == [SHOWS.id]   # movies: 3 against 3
    assert "e2" not in rig.mapped() and "e2" not in rig.store.rows
    assert {"s1", "se1", "e1"} <= rig.mapped()

    rig.remove(MOVIES, "m1")               # now 2 on the server against 3 mapped
    rig.server.calls.clear()
    rig.sync.catch_up("again")

    assert MOVIES.id in [c[1] for c in rig.calls("id_etags")]
    assert rig.mapped() >= {"m2", "m4"}
    assert "m1" not in rig.mapped() and "m3" not in rig.mapped()
    assert "m1" not in rig.store.rows and "m3" not in rig.store.rows
    assert rig.etag("m2") == "e2"          # changed etag found by the diff


def test_count_mismatch_removes_a_series_with_its_children():
    rig = Rig(libraries=(SHOWS,))
    rig.seed(SHOWS, *show(episodes=("e1", "e2")))
    rig.server.raws[SHOWS.id] = []

    rig.sync.catch_up("test")

    assert rig.mapped() == set()
    assert rig.store.rows == {}


def test_watermark_not_advanced_on_connection_lost():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"))
    rig.add(MOVIES, raw_item("m2", DateLastSaved=saved(1)))
    rig.server.fail_on["count"] = ConnectionLost("gone")

    with pytest.raises(ConnectionLost):
        rig.sync.catch_up("test")

    assert rig.calls("count")
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == WATERMARK
    assert "m2" in rig.mapped()            # what was written stays

    rig.sync.catch_up("retry")             # not stuck in "running"
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE


def test_playback_holds_changes_and_keeps_watermark():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"), raw_item("m3"))
    rig.add(MOVIES, raw_item("m2", DateLastSaved=saved(1)))
    rig.remove(MOVIES, "m3")
    rig.add(MOVIES, raw_item("m4"))
    rig.state = st(video_playing=True, playing=ref("other"))

    held = rig.sync.catch_up("test")

    assert held == {ref("m2"): Change(ref("m2"), ChangeKind.UPDATED),
                    ref("m3"): Change(ref("m3"), ChangeKind.REMOVED),
                    ref("m4"): Change(ref("m4"), ChangeKind.UPDATED)}
    assert rig.mapped() == {"m1", "m3"}
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == WATERMARK


def test_failed_run_alone_leaves_catch_up_pending():
    rig = Rig(libraries=(MOVIES,))
    rig.server.fail_on["libraries"] = ConnectionLost("gone")

    with pytest.raises(ConnectionLost):
        rig.sync.catch_up("start")
    assert rig.sync.catch_up_pending

    rig.sync.catch_up("retry")
    assert not rig.sync.catch_up_pending


def test_a_busy_kodi_database_passes_through_and_leaves_the_catch_up_pending():
    """M1: not one library's failure and not an item's: the whole run comes again."""
    rig = Rig(libraries=(MOVIES, SHOWS))
    rig.store.busy.add("m2")
    rig.add(MOVIES, raw_item("m2", DateLastSaved=saved(1)))

    with pytest.raises(StoreBusy):
        rig.sync.catch_up("test")

    assert rig.mapping.failures(CONN.id) == []
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == WATERMARK
    assert rig.sync.catch_up_pending
    rig.store.busy.clear()
    rig.sync.catch_up("again")
    assert "m2" in rig.store.rows and not rig.sync.catch_up_pending


def test_failed_items_are_retried():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"))
    rig.store.broken.add("m2")
    rig.add(MOVIES, raw_item("m2", DateLastSaved=saved(1)))

    rig.sync.catch_up("test")

    assert [r.item_id for r, _ in rig.mapping.failures(CONN.id)] == ["m2"]
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE   # ItemError only
    rig.store.broken.clear()
    rig.server.queries.clear()
    rig.server.calls.clear()
    rig.clock.advance(15 * 60)                      # two tries: the next is due in 15 min

    rig.sync.catch_up("test")

    assert ("m2",) in [q["ids"] for q in rig.server.queries]
    assert rig.calls("id_etags") == []            # the failure knows its library: no listing
    assert "m2" in rig.mapped()
    assert rig.mapping.failures(CONN.id) == []


def test_failure_of_an_item_gone_from_the_server_is_cleared():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"))
    with rig.mapping.batch():
        rig.mapping.fail(ref("gone"), "broken")

    rig.sync.catch_up("test")

    assert rig.mapping.failures(CONN.id) == []


def _two_failing(rig):
    """m2 and m3 failed before; the server answers 500 for any id listing with m3."""
    rig.seed(MOVIES, raw_item("m1"))
    rig.add(MOVIES, raw_item("m2"), raw_item("m3"))
    with rig.mapping.batch():
        rig.mapping.fail(ref("m2"), "broken", name="Title m2", library_id=MOVIES.id)
        rig.mapping.fail(ref("m3"), "broken", name="Title m3", library_id=MOVIES.id)
    rig.server.id_errors["m3"] = http_error(500)


def test_one_item_failing_with_a_server_error_does_not_abort_the_retry():
    rig = Rig(libraries=(MOVIES,))
    _two_failing(rig)
    tries = {f.ref.item_id: f.tries for f in rig.mapping.failed_items(CONN.id)}

    rig.sync.catch_up("test")

    assert "m2" in rig.mapped()
    failed = rig.mapping.failed_items(CONN.id)
    assert [(f.ref.item_id, f.tries, f.name, f.library_id) for f in failed] == [
        ("m3", tries["m3"] + 1, "Title m3", MOVIES.id)]
    assert rig.signal.batches == 1
    assert not rig.sync.catch_up_pending


def test_a_failing_item_gone_from_the_server_is_cleared_when_isolated():
    rig = Rig(libraries=(MOVIES,))
    _two_failing(rig)
    rig.remove(MOVIES, "m2")

    rig.sync.catch_up("test")

    assert [f.ref.item_id for f in rig.mapping.failed_items(CONN.id)] == ["m3"]


def test_connection_lost_in_the_retry_still_ends_the_catch_up():
    rig = Rig(libraries=(MOVIES,))
    _two_failing(rig)
    rig.server.id_errors["m3"] = ConnectionLost("gone")

    with pytest.raises(ConnectionLost):
        rig.sync.catch_up("test")
    assert rig.sync.catch_up_pending


def test_retry_failed_isolates_an_item_with_a_server_error():
    rig = Rig(libraries=(MOVIES,))
    _two_failing(rig)

    assert rig.sync.retry_failed() == (1, 1)
    assert "m2" in rig.mapped()


def test_a_server_error_on_one_listed_item_lets_the_catch_up_finish():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"))
    rig.add(MOVIES, raw_item("m2"), raw_item("m3"))      # not in the delta: the listing finds them
    rig.server.id_errors["m3"] = http_error(500)

    held = rig.sync.catch_up("test")

    assert held == {}
    assert "m2" in rig.mapped() and "m3" not in rig.mapped()
    assert [(f.ref.item_id, f.tries, f.library_id)
            for f in rig.mapping.failed_items(CONN.id)] == [("m3", 1, MOVIES.id)]
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE
    assert not rig.sync.catch_up_pending


def test_a_server_error_on_one_changed_item_lets_the_catch_up_finish():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.server.raws[MOVIES.id] = [raw_item("m1", etag="e2"), raw_item("m2", etag="e2"),
                                  raw_item("m3")]              # count differs: a listing
    rig.server.id_errors["m2"] = http_error(500)

    rig.sync.catch_up("test")

    assert rig.etag("m1") == "e2" and "m3" in rig.mapped()
    assert rig.etag("m2") == "e1"
    assert [(f.ref.item_id, f.tries) for f in rig.mapping.failed_items(CONN.id)] == [
        ("m2", 1)]
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE


def test_a_server_error_in_the_confirm_fetch_keeps_the_item():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"), raw_item("m3"))
    rig.remove(MOVIES, "m2")                                   # gone
    rig.server.id_errors["m3"] = http_error(500)
    real = rig.server.id_etags
    rig.server.id_etags = lambda lib, kinds: {k: v for k, v in real(lib, kinds).items()
                                               if k != "m3"}   # m3 fell between pages

    rig.sync.catch_up("test")

    assert rig.mapped() == {"m1", "m3"}
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE


MOVIES2 = Library("lib-m2", "More movies", "movies")


def test_an_item_moved_to_a_library_reconciled_first_stays():
    rig = Rig(libraries=(MOVIES2, MOVIES))           # the target is reconciled first
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.seed(MOVIES2, raw_item("n1"))
    rig.remove(MOVIES, "m2")
    rig.add(MOVIES2, raw_item("m2"))                 # moved, same etag
    rig.server.ancestors["m2"] = [MOVIES2.id]
    kref = rig.mapping.get_item(ref("m2"))[0]

    rig.sync.catch_up("test")

    assert rig.mapping.libraries_of(CONN.id, ["m2"]) == {"m2": MOVIES2.id}
    assert rig.mapping.get_item(ref("m2"))[0] == kref
    assert rig.store.rows["m2"]["item"].library_id == MOVIES2.id


def test_an_item_in_two_synced_libraries_keeps_its_mapped_one():
    rig = Rig(libraries=(MOVIES2, MOVIES))
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.seed(MOVIES2, raw_item("n1"))
    rig.add(MOVIES2, raw_item("m2"))                 # also listed in the second library
    rig.server.ancestors["m2"] = [MOVIES.id]
    writes = len(rig.store.order)

    for _ in range(2):
        rig.sync.catch_up("test")

    assert rig.mapping.libraries_of(CONN.id, ["m2"]) == {"m2": MOVIES.id}
    assert len(rig.store.order) == writes           # not written back and forth


def test_library_without_watermark_is_left_to_first_sync():
    rig = Rig(libraries=(MOVIES,))
    rig.mapping.set_choice(LibraryChoice("srv", SHOWS.id, CONN.id, Mode.SYNC))
    rig.server.libs.append(SHOWS)
    rig.add(SHOWS, *show())

    rig.sync.catch_up("test")

    assert [q for q in rig.server.queries if q["library"] == SHOWS.id] == []
    assert rig.mapping.watermark(CONN.id, SHOWS.id) is None


def test_abort_between_libraries_keeps_the_rest_of_the_watermarks():
    rig = Rig()
    rig.add(MOVIES, raw_item("m1", DateLastSaved=saved(10)))
    items = rig.server.items

    def items_then_abort(library_id, *a, **kw):
        if library_id == SHOWS.id:
            raise AssertionError("second library fetched after the abort")
        answer = items(library_id, *a, **kw)
        rig.clock.abort = True          # Kodi quits during the first library
        return answer
    rig.server.items = items_then_abort

    rig.sync.catch_up("start")

    assert rig.mapping.watermark(CONN.id, SHOWS.id) == WATERMARK


def _abort_after_first(rig, key):
    """Kodi quits once the first page of the step ``key`` ("since") came."""
    items = rig.server.items
    pages = []

    def items_then_abort(*a, **kw):
        answer = items(*a, **kw)
        if kw.get(key) is not None:
            pages.append(answer)
            rig.clock.abort = True
        return answer
    rig.server.items = items_then_abort
    return pages


def test_abort_after_the_first_delta_page_stops_and_stays_pending():
    rig = Rig(libraries=(MOVIES,))
    rig.add(MOVIES, *[raw_item("m%d" % i, DateLastSaved=saved(10 + i)) for i in range(5)])
    pages = _abort_after_first(rig, "since")

    rig.sync.catch_up("reconnect")

    assert len(pages) == 1                          # pages 2 and 3 are not fetched
    assert len(rig.mapping.items_of(CONN.id, MOVIES.id)) == 2
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == WATERMARK
    assert rig.sync.catch_up_pending


def test_abort_after_the_first_user_data_page_stops_and_stays_pending():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, *[raw_item("m%d" % i) for i in range(5)])
    states = rig.server.play_states
    pages = []

    def states_then_abort(*a, **kw):
        pages.append(states(*a, **kw))
        rig.clock.abort = True
        return pages[-1]
    rig.server.play_states = states_then_abort

    rig.sync.catch_up("reconnect")

    assert len(pages) == 1
    assert rig.calls("id_etags") == [] and rig.calls("count") == []   # no reconcile
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == WATERMARK
    assert rig.sync.catch_up_pending


def test_an_id_missing_from_the_listing_is_removed_only_when_the_server_lost_it():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"), raw_item("m3"))
    rig.remove(MOVIES, "m3")                 # really gone
    listing = rig.server.id_etags

    def listing_skips_m1(library_id, kinds):
        found = listing(library_id, kinds)
        found.pop("m1", None)                # m1 fell between two pages
        return found
    rig.server.id_etags = listing_skips_m1

    rig.sync.catch_up("test")

    assert rig.mapped() == {"m1", "m2"}
    assert "m1" in rig.store.rows and "m3" not in rig.store.rows
    lookups = [q["ids"] for q in rig.server.queries if q["ids"] is not None]
    assert ("m1", "m3") in lookups           # removals are confirmed by id first


# moved items and steady failures

def test_item_moved_to_an_unsynced_library_is_removed():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.remove(MOVIES, "m1")
    rig.server.libs.append(ELSEWHERE)
    rig.server.raws["L9"] = [raw_item("m1")]       # moved into a library we do not sync
    rig.server.ancestors["m1"] = ["L9"]

    rig.sync.catch_up("test")

    lookups = [q["ids"] for q in rig.server.queries if q["ids"] is not None]
    assert ("m1",) in lookups                      # the fetch by id still finds it
    assert rig.calls("ancestor_ids") == [("ancestor_ids", "m1")]
    assert rig.mapped() == {"m2"}
    assert "m1" not in rig.store.rows and "m2" in rig.store.rows


def test_episode_outside_follows_its_series_ancestors():
    rig = Rig(libraries=(SHOWS,))
    raws = show(episodes=("e1", "e2", "e3"))
    rig.seed(SHOWS, *raws)
    rig.server.raws[SHOWS.id] = []
    rig.server.libs.append(ELSEWHERE)
    rig.server.raws["L9"] = raws                    # the whole show moved
    rig.server.ancestors["s1"] = ["L9", "root"]

    rig.sync.catch_up("test")

    assert rig.calls("ancestor_ids") == [("ancestor_ids", "s1")]
    assert rig.mapped() == set()
    assert rig.store.rows == {}


def test_item_still_in_the_library_is_kept():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.server.raws[MOVIES.id].append(raw_item("m3"))   # count mismatch
    # the library is not the first ancestor: only membership counts
    rig.server.ancestors["m1"] = ["folder", MOVIES.id, "root"]
    listing = rig.server.id_etags

    def listing_skips_m1(library_id, kinds):
        found = listing(library_id, kinds)
        found.pop("m1", None)                       # m1 fell between two pages
        return found
    rig.server.id_etags = listing_skips_m1

    rig.sync.catch_up("test")

    assert rig.calls("ancestor_ids") == [("ancestor_ids", "m1")]
    assert rig.mapped() == {"m1", "m2", "m3"}
    assert "m1" in rig.store.rows


def test_a_boxset_returned_by_the_confirm_fetch_stays():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"), raw_item("bs1", "BoxSet"))
    rig.remove(MOVIES, "bs1")
    rig.server.raws["boxsets"] = [raw_item("bs1", "BoxSet")]   # boxsets live elsewhere

    rig.sync.catch_up("test")

    assert rig.calls("ancestor_ids") == []          # R21: only movies and shows
    assert rig.mapped() == {"m1", "bs1"}


def test_steady_failures_do_not_force_an_id_listing():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"))
    rig.add(MOVIES, raw_item("m2"))                 # not in the delta
    rig.store.broken.add("m2")
    with rig.mapping.batch():
        rig.mapping.fail(ref("m2"), "broken", name="Title m2", library_id=MOVIES.id)

    for _ in range(2):
        rig.server.calls.clear()
        rig.clock.advance(15 * 60)                  # the retry is due
        rig.sync.catch_up("test")

        assert rig.calls("id_etags") == []          # 2 on the server = 1 mapped + 1 failing
        assert [r.item_id for r, _ in rig.mapping.failures(CONN.id)] == ["m2"]
    assert rig.mapped() == {"m1"}
    assert rig.mapping.failed_items(CONN.id)[0].tries == 3   # the retry still runs


def test_an_item_without_known_ancestors_is_kept():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.remove(MOVIES, "m1")
    rig.server.raws["L9"] = [raw_item("m1")]
    rig.server.ancestors["m1"] = []                 # no answer: no reason to remove

    rig.sync.catch_up("test")

    assert rig.mapped() == {"m1", "m2"}


def test_ancestors_that_name_no_library_keep_the_item():
    rig = Rig(libraries=(MOVIES,))
    rig.server.libs.append(ELSEWHERE)
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.remove(MOVIES, "m1")
    rig.server.raws["L9"] = [raw_item("m1")]
    # Jellyfin found no user-visible library folder for the item's path
    rig.server.ancestors["m1"] = ["folder", "root"]

    rig.sync.catch_up("test")

    assert rig.mapped() == {"m1", "m2"}
    assert "m1" in rig.store.rows


def test_an_item_in_two_libraries_stays_through_a_listing_gap():
    rig = Rig(libraries=(MOVIES,))
    rig.server.libs.append(ELSEWHERE)
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.server.raws[MOVIES.id].append(raw_item("m3"))   # count mismatch
    rig.server.raws["L9"] = [raw_item("m1")]
    # Ancestors names one library per item (FirstOrDefault over the root folders)
    rig.server.ancestors["m1"] = ["L9", "root"]
    listing = rig.server.id_etags
    listings = []

    def first_listing_skips_m1(library_id, kinds):
        found = listing(library_id, kinds)
        listings.append(library_id)
        if len(listings) == 1:
            found.pop("m1", None)                   # m1 fell between two pages
        return found
    rig.server.id_etags = first_listing_skips_m1

    rig.sync.catch_up("test")

    assert listings == [MOVIES.id, MOVIES.id]       # listed again: a move was suspected
    assert rig.mapped() == {"m1", "m2", "m3"}
    assert "m1" in rig.store.rows


def test_a_moved_item_missing_from_both_listings_is_removed():
    rig = Rig(libraries=(MOVIES,))
    rig.server.libs.append(ELSEWHERE)
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.remove(MOVIES, "m1")
    rig.server.raws["L9"] = [raw_item("m1")]
    rig.server.ancestors["m1"] = ["L9", "root"]

    rig.sync.catch_up("test")

    assert [c[1] for c in rig.calls("id_etags")] == [MOVIES.id, MOVIES.id]
    assert rig.mapped() == {"m2"}


def test_an_ancestor_error_keeps_the_item_for_this_run():
    rig = Rig(libraries=(MOVIES,))
    rig.server.libs.append(ELSEWHERE)
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"), raw_item("m3"))
    for item_id in ("m1", "m3"):
        rig.remove(MOVIES, item_id)
    rig.server.raws["L9"] = [raw_item("m1"), raw_item("m3")]
    rig.server.ancestors["m3"] = ["L9", "root"]
    rig.server.ancestor_errors["m1"] = ServerRefused(404, "404 Not Found")

    rig.sync.catch_up("test")

    assert rig.mapped() == {"m1", "m2"}             # m3 is still checked and removed
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE
    assert not rig.sync.catch_up_pending


def test_a_stale_failure_library_does_not_place_a_moved_item():
    rig = Rig(libraries=(MOVIES,))
    rig.server.libs.append(ELSEWHERE)
    rig.seed(MOVIES, raw_item("m1"))
    with rig.mapping.batch():
        rig.mapping.fail(ref("m2"), "broken", name="Title m2", library_id=MOVIES.id)
    rig.server.raws["L9"] = [raw_item("m2")]       # moved away after it failed

    rig.sync.catch_up("test")

    assert rig.calls("id_etags")                    # 1 on the server, 1 + 1 expected
    assert rig.mapped() == {"m1"}
    assert "m2" not in rig.store.rows
    assert rig.mapping.failures(CONN.id) == []


def test_a_failure_library_places_the_retry_without_a_listing():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"))
    rig.add(MOVIES, raw_item("m2"))                 # not in the delta
    with rig.mapping.batch():
        rig.mapping.fail(ref("m2"), "broken", name="Title m2", library_id=MOVIES.id)

    rig.sync.catch_up("test")

    assert rig.calls("id_etags") == []
    assert set(rig.mapping.items_of(CONN.id, MOVIES.id)) == {"m1", "m2"}
    assert rig.mapping.failures(CONN.id) == []


def test_a_failed_write_records_its_library_and_the_next_catch_up_skips_the_listing():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"))
    rig.store.broken.add("m2")
    rig.add(MOVIES, raw_item("m2", DateLastSaved=saved(30)))   # in the delta, fails to write

    rig.sync.catch_up("test")

    assert [(f.library_id, f.name) for f in rig.mapping.failed_items(CONN.id)] == \
        [(MOVIES.id, "Title m2")]
    rig.server.calls.clear()
    rig.sync.catch_up("test")
    assert rig.calls("id_etags") == []              # 2 on the server = 1 mapped + 1 failing


def test_retry_failed_counts_and_ignores_the_gate_and_clears_v01_rows():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"))
    rig.add(MOVIES, raw_item("m2"), raw_item("m3"))
    rig.store.broken.add("m3")
    with rig.mapping.batch():
        rig.mapping.fail(ref("m2"), "broken", name="Title m2", library_id=MOVIES.id)
        rig.mapping.fail(ref("m3"), "broken", name="Title m3", library_id=MOVIES.id)
        rig.mapping.fail(ref("gone"), "old v0.1 row")      # library_id ''
    rig.state = st(video_playing=True, seconds_since_stop=0.0)

    assert rig.sync.retry_failed() == (1, 1)

    assert [f.ref.item_id for f in rig.mapping.failed_items(CONN.id)] == ["m3"]
    assert "m2" in rig.mapped()


# collections: Jellyfin lists them under a library only for BoxSet alone

def test_a_collection_made_after_the_first_sync_arrives_at_the_next_catch_up():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.add(MOVIES, raw_item("bs1", "BoxSet", DateLastSaved=saved(1)))
    rig.server.children["bs1"] = [raw_item("m1")]

    rig.sync.catch_up("test")

    assert rig.mapped() == {"m1", "m2", "bs1"}
    assert rig.mapping.items_of(CONN.id, MOVIES.id)["bs1"][0].kodi_type == "set"
    assert list(rig.store.rows["bs1"]["members"]) == [rig.mapping.get_item(ref("m1"))[0]]


def test_a_collection_outside_the_delta_arrives_through_its_own_count():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"))
    rig.add(MOVIES, raw_item("bs1", "BoxSet"))      # saved before the watermark

    rig.sync.catch_up("test")

    assert rig.mapped() == {"m1", "bs1"}
    assert rig.calls("id_etags") == [("id_etags", MOVIES.id, ("BoxSet",))]


def test_mapped_collections_and_unchanged_counts_make_no_id_listing():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"), raw_item("bs1", "BoxSet"))

    rig.sync.catch_up("test")

    assert rig.calls("id_etags") == []
    assert sorted(c[2] for c in rig.calls("count")) == [("BoxSet",), ("Movie",)]
    assert rig.mapped() == {"m1", "m2", "bs1"}


def test_a_collection_in_two_libraries_stays_with_the_one_that_mapped_it():
    other = Library("lib-m2", "More movies", "movies")
    rig = Rig(libraries=(MOVIES, other))
    rig.seed(MOVIES, raw_item("m1"), raw_item("bs1", "BoxSet"))
    rig.seed(other, raw_item("m9"))
    rig.add(other, raw_item("bs1", "BoxSet", etag="e2", DateLastSaved=saved(1)))
    rig.replace(MOVIES, raw_item("bs1", "BoxSet", etag="e2", DateLastSaved=saved(1)))

    rig.sync.catch_up("test")

    assert set(rig.mapping.items_of(CONN.id, MOVIES.id)) == {"m1", "bs1"}
    assert set(rig.mapping.items_of(CONN.id, other.id)) == {"m9"}
    assert rig.etag("bs1") == "e2"
    assert not rig.sync.catch_up_pending


# a server error inside a listed page (I3)

def _three_changed(rig):
    """m3 m2 | m1: the delta's second page holds m1 (pages of 2)."""
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"), raw_item("m3"))
    for item_id in ("m1", "m2", "m3"):
        rig.replace(MOVIES, raw_item(item_id, etag="e2", DateLastSaved=saved(1)))
    rig.server.page_errors[2] = http_error(500)


def test_a_5xx_on_a_delta_page_writes_the_readable_items_and_records_the_rest():
    rig = Rig(libraries=(MOVIES,))
    rig.add(MOVIES, raw_item("m0", DateLastSaved=saved(1)))
    _three_changed(rig)                             # m3 m2 | m1 m0
    rig.server.id_errors["m1"] = http_error(500)

    rig.sync.catch_up("test")

    assert [rig.etag(i) for i in ("m0", "m1", "m2", "m3")] == ["e1", "e1", "e2", "e2"]
    failed = rig.mapping.failed_items(CONN.id)
    assert [(f.ref.item_id, f.library_id, f.tries) for f in failed] == [("m1", MOVIES.id, 1)]
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE


def test_a_delta_page_whose_ids_fail_too_keeps_the_watermark():
    rig = Rig(libraries=(MOVIES,))
    _three_changed(rig)
    rig.server.fail_on["page_ids"] = http_error(500)

    rig.sync.catch_up("test")

    assert [rig.etag(i) for i in ("m1", "m2", "m3")] == ["e1", "e2", "e2"]
    assert rig.mapping.failed_items(CONN.id) == []
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == WATERMARK   # m1 is not done


# one library's failure leaves the others to finish

def test_one_library_failing_lets_the_next_library_catch_up():
    rig = Rig(libraries=(MOVIES, SHOWS))
    rig.seed(MOVIES, raw_item("m1"))
    rig.seed(SHOWS, *show())
    rig.add(SHOWS, *show("s2", "se2", ("e9",), DateLastSaved=saved(1)))
    rig.server.fail_on["count"] = http_error(500)   # the movies' reconcile

    held = rig.sync.catch_up("test")

    assert held == {}
    assert {"s2", "se2", "e9"} <= rig.mapped()
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == WATERMARK      # retried
    assert rig.mapping.watermark(CONN.id, SHOWS.id) == SERVER_DATE
    assert rig.sync.catch_up_pending and rig.sync.catch_up_failed

    rig.sync.catch_up("again")

    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE
    assert not rig.sync.catch_up_pending and not rig.sync.catch_up_failed


def test_a_failing_library_leaves_one_run_and_the_catch_up_pending():
    rig = Rig(libraries=(MOVIES,))
    rig.seed(MOVIES, raw_item("m1"))
    rig.server.fail_on["count"] = http_error(500)

    rig.sync.catch_up("test")

    assert len(rig.calls("libraries")) == 1
    assert rig.sync.catch_up_pending


# the retry of failed items backs off with their tries (M10)

def _failing_twice(rig):
    """m2 failed twice, the last time now."""
    rig.seed(MOVIES, raw_item("m1"))
    rig.add(MOVIES, raw_item("m2"))
    with rig.mapping.batch():
        for _ in range(2):
            rig.mapping.fail(ref("m2"), "500 error", name="Title m2", library_id=MOVIES.id,
                             at=rig.clock.now())


def test_a_failed_item_is_retried_only_when_its_time_is_due():
    rig = Rig(libraries=(MOVIES,))
    _failing_twice(rig)

    rig.clock.advance(14 * 60)
    rig.sync.catch_up("test")
    assert "m2" not in rig.mapped()
    assert not [q for q in rig.server.queries if q["ids"] and "m2" in q["ids"]]

    rig.clock.advance(60)
    rig.sync.catch_up("test")
    assert "m2" in rig.mapped()
    assert rig.mapping.failed_items(CONN.id) == []


def test_retry_failed_from_the_root_retries_all_at_once():
    rig = Rig(libraries=(MOVIES,))
    _failing_twice(rig)

    assert rig.sync.retry_failed() == (1, 0)
    assert "m2" in rig.mapped()


def test_a_retry_that_fails_again_counts_the_try_at_the_sync_clock():
    rig = Rig(libraries=(MOVIES,))
    _failing_twice(rig)
    rig.server.id_errors["m2"] = http_error(500)
    rig.clock.advance(15 * 60)

    rig.sync.catch_up("test")

    failed = rig.mapping.failed_items(CONN.id)[0]
    assert (failed.tries, failed.last_try) == (3, rig.clock.now())


def test_a_collection_shared_with_another_library_lists_once():
    other = Library("lib-m2", "More movies", "movies")
    rig = Rig(libraries=(MOVIES, other))
    rig.seed(MOVIES, raw_item("m1"), raw_item("bs1", "BoxSet"))
    rig.seed(other, raw_item("m9"), raw_item("bs2", "BoxSet"))
    rig.add(other, raw_item("bs1", "BoxSet"))       # bs1 holds a movie of each

    rig.sync.catch_up("test")
    assert rig.calls("id_etags") == [("id_etags", other.id, ("BoxSet",))]
    rig.server.calls.clear()

    rig.sync.catch_up("test")

    assert rig.calls("id_etags") == []
    assert set(rig.mapping.items_of(CONN.id, other.id)) == {"m9", "bs2"}


def test_catch_up_line_names_the_connection(monkeypatch):
    rig = Rig()
    lines = []
    monkeypatch.setattr(sync_service.LOG, "info", lambda fmt, *a: lines.append(fmt % a))
    rig.sync.catch_up("reconnect")
    assert "catch-up (reconnect) of c1" in lines
