"""The sync engine with a Jellyfin music library: first sync in three phases into Kodi's
music database (through the routed store), live changes, catch-up, error isolation, play
state and drift."""
from datetime import timedelta

import pytest

from fakes import (SERVER_DATE, FakeClock, FakeLibraryStore, FakeSignal, FakeUi,
                   GuardedMapping, http_error, raw_item, write_items)
from music_fakes import BothStores, FakeMusicServer, album_raw, artist_raw, song_raw
from jellybear.adapters.kodi_db.routed_store import RoutedLibraryStore
from jellybear.app import sync_service
from jellybear.app.service_loop import _SyncClock
from jellybear.app.sync_service import SyncReport, SyncService
from jellybear.domain.events import Change, ChangeKind
from jellybear.domain.gate import KodiState
from jellybear.domain.model import (Connection, ItemRef, Library, LibraryChoice, Mode,
                                    UserData)
from jellybear.ports.library_store import StoreBusy
from test_connection_service import Env, lib_options

CONN = Connection("c1", "srv", "http://jf:8096", "Jelly", "u1", "ann", True, "dev")
MOVIES = Library("lib-m", "Movies", "movies")
MUSIC = Library("lib-a", "Music", "music")
NO_MUSIC = ("movies", "tvshows", "musicvideos")
PLAYED = UserData(True, 3, 0.0, SERVER_DATE, False)


def st(**kw):
    base = dict(video_playing=False, playing=None, modal_dialog=False, idle_seconds=0,
                screensaver=False, seconds_since_stop=999.0)
    base.update(kw)
    return KodiState(**base)


def ref(item_id):
    return ItemRef(CONN.id, item_id)


class Rig:
    def __init__(self, libraries=(MOVIES, MUSIC), types=None, video_broken=(),
                 music_broken=()):
        self.server = FakeMusicServer()
        self.server.libs = list(libraries)
        self.video = FakeLibraryStore(video_broken)
        self.music = FakeLibraryStore(music_broken)
        self.store = RoutedLibraryStore(self.video, self.music)
        self.mapping = GuardedMapping(BothStores(self.video, self.music))
        for lib in libraries:
            self.mapping.set_choice(LibraryChoice("srv", lib.id, CONN.id, Mode.SYNC))
        self.signal = FakeSignal()
        self.ui = FakeUi()
        self.clock = FakeClock()
        self.state = st()
        self.types = types
        self.sync = self.make(self.clock)

    def make(self, clock):
        return SyncService(CONN, self.server, self.store, self.mapping, self.signal,
                           self.ui, lambda: self.state, clock, types=self.types)

    def library(self, artists=2, albums=2, songs=5):
        """ar1..arN, al1..alN, s1..sN; song i is on album (i % albums) + 1."""
        raws = self.server.raws.setdefault(MUSIC.id, [])
        raws.extend(artist_raw("ar%d" % i, day=i) for i in range(1, artists + 1))
        raws.extend(album_raw("al%d" % i, day=i) for i in range(1, albums + 1))
        raws.extend(song_raw("s%d" % i, "al%d" % (i % albums + 1), day=i)
                    for i in range(1, songs + 1))

    def seed(self, lib, *raws):
        """Put ``raws`` on the server and write them into Kodi as a sync would."""
        self.server.raws.setdefault(lib.id, []).extend(raws)
        write_items(self.sync, self.server._items(raws, lib.id), lib.id)
        self.signal.batches = 0
        self.server.calls.clear()
        self.server.queries.clear()

    def mapped(self, lib=MUSIC):
        return set(self.mapping.items_of(CONN.id, lib.id))

    def kref(self, item_id):
        return self.mapping.get_item(ref(item_id))[0]

    def failed(self):
        return {f.ref.item_id: f for f in self.mapping.failed_items(CONN.id)}

    def kodi_dbs(self):
        return dict(self.mapping._db.execute("SELECT item_id, kodi_db FROM item_map"))

    def listings(self, lib=MUSIC):
        return [(c[2], c[3]) for c in self.server.calls if c[0] == "items" and c[1] == lib.id]


@pytest.fixture(autouse=True)
def small_pages(monkeypatch):
    monkeypatch.setattr(sync_service, "PAGE_SIZE", 2)


def test_music_first_sync_writes_artists_then_songs_with_their_albums():
    rig = Rig()
    rig.library()

    report = rig.sync.first_sync(MUSIC)

    assert report == SyncReport(written=9, failed=0, removed=0)
    # the first song page brings both albums along, each before its songs
    assert rig.music.order == ["ar2", "ar1", "al2", "al1", "s5", "s4", "s3", "s2", "s1"]
    assert rig.video.order == [] and rig.video.commits == 0
    # no album listing: albums come by id with their songs
    assert [l for l in rig.listings() if len(l[0]) == 1] == [
        (("MusicArtist",), 0), (("Audio",), 0), (("Audio",), 2), (("Audio",), 4)]
    assert [q["ids"] for q in rig.server.queries if q["ids"]] == [("al2", "al1")]
    assert {i: rig.kref(i).kodi_type for i in ("ar1", "al1", "s1")} == {
        "ar1": "artist", "al1": "album", "s1": "song"}
    assert set(rig.kodi_dbs().values()) == {"music"}
    # a song hangs on its album's row
    assert rig.music.rows["s1"]["parent"] == rig.kref("al2")
    assert rig.mapping.watermark(CONN.id, MUSIC.id) == SERVER_DATE
    for kind in ("artist", "album", "song"):
        assert rig.mapping.progress(CONN.id, MUSIC.id, kind) == 0
    assert rig.mapping.failures(CONN.id) == []


def test_music_first_sync_resumes_at_its_phase():
    rig = Rig()
    rig.library(artists=3, albums=3, songs=4)       # s4 (al2) s3 (al1) | s2 (al3) s1 (al2)

    def pump():
        if rig.mapping.progress(CONN.id, MUSIC.id, "song") == 2:
            clock.interrupt = True                  # IPC work queued during the song phase
    clock = _SyncClock(rig.clock, pump)
    clock.yielding = True
    rig.sync = rig.make(clock)

    rig.sync.first_sync(MUSIC)

    assert rig.mapped() == {"ar1", "ar2", "ar3", "al2", "al1", "s4", "s3"}
    assert rig.mapping.progress(CONN.id, MUSIC.id, "artist") == 3
    assert rig.mapping.progress(CONN.id, MUSIC.id, "song") == 2
    assert rig.mapping.watermark(CONN.id, MUSIC.id) is None

    rig.server.calls.clear()
    clock.interrupt = clock.yielding = False
    rig.sync.first_sync(MUSIC)

    assert rig.music.order == ["ar3", "ar2", "ar1", "al2", "al1", "s4", "s3",
                               "al3", "s2", "s1"]
    assert [l for l in rig.listings() if len(l[0]) == 1] == [
        (("MusicArtist",), 3), (("Audio",), 2)]
    assert len(rig.mapped()) == 10
    assert rig.mapping.watermark(CONN.id, MUSIC.id) == SERVER_DATE


def test_refused_song_page_goes_item_by_item():
    rig = Rig()
    rig.library()                                   # songs: s5 s4 | s3 s2 | s1
    rig.server.page_errors[2] = http_error(500)     # s3 breaks the page
    rig.server.id_errors["s3"] = http_error(500)

    report = rig.sync.first_sync(MUSIC)

    assert report.written == 8
    assert rig.mapped() == {"ar1", "ar2", "al1", "al2", "s5", "s4", "s2", "s1"}
    assert set(rig.failed()) == {"s3"}
    assert rig.failed()["s3"].library_id == MUSIC.id
    assert ("page_ids", MUSIC.id, ("Audio",), 2, 2) in rig.server.calls
    assert rig.mapping.watermark(CONN.id, MUSIC.id) == SERVER_DATE


def test_failed_song_waits_for_its_retry():
    rig = Rig(music_broken=["s2"])
    rig.library()
    rig.sync.first_sync(MUSIC)
    assert rig.failed()["s2"].tries == 1

    def tries():
        return sum(1 for q in rig.server.queries if q["ids"] and "s2" in q["ids"])

    rig.sync.catch_up("start")                      # first retry: at once
    assert tries() == 1 and rig.failed()["s2"].tries == 2
    rig.sync.catch_up("idle")                       # the second waits 15 minutes
    assert tries() == 1
    rig.clock.advance(15 * 60)
    rig.music.broken.clear()
    rig.sync.catch_up("idle")
    assert tries() == 2
    assert "s2" in rig.mapped() and rig.failed() == {}


def test_store_busy_in_music_pauses_without_failures():
    rig = Rig()
    rig.library()
    rig.music.busy.add("s3")                        # song page 2

    with pytest.raises(StoreBusy):
        rig.sync.first_sync(MUSIC)

    assert rig.mapped() == {"ar1", "ar2", "al1", "al2", "s5", "s4"}
    assert rig.mapping.progress(CONN.id, MUSIC.id, "song") == 2
    assert rig.mapping.watermark(CONN.id, MUSIC.id) is None
    assert rig.mapping.failures(CONN.id) == []

    rig.music.busy.clear()
    rig.sync.first_sync(MUSIC)
    assert len(rig.mapped()) == 9
    assert rig.mapping.failures(CONN.id) == []


def test_new_song_with_new_album_in_one_flush():
    rig = Rig()
    rig.seed(MUSIC, artist_raw("ar1"))
    rig.server.raws[MUSIC.id] += [album_raw("al9", day=9), song_raw("s9", "al9", day=9)]
    commits = rig.music.commits

    assert rig.sync.apply({ref("s9"): Change(ref("s9"), ChangeKind.UPDATED)}) == {}

    assert rig.music.order[-2:] == ["al9", "s9"]
    assert rig.music.commits == commits + 1         # one transaction, album first
    assert rig.music.rows["s9"]["parent"] == rig.kref("al9")
    assert rig.mapped() == {"ar1", "al9", "s9"}
    # placed through the music library's listing of artists and albums
    assert ("id_etags", MUSIC.id, ("MusicArtist", "MusicAlbum")) in rig.server.calls
    assert ("id_etags", MOVIES.id, ("Movie", "Series")) in rig.server.calls
    assert rig.signal.batches == 1


def test_a_failed_album_fails_only_its_songs():
    rig = Rig(music_broken=["al1"])
    rig.library()                                   # al1: s2 s4; al2: s1 s3 s5

    report = rig.sync.first_sync(MUSIC)

    # al1 fails with the page of s4; the page of s2 does not fetch it again (one try)
    assert report == SyncReport(written=6, failed=3, removed=0)
    assert rig.failed()["al1"].tries == 1
    assert rig.mapped() == {"ar1", "ar2", "al2", "s1", "s3", "s5"}
    assert set(rig.failed()) == {"al1", "s2", "s4"}
    assert rig.failed()["s2"].name == "Album al1: Song s2"
    assert {f.library_id for f in rig.failed().values()} == {MUSIC.id}
    assert rig.mapping.watermark(CONN.id, MUSIC.id) == SERVER_DATE


def test_a_flush_after_a_run_fetches_the_failed_album_again():
    rig = Rig(music_broken=["al1"])
    rig.library()
    rig.sync.first_sync(MUSIC)                      # al1 failed in that run
    rig.music.broken.clear()
    rig.server.raws[MUSIC.id] += [song_raw("s9", "al1", day=9)]

    rig.sync.apply({ref("s9"): Change(ref("s9"), ChangeKind.UPDATED)})

    # a new flush is a new run: the album that failed before is tried again
    assert {"al1", "s9"} <= rig.mapped()


def test_a_song_whose_album_is_not_mapped_fails_alone():
    rig = Rig(libraries=(MUSIC,))
    rig.seed(MUSIC, album_raw("al1"), song_raw("s1", "al1"))
    rig.mapping.set_watermark(CONN.id, MUSIC.id, SERVER_DATE - timedelta(days=1))
    saved = {"DateLastSaved": "2026-03-01T12:00:00Z"}
    # the delta: s2 is new, s9's album is not on the server any more
    rig.server.raws[MUSIC.id] += [song_raw("s2", "al1", day=2, **saved),
                                  song_raw("s9", "al-gone", day=9, **saved)]

    rig.sync.catch_up("start")

    assert rig.mapped() == {"al1", "s1", "s2"}
    assert set(rig.failed()) == {"s9"}
    assert rig.failed()["s9"].name == "Album al-gone: Song s9"
    assert "album not synced" in rig.failed()["s9"].error


def test_mixed_flush_removes_movie_and_song():
    rig = Rig()
    rig.seed(MOVIES, raw_item("m1"))
    rig.seed(MUSIC, album_raw("al1"), song_raw("s1", "al1"), song_raw("s2", "al1"))
    movie, song = rig.kref("m1"), rig.kref("s1")
    commits = (rig.video.commits, rig.music.commits)

    rig.sync.apply({r: Change(r, ChangeKind.REMOVED) for r in (ref("s1"), ref("m1"))})

    assert rig.video.removals == [(movie, ())]
    assert rig.music.removals == [(song, ())]
    assert (rig.video.commits, rig.music.commits) == (commits[0] + 1, commits[1] + 1)
    assert rig.mapped(MOVIES) == set()
    assert rig.mapped() == {"al1", "s2"}
    assert rig.signal.batches == 1


def test_song_user_data_from_the_socket():
    rig = Rig()
    rig.seed(MUSIC, album_raw("al1"), song_raw("s1", "al1"))
    album = rig.kref("al1")

    rig.sync.apply({r: Change(r, ChangeKind.USERDATA, PLAYED) for r in (ref("s1"), ref("al1"))})

    assert rig.signal.user_data == [(rig.kref("s1"), PLAYED, 60.0)]   # albums keep none
    assert rig.mapping.user_data_of(ref("s1")).play_count == 3
    assert album.kodi_type == "album"


def test_song_user_data_without_a_music_library_keeps_the_mapped_play_state():
    from jellybear.adapters.kodi.music_signal import RoutedSignal
    rig = Rig()
    rig.seed(MUSIC, album_raw("al1"), song_raw("s1", "al1"))
    before = rig.mapping.user_data_of(ref("s1"))
    video = rig.signal
    rig.signal = RoutedSignal(video, None, lambda: frozenset())   # MyMusic is not available
    rig.sync = rig.make(rig.clock)

    rig.sync.apply({ref("s1"): Change(ref("s1"), ChangeKind.USERDATA, PLAYED)})

    assert video.user_data == []
    assert rig.mapping.user_data_of(ref("s1")) == before


def test_music_off_keeps_video_sync():
    rig = Rig(types=NO_MUSIC)
    rig.library()
    rig.server.raws[MOVIES.id] = [raw_item("m1")]

    assert rig.sync.first_sync(MUSIC) == SyncReport(0, 0, 0)
    rig.sync.first_sync(MOVIES)

    assert rig.mapped(MOVIES) == {"m1"} and rig.mapped() == set()
    assert rig.listings() == []
    # live: a new song is placed nowhere, a new movie goes on
    rig.server.raws[MOVIES.id].append(raw_item("m2"))
    rig.server.calls.clear()
    rig.sync.apply({r: Change(r, ChangeKind.UPDATED) for r in (ref("s1"), ref("m2"))})
    assert rig.mapped(MOVIES) == {"m1", "m2"} and rig.mapped() == set()
    assert not [c for c in rig.server.calls if c[0] == "id_etags" and c[1] == MUSIC.id]
    assert rig.music.commits == 0
    # a catch-up leaves the music library alone
    rig.mapping.set_watermark(CONN.id, MUSIC.id, SERVER_DATE - timedelta(days=1))
    rig.server.calls.clear()
    rig.sync.catch_up("start")
    assert not [c for c in rig.server.calls if len(c) > 1 and c[1] == MUSIC.id]
    assert not rig.sync.catch_up_failed


def test_music_off_drift_keeps_the_music_mapping():
    """A music DB Jellybear cannot open this start is no reason to forget its songs."""
    rig = Rig()
    rig.seed(MUSIC, album_raw("al1"), song_raw("s1", "al1"))
    rig.server.calls.clear()
    rig.store = RoutedLibraryStore(rig.video, None)
    rig.types = NO_MUSIC
    rig.sync = rig.make(rig.clock)

    assert rig.sync.repair_drift() == {}

    assert rig.mapped() == {"al1", "s1"}
    assert not [c for c in rig.server.calls if c[0] == "items"]


def test_music_clean_lost_song_is_fetched_again():
    rig = Rig()
    rig.seed(MUSIC, album_raw("al1"), song_raw("s1", "al1"), song_raw("s2", "al1"))
    del rig.music.rows["s1"]                        # Kodi's music clean took it

    assert rig.sync.repair_drift() == {}

    assert rig.music.order[-1] == "s1"
    assert "s1" in rig.music.rows and rig.mapped() == {"al1", "s1", "s2"}
    assert rig.music.rows["s1"]["parent"] == rig.kref("al1")
    assert rig.kodi_dbs()["s1"] == "music"


def test_music_library_is_offered_for_sync(tmp_path):
    env = Env(tmp_path)
    env.server.libs.append(Library("a", "Musik", "music"))
    env.mapping.save_connection(Connection("c1", "srv-new", "http://new:8096", "Srv", "uid-a",
                                           "a", True, "d"))
    env.secrets.set_token("c1", "t")

    env.svc.libraries(env.svc.connections()[0])

    _, _, options, _, disabled = lib_options(env, 0)
    index = next(i for i, o in enumerate(options) if o.startswith("Musik: "))
    assert options[index] == "Musik: Synchronisieren"
    assert index not in disabled
    assert LibraryChoice("srv-new", "a", "c1", Mode.SYNC) in env.mapping.choices()


def test_catch_up_removes_an_album_and_its_songs_moved_to_another_library():
    other = Library("lib-b", "Not synced", "music")
    rig = Rig(libraries=(MUSIC,))
    rig.server.libs.append(other)
    rig.seed(MUSIC, album_raw("al1"), song_raw("s1", "al1"), album_raw("al2"),
             song_raw("s2", "al2"))
    rig.mapping.set_watermark(CONN.id, MUSIC.id, SERVER_DATE - timedelta(days=1))
    moved = [r for r in rig.server.raws[MUSIC.id] if r["Id"] in ("al1", "s1")]
    rig.server.raws[MUSIC.id] = [r for r in rig.server.raws[MUSIC.id] if r not in moved]
    rig.server.raws[other.id] = moved

    rig.sync.catch_up("start")

    assert rig.mapped() == {"al2", "s2"}
    assert sorted(k.kodi_type for k, _ in rig.music.removals) == ["album", "song"]
    # the song goes by its album's ancestors: one lookup for both
    assert [c[1] for c in rig.server.calls if c[0] == "ancestor_ids"] == ["al1"]
    assert not rig.sync.catch_up_failed


# the real music writer under the engine

@pytest.fixture(params=["MyMusic83.db", "MyMusic84.db"])
def real_music(request, tmp_path):
    """A Rig whose music store is KodiMusicStore on a copy of the fixture, its mapping
    jellybear.db attached there."""
    import os
    import shutil
    from jellybear.adapters.kodi_db.music_writer import KodiMusicStore
    from jellybear.adapters.kodi_db.schema_music import open_music_checked
    fixtures = os.path.join(os.path.dirname(__file__), "..", "fixtures", "kodi_db")
    path = str(tmp_path / request.param)
    shutil.copyfile(os.path.join(fixtures, request.param), path)
    from jellybear.adapters.mapping.store import SqliteMappingStore
    rig = Rig()
    rig.mapping.close()
    jb = str(tmp_path / "jellybear.db")
    rig.mapping = SqliteMappingStore(jb)
    for lib in (MOVIES, MUSIC):
        rig.mapping.set_choice(LibraryChoice("srv", lib.id, CONN.id, Mode.SYNC))
    conn, profile = open_music_checked(path)
    rig.music = KodiMusicStore(conn, profile, jb)
    rig.conn = conn
    rig.store = RoutedLibraryStore(rig.video, rig.music)
    rig.sync = rig.make(rig.clock)
    yield rig
    conn.close()
    rig.mapping.close()


def _artist_row(rig, name):
    row = rig.conn.execute("SELECT idArtist FROM artist WHERE strArtist = ?", (name,)).fetchone()
    return None if row is None else row[0]


def test_new_artist_item_keeps_the_row_an_album_lets_go_in_the_same_flush(real_music):
    rig = real_music
    song = song_raw("s1", "al1", ArtistItems=[{"Name": "Kdev Duo", "Id": "y"}])
    rig.seed(MUSIC, album_raw("al1", AlbumArtists=[{"Name": "Kdev Solo", "Id": "x"}]), song)
    assert _artist_row(rig, "Kdev Solo") is not None       # made for the album, ours
    # the server now has an artist item of that name, and the album moved to another
    rig.server.raws[MUSIC.id] = [
        artist_raw("ar1", Name="Kdev Solo"),
        album_raw("al1", etag="e2", AlbumArtists=[{"Name": "Kdev Duo", "Id": "y"}]), song]

    rig.sync.apply({r: Change(r, ChangeKind.UPDATED) for r in (ref("ar1"), ref("al1"))})

    kref = rig.kref("ar1")
    assert _artist_row(rig, "Kdev Solo") == kref.kodi_id    # the artist item's row stays
    with rig.store.reading() as reader:
        assert reader.exists(kref)
    assert rig.mapped() == {"ar1", "al1", "s1"}


def _music_rows(rig):
    """(songs, albums) in Kodi's music DB: (idSong, idAlbum, strFileName), (idAlbum,)."""
    return (rig.conn.execute("SELECT idSong, idAlbum, strFileName FROM song"
                             " ORDER BY idSong").fetchall(),
            rig.conn.execute("SELECT idAlbum FROM album ORDER BY idAlbum").fetchall())


def test_drift_repair_keeps_a_single_that_still_has_its_song(real_music):
    """A song without an album gets a single of its own, never mapped: drift repair must
    not take it for a crash leftover."""
    rig = real_music
    rig.seed(MUSIC, album_raw("al1"), song_raw("s1", "al1"), song_raw("s2", ""))
    s2 = rig.kref("s2")
    before = _music_rows(rig)
    with rig.store.reading() as reader:
        assert rig.kref("al1") in reader.own_rows(CONN.id)

    assert rig.sync.repair_drift() == {}

    assert _music_rows(rig) == before
    assert rig.kref("s2") == s2 and rig.kref("s1") is not None
    assert rig.mapped() == {"al1", "s1", "s2"}


def test_drift_repair_removes_a_single_left_without_a_song(real_music):
    rig = real_music
    rig.seed(MUSIC, song_raw("s2", ""))
    single = rig.conn.execute("SELECT idAlbum FROM song").fetchone()[0]
    # a crash leftover: the song went, its single stayed
    rig.conn.execute("DELETE FROM song")
    rig.conn.commit()

    rig.sync.repair_drift()

    assert rig.conn.execute("SELECT 1 FROM album WHERE idAlbum = ?",
                            (single,)).fetchone() is None


def test_rebuild_removes_a_single_with_its_song(real_music):
    from jellybear.app.rebuild_service import RebuildService
    rig = real_music
    rig.seed(MUSIC, album_raw("al1"), song_raw("s1", "al1"), song_raw("s2", ""))

    rebuild = RebuildService(rig.store, rig.mapping, _NoSecrets(), rig.signal)
    assert rebuild.rebuild(CONN.id).done

    assert _music_rows(rig) == ([], [])
    assert rig.mapped() == set()


class _NoSecrets:
    def forget(self, cid):
        pass

    def ids(self):
        return []


def test_music_progress_ticks_per_item_in_every_phase(monkeypatch):
    import fakes
    monkeypatch.setattr(sync_service, "PAGE_SIZE", 150)
    rig = Rig()
    rig.library(artists=2, albums=2, songs=5)
    upsert = fakes._FakeTxn.upsert

    def slow(self, *args, **kw):
        try:
            return upsert(self, *args, **kw)
        finally:
            rig.clock.advance(2.0)
    monkeypatch.setattr(fakes._FakeTxn, "upsert", slow)

    rig.sync.first_sync(MUSIC)

    done = [int(s[2].split(": ")[1].split(" of ")[0]) for s in rig.ui.shown]
    # artists 0,1,2 then songs 0..5; the albums a song page brings along do not count
    assert done == [0, 1, 2, 0, 1, 2, 3, 4, 5]


def test_write_ticks_once_per_item_across_the_artists_first_split():
    rig = Rig()
    rig.library(artists=1, albums=1, songs=2)
    items = rig.server._items(rig.server.raws[MUSIC.id], MUSIC.id)
    ticks = []

    rig.sync._write(items, MUSIC.id, None, tick=ticks.append)

    assert len(items) == 4 and sorted(ticks) == sorted(i.id for i in items)
