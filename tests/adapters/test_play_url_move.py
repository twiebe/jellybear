"""0.3.1: rows 0.3.0 wrote (play/<cid>/<id>, series and library tops at <cid>/<id>/) move in
place to their kind folder and under show/, and the path rows with content that Kodi's clean
deletes come back, at every drift repair."""
import logging
import os
from contextlib import contextmanager
import shutil
import sqlite3
from types import SimpleNamespace

import pytest

from fakes import (FakeClock, FakeMediaServer, FakeSignal, FakeUi, raw_item, server_items,
                   write_items)
from foreign_rows import fingerprint, populate
from jellybear.adapters.kodi import check_exists
from jellybear.adapters.kodi_db.schema import open_checked
from jellybear.adapters.kodi_db.video_writer import KodiVideoStore, RetryPolicy
from jellybear.adapters.mapping.store import SqliteMappingStore
from jellybear.app.sync_service import SyncService
from jellybear.domain.gate import KodiState
from jellybear.domain.model import Connection, ItemRef, Library, LibraryChoice, Mode
from jellybear.ports.library_store import StoreBusy
from kodi_video_helpers import (FIXTURES, OURS, PLAY, SERIES_ROW, SHOW, insert_foreign_movie,
                                insert_foreign_show)

CONN = Connection("c1", "srv", "http://jf:8096", "Jelly", "u1", "ann", True, "dev")
OTHER = Connection("c2", "srv2", "http://jf2:8096", "Jelly 2", "u2", "bob", True, "dev")
MOVIES = Library("lib-m", "Movies", "movies")
SHOWS = Library("lib-s", "Shows", "tvshows")
CLIPS = Library("lib-v", "Clips", "musicvideos")

IDLE = KodiState(video_playing=False, playing=None, modal_dialog=False, idle_seconds=0,
                 screensaver=False, seconds_since_stop=999.0)
KIND_OF = {"m1": "movie", "e1": "episode", "e2": "episode", "mv1": "musicvideo"}
FOLDERS = {"movie": ("movies", "metadata.local", 1, 0),
           "episode": ("tvshows", "metadata.local", 1, 1),
           "musicvideo": ("musicvideos", "metadata.local", 1, 0)}


@contextmanager
def logged(caplog, *names):
    """Our loggers do not propagate: hook the capture in."""
    from jellybear import log
    loggers = [log.get(n) for n in names]
    for logger in loggers:
        logger.addHandler(caplog.handler)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeHandler(caplog.handler)


def service(db, conn):
    return SyncService(conn, db.server, db.store, db.mapping, FakeSignal(), FakeUi(),
                       lambda: IDLE, FakeClock())


@pytest.fixture(params=["MyVideos131.db", "MyVideos150.db"])
def kodi_db(request, tmp_path):
    path = str(tmp_path / request.param)
    shutil.copyfile(os.path.join(FIXTURES, request.param), path)
    jb_path = str(tmp_path / "jellybear.db")
    mapping = SqliteMappingStore(jb_path)
    mapping.save_connection(CONN)
    mapping.save_connection(OTHER)
    conn, profile = open_checked(path)
    store = KodiVideoStore(conn, profile, jb_path)
    server = FakeMediaServer()
    server.libs = [MOVIES, SHOWS, CLIPS]
    for lib in (MOVIES, SHOWS, CLIPS):
        mapping.set_choice(LibraryChoice("srv", lib.id, CONN.id, Mode.SYNC))
    db = SimpleNamespace(path=path, jb=jb_path, conn=conn, mapping=mapping, store=store,
                         server=server)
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
    db.server.raws.setdefault(lib.id, []).extend(raws)
    sync = db.sync if conn is None else service(db, conn)
    write_items(sync, server_items(raws, (conn or CONN).id), lib.id)


def seed_all(db, conn=None):
    seed(db, MOVIES, [raw_item("m1")], conn)
    seed(db, SHOWS, show_raws(), conn)
    seed(db, CLIPS, [raw_item("mv1", "MusicVideo")], conn)


def kref(db, item_id, cid=CONN.id):
    known = db.mapping.get_item(ItemRef(cid, item_id))
    return known[0] if known else None


def one(db, sql, args=()):
    return db.conn.execute(sql, args).fetchone()


def filename(db, item_id, cid=CONN.id):
    return one(db, "SELECT strFilename FROM files WHERE idFile = ?",
               (kref(db, item_id, cid).file_id,))[0]


def to_030(db, cid=CONN.id):
    """The rows as 0.3.0 left them: play/<cid>/<id> (an episode's c18 too), no play folder
    rows, series rows at <cid>/<series>/ without content, library tops at <cid>/<lib>/."""
    rows = db.conn.execute("SELECT idFile, strFilename FROM files WHERE strFilename LIKE ?",
                           (PLAY + cid + "/%/%",)).fetchall()
    for file_id, name in rows:
        old = PLAY + cid + "/" + name.rsplit("/", 1)[1]
        db.conn.execute("UPDATE files SET strFilename = ? WHERE idFile = ?", (old, file_id))
        db.conn.execute("UPDATE episode SET c18 = ? WHERE idFile = ? AND c18 = ?",
                        (old, file_id, name))
    db.conn.execute("DELETE FROM path WHERE strPath LIKE ?", (PLAY + cid + "/%",))
    for path_id, name in db.conn.execute("SELECT idPath, strPath FROM path WHERE strPath LIKE ?",
                                         (SHOW + cid + "/%",)).fetchall():
        db.conn.execute("UPDATE path SET strPath = ? WHERE idPath = ?",
                        (OURS + name[len(SHOW):], path_id))
        db.conn.execute("UPDATE path SET strContent = NULL, strScraper = NULL,"
                        " useFolderNames = NULL WHERE idPath = ? AND idPath IN"
                        " (SELECT idPath FROM tvshowlinkpath)", (path_id,))
    db.conn.commit()


def play_state(db, item_id):
    """What Kodi keeps of the item: its ids, play count, resume point, stream details."""
    k = kref(db, item_id)
    return (k, one(db, "SELECT idPath, playCount, lastPlayed FROM files WHERE idFile = ?",
                   (k.file_id,)),
            db.conn.execute("SELECT timeInSeconds, totalTimeInSeconds, type FROM bookmark"
                            " WHERE idFile = ?", (k.file_id,)).fetchall(),
            db.conn.execute("SELECT iStreamType, strVideoCodec, strAudioCodec FROM streamdetails"
                            " WHERE idFile = ? ORDER BY iStreamType, strVideoCodec,"
                            " strAudioCodec", (k.file_id,)).fetchall())


def watched(db, item_id):
    k = kref(db, item_id)
    db.conn.execute("UPDATE files SET playCount = 1, lastPlayed = '2026-11-30 20:00:00'"
                    " WHERE idFile = ?", (k.file_id,))
    db.conn.execute("INSERT INTO bookmark(idFile, timeInSeconds, totalTimeInSeconds, player,"
                    " type) VALUES (?, 120.0, 600.0, 'VideoPlayer', 1)", (k.file_id,))
    db.conn.execute("INSERT INTO streamdetails(idFile, iStreamType, strAudioCodec)"
                    " VALUES (?, 1, 'kdev')", (k.file_id,))
    db.conn.commit()


def base_path(db, item_id):
    """episode.c18, VIDEODB_ID_EPISODE_BASEPATH: our writer sets it to the play URL."""
    return one(db, "SELECT c18 FROM episode WHERE idEpisode = ?",
               (kref(db, item_id).kodi_id,))[0]


def series_path(db, item_id="s1", cid=CONN.id):
    return one(db, "SELECT strPath FROM path WHERE idPath = ?",
               (kref(db, item_id, cid).path_id,))[0]


def folder(db, cid, kind):
    return one(db, "SELECT strContent, strScraper, noUpdate, useFolderNames FROM path"
                   " WHERE strPath = ?", (PLAY + "%s/%s/" % (cid, kind),))


def move(db, cid=CONN.id):
    with db.store.transaction() as tx:
        return tx.move_play_urls(cid)


def writes(db, call):
    """The statements ``call`` runs that change a row."""
    statements = []
    db.conn.set_trace_callback(statements.append)
    try:
        result = call()
    finally:
        db.conn.set_trace_callback(None)
    return result, [s for s in statements
                    if s.lstrip().split(None, 1)[0].upper() in ("INSERT", "UPDATE", "DELETE")]


# the move


def test_old_rows_move_in_place(kodi_db):
    db = kodi_db
    seed_all(db)
    for item_id in KIND_OF:
        watched(db, item_id)
    to_030(db)
    assert filename(db, "m1") == PLAY + "c1/m1"
    assert base_path(db, "e1") == PLAY + "c1/e1"
    # a c18 that is not the old URL is not ours to change
    db.conn.execute("UPDATE episode SET c18 = 'kdev://elsewhere/' WHERE idEpisode = ?",
                    (kref(db, "e2").kodi_id,))
    db.conn.commit()
    before = {item_id: play_state(db, item_id) for item_id in KIND_OF}

    assert move(db) == 4

    assert base_path(db, "e1") == PLAY + "c1/episode/e1"
    assert base_path(db, "e2") == "kdev://elsewhere/"

    for item_id, kind in KIND_OF.items():
        assert filename(db, item_id) == PLAY + "c1/%s/%s" % (kind, item_id)
        assert play_state(db, item_id) == before[item_id]
        assert one(db, "SELECT p.strPath FROM files f JOIN path p ON p.idPath = f.idPath"
                       " WHERE f.idFile = ?", (kref(db, item_id).file_id,)) == (OURS,)
        assert folder(db, "c1", kind) == FOLDERS[kind]
    assert one(db, "SELECT idFile FROM movie WHERE idMovie = ?", (kref(db, "m1").kodi_id,)) == (
        kref(db, "m1").file_id,)
    with db.store.reading() as reader:
        assert reader.existing(CONN.id, {i: kref(db, i) for i in KIND_OF}) == set(KIND_OF)


def test_move_is_idempotent(kodi_db):
    db = kodi_db
    seed_all(db)
    to_030(db)
    assert move(db) == 4

    moved, statements = writes(db, lambda: move(db))

    assert moved == 0 and statements == []
    assert base_path(db, "e1") == PLAY + "c1/episode/e1"
    with db.store.transaction() as tx:          # the rest of the repair's first step
        tx.move_show_paths(CONN.id)
        tx.restore_content_paths(CONN.id)
    with db.store.reading() as reader:
        assert not reader.paths_due(CONN.id)


def test_move_skips_foreign_rows(kodi_db):
    db = kodi_db
    populate(db.conn)
    seed_all(db)
    seed(db, MOVIES, [raw_item("x1")], OTHER)
    to_030(db)
    to_030(db, OTHER.id)
    # a row of another add-on spelled like ours in other case, and a file under our
    # prefix that no movie, episode or music video plays (Kodi's own, from a browse play)
    insert_foreign_movie(db.conn, filename="plugin://plugin.video.JELLYBEAR/play/c1/m9",
                         path="plugin://plugin.video.JELLYBEAR/")
    root = one(db, "SELECT idPath FROM path WHERE strPath = ?", (OURS,))[0]
    db.conn.execute("INSERT INTO files(idPath, strFilename) VALUES (?, ?)",
                    (root, PLAY + "c1/z9"))
    db.conn.commit()
    before = fingerprint(db.conn)

    assert move(db) == 4

    assert fingerprint(db.conn) == before
    assert filename(db, "x1", OTHER.id) == PLAY + "c2/x1"       # its own repair moves it
    assert folder(db, OTHER.id, "movie") is None
    assert one(db, "SELECT COUNT(*) FROM files WHERE strFilename = ?",
               ("plugin://plugin.video.JELLYBEAR/play/c1/m9",)) == (1,)
    assert one(db, "SELECT COUNT(*) FROM files WHERE strFilename = ?", (PLAY + "c1/z9",)) == (1,)

    assert move(db, OTHER.id) == 1
    assert filename(db, "x1", OTHER.id) == PLAY + "c2/movie/x1"
    assert filename(db, "m1") == PLAY + "c1/movie/m1"
    assert fingerprint(db.conn) == before


def test_move_skips_a_taken_new_url(kodi_db, caplog):
    db = kodi_db
    seed_all(db)
    to_030(db)
    # Kodi's index made unique, as a Kodi DB may have it
    db.conn.execute("CREATE UNIQUE INDEX kdev_files ON files(idPath, strFilename)")
    root = kref(db, "m1").path_id
    db.conn.execute("INSERT INTO files(idPath, strFilename) VALUES (?, ?)",
                    (root, PLAY + "c1/movie/m1"))
    db.conn.commit()

    with logged(caplog, "kodi_db.video_writer"):
        assert move(db) == 3

    assert filename(db, "m1") == PLAY + "c1/m1"
    assert filename(db, "e1") == PLAY + "c1/episode/e1"
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1
    with db.store.transaction() as tx:          # the rest of the repair's first step
        tx.move_show_paths(CONN.id)
        tx.restore_content_paths(CONN.id)
    with db.store.reading() as reader:          # nothing left that a write could change
        assert not reader.paths_due(CONN.id)


def test_a_file_the_db_refuses_to_rename_stays_and_the_others_move(kodi_db, caplog,
                                                                    monkeypatch):
    from jellybear.adapters.kodi_db import video_writer
    db = kodi_db
    seed_all(db)
    to_030(db)
    db.conn.execute("CREATE UNIQUE INDEX kdev_files ON files(idPath, strFilename)")
    db.conn.execute("INSERT INTO files(idPath, strFilename) VALUES (?, ?)",
                    (kref(db, "m1").path_id, PLAY + "c1/movie/m1"))
    db.conn.commit()
    monkeypatch.setattr(video_writer._Txn, "_taken", lambda self, path_id, name: False)

    with logged(caplog, "kodi_db.video_writer"):
        assert move(db) == 3

    assert filename(db, "m1") == PLAY + "c1/m1"
    assert filename(db, "mv1") == PLAY + "c1/musicvideo/mv1"
    assert "UNIQUE" in caplog.text


def test_a_mid_form_row_is_left_alone(kodi_db):
    """Only play/<cid>/<id> moves: a kind URL or a longer name is not 0.3.0's."""
    db = kodi_db
    seed(db, MOVIES, [raw_item("m1"), raw_item("m2")])
    db.conn.execute("UPDATE files SET strFilename = ? WHERE idFile = ?",
                    (PLAY + "c1/other/m2", kref(db, "m2").file_id))
    db.conn.commit()

    assert move(db) == 0
    assert filename(db, "m1") == PLAY + "c1/movie/m1"
    assert filename(db, "m2") == PLAY + "c1/other/m2"


# series rows and library tops move under show/


def move_shows(db, cid=CONN.id):
    with db.store.transaction() as tx:
        return tx.move_show_paths(cid)


def show_state(db, cid=CONN.id):
    """What hangs on the series row's idPath: the show, its link, the seasons and episodes
    with their c19, the mapping, and the row's parent."""
    return (shows_of(db), db.mapping.items_of(cid),
            db.conn.execute("SELECT idSeason, idShow, season FROM seasons ORDER BY idSeason")
            .fetchall())


def test_show_paths_move_in_place(kodi_db, caplog):
    db = kodi_db
    populate(db.conn)
    seed_all(db)
    watched(db, "e1")
    paths = our_paths(db)
    state = show_state(db)
    series_id = kref(db, "s1").path_id
    top_id = one(db, "SELECT idParentPath FROM path WHERE idPath = ?", (series_id,))[0]
    to_030(db)
    assert one(db, "SELECT strPath, strContent, idParentPath FROM path WHERE idPath = ?",
               (series_id,)) == (OURS + "c1/s1/", None, top_id)
    assert one(db, "SELECT strPath FROM path WHERE idPath = ?", (top_id,)) == (
        OURS + "c1/lib-s/",)
    before = fingerprint(db.conn)
    db.server.calls.clear()

    with logged(caplog, "app.sync_service"):
        assert db.sync.repair_drift() == {}

    assert our_paths(db) == paths
    assert show_state(db) == state
    assert one(db, "SELECT strPath FROM path WHERE idPath = ?", (series_id,)) == (
        SHOW + "c1/s1/",)
    assert one(db, "SELECT strPath FROM path WHERE idPath = ?", (top_id,)) == (
        SHOW + "c1/lib-s/",)
    assert play_state(db, "e1")[1][1] == 1
    assert db.server.calls == []
    assert fingerprint(db.conn) == before
    assert "drift: 2 show paths of ours moved under show/" in caplog.text
    with db.store.reading() as reader:
        assert not reader.paths_due(CONN.id)

    result, statements = writes(db, db.sync.repair_drift)

    assert result == {} and statements == []
    assert move_shows(db) == 0


def test_show_move_touches_only_our_mapped_rows(kodi_db):
    db = kodi_db
    populate(db.conn)
    seed(db, SHOWS, show_raws())
    seed(db, SHOWS, [raw_item("s9", "Series")], OTHER)
    to_030(db)
    to_030(db, OTHER.id)
    # lookalikes in other case, and a show under our 0.3.0 form that is not mapped
    insert_foreign_show(db.conn, path="Plugin://plugin.video.jellybear/c1/s1/")
    insert_foreign_show(db.conn, path="plugin://plugin.video.JELLYBEAR/c1/lib-s/")
    insert_foreign_show(db.conn, path=OURS + "c1/zz/")
    db.conn.commit()
    before = fingerprint(db.conn)
    other_paths = db.conn.execute("SELECT * FROM path WHERE strPath LIKE ?"
                                  " ORDER BY idPath", (OURS + "c2/%",)).fetchall()

    assert move_shows(db) == 2

    assert fingerprint(db.conn) == before
    assert db.conn.execute("SELECT * FROM path WHERE strPath LIKE ? ORDER BY idPath",
                           (OURS + "c2/%",)).fetchall() == other_paths
    assert one(db, "SELECT COUNT(*) FROM path WHERE strPath = ?", (OURS + "c1/zz/",)) == (1,)
    for name in ("Plugin://plugin.video.jellybear/c1/s1/",
                 "plugin://plugin.video.JELLYBEAR/c1/lib-s/"):
        assert one(db, "SELECT COUNT(*) FROM path WHERE strPath = ?", (name,)) == (1,)
    assert one(db, "SELECT COUNT(*) FROM path WHERE strPath IN (?, ?)",
               (SHOW + "c1/s1/", SHOW + "c1/lib-s/")) == (2,)

    assert move_shows(db, OTHER.id) == 2
    assert one(db, "SELECT COUNT(*) FROM path WHERE strPath LIKE ?", (OURS + "c2/%",)) == (0,)


def test_show_move_skips_a_taken_series_path(kodi_db, caplog):
    db = kodi_db
    seed(db, SHOWS, show_raws())
    to_030(db)
    db.conn.execute("INSERT INTO path(strPath) VALUES (?)", (SHOW + "c1/s1/",))
    db.conn.commit()

    with logged(caplog, "kodi_db.video_writer", "app.sync_service"):
        db.sync.repair_drift()

    assert one(db, "SELECT strPath FROM path WHERE idPath = ?", (kref(db, "s1").path_id,)) == (
        OURS + "c1/s1/",)
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1
    assert "drift: 1 show paths of ours moved under show/" in caplog.text   # the top only
    with db.store.reading() as reader:
        assert not reader.paths_due(CONN.id)


def test_a_taken_top_path_takes_the_series_and_the_old_top_goes(kodi_db):
    db = kodi_db
    seed(db, SHOWS, show_raws())
    paths = our_paths(db)
    to_030(db)
    db.conn.execute("DELETE FROM path WHERE strPath = ?", (OURS + "c1/lib-s/",))
    db.conn.execute("INSERT INTO path(strPath, strContent) VALUES (?, 'tvshows')",
                    (OURS + "c1/lib-s/",))
    old_top = db.conn.execute("SELECT max(idPath) FROM path").fetchone()[0]
    db.conn.execute("UPDATE path SET idParentPath = ? WHERE strPath = ?",
                    (old_top, OURS + "c1/s1/"))
    db.conn.execute("INSERT INTO path(strPath) VALUES (?)", (SHOW + "c1/lib-s/",))
    db.conn.commit()

    db.sync.repair_drift()

    assert our_paths(db) == paths
    assert one(db, "SELECT COUNT(*) FROM path WHERE idPath = ?", (old_top,)) == (0,)


def test_a_show_write_before_the_repair_moves_first(kodi_db):
    """An upsert of a mapped show whose row is still at <cid>/<series>/ must not add a
    second show."""
    db = kodi_db
    seed(db, SHOWS, show_raws())
    state = show_state(db)
    to_030(db)
    sync = service(db, CONN)

    write_items(sync, server_items([dict(r, Etag="e2") for r in show_raws()], CONN.id),
                SHOWS.id)

    assert show_state(db)[0] == state[0]
    assert {i: k for i, (k, _) in db.mapping.items_of(CONN.id).items()} == {
        i: k for i, (k, _) in state[1].items()}
    assert one(db, "SELECT COUNT(*) FROM tvshow") == (1,)
    assert one(db, "SELECT strPath FROM path WHERE idPath = ?", (kref(db, "s1").path_id,)) == (
        SHOW + "c1/s1/",)


# drift repair


def test_repair_drift_keeps_old_rows_mapped(kodi_db, caplog):
    db = kodi_db
    populate(db.conn)
    seed_all(db)
    watched(db, "m1")
    to_030(db)
    before = fingerprint(db.conn)
    mapped = db.mapping.items_of(CONN.id)
    state = play_state(db, "m1")
    counts = [one(db, "SELECT COUNT(*) FROM %s" % t)[0]
              for t in ("movie", "episode", "musicvideo", "tvshow", "seasons", "files")]
    db.server.calls.clear()

    with logged(caplog, "app.sync_service"):
        assert db.sync.repair_drift() == {}

    assert db.mapping.items_of(CONN.id) == mapped           # no mapping row dropped
    assert db.server.calls == []                            # nothing fetched again
    assert [one(db, "SELECT COUNT(*) FROM %s" % t)[0]       # no stray removed
            for t in ("movie", "episode", "musicvideo", "tvshow", "seasons", "files")] == counts
    assert filename(db, "m1") == PLAY + "c1/movie/m1"
    assert play_state(db, "m1") == state
    assert fingerprint(db.conn) == before
    assert "drift: 4 files of ours moved to their kind folder" in caplog.text


def test_move_after_kodi_db_copy(kodi_db):
    """Kodi's upgrade copies the old DB (or one is restored): the next start moves again."""
    db = kodi_db
    seed_all(db)
    to_030(db)
    db.sync.repair_drift()
    ids = {item_id: kref(db, item_id) for item_id in KIND_OF}
    to_030(db)

    service(db, CONN).repair_drift()

    for item_id, kind in KIND_OF.items():
        assert filename(db, item_id) == PLAY + "c1/%s/%s" % (kind, item_id)
        assert kref(db, item_id) == ids[item_id]
        assert folder(db, "c1", kind) == FOLDERS[kind]
    assert series_path(db) == SHOW + "c1/s1/"


def test_store_busy_during_the_move_raises_and_the_next_repair_moves(kodi_db):
    db = kodi_db
    seed_all(db)
    to_030(db)
    mapped = db.mapping.items_of(CONN.id)
    db.store._cur._retry = RetryPolicy(attempts=1, wait_s=0)
    other = sqlite3.connect(db.path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(StoreBusy):
            db.sync.repair_drift()
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert filename(db, "m1") == PLAY + "c1/m1"
    assert series_path(db) == OURS + "c1/s1/"
    assert db.mapping.items_of(CONN.id) == mapped

    assert db.sync.repair_drift() == {}

    assert filename(db, "m1") == PLAY + "c1/movie/m1"
    assert series_path(db) == SHOW + "c1/s1/"
    assert db.mapping.items_of(CONN.id) == mapped


def test_a_sync_write_before_the_repair_moves_first(kodi_db):
    """A write that comes before the start's repair (its DB was busy) must not add a second
    row next to the 0.3.0 one."""
    db = kodi_db
    seed(db, MOVIES, [raw_item("m1")])
    to_030(db)
    old = kref(db, "m1")
    sync = service(db, CONN)

    write_items(sync, server_items([raw_item("m1", etag="e2")], CONN.id), MOVIES.id)

    assert kref(db, "m1") == old
    assert filename(db, "m1") == PLAY + "c1/movie/m1"
    assert one(db, "SELECT COUNT(*) FROM movie") == (1,)


def test_removing_an_old_row_before_the_repair_moves_first(kodi_db):
    from jellybear.domain.events import Change, ChangeKind
    db = kodi_db
    seed(db, MOVIES, [raw_item("m1")])
    to_030(db)
    ref = ItemRef(CONN.id, "m1")

    service(db, CONN).apply({ref: Change(ref, ChangeKind.REMOVED)})

    assert kref(db, "m1") is None
    assert one(db, "SELECT COUNT(*) FROM movie") == (0,)


# Kodi's clean deletes our path rows with content


def kodi_clean_paths(db):
    """CVideoDatabase::CleanDatabase (VideoDatabase.cpp:10180ff), "Cleaning paths that
    don't exist and have content set", as Kodi 21 runs it in a clean limited to a directory
    (no delete decisions): a row with content goes unless it exists. A plugin row exists
    only under a medialibraryscanpath of its content (PluginDirectory.cpp:507ff, ours:
    tvshows "show/") and when check_exists says so. Then tvshowlinkpath and "Cleaning tvshow
    table" (:10228ff). Only our rows here, so the foreign ones show they stay."""
    rows = db.conn.execute(
        "SELECT idPath, strPath, strContent FROM path WHERE NOT ((strContent IS NULL OR"
        " strContent = '') AND (strSettings IS NULL OR strSettings = '') AND (strHash IS NULL"
        " OR strHash = '') AND (exclude IS NULL OR exclude != 1)) AND substr(strPath, 1, ?) = ?",
        (len(OURS), OURS)).fetchall()
    gone = [(path_id,) for path_id, name, content in rows
            if not (content == "tvshows" and name.startswith(SHOW)
                    and check_exists.exists(name, db.jb))]
    db.conn.executemany("DELETE FROM path WHERE idPath = ?", gone)
    db.conn.execute("DELETE FROM tvshowlinkpath WHERE NOT EXISTS"
                    " (SELECT 1 FROM path WHERE path.idPath = tvshowlinkpath.idPath)")
    db.conn.execute("DELETE FROM tvshow WHERE NOT EXISTS (SELECT 1 FROM tvshowlinkpath"
                    " WHERE tvshowlinkpath.idShow = tvshow.idShow)")
    db.conn.commit()


def our_paths(db):
    """Our path rows by name, with content, scraper, noUpdate, useFolderNames and the name
    of their parent."""
    return sorted(db.conn.execute(
        "SELECT p.strPath, p.strContent, p.strScraper, p.noUpdate, p.useFolderNames,"
        " parent.strPath FROM path p LEFT JOIN path parent ON parent.idPath = p.idParentPath"
        " WHERE substr(p.strPath, 1, ?) = ?", (len(OURS), OURS)).fetchall())


def shows_of(db):
    """Our shows with their link, series row and its parent, and their episodes' c19."""
    return (db.conn.execute(
        "SELECT t.idShow, t.c00, l.idPath, p.strPath, p.strContent, p.strScraper, p.noUpdate,"
        " p.useFolderNames, p.idParentPath FROM tvshow t JOIN tvshowlinkpath l"
        " ON l.idShow = t.idShow JOIN path p ON p.idPath = l.idPath"
        " WHERE substr(p.strPath, 1, ?) = ? ORDER BY t.idShow", (len(OURS), OURS)).fetchall(),
        db.conn.execute("SELECT idEpisode, idShow, c19 FROM episode ORDER BY idEpisode")
        .fetchall())


def test_kodis_clean_keeps_our_shows(kodi_db, caplog):
    """Kodi 21 deletes a plugin's series row with content in a clean limited to a directory,
    then its link and the show, unless check_exists vouches for the row."""
    db = kodi_db
    populate(db.conn)
    seed_all(db)
    seed(db, SHOWS, [raw_item("s9", "Series")], OTHER)
    paths = our_paths(db)
    shows = shows_of(db)
    by_name = {p[0]: p[1:] for p in paths}
    top = SHOW + "c1/lib-s/"
    assert by_name[top][:3] == ("tvshows", "metadata.local", 1)
    assert by_name[SHOW + "c1/s1/"] == SERIES_ROW + (top,)
    mapped = db.mapping.items_of(CONN.id)
    before = fingerprint(db.conn)

    kodi_clean_paths(db)

    assert shows_of(db) == shows
    assert folder(db, "c1", "movie") is None         # play/ is no scan path: back by the repair
    db.server.calls.clear()
    with logged(caplog, "app.sync_service"):
        assert db.sync.repair_drift() == {}
    assert our_paths(db) == paths
    assert shows_of(db) == shows
    assert db.mapping.items_of(CONN.id) == mapped
    assert db.server.calls == []
    assert fingerprint(db.conn) == before
    assert "drift: 3 path rows of ours restored" in caplog.text   # the 3 kind folders


def test_kodis_clean_drops_the_shows_of_a_removed_connection(kodi_db):
    db = kodi_db
    seed(db, SHOWS, show_raws())
    seed(db, SHOWS, [raw_item("s9", "Series")], OTHER)
    db.mapping.remove_connection(OTHER.id)

    kodi_clean_paths(db)

    assert [row[3] for row in shows_of(db)[0]] == [SHOW + "c1/s1/"]
    assert one(db, "SELECT COUNT(*) FROM path WHERE strPath LIKE ?", (SHOW + "c2/%",)) == (0,)


def test_repair_restores_our_paths_after_kodis_clean(kodi_db, caplog):
    """Any clean: the kind folders, and a library top or series row that lost its content
    or parent anyway, come back the same."""
    db = kodi_db
    populate(db.conn)
    seed_all(db)
    seed(db, SHOWS, [raw_item("s9", "Series")], OTHER)
    paths = our_paths(db)
    mapped = db.mapping.items_of(CONN.id)
    before = fingerprint(db.conn)
    top = SHOW + "c1/lib-s/"
    db.conn.execute("DELETE FROM path WHERE strPath LIKE ?", (PLAY + "%",))
    db.conn.execute("DELETE FROM path WHERE strPath IN (?, ?)", (top, SHOW + "c2/lib-s/"))
    db.conn.execute("UPDATE path SET strContent = NULL, useFolderNames = 0 WHERE strPath IN"
                    " (?, ?)", (SHOW + "c1/s1/", SHOW + "c2/s9/"))
    db.conn.commit()
    db.server.calls.clear()

    with logged(caplog, "app.sync_service"):
        assert db.sync.repair_drift() == {}

    def own(rows, cid):
        return [p for p in rows if p[0] in (OURS, OURS + "play/")
                or p[0].startswith((SHOW + cid + "/", PLAY + cid + "/"))]
    # another connection's rows come back with its own repair
    assert own(our_paths(db), "c1") == own(paths, "c1")
    assert db.mapping.items_of(CONN.id) == mapped
    assert db.server.calls == []
    assert fingerprint(db.conn) == before
    # 3 folders, the top, the series row's content, its link
    assert "drift: 6 path rows of ours restored" in caplog.text

    service(db, OTHER).repair_drift()
    assert our_paths(db) == paths


def test_repair_with_our_paths_in_place_writes_nothing(kodi_db):
    db = kodi_db
    seed_all(db)
    db.sync.repair_drift()                      # once per start: the parent paths

    result, statements = writes(db, db.sync.repair_drift)

    assert result == {} and statements == []


def test_a_series_path_linked_to_a_wrong_parent_is_linked_again(kodi_db):
    db = kodi_db
    seed(db, SHOWS, show_raws())
    paths = our_paths(db)
    db.conn.execute("UPDATE path SET idParentPath = NULL WHERE strPath = ?", (SHOW + "c1/s1/",))
    db.conn.execute("UPDATE path SET strContent = 'movies' WHERE strPath = ?",
                    (SHOW + "c1/lib-s/",))
    db.conn.commit()

    db.sync.repair_drift()

    assert our_paths(db) == paths


def test_restore_leaves_lookalike_paths_alone(kodi_db):
    """A foreign path in other case, a foreign show under it: never ours."""
    db = kodi_db
    seed(db, SHOWS, show_raws())
    insert_foreign_show(db.conn, path="Plugin://plugin.video.jellybear/c1/s1/")
    insert_foreign_show(db.conn, path="Plugin://plugin.video.jellybear/show/c1/s1/")
    for lookalike in ("Plugin://plugin.video.jellybear/c1/lib-s/",
                      "Plugin://plugin.video.jellybear/show/c1/lib-s/"):
        db.conn.execute("INSERT INTO path(strPath, strContent) VALUES (?, 'movies')",
                        (lookalike,))
    db.conn.commit()
    foreign = db.conn.execute("SELECT * FROM path WHERE substr(strPath, 1, ?) != ?"
                              " ORDER BY idPath", (len(OURS), OURS)).fetchall()
    kodi_clean_paths(db)

    db.sync.repair_drift()

    assert db.conn.execute("SELECT * FROM path WHERE substr(strPath, 1, ?) != ?"
                           " ORDER BY idPath", (len(OURS), OURS)).fetchall() == foreign
    assert folder(db, "c1", "episode") == FOLDERS["episode"]
