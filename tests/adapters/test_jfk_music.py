"""jellyfin-kodi's rows leave Kodi's music DB; nobody else's row changes."""
import pytest

from foreign_music_rows import JF_PATH, LOCAL_ARTIST, LOCAL_GENRE, fingerprint, populate
from jfk_helpers import (DRIFT, DRIFT_ALBUM, MUSIC_GENRE, SAINTS, SAINTS_ALBUM,
                         populate_jellyfin_kodi_music)
from jellybear.adapters.kodi_db import jfk_music
from jellybear.domain.errors import ItemError
from jellybear.domain.jellyfin_kodi import JfkRow, removal_order
from kodi_music_helpers import (NO_USER_DATA, album, artist, artist_id, count, genre_id,
                                insert_foreign_artist, music_db, one, song)  # noqa: F401
from shared_marks import mark_shared


@pytest.fixture
def db(music_db):  # noqa: F811
    music_db.foreign = populate(music_db.conn)
    music_db.krefs = {}
    _jellybear(music_db)
    return music_db


def _jellybear(db):
    """Jellybear's artist, album and song, and an artist without songs, all mapped."""
    def up(item, parent=None):
        with db.store.transaction() as tx:
            kref = tx.upsert(item, None, parent)
        db.mapping.put_item(item.ref, item.library_id, kref, item.etag, NO_USER_DATA,
                            kodi_db="music")
        db.krefs[item.ref.item_id] = kref
        return kref

    up(artist())
    up(artist("ar2", "Jb Lonely Artist"))
    # a foreign artist row Jellybear's artist item maps to: neither marked nor linked
    insert_foreign_artist(db.conn, "Jb Mapped Foreign")
    up(artist("ar3", "Jb Mapped Foreign"))
    album_ref = up(album())
    up(song(), parent=album_ref)


def run(db, rows, direct_paths=False):
    """One transaction: every row in removal order, then one sweep."""
    with db.store.transaction() as tx:
        removed = []
        for row in removal_order(rows):
            with tx.item("jellyfin-kodi %s %d" % (row.media_type, row.kodi_id)):
                removed.append(tx.remove_jellyfin_kodi(row, direct_paths))
        shared = tx.sweep_jellyfin_kodi()
    return removed, shared


def album_id(conn, title):
    row = one(conn, "SELECT idAlbum FROM album WHERE strAlbum = ?", (title,))
    return None if row is None else row[0]


def _left(conn, rows):
    tables = {"song": ("song", "idSong"), "album": ("album", "idAlbum"),
              "artist": ("artist", "idArtist")}
    return [r for r in rows
            if count(conn, tables[r.media_type][0], "%s = ?" % tables[r.media_type][1],
                     (r.kodi_id,))]


def test_removes_all_jellyfin_kodi_music(db):
    c = db.conn
    before = fingerprint(c)
    rows = populate_jellyfin_kodi_music(c)
    songs = [r for r in rows if r.media_type == "song"]
    saints = artist_id(c, SAINTS)
    albums = [album_id(c, SAINTS_ALBUM), album_id(c, DRIFT_ALBUM)]
    own_genre = genre_id(c, MUSIC_GENRE)
    # an album artist no song and no mapping row names: it goes with the album
    c.execute("BEGIN")
    guest = c.execute("INSERT INTO artist(strArtist) VALUES ('Jf Guest')").lastrowid
    c.execute("INSERT INTO album_artist(idArtist, idAlbum, iOrder, strArtist)"
              " VALUES (?, ?, 1, 'Jf Guest')", (guest, albums[0]))
    c.execute("COMMIT")

    removed, shared = run(db, rows)

    assert removed == [r.media_type == "song" for r in removal_order(rows)]
    assert _left(c, rows) == [r for r in rows if r.media_type == "artist"
                              and r.kodi_id == artist_id(c, DRIFT)]
    assert count(c, "path", "idPath IN (%s)" % ",".join("?" * len(songs)),
                 [r.path_id for r in songs]) == 0
    for media_type, ids in (("song", [r.kodi_id for r in songs]), ("album", albums),
                            ("artist", [saints])):
        for row_id in ids:
            assert count(c, "art", "media_id = ? AND media_type = ?", (row_id, media_type)) == 0
    assert count(c, "genre", "strGenre = ?", (MUSIC_GENRE,)) == 0
    assert count(c, "song_genre", "idGenre = ?", (own_genre,)) == 0
    assert count(c, "album_artist", "idAlbum IN (?, ?)", albums) == 0
    assert count(c, "artist", "idArtist = ?", (guest,)) == 0
    # both albums, Chrome Saints, the guest, their genre
    assert shared == 5
    assert fingerprint(c) == before


def test_album_with_local_song_is_kept(db):
    c = db.conn
    rows = populate_jellyfin_kodi_music(c)
    album = album_id(c, SAINTS_ALBUM)
    cur = c.cursor()
    cur.execute("BEGIN")
    path = cur.execute("INSERT INTO path(strPath) VALUES ('/music/Chrome Saints/')").lastrowid
    local = cur.execute("INSERT INTO song(idAlbum, idPath, strTitle, strFileName) VALUES"
                        " (?, ?, 'Local Track', '03.flac')", (album, path)).lastrowid
    cur.execute("INSERT INTO song_artist(idArtist, idSong, idRole, iOrder, strArtist)"
                " VALUES (?, ?, 1, 0, ?)", (artist_id(c, SAINTS), local, SAINTS))
    cur.execute("COMMIT")

    run(db, rows)

    assert one(c, "SELECT idAlbum, idPath FROM song WHERE idSong = ?", (local,)) == (album, path)
    assert one(c, "SELECT strAlbum FROM album WHERE idAlbum = ?", (album,)) == (SAINTS_ALBUM,)
    assert count(c, "art", "media_id = ? AND media_type = 'album'", (album,)) == 1
    assert count(c, "song", "idAlbum = ?", (album,)) == 1
    assert count(c, "artist", "strArtist = ?", (SAINTS,)) == 1
    assert count(c, "path", "idPath = ?", (path,)) == 1
    assert album_id(c, DRIFT_ALBUM) is None


def test_artist_shared_with_local_music_stays(db):
    c = db.conn
    drift = artist_id(c, DRIFT)
    assert DRIFT == LOCAL_ARTIST and drift == db.foreign["artist"]
    bio = one(c, "SELECT strBiography FROM artist WHERE idArtist = ?", (drift,))
    art = one(c, "SELECT url FROM art WHERE media_id = ? AND media_type = 'artist'", (drift,))
    rows = populate_jellyfin_kodi_music(c)

    run(db, rows)

    assert one(c, "SELECT strBiography FROM artist WHERE idArtist = ?", (drift,)) == bio
    assert one(c, "SELECT url FROM art WHERE media_id = ? AND media_type = 'artist'",
               (drift,)) == art
    assert count(c, "song_artist", "idArtist = ?", (drift,)) == 2  # the local songs
    assert count(c, "genre", "strGenre = ?", (LOCAL_GENRE,)) == 1


def test_missing_tag_artist_is_kept(db):
    c = db.conn
    rows = populate_jellyfin_kodi_music(c)
    missing = one(c, "SELECT idArtist FROM artist WHERE strArtist = '[Missing Tag]'")[0]
    song_row = [r for r in rows if r.media_type == "song"][0]
    c.execute("BEGIN")
    c.execute("UPDATE song_artist SET idArtist = ?, strArtist = '[Missing Tag]'"
              " WHERE idSong = ?", (missing, song_row.kodi_id))
    c.execute("COMMIT")
    rows.append(JfkRow("f" * 32, "artist", missing, None, None, None))
    assert count(c, "song_artist", "idArtist = ? AND idSong != ?",
                 (missing, song_row.kodi_id)) == 0
    dump = one(c, "SELECT * FROM artist WHERE idArtist = ?", (missing,))

    removed, _ = run(db, rows)

    assert all(removed[i] for i, r in enumerate(removal_order(rows)) if r.media_type == "song")
    assert one(c, "SELECT * FROM artist WHERE idArtist = ?", (missing,)) == dump


def test_stale_song_ids_are_kept(db):
    c = db.conn
    local_song = db.foreign["songs"][0]
    jf_song = db.foreign["songs"][2]   # foreign_music_rows' own jellyfin-kodi song
    jb_song, jb_album = db.krefs["so1"], db.krefs["al1"]
    jb_artist, jb_lonely = db.krefs["ar1"], db.krefs["ar2"]
    lonely_mapped = one(c, "SELECT count(*) FROM jb.item_map WHERE kodi_db = 'music'"
                           " AND kodi_type = 'artist' AND kodi_id = ?", (jb_lonely.kodi_id,))
    assert lonely_mapped == (1,)
    stale = [JfkRow("a" * 32, "song", local_song, None, db.foreign["path"], None),
             JfkRow("b" * 32, "song", jf_song, None, db.foreign["jf_path"], None),
             JfkRow("c" * 32, "song", jb_song.kodi_id, None, jb_song.path_id, None),
             JfkRow("d" * 32, "album", db.foreign["album"], None, None, None),
             JfkRow("e" * 32, "album", jb_album.kodi_id, None, None, None),
             JfkRow("1" * 32, "artist", db.foreign["artist"], None, None, None),
             JfkRow("2" * 32, "artist", jb_artist.kodi_id, None, None, None),
             JfkRow("3" * 32, "artist", jb_lonely.kodi_id, None, None, None),
             JfkRow("4" * 32, "artist", db.krefs["ar3"].kodi_id, None, None, None)]
    before = fingerprint(c)
    dump = list(c.iterdump())

    # direct paths: a local scan's song at the mapped ids is R-M1's accepted cost
    for direct_paths in (False, True):
        rows = [r for r in stale if not direct_paths or r.jellyfin_id != "a" * 32]
        removed, shared = run(db, rows, direct_paths)
        assert not any(removed) and shared == 0

    assert fingerprint(c) == before
    assert list(c.iterdump()) == dump
    assert one(c, "SELECT strPath FROM path WHERE idPath = ?",
               (db.foreign["jf_path"],)) == (JF_PATH,)


def test_jellybear_marked_genre_is_kept(db):
    c = db.conn
    rows = populate_jellyfin_kodi_music(c)
    genre = genre_id(c, MUSIC_GENRE)
    mark_shared(db.mapping, "genre", genre, MUSIC_GENRE, kodi_db="music")

    run(db, rows)

    assert one(c, "SELECT strGenre FROM genre WHERE idGenre = ?", (genre,)) == (MUSIC_GENRE,)
    assert count(c, "song_genre", "idGenre = ?", (genre,)) == 0


def test_direct_paths(db):
    c = db.conn
    rows = populate_jellyfin_kodi_music(c, direct=True)
    nas = c.execute("SELECT idPath, strPath FROM path WHERE strPath LIKE '/nas/%'"
                    " ORDER BY idPath").fetchall()
    dump = list(c.iterdump())

    removed, shared = run(db, rows, direct_paths=False)
    assert not any(removed) and shared == 0
    assert list(c.iterdump()) == dump

    removed, shared = run(db, rows, direct_paths=True)
    assert removed == [r.media_type == "song" for r in removal_order(rows)]
    assert count(c, "song", "idPath IN (SELECT idPath FROM path WHERE strPath LIKE '/nas/%')") == 0
    assert c.execute("SELECT idPath, strPath FROM path WHERE strPath LIKE '/nas/%'"
                     " ORDER BY idPath").fetchall() == nas
    assert shared == 4


def test_paths_of_stale_rows_are_swept(db):
    c = db.conn
    cur = c.cursor()
    cur.execute("BEGIN")
    stale_path = cur.execute("INSERT INTO path(strPath) VALUES (?)",
                             ("http://jellyfin:8096/Audio/%s/" % ("0" * 32),)).lastrowid
    direct_path = cur.execute("INSERT INTO path(strPath) VALUES ('/nas/stale/')").lastrowid
    cur.execute("COMMIT")
    gone = 999999  # no Kodi row has this id
    stale = [JfkRow("a" * 32, "song", gone, None, stale_path, None),
             JfkRow("b" * 32, "song", gone + 1, None, direct_path, None),
             JfkRow("c" * 32, "song", gone + 2, None, db.foreign["jf_path"], None),
             JfkRow("d" * 32, "song", gone + 3, None, db.foreign["path"], None)]

    removed, shared = run(db, stale)

    assert not any(removed) and shared == 0
    assert count(c, "path", "idPath = ?", (stale_path,)) == 0
    for kept in (direct_path, db.foreign["jf_path"], db.foreign["path"]):
        assert count(c, "path", "idPath = ?", (kept,)) == 1


def test_second_run_changes_nothing(db):
    rows = populate_jellyfin_kodi_music(db.conn)
    run(db, rows)
    dump = list(db.conn.iterdump())

    removed, shared = run(db, rows)

    assert not any(removed) and shared == 0
    assert list(db.conn.iterdump()) == dump


def test_stale_and_live_row_on_one_kodi_id(db):
    # direct paths: only the ids tell the two rows apart
    rows = populate_jellyfin_kodi_music(db.conn, direct=True)
    live = [r for r in rows if r.media_type == "song"][0]
    stale = JfkRow("a" * 32, "song", live.kodi_id, None, live.path_id + 1000, None)

    removed, _ = run(db, [stale, live], direct_paths=True)

    assert removed == [False, True]  # the stale row first: its path does not match
    assert count(db.conn, "song", "idSong = ?", (live.kodi_id,)) == 0


def test_jellybear_mapped_artist_is_kept(db):
    c = db.conn
    rows = populate_jellyfin_kodi_music(c)
    saints = artist_id(c, SAINTS)
    # Jellybear's artist item of the same name maps to their row (linked by name, M1)
    with db.store.transaction() as tx:
        kref = tx.upsert(artist("ar9", SAINTS), None)
    item = artist("ar9", SAINTS)
    db.mapping.put_item(item.ref, item.library_id, kref, item.etag, NO_USER_DATA,
                        kodi_db="music")
    assert kref.kodi_id == saints

    run(db, [r for r in rows if r.media_type != "artist"])

    assert one(c, "SELECT strArtist FROM artist WHERE idArtist = ?", (saints,)) == (SAINTS,)
    assert count(c, "song_artist", "idArtist = ?", (saints,)) == 0


def test_one_bad_row_does_not_stop_the_rest(db, monkeypatch):
    c = db.conn
    rows = populate_jellyfin_kodi_music(c)
    bad = [r for r in rows if r.media_type == "song"][0]
    # abs() of the smallest integer overflows: the delete fails for this song only
    failing = ("DELETE FROM song WHERE idSong = ? AND abs(CASE WHEN idSong = %d"
               " THEN -9223372036854775807 - 1 ELSE 1 END)" % bad.kodi_id)
    monkeypatch.setattr(jfk_music.M, "DELETE_SONG", failing)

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
    assert [r.kodi_id for r in _left(c, rows) if r.media_type != "artist"] == [
        bad.parent_id, bad.kodi_id]
    assert count(c, "song_genre", "idSong = ?", (bad.kodi_id,)) == 2
    assert count(c, "artist", "strArtist = ?", (SAINTS,)) == 1
    assert count(c, "path", "idPath = ?", (bad.path_id,)) == 1
    assert album_id(c, DRIFT_ALBUM) is None


def test_paths_of_reused_song_ids_are_swept(db):
    c = db.conn
    cur = c.cursor()
    cur.execute("BEGIN")
    stale_path = cur.execute("INSERT INTO path(strPath) VALUES (?)",
                             ("http://jellyfin:8096/Audio/%s/" % ("0" * 32),)).lastrowid
    cur.execute("COMMIT")
    local_song = db.foreign["songs"][0]
    jb_song = db.krefs["so1"]
    # their mapped ids are now held by a local and a Jellybear song on other paths
    stale = [JfkRow("0" * 32, "song", local_song, None, stale_path, None),
             JfkRow("1" * 32, "song", jb_song.kodi_id, None, stale_path, None)]
    others = c.execute("SELECT * FROM song WHERE idSong IN (?, ?) ORDER BY idSong",
                       (local_song, jb_song.kodi_id)).fetchall()

    for direct_paths in (False, True):
        removed, shared = run(db, stale, direct_paths)
        assert not any(removed) and shared == 0

    assert count(c, "path", "idPath = ?", (stale_path,)) == 0
    assert c.execute("SELECT * FROM song WHERE idSong IN (?, ?) ORDER BY idSong",
                     (local_song, jb_song.kodi_id)).fetchall() == others
    for kept in (db.foreign["path"], jb_song.path_id):
        assert count(c, "path", "idPath = ?", (kept,)) == 1


def test_add_on_form_songs_pass_with_direct_paths_on(db):
    c = db.conn
    rows = populate_jellyfin_kodi_music(c)
    songs = [r for r in rows if r.media_type == "song"]

    removed, _ = run(db, rows, direct_paths=True)

    assert removed == [r.media_type == "song" for r in removal_order(rows)]
    assert count(c, "song", "idSong IN (%s)" % ",".join("?" * len(songs)),
                 [r.kodi_id for r in songs]) == 0
    assert count(c, "path", "idPath IN (%s)" % ",".join("?" * len(songs)),
                 [r.path_id for r in songs]) == 0
