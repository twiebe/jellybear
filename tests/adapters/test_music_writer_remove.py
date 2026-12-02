"""KodiMusicStore: removal, play state, own rows and art of our music rows only."""
import sqlite3
from datetime import datetime, timezone

from foreign_music_rows import JF_PATH, LOCAL_ARTIST, populate
from jellybear.domain.model import KodiRef, UserData
from kodi_music_helpers import (  # noqa: F401  (music_db is a fixture)
    CID, NO_USER_DATA, add, album, artist, artist_id, count, genre_id,
    insert_foreign_artist, music_db, music_mark, one, rows, song,
)

C1 = "0123456789abcdef0123456789abcdef"
C2 = "fedcba9876543210fedcba9876543210"
IMG = "http://jf:8096/Items/%s/Images/Primary/0?tag=t&maxWidth=400"
WIDTHS = {"poster": 800, "thumb": 1280, "fanart": 3840, "logo": 1600}


def _remove(store, kref, children=()):
    with store.transaction() as tx:
        return tx.remove(kref, children=children)


def _map(music_db, item, kref):
    music_db.mapping.put_item(item.ref, item.library_id, kref, item.etag, NO_USER_DATA,
                              kodi_db="music")


def _album_with_songs(store, cid=CID, item_id="al1", title="Kdev Album", songs=2):
    with store.transaction() as tx:
        al = tx.upsert(album(item_id, title, cid=cid), None)
        refs = [tx.upsert(song("%s-so%d" % (item_id, n), "Song %d" % n, n, item_id, cid=cid),
                          None, al) for n in range(1, songs + 1)]
    return al, refs


def _our_paths(conn):
    return count(conn, "path", "strPath LIKE 'plugin://plugin.video.jellybear/%'")


def test_removing_a_song_releases_unlinked_artists(music_db):
    store, conn = music_db.store, music_db.conn
    foreign = insert_foreign_artist(conn, LOCAL_ARTIST)
    with store.transaction() as tx:
        al = tx.upsert(album(), None)
        s1 = tx.upsert(song("so1", "One", 1, artists=("Kdev Artist", "Guest", LOCAL_ARTIST),
                            genres=("Synthwave", "Solo Genre")), None, al)
        s2 = tx.upsert(song("so2", "Two", 2), None, al)
    guest, solo = artist_id(conn, "Guest"), genre_id(conn, "Solo Genre")
    assert _remove(store, s1) == []
    assert one(conn, "SELECT 1 FROM song WHERE idSong = ?", (s1.kodi_id,)) is None
    # ours and unlinked: gone with their marks; still linked or foreign: kept
    assert artist_id(conn, "Guest") is None and music_mark(conn, "artist", guest) is None
    assert genre_id(conn, "Solo Genre") is None and music_mark(conn, "genre", solo) is None
    assert artist_id(conn, "Kdev Artist") is not None and genre_id(conn, "Synthwave")
    assert artist_id(conn, LOCAL_ARTIST) == foreign
    assert one(conn, "SELECT strBiography FROM artist WHERE idArtist = ?", (foreign,)) == (
        "local",)
    assert count(conn, "art", "media_type = 'artist' AND media_id = ?", (foreign,)) == 1
    # the regular album stays, the path stays while a song is on it
    assert count(conn, "album", "idAlbum = ?", (al.kodi_id,)) == 1 and _our_paths(conn) == 1
    assert _remove(store, s2) == []
    assert count(conn, "song") == 0 and _our_paths(conn) == 0
    assert count(conn, "album", "idAlbum = ?", (al.kodi_id,)) == 1
    # role rows are never touched
    assert rows(conn, "SELECT idRole, strRole FROM role") == [(1, "Composer")]


def test_removing_a_single_song_removes_its_album(music_db):
    store, conn = music_db.store, music_db.conn
    ref = add(store, song("so1", "Lonely", album_id=None, artists=("Solo Artist",),
                          album_artists=()))
    single = one(conn, "SELECT idAlbum FROM song WHERE idSong = ?", (ref.kodi_id,))[0]
    solo = artist_id(conn, "Solo Artist")
    assert music_mark(conn, "single", single) == CID + "/Lonely"
    assert _remove(store, ref) == []
    assert count(conn, "album") == 0 and count(conn, "song") == 0
    assert music_mark(conn, "single", single) is None
    assert artist_id(conn, "Solo Artist") is None and music_mark(conn, "artist", solo) is None
    assert _our_paths(conn) == 0
    assert conn.execute("SELECT count(*) FROM jb.shared_row").fetchone()[0] == 0


def test_album_removal_returns_its_songs(music_db):
    store, conn = music_db.store, music_db.conn
    al, songs = _album_with_songs(store)
    for n, ref in enumerate(songs, 1):
        _map(music_db, song("al1-so%d" % n), ref)
    returned = _remove(store, al)
    assert returned == songs and all(r.path_id == songs[0].path_id for r in returned)
    # the caller maps the extras back
    assert [music_db.mapping.ref_for_kodi(r.kodi_type, r.kodi_id).item_id
            for r in returned] == ["al1-so1", "al1-so2"]
    assert count(conn, "album") == 0 and count(conn, "song") == 0
    assert count(conn, "album_artist") == 0 and count(conn, "song_artist") == 0
    assert count(conn, "song_genre") == 0 and count(conn, "art") == 0
    assert music_mark(conn, "album", al.kodi_id) is None
    assert artist_id(conn, "Kdev Artist") is None and genre_id(conn, "Synthwave") is None
    assert _our_paths(conn) == 0
    assert conn.execute("SELECT count(*) FROM jb.shared_row").fetchone()[0] == 0
    # gone now: nothing more
    assert _remove(store, al) == [] and _remove(store, songs[0]) == []


def test_album_with_a_foreign_song_is_kept(music_db):
    store, conn = music_db.store, music_db.conn
    al, songs = _album_with_songs(store, songs=1)
    conn.execute("INSERT INTO path(strPath) VALUES (?)", (JF_PATH,))
    path = conn.execute("SELECT idPath FROM path WHERE strPath = ?", (JF_PATH,)).fetchone()[0]
    conn.execute("INSERT INTO song(idAlbum, idPath, strTitle, strFileName, iTrack)"
                 " VALUES (?, ?, 'Theirs', 'stream.flac', 7)", (al.kodi_id, path))
    theirs = one(conn, "SELECT idSong FROM song WHERE strTitle = 'Theirs'")[0]
    conn.execute("INSERT INTO song_artist(idArtist, idSong, idRole, iOrder, strArtist)"
                 " VALUES (?, ?, 1, 0, 'Kdev Artist')", (artist_id(conn, "Kdev Artist"), theirs))
    assert _remove(store, al) == songs
    # album and foreign song stay, with the foreign song's link; our song is gone
    assert count(conn, "album", "idAlbum = ?", (al.kodi_id,)) == 1
    assert rows(conn, "SELECT idSong FROM song") == [(theirs,)]
    assert count(conn, "song_artist", "idSong = ?", (theirs,)) == 1
    assert artist_id(conn, "Kdev Artist") is not None
    assert count(conn, "path", "strPath = ?", (JF_PATH,)) == 1 and _our_paths(conn) == 0


def test_artist_held_by_an_artist_item_stays(music_db):
    store, conn = music_db.store, music_db.conn
    item = artist("ar1", "Kdev Artist")
    ref = add(store, item)
    _map(music_db, item, ref)
    al, _ = _album_with_songs(store)
    _remove(store, al)
    assert artist_id(conn, "Kdev Artist") == ref.kodi_id
    assert music_mark(conn, "artist", ref.kodi_id) == "Kdev Artist"
    # its own removal: the mapping row of the item removed does not hold it
    assert _remove(store, ref) == []
    assert artist_id(conn, "Kdev Artist") is None
    assert music_mark(conn, "artist", ref.kodi_id) is None
    assert count(conn, "art", "media_type = 'artist'") == 0


def test_artist_mapped_by_two_items_stays_on_one_removal(music_db):
    store, conn = music_db.store, music_db.conn
    first, other = artist("ar1", "Kdev Artist"), artist("ar1", "Kdev Artist", cid=C2)
    ref = add(store, first)
    _map(music_db, first, ref)
    _map(music_db, other, add(store, other))
    assert _remove(store, ref) == []
    assert artist_id(conn, "Kdev Artist") == ref.kodi_id
    # linked rows stay too, mapped or not
    music_db.mapping.drop_item(other.ref)
    _album_with_songs(store)
    _remove(store, ref)
    assert artist_id(conn, "Kdev Artist") == ref.kodi_id


def test_artist_hold_ignores_a_video_mapping(music_db):
    store, conn = music_db.store, music_db.conn
    al, _ = _album_with_songs(store)
    held = artist_id(conn, "Kdev Artist")
    # put_item refuses a video artist; a raw row through the writer's attached jb
    conn.execute("INSERT INTO jb.item_map(connection_id, item_id, library_id, kodi_db,"
                 " kodi_type, kodi_id) VALUES (?, 'v1', 'LV', 'video', 'artist', ?)",
                 (CID, held))
    _remove(store, al)
    assert artist_id(conn, "Kdev Artist") is None
    assert music_mark(conn, "artist", held) is None


def test_own_rows_lists_only_this_connection(music_db):
    store, conn = music_db.store, music_db.conn
    populate(conn)
    al1, songs1 = _album_with_songs(store, C1)
    al2, songs2 = _album_with_songs(store, C2, "al2", "Kdev Album")
    single = add(store, song("so9", "Lonely", album_id=None, cid=C1))
    single_album = one(conn, "SELECT idAlbum FROM song WHERE idSong = ?", (single.kodi_id,))[0]
    _album_with_songs(store, CID, "al3", "Not hex")
    with store.reading() as reader:
        # a single with its song is not listed: it goes with the song
        assert reader.own_rows(C1) == songs1 + [single, al1]
        assert reader.own_rows(C2) == songs2 + [al2]
        # artists are shared rows and never listed; "c1" is not a connection id
        assert reader.own_connection_ids() == [C1, C2]
        assert reader.own_rows("ffffffffffffffffffffffffffffffff") == []
    # a path under our prefix whose name is not ours: an exact prefix only
    conn.execute("INSERT INTO path(strPath) VALUES (?)",
                 ("PLUGIN://plugin.video.jellybear/play/%s/" % ("a" * 32),))
    conn.execute("INSERT INTO jb.shared_row(kodi_db, kodi_table, row_id, name)"
                 " VALUES ('video', 'album', 9999, ?)", ("b" * 32 + "/X",))
    with store.reading() as reader:
        assert reader.own_connection_ids() == [C1, C2]


def test_own_rows_lists_a_single_left_without_its_song(music_db):
    store, conn = music_db.store, music_db.conn
    single = add(store, song("so9", "Lonely", album_id=None, cid=C1))
    single_album = one(conn, "SELECT idAlbum FROM song WHERE idSong = ?", (single.kodi_id,))[0]
    # a crash leftover: the song is gone, its single stayed
    conn.execute("DELETE FROM song WHERE idSong = ?", (single.kodi_id,))
    with store.reading() as reader:
        assert reader.own_rows(C1) == [KodiRef("album", single_album, None, None)]
        assert reader.own_connection_ids() == [C1]


def test_own_connection_ids_from_album_marks(music_db):
    store, conn = music_db.store, music_db.conn
    al = add(store, album(cid=C2))
    with store.reading() as reader:
        assert reader.own_connection_ids() == [C2]
        assert reader.own_rows(C2) == [al]


def test_reused_album_id_is_not_ours(music_db):
    store, conn = music_db.store, music_db.conn
    al, songs = _album_with_songs(store, C1, songs=1)
    _remove(store, songs[0])
    # Kodi deleted the album and gave its id to an album of its own (before MyMusic85)
    conn.execute("DELETE FROM album WHERE idAlbum = ?", (al.kodi_id,))
    conn.execute("INSERT INTO album(idAlbum, strAlbum) VALUES (?, 'Theirs')", (al.kodi_id,))
    with store.reading() as reader:
        assert not reader.exists(al)
        assert reader.own_rows(C1) == [] and reader.own_connection_ids() == []
    assert _remove(store, al) == []
    assert one(conn, "SELECT strAlbum FROM album WHERE idAlbum = ?", (al.kodi_id,)) == (
        "Theirs",)


def test_exists(music_db):
    store, conn = music_db.store, music_db.conn
    foreign = populate(conn)
    al, songs = _album_with_songs(store)
    ar = add(store, artist("ar1", "Kdev Artist"))
    with store.reading() as reader:
        assert reader.exists(al) and reader.exists(songs[0]) and reader.exists(ar)
        assert reader.exists(KodiRef("artist", foreign["artist"], None, None))
        assert not reader.exists(KodiRef("album", foreign["album"], None, None))
        assert not reader.exists(KodiRef("song", foreign["songs"][0], None, foreign["path"]))
        assert not reader.exists(KodiRef("song", songs[0].kodi_id, None, foreign["path"]))
        assert not reader.exists(KodiRef("movie", al.kodi_id, None, None))
    _remove(store, songs[0])
    with store.reading() as reader:
        assert not reader.exists(songs[0])



def test_exists_and_remove_of_a_song_check_the_item_it_is_given(music_db):
    """I4: a song's row at its mapped id holds another song of ours (Kodi reuses ids)."""
    from jellybear.domain.model import ItemRef
    store = music_db.store
    al, songs = _album_with_songs(store)
    mine, other = ItemRef(CID, "al1-so1"), ItemRef(CID, "al1-so2")
    with store.reading() as reader:
        assert reader.exists(songs[0], of=mine)
        assert not reader.exists(songs[0], of=other)
        assert not reader.exists(songs[0], of=ItemRef(C2, "al1-so1"))
        assert reader.exists(al, of=mine)            # no play URL: as before
    with store.transaction() as tx:
        tx.remove(songs[0], of=other)
    with store.reading() as reader:
        assert reader.exists(songs[0])
    with store.transaction() as tx:
        tx.remove(songs[0], of=mine)
    with store.reading() as reader:
        assert not reader.exists(songs[0])

def test_foreign_rows_are_never_removed(music_db):
    conn = music_db.conn
    foreign = populate(conn)
    before = [rows(conn, "SELECT * FROM %s ORDER BY 1" % t)
              for t in ("artist", "album", "song", "path", "genre", "art")]
    for kref in (KodiRef("song", foreign["songs"][0], None, foreign["path"]),
                 KodiRef("song", foreign["songs"][2], None, foreign["jf_path"]),
                 KodiRef("album", foreign["album"], None, None),
                 KodiRef("album", foreign["jf_album"], None, None),
                 KodiRef("artist", foreign["artist"], None, None),
                 KodiRef("artist", foreign["jf_artist"], None, None)):
        assert _remove(music_db.store, kref) == []
    assert before == [rows(conn, "SELECT * FROM %s ORDER BY 1" % t)
                      for t in ("artist", "album", "song", "path", "genre", "art")]


def test_set_user_data_on_a_foreign_song_changes_nothing(music_db):
    store, conn = music_db.store, music_db.conn
    foreign = populate(conn)
    al, songs = _album_with_songs(store)
    at = datetime(2026, 11, 30, 18, 5, tzinfo=timezone.utc)
    played = UserData(True, 4, 0.0, at, False)
    theirs = KodiRef("song", foreign["songs"][0], None, foreign["path"])
    before = rows(conn, "SELECT * FROM song WHERE idSong = ?", (theirs.kodi_id,))
    with store.transaction() as tx:
        tx.set_user_data(theirs, played)
        tx.set_user_data(KodiRef("song", theirs.kodi_id, None, songs[0].path_id), played)
        tx.set_user_data(songs[0], played)
        tx.set_user_data(al, played)    # no-op for albums and artists
        tx.set_user_data(KodiRef("artist", 1, None, None), played)
    assert rows(conn, "SELECT * FROM song WHERE idSong = ?", (theirs.kodi_id,)) == before
    assert one(conn, "SELECT iTimesPlayed, lastplayed FROM song WHERE idSong = ?",
               (songs[0].kodi_id,)) == (4, "2026-11-30 18:05:00")
    with store.transaction() as tx:
        tx.set_user_data(songs[0], UserData(False, 4, 0.0, None, False))
        tx.set_user_data(songs[1], UserData(True, 0, 0.0, at, False))
    assert one(conn, "SELECT iTimesPlayed, lastplayed FROM song WHERE idSong = ?",
               (songs[0].kodi_id,)) == (0, None)
    assert one(conn, "SELECT iTimesPlayed FROM song WHERE idSong = ?",
               (songs[1].kodi_id,)) == (1,)


def test_art_rewrite_skips_foreign_artists(music_db):
    store, conn = music_db.store, music_db.conn
    foreign = populate(conn)
    ours = add(store, artist("ar1", "Kdev Artist", artwork={"thumb": IMG % "ar1",
                                                            "fanart": IMG % "ar1b"}))
    linked = add(store, artist("ar2", LOCAL_ARTIST, artwork={"thumb": IMG % "ar2"}))
    al = add(store, album(artwork={"thumb": IMG % "al1", "discart": IMG % "al1d"}))
    s = add(store, song(), parent=al)
    before = rows(conn, "SELECT * FROM art WHERE (media_type = 'artist' AND media_id = ?)"
                  " OR (media_type = 'album' AND media_id = ?) ORDER BY 1",
                  (foreign["artist"], foreign["album"]))
    with store.transaction() as tx:
        assert linked.kodi_id == foreign["artist"]
        assert tx.rewrite_art(linked, WIDTHS) == 0
        assert tx.rewrite_art(KodiRef("album", foreign["album"], None, None), WIDTHS) == 0
        assert tx.rewrite_art(s, WIDTHS) == 0
        assert tx.rewrite_art(ours, WIDTHS) == 2
        assert tx.rewrite_art(al, WIDTHS) == 1    # discart has no kind: its width stays
        assert tx.rewrite_art(al, WIDTHS) == 0
    assert rows(conn, "SELECT * FROM art WHERE (media_type = 'artist' AND media_id = ?)"
                      " OR (media_type = 'album' AND media_id = ?) ORDER BY 1",
                (foreign["artist"], foreign["album"])) == before
    assert rows(conn, "SELECT type, url FROM art WHERE media_type = 'artist' AND media_id = ?"
                      " ORDER BY type", (ours.kodi_id,)) == [
        ("fanart", (IMG % "ar1b").replace("400", "3840")),
        ("thumb", (IMG % "ar1").replace("400", "1280"))]
    assert rows(conn, "SELECT type, url FROM art WHERE media_type = 'album' AND media_id = ?"
                      " ORDER BY type", (al.kodi_id,)) == [
        ("discart", IMG % "al1d"), ("thumb", (IMG % "al1").replace("400", "1280"))]


def test_art_rewrite_adds_and_drops_verifypeer(music_db):
    store, conn = music_db.store, music_db.conn
    al = add(store, album(artwork={"thumb": IMG % "al1"}))
    off = "|verifypeer=false"
    with store.transaction() as tx:
        assert tx.rewrite_art(al, {}, lambda url: False) == 1
    assert one(conn, "SELECT url FROM art WHERE media_id = ? AND media_type = 'album'",
               (al.kodi_id,)) == (IMG % "al1" + off,)
    with store.transaction() as tx:
        assert tx.rewrite_art(al, {}, lambda url: None) == 0
        assert tx.rewrite_art(al, {}, lambda url: True) == 1
    assert one(conn, "SELECT url FROM art WHERE media_id = ? AND media_type = 'album'",
               (al.kodi_id,)) == (IMG % "al1",)


def test_reader_reads_without_the_write_lock(music_db):
    store = music_db.store
    al, songs = _album_with_songs(store, C1)
    blocker = sqlite3.connect(music_db.path, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        with store.reading() as reader:
            assert reader.own_rows(C1) == songs + [al]
            assert reader.own_connection_ids() == [C1]
            assert reader.exists(al)
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()


def test_removed_children_come_first(music_db):
    store, conn = music_db.store, music_db.conn
    al, songs = _album_with_songs(store)
    assert _remove(store, al, children=songs) == []
    assert count(conn, "album") == 0 and count(conn, "song") == 0 and _our_paths(conn) == 0


def test_album_kept_for_a_foreign_song_is_not_listed_until_it_is_gone(music_db):
    store, conn = music_db.store, music_db.conn
    al, songs = _album_with_songs(store, C1, songs=1)
    conn.execute("INSERT INTO path(strPath) VALUES (?)", (JF_PATH,))
    path = one(conn, "SELECT idPath FROM path WHERE strPath = ?", (JF_PATH,))[0]
    conn.execute("INSERT INTO song(idAlbum, idPath, strTitle, strFileName)"
                 " VALUES (?, ?, 'Theirs', 'stream.flac')", (al.kodi_id, path))
    with store.reading() as reader:
        assert reader.own_rows(C1) == songs  # the album is held by a foreign song
        assert reader.own_connection_ids() == [C1]
    assert _remove(store, al) == songs
    assert music_mark(conn, "album", al.kodi_id) == C1 + "/Kdev Album"
    with store.reading() as reader:
        assert reader.own_rows(C1) == [] and reader.own_connection_ids() == []
    # the foreign song leaves: the album is ours to remove again
    conn.execute("DELETE FROM song WHERE strTitle = 'Theirs'")
    with store.reading() as reader:
        assert reader.own_rows(C1) == [al] and reader.own_connection_ids() == [C1]
    assert _remove(store, al) == []
    assert count(conn, "album") == 0 and music_mark(conn, "album", al.kodi_id) is None


def test_own_rows_lists_mapped_artists_last(music_db):
    store, conn = music_db.store, music_db.conn
    foreign = insert_foreign_artist(conn, LOCAL_ARTIST)
    items = [artist("ar1", "Kdev Artist", cid=C1), artist("ar2", LOCAL_ARTIST, cid=C1),
             artist("ar1", "Kdev Artist", cid=C2)]
    refs = [add(store, item) for item in items]
    for item, ref in zip(items, refs):
        _map(music_db, item, ref)
    al, songs = _album_with_songs(store, C1)
    ours = refs[0]
    assert refs[2] == ours and refs[1].kodi_id == foreign
    with store.reading() as reader:
        # songs, albums, then our mapped artists; the foreign one is not listed
        assert reader.own_rows(C1) == songs + [al, ours]
        assert reader.own_rows(C2) == [ours]
    # connection A goes: its sweep keeps the row B maps
    with store.reading() as reader:
        todo = reader.own_rows(C1)
    with store.transaction() as tx:
        for kref in todo:
            tx.remove(kref)
    music_db.mapping.remove_connection(C1)
    assert artist_id(conn, "Kdev Artist") == ours.kodi_id
    with store.reading() as reader:
        assert reader.own_rows(C1) == [] and reader.own_connection_ids() == [C2]
        todo = reader.own_rows(C2)
    with store.transaction() as tx:
        for kref in todo:
            tx.remove(kref)
    assert artist_id(conn, "Kdev Artist") is None
    assert artist_id(conn, LOCAL_ARTIST) == foreign
    music_db.mapping.remove_connection(C2)
    with store.reading() as reader:
        assert reader.own_connection_ids() == []


def test_two_connections_artist_items_of_one_row_removed_together(music_db):
    store, conn = music_db.store, music_db.conn
    first, other = artist("ar1", "Kdev Artist", cid=C1), artist("ar1", "Kdev Artist", cid=C2)
    ref = add(store, first)
    assert add(store, other) == ref
    _map(music_db, first, ref)
    _map(music_db, other, ref)
    with store.transaction() as tx:
        assert tx.remove(ref) == [] and artist_id(conn, "Kdev Artist") == ref.kodi_id
        tx.remove(ref)
    assert artist_id(conn, "Kdev Artist") is None
    # a rolled back removal is not counted: the other connection's mapping holds the row
    ref = add(store, first)
    _map(music_db, first, ref)
    _map(music_db, other, ref)
    with store.transaction() as tx:
        try:
            with tx.item("x"):
                tx.remove(ref)
                raise ValueError("late")
        except Exception:
            pass
        tx.remove(ref)
    assert artist_id(conn, "Kdev Artist") == ref.kodi_id


def test_sweep_removes_an_artist_row_two_items_of_one_connection_map(music_db):
    store, conn = music_db.store, music_db.conn
    first, second = artist("ar1", "Kdev Artist", cid=C1), artist("ar9", "KDEV ARTIST", cid=C1)
    other = artist("ar1", "Kdev Artist", cid=C2)
    ref = add(store, first)
    assert add(store, second) == ref
    for item in (first, second, other):
        _map(music_db, item, ref)

    def sweep(cid):
        with store.reading() as reader:
            todo = reader.own_rows(cid)
        with store.transaction() as tx:
            for kref in todo:
                if tx.exists(kref):
                    tx.remove(kref)
        music_db.mapping.remove_connection(cid)
        return todo

    # another connection's mapping still keeps it
    assert sweep(C1) == [ref]
    assert artist_id(conn, "Kdev Artist") == ref.kodi_id
    # one connection, two mapping rows, listed once: the sweep takes the row
    _map(music_db, first, ref)
    _map(music_db, second, ref)
    music_db.mapping.remove_connection(C2)
    assert sweep(C1) == [ref]
    assert artist_id(conn, "Kdev Artist") is None
    assert music_mark(conn, "artist", ref.kodi_id) is None
