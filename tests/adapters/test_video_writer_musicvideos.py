"""Music videos in Kodi's MyVideos: the musicvideo table as CVideoDatabase writes it."""
import sqlite3
from datetime import datetime, timezone

import pytest

from foreign_rows import (
    FOREIGN_ARTIST, FOREIGN_ARTIST_THUMB, PKC_MUSICVIDEO_FILE, fingerprint, populate_musicvideos,
)
from jellybear.adapters.kodi_db.video_writer import KodiVideoStore, RetryPolicy
from jellybear.domain.errors import ItemError
from jellybear.domain.model import KodiRef, Person, UserData
from jellybear.ports.library_store import StoreBusy
from kodi_musicvideo_helpers import links, musicvideo
from kodi_video_helpers import PLAY, Unbindable, add, count, movie, one, remove
from shared_marks import is_marked

CID_A = "0123456789abcdef0123456789abcdef"
CID_B = "fedcba9876543210fedcba9876543210"


def _row(conn, ref, cols):
    return one(conn, "SELECT %s FROM musicvideo WHERE idMVideo = ?" % cols, (ref.kodi_id,))


def test_musicvideo_written_with_kodi_columns(db, store):
    ref = add(store, musicvideo())
    c = db.conn
    assert ref.kodi_type == "musicvideo" and ref.file_id and ref.path_id
    row = _row(c, ref, "idFile, c00, c04, c05, c06, c08, c09, c10, c11, c12, c13, c14, c15,"
                       " premiered, c01, c02, c03, c07, c16, c17, c18, c19, c20, c21, c22, c23,"
                       " userrating")
    assert row[:14] == (ref.file_id, "Kdev Clip", "215", "Kdev Director", "Kdev Label",
                        "Lights at night.", "Kdev Album", "Neon Drift / Kaito Mori",
                        "Synthwave / Kdev Genre", "3", None, str(ref.path_id), row[12],
                        "2020-05-01")
    assert set(row[14:]) == {None}
    assert one(c, "SELECT type, value FROM uniqueid WHERE uniqueid_id = ?", (int(row[12]),)) == (
        "imdb", "tt9000001")
    assert one(c, "SELECT idPath, strFilename, dateAdded FROM files WHERE idFile = ?",
               (ref.file_id,)) == (ref.path_id, PLAY + "c1/musicvideo/mv1", "2026-10-28 00:55:52")
    assert one(c, "SELECT strPath, strContent, strScraper, noUpdate FROM path WHERE idPath = ?",
               (ref.path_id,)) == ("plugin://plugin.video.jellybear/", None, None, 1)
    # Kodi keeps no rating for a music video (no VIDEODB_ID_MUSICVIDEO_* rating column)
    assert count(c, "rating") == 0
    art = dict(c.execute("SELECT type, url FROM art WHERE media_id = ? AND"
                         " media_type = 'musicvideo'", (ref.kodi_id,)).fetchall())
    assert art == {"thumb": "http://s/mv-thumb.jpg", "fanart": "http://s/mv-fanart.jpg"}
    assert sorted(r[0] for r in c.execute(
        "SELECT g.name FROM genre_link l JOIN genre g ON g.genre_id = l.genre_id"
        " WHERE l.media_id = ? AND l.media_type = 'musicvideo'", (ref.kodi_id,))) == [
        "Kdev Genre", "Synthwave"]
    assert count(c, "studio_link", "media_id = ? AND media_type = 'musicvideo'",
                 (ref.kodi_id,)) == 1
    assert c.execute("SELECT iStreamType, strVideoCodec, strAudioCodec FROM streamdetails"
                     " WHERE idFile = ? ORDER BY iStreamType", (ref.file_id,)).fetchall() == [
        (0, "h264", None), (1, None, "aac")]


def test_sparse_musicvideo_writes_kodi_defaults(db, store):
    ref = add(store, musicvideo(premiered=None, track=None, album="", people=(), genres=(),
                                studios=(), unique_ids={}))
    # no date: the year, as Kodi writes it; no track: Kodi's -1
    assert _row(db.conn, ref, "premiered, c12, c09, c10, c05, c15") == (
        "2020", "-1", "", "", "", None)


def test_artists_and_directors_linked(db, store):
    ref = add(store, musicvideo())
    c = db.conn
    assert links(c, "actor_link", ref.kodi_id) == [
        ("Kdev Actor", "Dancer", 0), ("Neon Drift", "", 1), ("Kaito Mori", "", 2)]
    assert links(c, "director_link", ref.kodi_id) == ["Kdev Director"]
    # Kodi links no writers for a music video (SetDetailsForMusicVideo)
    assert count(c, "writer_link") == 0 and count(c, "actor", "name = 'Kdev Writer'") == 0
    assert one(c, "SELECT a.url FROM art a JOIN actor p ON p.actor_id = a.media_id"
                  " WHERE a.media_type = 'actor' AND p.name = 'Kdev Actor'") == (
        "http://s/actor.jpg",)


def test_artists_after_the_people_whatever_their_order(db, store):
    people = (Person("Neon Drift", "", "Artist", None),
              Person("Kdev Actor", "Dancer", "Actor", None))
    ref = add(store, musicvideo(people=people))
    assert links(db.conn, "actor_link", ref.kodi_id) == [
        ("Kdev Actor", "Dancer", 0), ("Neon Drift", "", 1)]


def test_artist_named_like_an_actor_is_linked_once(db, store):
    """Kodi links an artist only if no actor_link of that person exists (AddToLinkTable)."""
    people = (Person("Neon Drift", "Singer", "Actor", None),
              Person("Neon Drift", "", "Artist", None),
              Person("Kaito Mori", "", "Artist", None),
              Person("kaito mori", "", "Artist", None),
              Person("Kaito Mori", "", "Artist", None))
    with store.transaction() as tx:
        with tx.item("mv1"):
            ref = tx.upsert(musicvideo(people=people), None)
    c = db.conn
    assert links(c, "actor_link", ref.kodi_id) == [("Neon Drift", "Singer", 0),
                                                   ("Kaito Mori", "", 1)]
    assert count(c, "actor") == 2
    assert _row(c, ref, "c10") == ("Neon Drift / Kaito Mori / kaito mori",)


def test_no_videoversion_row(db, store):
    ref = add(store, musicvideo())
    add(store, musicvideo(title="Again"), ref)
    assert count(db.conn, "videoversion") == 0


def test_foreign_actor_is_reused_for_an_artist(db, store):
    local, _ = populate_musicvideos(db.conn)
    artist = one(db.conn, "SELECT actor_id FROM actor WHERE name = ?", (FOREIGN_ARTIST,))[0]
    people = (Person(FOREIGN_ARTIST, "", "Artist", "http://s/ours.jpg"),)
    ref = add(store, musicvideo(people=people))
    c = db.conn
    assert count(c, "actor", "name = ?", (FOREIGN_ARTIST,)) == 1
    assert one(c, "SELECT actor_id FROM actor_link WHERE media_id = ? AND"
                  " media_type = 'musicvideo'", (ref.kodi_id,)) == (artist,)
    assert not is_marked(db.mapping, "actor", artist)
    assert c.execute("SELECT url FROM art WHERE media_id = ? AND media_type = 'actor'",
                     (artist,)).fetchall() == [(FOREIGN_ARTIST_THUMB,)]
    remove(store, ref)
    assert one(c, "SELECT name FROM actor WHERE actor_id = ?", (artist,)) == (FOREIGN_ARTIST,)
    assert count(c, "actor_link", "actor_id = ? AND media_id = ?", (artist, local.kodi_id)) == 1


def test_update_keeps_ids(db, store):
    ref = add(store, musicvideo())
    kaito = one(db.conn, "SELECT actor_id FROM actor WHERE name = 'Kaito Mori'")[0]
    changed = musicvideo(title="Kdev Clip (Live)", album="Live", track=7,
                         people=(Person("Neon Drift", "", "Artist", None),
                                 Person("Mira Sol", "", "Artist", None)),
                         artwork={"thumb": "http://s/live.jpg"}, unique_ids={"tmdb": "77"})
    again = add(store, changed, ref)
    c = db.conn
    assert again == ref
    assert count(c, "musicvideo") == 1 and count(c, "files") == 1 and count(c, "path") == 2
    row = _row(c, ref, "c00, c09, c10, c12, c14, c15")
    assert row[:5] == ("Kdev Clip (Live)", "Live", "Neon Drift / Mira Sol", "7", str(ref.path_id))
    assert one(c, "SELECT type FROM uniqueid WHERE uniqueid_id = ?", (int(row[5]),)) == ("tmdb",)
    assert count(c, "uniqueid") == 1
    assert links(c, "actor_link", ref.kodi_id) == [("Neon Drift", "", 0), ("Mira Sol", "", 1)]
    assert links(c, "director_link", ref.kodi_id) == []
    assert [r[0] for r in c.execute("SELECT url FROM art WHERE media_type = 'musicvideo'")] == [
        "http://s/live.jpg"]
    # our artist that is linked nowhere any more is released
    assert count(c, "actor", "name = 'Kaito Mori'") == 0
    assert not is_marked(db.mapping, "actor", kaito)


def test_same_musicvideo_without_ref_reuses_our_row(db, store):
    first = add(store, musicvideo())
    assert add(store, musicvideo(title="Other")) == first
    assert add(store, musicvideo(), KodiRef("musicvideo", first.kodi_id + 9, 999, None)) == first
    assert count(db.conn, "musicvideo") == 1


def test_play_state_and_resume(db, store):
    played = datetime(2026, 11, 30, 18, 5, 0, tzinfo=timezone.utc)
    ref = add(store, musicvideo(user_data=UserData(True, 2, 61.5, played, False)))
    c = db.conn
    assert one(c, "SELECT playCount, lastPlayed FROM files WHERE idFile = ?", (ref.file_id,)) == (
        2, "2026-11-30 18:05:00")
    assert c.execute("SELECT timeInSeconds, totalTimeInSeconds, player, type FROM bookmark"
                     " WHERE idFile = ?", (ref.file_id,)).fetchall() == [
        (61.5, 215.0, "VideoPlayer", 1)]
    add(store, musicvideo(), ref)
    assert one(c, "SELECT playCount, lastPlayed FROM files WHERE idFile = ?", (ref.file_id,)) == (
        None, None)
    assert count(c, "bookmark", "idFile = ?", (ref.file_id,)) == 0


def test_remove_keeps_foreign_musicvideo(db, store):
    populate_musicvideos(db.conn)
    before = fingerprint(db.conn)
    ref = add(store, musicvideo(user_data=UserData(True, 1, 40.0, None, False)))
    with store.transaction() as tx:
        assert tx.remove(ref) == []
        assert not tx.exists(ref)
    c = db.conn
    assert fingerprint(c) == before
    assert count(c, "musicvideo") == 2
    assert count(c, "files", "strFilename LIKE 'plugin://plugin.video.jellybear/%'") == 0
    assert count(c, "path", "strPath LIKE 'plugin://plugin.video.jellybear/%'") == 0
    for table in ("bookmark", "streamdetails"):
        assert count(c, table, "idFile = ?", (ref.file_id,)) == 0
    for table in ("actor_link", "director_link", "genre_link", "studio_link", "art", "uniqueid"):
        assert count(c, table, "media_id = ? AND media_type = 'musicvideo'", (ref.kodi_id,)) == 0
    assert c.execute("SELECT count(*) FROM jb.shared_row").fetchone()[0] == 0


def test_foreign_musicvideo_is_never_ours(db, store):
    local, pkc = populate_musicvideos(db.conn)
    before = fingerprint(db.conn)
    with store.transaction() as tx:
        for foreign in (local, pkc):
            assert not tx.exists(foreign)
            assert tx.remove(foreign) == []
            assert tx.rewrite_art(foreign, {"thumb": 10}) == 0
    assert fingerprint(db.conn) == before


def test_two_connections_two_rows(db, store):
    a = add(store, musicvideo(cid=CID_A, user_data=UserData(True, 1, 0.0, None, False)))
    b = add(store, musicvideo(cid=CID_B, user_data=UserData(False, 0, 30.0, None, False)))
    c = db.conn
    assert a.kodi_id != b.kodi_id and a.file_id != b.file_id and a.path_id == b.path_id
    assert one(c, "SELECT strFilename, playCount FROM files WHERE idFile = ?", (a.file_id,)) == (
        PLAY + CID_A + "/musicvideo/mv1", 1)
    assert one(c, "SELECT strFilename, playCount FROM files WHERE idFile = ?", (b.file_id,)) == (
        PLAY + CID_B + "/musicvideo/mv1", None)
    assert count(c, "bookmark", "idFile = ?", (a.file_id,)) == 0
    assert count(c, "bookmark", "idFile = ?", (b.file_id,)) == 1
    remove(store, a)
    assert count(c, "musicvideo") == 1 and count(c, "actor", "name = 'Neon Drift'") == 1


def test_parent_path_is_the_file_path(db, store):
    ref = add(store, musicvideo())
    c = db.conn
    file_path = one(c, "SELECT idPath FROM files WHERE idFile = ?", (ref.file_id,))[0]
    # the row Kodi's clean keeps (CleanDatabase reads musicvideo.c14 as the parent path id)
    assert _row(c, ref, "c14, c13") == (str(file_path), None)
    assert add(store, musicvideo(), ref) == ref
    assert _row(c, ref, "c14") == (str(file_path),)


def test_busy_store_raises_store_busy(db):
    db.conn.close()
    blocker = sqlite3.connect(db.path, isolation_level=None)
    conn = sqlite3.connect(db.path, timeout=0, isolation_level=None)
    waits = []

    def wait(seconds):
        waits.append(seconds)
        return False

    store = KodiVideoStore(conn, db.profile, db.jb_path, RetryPolicy(attempts=2, wait_s=0.1),
                           wait=wait)
    with store.transaction() as tx:
        first = tx.upsert(musicvideo("mv0"), None)
    # a writer holds the lock: the transaction never starts
    blocker.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(StoreBusy):
            with store.transaction() as tx:
                with tx.item("mv1"):
                    tx.upsert(musicvideo("mv1"), None)
    finally:
        blocker.execute("ROLLBACK")
    # a reader holds the lock: the writes are done, the commit stays locked out
    blocker.execute("BEGIN")
    blocker.execute("SELECT count(*) FROM musicvideo").fetchone()
    try:
        with pytest.raises(StoreBusy):
            with store.transaction() as tx:
                with tx.item("mv1"):
                    tx.upsert(musicvideo("mv1"), None)
                tx.remove(first)
    finally:
        blocker.execute("ROLLBACK")
    assert waits == [0.1, 0.1]
    assert not conn.in_transaction
    assert count(conn, "musicvideo") == 1
    assert count(conn, "files", "strFilename = ?", (PLAY + "c1/musicvideo/mv1",)) == 0
    assert count(conn, "actor_link", "media_id = ?", (first.kodi_id,)) == 3
    conn.close()
    blocker.close()
    db.conn = sqlite3.connect(db.path)  # for the fixture teardown


def test_failed_musicvideo_rolls_back_only_itself(db, store):
    with store.transaction() as tx:
        with pytest.raises(ItemError):
            with tx.item("bad"):
                tx.upsert(musicvideo("bad", artwork={"thumb": Unbindable()}), None)
        with tx.item("good"):
            tx.upsert(musicvideo("good"), None)
    c = db.conn
    assert count(c, "musicvideo") == 1
    assert [r[0] for r in c.execute("SELECT strFilename FROM files")] == [PLAY + "c1/musicvideo/good"]


def test_own_rows_and_connection_ids_list_musicvideos(db, store):
    populate_musicvideos(db.conn)
    m = add(store, movie("m1", cid=CID_A))
    a = add(store, musicvideo(cid=CID_A))
    b = add(store, musicvideo("mv2", cid=CID_B))
    with store.reading() as r:
        assert r.own_rows(CID_A) == [m, a]
        assert r.own_rows(CID_B) == [b]
        assert r.own_connection_ids() == [CID_A, CID_B]
        assert r.exists(a) and r.exists(b)
    remove(store, m)
    remove(store, a)
    with store.reading() as r:
        assert r.own_rows(CID_A) == []
        assert r.own_connection_ids() == [CID_B]
    assert one(db.conn, "SELECT count(*) FROM files WHERE strFilename = ?",
               (PKC_MUSICVIDEO_FILE,)) == (1,)


def test_a_musicvideo_ref_is_not_a_movie(db, store):
    ref = add(store, musicvideo())
    as_movie = KodiRef("movie", ref.kodi_id, ref.file_id, ref.path_id)
    with store.transaction() as tx:
        assert not tx.exists(as_movie)
        assert tx.remove(as_movie) == []
    assert count(db.conn, "musicvideo") == 1


WIDTHS = {"poster": 800, "thumb": 1280, "fanart": 3840, "logo": 1600}


def _img(item_id, image, width):
    return "http://jf:8096/Items/%s/Images/%s/0?tag=t1&maxWidth=%d" % (item_id, image, width)


def test_art_rewrite_covers_musicvideos(db, store):
    art = {"thumb": _img("mv1", "Primary", 640), "fanart": _img("mv1", "Backdrop", 1920),
           "clearlogo": _img("mv1", "Logo", 800)}
    ref = add(store, musicvideo(artwork=art))
    with store.transaction() as tx:
        assert tx.rewrite_art(ref, WIDTHS) == 3
        assert tx.rewrite_art(ref, WIDTHS) == 0
    got = dict(db.conn.execute("SELECT type, url FROM art WHERE media_id = ? AND"
                               " media_type = 'musicvideo'", (ref.kodi_id,)))
    assert got == {"thumb": _img("mv1", "Primary", 1280),
                   "fanart": _img("mv1", "Backdrop", 3840),
                   "clearlogo": _img("mv1", "Logo", 1600)}
