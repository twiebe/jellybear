import dataclasses
from datetime import datetime, timezone

import pytest

from fakes import (FakeClock, FakeLibraryStore, FakeMediaServer, FakeSignal, FakeUi,
                   GuardedMapping, http_error, raw_item, server_items, write_items)
from jellybear.app import sync_service
from jellybear.app.event_buffer import EventBuffer
from jellybear.app.sync_service import SyncService
from jellybear.domain.errors import ConnectionLost
from jellybear.domain.events import Change, ChangeKind
from jellybear.domain.gate import KodiState
from jellybear.domain.model import Connection, ItemRef, Library, LibraryChoice, Mode, UserData

CONN = Connection("c1", "srv", "http://jf:8096", "Jelly", "u1", "ann", True, "dev")
MOVIES = Library("lib-m", "Movies", "movies")
SHOWS = Library("lib-s", "Shows", "tvshows")
OTHER = Library("lib-o", "Home videos", "movies")   # on the server, not synced

PLAYED = UserData(True, 1, 0.0, datetime(2026, 2, 1, tzinfo=timezone.utc), False)
HALF = UserData(False, 0, 1800.0, None, False)


def st(**kw):
    base = dict(video_playing=False, playing=None, modal_dialog=False, idle_seconds=0,
                screensaver=False, seconds_since_stop=999.0)
    base.update(kw)
    return KodiState(**base)


def ref(item_id):
    return ItemRef(CONN.id, item_id)


def updated(*ids):
    return {ref(i): Change(ref(i), ChangeKind.UPDATED) for i in ids}


def removed(*ids):
    return {ref(i): Change(ref(i), ChangeKind.REMOVED) for i in ids}


def user(item_id, ud):
    return {ref(item_id): Change(ref(item_id), ChangeKind.USERDATA, ud)}


class Rig:
    def __init__(self):
        self.server = FakeMediaServer()
        self.server.libs = [MOVIES, SHOWS, OTHER]
        self.store = FakeLibraryStore()
        self.mapping = GuardedMapping(self.store)
        for lib in (MOVIES, SHOWS):
            self.mapping.set_choice(LibraryChoice("srv", lib.id, CONN.id, Mode.SYNC))
        self.signal = FakeSignal()
        self.clock = FakeClock()
        self.state = st()
        self.sync = SyncService(CONN, self.server, self.store, self.mapping, self.signal,
                                FakeUi(), lambda: self.state, self.clock)

    def add(self, lib, *raws):
        self.server.raws.setdefault(lib.id, []).extend(raws)

    def seed(self, lib, *raws):
        """Put ``raws`` on the server and write them into Kodi as a sync would."""
        self.add(lib, *raws)
        write_items(self.sync, server_items(raws), lib.id)
        self.signal.batches = 0
        self.server.calls.clear()

    def show(self, series="s1", season="se1", episodes=("e1",)):
        raws = [raw_item(series, "Series"),
                raw_item(season, "Season", SeriesId=series, IndexNumber=1)]
        raws += [raw_item(e, "Episode", SeriesId=series, SeasonId=season,
                          ParentIndexNumber=1, IndexNumber=n + 1)
                 for n, e in enumerate(episodes)]
        return raws

    def kref(self, item_id):
        return self.mapping.get_item(ref(item_id))[0]

    def mapped(self):
        return set(self.mapping.items_of(CONN.id))


@pytest.fixture(autouse=True)
def small_pages(monkeypatch):
    monkeypatch.setattr(sync_service, "PAGE_SIZE", 2)


# user data

def test_user_data_applied_at_once_metadata_held_during_video():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"), raw_item("m3"))
    rig.add(MOVIES, raw_item("m4"))
    rig.state = st(video_playing=True, playing=ref("other"))
    changes = {**user("m1", PLAYED), **updated("m2", "m4"), **removed("m3")}

    held = rig.sync.apply(changes)

    assert rig.signal.user_data == [(rig.kref("m1"), PLAYED, 60.0)]
    assert rig.mapping.user_data_of(ref("m1")).played is True
    assert held == {**updated("m2", "m4"), **removed("m3")}
    assert rig.server.calls == []
    assert rig.store.commits == 1          # only the seed
    assert rig.mapped() == {"m1", "m2", "m3"}
    assert rig.signal.batches == 0


def test_held_metadata_is_applied_after_playback():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    rig.add(MOVIES, raw_item("m2"))
    rig.state = st(seconds_since_stop=1.0)   # stopped, still in the grace period
    held = rig.sync.apply(updated("m2"))
    assert held == updated("m2")

    rig.state = st()
    assert rig.sync.apply(held) == {}
    assert rig.mapped() == {"m1", "m2"}


def test_playing_items_user_data_is_skipped():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.state = st(video_playing=True, playing=ref("m1"))

    held = rig.sync.apply({**user("m1", HALF), **user("m2", PLAYED)})

    assert held == {}
    assert rig.signal.user_data == [(rig.kref("m2"), PLAYED, 60.0)]
    assert rig.mapping.user_data_of(ref("m1")).position_seconds == 0.0


def test_user_data_of_unmapped_items_and_echoes_is_ignored():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    rig.sync.apply(user("m1", HALF))
    rig.sync.apply({**user("m1", HALF), **user("nope", PLAYED)})
    assert [u[1] for u in rig.signal.user_data] == [HALF]
    assert ("set_user_data", 0) not in rig.mapping.writes


def test_catch_up_does_not_restore_a_queued_reset():
    # a reset Kodi made while the server was unreachable waits in the queue; the server
    # still has the old resume point (120 s) until the queue reaches it
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    for lib in (MOVIES, SHOWS):
        rig.mapping.set_watermark(CONN.id, lib.id, datetime(2026, 1, 1, tzinfo=timezone.utc))
    rig.mapping.queue_user_data(ref("m1"), None, 0, datetime(2026, 1, 2, tzinfo=timezone.utc))
    old = {"Played": False, "PlayCount": 0, "PlaybackPositionTicks": 120 * 10 ** 7}
    rig.server.raws[MOVIES.id] = [
        raw_item(i, DateLastSavedForUser="2026-01-03T00:00:00Z", UserData=old)
        for i in ("m1", "m2")]

    rig.sync.catch_up("reconnect")

    assert [(k, ud.position_seconds) for k, ud, _ in rig.signal.user_data] == [
        (rig.kref("m2"), 120.0)]
    assert rig.mapping.user_data_of(ref("m1")).position_seconds == 0.0
    # the websocket's user data neither
    rig.sync.apply(user("m1", HALF))
    assert len(rig.signal.user_data) == 1


def _queued_reset(rig):
    """m1 started on the server (120 s), reset in Kodi while the server was down."""
    old = {"Played": False, "PlayCount": 0, "PlaybackPositionTicks": 120 * 10 ** 7}
    rig.seed(MOVIES, raw_item("m1", UserData=old))
    assert rig.mapping.user_data_of(ref("m1")).position_seconds == 120.0
    rig.mapping.set_user_data(ref("m1"), UserData(False, 0, 0.0, None, False))
    rig.mapping.queue_user_data(ref("m1"), None, 0, datetime(2026, 1, 2, tzinfo=timezone.utc))
    rig.server.raws[MOVIES.id] = [raw_item("m1", etag="e2", UserData=old,
                                           DateLastSaved="2026-01-03T00:00:00Z")]


def _kept_reset(rig):
    assert rig.mapping.get_item(ref("m1"))[1] == "e2"           # the metadata is written
    assert rig.store.rows["m1"]["item"].user_data.position_seconds == 0.0
    assert rig.mapping.user_data_of(ref("m1")).position_seconds == 0.0


def test_an_etag_change_in_catch_up_keeps_a_queued_reset():
    rig = Rig()
    _queued_reset(rig)
    for lib in (MOVIES, SHOWS):
        rig.mapping.set_watermark(CONN.id, lib.id, datetime(2026, 1, 1, tzinfo=timezone.utc))
    rig.sync.catch_up("reconnect")
    _kept_reset(rig)


def test_a_websocket_update_keeps_a_queued_reset():
    rig = Rig()
    _queued_reset(rig)
    assert rig.sync.apply(updated("m1")) == {}
    _kept_reset(rig)


# updates

def test_updated_items_are_rewritten_in_their_library():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    rig.server.raws[MOVIES.id] = [raw_item("m1", etag="e2", Name="New title")]

    rig.sync.apply(updated("m1"))

    row = next(r for r in rig.store.rows.values() if r["kref"] == rig.kref("m1"))
    assert row["item"].title == "New title"
    assert row["item"].library_id == MOVIES.id
    assert rig.mapping.get_item(ref("m1"))[1] == "e2"
    assert ("id_etags", MOVIES.id, ("Movie", "Series")) not in rig.server.calls


def test_new_items_land_in_their_synced_library_only():
    rig = Rig()
    rig.add(MOVIES, raw_item("m1"))
    rig.add(OTHER, raw_item("home1"))

    rig.sync.apply(updated("m1", "home1"))

    assert rig.mapped() == {"m1"}
    assert set(rig.mapping.items_of(CONN.id, MOVIES.id)) == {"m1"}


def test_new_episode_fetches_missing_series_and_season():
    rig = Rig()
    rig.add(SHOWS, *rig.show())

    rig.sync.apply(updated("e1"))

    assert rig.mapped() == {"s1", "se1", "e1"}
    assert set(rig.mapping.items_of(CONN.id, SHOWS.id)) == {"s1", "se1", "e1"}
    assert rig.store.order == ["s1", "se1", "e1"]
    assert rig.store.commits == 1
    episode = rig.store.rows["e1"]
    assert episode["parent"] == rig.kref("se1")
    fetched = [c for c in rig.server.calls if c[0] == "items"]
    assert len(fetched) == 2               # the episode, then its series and season


def test_new_episode_of_a_mapped_series_needs_no_library_lookup():
    rig = Rig()
    rig.seed(SHOWS, *rig.show())
    rig.add(SHOWS, raw_item("e2", "Episode", SeriesId="s1", SeasonId="se1",
                            ParentIndexNumber=1, IndexNumber=2))

    rig.sync.apply(updated("e2"))

    assert "e2" in rig.mapping.items_of(CONN.id, SHOWS.id)
    assert rig.store.rows["e2"]["parent"] == rig.kref("se1")
    assert [c for c in rig.server.calls if c[0] == "id_etags"] == []
    assert len([c for c in rig.server.calls if c[0] == "items"]) == 1


def _flush(rig, changes):
    """Run ``changes`` through the event buffer as the service loop does; the buffer."""
    buffer = EventBuffer(rig.sync.apply, rig.clock)
    for change in changes.values():
        buffer.add(change)
    rig.clock.advance(2.0)
    buffer.tick()
    return buffer


def test_play_state_for_a_kodi_row_that_is_gone_does_not_stick_the_live_flush():
    """The user removed m1 in Kodi: its play state fails, the rest of the flush goes on."""
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"), raw_item("m3"))
    rig.signal.gone = {rig.kref("m1").kodi_id}
    rig.server.raws[MOVIES.id] = [raw_item("m1"), raw_item("m2"), raw_item("m3", etag="e2")]
    changes = {**user("m1", PLAYED), **user("m2", PLAYED), **updated("m3")}

    buffer = _flush(rig, changes)

    assert rig.signal.user_data == [(rig.kref("m2"), PLAYED, 60.0)]
    assert rig.mapping.user_data_of(ref("m1")).played is False     # left as it was
    assert rig.mapping.user_data_of(ref("m2")).played is True
    assert rig.mapping.get_item(ref("m3"))[1] == "e2"
    rig.server.calls.clear()
    rig.clock.advance(10.0)
    buffer.tick()
    assert rig.server.calls == []                                  # nothing went back in



def test_play_state_is_not_written_on_a_kodi_row_that_plays_another_item():
    """I4: Kodi gave m1's id to another row: the write is skipped, m1 counts as drift."""
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.signal.owners[("movie", rig.kref("m1").kodi_id)] = ref("m2")

    rig.sync.apply({**user("m1", PLAYED), **user("m2", PLAYED)})

    assert rig.signal.user_data == [(rig.kref("m2"), PLAYED, 60.0)]
    assert rig.mapping.user_data_of(ref("m1")).played is False     # left as it was
    assert rig.signal.take_drift() is True

def test_a_server_error_on_one_mapped_item_does_not_stick_the_live_flush():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.server.raws[MOVIES.id] = [raw_item("m1", etag="e2"), raw_item("m2", etag="e2")]
    rig.server.id_errors["m2"] = http_error(500)

    buffer = _flush(rig, updated("m1", "m2"))

    assert rig.mapping.get_item(ref("m1"))[1] == "e2"
    assert rig.mapping.get_item(ref("m2"))[1] == "e1"          # its old row stays
    assert [(f.ref.item_id, f.tries, f.library_id, f.error)
            for f in rig.mapping.failed_items(CONN.id)] == [("m2", 1, MOVIES.id, "500 error")]
    rig.server.calls.clear()
    rig.clock.advance(10.0)
    buffer.tick()
    assert rig.server.calls == []                              # nothing went back in
    assert rig.signal.batches == 1


def test_a_server_error_on_one_new_item_does_not_stick_the_live_flush():
    rig = Rig()
    rig.add(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.server.id_errors["m2"] = http_error(503)

    buffer = _flush(rig, updated("m1", "m2"))

    assert rig.mapped() == {"m1"}
    assert [(f.ref.item_id, f.tries) for f in rig.mapping.failed_items(CONN.id)] == [
        ("m2", 1)]
    rig.server.calls.clear()
    rig.clock.advance(10.0)
    buffer.tick()
    assert rig.server.calls == []


def test_a_local_os_error_is_not_booked_as_failed_items():
    """Only the server's refusal isolates an item; a local OSError (disk, secrets file)
    goes to the service's guard."""
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    rig.server.raws[MOVIES.id] = [raw_item("m1", etag="e2")]

    def broken():
        raise OSError("disk full")
    rig.store.transaction = broken

    with pytest.raises(OSError):
        rig.sync.apply(updated("m1"))
    assert rig.mapping.failed_items(CONN.id) == []


def test_a_server_error_counts_a_try_on_an_item_that_failed_before():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    rig.server.raws[MOVIES.id] = [raw_item("m1", etag="e2")]
    with rig.mapping.batch():
        rig.mapping.fail(ref("m1"), "broken", name="Title m1", library_id=MOVIES.id)
    rig.server.id_errors["m1"] = http_error(500)

    rig.sync.apply(updated("m1"))

    assert [(f.ref.item_id, f.tries, f.name) for f in rig.mapping.failed_items(CONN.id)] \
        == [("m1", 2, "Title m1")]


def test_a_failure_the_server_delivers_again_unchanged_is_cleared():
    """A transient 5xx on a mapped item whose etag did not change: once the server answers,
    the item is no longer failing, though nothing needs writing."""
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    rig.server.id_errors["m1"] = http_error(503)
    rig.sync.apply(updated("m1"))
    rig.sync.apply(updated("m1"))
    assert [(f.ref.item_id, f.tries) for f in rig.mapping.failed_items(CONN.id)] == [
        ("m1", 2)]
    del rig.server.id_errors["m1"]

    assert rig.sync.retry_failed() == (1, 0)
    assert rig.mapping.failed_items(CONN.id) == []


def test_an_unchanged_item_delivered_by_a_live_change_clears_its_failure():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    with rig.mapping.batch():
        rig.mapping.fail(ref("m1"), "503 error", library_id=MOVIES.id)

    rig.sync.apply(updated("m1"))

    assert rig.mapping.failed_items(CONN.id) == []


def test_connection_lost_in_a_live_flush_still_passes_through():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.server.id_errors["m2"] = ConnectionLost("gone")

    with pytest.raises(ConnectionLost):
        rig.sync.apply(updated("m1", "m2"))
    assert rig.mapping.failed_items(CONN.id) == []


def test_burst_switches_to_paging(monkeypatch):
    monkeypatch.setattr(sync_service, "BURST", 3)
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.add(MOVIES, raw_item("m3"), raw_item("m4"), raw_item("m5"))
    rig.add(SHOWS, *rig.show())

    rig.sync.apply(updated("m2", "m3", "m4", "m5"))   # m2 unchanged, three new

    assert rig.mapped() == {"m1", "m2", "m3", "m4", "m5"}
    pages = [c for c in rig.server.calls if c[0] == "items" and c[5] is None and c[4] == 2]
    assert pages == [("items", MOVIES.id, ("Movie",), 0, 2, None),
                     ("items", MOVIES.id, ("Movie",), 2, 2, None),
                     ("items", MOVIES.id, ("Movie",), 4, 2, None),
                     ("items", MOVIES.id, ("BoxSet",), 0, 2, None)]
    assert "m2" not in rig.store.order[2:]   # unchanged etags are skipped
    assert rig.signal.batches == 1


def test_updates_outside_the_synced_libraries_never_page(monkeypatch):
    monkeypatch.setattr(sync_service, "BURST", 2)
    rig = Rig()
    rig.add(OTHER, *(raw_item("t%d" % i, "Audio") for i in range(5)))
    rig.add(OTHER, raw_item("home1"), raw_item("home2"), raw_item("home3"))
    rig.add(MOVIES, raw_item("m1"))

    rig.sync.apply(updated("t0", "t1", "t2", "t3", "t4", "home1", "home2", "home3", "m1"))

    assert rig.mapped() == {"m1"}
    assert [q for q in rig.server.queries if q["ids"] is None] == []     # no page listed
    # one read of the library types: which kinds each synced library is asked for
    assert [c for c in rig.server.calls if c[0] == "libraries"] == [("libraries",)]
    lookups = [c for c in rig.server.calls if c[0] == "id_etags"]
    assert sorted(c[1] for c in lookups) == sorted([MOVIES.id, SHOWS.id])


def test_burst_of_mapped_items_pages_only_their_library(monkeypatch):
    monkeypatch.setattr(sync_service, "BURST", 1)
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.server.raws[MOVIES.id] = [raw_item("m1", etag="e2"), raw_item("m2", etag="e2")]

    rig.sync.apply(updated("m1", "m2"))

    assert {c[1] for c in rig.server.calls if c[0] == "items"} == {MOVIES.id}
    assert rig.mapping.get_item(ref("m1"))[1] == "e2"


def test_burst_interrupted_by_playback_is_held(monkeypatch):
    monkeypatch.setattr(sync_service, "BURST", 1)
    rig = Rig()
    rig.add(MOVIES, *(raw_item("m%d" % i) for i in range(1, 6)))
    states = iter([st(), st(), st(video_playing=True)])
    rig.state = None
    rig.sync._state = lambda: next(states, st(video_playing=True))

    held = rig.sync.apply(updated("m1", "m2"))

    assert held == updated("m1", "m2")


def test_user_data_on_a_held_update_is_applied_at_once():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    rig.state = st(video_playing=True, playing=ref("other"))
    buffer = EventBuffer(rig.sync.apply, rig.clock)
    buffer.add(Change(ref("m1"), ChangeKind.UPDATED))
    rig.clock.advance(2)
    buffer.tick()                                   # held: video plays
    buffer.add(Change(ref("m1"), ChangeKind.USERDATA, PLAYED))
    rig.clock.advance(2)
    buffer.tick()

    assert rig.signal.user_data == [(rig.kref("m1"), PLAYED, 60.0)]
    assert rig.server.calls == []


# removals

def test_failed_removal_is_recorded_and_keeps_the_mapping():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.store.broken = {"m1"}

    rig.sync.apply(removed("m1", "m2"))

    assert rig.mapped() == {"m1"}
    assert [r.item_id for r, _ in rig.mapping.failures(CONN.id)] == ["m1"]



def test_removed_movie_is_removed_and_unmapped():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    kref = rig.kref("m1")

    rig.sync.apply(removed("m1", "unknown"))

    assert rig.store.removals == [(kref, ())]
    assert rig.mapped() == {"m2"}
    assert ("drop_item", 0) not in rig.mapping.writes
    assert rig.signal.batches == 1


def test_removed_series_takes_its_seasons_and_episodes():
    rig = Rig()
    rig.seed(SHOWS, *rig.show(episodes=("e1", "e2")), *rig.show("s2", "se2", ("e3",)))
    children = {rig.kref(i) for i in ("se1", "e1", "e2")}
    show = rig.kref("s1")

    rig.sync.apply(removed("s1"))

    assert [(k, set(c)) for k, c in rig.store.removals] == [(show, children)]
    assert rig.mapped() == {"s2", "se2", "e3"}


def test_removed_boxset_releases_its_members_but_keeps_them():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.server.children["set1"] = [raw_item("m1")]
    rig.seed(MOVIES, raw_item("set1", "BoxSet"))
    box = rig.kref("set1")

    rig.sync.apply(removed("set1"))

    assert rig.store.removals[0][0] == box
    assert set(rig.store.removals[0][1]) == {rig.kref("m1")}    # its members only
    assert rig.mapped() == {"m1", "m2"}


def test_extra_rows_the_store_removed_are_unmapped_too():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.store.extra_removed[rig.kref("m1")] = [rig.kref("m2")]

    rig.sync.apply(removed("m1"))

    assert rig.mapped() == set()


# signal

def test_one_signal_per_flush():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    rig.add(MOVIES, raw_item("m2"), raw_item("m3"))
    rig.add(SHOWS, *rig.show())

    rig.sync.apply({**updated("m2", "m3", "e1"), **removed("m1")})
    assert rig.signal.batches == 1

    rig.sync.apply(user("m2", PLAYED))
    assert rig.signal.batches == 1         # user data goes through Kodi itself


def test_tick_sends_a_held_back_signal():
    rig = Rig()
    rig.add(MOVIES, raw_item("m1"))
    rig.state = st(modal_dialog=True)
    rig.sync.apply(updated("m1"))
    rig.sync.tick()
    assert rig.signal.batches == 0
    rig.state = st()
    rig.sync.tick()
    rig.sync.tick()
    assert rig.signal.batches == 1


def test_a_removal_keeps_its_signal_when_the_server_drops():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.server.fail[1] = ConnectionLost("gone")

    with pytest.raises(ConnectionLost):
        rig.sync.apply({**removed("m1"), **updated("m2")})
    rig.sync.tick()

    assert rig.mapped() == {"m2"}
    assert rig.signal.batches == 1


def test_signal_waits_for_a_closed_dialog():
    rig = Rig()
    rig.add(MOVIES, raw_item("m1"))
    rig.state = st(modal_dialog=True)
    rig.sync.apply(updated("m1"))
    assert rig.mapped() == {"m1"}
    assert rig.signal.batches == 0

    rig.state = st()
    rig.sync.apply(user("m1", PLAYED))
    assert rig.signal.batches == 1


def test_burst_paging_stops_between_series_when_video_starts(monkeypatch):
    monkeypatch.setattr(sync_service, "BURST", 1)
    rig = Rig()
    rig.add(SHOWS, raw_item("s1", "Series"), raw_item("s2", "Series"))
    playing = []
    episodes = rig.server.episodes

    def episodes_then_play(series_id):
        playing.append(series_id)
        return episodes(series_id)
    rig.server.episodes = episodes_then_play
    rig.state = None
    rig.sync._state = lambda: st(video_playing=bool(playing))

    held = rig.sync.apply(updated("s1", "s2"))

    assert held == updated("s1", "s2")
    assert len(playing) == 1                  # the second series is not written
    assert len(rig.mapping.items_of(CONN.id, SHOWS.id)) == 1


def test_a_flush_does_not_read_the_whole_mapping():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.seed(SHOWS, *rig.show())
    rig.server.raws[MOVIES.id] = [raw_item("m1", etag="e2"), raw_item("m2"),
                                  raw_item("m3")]
    rig.add(SHOWS, raw_item("e2", "Episode", SeriesId="s1", SeasonId="se1",
                            ParentIndexNumber=1, IndexNumber=2))
    rig.mapping.items_of_calls = 0

    held = rig.sync.apply({**updated("m1", "m3", "e2"), **user("m2", PLAYED)})

    assert held == {}
    assert rig.mapping.items_of_calls == 0
    assert rig.mapping.get_item(ref("m1"))[1] == "e2"
    assert rig.mapping.libraries_of(CONN.id, ["m3", "e2"]) == {"m3": MOVIES.id,
                                                               "e2": SHOWS.id}
    assert rig.store.rows["e2"]["parent"] == rig.kref("se1")
    assert rig.signal.user_data == [(rig.kref("m2"), PLAYED, 60.0)]


def test_a_collection_made_after_the_first_sync_arrives_by_a_live_event():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    rig.add(MOVIES, raw_item("set1", "BoxSet"))
    rig.server.children["set1"] = [raw_item("m1")]

    rig.sync.apply(updated("set1"))

    assert set(rig.mapping.items_of(CONN.id, MOVIES.id)) == {"m1", "set1"}
    assert list(rig.store.rows["set1"]["members"]) == [rig.kref("m1")]
    assert ("id_etags", MOVIES.id, ("BoxSet",)) in rig.server.calls


def test_a_collection_a_tvshows_library_lists_too_lands_in_the_movies_library(monkeypatch):
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    rig.seed(SHOWS, *rig.show())
    monkeypatch.setattr(rig.sync, "_synced", lambda: [SHOWS.id, MOVIES.id])
    rig.add(SHOWS, raw_item("set1", "BoxSet"))      # it holds a series as well
    rig.add(MOVIES, raw_item("set1", "BoxSet"))
    rig.server.children["set1"] = [raw_item("m1")]

    rig.sync.apply(updated("set1"))

    assert "set1" in rig.mapping.items_of(CONN.id, MOVIES.id)
    assert ("id_etags", SHOWS.id, ("BoxSet",)) not in rig.server.calls


def test_burst_paging_goes_past_a_refused_page_and_series(monkeypatch):
    monkeypatch.setattr(sync_service, "BURST", 1)
    rig = Rig()
    movies = [raw_item("m%d" % i, created="2026-01-0%dT00:00:00Z" % (4 - i))
              for i in (1, 2, 3)]                   # m1 m2 | m3
    rig.seed(MOVIES, *movies)
    rig.seed(SHOWS, *rig.show())
    rig.server.raws[MOVIES.id] = [dict(m, Etag="e2") for m in movies]
    rig.add(SHOWS, raw_item("s2", "Series", created="2025-12-01T00:00:00Z"))
    rig.server.page_errors[0] = http_error(500)     # m1 m2, and the shows' only page
    rig.server.id_errors["m1"] = http_error(500)
    rig.server.series_errors["s2"] = http_error(503)

    rig.sync.apply(updated("m1", "m2", "m3"))

    assert [rig.mapping.get_item(ref(i))[1] for i in ("m1", "m2", "m3")] == ["e1", "e2", "e2"]
    assert {f.ref.item_id: f.library_id for f in rig.mapping.failed_items(CONN.id)} == {
        "m1": MOVIES.id}
    assert ("page_ids", MOVIES.id, ("Movie",), 0, 2) in rig.server.calls


def test_burst_paging_goes_past_a_refused_series(monkeypatch):
    monkeypatch.setattr(sync_service, "BURST", 1)
    rig = Rig()
    rig.seed(SHOWS, *rig.show())
    rig.server.raws[SHOWS.id] = [dict(r, Etag="e2") for r in rig.server.raws[SHOWS.id]]
    rig.add(SHOWS, raw_item("s2", "Series", created="2025-12-01T00:00:00Z"))
    rig.server.show_seasons["s1"] = [r for r in rig.server.raws[SHOWS.id]
                                     if r["Type"] == "Season"]
    rig.server.show_episodes["s1"] = [r for r in rig.server.raws[SHOWS.id]
                                      if r["Type"] == "Episode"]
    rig.server.series_errors["s2"] = http_error(503)

    rig.sync.apply(updated("s1", "e1"))

    assert rig.mapping.get_item(ref("e1"))[1] == "e2"
    assert {f.ref.item_id: f.library_id for f in rig.mapping.failed_items(CONN.id)} == {
        "s2": SHOWS.id}


# v0.2.1: drift repair reads outside the write transaction (I4)

def test_drift_repair_reads_outside_the_write_transaction():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"), raw_item("m3"))
    stray = dataclasses.replace(rig.kref("m3"), kodi_id=99)
    rig.store.rows["stray"] = {"kref": stray, "cid": CONN.id}
    rig.store.txn_reads.clear()

    assert rig.sync.repair_drift() == {}

    assert "stray" not in rig.store.rows
    assert rig.store.txn_reads == ["exists"]        # the one stray, checked again


def test_drift_repair_with_nothing_to_write_opens_no_write_transaction():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"))
    rig.sync.repair_drift()                         # gives old movies their parent path
    commits = rig.store.commits

    assert rig.sync.repair_drift() == {}

    assert rig.store.commits == commits


def test_a_stray_gone_before_the_write_transaction_is_left_alone():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    stray = dataclasses.replace(rig.kref("m1"), kodi_id=99)
    rig.store.rows["stray"] = {"kref": stray, "cid": CONN.id}
    real = rig.store.transaction

    def transaction():
        rig.store.rows.pop("stray", None)           # Kodi's clean, meanwhile
        return real()
    rig.store.transaction = transaction

    rig.sync.repair_drift()

    assert stray not in [k for k, _ in rig.store.removals]


# v0.2.1: a removal flush reads only the mapping rows it needs (M7)

def test_removing_movies_and_a_collection_reads_no_whole_mapping():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"), raw_item("m3"))
    rig.server.children["set1"] = [raw_item("m1")]
    rig.seed(MOVIES, raw_item("set1", "BoxSet"))
    rig.mapping.items_of_calls = 0

    rig.sync.apply(removed("m2", "set1"))

    assert rig.mapping.items_of_calls == 0
    assert rig.mapped() == {"m1", "m3"}
    assert [k.kodi_type for k, _ in rig.store.removals] == ["movie", "set"]


def test_removing_a_series_reads_only_its_library():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    rig.seed(SHOWS, *rig.show(episodes=("e1", "e2")))
    reads = []
    real = rig.mapping.items_of

    def items_of(cid, library_id=None):
        reads.append(library_id)
        return real(cid, library_id)
    rig.mapping.items_of = items_of

    rig.sync.apply(removed("s1"))

    assert reads == [SHOWS.id]
    assert rig.mapped() == {"m1"}


def test_extras_of_a_removal_are_unmapped_by_their_kodi_row():
    rig = Rig()
    rig.seed(SHOWS, *rig.show(), *rig.show("s2", "se2", ("e3",)))
    rig.store.extra_removed[rig.kref("s1")] = [rig.kref("se2")]    # say Kodi's trigger

    rig.sync.apply(removed("s1"))

    assert rig.mapped() == {"s2", "e3"}


def test_a_first_sync_after_a_stopped_rebuild_brings_every_item_back():
    """Library back on (or the connection added again) after its removal stopped: the
    watermark went with the first chunk, so a first sync runs and rewrites the rows."""
    from jellybear.app.rebuild_service import RebuildService
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"), raw_item("m2"), raw_item("m3"))
    rig.mapping.set_watermark(CONN.id, MOVIES.id, datetime(2026, 1, 1, tzinfo=timezone.utc))
    answers = [True, False]
    rebuild = RebuildService(rig.store, rig.mapping, None, rig.signal,
                             go_on=lambda: answers.pop(0), chunk=1)

    assert rebuild.rebuild(CONN.id, MOVIES.id) == (1, False)
    assert rig.mapping.watermark(CONN.id, MOVIES.id) is None
    assert len(rig.mapped()) == 2

    rig.sync.first_sync(MOVIES)

    assert rig.mapped() == {"m1", "m2", "m3"}
    assert sorted(rig.store.rows) == ["m1", "m2", "m3"]


# 0.3.1: 0.3.0 play URLs move to their kind folder first, before any read or write

def test_drift_repair_moves_play_urls_before_it_reads():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    rig.sync.repair_drift()
    rig.store.due_paths.add(CONN.id)
    rig.store.steps.clear()
    commits = rig.store.commits

    assert rig.sync.repair_drift() == {}

    assert rig.store.steps == ["paths_due", "move", "move_shows", "restore", "own_rows",
                               "existing"]
    assert rig.store.due_paths == set()
    assert rig.store.commits == commits + 1


def test_drift_repair_without_paths_due_opens_no_write_transaction():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    rig.sync.repair_drift()
    rig.store.steps.clear()
    commits = rig.store.commits

    rig.sync.repair_drift()

    assert rig.store.steps == ["paths_due", "own_rows", "existing"]
    assert rig.store.commits == commits


def test_store_busy_in_the_move_ends_the_repair_and_the_next_moves():
    from jellybear.ports.library_store import StoreBusy
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    rig.store.due_paths.add(CONN.id)
    rig.store.busy_from_commit = rig.store.commits
    rig.store.steps.clear()

    with pytest.raises(StoreBusy):
        rig.sync.repair_drift()

    assert rig.store.steps == ["paths_due"]           # no read, no write after it
    assert rig.store.due_paths == {CONN.id}
    rig.store.busy_from_commit = None

    assert rig.sync.repair_drift() == {}

    assert rig.store.due_paths == set()
    assert rig.store.steps[1:5] == ["paths_due", "move", "move_shows", "restore"]


def test_a_write_before_the_first_repair_moves_first():
    rig = Rig()
    rig.add(MOVIES, raw_item("m1"))
    rig.store.due_paths.add(CONN.id)

    rig.sync.apply(updated("m1"))

    assert rig.store.steps[:5] == ["paths_due", "move", "move_shows", "restore", "upsert"]
    assert rig.store.due_paths == set()
    rig.store.steps.clear()
    rig.sync.apply(updated("m1"))                   # once per start: no check again
    assert "paths_due" not in rig.store.steps


def test_a_removal_before_the_first_repair_moves_first():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    rig.sync = SyncService(CONN, rig.server, rig.store, rig.mapping, rig.signal, FakeUi(),
                           lambda: rig.state, rig.clock)     # a new start
    rig.store.due_paths.add(CONN.id)
    rig.store.steps.clear()

    rig.sync.apply(removed("m1"))

    assert rig.store.steps[:4] == ["paths_due", "move", "move_shows", "restore"]
    assert rig.store.due_paths == set()
