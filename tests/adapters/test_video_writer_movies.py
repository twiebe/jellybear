import sqlite3
import threading
import time
from datetime import datetime, timezone

import pytest

from jellybear.adapters.kodi_db import shared_rows as shared_rows_module
from jellybear.adapters.kodi_db import sql_video
from jellybear.adapters.kodi_db import video_writer as video_writer_module
from jellybear.adapters.kodi_db.shared_rows import SharedRows
from jellybear.adapters.kodi_db.video_writer import KodiVideoStore, RetryPolicy
from jellybear.adapters.kodi_db.writer_common import RetryingCursor
from jellybear.domain.errors import ConnectionLost, ItemError
from jellybear.domain.model import KodiRef, Person, Stream, UserData
from jellybear.ports.library_store import StoreBusy
from kodi_video_helpers import (
    PLAY, Unbindable, add, count, episode, genre_id, insert_foreign_movie, movie, one, season,
    series,
)
from shared_marks import is_marked, mark_shared


def _sources(module):
    with open(module.__file__, encoding="utf-8") as fh:
        return fh.read()


SQL_TEXT = "\n".join(_sources(m) for m in (sql_video, shared_rows_module, video_writer_module))


def test_new_movie_writes_rows_and_returns_ref(db, store):
    ref = add(store, movie())
    c = db.conn
    assert ref.kodi_type == "movie" and ref.file_id and ref.path_id
    row = one(c, "SELECT idFile, c00, c01, c03, c07, c10, c11, c12, c14, c15, c16, c18, c19,"
                 " c21, premiered, c05, c09, c06 FROM movie WHERE idMovie = ?", (ref.kodi_id,))
    assert row[:15] == (ref.file_id, "The Matrix", "Neo wakes up.", "Free your mind", "1999",
                        "Matrix", "8160", "R", "Kdev Genre / Action", "Kdev Director",
                        "The Matrix", "Kdev Studio",
                        "plugin://plugin.video.youtube/play/?video_id=x", "Kdev Land",
                        "1999-03-31")
    assert row[17] == "Kdev Writer"
    assert one(c, "SELECT idPath, strFilename, dateAdded, playCount FROM files WHERE idFile = ?",
               (ref.file_id,)) == (ref.path_id, PLAY + "c1/movie/m1", "2026-10-28 00:55:52", None)
    assert one(c, "SELECT strPath, strContent, strScraper, noUpdate FROM path WHERE idPath = ?",
               (ref.path_id,)) == ("plugin://plugin.video.jellybear/", None, None, 1)
    rating = one(c, "SELECT rating_id, rating_type, rating, votes FROM rating"
                    " WHERE media_id = ? AND media_type = 'movie'", (ref.kodi_id,))
    assert str(rating[0]) == row[15] and rating[1:] == ("default", pytest.approx(8.2), 1000)
    uids = dict(c.execute("SELECT type, value FROM uniqueid WHERE media_id = ?"
                          " AND media_type = 'movie'", (ref.kodi_id,)).fetchall())
    assert uids == {"imdb": "tt0133093", "tmdb": "603"}
    assert one(c, "SELECT type FROM uniqueid WHERE uniqueid_id = ?", (int(row[16]),)) == ("imdb",)
    art = dict(c.execute("SELECT type, url FROM art WHERE media_id = ? AND media_type = 'movie'",
                         (ref.kodi_id,)).fetchall())
    assert art == {"poster": "http://s/poster.jpg", "fanart": "http://s/fanart.jpg"}
    linked = [r[0] for r in c.execute(
        "SELECT g.name FROM genre_link l JOIN genre g ON g.genre_id = l.genre_id"
        " WHERE l.media_id = ? AND l.media_type = 'movie' ORDER BY g.name", (ref.kodi_id,))]
    assert linked == ["Action", "Kdev Genre"]
    assert count(c, "studio_link", "media_id = ? AND media_type = 'movie'", (ref.kodi_id,)) == 1
    assert count(c, "country_link", "media_id = ? AND media_type = 'movie'", (ref.kodi_id,)) == 1
    actor = one(c, "SELECT a.name, l.role, l.cast_order FROM actor_link l"
                   " JOIN actor a ON a.actor_id = l.actor_id WHERE l.media_id = ?", (ref.kodi_id,))
    assert actor == ("Kdev Actor", "Neo", 0)
    assert count(c, "director_link", "media_id = ? AND media_type = 'movie'", (ref.kodi_id,)) == 1
    assert count(c, "writer_link", "media_id = ? AND media_type = 'movie'", (ref.kodi_id,)) == 1
    assert one(c, "SELECT a.url FROM art a JOIN actor p ON p.actor_id = a.media_id"
                  " WHERE a.media_type = 'actor' AND a.type = 'thumb' AND p.name = 'Kdev Actor'"
                  ) == ("http://s/actor.jpg",)
    itype = 0 if db.profile.family == "kodi21" else 1
    assert one(c, "SELECT idMedia, media_type, itemType, idType FROM videoversion"
                  " WHERE idFile = ?", (ref.file_id,)) == (ref.kodi_id, "movie", itype, 40400)
    streams = c.execute("SELECT iStreamType, strVideoCodec, iVideoWidth, iVideoHeight,"
                        " iVideoDuration, strHdrType, strAudioCodec, iAudioChannels,"
                        " strAudioLanguage, strSubtitleLanguage FROM streamdetails"
                        " WHERE idFile = ? ORDER BY iStreamType", (ref.file_id,)).fetchall()
    assert streams == [(0, "h264", 1920, 1080, 8160, "hdr10", None, None, None, None),
                       (1, None, None, None, None, None, "aac", 6, "eng", None),
                       (2, None, None, None, None, None, None, None, None, "ger")]
    for name in ("Kdev Genre", "Action"):
        assert is_marked(db.mapping, "genre", genre_id(c, name))


def test_kodi22_optional_columns_are_written_only_when_present(db, store):
    ref = add(store, movie())
    if db.profile.family == "kodi22":
        assert one(db.conn, "SELECT originalLanguage FROM movie WHERE idMovie = ?",
                   (ref.kodi_id,)) == ("",)
        # Kodi 22 keeps the Dolby Vision profile there ("5", "7FEL", "8.1"), empty for
        # every other HDR type (DVDFileInfo.cpp); v0.1 knows no profile
        assert one(db.conn, "SELECT strHdrType, strHdrDetail FROM streamdetails"
                            " WHERE idFile = ? AND iStreamType = 0", (ref.file_id,)) == (
            "hdr10", "")
    else:
        assert "originalLanguage" not in db.profile.columns["movie"]
        assert "strHdrDetail" not in db.profile.columns["streamdetails"]


def test_update_keeps_ids_and_changes_fields(db, store):
    ref = add(store, movie())
    old_genre = genre_id(db.conn, "Kdev Genre")
    changed = movie(title="The Matrix Reloaded", genres=("Kdev Other",), rating=None,
                    artwork={"poster": "http://s/p2.jpg"}, unique_ids={"tmdb": "604"},
                    streams=(Stream("video", "hevc", 3840, 2160, 1.7778, 8160, 0, "", ""),))
    ref2 = add(store, changed, ref)
    c = db.conn
    assert ref2 == ref
    assert count(c, "movie") == 1 and count(c, "files") == 1 and count(c, "path") == 2
    assert one(c, "SELECT c00, c05, c09 FROM movie WHERE idMovie = ?", (ref.kodi_id,))[:2] == (
        "The Matrix Reloaded", None)
    assert count(c, "rating", "media_id = ?", (ref.kodi_id,)) == 0
    assert [r[0] for r in c.execute("SELECT value FROM uniqueid WHERE media_id = ?",
                                    (ref.kodi_id,))] == ["604"]
    assert [r[0] for r in c.execute("SELECT url FROM art WHERE media_id = ? AND"
                                    " media_type = 'movie'", (ref.kodi_id,))] == ["http://s/p2.jpg"]
    assert [r[0] for r in c.execute("SELECT strVideoCodec FROM streamdetails WHERE idFile = ?",
                                    (ref.file_id,))] == ["hevc"]
    assert count(c, "videoversion", "idFile = ?", (ref.file_id,)) == 1
    # the old genre was ours and is unlinked now: released
    assert genre_id(c, "Kdev Genre") is None and not is_marked(db.mapping, "genre", old_genre)
    assert genre_id(c, "Kdev Other") is not None


def test_existing_foreign_genre_is_reused_not_marked(db, store):
    db.conn.execute("INSERT INTO genre(name) VALUES ('Drama')")
    drama = genre_id(db.conn, "Drama")
    ref = add(store, movie(genres=("drama", "Kdev Genre")))
    linked = sorted(r[0] for r in db.conn.execute(
        "SELECT genre_id FROM genre_link WHERE media_id = ? AND media_type = 'movie'",
        (ref.kodi_id,)))
    assert drama in linked and len(linked) == 2
    assert count(db.conn, "genre", "name = 'Drama' COLLATE NOCASE") == 1
    assert one(db.conn, "SELECT name FROM genre WHERE genre_id = ?", (drama,)) == ("Drama",)
    assert not is_marked(db.mapping, "genre", drama)
    assert is_marked(db.mapping, "genre", genre_id(db.conn, "Kdev Genre"))


def test_remove_releases_only_our_unlinked_rows(db, store):
    db.conn.execute("INSERT INTO genre(name) VALUES ('Drama')")
    drama = genre_id(db.conn, "Drama")
    first = add(store, movie("m1", genres=("Drama", "Kdev Genre", "Kdev Shared")))
    second = add(store, movie("m2", genres=("Kdev Shared",)))
    ours = genre_id(db.conn, "Kdev Genre")
    with store.transaction() as tx:
        tx.remove(first)
    c = db.conn
    assert genre_id(c, "Kdev Genre") is None and not is_marked(db.mapping, "genre", ours)
    assert genre_id(c, "Drama") == drama  # foreign, unlinked now, kept
    assert genre_id(c, "Kdev Shared") is not None  # ours, still linked by m2
    assert count(c, "movie", "idMovie = ?", (first.kodi_id,)) == 0
    assert count(c, "files", "idFile = ?", (first.file_id,)) == 0
    assert count(c, "art", "media_id = ? AND media_type = 'movie'", (first.kodi_id,)) == 0
    assert count(c, "streamdetails", "idFile = ?", (first.file_id,)) == 0
    assert count(c, "videoversion", "idFile = ?", (first.file_id,)) == 0
    assert count(c, "path", "idPath = ?", (first.path_id,)) == 1  # m2 still in it
    with store.transaction() as tx:
        tx.remove(second)
    assert genre_id(c, "Kdev Shared") is None
    assert count(c, "path", "idPath = ?", (first.path_id,)) == 0
    assert count(c, "actor") == 0 and count(c, "studio") == 0 and count(c, "country") == 0
    assert db.conn.execute("SELECT count(*) FROM jb.shared_row").fetchone()[0] == 0


def test_our_row_linked_by_foreign_media_is_kept(db, store):
    ref = add(store, movie())
    foreign = insert_foreign_movie(db.conn)
    ours = genre_id(db.conn, "Kdev Genre")
    db.conn.execute("INSERT INTO genre_link(genre_id, media_id, media_type) VALUES (?, ?, 'movie')",
                    (ours, foreign.kodi_id))
    with store.transaction() as tx:
        tx.remove(ref)
    assert genre_id(db.conn, "Kdev Genre") == ours
    assert is_marked(db.mapping, "genre", ours)


def test_reused_id_of_our_deleted_genre_keeps_the_foreign_row(db, store):
    ref = add(store, movie(genres=("Kdev Genre",)))
    ours = genre_id(db.conn, "Kdev Genre")
    # another add-on deletes our genre row behind our back (Kodi keeps the links);
    # a foreign genre gets the freed id
    db.conn.execute("DELETE FROM genre WHERE genre_id = ?", (ours,))
    db.conn.execute("INSERT INTO genre(name) VALUES ('Drama')")
    assert genre_id(db.conn, "Drama") == ours
    with store.transaction() as tx:
        assert not SharedRows(db.conn).is_ours("genre", ours)
        tx.remove(ref)
    assert genre_id(db.conn, "Drama") == ours
    assert not is_marked(db.mapping, "genre", ours)  # stale mark dropped


def test_new_row_at_a_stale_mark_takes_over_the_mark(db, store):
    with store.transaction():
        rows = SharedRows(db.conn)
        first = rows.id_for("genre", "Kdev A")
        db.conn.execute("DELETE FROM genre WHERE genre_id = ?", (first,))
        second = rows.id_for("genre", "Kdev B")
        assert second == first and rows.is_ours("genre", second)
    assert is_marked(db.mapping, "genre", first, "Kdev B")


def test_video_writer_keeps_to_video_marks(db, store):
    ref = add(store, movie(genres=("Kdev Genre",)))
    ours = genre_id(db.conn, "Kdev Genre")
    assert {r[0] for r in db.conn.execute("SELECT kodi_db FROM jb.shared_row")} == {"video"}
    db.conn.execute("INSERT INTO genre(name) VALUES ('Drama')")
    drama = genre_id(db.conn, "Drama")
    db.conn.commit()
    # marks of the music database at the same ids, as a music sync would leave them
    mark_shared(db.mapping, "genre", drama, "Drama", kodi_db="music")
    mark_shared(db.mapping, "genre", ours, "Kdev Genre", kodi_db="music")
    with store.transaction() as tx:
        rows = SharedRows(db.conn)
        assert not rows.is_ours("genre", drama)
        rows.release("genre", drama)
        tx.remove(ref)
    assert genre_id(db.conn, "Drama") == drama
    assert genre_id(db.conn, "Kdev Genre") is None and not is_marked(db.mapping, "genre", ours)
    assert is_marked(db.mapping, "genre", drama, "Drama", kodi_db="music")
    assert is_marked(db.mapping, "genre", ours, "Kdev Genre", kodi_db="music")


def test_stale_existing_ref_never_touches_a_foreign_movie(db, store):
    foreign = insert_foreign_movie(db.conn)
    before = one(db.conn, "SELECT * FROM movie WHERE idMovie = ?", (foreign.kodi_id,))
    ref = add(store, movie(user_data=UserData(True, 3, 0.0, None, False)), existing=foreign)
    assert ref.kodi_id != foreign.kodi_id and ref.path_id != foreign.path_id
    assert one(db.conn, "SELECT * FROM movie WHERE idMovie = ?", (foreign.kodi_id,)) == before
    with store.transaction() as tx:
        tx.remove(foreign)
        assert not tx.exists(foreign)
    assert one(db.conn, "SELECT * FROM movie WHERE idMovie = ?", (foreign.kodi_id,)) == before
    assert one(db.conn, "SELECT playCount FROM files WHERE idFile = ?",
               (foreign.file_id,)) == (None,)
    assert count(db.conn, "bookmark") == 0
    assert count(db.conn, "path", "strPath = '/media/movies/'") == 1


def test_user_data_sets_playcount_lastplayed_and_bookmark(db, store):
    ref = add(store, movie())
    played = datetime(2026, 11, 1, 20, 15, 30, tzinfo=timezone.utc)
    ref = add(store, movie(user_data=UserData(True, 2, 1234.5, played, False)), existing=ref)
    c = db.conn
    assert one(c, "SELECT playCount, lastPlayed FROM files WHERE idFile = ?", (ref.file_id,)) == (
        2, "2026-11-01 20:15:30")
    assert c.execute("SELECT timeInSeconds, totalTimeInSeconds, type FROM bookmark"
                     " WHERE idFile = ?", (ref.file_id,)).fetchall() == [(1234.5, 8160.0, 1)]
    add(store, movie(user_data=UserData(True, 3, 99.0, played, False)), existing=ref)
    assert c.execute("SELECT timeInSeconds FROM bookmark WHERE idFile = ?",
                     (ref.file_id,)).fetchall() == [(99.0,)]


def test_upsert_applies_item_user_data(db, store):
    ref = add(store, movie(user_data=UserData(True, 0, 60.0, None, False)))
    assert one(db.conn, "SELECT playCount FROM files WHERE idFile = ?", (ref.file_id,)) == (1,)
    assert count(db.conn, "bookmark", "idFile = ? AND type = 1", (ref.file_id,)) == 1


def test_zero_position_deletes_bookmark(db, store):
    ref = add(store, movie(user_data=UserData(True, 1, 300.0, None, False)))
    # a non-resume bookmark of our file stays
    db.conn.execute("INSERT INTO bookmark(idFile, timeInSeconds, type) VALUES (?, 10, 0)",
                    (ref.file_id,))
    add(store, movie(user_data=UserData(False, 0, 0.0, None, False)), existing=ref)
    c = db.conn
    assert count(c, "bookmark", "idFile = ? AND type = 1", (ref.file_id,)) == 0
    assert count(c, "bookmark", "idFile = ? AND type = 0", (ref.file_id,)) == 1
    assert one(c, "SELECT playCount, lastPlayed FROM files WHERE idFile = ?",
               (ref.file_id,)) == (None, None)


def test_failed_item_rolls_back_only_itself(db, store):
    good = movie("good")
    broken = movie("bad", artwork={"poster": Unbindable()})
    with store.transaction() as tx:
        tx.upsert(good, None)
        with pytest.raises(ItemError):
            with tx.item("bad"):
                tx.upsert(broken, None)
        with tx.item("after"):
            tx.upsert(movie("after"), None)
    c = db.conn
    assert count(c, "movie") == 2
    names = sorted(r[0] for r in c.execute("SELECT strFilename FROM files"))
    assert names == [PLAY + "c1/movie/after", PLAY + "c1/movie/good"]


def test_item_name_with_quotes_is_safe(db, store):
    with store.transaction() as tx:
        with tx.item("x'; DROP TABLE movie; --\"]"):
            tx.upsert(movie(), None)
    assert count(db.conn, "movie") == 1


def test_connection_lost_inside_item_propagates_unchanged(db, store):
    lost = ConnectionLost("gone")
    with pytest.raises(ConnectionLost) as e:
        with store.transaction() as tx:
            tx.upsert(movie("m0"), None)
            with tx.item("m1"):
                tx.upsert(movie("m1"), None)
                raise lost
    assert e.value is lost
    assert count(db.conn, "movie") == 0  # the whole batch rolled back, nothing marked failed


def test_a_busy_database_inside_an_item_is_not_that_items_error(db, store):
    """M1: a Kodi DB that stays locked is no fault of the item: the batch stops as one."""
    busy = StoreBusy("locked")
    with pytest.raises(StoreBusy) as e:
        with store.transaction() as tx:
            tx.upsert(movie("m0"), None)
            with tx.item("m1"):
                raise busy
    assert e.value is busy and not isinstance(busy, ConnectionLost)
    assert count(db.conn, "movie") == 0


def test_unknown_kodi_types_are_item_errors(db, store):
    with store.transaction() as tx:
        with pytest.raises(ItemError):
            tx.remove(KodiRef("song", 1, None, None))


def test_busy_database_is_retried_not_failed(db):
    # kodi-dev runs its DBs in WAL; set the test copy to WAL too
    db.conn.close()
    blocker = sqlite3.connect(db.path, isolation_level=None, check_same_thread=False)
    blocker.execute("PRAGMA journal_mode=WAL")
    conn = sqlite3.connect(db.path, timeout=0, isolation_level=None)
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        time.sleep(s)
        return False

    store = KodiVideoStore(conn, db.profile, db.jb_path, RetryPolicy(attempts=100, wait_s=0.05),
                           wait=sleep)
    blocker.execute("BEGIN IMMEDIATE")
    released = threading.Event()

    def release():
        time.sleep(1.0)
        blocker.execute("COMMIT")
        released.set()

    t = threading.Thread(target=release)
    t.start()
    try:
        ref = add(store, movie())
    finally:
        t.join()
    assert released.is_set() and sleeps
    assert count(conn, "movie", "idMovie = ?", (ref.kodi_id,)) == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()
    blocker.close()


def test_lock_held_past_attempts_is_store_busy(db):
    db.conn.close()
    blocker = sqlite3.connect(db.path, isolation_level=None)
    conn = sqlite3.connect(db.path, timeout=0, isolation_level=None)
    sleeps = []
    store = KodiVideoStore(conn, db.profile, db.jb_path, RetryPolicy(attempts=3, wait_s=0.5),
                           wait=recorder(sleeps))
    blocker.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(StoreBusy):
            add(store, movie())
    finally:
        blocker.execute("ROLLBACK")
    assert sleeps == [0.5, 0.5]
    conn.close()
    blocker.close()


def test_open_checked_connection_waits_only_as_long_as_the_policy(db):
    # db.conn comes from open_checked, whose sqlite3 timeout is 30 s
    blocker = sqlite3.connect(db.path, isolation_level=None)
    sleeps = []
    store = KodiVideoStore(db.conn, db.profile, db.jb_path, RetryPolicy(attempts=3, wait_s=0.01),
                           wait=recorder(sleeps))
    blocker.execute("BEGIN IMMEDIATE")
    started = time.monotonic()
    try:
        with pytest.raises(StoreBusy):
            add(store, movie())
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert time.monotonic() - started < 2.0
    assert sleeps == [0.01, 0.01]
    assert add(store, movie()).kodi_id  # works once the lock is gone


def test_abort_during_wait_is_store_busy_at_once(db):
    blocker = sqlite3.connect(db.path, isolation_level=None)
    waits = []
    store = KodiVideoStore(db.conn, db.profile, db.jb_path, RetryPolicy(attempts=20, wait_s=0.5),
                           wait=recorder(waits, abort=True))
    blocker.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(StoreBusy):
            add(store, movie())
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert waits == [0.5]


class FlakyConn:
    def __init__(self, failures, message="database is locked"):
        self.failures = failures
        self.message = message
        self.calls = 0

    def execute(self, sql, args=()):
        self.calls += 1
        if self.calls <= self.failures:
            raise sqlite3.OperationalError(self.message)
        return "cursor"


def recorder(waits, abort=False):
    def wait(seconds):
        waits.append(seconds)
        return abort
    return wait


def test_statement_busy_is_retried_then_store_busy():
    sleeps = []
    ok = RetryingCursor(FlakyConn(2), RetryPolicy(attempts=3, wait_s=0.1), recorder(sleeps))
    assert ok.execute("SELECT 1") == "cursor" and sleeps == [0.1, 0.1]
    busy = RetryingCursor(FlakyConn(5, "database is busy"), RetryPolicy(3, 0.1),
                           recorder(sleeps))
    with pytest.raises(StoreBusy):
        busy.execute("SELECT 1")
    other = RetryingCursor(FlakyConn(1, "no such table: x"), RetryPolicy(3, 0.1),
                            recorder(sleeps))
    with pytest.raises(sqlite3.OperationalError):
        other.execute("SELECT 1")


def test_unicode_and_quotes_round_trip(db, store):
    titles = ["L'Arnacoeur", "\"Weird\" Al", "Amélie 🎬"]
    refs = []
    for i, title in enumerate(titles):
        refs.append(add(store, movie(
            "id%d" % i, title=title, sort_title=title, plot=title + " plot",
            genres=("Comédie 🎭",), studios=("Studio \"X\"",),
            people=(Person("Jean-Pierre Jeunet's \"Crew\"", "Amélie's 🎬", "Actor", None),))))
    c = db.conn
    for i, (title, ref) in enumerate(zip(titles, refs)):
        assert one(c, "SELECT c00, c01 FROM movie WHERE idMovie = ?", (ref.kodi_id,)) == (
            title, title + " plot")
        assert one(c, "SELECT strFilename FROM files WHERE idFile = ?", (ref.file_id,)) == (
            PLAY + "c1/movie/id%d" % i,)
    assert [r[0] for r in c.execute("SELECT name FROM genre")] == ["Comédie 🎭"]
    assert [r[0] for r in c.execute("SELECT name FROM studio")] == ["Studio \"X\""]
    assert c.execute("SELECT name, role FROM actor JOIN actor_link USING(actor_id)"
                     " LIMIT 1").fetchone() == ("Jean-Pierre Jeunet's \"Crew\"", "Amélie's 🎬")
    assert count(c, "actor") == 1 and count(c, "actor_link") == 3


def test_duplicate_names_link_once(db, store):
    ref = add(store, movie(genres=("Action", "action", "Action"),
                           people=(Person("A", "X", "Actor", None), Person("A", "X", "Actor", None),
                                   Person("A", "", "Director", None),
                                   Person("A", "", "Director", None))))
    assert count(db.conn, "genre_link", "media_id = ?", (ref.kodi_id,)) == 1
    assert count(db.conn, "actor_link", "media_id = ?", (ref.kodi_id,)) == 1
    assert count(db.conn, "director_link", "media_id = ?", (ref.kodi_id,)) == 1


def test_sparse_movie_writes_empty_fields(db, store):
    ref = add(store, movie(year=None, premiered=None, rating=None, votes=0, genres=(),
                           studios=(), countries=(), people=(), unique_ids={}, artwork={},
                           streams=(), date_added="", runtime_seconds=0, plot="", tagline=""))
    row = one(db.conn, "SELECT c00, c05, c07, c09, premiered FROM movie WHERE idMovie = ?",
              (ref.kodi_id,))
    assert row == ("The Matrix", None, None, None, None)
    assert count(db.conn, "videoversion", "idFile = ?", (ref.file_id,)) == 1


def test_exists_and_own_rows(db, store):
    a = add(store, movie("a", cid="c_1"))
    b = add(store, movie("b", cid="cX1"))
    foreign = insert_foreign_movie(db.conn, "plugin://plugin.video.jellyfin/x/1",
                                   "plugin://plugin.video.jellyfin/x/")
    with store.transaction() as tx:
        assert tx.own_rows("c_1") == [a]
        assert tx.own_rows("cX1") == [b]
        assert tx.exists(a) and not tx.exists(foreign)
        tx.remove(a)
        assert not tx.exists(a) and tx.own_rows("c_1") == []



@pytest.mark.parametrize("make", [movie, episode])
def test_exists_and_remove_check_the_url_of_the_item_they_are_given(db, store, make):
    """I4: a mapping row whose Kodi id now holds another item of ours is not that row's
    item: no "exists", and its removal leaves the other item's row."""
    from jellybear.domain.model import ItemRef
    if make is episode:
        show = add(store, series())
        ours = add(store, make("e1"), parent=add(store, season(), parent=show))
    else:
        ours = add(store, make("m1"))
    with store.reading() as reader:
        assert reader.exists(ours, of=ItemRef("c1", ours_id(make)))
        assert not reader.exists(ours, of=ItemRef("c1", "other"))
        assert not reader.exists(ours, of=ItemRef("c2", ours_id(make)))
    with store.transaction() as tx:
        assert tx.exists(ours, of=ItemRef("c1", ours_id(make)))
        assert not tx.exists(ours, of=ItemRef("c1", "other"))
        tx.remove(ours, of=ItemRef("c1", "other"))
    with store.reading() as reader:
        assert reader.exists(ours)
    with store.transaction() as tx:
        tx.remove(ours, of=ItemRef("c1", ours_id(make)))
    with store.reading() as reader:
        assert not reader.exists(ours)


def ours_id(make):
    return "e1" if make is episode else "m1"

def test_movie_moving_library_keeps_its_file_path(db, store):
    ref = add(store, movie())
    moved = add(store, movie(library_id="L2"), ref)
    assert moved == ref
    assert count(db.conn, "path") == 2       # the file path and the movie folder


def test_update_moves_a_file_off_an_old_library_path_and_releases_it(db, store):
    ref = add(store, movie())
    cur = db.conn.cursor()
    cur.execute("INSERT INTO path(strPath) VALUES ('plugin://plugin.video.jellybear/c1/L1/')")
    old = cur.lastrowid
    cur.execute("UPDATE files SET idPath = ? WHERE idFile = ?", (old, ref.file_id))
    db.conn.commit()
    moved = add(store, movie(), KodiRef("movie", ref.kodi_id, ref.file_id, old))
    assert moved == ref
    assert count(db.conn, "path", "idPath = ?", (old,)) == 0


def test_two_movies_share_one_file_path(db, store):
    a = add(store, movie("a"))
    b = add(store, movie("b"))
    assert a.path_id == b.path_id and count(db.conn, "path") == 2


def test_failed_transaction_rolls_back_marks_too(db, store):
    with pytest.raises(RuntimeError):
        with store.transaction() as tx:
            tx.upsert(movie(), None)
            raise RuntimeError("boom")
    assert count(db.conn, "movie") == 0 and count(db.conn, "genre") == 0
    assert db.conn.execute("SELECT count(*) FROM jb.shared_row").fetchone()[0] == 0


def test_no_max_id_and_no_or_replace_in_sql():
    text = SQL_TEXT.lower()
    assert "max(" not in text and "or replace" not in text
    assert "vacuum" not in text and "journal_mode" not in text


def test_same_movie_twice_without_ref_reuses_our_row(db, store):
    # a crash between the Kodi commit and the mapping write leaves no ref behind
    first = add(store, movie())
    again = add(store, movie(title="The Matrix Reloaded"))
    assert again == first
    assert count(db.conn, "movie") == 1
    assert count(db.conn, "files", "strFilename = ?", (PLAY + "c1/movie/m1",)) == 1
    assert one(db.conn, "SELECT c00 FROM movie") == ("The Matrix Reloaded",)


def test_stale_ref_finds_our_row_by_play_url(db, store):
    first = add(store, movie())
    again = add(store, movie(), existing=KodiRef("movie", first.kodi_id + 99, 12345, None))
    assert again == first
    assert count(db.conn, "movie") == 1


def test_foreign_row_is_never_reused_by_url(db, store):
    insert_foreign_movie(db.conn)
    add(store, movie())
    assert count(db.conn, "movie") == 2


def kodi_split_path(url):
    """The path CVideoDatabase::SplitPath gives a plugin URL: without options it is
    ``plugin://<add-on id>/``. Kodi looks files up (playback, SetMovieDetails) by it."""
    assert url.startswith("plugin://") and "?" not in url
    return "plugin://%s/" % url[len("plugin://"):].split("/", 1)[0]


def test_file_rows_sit_on_the_path_kodi_derives_from_the_play_url(db, store):
    """Otherwise Kodi adds a second files row on every playback and every SetMovieDetails,
    and play state written through JSON-RPC never reaches our row."""
    film = add(store, movie())
    show = add(store, series())
    ep = add(store, episode(), parent=add(store, season(), parent=show))
    for ref in (film, ep):
        path_id, path, filename = one(
            db.conn, "SELECT p.idPath, p.strPath, f.strFilename FROM files f"
                     " JOIN path p ON p.idPath = f.idPath WHERE f.idFile = ?", (ref.file_id,))
        assert path == kodi_split_path(filename) == "plugin://plugin.video.jellybear/"
    assert film.path_id == path_id
    assert ep.path_id == show.path_id  # R10: a series' children carry its path
    with store.transaction() as tx:
        assert ep in tx.own_rows("c1")


_SHARED = {"genre": "genre_id", "studio": "studio_id", "country": "country_id",
           "actor": "actor_id", "sets": "idSet"}


def _name_lookups(statements, table):
    """SELECTs on a shared table that are not by its id (the name lookups)."""
    import re
    pattern = re.compile(r"\bFROM\s+%s\b" % table)
    return [s for s in statements if s.lstrip().upper().startswith("SELECT")
            and pattern.search(s) and "%s = ?" % _SHARED[table] not in s]


def test_a_page_reads_each_shared_table_once_not_per_name(db, store):
    db.conn.execute("INSERT INTO genre(name) VALUES ('Drama')")
    statements = []
    db.conn.set_trace_callback(statements.append)
    try:
        with store.transaction() as tx:
            for n in range(5):
                people = tuple(Person("Kdev Actor %d" % i, "R", "Actor", None)
                               for i in range(n, n + 4)) + (
                    Person("Kdev Director", "", "Director", None),)
                with tx.item("m%d" % n):
                    tx.upsert(movie("m%d" % n, genres=("drama", "Kdev G%d" % n),
                                    studios=("Kdev Studio %d" % (n % 2),),
                                    countries=("Kdev Land",), people=people), None)
    finally:
        db.conn.set_trace_callback(None)
    for table in ("genre", "studio", "country"):
        assert len(_name_lookups(statements, table)) == 1, table
    # people are looked up by exact name first (Kodi's index); the table is read once
    scans = [s for s in _name_lookups(statements, "actor") if "ORDER BY" in s]
    assert len(scans) == 1
    assert not [s for s in statements if "NOCASE" in s]
    c = db.conn
    assert count(c, "genre", "name = 'Drama'") == 1 and count(c, "genre") == 6
    assert count(c, "actor") == 9 and count(c, "studio") == 2 and count(c, "country") == 1


def test_name_cache_survives_a_rolled_back_item(db, store):
    with store.transaction() as tx:
        with pytest.raises(ItemError):
            with tx.item("bad"):
                tx.upsert(movie("bad", genres=("Kdev Fresh",),
                                artwork={"poster": Unbindable()}), None)
        ref = tx.upsert(movie("good", genres=("Kdev Fresh",)), None)
    fresh = genre_id(db.conn, "Kdev Fresh")
    assert fresh is not None and is_marked(db.mapping, "genre", fresh)
    assert one(db.conn, "SELECT genre_id FROM genre_link WHERE media_id = ?"
                        " AND media_type = 'movie'", (ref.kodi_id,)) == (fresh,)


def test_name_cache_forgets_a_released_row(db, store):
    first = add(store, movie("m1", genres=("Kdev Gone",)))
    with store.transaction() as tx:
        tx.remove(first)
        ref = tx.upsert(movie("m2", genres=("Kdev Gone",)), None)
    gone = genre_id(db.conn, "Kdev Gone")
    assert gone is not None
    assert one(db.conn, "SELECT genre_id FROM genre_link WHERE media_id = ?"
                        " AND media_type = 'movie'", (ref.kodi_id,)) == (gone,)


def test_names_match_like_sqlite_nocase(db, store):
    db.conn.execute("INSERT INTO genre(name) VALUES ('Émotion')")
    add(store, movie(genres=("ÉMOTION", "émotion")))
    # NOCASE folds ASCII only: ÉMOTION is Émotion, émotion is another genre
    assert sorted(r[0] for r in db.conn.execute("SELECT name FROM genre")) == [
        "Émotion", "émotion"]


def test_released_row_leaves_the_next_same_named_row_found(db, store):
    ours = add(store, movie("m1", genres=("kdev mixed",)))
    db.conn.execute("INSERT INTO genre(name) VALUES ('KDEV MIXED')")
    later = genre_id(db.conn, "KDEV MIXED")
    with store.transaction() as tx:
        tx.remove(ours)
        ref = tx.upsert(movie("m2", genres=("Kdev Mixed",)), None)
    assert count(db.conn, "genre") == 1
    assert one(db.conn, "SELECT genre_id FROM genre_link WHERE media_id = ?"
                        " AND media_type = 'movie'", (ref.kodi_id,)) == (later,)


# artwork sizes (Task 10)

WIDTHS = {"poster": 800, "thumb": 1280, "fanart": 3840, "logo": 1600}


def _img(item_id, image, width, tag="t1"):
    return "http://jf:8096/Items/%s/Images/%s/0?tag=%s&maxWidth=%d" % (item_id, image, tag, width)


def _urls(conn, media_id, media_type):
    return dict(conn.execute("SELECT type, url FROM art WHERE media_id=? AND media_type=?",
                             (media_id, media_type)))


def test_rewrite_art_changes_only_the_width(db, store):
    art = {"poster": _img("m1", "Primary", 400), "fanart": _img("m1", "Backdrop", 1920),
           "clearlogo": _img("m1", "Logo", 800), "landscape": _img("m1", "Thumb", 640),
           "thumb": "http://s/not-jellyfin.jpg?maxWidth=5",
           "discart": _img("m1", "Disc", 300)}
    ref = add(store, movie(artwork=art))
    with store.transaction() as tx:
        assert tx.rewrite_art(ref, WIDTHS) == 4
        assert tx.rewrite_art(ref, WIDTHS) == 0
    got = _urls(db.conn, ref.kodi_id, "movie")
    assert got["poster"] == _img("m1", "Primary", 800)
    assert got["fanart"] == _img("m1", "Backdrop", 3840)
    assert got["clearlogo"] == _img("m1", "Logo", 1600)
    assert got["landscape"] == _img("m1", "Thumb", 1280)
    assert got["thumb"] == "http://s/not-jellyfin.jpg?maxWidth=5"
    assert got["discart"] == art["discart"]


def test_rewrite_art_covers_series_season_and_episode(db, store):
    show = add(store, series(artwork={"poster": _img("s1", "Primary", 400)}))
    sea = add(store, season("se1", artwork={"poster": _img("se1", "Primary", 400)}), parent=show)
    ep = add(store, episode(artwork={"thumb": _img("e1", "Primary", 640)}), parent=sea)
    with store.transaction() as tx:
        assert [tx.rewrite_art(k, WIDTHS) for k in (show, sea, ep)] == [1, 1, 1]
    assert _urls(db.conn, ep.kodi_id, "episode")["thumb"] == _img("e1", "Primary", 1280)
    assert _urls(db.conn, show.kodi_id, "tvshow")["poster"] == _img("s1", "Primary", 800)


def test_rewrite_art_skips_a_row_that_is_not_ours(db, store):
    foreign = insert_foreign_movie(db.conn)
    db.conn.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'movie',"
                    " 'poster', ?)", (foreign.kodi_id, _img("x", "Primary", 400)))
    with store.transaction() as tx:
        assert tx.rewrite_art(foreign, WIDTHS) == 0
    assert _urls(db.conn, foreign.kodi_id, "movie")["poster"] == _img("x", "Primary", 400)


def test_rewrite_actor_art_only_for_our_actors(db, store):
    db.conn.execute("INSERT INTO actor(name) VALUES ('Kdev Actor')")
    mine = Person("New Actor", "R", "Actor", _img("p1", "Primary", 400))
    add(store, movie(people=(mine, Person("Kdev Actor", "N", "Actor", _img("p2", "Primary", 400)))))
    foreign = one(db.conn, "SELECT actor_id FROM actor WHERE name='Kdev Actor'")[0]
    db.conn.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'actor',"
                    " 'thumb', ?)", (foreign, _img("p2", "Primary", 400)))
    ours = one(db.conn, "SELECT actor_id FROM actor WHERE name='New Actor'")[0]
    with store.transaction() as tx:
        assert tx.rewrite_actor_art(WIDTHS) == (1, None)
    assert _urls(db.conn, ours, "actor")["thumb"] == _img("p1", "Primary", 800)
    assert _urls(db.conn, foreign, "actor")["thumb"] == _img("p2", "Primary", 400)


def test_rewrite_actor_art_pages_by_actor_and_never_selects_a_foreign_one(db, store):
    for n in range(5):
        db.conn.execute("INSERT INTO actor(name) VALUES (?)", ("Foreign %d" % n,))
        fid = db.conn.execute("SELECT max(actor_id) FROM actor").fetchone()[0]
        db.conn.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'actor',"
                        " 'thumb', ?)", (fid, _img("f%d" % n, "Primary", 400)))
    people = tuple(Person("Mine %d" % n, "R", "Actor", _img("a%d" % n, "Primary", 400))
                   for n in range(5))
    add(store, movie(people=people))
    changed, after, rounds, nxt = 0, 0, 0, 0
    while nxt is not None:
        with store.transaction() as tx:
            n, nxt = tx.rewrite_actor_art(WIDTHS, after, 2)
        after = nxt
        changed += n
        rounds += 1
    assert (changed, rounds) == (5, 3)
    assert count(db.conn, "art", "media_type='actor' AND url LIKE '%maxWidth=400'") == 5
    assert count(db.conn, "art", "media_type='actor' AND url LIKE '%maxWidth=800'") == 5


def test_max_width_only_as_a_query_parameter(db, store):
    url = "http://jf:8096/Items/m1/Images/Primary/0?tag=xmaxWidth=400&maxWidth=400"
    ref = add(store, movie(artwork={"poster": url}))
    with store.transaction() as tx:
        tx.rewrite_art(ref, WIDTHS)
    assert _urls(db.conn, ref.kodi_id, "movie")["poster"].endswith("tag=xmaxWidth=400&maxWidth=800")


def test_writer_keeps_a_page_in_its_own_cache(db, store):
    # a page larger than SQLite's 2 MB default spills to the file early and takes the
    # EXCLUSIVE lock up to the commit: Kodi's readers would wait the whole page
    assert db.conn.execute("PRAGMA cache_size").fetchone()[0] == -32768


def test_rewrite_art_keeps_kodis_protocol_options(db, store):
    # a connection without certificate check stores art with Kodi's options after "|"
    def img(width, image="Primary"):
        return _img("m1", image, width) + "|verifypeer=false"
    ref = add(store, movie(artwork={"poster": img(400), "fanart": img(1920, "Backdrop")}))
    actor = Person("New Actor", "R", "Actor", _img("p1", "Primary", 400) + "|verifypeer=false")
    add(store, movie("m2", people=(actor,)))
    with store.transaction() as tx:
        assert tx.rewrite_art(ref, WIDTHS) == 2
        assert tx.rewrite_actor_art(WIDTHS) == (1, None)
    got = _urls(db.conn, ref.kodi_id, "movie")
    assert got == {"poster": img(800), "fanart": img(3840, "Backdrop")}
    ours = one(db.conn, "SELECT actor_id FROM actor WHERE name='New Actor'")[0]
    assert _urls(db.conn, ours, "actor")["thumb"] == (_img("p1", "Primary", 800)
                                                     + "|verifypeer=false")



def test_rewrite_art_adds_or_drops_the_certificate_option_per_server(db, store):
    off = "|verifypeer=false"
    art = {"poster": _img("m1", "Primary", 800), "fanart": _img("m1", "Backdrop", 3840) + off,
           "thumb": "http://other/Items/m1/Images/Thumb/0?tag=t&maxWidth=1280"}
    ref = add(store, movie(artwork=art))
    actor = Person("New Actor", "R", "Actor", _img("p1", "Primary", 800))
    add(store, movie("m2", people=(actor,)))

    def unchecked(url):
        return False if url.startswith("http://jf:8096/") else None
    with store.transaction() as tx:
        assert tx.rewrite_art(ref, WIDTHS, unchecked) == 1      # the poster only
        assert tx.rewrite_art(ref, WIDTHS, unchecked) == 0
        assert tx.rewrite_actor_art(WIDTHS, verify_of=unchecked) == (1, None)
    got = _urls(db.conn, ref.kodi_id, "movie")
    assert got["poster"] == _img("m1", "Primary", 800) + off
    assert got["fanart"] == _img("m1", "Backdrop", 3840) + off
    assert got["thumb"] == art["thumb"]                         # not that server's
    ours = one(db.conn, "SELECT actor_id FROM actor WHERE name='New Actor'")[0]
    assert _urls(db.conn, ours, "actor")["thumb"] == _img("p1", "Primary", 800) + off

    with store.transaction() as tx:                             # the check is on again
        assert tx.rewrite_art(ref, WIDTHS, lambda url: True) == 2
    got = _urls(db.conn, ref.kodi_id, "movie")
    assert got["poster"] == _img("m1", "Primary", 800)
    assert got["fanart"] == _img("m1", "Backdrop", 3840)


def test_movie_parent_path_is_its_file_path(db, store):
    # Kodi's clean deletes a plugin movie without a parent path (movie.c23) at once
    ref = add(store, movie())
    assert one(db.conn, "SELECT c23, typeof(c23) FROM movie WHERE idMovie = ?",
               (ref.kodi_id,)) == (str(ref.path_id), "text")
    db.conn.execute("UPDATE movie SET c23 = NULL WHERE idMovie = ?", (ref.kodi_id,))
    db.conn.commit()
    add(store, movie(title="The Matrix Reloaded"), ref)
    assert one(db.conn, "SELECT c23 FROM movie WHERE idMovie = ?",
               (ref.kodi_id,)) == (str(ref.path_id),)


def test_parent_path_backfill_sets_only_our_movies_of_the_connection(db, store):
    ours = add(store, movie("a"))
    other = add(store, movie("b", cid="c2"))
    foreign = insert_foreign_movie(db.conn, "plugin://plugin.video.jellyfin/x/1",
                                   "plugin://plugin.video.jellyfin/x/")
    db.conn.execute("UPDATE movie SET c23 = NULL")     # written before v0.2.1
    db.conn.commit()
    with store.transaction() as tx:
        assert tx.set_movie_parents("c1") == 1
    rows = dict(db.conn.execute("SELECT idMovie, c23 FROM movie").fetchall())
    assert rows == {ours.kodi_id: str(ours.path_id), other.kodi_id: None,
                    foreign.kodi_id: None}
    with store.transaction() as tx:
        assert tx.set_movie_parents("c1") == 0


# v0.2.1: work per item that does not grow with the library (M7)

def _traced(conn):
    seen = []
    conn.set_trace_callback(seen.append)
    return seen


def test_a_known_person_is_found_by_name_without_reading_every_actor(db, store):
    first = add(store, movie("m1"))
    seen = _traced(db.conn)
    second = add(store, movie("m2"))
    db.conn.set_trace_callback(None)
    assert not [sql for sql in seen if "FROM        actor\nORDER BY" in sql]
    links = "SELECT actor_id FROM actor_link WHERE media_id = ? AND media_type = 'movie'"
    assert one(db.conn, links, (second.kodi_id,)) == one(db.conn, links, (first.kodi_id,))


def test_a_person_differing_only_in_case_is_still_reused(db, store):
    db.conn.execute("INSERT INTO actor(name) VALUES ('KDEV ACTOR')")
    before = count(db.conn, "actor")
    add(store, movie("m1"))
    names = [r[0] for r in db.conn.execute("SELECT name FROM actor")]
    assert "Kdev Actor" not in names and "KDEV ACTOR" in names
    assert count(db.conn, "actor") == before + 2        # director and writer only


def test_writing_an_item_again_leaves_its_path_rows_alone(db, store):
    ref = add(store, movie("m1"))
    show = add(store, series())
    seen = _traced(db.conn)
    add(store, movie("m1"), existing=ref)
    add(store, series(), existing=show)
    db.conn.set_trace_callback(None)
    update = "UPDATE      path\nSET         strPath"
    assert not [sql for sql in seen if sql.lstrip().startswith(update)]


# v0.3.1: each video kind plays from its own folder, whose path row carries the content
# and scraper Kodi's info dialog finds by walking the file's directory string upward
# (CVideoDatabase::GetScraperForPath)

ROOT = "plugin://plugin.video.jellybear/"
KINDS = {"movie": ("movies", 0), "episode": ("tvshows", 1), "musicvideo": ("musicvideos", 0)}


def add_kind(store, kind, item_id="x1", cid="c1"):
    from kodi_musicvideo_helpers import musicvideo
    if kind == "movie":
        return add(store, movie(item_id, cid))
    if kind == "musicvideo":
        return add(store, musicvideo(item_id, cid))
    show = add(store, series("s1", cid))
    parent = add(store, season("se1", 1, "s1", cid), parent=show)
    return add(store, episode(item_id, 1, 1, "s1", "se1", cid), parent=parent)


def folder_row(conn, folder):
    return one(conn, "SELECT strContent, strScraper, useFolderNames, noUpdate FROM path"
                     " WHERE strPath = ?", (folder,))


def folders(conn):
    # LIKE ignores ASCII case: only the exact prefix is ours
    return sorted(r[0] for r in conn.execute(
        "SELECT strPath FROM path WHERE strPath LIKE ?", (PLAY + "%",)) if r[0].startswith(PLAY))


def file_of(conn, ref):
    return one(conn, "SELECT f.strFilename, p.strPath FROM files f JOIN path p"
                     " ON p.idPath = f.idPath WHERE f.idFile = ?", (ref.file_id,))


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_movie_file_is_in_its_kind_folder(db, store, kind):
    ref = add_kind(store, kind)
    assert file_of(db.conn, ref) == (PLAY + "c1/%s/x1" % kind, ROOT)
    content, folder_names = KINDS[kind]
    assert folder_row(db.conn, PLAY + "c1/%s/" % kind) == (
        content, "metadata.local", folder_names, 1)
    assert folders(db.conn) == [PLAY + "c1/%s/" % kind]
    if kind == "episode":   # c18 is the episode's file, as Kodi writes it
        assert one(db.conn, "SELECT c18 FROM episode WHERE idEpisode = ?",
                   (ref.kodi_id,)) == (PLAY + "c1/episode/x1",)


def test_play_kinds_are_the_kodi_types_with_their_content():
    assert sql_video.PLAY_KINDS == KINDS
    from jellybear.adapters.kodi_db.writer_common import play_url
    from jellybear.domain.model import ItemRef
    ref = ItemRef("c1", "i1")
    assert play_url(ref, "movie") == PLAY + "c1/movie/i1"
    assert play_url(ref, "episode") == PLAY + "c1/episode/i1"
    assert play_url(ref, "musicvideo") == PLAY + "c1/musicvideo/i1"
    assert play_url(ref, "song") == PLAY + "c1/i1"
    for other in ("tvshow", "season", "set", ""):
        with pytest.raises(ValueError):
            play_url(ref, other)


def test_folder_row_written_once(db, store):
    add(store, movie("m1"))
    seen = _traced(db.conn)
    add(store, movie("m2"))
    db.conn.set_trace_callback(None)
    assert folders(db.conn) == [PLAY + "c1/movie/"]
    writes = [sql for sql in seen if sql.lstrip().startswith(("UPDATE      path",
                                                              "INSERT INTO     path"))]
    assert writes == []


def test_a_changed_folder_row_is_set_right_again(db, store):
    add(store, movie("m1"))
    db.conn.execute("UPDATE path SET strContent = NULL, useFolderNames = 1 WHERE strPath = ?",
                    (PLAY + "c1/movie/",))
    db.conn.commit()
    add(store, movie("m2"))
    assert folder_row(db.conn, PLAY + "c1/movie/") == ("movies", "metadata.local", 0, 1)
    assert folders(db.conn) == [PLAY + "c1/movie/"]


def test_movie_and_episode_never_share_a_folder(db, store):
    film = add_kind(store, "movie", "m1")
    ep = add_kind(store, "episode", "e1")
    film_dir = file_of(db.conn, film)[0].rsplit("/", 1)[0] + "/"
    ep_dir = file_of(db.conn, ep)[0].rsplit("/", 1)[0] + "/"
    assert film_dir != ep_dir
    assert folder_row(db.conn, film_dir)[0] == "movies"
    assert folder_row(db.conn, ep_dir)[0] == "tvshows"


# Kodi 21.3 CVideoDatabase::CleanDatabase, "Cleaning path table" (VIDEODB_ID_PARENTPATHID 23,
# VIDEODB_ID_EPISODE_PARENTPATHID 19, VIDEODB_ID_MUSICVIDEO_PARENTPATHID 14)
KODI_PATH_CLEAN = """
DELETE FROM path
WHERE (strContent IS NULL OR strContent = '')
AND (strSettings IS NULL OR strSettings = '')
AND (strHash IS NULL OR strHash = '')
AND (exclude IS NULL OR exclude != 1)
AND (idParentPath IS NULL OR NOT EXISTS (SELECT 1 FROM (SELECT idPath FROM path) as
     parentPath WHERE parentPath.idPath = path.idParentPath))
AND NOT EXISTS (SELECT 1 FROM files WHERE files.idPath = path.idPath)
AND NOT EXISTS (SELECT 1 FROM tvshowlinkpath WHERE tvshowlinkpath.idPath = path.idPath)
AND NOT EXISTS (SELECT 1 FROM movie WHERE movie.c23 = path.idPath)
AND NOT EXISTS (SELECT 1 FROM episode WHERE episode.c19 = path.idPath)
AND NOT EXISTS (SELECT 1 FROM musicvideo WHERE musicvideo.c14 = path.idPath)
"""


def test_kodi_clean_keeps_play_folders(db, store):
    for kind in KINDS:
        add_kind(store, kind)
    db.conn.execute("INSERT INTO path(strPath) VALUES ('/media/empty/')")
    db.conn.execute(KODI_PATH_CLEAN)
    db.conn.commit()
    assert count(db.conn, "path", "strPath = '/media/empty/'") == 0     # the clean ran
    assert folders(db.conn) == [PLAY + "c1/%s/" % kind for kind in sorted(KINDS)]


def _remove_all(store, cid):
    from jellybear.domain.model import removal_rank
    with store.transaction() as tx:
        for kref in sorted(tx.own_rows(cid), key=lambda k: removal_rank(k.kodi_type)):
            tx.remove(kref)


def test_removing_a_connection_drops_its_play_folders(db, store):
    for cid in ("c1", "c2"):
        for kind in KINDS:
            add_kind(store, kind, "x1", cid)
            add_kind(store, kind, "x2", cid)
    _remove_all(store, "c1")
    assert folders(db.conn) == [PLAY + "c2/%s/" % kind for kind in sorted(KINDS)]
    _remove_all(store, "c2")
    assert folders(db.conn) == []
    assert count(db.conn, "path", "strPath LIKE ?", (ROOT + "%",)) == 0


def test_a_folder_stays_while_a_file_of_its_kind_is_in_it(db, store):
    a = add_kind(store, "movie", "m1")
    add_kind(store, "movie", "m2")
    add_kind(store, "musicvideo", "v1")
    with store.transaction() as tx:
        tx.remove(a)
    assert folders(db.conn) == [PLAY + "c1/movie/", PLAY + "c1/musicvideo/"]


def test_a_removal_cut_by_an_error_keeps_the_folder(db, store):
    a = add_kind(store, "movie", "m1")
    with pytest.raises(RuntimeError):
        with store.transaction() as tx:
            tx.remove(a)
            raise RuntimeError("boom")
    assert folders(db.conn) == [PLAY + "c1/movie/"]


def test_a_folder_like_ours_in_other_case_is_never_touched(db, store):
    other = "PLUGIN://plugin.video.jellybear/play/c1/movie/"
    db.conn.execute("INSERT INTO path(strPath, strContent) VALUES (?, 'movies')", (other,))
    db.conn.commit()
    a = add_kind(store, "movie", "m1")
    with store.transaction() as tx:
        tx.remove(a)
    assert one(db.conn, "SELECT strContent FROM path WHERE strPath = ?", (other,)) == ("movies",)
    assert folders(db.conn) == []


def test_own_connection_ids_ignore_play_folders(db, store):
    cid = "0123456789abcdef0123456789abcdef"
    db.conn.execute("INSERT INTO path(strPath, strContent) VALUES (?, 'movies')",
                    (PLAY + cid + "/movie/",))
    db.conn.execute("INSERT INTO path(strPath, strContent) VALUES (?, 'movies')",
                    (ROOT + cid + "/movie/",))
    db.conn.commit()
    with store.reading() as reader:
        assert reader.own_connection_ids() == []


def _old_form(conn, ref, url):
    conn.execute("UPDATE files SET strFilename = ? WHERE idFile = ?", (url, ref.file_id))
    conn.commit()


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_a_row_with_the_old_play_url_is_not_ours_by_url(db, store, kind):
    """Task 4 moves 0.3.0 rows into their kind folder first; until then the URL check
    (I4) does not take them for the item's row."""
    from jellybear.domain.model import ItemRef
    from kodi_video_helpers import NO_USER_DATA
    ref = add_kind(store, kind, "x1")
    of = ItemRef("c1", "x1")
    db.mapping.put_item(of, "L1", ref, "e1", NO_USER_DATA, kodi_db="video")
    _old_form(db.conn, ref, PLAY + "c1/x1")
    with store.reading() as reader:
        assert not reader.exists(ref, of=of)
        assert reader.existing("c1", {"x1": ref}) == set()
        assert reader.exists(ref)                   # still a row under our prefix
    with store.transaction() as tx:
        tx.remove(ref, of=of)
    with store.reading() as reader:
        assert reader.exists(ref)
    _old_form(db.conn, ref, PLAY + "c1/%s/x1" % kind)
    with store.reading() as reader:
        assert reader.exists(ref, of=of)
        assert reader.existing("c1", {"x1": ref}) == {"x1"}


def test_a_row_playing_another_kinds_url_is_not_that_item(db, store):
    from jellybear.domain.model import ItemRef
    from kodi_video_helpers import NO_USER_DATA
    ref = add_kind(store, "movie", "x1")
    db.mapping.put_item(ItemRef("c1", "x1"), "L1", ref, "e1", NO_USER_DATA, kodi_db="video")
    with store.reading() as reader:
        assert reader.existing("c1", {"x1": ref}) == {"x1"}
    _old_form(db.conn, ref, PLAY + "c1/episode/x1")
    with store.reading() as reader:
        assert not reader.exists(ref, of=ItemRef("c1", "x1"))
        assert reader.existing("c1", {"x1": ref}) == set()
