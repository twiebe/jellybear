"""repair_drift against a real Kodi video DB."""
import os
import shutil
from types import SimpleNamespace

import pytest

from fakes import FakeClock, FakeMediaServer, FakeSignal, FakeUi, raw_item, server_items, write_items
from foreign_rows import fingerprint, populate
from jellybear.adapters.kodi_db.schema import open_checked
from jellybear.adapters.kodi_db.video_writer import KodiVideoStore
from jellybear.adapters.mapping.store import SqliteMappingStore
from jellybear.app.sync_service import SyncService
from jellybear.domain.gate import KodiState
from jellybear.domain.model import (Connection, ItemRef, KodiRef, Library, LibraryChoice, Mode,
                                    UserData)
from kodi_video_helpers import FIXTURES, PLAY, insert_foreign_movie, insert_foreign_show

CONN = Connection("c1", "srv", "http://jf:8096", "Jelly", "u1", "ann", True, "dev")
OTHER = Connection("c2", "srv2", "http://jf2:8096", "Jelly 2", "u2", "bob", True, "dev")
MOVIES = Library("lib-m", "Movies", "movies")
SHOWS = Library("lib-s", "Shows", "tvshows")

IDLE = KodiState(video_playing=False, playing=None, modal_dialog=False, idle_seconds=0,
                 screensaver=False, seconds_since_stop=999.0)


def service(db, conn):
    return SyncService(conn, db.server, db.store, db.mapping, FakeSignal(), FakeUi(),
                       lambda: IDLE, FakeClock())


@pytest.fixture(params=["MyVideos131.db", "MyVideos150.db"])
def kodi_db(request, tmp_path):
    path = str(tmp_path / request.param)
    shutil.copyfile(os.path.join(FIXTURES, request.param), path)
    jb_path = str(tmp_path / "jellybear.db")
    mapping = SqliteMappingStore(jb_path)
    conn, profile = open_checked(path)
    store = KodiVideoStore(conn, profile, jb_path)
    server = FakeMediaServer()
    server.libs = [MOVIES, SHOWS]
    for lib in (MOVIES, SHOWS):
        mapping.set_choice(LibraryChoice("srv", lib.id, CONN.id, Mode.SYNC))
    db = SimpleNamespace(conn=conn, mapping=mapping, store=store, server=server)
    db.sync = service(db, CONN)
    yield db
    conn.close()
    mapping.close()


def show_raws():
    return [raw_item("s1", "Series"),
            raw_item("se1", "Season", SeriesId="s1", IndexNumber=1),
            raw_item("e1", "Episode", SeriesId="s1", SeasonId="se1", ParentIndexNumber=1,
                     IndexNumber=1),
            raw_item("e2", "Episode", SeriesId="s1", SeasonId="se1", ParentIndexNumber=1,
                     IndexNumber=2)]


def seed(db, lib, raws, conn=None):
    """Write ``raws`` as ``conn``'s sync would (default: db.sync's CONN)."""
    db.server.raws.setdefault(lib.id, []).extend(raws)
    sync = db.sync if conn is None else service(db, conn)
    write_items(sync, server_items(raws, (conn or CONN).id), lib.id)


def kref(db, item_id, cid=CONN.id):
    known = db.mapping.get_item(ItemRef(cid, item_id))
    return known[0] if known else None


def one(db, sql, args=()):
    return db.conn.execute(sql, args).fetchone()


def our_movies(db, cid=CONN.id):
    return sorted(r[0] for r in db.conn.execute(
        "SELECT f.strFilename FROM movie m JOIN files f ON f.idFile = m.idFile"
        " WHERE f.strFilename LIKE ?", (PLAY + cid + "/%",)))


def test_drift_repair_restores_rows_kodi_cleaned(kodi_db):
    db = kodi_db
    populate(db.conn)
    before = fingerprint(db.conn)
    seed(db, MOVIES, [raw_item("m1"), raw_item("m2")])
    seed(db, SHOWS, show_raws())
    gone_movie, kept_movie, gone_episode = kref(db, "m1"), kref(db, "m2"), kref(db, "e2")
    # Kodi's clean library removed a movie and an episode of ours
    db.conn.execute("DELETE FROM movie WHERE idMovie = ?", (gone_movie.kodi_id,))
    db.conn.execute("DELETE FROM files WHERE idFile = ?", (gone_movie.file_id,))
    db.conn.execute("DELETE FROM episode WHERE idEpisode = ?", (gone_episode.kodi_id,))
    db.conn.execute("DELETE FROM files WHERE idFile = ?", (gone_episode.file_id,))

    db.sync.repair_drift()

    restored = kref(db, "m1")
    assert restored is not None and restored.kodi_id != gone_movie.kodi_id
    assert one(db, "SELECT c00 FROM movie WHERE idMovie = ?", (restored.kodi_id,)) == (
        "Title m1",)
    assert kref(db, "m2") == kept_movie
    episode = kref(db, "e2")
    assert episode is not None
    row = one(db, "SELECT idShow, idSeason FROM episode WHERE idEpisode = ?",
              (episode.kodi_id,))
    assert row == (kref(db, "s1").kodi_id, kref(db, "se1").kodi_id)
    assert our_movies(db) == [PLAY + "c1/movie/m1", PLAY + "c1/movie/m2"]
    assert fingerprint(db.conn) == before



def _reused(db):
    """m1's row was removed in Kodi; m2, written later, got its ids. Both map one row."""
    seed(db, MOVIES, [raw_item("m1")])
    stale = kref(db, "m1")
    db.conn.execute("DELETE FROM movie WHERE idMovie = ?", (stale.kodi_id,))
    db.conn.execute("DELETE FROM files WHERE idFile = ?", (stale.file_id,))
    seed(db, MOVIES, [raw_item("m2")])
    assert kref(db, "m2") == stale          # Kodi's tables have no AUTOINCREMENT
    return stale


def test_drift_repair_lets_the_row_s_file_decide_between_two_mapping_rows(kodi_db):
    """I4: the mapping row whose item the row does not play is drift: dropped and fetched
    again; the owner keeps the row."""
    db = kodi_db
    stale = _reused(db)

    db.sync.repair_drift()

    assert kref(db, "m2") == stale
    restored = kref(db, "m1")
    assert restored is not None and restored.kodi_id != stale.kodi_id
    assert our_movies(db) == [PLAY + "c1/movie/m1", PLAY + "c1/movie/m2"]


def test_removing_an_item_leaves_the_row_another_item_got(kodi_db):
    from jellybear.domain.events import Change, ChangeKind
    db = kodi_db
    stale = _reused(db)
    db.server.raws[MOVIES.id] = [r for r in db.server.raws[MOVIES.id] if r["Id"] != "m1"]

    db.sync.apply({ItemRef(CONN.id, "m1"): Change(ItemRef(CONN.id, "m1"), ChangeKind.REMOVED)})

    assert kref(db, "m1") is None
    assert kref(db, "m2") == stale
    assert our_movies(db) == [PLAY + "c1/movie/m2"]

def test_drift_repair_removes_our_unmapped_rows_only(kodi_db):
    db = kodi_db
    populate(db.conn)
    before = fingerprint(db.conn)
    seed(db, MOVIES, [raw_item("m1"), raw_item("m2")])
    seed(db, SHOWS, show_raws())
    seed(db, MOVIES, [raw_item("x1")], conn=OTHER)
    kept = kref(db, "m1")
    # a crash between the Kodi commit and the mapping batch: rows without mapping
    for item_id in ("m2", "s1", "se1", "e1", "e2"):
        db.mapping.drop_item(ItemRef(CONN.id, item_id))
    db.server.raws = {}                       # the server does not have them any more

    db.sync.repair_drift()

    assert our_movies(db) == [PLAY + "c1/movie/m1"]
    assert our_movies(db, OTHER.id) == [PLAY + "c2/movie/x1"]   # another connection's row
    assert kref(db, "m1") == kept
    assert one(db, "SELECT COUNT(*) FROM episode e JOIN files f ON f.idFile = e.idFile"
                   " WHERE f.strFilename LIKE ?", (PLAY + "c1/%",)) == (0,)
    assert one(db, "SELECT COUNT(*) FROM tvshow WHERE c00 = 'Title s1'") == (0,)
    assert fingerprint(db.conn) == before


# v0.2: rows of connections that no longer exist (R20: 32-hex ids, V2)

KEPT = Connection("0123456789abcdef0123456789abcdef", "srv", "http://jf:8096", "Jelly", "u1",
                  "ann", True, "dev")
GONE = Connection("fedcba9876543210fedcba9876543210", "srv2", "http://jf2:8096", "Jelly 2",
                  "u2", "bob", True, "dev2")


class Forgetful:
    def __init__(self, ids=()):
        self.kept = list(ids)

    def ids(self):
        return list(self.kept)

    def forget(self, cid):
        self.kept.remove(cid)


def rebuild(db, secrets=None):
    from jellybear.app.rebuild_service import RebuildService
    db.signal = FakeSignal()
    return RebuildService(db.store, db.mapping, secrets or Forgetful(), db.signal)


def seed_both(db):
    for conn in (KEPT, GONE):
        seed(db, MOVIES, [raw_item("m1")], conn=conn)
        seed(db, SHOWS, [raw_item("s1", "Series"),
                         raw_item("se1", "Season", SeriesId="s1", IndexNumber=1),
                         raw_item("e1", "Episode", SeriesId="s1", SeasonId="se1",
                                  ParentIndexNumber=1, IndexNumber=1)], conn=conn)


def our_rows(db, cid):
    files = PLAY + cid + "/%"
    paths = "plugin://plugin.video.jellybear/show/" + cid + "/%"
    return {
        "movie": one(db, "SELECT COUNT(*) FROM movie m JOIN files f ON f.idFile = m.idFile"
                         " WHERE f.strFilename LIKE ?", (files,))[0],
        "episode": one(db, "SELECT COUNT(*) FROM episode e JOIN files f"
                           " ON f.idFile = e.idFile WHERE f.strFilename LIKE ?", (files,))[0],
        "tvshow": one(db, "SELECT COUNT(*) FROM tvshowlinkpath l JOIN path p"
                          " ON p.idPath = l.idPath WHERE p.strPath LIKE ?", (paths,))[0],
        "season": one(db, "SELECT COUNT(*) FROM seasons s JOIN tvshowlinkpath l"
                          " ON l.idShow = s.idShow JOIN path p ON p.idPath = l.idPath"
                          " WHERE p.strPath LIKE ?", (paths,))[0],
    }


def test_own_connection_ids_reads_files_and_paths(kodi_db):
    db = kodi_db
    populate(db.conn)
    seed(db, MOVIES, [raw_item("m1")], conn=KEPT)
    seed(db, SHOWS, [raw_item("s1", "Series")], conn=GONE)   # a show only
    seed(db, MOVIES, [raw_item("x1")])         # "c1" is no 32-hex id (V2): not listed
    with db.store.transaction() as tx:
        assert sorted(tx.own_connection_ids()) == sorted([KEPT.id, GONE.id])


def test_rows_of_an_unknown_connection_are_removed(kodi_db):
    db = kodi_db
    populate(db.conn)
    before = fingerprint(db.conn)
    db.mapping.save_connection(KEPT)
    seed_both(db)
    kept = our_rows(db, KEPT.id)
    assert kept == {"movie": 1, "episode": 1, "tvshow": 1, "season": 1}
    assert our_rows(db, GONE.id) == kept

    assert rebuild(db).remove_orphans({KEPT.id}) == (4, True)

    assert our_rows(db, GONE.id) == {"movie": 0, "episode": 0, "tvshow": 0, "season": 0}
    assert our_rows(db, KEPT.id) == kept
    assert kref(db, "m1", KEPT.id) is not None
    assert db.mapping.items_of(GONE.id) == {}
    assert db.signal.batches == 1
    with db.store.transaction() as tx:
        assert tx.own_connection_ids() == [KEPT.id]
    assert fingerprint(db.conn) == before


def test_nothing_unknown_removes_nothing(kodi_db):
    db = kodi_db
    seed_both(db)
    assert rebuild(db).remove_orphans({KEPT.id, GONE.id}) == (0, True)
    assert our_rows(db, GONE.id)["movie"] == 1
    assert db.signal.batches == 0


def test_own_connection_ids_skip_case_variants_of_our_prefix(kodi_db):
    # SQLite's LIKE ignores ASCII case; a foreign row spelled like ours is not ours
    db = kodi_db
    seed(db, MOVIES, [raw_item("m1")], conn=KEPT)
    insert_foreign_movie(db.conn, filename="plugin://plugin.video.JELLYBEAR/play/"
                         + GONE.id + "/m1", path="/media/movies/")
    insert_foreign_show(db.conn, path="Plugin://plugin.video.jellybear/" + GONE.id + "/s1/")
    with db.store.transaction() as tx:
        assert tx.own_connection_ids() == [KEPT.id]


def test_drift_repair_gives_old_movies_a_parent_path_once(kodi_db):
    db = kodi_db
    seed(db, MOVIES, [raw_item("m1")])
    seed(db, MOVIES, [raw_item("x1")], conn=OTHER)
    foreign = insert_foreign_movie(db.conn)
    db.conn.execute("UPDATE movie SET c23 = NULL")      # written before v0.2.1
    db.conn.commit()
    ours = kref(db, "m1")

    db.sync.repair_drift()

    rows = dict(db.conn.execute("SELECT idMovie, c23 FROM movie").fetchall())
    assert rows == {ours.kodi_id: str(ours.path_id), kref(db, "x1", OTHER.id).kodi_id: None,
                    foreign.kodi_id: None}
    assert kref(db, "m1") == ours
    # once per service start: a later repair (after Kodi's clean) leaves the column alone
    db.conn.execute("UPDATE movie SET c23 = NULL WHERE idMovie = ?", (ours.kodi_id,))
    db.conn.commit()
    db.sync.repair_drift()
    assert one(db, "SELECT c23 FROM movie WHERE idMovie = ?", (ours.kodi_id,)) == (None,)


# v0.2.1: short transactions (I4)

def test_a_rebuild_in_small_chunks_takes_a_show_after_its_children(kodi_db):
    from jellybear.app.rebuild_service import RebuildService
    db = kodi_db
    populate(db.conn)
    before = fingerprint(db.conn)
    seed(db, MOVIES, [raw_item("m1"), raw_item("m2")])
    seed(db, SHOWS, show_raws())
    service = RebuildService(db.store, db.mapping, Forgetful(), FakeSignal(), chunk=2)
    assert service.rebuild(CONN.id) == (6, True)
    assert our_rows(db, CONN.id) == {"movie": 0, "episode": 0, "tvshow": 0, "season": 0}
    assert db.mapping.items_of(CONN.id) == {}
    assert fingerprint(db.conn) == before


def test_orphan_rows_are_read_without_a_write_lock(kodi_db):
    """Another connection holds Kodi's write lock while the rows are read."""
    import sqlite3
    db = kodi_db
    populate(db.conn)
    db.mapping.save_connection(KEPT)
    seed_both(db)
    path = db.conn.execute("PRAGMA database_list").fetchone()[2]
    other = sqlite3.connect(path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        with db.store.reading() as reader:
            assert sorted(reader.own_connection_ids()) == sorted([KEPT.id, GONE.id])
            assert len(reader.own_rows(GONE.id)) == 4
    finally:
        other.execute("ROLLBACK")
        other.close()


def test_drift_repair_with_nothing_to_write_takes_no_write_lock(kodi_db):
    """Kodi writes meanwhile (it holds the lock): the repair only reads, so it goes on."""
    import sqlite3
    from jellybear.adapters.kodi_db.video_writer import RetryPolicy
    db = kodi_db
    populate(db.conn)
    seed(db, MOVIES, [raw_item("m1"), raw_item("m2")])
    seed(db, SHOWS, show_raws())
    db.sync.repair_drift()                      # once per start: the parent paths
    db.store._cur._retry = RetryPolicy(attempts=1, wait_s=0)
    path = db.conn.execute("PRAGMA database_list").fetchone()[2]
    other = sqlite3.connect(path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        assert db.sync.repair_drift() == {}
    finally:
        other.execute("ROLLBACK")
        other.close()


# M6 of the v0.3 review: the mapped rows are read with one query per type

def _mixed(db):
    """Mapped rows of every kind the video reader knows, some no longer this item's:
    m1 present, m2 gone, m3's row plays a foreign file, m4 and m5 map one row (m5 owns
    it), e2's file plays another item, s2 and se2 lost the show's link, b1 a set of ours and b2
    a gone one."""
    populate(db.conn)
    seed(db, MOVIES, [raw_item("m1"), raw_item("m2"), raw_item("m3")])
    seed(db, SHOWS, show_raws() + [raw_item("s2", "Series"),
                                   raw_item("se2", "Season", SeriesId="s2", IndexNumber=1)])
    gone, foreign = kref(db, "m2"), kref(db, "m3")
    db.conn.execute("DELETE FROM movie WHERE idMovie = ?", (gone.kodi_id,))
    db.conn.execute("UPDATE files SET strFilename = 'plugin://plugin.video.jellyfin/x/1'"
                    " WHERE idFile = ?", (foreign.file_id,))
    seed(db, MOVIES, [raw_item("m4")])
    stale = kref(db, "m4")
    db.conn.execute("DELETE FROM movie WHERE idMovie = ?", (stale.kodi_id,))
    db.conn.execute("DELETE FROM files WHERE idFile = ?", (stale.file_id,))
    seed(db, MOVIES, [raw_item("m5")])
    assert kref(db, "m5") == stale
    db.conn.execute("UPDATE files SET strFilename = ? WHERE idFile = ?",
                    (PLAY + "c1/episode/e1", kref(db, "e2").file_id))
    db.conn.execute("DELETE FROM tvshowlinkpath WHERE idShow = ?", (kref(db, "s2").kodi_id,))
    for item_id, name in (("b1", "Ours"), ("b2", "Gone")):
        set_id = db.conn.execute("INSERT INTO sets(strSet) VALUES (?)", (name,)).lastrowid
        db.mapping.put_item(ItemRef(CONN.id, item_id), MOVIES.id,
                            KodiRef("set", set_id, None, None), "e",
                            UserData(False, 0, 0.0, None, False), kodi_db="video")
    db.conn.execute("DELETE FROM sets WHERE strSet = 'Gone'")
    db.conn.commit()
    return {item_id: k for item_id, (k, _) in db.mapping.items_of(CONN.id).items()}


def test_existing_agrees_with_exists_on_a_mixed_set(kodi_db):
    db = kodi_db
    items = _mixed(db)
    with db.store.reading() as reader:
        one_by_one = {item_id for item_id, k in items.items()
                      if reader.exists(k, ItemRef(CONN.id, item_id))}
        statements = []
        db.conn.set_trace_callback(statements.append)
        try:
            batched = reader.existing(CONN.id, items)
        finally:
            db.conn.set_trace_callback(None)
    assert batched == one_by_one == {"m1", "m5", "s1", "se1", "e1", "b1"}
    # one statement per type: movie, tvshow, season, episode, set
    assert len(statements) == 5


def test_drift_repair_reads_the_mapped_rows_with_a_fixed_number_of_statements(kodi_db):
    db = kodi_db
    seed(db, MOVIES, [raw_item("m%d" % i) for i in range(3)])
    seed(db, SHOWS, show_raws())
    db.sync.repair_drift()                      # once per start: the parent paths

    def statements():
        seen = []
        db.conn.set_trace_callback(seen.append)
        try:
            assert db.sync.repair_drift() == {}
        finally:
            db.conn.set_trace_callback(None)
        return len(seen)
    few = statements()
    seed(db, MOVIES, [raw_item("m%d" % i) for i in range(3, 40)])
    assert statements() == few
