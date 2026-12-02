"""KodiMusicStore: a song or album without artists links Kodi's [Missing Tag] artist, as
Kodi's own scanner does (MusicDatabase.cpp AddAlbum/AddSong/UpdateSong): Kodi lists no song
without an artist link. That row is Kodi's: never written, marked or removed."""
from kodi_music_helpers import (  # noqa: F401  (music_db is a fixture)
    add, album, artist_id, count, music_db, music_mark, one, rows, song,
)

MISSING = "[Missing Tag]"
ROLE_ARTIST = 1


def _remove(store, kref):
    with store.transaction() as tx:
        return tx.remove(kref)


def _artist_row(conn, row_id):
    return one(conn, "SELECT * FROM artist WHERE idArtist = ?", (row_id,))


def _song_artists(conn, song_id):
    return rows(conn, "SELECT idArtist, idRole, iOrder, strArtist FROM song_artist"
                      " WHERE idSong = ?", (song_id,))


def _album_artists(conn, album_id):
    return rows(conn, "SELECT idArtist, iOrder, strArtist FROM album_artist WHERE idAlbum = ?",
                (album_id,))


def _album_of(conn, song_id):
    return one(conn, "SELECT idAlbum FROM song WHERE idSong = ?", (song_id,))[0]


def test_song_and_album_without_artists_link_missing_tag(music_db):
    store, conn = music_db.store, music_db.conn
    assert artist_id(conn, MISSING) == 1      # the fixture's, as Kodi creates it
    before = _artist_row(conn, 1)
    with store.transaction() as tx:
        al = tx.upsert(album(artists=()), None)
        so = tx.upsert(song(artists=(), album_artists=()), None, al)
    assert _album_artists(conn, al.kodi_id) == [(1, 0, MISSING)]
    assert _song_artists(conn, so.kodi_id) == [(1, ROLE_ARTIST, 0, MISSING)]
    # Kodi's scanner leaves the display strings empty (GetArtistString of no credits)
    assert one(conn, "SELECT strArtistDisp FROM song WHERE idSong = ?", (so.kodi_id,)) == ("",)
    assert one(conn, "SELECT strArtistDisp FROM album WHERE idAlbum = ?", (al.kodi_id,)) == ("",)
    assert music_mark(conn, "artist", 1) is None
    assert _artist_row(conn, 1) == before
    # removed: the links go, the row stays as it was
    _remove(store, so)
    _remove(store, al)
    assert count(conn, "song_artist") == 0 and count(conn, "album_artist") == 0
    assert _artist_row(conn, 1) == before and music_mark(conn, "artist", 1) is None


def test_single_without_artists_links_missing_tag(music_db):
    store, conn = music_db.store, music_db.conn
    before = _artist_row(conn, 1)
    so = add(store, song(album_id=None, artists=(), album_artists=()))
    single = _album_of(conn, so.kodi_id)
    assert _album_artists(conn, single) == [(1, 0, MISSING)]
    assert _song_artists(conn, so.kodi_id) == [(1, ROLE_ARTIST, 0, MISSING)]
    _remove(store, so)          # the single goes with its last song
    assert count(conn, "album") == 0 and count(conn, "album_artist") == 0
    assert _artist_row(conn, 1) == before and music_mark(conn, "artist", 1) is None


def test_song_that_gets_artists_drops_missing_tag(music_db):
    store, conn = music_db.store, music_db.conn
    before = _artist_row(conn, 1)
    al = add(store, album())
    so = add(store, song(artists=()), parent=al)
    assert _song_artists(conn, so.kodi_id) == [(1, ROLE_ARTIST, 0, MISSING)]
    add(store, song(artists=("Kdev Artist",)), existing=so, parent=al)
    assert _song_artists(conn, so.kodi_id) == [
        (artist_id(conn, "Kdev Artist"), ROLE_ARTIST, 0, "Kdev Artist")]
    assert _artist_row(conn, 1) == before and music_mark(conn, "artist", 1) is None


def test_missing_tag_found_by_name_not_by_id(music_db):
    """Row 1 renamed (by another source) is not taken; the row named [Missing Tag] is."""
    store, conn = music_db.store, music_db.conn
    conn.execute("UPDATE artist SET strArtist = 'Somebody' WHERE idArtist = 1")
    conn.execute("INSERT INTO artist(strArtist) VALUES (?)", (MISSING,))
    conn.commit()
    missing = artist_id(conn, MISSING)
    assert missing != 1
    so = add(store, song(album_id=None, artists=(), album_artists=()))
    assert _song_artists(conn, so.kodi_id) == [(missing, ROLE_ARTIST, 0, MISSING)]
    assert _album_artists(conn, _album_of(conn, so.kodi_id)) == [(missing, 0, MISSING)]
    assert count(conn, "song_artist", "idArtist = 1") == 0
    assert music_mark(conn, "artist", missing) is None


def test_no_missing_tag_row_is_never_created(music_db):
    store, conn = music_db.store, music_db.conn
    conn.execute("UPDATE artist SET strArtist = 'Somebody' WHERE idArtist = 1")
    conn.commit()
    artists = count(conn, "artist")
    so = add(store, song(album_id=None, artists=(), album_artists=()))
    assert _song_artists(conn, so.kodi_id) == []
    assert count(conn, "artist") == artists and artist_id(conn, MISSING) is None
