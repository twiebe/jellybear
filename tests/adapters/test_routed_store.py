"""RoutedLibraryStore: one Kodi transaction at a time, video or music (M6, R9)."""
from contextlib import contextmanager

import pytest

from jellybear.adapters.kodi_db.routed_store import RoutedLibraryStore
from jellybear.adapters.kodi_db.video_writer import KodiVideoStore
from jellybear.domain.errors import ConnectionLost, ItemError
from jellybear.domain.jellyfin_kodi import JfkRow
from jellybear.domain.model import KodiRef
from jellybear.ports.library_store import StoreBusy
from kodi_music_helpers import artist, music_db, song  # noqa: F401 (fixture)
from kodi_video_helpers import movie

MOVIE = KodiRef("movie", 1, 1, 1)
EPISODE = KodiRef("episode", 2, 2, 1)
SONG = KodiRef("song", 7, None, 3)
ALBUM = KodiRef("album", 4, None, None)
JFK_MOVIE = JfkRow("a" * 32, "movie", 1, 1, 1, None)
JFK_SONG = JfkRow("b" * 32, "song", 7, None, 3, 4)


class Log:
    """What the fake stores did, in order, and which transactions are open now."""

    def __init__(self):
        self.calls = []
        self.open = set()


class FakeTxn:
    def __init__(self, store):
        self._store = store

    def _log(self, *call):
        self._store.log.calls.append((self._store.db,) + call)

    @contextmanager
    def item(self, name):
        self._log("savepoint", name)
        try:
            yield
        except (ConnectionLost, StoreBusy):
            self._log("rollback to", name)
            raise
        except Exception as exc:
            self._log("rollback to", name)
            if isinstance(exc, ItemError):
                raise
            raise ItemError("%s: %s" % (name, exc)) from exc
        self._log("release", name)

    def upsert(self, item, existing, parent=None, *, members=()):
        self._log("upsert", item.ref.item_id)
        if self._store.fail_upsert:
            raise RuntimeError("sql error")
        return KodiRef("song" if self._store.db == "music" else "movie", 9, None, None)

    def remove(self, kref, *, children=(), of=None):
        self._log("remove", kref) if of is None else self._log("remove", kref, of)
        return []

    def left_albums(self):
        return []       # no song moves here; asked when a music transaction commits

    def exists(self, kref, of=None):
        self._log("exists", kref) if of is None else self._log("exists", kref, of)
        return kref in self._store.rows

    def own_rows(self, connection_id):
        self._log("own_rows", connection_id)
        return list(self._store.rows)

    def existing(self, connection_id, items):
        self._log("existing", connection_id, sorted(items))
        return {item_id for item_id, kref in items.items() if kref in self._store.rows}

    def own_connection_ids(self):
        self._log("own_connection_ids")
        return list(self._store.cids)

    def set_user_data(self, kref, ud):
        self._log("set_user_data", kref)

    def rewrite_art(self, kref, widths, verify_of=None):
        self._log("rewrite_art", kref)
        return 1

    def rewrite_actor_art(self, widths, after=0, limit=100, verify_of=None):
        self._log("rewrite_actor_art", after)
        return 2, None

    def set_movie_parents(self, connection_id):
        self._log("set_movie_parents", connection_id)
        return 3

    def own_set_members(self, kref, connection_id):
        self._log("own_set_members", kref)
        return [MOVIE]

    def paths_due(self, connection_id):
        self._log("paths_due", connection_id)
        return True

    def move_play_urls(self, connection_id):
        self._log("move_play_urls", connection_id)
        return 4

    def move_show_paths(self, connection_id):
        self._log("move_show_paths", connection_id)
        return 2

    def restore_content_paths(self, connection_id):
        self._log("restore_content_paths", connection_id)
        return 5

    def remove_jellyfin_kodi(self, row, direct_paths):
        self._log("remove_jellyfin_kodi", row.media_type)
        return True

    def sweep_jellyfin_kodi(self):
        self._log("sweep_jellyfin_kodi")
        return {"video": 1, "music": 2}[self._store.db]


class FakeStore:
    def __init__(self, db, log, rows=(), cids=()):
        self.db = db
        self.log = log
        self.rows = list(rows)
        self.cids = list(cids)
        self.busy = False
        self.fail_upsert = False

    @contextmanager
    def transaction(self):
        if self.busy:
            raise StoreBusy("%s locked" % self.db)
        assert not self.log.open, "a second Kodi transaction while %s is open" % self.log.open
        self.log.calls.append((self.db, "begin"))
        self.log.open.add(self.db)
        try:
            yield FakeTxn(self)
            self.log.calls.append((self.db, "commit"))
        except BaseException:
            self.log.calls.append((self.db, "rollback"))
            raise
        finally:
            self.log.open.discard(self.db)

    @contextmanager
    def reading(self):
        self.log.calls.append((self.db, "reading"))
        yield FakeTxn(self)


@pytest.fixture
def log():
    return Log()


@pytest.fixture
def video(log):
    return FakeStore("video", log, rows=[MOVIE], cids=["c1"])


@pytest.fixture
def music(log):
    return FakeStore("music", log, rows=[SONG], cids=["c1", "c2"])


@pytest.fixture
def routed(video, music):
    return RoutedLibraryStore(video, music)


def steps(log, *kinds):
    return [c for c in log.calls if c[1] in kinds]


def test_nothing_begins_before_the_first_routed_call(routed, log):
    with routed.transaction():
        pass
    assert log.calls == []
    assert routed.take_written() == frozenset()


def test_one_db_per_transaction_at_a_time(routed, log):
    with routed.transaction() as tx:
        tx.upsert(movie(), None)
        tx.upsert(song(), None)
    assert steps(log, "begin", "commit", "upsert") == [
        ("video", "begin"), ("video", "upsert", "m1"), ("video", "commit"),
        ("music", "begin"), ("music", "upsert", "so1"), ("music", "commit")]


def test_calls_for_the_open_db_stay_in_its_transaction(routed, log):
    with routed.transaction() as tx:
        tx.upsert(song(), None)
        tx.remove(SONG)
        tx.set_user_data(SONG, None)
    assert steps(log, "begin", "commit") == [("music", "begin"), ("music", "commit")]


def test_mixed_removal_switches_store(routed, log):
    with routed.transaction() as tx:
        for kref in (MOVIE, EPISODE, SONG, ALBUM):
            with tx.item(str(kref.kodi_id)):
                tx.remove(kref)
    assert steps(log, "begin", "commit", "remove") == [
        ("video", "begin"), ("video", "remove", MOVIE), ("video", "remove", EPISODE),
        ("video", "commit"),
        ("music", "begin"), ("music", "remove", SONG), ("music", "remove", ALBUM),
        ("music", "commit")]
    assert routed.take_written() == {"video", "music"}


def test_savepoint_goes_to_the_db_of_its_item(routed, log):
    with routed.transaction() as tx:
        with tx.item("a movie"):
            tx.upsert(movie(), None)
        with tx.item("a song"):
            tx.upsert(song(), None)
    assert steps(log, "begin", "commit", "savepoint", "release") == [
        ("video", "begin"), ("video", "savepoint", "a movie"), ("video", "release", "a movie"),
        ("video", "commit"),
        ("music", "begin"), ("music", "savepoint", "a song"), ("music", "release", "a song"),
        ("music", "commit")]


def test_an_item_without_a_routed_call_opens_nothing(routed, log):
    with routed.transaction() as tx:
        with tx.item("nothing"):
            pass
        with pytest.raises(ItemError, match="nothing: boom"):
            with tx.item("nothing"):
                raise RuntimeError("boom")
        with pytest.raises(StoreBusy):
            with tx.item("nothing"):
                raise StoreBusy("locked")
    assert log.calls == []


def test_item_failure_is_the_underlying_one(routed, log, music):
    music.fail_upsert = True
    with routed.transaction() as tx:
        tx.upsert(movie(), None)
        with pytest.raises(ItemError, match="a song: sql error"):
            with tx.item("a song"):
                tx.upsert(song(), None)
        with pytest.raises(ConnectionLost):
            with tx.item("another song"):
                tx.exists(SONG)
                raise ConnectionLost("gone")
    assert steps(log, "begin", "commit", "rollback to", "rollback") == [
        ("video", "begin"), ("video", "commit"), ("music", "begin"),
        ("music", "rollback to", "a song"), ("music", "rollback to", "another song"),
        ("music", "commit")]


def test_item_spanning_two_dbs_is_a_value_error(routed, log):
    with routed.transaction() as tx:
        with pytest.raises(ValueError):
            with tx.item("both"):
                tx.upsert(movie(), None)
                tx.upsert(song(), None)
        tx.upsert(movie(), None)    # the transaction goes on
    assert steps(log, "begin", "commit", "rollback to", "upsert") == [
        ("video", "begin"), ("video", "upsert", "m1"), ("video", "rollback to", "both"),
        ("video", "upsert", "m1"), ("video", "commit")]


def test_error_rolls_back_only_the_open_transaction(routed, log):
    with pytest.raises(RuntimeError):
        with routed.transaction() as tx:
            tx.upsert(movie(), None)
            tx.upsert(song(), None)
            raise RuntimeError("caller")
    assert steps(log, "begin", "commit", "rollback") == [
        ("video", "begin"), ("video", "commit"), ("music", "begin"), ("music", "rollback")]
    # the video commit stays and counts as written; music rolled back
    assert routed.take_written() == {"video"}


def test_store_busy_in_music_keeps_the_video_commit(routed, log, music):
    music.busy = True
    with pytest.raises(StoreBusy):
        with routed.transaction() as tx:
            with tx.item("a movie"):
                tx.upsert(movie(), None)
            with tx.item("a song"):
                tx.upsert(song(), None)
    assert steps(log, "begin", "commit", "rollback") == [("video", "begin"), ("video", "commit")]
    assert routed.take_written() == {"video"}


def test_reading_routes_without_a_transaction(routed, log):
    with routed.reading() as reader:
        assert reader.exists(MOVIE) is True
        assert reader.exists(SONG) is True
        assert reader.exists(KodiRef("song", 99, None, 3)) is False
        assert reader.own_rows("c1") == [MOVIE, SONG]
        assert reader.own_connection_ids() == ["c1", "c2"]
    assert not steps(log, "begin")
    assert ("video", "exists", SONG) not in log.calls
    assert ("music", "exists", MOVIE) not in log.calls



def test_existing_asks_each_db_once_for_its_rows(routed, log):
    items = {"m": MOVIE, "e": EPISODE, "s": SONG, "x": KodiRef("song", 99, None, 3)}
    with routed.reading() as reader:
        assert reader.existing("c1", items) == {"m", "s"}
    assert steps(log, "existing") == [("video", "existing", "c1", ["e", "m"]),
                                      ("music", "existing", "c1", ["s", "x"])]
    assert not steps(log, "begin")


def test_the_item_to_check_goes_along(routed, log):
    from jellybear.domain.model import ItemRef
    it = ItemRef("c1", "it")
    with routed.reading() as reader:
        reader.exists(SONG, of=it)
    with routed.transaction() as tx:
        tx.exists(MOVIE, of=it)
        tx.remove(MOVIE, of=it)
    assert ("music", "exists", SONG, it) in log.calls
    assert ("video", "exists", MOVIE, it) in log.calls
    assert ("video", "remove", MOVIE, it) in log.calls

def test_own_rows_in_a_transaction_reads_the_open_db_first(routed, log):
    with routed.transaction() as tx:
        tx.upsert(song(), None)
        assert tx.own_rows("c1") == [MOVIE, SONG]
        assert tx.own_connection_ids() == ["c1", "c2"]
    reads = steps(log, "begin", "commit", "reading", "own_rows")
    assert reads == [("music", "begin"), ("music", "own_rows", "c1"), ("video", "reading"),
                     ("video", "own_rows", "c1"), ("video", "reading"), ("music", "commit")]


def test_own_rows_in_a_transaction_without_an_open_db_begins_nothing(routed, log):
    with routed.transaction() as tx:
        assert tx.own_rows("c1") == [MOVIE, SONG]
    assert not steps(log, "begin")


def test_video_only_calls_go_to_video(routed, log):
    with routed.transaction() as tx:
        tx.upsert(song(), None)
        assert tx.rewrite_actor_art({}, after=5) == (2, None)
        assert tx.set_movie_parents("c1") == 3
        assert tx.own_set_members(KodiRef("set", 1, None, None), "c1") == [MOVIE]
        assert tx.rewrite_art(ALBUM, {}) == 1
    assert steps(log, "begin", "commit", "rewrite_actor_art", "set_movie_parents",
                 "own_set_members", "rewrite_art") == [
        ("music", "begin"), ("music", "commit"), ("video", "begin"),
        ("video", "rewrite_actor_art", 5), ("video", "set_movie_parents", "c1"),
        ("video", "own_set_members", KodiRef("set", 1, None, None)), ("video", "commit"),
        ("music", "begin"), ("music", "rewrite_art", ALBUM), ("music", "commit")]


def test_play_urls_and_content_paths_are_the_video_db_s(routed, log):
    with routed.reading() as reader:
        assert reader.paths_due("c1") is True
    with routed.transaction() as tx:
        tx.upsert(song(), None)
        assert tx.move_play_urls("c1") == 4
        assert tx.move_show_paths("c1") == 2
        assert tx.restore_content_paths("c1") == 5
    assert steps(log, "begin", "commit", "paths_due", "move_play_urls", "move_show_paths",
                 "restore_content_paths") == [
        ("video", "paths_due", "c1"), ("music", "begin"), ("music", "commit"),
        ("video", "begin"), ("video", "move_play_urls", "c1"),
        ("video", "move_show_paths", "c1"),
        ("video", "restore_content_paths", "c1"), ("video", "commit")]
    assert routed.take_written() == frozenset({"music", "video"})


def test_without_music_store(video, log):
    routed = RoutedLibraryStore(video, None)
    with routed.reading() as reader:
        assert reader.exists(SONG) is False
        # as exists: a music row is not there without the music store
        assert reader.existing("c1", {"m": MOVIE, "s": SONG}) == {"m"}
        assert reader.own_rows("c1") == [MOVIE]
        assert reader.own_connection_ids() == ["c1"]
    with routed.transaction() as tx:
        assert tx.own_rows("c1") == [MOVIE]
        # a write path must not take a music row it cannot see for a gone one
        for call in (lambda: tx.exists(SONG), lambda: tx.upsert(song(), None),
                     lambda: tx.remove(SONG),
                     lambda: tx.set_user_data(SONG, None), lambda: tx.rewrite_art(SONG, {})):
            with pytest.raises(ItemError, match="music library not available"):
                with tx.item("a song"):
                    call()
        tx.upsert(movie(), None)
    assert steps(log, "begin", "commit") == [("video", "begin"), ("video", "commit")]


def test_user_data_of_a_video_row_is_a_value_error(routed, log):
    with routed.transaction() as tx:
        with pytest.raises(ValueError):
            tx.set_user_data(MOVIE, None)
    assert log.calls == []


def test_take_written_reports_and_resets(routed):
    assert routed.take_written() == frozenset()
    with routed.transaction() as tx:
        tx.exists(MOVIE)                        # a read is no write
        tx.upsert(song(), None)
    assert routed.take_written() == {"music"}
    assert routed.take_written() == frozenset()
    with routed.transaction() as tx:
        tx.upsert(movie(), None)
    with routed.transaction() as tx:
        tx.remove(SONG)
    assert routed.take_written() == {"video", "music"}


def test_real_stores_share_jellybear_db_one_at_a_time(db, music_db):
    # both connections ATTACH the same jellybear.db: a second open BEGIN IMMEDIATE would
    # wait for the first one's lock and end in StoreBusy
    assert db.jb_path == music_db.jb_path
    routed = RoutedLibraryStore(KodiVideoStore(db.conn, db.profile, db.jb_path),
                                music_db.store)
    with routed.transaction() as tx:
        with tx.item("m1"):
            movie_ref = tx.upsert(movie(), None)
        with tx.item("ar1"):
            artist_ref = tx.upsert(artist(), None)
    with routed.reading() as reader:
        assert reader.exists(movie_ref) and reader.exists(artist_ref)
    assert routed.take_written() == {"video", "music"}


def test_routed_txn_routes_by_db(routed, log, video):
    with routed.transaction() as tx:
        with tx.item("movie"):
            assert tx.remove_jellyfin_kodi(JFK_MOVIE, False) is True
        with tx.item("song"):
            assert tx.remove_jellyfin_kodi(JFK_SONG, False) is True
        assert tx.sweep_jellyfin_kodi() == 3
        assert tx.sweep_jellyfin_kodi() == 0  # nothing recorded since
    # the video DB is swept before its commit, when the song switches to the music DB
    assert steps(log, "begin", "commit", "remove_jellyfin_kodi", "sweep_jellyfin_kodi") == [
        ("video", "begin"), ("video", "remove_jellyfin_kodi", "movie"),
        ("video", "sweep_jellyfin_kodi"), ("video", "commit"),
        ("music", "begin"), ("music", "remove_jellyfin_kodi", "song"),
        ("music", "sweep_jellyfin_kodi"), ("music", "commit")]
    assert routed.take_written() == {"video", "music"}

    log.calls.clear()
    routed = RoutedLibraryStore(video, None)
    with routed.transaction() as tx:
        # a music row it cannot see is not "nothing to do": the move keeps it
        with pytest.raises(ItemError, match="music library not available"):
            with tx.item("song"):
                tx.remove_jellyfin_kodi(JFK_SONG, False)
        with tx.item("movie"):
            assert tx.remove_jellyfin_kodi(JFK_MOVIE, False) is True
        assert tx.sweep_jellyfin_kodi() == 1
    assert steps(log, "begin", "commit", "remove_jellyfin_kodi", "sweep_jellyfin_kodi") == [
        ("video", "begin"), ("video", "remove_jellyfin_kodi", "movie"),
        ("video", "sweep_jellyfin_kodi"), ("video", "commit")]


def test_real_stores_remove_jellyfin_kodi_rows_of_both_dbs(db, music_db):
    from foreign_music_rows import fingerprint as music_fingerprint
    from foreign_rows import fingerprint as video_fingerprint
    from jfk_helpers import populate_jellyfin_kodi_music, populate_jellyfin_kodi_video
    from jellybear.domain.jellyfin_kodi import removal_order

    routed = RoutedLibraryStore(KodiVideoStore(db.conn, db.profile, db.jb_path),
                                music_db.store)
    video_before, music_before = video_fingerprint(db.conn), music_fingerprint(music_db.conn)
    rows = (populate_jellyfin_kodi_video(db.conn)
            + populate_jellyfin_kodi_music(music_db.conn))
    with routed.transaction() as tx:
        removed = []
        for row in removal_order(rows):
            with tx.item(row.jellyfin_id):
                removed.append(tx.remove_jellyfin_kodi(row, False))
        shared = tx.sweep_jellyfin_kodi()
    assert sum(removed) == 9 + 4  # movies, episodes, seasons, show, clip; songs
    # no foreign rows here: every shared row of theirs is unlinked (video 8, music 2 albums,
    # 2 artists, 2 genres)
    assert shared == 8 + 6
    assert video_fingerprint(db.conn) == video_before
    assert music_fingerprint(music_db.conn) == music_before


def test_move_without_music_store_keeps_the_music_rows(video, log):
    from fakes import FakeJfkSource, FakeSignal
    from jellybear.adapters.mapping.store import SqliteMappingStore
    from jellybear.app.jellyfin_kodi_move import MOVE_KEY, MoveService, Moved

    mapping = SqliteMappingStore(":memory:")
    service = MoveService(RoutedLibraryStore(video, None), FakeJfkSource([JFK_SONG, JFK_MOVIE]),
                          mapping, FakeSignal())
    service.request()

    assert service.run() == Moved(1, 1, 1, True, False, no_music=1)
    assert mapping.meta_get(MOVE_KEY) == "kept:fp1"
    assert service.pending()
