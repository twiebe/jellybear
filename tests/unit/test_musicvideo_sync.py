"""The sync engine with a Jellyfin music videos library: first sync, live changes, catch-up,
error isolation, play state and the library dialog."""
import queue
from datetime import datetime, timedelta, timezone

import pytest

import xbmcgui

from fakes import (SERVER_DATE, FakeClock, FakeLibraryStore, FakeMediaServer, FakeSignal,
                   FakeUi, GuardedMapping, http_error, raw_item, server_items, write_items)
from jellybear.adapters.kodi.player import KodiPlayer
from jellybear.app import sync_service
from jellybear.app.playback_reporter import PlaybackState, PlaybackWorker
from jellybear.app.playback_service import Resolved
from jellybear.app.service_loop import _SyncClock
from jellybear.app.sync_service import SyncReport, SyncService
from jellybear.domain.errors import ConnectionLost
from jellybear.domain.events import Change, ChangeKind
from jellybear.domain.gate import KodiState
from jellybear.domain.model import (Connection, ItemKind, ItemRef, KodiRef, Library,
                                    LibraryChoice, Mode, UserData)
from jellybear.ports.library_store import StoreBusy
from test_connection_service import Env, lib_options

CONN = Connection("c1", "srv", "http://jf:8096", "Jelly", "u1", "ann", True, "dev")
MOVIES = Library("lib-m", "Movies", "movies")
SHOWS = Library("lib-s", "Shows", "tvshows")
CLIPS = Library("lib-v", "Clips", "musicvideos")

WATERMARK = datetime(2026, 1, 1, tzinfo=timezone.utc)
PLAYED = UserData(True, 1, 0.0, datetime(2026, 2, 1, tzinfo=timezone.utc), False)


def st(**kw):
    base = dict(video_playing=False, playing=None, modal_dialog=False, idle_seconds=0,
                screensaver=False, seconds_since_stop=999.0)
    base.update(kw)
    return KodiState(**base)


def ref(item_id):
    return ItemRef(CONN.id, item_id)


def clip(item_id, day=1, **extra):
    """A Jellyfin music video; a higher ``day`` is newer (listed first)."""
    extra.setdefault("Artists", ["Neon Drift"])
    extra.setdefault("Album", "Kdev Album")
    return raw_item(item_id, "MusicVideo", created="2026-01-%02dT00:00:00Z" % day, **extra)


class Rig:
    def __init__(self, libraries=(MOVIES, SHOWS, CLIPS), broken=()):
        self.server = FakeMediaServer()
        self.server.libs = list(libraries)
        self.store = FakeLibraryStore(broken)
        self.mapping = GuardedMapping(self.store)
        for lib in libraries:
            self.mapping.set_choice(LibraryChoice("srv", lib.id, CONN.id, Mode.SYNC))
        self.signal = FakeSignal()
        self.ui = FakeUi()
        self.clock = FakeClock()
        self.state = st()
        self.sync = SyncService(CONN, self.server, self.store, self.mapping, self.signal,
                                self.ui, lambda: self.state, self.clock)

    def clips(self, n):
        self.server.raws.setdefault(CLIPS.id, []).extend(
            clip("mv%d" % i, day=i) for i in range(1, n + 1))

    def seed(self, lib, *raws):
        """Put ``raws`` on the server and write them into Kodi as a sync would."""
        self.server.raws.setdefault(lib.id, []).extend(raws)
        write_items(self.sync, server_items(raws), lib.id)
        self.signal.batches = 0
        self.server.calls.clear()
        self.server.queries.clear()

    def mapped(self, lib=CLIPS):
        return set(self.mapping.items_of(CONN.id, lib.id))

    def kref(self, item_id):
        return self.mapping.get_item(ref(item_id))[0]

    def failed(self):
        return {f.ref.item_id: f for f in self.mapping.failed_items(CONN.id)}


@pytest.fixture(autouse=True)
def small_pages(monkeypatch):
    monkeypatch.setattr(sync_service, "PAGE_SIZE", 2)


def test_musicvideo_first_sync_writes_and_resumes():
    rig = Rig()
    rig.clips(5)                                    # pages: mv5 mv4 | mv3 mv2 | mv1
    key = sync_service.first_sync_key(CONN.id, CLIPS.id)

    def pump():
        if rig.mapping.progress(CONN.id, CLIPS.id, "musicvideo") == 2:
            clock.interrupt = True                  # IPC work queued during page 1
    clock = _SyncClock(rig.clock, pump)
    clock.yielding = True
    rig.sync = SyncService(CONN, rig.server, rig.store, rig.mapping, rig.signal, rig.ui,
                           lambda: rig.state, clock)

    rig.sync.first_sync(CLIPS)

    assert rig.mapped() == {"mv5", "mv4"}
    assert rig.mapping.progress(CONN.id, CLIPS.id, "musicvideo") == 2
    assert rig.mapping.watermark(CONN.id, CLIPS.id) is None
    assert rig.mapping.meta_get(key).startswith("2026-03-01T12:00:00")

    started = rig.server.date
    rig.server.date = started + timedelta(hours=1)
    rig.server.calls.clear()
    clock.interrupt = clock.yielding = False
    report = rig.sync.first_sync(CLIPS)

    assert report == SyncReport(written=3, failed=0, removed=0)
    listed = [c for c in rig.server.calls if c[0] == "items"]
    assert [(c[1], c[2], c[3]) for c in listed] == [
        (CLIPS.id, ("MusicVideo",), 2), (CLIPS.id, ("MusicVideo",), 4)]
    assert rig.mapped() == {"mv1", "mv2", "mv3", "mv4", "mv5"}
    assert rig.store.order == ["mv5", "mv4", "mv3", "mv2", "mv1"]   # page 1 not again
    assert {rig.kref(i).kodi_type for i in rig.mapped()} == {"musicvideo"}
    assert rig.store.rows["mv1"]["item"].album == "Kdev Album"
    assert rig.mapping.watermark(CONN.id, CLIPS.id) == started
    assert rig.mapping.progress(CONN.id, CLIPS.id, "musicvideo") == 0


def test_musicvideo_first_sync_resumes_after_a_lost_connection():
    rig = Rig()
    rig.clips(5)
    rig.server.fail[2] = ConnectionLost("gone")      # the request for page 2

    with pytest.raises(ConnectionLost):
        rig.sync.first_sync(CLIPS)
    assert rig.mapped() == {"mv5", "mv4"}
    assert rig.mapping.progress(CONN.id, CLIPS.id, "musicvideo") == 2

    rig.sync.first_sync(CLIPS)
    assert rig.mapped() == {"mv1", "mv2", "mv3", "mv4", "mv5"}
    assert rig.mapping.watermark(CONN.id, CLIPS.id) == SERVER_DATE


def test_musicvideo_live_change_and_removal():
    rig = Rig()
    rig.seed(CLIPS, clip("mv1"), clip("mv2"))
    rig.server.raws[CLIPS.id] = [clip("mv1", etag="e2", Name="New cut"), clip("mv2"),
                                 clip("mv9", day=9)]
    rig.server.raws[MOVIES.id] = [raw_item("m9")]

    assert rig.sync.apply({r: Change(r, ChangeKind.UPDATED)
                           for r in (ref("mv1"), ref("mv9"), ref("m9"))}) == {}

    assert rig.store.rows["mv1"]["item"].title == "New cut"
    assert rig.mapping.get_item(ref("mv1"))[1] == "e2"
    assert rig.mapped() == {"mv1", "mv2", "mv9"}
    assert rig.mapped(MOVIES) == {"m9"}
    assert rig.kref("mv9").kodi_type == "musicvideo"
    # each synced library is asked only for its own kinds
    lookups = sorted(c[1:] for c in rig.server.calls if c[0] == "id_etags")
    assert lookups == [(MOVIES.id, ("Movie", "Series")), (SHOWS.id, ("Movie", "Series")),
                       (CLIPS.id, ("MusicVideo",))]
    assert rig.signal.batches == 1

    gone = rig.kref("mv2")
    rig.sync.apply({ref("mv2"): Change(ref("mv2"), ChangeKind.REMOVED)})

    assert rig.store.removals == [(gone, ())]
    assert rig.mapped() == {"mv1", "mv9"}
    assert "mv2" not in rig.store.rows


def test_one_bad_musicvideo_fails_alone():
    rig = Rig(broken=["mv2"])
    rig.clips(3)
    rig.server.raws[CLIPS.id] += [
        clip("bad", day=4, UserData={"PlaybackPositionTicks": "1"}),   # the DTO refuses it
        {"Type": "MusicVideo", "Name": "No id", "DateCreated": "2026-01-05T00:00:00Z"}]

    report = rig.sync.first_sync(CLIPS)

    assert report == SyncReport(written=2, failed=3, removed=0)
    assert rig.mapped() == {"mv1", "mv3"}
    assert set(rig.failed()) == {"mv2", "bad"}
    assert {f.library_id for f in rig.failed().values()} == {CLIPS.id}
    assert rig.failed()["mv2"].name == "Title mv2"
    assert rig.mapping.watermark(CONN.id, CLIPS.id) == SERVER_DATE


def test_musicvideo_page_5xx_is_isolated():
    rig = Rig()
    rig.clips(5)                                    # pages: mv5 mv4 | mv3 mv2 | mv1
    rig.server.page_errors[2] = http_error(500)     # mv3 breaks the page
    rig.server.id_errors["mv3"] = http_error(500)

    report = rig.sync.first_sync(CLIPS)

    assert report.written == 4
    assert rig.mapped() == {"mv5", "mv4", "mv2", "mv1"}
    assert set(rig.failed()) == {"mv3"}
    assert rig.failed()["mv3"].library_id == CLIPS.id
    assert ("page_ids", CLIPS.id, ("MusicVideo",), 2, 2) in rig.server.calls
    assert rig.mapping.watermark(CONN.id, CLIPS.id) == SERVER_DATE


def test_busy_store_pauses_a_musicvideo_sync():
    rig = Rig()
    rig.clips(5)
    rig.store.busy.add("mv3")                       # on page 2

    with pytest.raises(StoreBusy):
        rig.sync.first_sync(CLIPS)

    assert rig.mapped() == {"mv5", "mv4"}
    assert rig.mapping.progress(CONN.id, CLIPS.id, "musicvideo") == 2
    assert rig.mapping.watermark(CONN.id, CLIPS.id) is None
    assert rig.mapping.failures(CONN.id) == []

    rig.store.busy.clear()
    rig.sync.first_sync(CLIPS)
    assert rig.mapped() == {"mv1", "mv2", "mv3", "mv4", "mv5"}
    assert rig.mapping.failures(CONN.id) == []


def test_unread_library_types_fail_the_new_items_and_the_flush_goes_on():
    # placing a new item needs the library types (/UserViews); a 5xx there fails the new
    # items with a try, the mapped ones are written all the same
    rig = Rig()
    rig.seed(CLIPS, clip("mv1"))
    rig.server.raws[CLIPS.id] = [clip("mv1", etag="e2", Name="New cut"), clip("mv9", day=9)]

    def refused():
        rig.server._call("libraries")
        raise http_error(503)
    rig.server.libraries = refused

    held = rig.sync.apply({r: Change(r, ChangeKind.UPDATED) for r in (ref("mv1"), ref("mv9"))})

    assert held == {}
    assert rig.store.rows["mv1"]["item"].title == "New cut"
    assert set(rig.failed()) == {"mv9"}
    assert rig.failed()["mv9"].tries == 1
    assert rig.failed()["mv9"].retry_due(rig.clock.now() + timedelta(days=1))

    del rig.server.libraries                        # /UserViews answers again
    rig.sync.retry_failed()
    assert rig.mapped() == {"mv1", "mv9"}
    assert rig.failed() == {}


def test_musicvideo_user_data_from_the_socket():
    rig = Rig()
    rig.seed(CLIPS, clip("mv1"))

    rig.sync.apply({ref("mv1"): Change(ref("mv1"), ChangeKind.USERDATA, PLAYED)})

    kref = rig.kref("mv1")
    assert kref.kodi_type == "musicvideo"
    assert rig.signal.user_data == [(kref, PLAYED, 60.0)]
    assert rig.mapping.user_data_of(ref("mv1")).played is True


def test_catch_up_skips_a_queued_musicvideo():
    # a reset Kodi made while the server was unreachable waits in the queue; the server
    # still has the old resume point (120 s) until the queue reaches it
    rig = Rig(libraries=(CLIPS,))
    rig.seed(CLIPS, clip("mv1"), clip("mv2"))
    rig.mapping.set_watermark(CONN.id, CLIPS.id, WATERMARK)
    rig.mapping.queue_user_data(ref("mv1"), None, 0, datetime(2026, 1, 2, tzinfo=timezone.utc))
    old = {"Played": False, "PlayCount": 0, "PlaybackPositionTicks": 120 * 10 ** 7}
    rig.server.raws[CLIPS.id] = [
        clip(i, DateLastSavedForUser="2026-01-03T00:00:00Z", UserData=old)
        for i in ("mv1", "mv2")]

    rig.sync.catch_up("reconnect")

    # mv2 proves the catch-up applies a music video's play state at all
    assert [(k, ud.position_seconds) for k, ud, _ in rig.signal.user_data] == [
        (rig.kref("mv2"), 120.0)]
    assert rig.mapping.user_data_of(ref("mv1")).position_seconds == 0.0
    assert {q["kinds"] for q in rig.server.queries} == {("MusicVideo",)}


def test_catch_up_of_a_musicvideos_library_removes_and_adds():
    rig = Rig(libraries=(CLIPS,))
    rig.seed(CLIPS, clip("mv1"), clip("mv2"))
    rig.mapping.set_watermark(CONN.id, CLIPS.id, WATERMARK)
    # mv3 is new since the watermark (the delta), mv2 is gone (the count, then the ids)
    rig.server.raws[CLIPS.id] = [clip("mv1"),
                                 clip("mv3", day=3, DateLastSaved="2026-01-03T00:00:00Z")]

    rig.sync.catch_up("start")

    assert rig.mapped() == {"mv1", "mv3"}
    assert [k.kodi_type for k, _ in rig.store.removals] == ["musicvideo"]
    assert rig.mapping.watermark(CONN.id, CLIPS.id) == SERVER_DATE
    assert not rig.sync.catch_up_failed


def test_a_movies_library_still_lists_only_movies_and_sets():
    rig = Rig()
    rig.server.raws[MOVIES.id] = [raw_item("m1")]
    rig.server.raws[CLIPS.id] = [clip("mv1")]

    rig.sync.first_sync(MOVIES)
    rig.sync.first_sync(CLIPS)

    kinds = {(q["library"], q["kinds"]) for q in rig.server.queries if q["ids"] is None}
    assert kinds == {(MOVIES.id, ("Movie",)), (MOVIES.id, ("BoxSet",)),
                     (CLIPS.id, ("MusicVideo",))}
    assert rig.mapped(MOVIES) == {"m1"} and rig.mapped() == {"mv1"}


def test_a_movies_library_is_not_asked_for_kinds_added_to_top_kinds(monkeypatch):
    """Merge safety: a kind another branch adds to _TOP_KINDS is no business of movies."""
    monkeypatch.setattr(sync_service, "_TOP_KINDS",
                        sync_service._TOP_KINDS + (ItemKind.SEASON,))
    rig = Rig()
    rig.seed(CLIPS, clip("mv1"))
    rig.server.raws[MOVIES.id] = [raw_item("m9")]

    rig.sync.apply({ref("m9"): Change(ref("m9"), ChangeKind.UPDATED)})

    lookups = sorted(c[1:] for c in rig.server.calls if c[0] == "id_etags")
    assert (MOVIES.id, ("Movie", "Series")) in lookups
    assert (SHOWS.id, ("Movie", "Series")) in lookups
    assert (CLIPS.id, ("MusicVideo",)) in lookups


def test_musicvideos_library_is_offered_for_sync(tmp_path):
    env = Env(tmp_path)
    env.server.libs.append(Library("v", "Musikvideos", "musicvideos"))
    env.mapping.save_connection(Connection("c1", "srv-new", "http://new:8096", "Srv", "uid-a",
                                           "a", True, "d"))
    env.secrets.set_token("c1", "t")

    env.svc.libraries(env.svc.connections()[0])

    _, _, options, _, disabled = lib_options(env, 0)
    index = next(i for i, o in enumerate(options) if o.startswith("Musikvideos: "))
    assert options[index] == "Musikvideos: Synchronisieren"
    assert index not in disabled
    assert LibraryChoice("srv-new", "v", "c1", Mode.SYNC) in env.mapping.choices()


# play state after playback (playback_reporter)

PLUGIN = "plugin://plugin.video.jellybear/play/c1/"
RESOLVED = Resolved("http://srv/Videos/mv1/stream?ApiKey=t", [], "session", "DirectStream",
                    "source")


class _Store:
    in_transaction = False


def test_a_musicvideo_stop_report_the_server_did_not_take_is_kept_and_sent_later():
    events = queue.Queue()
    player = KodiPlayer(events)
    server, clock, signal = FakeMediaServer(), FakeClock(), FakeSignal()
    mapping = GuardedMapping(_Store())
    kref = KodiRef("musicvideo", 7, 70, 700)
    mapping.put_item(ref("mv1"), CLIPS.id, kref, "e1", UserData(False, 0, 0.0, None, False),
                     kodi_db="video", runtime_seconds=215.0)
    worker = PlaybackWorker(lambda cid: server, mapping, signal, player, clock,
                            PlaybackState(clock))

    def run():
        while not events.empty():
            worker.handle(events.get_nowait())
        worker.tick()

    server.fail_on["report_stop"] = ConnectionLost("down")
    player.playing, player.file, player.time, player.total = True, PLUGIN + "mv1", 100.0, 215.0
    player.item = xbmcgui.ListItem(path=player.file)
    player.item.setProperty("jellybear.session", RESOLVED.to_json())
    player.onAVStarted()
    run()
    player.playing = False
    player.onPlayBackStopped()
    run()
    assert len(server.reports("report_stop")) == 1
    assert signal.user_data == []                   # the server has not heard of the stop

    server.user_datas["mv1"] = {"PlaybackPositionTicks": 100 * 10 ** 7}
    stopped = clock.now()
    worker.flush_kept("c1")                         # the connection is back

    stops = [b for _, b in server.reports("report_stop")]
    assert len(stops) == 2 and stops[0] == stops[1]
    assert stops[0]["ItemId"] == "mv1" and stops[0]["PositionTicks"] == 100 * 10 ** 7
    assert [(k, ud.position_seconds, total) for k, ud, total in signal.user_data] == [
        (kref, 100.0, 215.0)]
    assert mapping.user_data_of(ref("mv1")).position_seconds == 100.0
    assert worker.take_reported("c1") == {ref("mv1"): stopped}
