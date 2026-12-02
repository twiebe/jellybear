"""jellyfin-kodi's rows leave Kodi's video DB; nobody else's row changes."""
import os
import shutil
from types import SimpleNamespace

import pytest

from foreign_rows import FOREIGN_SET, JELLYFIN_FILE, fingerprint, populate
from jfk_helpers import JFK, ONLY_ACTOR, ONLY_GENRE, ONLY_TAG, SAGA, populate_jellyfin_kodi_video
from jellybear.adapters.kodi_db import jfk_video
from jellybear.adapters.kodi_db.schema import open_checked
from jellybear.adapters.kodi_db.video_writer import KodiVideoStore
from jellybear.adapters.mapping.store import SqliteMappingStore
from jellybear.domain.errors import ItemError
from jellybear.domain.jellyfin_kodi import JfkRow, removal_order
from kodi_video_helpers import FIXTURES, NO_USER_DATA, count, episode, movie, one, season, series
from shared_marks import mark_shared

JELLYFIN_PATH = "plugin://plugin.video.jellyfin/Movies/"  # foreign_rows' own, not in the mapping


@pytest.fixture(params=["MyVideos131.db", "MyVideos150.db"])
def db(request, tmp_path):
    path = str(tmp_path / request.param)
    shutil.copyfile(os.path.join(FIXTURES, request.param), path)
    jb_path = str(tmp_path / "jellybear.db")
    mapping = SqliteMappingStore(jb_path)
    conn, profile = open_checked(path)
    store = KodiVideoStore(conn, profile, jb_path)
    movies = populate(conn, profile)
    ns = SimpleNamespace(conn=conn, mapping=mapping, store=store, movies=movies, krefs={})
    _jellybear(ns)
    yield ns
    conn.close()
    mapping.close()


def _jellybear(db):
    """One Jellybear movie and one episode (with its show and season), mapped."""
    def up(item, parent=None):
        with db.store.transaction() as tx:
            kref = tx.upsert(item, None, parent)
        db.mapping.put_item(item.ref, item.library_id, kref, item.etag, NO_USER_DATA,
                            kodi_db="video")
        db.krefs[item.ref.item_id] = kref
        return kref

    up(movie("m1", genres=("Drama",)))
    show = up(series("s1"))
    s1 = up(season("se1", 1, "s1"), parent=show)
    up(episode("e1", 1, 1, "s1", "se1"), parent=s1)


def run(db, rows, direct_paths=False):
    """One transaction: every row in removal order, then one sweep."""
    with db.store.transaction() as tx:
        removed = []
        for row in removal_order(rows):
            with tx.item("jellyfin-kodi %s %d" % (row.media_type, row.kodi_id)):
                removed.append(tx.remove_jellyfin_kodi(row, direct_paths))
        shared = tx.sweep_jellyfin_kodi()
    return removed, shared


def theirs(conn, sql, args=()):
    return conn.execute(sql, args).fetchall()


def _media_left(conn, rows):
    left = []
    for r in rows:
        table, column = {"movie": ("movie", "idMovie"), "episode": ("episode", "idEpisode"),
                         "season": ("seasons", "idSeason"), "tvshow": ("tvshow", "idShow"),
                         "musicvideo": ("musicvideo", "idMVideo"),
                         "set": ("sets", "idSet")}[r.media_type]
        if count(conn, table, "%s = ?" % column, (r.kodi_id,)):
            left.append(r)
    return left


def test_removes_all_jellyfin_kodi_rows(db):
    before = fingerprint(db.conn)
    rows = populate_jellyfin_kodi_video(db.conn)
    file_ids = [r.file_id for r in rows if r.file_id]
    media = [(r.kodi_id, r.media_type) for r in rows]

    removed, shared = run(db, rows)

    c = db.conn
    assert removed == [r.media_type != "set" for r in removal_order(rows)]
    assert _media_left(c, rows) == []
    assert theirs(c, "SELECT strFilename FROM files WHERE strFilename LIKE ?",
                  (JFK + "%",)) == [(JELLYFIN_FILE,)]
    assert theirs(c, "SELECT strPath FROM path WHERE strPath LIKE ?",
                  (JFK + "%",)) == [(JELLYFIN_PATH,)]
    assert count(c, "seasons", "idShow NOT IN (SELECT idShow FROM tvshow)") == 0
    marks = ",".join("?" * len(file_ids))
    for table in ("bookmark", "streamdetails"):
        assert count(c, table, "idFile IN (%s)" % marks, file_ids) == 0
    for table in ("art", "uniqueid", "rating", "actor_link", "genre_link", "tag_link"):
        left = [m for m in media if count(c, table, "media_id = ? AND media_type = ?", m)]
        assert left == [], table
    # set, the actor, genre, studio, country and director only jellyfin-kodi linked; the tag
    # went with its last link (Kodi's trigger)
    assert shared == 6
    assert fingerprint(c) == before


def test_shared_rows_linked_elsewhere_stay(db):
    c = db.conn
    rows = populate_jellyfin_kodi_video(db.conn)
    foreign_set = one(c, "SELECT idSet FROM sets WHERE strSet = ?", (FOREIGN_SET,))[0]
    actor = one(c, "SELECT actor_id FROM actor WHERE name = ?", (ONLY_ACTOR,))[0]
    # a stale set row of theirs on the foreign set, which the PKC movie links
    rows.append(JfkRow("f" * 32, "set", foreign_set, None, None, None))

    run(db, rows)

    assert count(c, "genre", "name = 'Drama'") == 1
    assert count(c, "genre_link", "genre_id = (SELECT genre_id FROM genre WHERE name = 'Drama')"
                 " AND media_id = ? AND media_type = 'movie'", (db.movies[0],)) == 1
    assert count(c, "actor", "name = 'Kdev Actor'") == 1
    assert one(c, "SELECT strSet FROM sets WHERE idSet = ?", (foreign_set,)) == (FOREIGN_SET,)
    assert count(c, "art", "media_id = ? AND media_type = 'set'", (foreign_set,)) == 1
    assert count(c, "actor", "name = ?", (ONLY_ACTOR,)) == 0
    assert count(c, "art", "media_id = ? AND media_type = 'actor'", (actor,)) == 0
    assert count(c, "sets", "strSet = ?", (SAGA,)) == 0
    assert count(c, "art", "media_type = 'set' AND url = 'http://jf/set.jpg'") == 0
    assert count(c, "tag", "name = ?", (ONLY_TAG,)) == 0
    assert count(c, "tag", "name = 'Favorite movies'") == 1


def test_stale_ids_on_foreign_rows_are_kept(db):
    c = db.conn

    def file_of(table, column, kodi_id):
        return one(c, "SELECT idFile FROM %s WHERE %s = ?" % (table, column), (kodi_id,))[0]

    local, pkc, jf_foreign = db.movies
    jb_movie, jb_episode = db.krefs["m1"], db.krefs["e1"]
    local_show = one(c, "SELECT idShow FROM tvshow WHERE c00 = 'Local Show'")[0]
    local_path = one(c, "SELECT idPath FROM tvshowlinkpath WHERE idShow = ?", (local_show,))[0]
    stale = [JfkRow("a" * 32, "movie", local, file_of("movie", "idMovie", local), None, None),
             JfkRow("b" * 32, "movie", pkc, file_of("movie", "idMovie", pkc), None, None),
             JfkRow("abc", "movie", jf_foreign, file_of("movie", "idMovie", jf_foreign), None,
                    None),
             JfkRow("c" * 32, "movie", jb_movie.kodi_id, jb_movie.file_id, None, None),
             JfkRow("d" * 32, "episode", jb_episode.kodi_id, jb_episode.file_id, None, None),
             JfkRow("e" * 32, "tvshow", local_show, None, local_path, None),
             JfkRow("1" * 32, "tvshow", db.krefs["s1"].kodi_id, None, db.krefs["s1"].path_id,
                    None)]
    before = fingerprint(c)
    dump = list(c.iterdump())

    # direct paths: a local scan's movie and show at the mapped ids are R-M1's accepted cost
    local_rows = ("a" * 32, "e" * 32)
    for direct_paths in (False, True):
        rows = [r for r in stale if not direct_paths or r.jellyfin_id not in local_rows]
        removed, shared = run(db, rows, direct_paths)
        assert not any(removed) and shared == 0

    assert fingerprint(c) == before
    assert list(c.iterdump()) == dump


def test_jellybear_shared_rows_are_kept(db):
    c = db.conn
    rows = populate_jellyfin_kodi_video(db.conn)
    genre = one(c, "SELECT genre_id FROM genre WHERE name = ?", (ONLY_GENRE,))[0]
    mark_shared(db.mapping, "genre", genre, ONLY_GENRE)

    run(db, rows)

    assert one(c, "SELECT name FROM genre WHERE genre_id = ?", (genre,)) == (ONLY_GENRE,)
    assert count(c, "genre_link", "genre_id = ?", (genre,)) == 0


def test_direct_paths(db):
    c = db.conn
    rows = populate_jellyfin_kodi_video(db.conn, direct=True)
    nas = theirs(c, "SELECT idPath, strPath FROM path WHERE strPath LIKE '/nas/%' ORDER BY idPath")
    dump = list(c.iterdump())

    removed, shared = run(db, rows, direct_paths=False)
    assert not any(removed) and shared == 0
    assert list(c.iterdump()) == dump

    removed, shared = run(db, rows, direct_paths=True)
    assert removed == [r.media_type != "set" for r in removal_order(rows)]
    assert _media_left(c, rows) == []
    assert count(c, "files", "idPath IN (SELECT idPath FROM path WHERE strPath LIKE '/nas/%')") == 0
    assert theirs(c, "SELECT idPath, strPath FROM path WHERE strPath LIKE '/nas/%'"
                     " ORDER BY idPath") == nas
    assert shared == 6


def test_season_of_a_foreign_show_is_kept(db):
    c = db.conn
    populate_jellyfin_kodi_video(db.conn)
    local_show, local_season = one(c, "SELECT s.idShow, s.idSeason FROM seasons s JOIN tvshow t"
                                      " ON t.idShow = s.idShow WHERE t.c00 = 'Local Show'")
    jb_show, jb_season = db.krefs["s1"].kodi_id, db.krefs["se1"].kodi_id
    # a season of theirs without episodes left: only its show decides
    c.execute("DELETE FROM episode WHERE idSeason = ?", (local_season,))
    c.execute("INSERT INTO seasons(idShow, season) VALUES (?, 7)", (jb_show,))
    jb_empty = one(c, "SELECT max(idSeason) FROM seasons")[0]
    rows = [JfkRow("a" * 32, "season", local_season, None, None, local_show),
            JfkRow("b" * 32, "season", jb_season, None, None, jb_show),
            JfkRow("c" * 32, "season", jb_empty, None, None, jb_show)]
    dump = list(c.iterdump())

    for direct_paths in (False, True):
        removed, _ = run(db, rows[1:] if direct_paths else rows, direct_paths)
        assert not any(removed)

    assert list(c.iterdump()) == dump


def test_second_run_changes_nothing(db):
    rows = populate_jellyfin_kodi_video(db.conn)
    run(db, rows)
    dump = list(db.conn.iterdump())

    removed, shared = run(db, rows)

    assert not any(removed) and shared == 0
    assert list(db.conn.iterdump()) == dump


def test_one_bad_row_does_not_stop_the_rest(db, monkeypatch):
    c = db.conn
    rows = populate_jellyfin_kodi_video(db.conn)
    bad = [r for r in rows if r.media_type == "movie"][0]
    # abs() of the smallest integer overflows: the delete fails for this movie only
    failing = ("DELETE FROM movie WHERE idMovie = ? AND abs(CASE WHEN idMovie = %d"
               " THEN -9223372036854775807 - 1 ELSE 1 END)" % bad.kodi_id)
    monkeypatch.setitem(jfk_video._MEDIA, "movie",
                        jfk_video._MEDIA["movie"]._replace(delete=failing))

    failed = []
    with db.store.transaction() as tx:
        for row in removal_order(rows):
            try:
                with tx.item("jellyfin-kodi %s" % row.jellyfin_id):
                    tx.remove_jellyfin_kodi(row, False)
            except ItemError:
                failed.append(row)
        tx.sweep_jellyfin_kodi()

    assert failed == [bad]
    assert _media_left(c, rows) == [r for r in rows if r.media_type == "set"] + [bad]
    assert count(c, "files", "idFile = ?", (bad.file_id,)) == 1
    assert count(c, "genre_link", "media_id = ? AND media_type = 'movie'", (bad.kodi_id,)) == 2
    assert count(c, "actor", "name = ?", (ONLY_ACTOR,)) == 1
    assert count(c, "path", "idPath = ?", (bad.path_id,)) == 1


def test_season_and_show_with_episodes_left_are_kept(db):
    c = db.conn
    rows = populate_jellyfin_kodi_video(db.conn)
    dump = list(c.iterdump())

    removed, shared = run(db, [r for r in rows if r.media_type in ("season", "tvshow")])

    assert not any(removed) and shared == 0
    assert list(c.iterdump()) == dump


def test_paths_of_stale_rows_are_swept(db):
    c = db.conn
    rows = populate_jellyfin_kodi_video(db.conn)
    live = [r for r in rows if r.media_type == "movie"][0]
    cur = c.cursor()
    cur.execute("BEGIN")
    stale_path = cur.execute("INSERT INTO path(strPath, strContent) VALUES (?, 'movies')",
                             (JFK + "0123456789abcdef0123456789abcdef/",)).lastrowid
    direct_path = cur.execute("INSERT INTO path(strPath) VALUES ('/nas/stale/')").lastrowid
    cur.execute("COMMIT")
    local_path = one(c, "SELECT idPath FROM path WHERE strPath = '/media/movies/'")[0]
    gone = 999999  # no Kodi row has this id
    stale = [JfkRow("a" * 32, "movie", gone, 1, stale_path, None),
             JfkRow("b" * 32, "movie", gone + 1, 2, live.path_id, None),
             JfkRow("c" * 32, "movie", gone + 2, 3, direct_path, None),
             JfkRow("d" * 32, "movie", gone + 3, 4, local_path, None),
             JfkRow("e" * 32, "tvshow", gone, None, stale_path, None)]

    removed, shared = run(db, stale)

    assert not any(removed) and shared == 0
    assert count(c, "path", "idPath = ?", (stale_path,)) == 0
    for kept in (live.path_id, direct_path, local_path):
        assert count(c, "path", "idPath = ?", (kept,)) == 1


def test_stale_and_live_row_on_one_kodi_id(db):
    rows = populate_jellyfin_kodi_video(db.conn)
    live = [r for r in rows if r.media_type == "movie"][0]
    stale = JfkRow("a" * 32, "movie", live.kodi_id, live.file_id + 1000, live.path_id, None)

    removed, _ = run(db, [stale, live])

    assert sorted(removed) == [False, True]
    assert count(db.conn, "movie", "idMovie = ?", (live.kodi_id,)) == 0


def test_paths_of_reused_media_ids_are_swept(db):
    c = db.conn
    cur = c.cursor()
    cur.execute("BEGIN")
    stale_path = cur.execute("INSERT INTO path(strPath, strContent) VALUES (?, 'movies')",
                             (JFK + "0123456789abcdef0123456789abcdef/",)).lastrowid
    show_path = cur.execute("INSERT INTO path(strPath, strContent) VALUES (?, 'tvshows')",
                            (JFK + "fedcba9876543210fedcba9876543210/",)).lastrowid
    cur.execute("COMMIT")
    local_show = one(c, "SELECT idShow FROM tvshow WHERE c00 = 'Local Show'")[0]
    local_show_path = one(c, "SELECT idPath FROM tvshowlinkpath WHERE idShow = ?",
                          (local_show,))[0]
    local = db.movies[0]
    local_file, local_path = one(c, "SELECT f.idFile, f.idPath FROM movie m JOIN files f"
                                    " ON f.idFile = m.idFile WHERE m.idMovie = ?", (local,))
    jb_movie = db.krefs["m1"]
    # their mapped ids are now held by a local and a Jellybear movie
    stale = [JfkRow("a" * 32, "movie", local, local_file, stale_path, None),
             JfkRow("c" * 32, "movie", jb_movie.kodi_id, jb_movie.file_id + 1000, stale_path,
                    None),
             JfkRow("d" * 32, "tvshow", local_show, None, show_path, None)]
    others = c.execute("SELECT * FROM movie WHERE idMovie IN (?, ?) ORDER BY idMovie",
                       (local, jb_movie.kodi_id)).fetchall()
    show = c.execute("SELECT * FROM tvshow WHERE idShow = ?", (local_show,)).fetchall()

    removed, shared = run(db, stale)

    assert not any(removed) and shared == 0
    assert count(c, "path", "idPath = ?", (stale_path,)) == 0
    assert c.execute("SELECT * FROM movie WHERE idMovie IN (?, ?) ORDER BY idMovie",
                     (local, jb_movie.kodi_id)).fetchall() == others
    assert count(c, "path", "idPath = ?", (show_path,)) == 0
    assert c.execute("SELECT * FROM tvshow WHERE idShow = ?", (local_show,)).fetchall() == show
    for kept in (local_path, jb_movie.path_id, local_show_path):
        assert count(c, "path", "idPath = ?", (kept,)) == 1


@pytest.mark.parametrize("direct", [False, True])
def test_files_row_another_media_shares_is_kept(db, direct):
    c = db.conn
    rows = populate_jellyfin_kodi_video(c, direct=direct)
    theirs_movie = [r for r in rows if r.media_type == "movie"][0]
    # PKC reuses a files row by (idPath, strFilename): its movie holds jellyfin-kodi's idFile
    cur = c.cursor()
    cur.execute("BEGIN")
    pkc = cur.execute("INSERT INTO movie(idFile, c00) VALUES (?, 'Pkc Movie')",
                      (theirs_movie.file_id,)).lastrowid
    cur.execute("COMMIT")
    file_row = c.execute("SELECT * FROM files WHERE idFile = ?",
                         (theirs_movie.file_id,)).fetchall()

    removed, _ = run(db, rows, direct_paths=direct)

    assert removed == [r.media_type != "set" for r in removal_order(rows)]
    assert count(c, "movie", "idMovie = ?", (theirs_movie.kodi_id,)) == 0
    assert one(c, "SELECT idFile, c00 FROM movie WHERE idMovie = ?", (pkc,)) == (
        theirs_movie.file_id, "Pkc Movie")
    assert c.execute("SELECT * FROM files WHERE idFile = ?",
                     (theirs_movie.file_id,)).fetchall() == file_row
    for table in ("bookmark", "streamdetails"):
        assert count(c, table, "idFile = ?", (theirs_movie.file_id,)) == 1, table
    assert count(c, "path", "idPath = ?", (file_row[0][1],)) == 1


def test_upsert_after_the_sweep_in_one_transaction_links_a_live_genre(db):
    c = db.conn
    rows = populate_jellyfin_kodi_video(c)
    with db.store.transaction() as tx:
        with tx.item("m2"):
            tx.upsert(movie("m2", genres=("Drama",)), None)  # reads every genre name
        for row in removal_order(rows):
            with tx.item("jellyfin-kodi %s %d" % (row.media_type, row.kodi_id)):
                tx.remove_jellyfin_kodi(row, False)
        tx.sweep_jellyfin_kodi()  # their only genre goes
        with tx.item("m3"):
            m3 = tx.upsert(movie("m3", genres=(ONLY_GENRE,)), None)

    genre = one(c, "SELECT genre_id FROM genre WHERE name = ?", (ONLY_GENRE,))
    assert genre is not None
    assert count(c, "genre_link", "genre_id = ? AND media_id = ? AND media_type = 'movie'",
                 (genre[0], m3.kodi_id)) == 1


def test_add_on_form_rows_pass_with_direct_paths_on(db):
    # the setting flipped after jellyfin-kodi wrote add-on rows: the id in the filename
    # proves them on its own
    c = db.conn
    before = fingerprint(c)
    rows = populate_jellyfin_kodi_video(c)

    removed, shared = run(db, rows, direct_paths=True)

    assert removed == [r.media_type != "set" for r in removal_order(rows)]
    assert _media_left(c, rows) == []
    assert theirs(c, "SELECT strPath FROM path WHERE strPath LIKE ?",
                  (JFK + "%",)) == [(JELLYFIN_PATH,)]
    assert shared == 6
    assert fingerprint(c) == before
