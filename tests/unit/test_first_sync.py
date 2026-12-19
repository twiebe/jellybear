from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from fakes import (SERVER_DATE, FakeClock, FakeLibraryStore, FakeMediaServer, FakeSignal,
                   FakeUi, GuardedMapping, http_error, raw_item, server_items, write_items)
from jellybear.adapters.jellyfin import dto
from jellybear.app import sync_service
from jellybear.app.sync_service import SyncReport, SyncService
from jellybear.domain.errors import AuthRejected, ConnectionLost, ServerRefused
from jellybear.domain.gate import KodiState
from jellybear.domain.model import Connection, ItemRef, Library, LibraryChoice, Mode
from jellybear.ports.library_store import StoreBusy

CONN = Connection("c1", "srv", "http://jf:8096", "Jelly", "u1", "ann", True, "dev")
MOVIES = Library("lib-m", "Movies", "movies")
SHOWS = Library("lib-s", "Shows", "tvshows")


def st(**kw):
    base = dict(video_playing=False, playing=None, modal_dialog=False, idle_seconds=0,
                screensaver=False, seconds_since_stop=999.0)
    base.update(kw)
    return KodiState(**base)


class Rig:
    def __init__(self, state=None, broken=(), text=None, title=None, images=None, preload=None):
        self.server = FakeMediaServer()
        self.store = FakeLibraryStore(broken)
        self.mapping = GuardedMapping(self.store)
        self.signal = FakeSignal()
        self.ui = FakeUi()
        self.clock = FakeClock()
        self.state = state or (lambda: st())
        kw = {} if text is None else {"text": text}
        if title is not None:
            kw["title"] = title
        if images is not None:
            kw["images"] = images
        if preload is not None:
            kw["preload"] = preload
        self.sync = SyncService(CONN, self.server, self.store, self.mapping, self.signal,
                                self.ui, lambda: self.state(), self.clock, **kw)

    def movies(self, n, prefix="m"):
        # m1 is the oldest, m{n} the newest
        self.server.raws.setdefault(MOVIES.id, []).extend(
            raw_item("%s%d" % (prefix, i), created="2026-01-%02dT00:00:00Z" % i)
            for i in range(1, n + 1))

    def item_calls(self):
        return [c for c in self.server.calls if c[0] == "items"]

    def mapped(self, lib=MOVIES):
        return set(self.mapping.items_of(CONN.id, lib.id))


@pytest.fixture(autouse=True)
def small_pages(monkeypatch):
    monkeypatch.setattr(sync_service, "PAGE_SIZE", 2)


def test_writes_all_pages_newest_first_and_sets_watermark():
    rig = Rig()
    rig.movies(5)

    report = rig.sync.first_sync(MOVIES)

    assert report == SyncReport(written=5, failed=0, removed=0)
    movie_pages = [c[3] for c in rig.item_calls() if c[2] == ("Movie",) and c[5] is None]
    assert movie_pages == [0, 2, 4]
    assert rig.store.order == ["m5", "m4", "m3", "m2", "m1"]
    assert rig.store.commits == 3
    assert rig.mapped() == {"m1", "m2", "m3", "m4", "m5"}
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE
    assert rig.mapping.progress(CONN.id, MOVIES.id, "movie") == 0
    assert rig.signal.batches == 3


def test_watermark_falls_back_to_clock_without_server_date():
    rig = Rig()
    rig.server.date = None
    rig.movies(1)
    rig.sync.first_sync(MOVIES)
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == rig.clock.now()


def test_boxsets_follow_the_movies_with_their_members():
    rig = Rig()
    rig.movies(3)
    rig.server.raws[MOVIES.id].append(raw_item("set1", "BoxSet"))
    rig.server.children["set1"] = [raw_item("m1"), raw_item("m3"), raw_item("foreign")]

    report = rig.sync.first_sync(MOVIES)

    assert report.written == 4
    assert rig.store.order[-1] == "set1"
    members = rig.store.rows["set1"]["members"]
    assert set(members) == {rig.store.rows["m1"]["kref"], rig.store.rows["m3"]["kref"]}
    assert rig.mapping.get_item(ItemRef(CONN.id, "set1"))[0].kodi_type == "set"


def test_series_seasons_and_episodes_share_one_transaction():
    rig = Rig()
    rig.server.raws[SHOWS.id] = [raw_item("s1", "Series", created="2026-01-02T00:00:00Z"),
                                 raw_item("s2", "Series", created="2026-01-01T00:00:00Z")]
    rig.server.show_seasons["s1"] = [raw_item("s1-1", "Season", SeriesId="s1", IndexNumber=1)]
    rig.server.show_episodes["s1"] = [
        raw_item("e1", "Episode", SeriesId="s1", SeasonId="s1-1", ParentIndexNumber=1,
                 IndexNumber=1),
        raw_item("e2", "Episode", SeriesId="s1", ParentIndexNumber=0, IndexNumber=1),
    ]

    report = rig.sync.first_sync(SHOWS)

    assert report.written == 5
    assert rig.store.commits == 2
    assert rig.store.order == ["s1", "s1-1", "e1", "e2", "s2"]
    rows = rig.store.rows
    assert rows["s1-1"]["parent"] == rows["s1"]["kref"]
    assert rows["e1"]["parent"] == rows["s1-1"]["kref"]
    assert rows["e2"]["parent"] == rows["s1"]["kref"]
    assert rig.mapped(SHOWS) == {"s1", "s2", "s1-1", "e1", "e2"}


def test_page_items_and_its_progress_commit_in_one_batch():
    rig = Rig(broken=["m2"])
    rig.movies(3)
    rig.sync.first_sync(MOVIES)

    pages = {}
    for name, batch in rig.mapping.writes:
        assert batch, "%s outside a batch" % name
        pages.setdefault(batch, []).append(name)
    assert list(pages.values()) == [["put_item", "fail", "set_progress"],
                                    ["put_item", "set_progress"], ["set_watermark"]]


def test_one_broken_item_is_recorded_and_the_rest_written():
    rig = Rig(broken=["bad"])
    rig.server.raws[MOVIES.id] = [raw_item("a", created="2026-01-03T00:00:00Z"),
                                  raw_item("bad", created="2026-01-02T00:00:00Z"),
                                  raw_item("c", created="2026-01-01T00:00:00Z"),
                                  raw_item("odd", "Trailer")]

    report = rig.sync.first_sync(MOVIES)

    assert report == SyncReport(written=2, failed=1, removed=0)
    assert rig.mapped() == {"a", "c"}
    assert "bad" not in rig.store.rows
    assert [r.item_id for r, _ in rig.mapping.failures(CONN.id)] == ["bad"]
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE


def test_a_write_records_items_the_dto_rejects():
    rig = Rig()
    report = write_items(rig.sync, server_items([{"Id": "x", "Type": "Nonsense"}, raw_item("m")]),
                          MOVIES.id)
    assert report == SyncReport(written=1, failed=1, removed=0)
    assert [r.item_id for r, _ in rig.mapping.failures(CONN.id)] == ["x"]


def test_a_busy_kodi_database_stops_the_first_sync_at_its_page_without_failing_items():
    """M1: the page is written again later; its items are not the cause."""
    rig = Rig()
    rig.movies(5)
    rig.store.busy.add("m3")                        # on page 2

    with pytest.raises(StoreBusy):
        rig.sync.first_sync(MOVIES)

    assert rig.mapped() == {"m5", "m4"}
    assert rig.mapping.progress(CONN.id, MOVIES.id, "movie") == 2
    assert rig.mapping.watermark(CONN.id, MOVIES.id) is None
    assert rig.mapping.failures(CONN.id) == []

    rig.store.busy.clear()
    rig.sync.first_sync(MOVIES)
    assert rig.mapped() == {"m1", "m2", "m3", "m4", "m5"}
    assert rig.mapping.failures(CONN.id) == []


def test_interrupted_first_sync_resumes_and_keeps_written_items():
    rig = Rig()
    rig.movies(5)
    rig.server.fail[2] = ConnectionLost("gone")      # the request for page 2

    with pytest.raises(ConnectionLost):
        rig.sync.first_sync(MOVIES)

    assert rig.mapped() == {"m5", "m4"}
    assert rig.mapping.progress(CONN.id, MOVIES.id, "movie") == 2
    assert rig.mapping.watermark(CONN.id, MOVIES.id) is None
    assert rig.ui.closed == 1

    started = rig.server.date
    rig.server.date = started + timedelta(hours=1)
    rig.server.calls.clear()
    rig.sync.first_sync(MOVIES)

    assert rig.item_calls()[0][3] == 2
    assert rig.mapped() == {"m1", "m2", "m3", "m4", "m5"}
    assert rig.store.order == ["m5", "m4", "m3", "m2", "m1"]   # page 1 not written again
    # the delta after the first sync must cover changes since the first, interrupted start
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == started
    assert rig.mapping.progress(CONN.id, MOVIES.id, "movie") == 0


def test_an_old_first_sync_meta_value_still_resumes_with_its_start_moment():
    rig = Rig()
    rig.movies(3)
    rig.mapping.meta_set(sync_service.first_sync_key(CONN.id, MOVIES.id),
                         "2026-01-01T00:00:00.000000Z|1")
    rig.sync.first_sync(MOVIES)
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == datetime(
        2026, 1, 1, tzinfo=timezone.utc)


def test_an_interrupt_stops_after_the_page_and_keeps_the_start_moment():
    """The service's sync clock answers True once IPC work waits (Task 6)."""
    from jellybear.app.service_loop import _SyncClock
    rig = Rig()
    rig.movies(5)
    key = "first_sync:%s:%s" % (CONN.id, MOVIES.id)

    def pump():
        if rig.mapping.progress(CONN.id, MOVIES.id, "movie") == 2:
            clock.interrupt = True                  # IPC work queued during page 1
    clock = _SyncClock(rig.clock, pump)
    clock.yielding = True
    rig.sync = SyncService(CONN, rig.server, rig.store, rig.mapping, rig.signal, rig.ui,
                           lambda: rig.state(), clock)
    rig.sync.first_sync(MOVIES)
    saved = rig.mapping.meta_get(key)

    assert rig.mapped() == {"m5", "m4"}
    assert rig.mapping.progress(CONN.id, MOVIES.id, "movie") == 2
    assert rig.mapping.watermark(CONN.id, MOVIES.id) is None
    assert saved and saved.startswith("2026-03-01T12:00:00")

    started = rig.server.date
    rig.server.date = started + timedelta(hours=1)
    clock.interrupt = clock.yielding = False
    rig.sync.first_sync(MOVIES)

    assert rig.mapped() == {"m1", "m2", "m3", "m4", "m5"}
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == started


def test_connection_lost_mid_series_keeps_finished_series():
    rig = Rig()
    rig.server.raws[SHOWS.id] = [raw_item("s1", "Series", created="2026-01-02T00:00:00Z"),
                                 raw_item("s2", "Series", created="2026-01-01T00:00:00Z")]
    rig.server.fail[5] = ConnectionLost("gone")      # items, s1 seasons+episodes, s2 seasons

    with pytest.raises(ConnectionLost):
        rig.sync.first_sync(SHOWS)

    assert rig.mapped(SHOWS) == {"s1"}
    assert rig.mapping.progress(CONN.id, SHOWS.id, "series") == 0
    assert rig.mapping.watermark(CONN.id, SHOWS.id) is None

    rig.sync.first_sync(SHOWS)          # page 0 again: s1 is mapped now, still a first sync

    assert rig.mapped(SHOWS) == {"s1", "s2"}
    assert rig.store.order == ["s1", "s2"]
    assert rig.mapping.watermark(CONN.id, SHOWS.id) == SERVER_DATE


def test_auth_rejected_pauses_without_failing_items():
    rig = Rig()
    rig.movies(5)
    rig.server.fail[2] = AuthRejected("401")

    with pytest.raises(AuthRejected):
        rig.sync.first_sync(MOVIES)

    assert rig.mapping.failures(CONN.id) == []
    assert rig.mapping.progress(CONN.id, MOVIES.id, "movie") == 2
    assert rig.mapping.watermark(CONN.id, MOVIES.id) is None
    assert rig.mapped() == {"m5", "m4"}


def test_waits_between_pages_while_video_plays():
    rig = Rig()
    rig.movies(4)
    commits_seen = []
    wait = rig.clock.wait

    def state():
        # playback starts once page 1 is fetched and stops after 3 polls
        playing = len(rig.server.calls) >= 1 and len(rig.clock.waits) < 3
        return st(video_playing=playing, playing=ItemRef("c1", "other") if playing else None)

    def recording_wait(seconds):
        if seconds > 0:                     # wait(0) is the abort check
            commits_seen.append(rig.store.commits)
        return wait(seconds)

    rig.state = state
    rig.clock.wait = recording_wait
    rig.sync.first_sync(MOVIES)

    assert rig.clock.waits == [1.0, 1.0, 1.0]
    assert commits_seen == [1, 1, 1]         # page 2 is held until playback ends
    assert rig.mapped() == {"m1", "m2", "m3", "m4"}
    assert rig.signal.batches >= 1


def test_abort_while_waiting_stops_without_watermark():
    rig = Rig(state=lambda: st(video_playing=True))
    rig.clock.abort = True
    rig.movies(3)

    rig.sync.first_sync(MOVIES)

    assert rig.mapped() == set()
    assert rig.mapping.watermark(CONN.id, MOVIES.id) is None


def test_unchanged_etags_are_not_rewritten():
    rig = Rig()
    rig.movies(3)
    rig.sync.first_sync(MOVIES)
    assert len(rig.store.order) == 3

    for raw in rig.server.raws[MOVIES.id]:
        if raw["Id"] == "m2":
            raw["Etag"] = "e2"
    report = rig.sync.first_sync(MOVIES)

    assert report.written == 1
    assert rig.store.order[3:] == ["m2"]
    assert rig.mapping.get_item(ItemRef(CONN.id, "m2"))[1] == "e2"


def test_progress_only_when_allowed():
    rig = Rig()
    rig.movies(3)
    rig.sync.first_sync(MOVIES)
    assert [s[2] for s in rig.ui.shown] == ["Movies: 0 of 3", "Movies: 2 of 3",
                                            "Movies: 3 of 3"]
    assert [s[1] for s in rig.ui.shown] == [0, 66, 100]
    assert rig.ui.closed == 1

    hidden = Rig(state=lambda: st(modal_dialog=True))
    hidden.movies(3)
    hidden.sync.first_sync(MOVIES)
    assert hidden.ui.shown == []
    assert hidden.signal.batches == 0
    assert hidden.mapped() == {"m1", "m2", "m3"}


def test_progress_text_comes_from_the_lookup():
    seen = []

    def text(key, values):
        seen.append((key, values))
        return "{library}: {done} von {total}".format(**values)

    rig = Rig(text=text)
    rig.movies(1)
    rig.sync.first_sync(MOVIES)
    assert rig.ui.shown[-1][2] == "Movies: 1 von 1"
    assert rig.ui.shown[-1][0] == "Jellybear"
    assert seen[0] == (sync_service.PROGRESS_TEXT, {"library": "Movies", "done": 0, "total": 1})


def test_signal_held_by_a_dialog_is_sent_at_the_end():
    rig = Rig()
    rig.state = lambda: st(modal_dialog=rig.mapping.watermark(CONN.id, MOVIES.id) is None)
    rig.movies(3)
    rig.sync.first_sync(MOVIES)
    assert rig.signal.batches == 1


def test_sync_report_counts_nothing_for_other_libraries():
    rig = Rig()
    assert rig.sync.first_sync(Library("lib-x", "Books", "books")) == SyncReport(0, 0, 0)
    assert rig.server.calls == []



def test_progress_title_is_injected():
    rig = Rig(title="Jellybär")
    rig.movies(1)
    rig.sync.first_sync(MOVIES)
    assert {s[0] for s in rig.ui.shown} == {"Jellybär"}


def test_abort_between_pages_keeps_progress_and_no_watermark():
    rig = Rig()
    rig.movies(5)
    items = rig.server.items

    def items_then_abort(*a, **kw):
        answer = items(*a, **kw)
        rig.clock.abort = True          # Kodi quits while page 1 is written
        return answer
    rig.server.items = items_then_abort

    rig.sync.first_sync(MOVIES)

    assert rig.mapped() == {"m5", "m4"}
    assert rig.mapping.progress(CONN.id, MOVIES.id, "movie") == 2
    assert rig.mapping.watermark(CONN.id, MOVIES.id) is None


def test_abort_between_series_stops_inside_the_page():
    rig = Rig()
    rig.server.raws[SHOWS.id] = [raw_item("s1", "Series", created="2026-01-02T00:00:00Z"),
                                 raw_item("s2", "Series", created="2026-01-01T00:00:00Z")]
    episodes = rig.server.episodes

    def episodes_then_abort(series_id):
        rig.clock.abort = True
        return episodes(series_id)
    rig.server.episodes = episodes_then_abort

    rig.sync.first_sync(SHOWS)

    assert rig.mapped(SHOWS) == {"s1"}
    assert rig.mapping.progress(CONN.id, SHOWS.id, "series") == 0   # page again on resume
    assert rig.mapping.watermark(CONN.id, SHOWS.id) is None


def test_series_page_waits_between_series_while_video_plays():
    rig = Rig()
    rig.server.raws[SHOWS.id] = [raw_item("s1", "Series", created="2026-01-02T00:00:00Z"),
                                 raw_item("s2", "Series", created="2026-01-01T00:00:00Z")]
    episodes = rig.server.episodes
    started = []

    def episodes_then_play(series_id):
        started.append(series_id)           # video starts while s1 is written
        return episodes(series_id)
    rig.server.episodes = episodes_then_play
    seen = []
    wait = rig.clock.wait

    def state():
        playing = bool(started) and len(rig.clock.waits) < 2
        return st(video_playing=playing, playing=ItemRef("c1", "other") if playing else None)

    def recording_wait(seconds):
        if seconds > 0:
            seen.append(sorted(rig.mapped(SHOWS)))
        return wait(seconds)
    rig.state = state
    rig.clock.wait = recording_wait

    rig.sync.first_sync(SHOWS)

    assert rig.clock.waits == [1.0, 1.0]
    assert seen == [["s1"], ["s1"]]          # s2 waits until playback ends
    assert rig.mapped(SHOWS) == {"s1", "s2"}
    assert rig.mapping.watermark(CONN.id, SHOWS.id) == SERVER_DATE


def failed(rig):
    return {f.ref.item_id: f for f in rig.mapping.failed_items(CONN.id)}


def test_failure_is_stored_with_name_and_library(monkeypatch):
    rig = Rig(broken=["m2"])
    episode = raw_item("ep1", "Episode", Name="Pilot", SeriesName="Kdev Show")
    season = raw_item("se1", "Season", Name="Season 1", SeriesName="Kdev Show")
    nameless = {"Id": "x9", "Type": "Nonsense"}
    real = dto.to_media_item

    def reject(raw, *args):
        if raw["Id"] in ("ep1", "se1"):
            raise sync_service.ItemError("bad dto")
        return real(raw, *args)

    monkeypatch.setattr(dto, "to_media_item", reject)
    write_items(rig.sync, server_items([episode, season, nameless, raw_item("m2")]), SHOWS.id)

    rows = failed(rig)
    assert (rows["ep1"].name, rows["ep1"].library_id) == ("Kdev Show: Pilot", SHOWS.id)
    assert rows["se1"].name == "Kdev Show: Season 1"
    assert rows["x9"].name == "x9"                      # no Name: the id
    assert (rows["m2"].name, rows["m2"].library_id) == ("Title m2", SHOWS.id)  # store failed


def test_a_failed_removal_records_its_library_id():
    rig = Rig()
    rig.movies(1)
    rig.sync.first_sync(MOVIES)
    rig.store.broken.add("m1")
    from jellybear.domain.events import Change, ChangeKind
    ref = ItemRef(CONN.id, "m1")
    rig.sync.apply({ref: Change(ref, ChangeKind.REMOVED)})
    assert failed(rig)["m1"].library_id == MOVIES.id


def test_a_failed_store_write_names_the_episode_with_its_series():
    rig = Rig(broken=["ep1"])
    write_items(rig.sync, server_items([raw_item("ep1", "Episode", Name="Pilot",
                                                 SeriesName="Kdev Show")]), SHOWS.id)
    assert failed(rig)["ep1"].name == "Kdev Show: Pilot"


# refresh (the context menu)


def test_refresh_rewrites_an_unchanged_etag():
    rig = Rig()
    rig.movies(2)
    rig.sync.first_sync(MOVIES)
    rig.store.order.clear()
    rig.server.raws[MOVIES.id][0]["Name"] = "Renamed"        # same etag, new metadata
    batches = rig.signal.batches

    assert rig.sync.refresh(ItemRef(CONN.id, "m1")) is True

    assert rig.store.order == ["m1"]
    assert rig.signal.batches == batches + 1
    assert rig.mapping.get_item(ItemRef(CONN.id, "m1"))[1] == "e1"


def test_refresh_of_an_unmapped_item_does_nothing():
    rig = Rig()
    rig.movies(1)
    assert rig.sync.refresh(ItemRef(CONN.id, "m1")) is False
    assert rig.store.order == [] and rig.server.calls == []


def test_refresh_of_an_item_the_server_lost_returns_false():
    rig = Rig()
    rig.movies(1)
    rig.sync.first_sync(MOVIES)
    rig.server.raws[MOVIES.id].clear()
    assert rig.sync.refresh(ItemRef(CONN.id, "m1")) is False


def test_refresh_of_a_series_writes_its_episodes():
    rig = Rig()
    rig.server.raws[SHOWS.id] = [raw_item("s1", "Series")]
    rig.server.show_seasons["s1"] = [raw_item("s1-1", "Season", SeriesId="s1", IndexNumber=1)]
    rig.server.show_episodes["s1"] = [
        raw_item("e1", "Episode", SeriesId="s1", SeasonId="s1-1", ParentIndexNumber=1,
                 IndexNumber=1)]
    rig.sync.first_sync(SHOWS)
    rig.store.order.clear()

    assert rig.sync.refresh(ItemRef(CONN.id, "s1")) is True

    assert rig.store.order == ["s1", "s1-1", "e1"]


def test_refresh_keeps_the_queued_play_state():
    rig = Rig()
    rig.movies(1)
    rig.sync.first_sync(MOVIES)
    ref = ItemRef(CONN.id, "m1")
    mapped = rig.mapping.user_data_of(ref)
    kept = replace(mapped, played=True, play_count=3)
    rig.mapping.set_user_data(ref, kept)
    rig.mapping.queue_user_data(ref, True, 3, datetime(2026, 1, 2, tzinfo=timezone.utc))

    rig.sync.refresh(ref)

    assert rig.mapping.user_data_of(ref) == kept


def test_a_collection_another_library_mapped_is_left_to_it():
    """Jellyfin lists a collection in every library that holds one of its movies."""
    rig = Rig()
    other = Library("lib-m2", "More movies", "movies")
    rig.movies(1)
    rig.server.raws[MOVIES.id].append(raw_item("set1", "BoxSet"))
    rig.server.raws[other.id] = [raw_item("x1"), raw_item("set1", "BoxSet", etag="e2")]
    rig.mapping.set_choice(LibraryChoice("srv", MOVIES.id, CONN.id, Mode.SYNC))
    rig.mapping.set_choice(LibraryChoice("srv", other.id, CONN.id, Mode.SYNC))
    rig.sync.first_sync(MOVIES)

    rig.sync.first_sync(other)

    assert rig.mapped(MOVIES) == {"m1", "set1"}
    assert rig.mapped(other) == {"x1"}


# one item's server error never stops the sync (I3)

def test_a_5xx_on_one_page_writes_the_rest_and_records_its_unreadable_items():
    rig = Rig()
    rig.movies(5)                                   # pages: m5 m4 | m3 m2 | m1
    rig.server.page_errors[2] = http_error(500)     # m3 breaks the page
    rig.server.id_errors["m3"] = http_error(500)

    report = rig.sync.first_sync(MOVIES)

    assert rig.mapped() == {"m5", "m4", "m2", "m1"}
    assert set(failed(rig)) == {"m3"}
    assert failed(rig)["m3"].library_id == MOVIES.id
    assert report.written == 4
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE
    assert ("page_ids", MOVIES.id, ("Movie",), 2, 2) in rig.server.calls


def test_a_page_whose_ids_fail_too_is_skipped():
    rig = Rig()
    rig.movies(5)
    rig.server.page_errors[2] = http_error(500)
    rig.server.fail_on["page_ids"] = http_error(500)

    rig.sync.first_sync(MOVIES)

    assert rig.mapped() == {"m5", "m4", "m1"}       # the next catch-up's listing finds m3, m2
    assert failed(rig) == {}
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE


def test_a_5xx_on_one_series_records_the_series_and_finishes_the_library():
    rig = Rig()
    rig.server.raws[SHOWS.id] = [raw_item("s%d" % i, "Series",
                                          created="2026-01-%02dT00:00:00Z" % (10 - i))
                                 for i in range(1, 4)]         # s1 newest
    rig.server.show_episodes["s3"] = [raw_item("e3", "Episode", SeriesId="s3",
                                               ParentIndexNumber=1, IndexNumber=1)]
    rig.server.series_errors["s2"] = http_error(503)

    rig.sync.first_sync(SHOWS)

    assert rig.mapped(SHOWS) == {"s1", "s3", "e3"}
    assert set(failed(rig)) == {"s2"}
    assert failed(rig)["s2"].name == "Title s2"
    assert failed(rig)["s2"].library_id == SHOWS.id
    assert rig.mapping.watermark(CONN.id, SHOWS.id) == SERVER_DATE


def test_a_failed_series_last_on_its_page_still_moves_the_progress():
    rig = Rig()
    rig.server.raws[SHOWS.id] = [raw_item("s%d" % i, "Series",
                                          created="2026-01-%02dT00:00:00Z" % (10 - i))
                                 for i in range(1, 4)]
    rig.server.series_errors["s2"] = http_error(503)    # last of page 0
    progress = []
    set_progress = rig.mapping.set_progress
    rig.mapping.set_progress = lambda *a: (progress.append(a[3]), set_progress(*a))

    rig.sync.first_sync(SHOWS)

    assert progress[0] == 2


def test_an_item_the_dto_cannot_read_is_recorded_and_the_page_goes_on():
    rig = Rig()
    rig.server.raws[MOVIES.id] = [raw_item("a", created="2026-01-02T00:00:00Z"),
                                  raw_item("odd", ProviderIds=["not", "a", "dict"],
                                           created="2026-01-01T00:00:00Z")]

    report = rig.sync.first_sync(MOVIES)

    assert rig.mapped() == {"a"}
    assert set(failed(rig)) == {"odd"}
    assert report.failed == 1
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE


def test_a_collection_whose_members_fail_is_recorded_alone():
    rig = Rig()
    rig.movies(1)
    rig.server.raws[MOVIES.id] += [raw_item("set1", "BoxSet"), raw_item("set2", "BoxSet")]
    rig.server.children["set2"] = [raw_item("m1")]
    rig.server.member_errors["set1"] = http_error(500)

    rig.sync.first_sync(MOVIES)

    assert rig.mapped() == {"m1", "set2"}
    assert set(failed(rig)) == {"set1"}


def test_a_resumed_first_page_whose_ids_fail_too_is_skipped():
    """No total yet: the count tells it, and the window is skipped as any other."""
    rig = Rig()
    rig.movies(5)                                   # m5 m4 | m3 m2 | m1
    rig.mapping.set_progress(CONN.id, MOVIES.id, "movie", 2)
    rig.server.page_errors[2] = http_error(500)
    rig.server.fail_on["page_ids"] = http_error(500)

    rig.sync.first_sync(MOVIES)

    assert rig.mapped() == {"m1"}
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE


def test_a_page_refused_with_its_ids_and_the_count_fails_the_library():
    """The server fails as a whole, not one item: the library fails and backs off, its
    progress stays."""
    rig = Rig()
    rig.movies(5)
    rig.server.page_errors[0] = http_error(500)
    rig.server.fail_on["page_ids"] = http_error(500)
    rig.server.fail_on["count"] = http_error(500)

    with pytest.raises(ServerRefused):
        rig.sync.first_sync(MOVIES)

    assert rig.mapped() == set()
    assert rig.mapping.watermark(CONN.id, MOVIES.id) is None
    assert rig.mapping.progress(CONN.id, MOVIES.id, "movie") == 0
    del rig.server.page_errors[0]
    rig.sync.first_sync(MOVIES)
    assert len(rig.mapped()) == 5


def test_unread_items_of_a_page_cut_by_playback_count_one_try(monkeypatch):
    monkeypatch.setattr(sync_service, "PAGE_SIZE", 3)
    rig = Rig()
    rig.server.raws[SHOWS.id] = [raw_item("s%d" % i, "Series",
                                          created="2026-01-%02dT00:00:00Z" % (10 - i))
                                 for i in range(1, 4)]     # one page: s1 s2 s3
    rig.server.page_errors[0] = http_error(500)
    rig.server.id_errors["s2"] = http_error(500)
    playing = {"on": False}
    rig.state = lambda: st(video_playing=playing["on"])
    write_series = rig.sync._write_series

    def then_playback(raw, *a, **kw):
        report = write_series(raw, *a, **kw)
        playing["on"] = True                        # playback starts after s1
        rig.clock.abort = True                      # and Kodi quits while it waits
        return report
    rig.sync._write_series = then_playback
    rig.sync.first_sync(SHOWS)
    assert failed(rig) == {}                        # the page did not finish

    rig.sync._write_series = write_series
    playing["on"] = False
    rig.clock.abort = False
    rig.sync.first_sync(SHOWS)

    assert [(i, f.tries) for i, f in failed(rig).items()] == [("s2", 1)]


def test_one_malformed_item_fails_alone_and_the_page_is_written():
    rig = Rig()
    rig.movies(3)
    rig.server.raws[MOVIES.id].append(
        raw_item("bad", created="2026-01-02T12:00:00Z", UserData={"PlaybackPositionTicks": "1"}))
    rig.sync.first_sync(MOVIES)
    assert rig.mapped() == {"m1", "m2", "m3"}
    assert list(failed(rig)) == ["bad"]
    assert rig.mapping.watermark(CONN.id, MOVIES.id) == SERVER_DATE


def test_one_malformed_episode_fails_alone_and_its_series_is_written():
    rig = Rig()
    rig.server.raws[SHOWS.id] = [raw_item("s1", "Series")]
    rig.server.show_seasons["s1"] = [raw_item("se1", "Season", SeriesId="s1", IndexNumber=1)]
    rig.server.show_episodes["s1"] = [
        raw_item("e%d" % n, "Episode", SeriesId="s1", SeasonId="se1", ParentIndexNumber=1,
                 IndexNumber=n, UserData=({"PlayCount": "x"} if n == 2 else {}))
        for n in (1, 2, 3)]
    rig.sync.first_sync(SHOWS)
    assert rig.mapped(SHOWS) == {"s1", "se1", "e1", "e3"}
    assert list(failed(rig)) == ["e2"]


def test_user_data_of_an_unreadable_item_is_not_applied():
    rig = Rig()
    rig.movies(1)
    rig.sync.first_sync(MOVIES)
    known = rig.mapping.user_data_of(ItemRef(CONN.id, "m1"))
    rig.server.raws[MOVIES.id] = [raw_item("m1", created="2026-01-01T00:00:00Z",
                                           UserData={"PlayCount": "x"})]
    rig.sync._play_states(MOVIES)
    assert rig.mapping.user_data_of(ItemRef(CONN.id, "m1")) == known
    assert rig.signal.user_data == []


# per-item progress, at most once a second

def _slow_upserts(monkeypatch, rig, seconds, kinds=None):
    """The fake clock moves ``seconds`` after each upsert (of the given kinds)."""
    import fakes
    upsert = fakes._FakeTxn.upsert

    def slow(self, item, *args, **kw):
        try:
            return upsert(self, item, *args, **kw)
        finally:
            if kinds is None or item.kind in kinds:
                rig.clock.advance(seconds)
    monkeypatch.setattr(fakes._FakeTxn, "upsert", slow)


def _dones(rig):
    return [int(s[2].split(": ")[1].split(" of ")[0]) for s in rig.ui.shown]


def _three_series(rig):
    rig.server.raws[SHOWS.id] = [
        raw_item("s%d" % i, "Series", created="2026-01-%02dT00:00:00Z" % i)
        for i in (1, 2, 3)]


def test_series_page_shows_progress_after_each_series(monkeypatch):
    monkeypatch.setattr(sync_service, "PAGE_SIZE", 150)
    rig = Rig()
    _three_series(rig)
    _slow_upserts(monkeypatch, rig, 2.0)
    rig.sync.first_sync(SHOWS)
    assert _dones(rig) == [0, 1, 2, 3]


def test_progress_updates_within_a_second_are_merged(monkeypatch):
    monkeypatch.setattr(sync_service, "PAGE_SIZE", 150)
    rig = Rig()
    _three_series(rig)
    _slow_upserts(monkeypatch, rig, 0.1)
    rig.sync.first_sync(SHOWS)
    assert _dones(rig) == [0, 3]


def test_movie_progress_per_written_movie(monkeypatch):
    monkeypatch.setattr(sync_service, "PAGE_SIZE", 150)
    rig = Rig()
    rig.movies(3)
    _slow_upserts(monkeypatch, rig, 2.0)
    rig.sync.first_sync(MOVIES)
    assert _dones(rig) == [0, 1, 2, 3]


def test_a_failed_movie_still_ticks_and_the_run_goes_on(monkeypatch):
    monkeypatch.setattr(sync_service, "PAGE_SIZE", 150)
    rig = Rig(broken={"m2"})
    rig.movies(3)
    _slow_upserts(monkeypatch, rig, 2.0)
    rig.sync.first_sync(MOVIES)
    assert _dones(rig) == [0, 1, 2, 3]
    assert rig.mapped() == {"m1", "m3"}


def test_progress_monotonic_across_pages_and_resume(monkeypatch):
    rig = Rig()
    rig.movies(5)
    _slow_upserts(monkeypatch, rig, 2.0)
    playing = {"on": False}
    wait = rig.clock.wait

    def state():
        return st(video_playing=playing["on"],
                  playing=ItemRef("c1", "other") if playing["on"] else None)

    def recording_wait(seconds):
        if seconds > 0 and rig.store.commits >= 1:
            playing["on"] = False
        return wait(seconds)

    rig.state = state
    rig.clock.wait = recording_wait
    orig = rig.server.items

    def items(*a, **kw):
        if len(rig.item_calls()) == 1:      # second listing call (page 2 is read): playback starts
            playing["on"] = True
        return orig(*a, **kw)
    rig.server.items = items
    rig.sync.first_sync(MOVIES)
    done = _dones(rig)
    assert done == sorted(done)
    assert done[-1] == 5
    assert rig.clock.waits                  # the hold really happened
    assert rig.mapped() == {"m%d" % i for i in range(1, 6)}


def test_a_throttled_progress_update_does_not_read_the_kodi_state(monkeypatch):
    monkeypatch.setattr(sync_service, "PAGE_SIZE", 150)
    rig = Rig()
    rig.movies(3)
    _slow_upserts(monkeypatch, rig, 0.1)
    asked = []
    may_show = sync_service.gate.may_show_progress
    monkeypatch.setattr(sync_service.gate, "may_show_progress",
                        lambda state: (asked.append(1), may_show(state))[1])
    rig.sync.first_sync(MOVIES)
    assert _dones(rig) == [0, 3]
    assert len(asked) == 2          # start and end only, not one per item


def test_a_shut_progress_gate_reads_the_kodi_state_once_a_second(monkeypatch):
    monkeypatch.setattr(sync_service, "PAGE_SIZE", 150)
    rig = Rig()
    rig.movies(5)
    _slow_upserts(monkeypatch, rig, 0.1)
    asked = []
    monkeypatch.setattr(sync_service.gate, "may_show_progress",
                        lambda state: (asked.append(1), False)[1])
    rig.sync.first_sync(MOVIES)
    assert len(asked) <= 2          # start (forced) and end; no read per item
    assert _dones(rig) == []


# art precache (docs/superpowers/specs/2026-12-19-art-precache-design.md)

def poster_of(item_id, tag="p1"):
    return "http://jf:8096/Items/%s/Images/Primary/0?tag=%s&maxWidth=400" % (item_id, tag)


class RecordingCache:
    def __init__(self, rig=None, broken=False, on_call=None):
        self.rig, self.broken, self.on_call = rig, broken, on_call
        self.calls, self.mapped_at_call = [], []

    def cache(self, url):
        self.calls.append(url)
        if self.rig is not None:
            self.mapped_at_call.append(set(self.rig.mapped()))
        if self.on_call is not None:
            self.on_call()
        if self.broken:
            raise OSError("404")
        return True


def art_rig(n=2, **kw):
    cache = RecordingCache(broken=kw.pop("broken", False))
    rig = Rig(images=cache, **kw)
    cache.rig = rig
    rig.server.raws.setdefault(MOVIES.id, []).extend(
        raw_item("m%d" % i, created="2026-01-%02dT00:00:00Z" % i, ImageTags={"Primary": "p1"})
        for i in range(1, n + 1))
    return rig, cache


def test_written_items_get_their_art_cached_after_the_commit():
    rig, cache = art_rig()
    rig.sync.first_sync(MOVIES)
    assert sorted(cache.calls) == [poster_of("m1"), poster_of("m2")]
    for url, mapped in zip(cache.calls, cache.mapped_at_call):
        assert url.split("/Items/")[1].split("/")[0] in mapped


def test_unchanged_items_are_not_cached_again():
    rig, cache = art_rig()
    rig.sync.first_sync(MOVIES)
    before = len(cache.calls)
    write_items(rig.sync, server_items(rig.server.raws[MOVIES.id], library_id=MOVIES.id),
                MOVIES.id)
    rig.sync._flush_signal()
    assert len(cache.calls) == before


def test_no_caching_while_a_video_plays():
    playing = {"on": False}
    rig, cache = art_rig(state=lambda: st(video_playing=playing["on"]))
    cache.on_call = lambda: playing.update(on=True)
    items = server_items(rig.server.raws[MOVIES.id], library_id=MOVIES.id)
    write_items(rig.sync, items, MOVIES.id)
    rig.sync._flush_signal()            # where the callers of a write cache its art
    assert len(cache.calls) == 1
    assert rig.mapped() == {"m1", "m2"}


def test_preload_off_caches_nothing():
    rig, cache = art_rig(preload=lambda: False)
    rig.sync.first_sync(MOVIES)
    assert cache.calls == []


def test_a_failing_image_leaves_the_sync_report_alone():
    rig, cache = art_rig(broken=True)
    report = rig.sync.first_sync(MOVIES)
    assert report == SyncReport(written=2, failed=0, removed=0)
    assert cache.calls and not list(rig.mapping.failures(CONN.id))


def test_logs_one_line_per_page(caplog):
    rig, cache = art_rig(n=4)
    logger = sync_service.LOG          # it does not propagate (jellybear.log)
    logger.addHandler(caplog.handler)
    try:
        rig.sync.first_sync(MOVIES)
    finally:
        logger.removeHandler(caplog.handler)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("art precache:")]
    assert lines == ["art precache: 2 images, 2 new, 0 failed in 0.0 s"] * 2


def test_kodi_hears_of_the_page_before_its_images():
    rig, cache = art_rig()
    seen = []
    cache.on_call = lambda: seen.append(rig.signal.batches)
    rig.sync.first_sync(MOVIES)
    assert seen and seen[0] >= 1
    assert rig.signal.batches == 1


def test_waiting_ipc_work_stops_the_images():
    rig, cache = art_rig()
    cache.on_call = lambda: setattr(rig.clock, "interrupt", True)
    write_items(rig.sync, server_items(rig.server.raws[MOVIES.id], library_id=MOVIES.id),
                MOVIES.id)
    rig.sync._flush_signal()
    assert len(cache.calls) == 1
    assert rig.mapped() == {"m1", "m2"}
