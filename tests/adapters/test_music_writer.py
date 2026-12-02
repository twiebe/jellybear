"""KodiMusicStore: artists, albums and songs written into MyMusic83 and MyMusic84."""
import sqlite3
from datetime import datetime, timezone

import pytest

from jellybear.adapters.kodi_db import shared_rows, sql_video
from jellybear.adapters.kodi_db.music_writer import KodiMusicStore
from jellybear.adapters.kodi_db.shared_rows import VIDEO_MARKS, SharedRows, _Marks
from jellybear.adapters.kodi_db.video_writer import RetryPolicy
from jellybear.domain.errors import ItemError
from jellybear.domain.model import KodiRef, UserData
from jellybear.ports.library_store import StoreBusy
from kodi_music_helpers import (  # noqa: F401  (music_db is a fixture)
    CID, PLAY, add, album, artist, artist_id, count, genre_id, insert_foreign_artist,
    music_db, music_mark, one, rows, song,
)


def _album_and_songs(store):
    with store.transaction() as tx:
        al = tx.upsert(album(), None)
        s1 = tx.upsert(song("so1", "One", 1), None, al)
        s2 = tx.upsert(song("so2", "Two", 2), None, al)
    return al, s1, s2


def test_album_and_songs_are_written(music_db):
    conn = music_db.conn
    al, s1, s2 = _album_and_songs(music_db.store)
    assert al.kodi_type == "album" and al.file_id is None and al.path_id is None
    row = one(conn, "SELECT strAlbum, strReleaseType, strReview, strReleaseDate, strGenres,"
                    " strMusicBrainzAlbumID, strReleaseGroupMBID, fRating, dateAdded"
                    " FROM album WHERE idAlbum = ?", (al.kodi_id,))
    assert row == ("Kdev Album", "album", "A review.", "2020-05-01", "Synthwave", "mb-al1",
                   "rg-al1", 7.5, "2026-10-28 00:55:52")
    assert music_mark(conn, "album", al.kodi_id) == CID + "/Kdev Album"
    assert rows(conn, "SELECT type, url FROM art WHERE media_id = ? AND media_type = 'album'",
                (al.kodi_id,)) == [("thumb", "http://s/al1.jpg")]
    for ref, item_id, title, track in ((s1, "so1", "One", 1), (s2, "so2", "Two", 2)):
        assert ref.kodi_type == "song" and ref.file_id is None
        row = one(conn, "SELECT song.idAlbum, song.strFileName, path.strPath, song.idPath,"
                        " song.strTitle, song.iTrack, song.iDuration, song.strGenres,"
                        " song.strArtistDisp, song.strMusicBrainzTrackID, song.rating,"
                        " song.iBitRate, song.iSampleRate, song.iChannels, song.strReleaseDate"
                        " FROM song JOIN path ON path.idPath = song.idPath"
                        " WHERE song.idSong = ?", (ref.kodi_id,))
        assert row == (al.kodi_id, item_id, PLAY + CID + "/", ref.path_id, title, track, 215,
                       "Synthwave", "Kdev Artist", "mb-" + item_id, 6.0, 320000, 44100, 2,
                       "2020")
    assert s1.path_id == s2.path_id
    assert count(conn, "path") == 1
    genre = genre_id(conn, "Synthwave")
    assert music_mark(conn, "genre", genre) == "Synthwave"
    assert rows(conn, "SELECT idSong, iOrder FROM song_genre WHERE idGenre = ? ORDER BY idSong",
                (genre,)) == [(s1.kodi_id, 0), (s2.kodi_id, 0)]
    a = artist_id(conn, "Kdev Artist")
    assert music_mark(conn, "artist", a) == "Kdev Artist"
    assert rows(conn, "SELECT idSong, idRole FROM song_artist WHERE idArtist = ?"
                      " ORDER BY idSong", (a,)) == [(s1.kodi_id, 1), (s2.kodi_id, 1)]
    # role rows are Kodi's (and jellyfin-kodi's): never touched
    assert rows(conn, "SELECT idRole, strRole FROM role") == [(1, "Composer")]


def test_song_track_holds_the_disc(music_db):
    store, conn = music_db.store, music_db.conn
    al = add(store, album())
    ref = add(store, song(disc=2, track=3), parent=al)
    assert one(conn, "SELECT iTrack FROM song WHERE idSong = ?", (ref.kodi_id,)) == (131075,)
    other = add(store, song("so2", track=None, disc=None), parent=al)
    assert one(conn, "SELECT iTrack FROM song WHERE idSong = ?", (other.kodi_id,)) == (0,)


def test_artists_linked_in_order(music_db):
    store, conn = music_db.store, music_db.conn
    al = add(store, album(artists=("A", "B")))
    ref = add(store, song(artists=("A", "B"), album_artists=("A", "B")), parent=al)
    a, b = artist_id(conn, "A"), artist_id(conn, "B")
    assert one(conn, "SELECT strArtistDisp FROM album WHERE idAlbum = ?",
               (al.kodi_id,)) == ("A / B",)
    assert rows(conn, "SELECT idArtist, iOrder, strArtist FROM album_artist WHERE idAlbum = ?"
                      " ORDER BY iOrder", (al.kodi_id,)) == [(a, 0, "A"), (b, 1, "B")]
    assert rows(conn, "SELECT idArtist, iOrder, strArtist FROM song_artist WHERE idSong = ?"
                      " ORDER BY iOrder", (ref.kodi_id,)) == [(a, 0, "A"), (b, 1, "B")]
    assert one(conn, "SELECT strArtistDisp FROM song WHERE idSong = ?",
               (ref.kodi_id,)) == ("A / B",)


def test_update_keeps_ids_and_relinks(music_db):
    store, conn = music_db.store, music_db.conn
    al = add(store, album(artists=("A",)))
    ref = add(store, song(artists=("A",), genres=("Old",)), parent=al)
    old_genre = genre_id(conn, "Old")
    al2 = add(store, album(title="Renamed", artists=("B",)), existing=al)
    ref2 = add(store, song(title="Again", artists=("B",), genres=("New",)), existing=ref,
               parent=al2)
    assert al2 == al and ref2 == ref
    assert count(conn, "album") == 1 and count(conn, "song") == 1
    assert one(conn, "SELECT strAlbum, strArtistDisp FROM album WHERE idAlbum = ?",
               (al.kodi_id,)) == ("Renamed", "B")
    assert music_mark(conn, "album", al.kodi_id) == CID + "/Renamed"
    b = artist_id(conn, "B")
    assert rows(conn, "SELECT idArtist FROM album_artist WHERE idAlbum = ?",
                (al.kodi_id,)) == [(b,)]
    assert rows(conn, "SELECT idArtist FROM song_artist WHERE idSong = ?",
                (ref.kodi_id,)) == [(b,)]
    assert rows(conn, "SELECT idGenre FROM song_genre WHERE idSong = ?",
                (ref.kodi_id,)) == [(genre_id(conn, "New"),)]
    assert one(conn, "SELECT strTitle FROM song WHERE idSong = ?", (ref.kodi_id,)) == ("Again",)
    # our rows nothing links any more are gone with their marks
    assert artist_id(conn, "A") is None and genre_id(conn, "Old") is None
    assert music_mark(conn, "genre", old_genre) is None
    # a lost mapping: the song is found again by its file on our path
    again = add(store, song(title="Found", artists=("B",)), parent=al)
    assert again == ref and count(conn, "song") == 1


def test_song_without_album_gets_a_single(music_db):
    store, conn = music_db.store, music_db.conn
    ref = add(store, song(title="Lonely", album_id=None))
    album_id = one(conn, "SELECT idAlbum FROM song WHERE idSong = ?", (ref.kodi_id,))[0]
    row = one(conn, "SELECT strAlbum, strReleaseType, strArtistDisp FROM album"
                    " WHERE idAlbum = ?", (album_id,))
    assert row == ("Lonely", "single", "Kdev Artist")
    assert music_mark(conn, "single", album_id) == CID + "/Lonely"
    assert music_mark(conn, "album", album_id) is None
    # an update keeps the single; it follows the song's title
    again = add(store, song(title="Lonelier", album_id=None), existing=ref)
    assert again == ref and count(conn, "album") == 1
    assert one(conn, "SELECT idAlbum FROM song WHERE idSong = ?", (ref.kodi_id,)) == (album_id,)
    assert music_mark(conn, "single", album_id) == CID + "/Lonelier"
    # the song joins a real album: its single goes
    al = add(store, album())
    add(store, song(title="Lonelier"), existing=ref, parent=al)
    assert count(conn, "album") == 1 and music_mark(conn, "single", album_id) is None


def test_song_of_an_unsynced_album_is_an_item_error(music_db):
    store, conn = music_db.store, music_db.conn
    with store.transaction() as tx:
        with pytest.raises(ItemError):
            with tx.item("Kdev Song"):
                tx.upsert(song(album_id="al-missing"), None)
    assert count(conn, "song") == 0 and count(conn, "album") == 0
    # a parent that is not our album is no album either
    with store.transaction() as tx:
        with pytest.raises(ItemError):
            tx.upsert(song(), None, KodiRef("album", 999, None, None))


def test_foreign_artist_is_linked_not_written(music_db):
    store, conn = music_db.store, music_db.conn
    foreign = insert_foreign_artist(conn, "Neon Drift")
    al = add(store, album(artists=("Neon Drift",)))
    assert rows(conn, "SELECT idArtist FROM album_artist WHERE idAlbum = ?",
                (al.kodi_id,)) == [(foreign,)]
    ref = add(store, artist("ar1", "Neon Drift", plot="from jellyfin"))
    assert ref == KodiRef("artist", foreign, None, None)
    assert one(conn, "SELECT strBiography, strMusicBrainzArtistID FROM artist"
                     " WHERE idArtist = ?", (foreign,)) == ("local", None)
    assert rows(conn, "SELECT url FROM art WHERE media_id = ? AND media_type = 'artist'",
                (foreign,)) == [("/local/thumb.jpg",)]
    assert music_mark(conn, "artist", foreign) is None
    # our own artist gets everything
    ours = add(store, artist("ar2", "Kdev Artist"))
    assert one(conn, "SELECT strSortName, strBiography, strGenres, strMusicBrainzArtistID"
                     " FROM artist WHERE idArtist = ?", (ours.kodi_id,)) == (
        "Kdev Artist", "An artist.", "Synthwave", "mb-ar2")
    assert rows(conn, "SELECT type, url FROM art WHERE media_id = ? AND media_type = 'artist'",
                (ours.kodi_id,)) == [("thumb", "http://s/ar2.jpg")]


def test_taken_musicbrainz_id_is_left_out(music_db):
    store, conn = music_db.store, music_db.conn
    insert_foreign_artist(conn, "Foreign", mbid="X")
    ref = add(store, artist("ar1", "Other", musicbrainz={"artist": "X"}))
    assert one(conn, "SELECT strMusicBrainzArtistID, strBiography FROM artist"
                     " WHERE idArtist = ?", (ref.kodi_id,)) == (None, "An artist.")
    # the same for an album and a song (Kodi's unique indexes idxAlbum_2 and idxSong7)
    al = add(store, album("al1"))
    _map_album(conn, "al1", al.kodi_id)
    al2 = add(store, album("al2", musicbrainz={"album": "mb-al1"}))
    assert one(conn, "SELECT strMusicBrainzAlbumID FROM album WHERE idAlbum = ?",
               (al2.kodi_id,)) == (None,)
    add(store, song("so1", track=1, musicbrainz={"track": "T"}), parent=al)
    s2 = add(store, song("so2", track=1, musicbrainz={"track": "T"}), parent=al)
    assert one(conn, "SELECT strMusicBrainzTrackID FROM song WHERE idSong = ?",
               (s2.kodi_id,)) == (None,)


def test_play_count_and_last_played_written(music_db):
    store, conn = music_db.store, music_db.conn
    al = add(store, album())
    played = UserData(True, 3, 0.0, datetime(2026, 11, 1, 20, 15, 0, tzinfo=timezone.utc),
                      False)
    ref = add(store, song(user_data=played), parent=al)
    times, last = one(conn, "SELECT iTimesPlayed, lastplayed FROM song WHERE idSong = ?",
                      (ref.kodi_id,))
    assert times == 3 and last and last.startswith("2026-11-0")
    add(store, song(), existing=ref, parent=al)
    assert one(conn, "SELECT iTimesPlayed, lastplayed FROM song WHERE idSong = ?",
               (ref.kodi_id,)) == (0, None)


def test_one_bad_song_rolls_back_alone(music_db):
    store, conn = music_db.store, music_db.conn
    al = add(store, album())
    with store.transaction() as tx:
        with tx.item("good"):
            good = tx.upsert(song("so1", genres=("Good Genre",)), None, al)
        with pytest.raises(ItemError):
            with tx.item("bad"):
                # music_dto does not type-check scalars: a string track fails this item only
                tx.upsert(song("so2", track="3"), None, al)
        with pytest.raises(ItemError):
            with tx.item("bad after its rows"):
                tx.upsert(song("so4", genres=("Bad Genre",), artists=("Bad Artist",)),
                          None, al)
                raise ValueError("late failure")
        with tx.item("after"):
            tx.upsert(song("so3", track=3, genres=("Bad Genre",)), None, al)
    assert count(conn, "song") == 2
    assert one(conn, "SELECT strFileName FROM song WHERE idSong = ?", (good.kodi_id,)) == ("so1",)
    assert artist_id(conn, "Bad Artist") is None
    # the cache dropped on rollback: the genre the bad item inserted is inserted again
    assert genre_id(conn, "Bad Genre") is not None


def test_music_marks_are_apart_from_video_marks(music_db):
    store, conn = music_db.store, music_db.conn
    al = add(store, album())
    ref = add(store, song(genres=("Gone",)), parent=al)
    gone = genre_id(conn, "Gone")
    conn.execute("INSERT INTO jb.shared_row(kodi_db, kodi_table, row_id, name)"
                 " VALUES ('video', 'genre', ?, 'Gone')", (gone,))
    add(store, song(genres=()), existing=ref, parent=al)
    assert genre_id(conn, "Gone") is None and music_mark(conn, "genre", gone) is None
    assert one(conn, "SELECT name FROM jb.shared_row WHERE kodi_db = 'video'"
                     " AND kodi_table = 'genre' AND row_id = ?", (gone,)) == ("Gone",)


def test_artist_held_by_its_mapping(music_db):
    store, conn = music_db.store, music_db.conn
    ref = add(store, artist("ar1", "Mapped"))
    conn.execute("INSERT INTO jb.item_map(connection_id, item_id, library_id, kodi_type,"
                 " kodi_id, kodi_db) VALUES (?, 'ar1', 'LM', 'artist', ?, 'music')",
                 (CID, ref.kodi_id))
    al = add(store, album(artists=("Mapped",)))
    add(store, album(artists=("Someone",)), existing=al)
    assert artist_id(conn, "Mapped") == ref.kodi_id
    # a video mapping row with that id holds nothing
    conn.execute("DELETE FROM jb.item_map")
    conn.execute("INSERT INTO jb.item_map(connection_id, item_id, library_id, kodi_type,"
                 " kodi_id, kodi_db) VALUES (?, 'v1', 'LV', 'artist', ?, 'video')",
                 (CID, ref.kodi_id))
    add(store, album(artists=("Mapped",)), existing=al)
    add(store, album(artists=("Someone",)), existing=al)
    assert artist_id(conn, "Mapped") is None


def _recorder(waits, abort=False):
    def wait(seconds):
        waits.append(seconds)
        return abort
    return wait


def test_locked_music_db_is_store_busy(music_db):
    blocker = sqlite3.connect(music_db.path, isolation_level=None)
    waits = []
    store = KodiMusicStore(music_db.conn, music_db.profile, music_db.jb_path,
                           RetryPolicy(attempts=3, wait_s=0.01), wait=_recorder(waits))
    blocker.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(StoreBusy) as exc:
            add(store, album())
        assert not isinstance(exc.value, ItemError)
        assert "Kodi music DB stays locked" in str(exc.value)
        assert waits == [0.01, 0.01]
        aborted = []
        store = KodiMusicStore(music_db.conn, music_db.profile, music_db.jb_path,
                               RetryPolicy(attempts=20, wait_s=0.5),
                               wait=_recorder(aborted, abort=True))
        with pytest.raises(StoreBusy) as exc:
            add(store, album())
        assert aborted == [0.5] and "music" in str(exc.value)
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert add(store, album()).kodi_id


def test_busy_inside_an_item_passes_through(music_db):
    busy = StoreBusy("locked")
    with music_db.store.transaction() as tx:
        with pytest.raises(StoreBusy) as exc:
            with tx.item("x"):
                tx.upsert(album(), None)
                raise busy
    assert exc.value is busy and count(music_db.conn, "album") == 0


class _Recording:
    def __init__(self, conn):
        self.conn = conn
        self.calls = []

    def execute(self, sql, args=()):
        self.calls.append((sql, tuple(args)))
        return self.conn.execute(sql, args)


def test_video_shared_rows_unchanged(tmp_path):
    assert VIDEO_MARKS == _Marks(sql_video.mark_shared, sql_video.get_shared_mark,
                                 sql_video.unmark_shared, sql_video.get_shared_in_use, ())
    assert all("'video'" in sql for sql in VIDEO_MARKS[:3])
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.execute("ATTACH DATABASE ':memory:' AS jb")
    conn.execute("CREATE TABLE jb.shared_row(kodi_db TEXT NOT NULL DEFAULT 'video',"
                 " kodi_table TEXT NOT NULL, row_id INTEGER NOT NULL, name TEXT NOT NULL,"
                 " PRIMARY KEY(kodi_db, kodi_table, row_id))")
    conn.execute("CREATE TABLE genre(genre_id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("CREATE TABLE genre_link(genre_id INTEGER, media_id INTEGER, media_type TEXT)")
    cur = _Recording(conn)
    rows_ = SharedRows(cur)
    assert rows_._tables is shared_rows._TABLES
    gid = rows_.id_for("genre", "Drama")
    rows_.release("genre", gid)
    assert cur.calls == [
        (sql_video.all_genre, ()),
        (sql_video.add_genre, ("Drama",)),
        (sql_video.mark_shared, ("genre", gid, "Drama")),
        (sql_video.get_shared_mark, ("genre", gid)),
        (sql_video.get_genre_name, (gid,)),
        (sql_video.get_shared_in_use.format(LinkTable="genre_link", IdColumn="genre_id"),
         (gid,)),
        (sql_video.delete_genre, (gid,)),
        (sql_video.unmark_shared, ("genre", gid)),
    ]


def test_stale_refs_to_foreign_rows_are_never_written(music_db):
    store, conn = music_db.store, music_db.conn
    cur = conn.cursor()
    cur.execute("BEGIN")
    cur.execute("INSERT INTO path(strPath) VALUES ('http://jellyfin:8096/Audio/')")
    path_id = cur.lastrowid
    cur.execute("INSERT INTO album(strAlbum, strReleaseType) VALUES ('Kdev Album', 'album')")
    foreign_album = cur.lastrowid
    cur.execute("INSERT INTO song(idAlbum, idPath, strTitle, iTrack, strFileName)"
                " VALUES (?, ?, 'Local', 1, 'so1')", (foreign_album, path_id))
    foreign_song = cur.lastrowid
    cur.execute("COMMIT")
    before = rows(conn, "SELECT * FROM album"), rows(conn, "SELECT * FROM song")
    al = add(store, album(), existing=KodiRef("album", foreign_album, None, None))
    assert al.kodi_id != foreign_album
    ref = add(store, song(), existing=KodiRef("song", foreign_song, None, path_id), parent=al)
    assert ref.kodi_id != foreign_song and ref.path_id != path_id
    assert rows(conn, "SELECT * FROM album WHERE idAlbum = ?", (foreign_album,)) == before[0]
    assert rows(conn, "SELECT * FROM song WHERE idSong = ?", (foreign_song,)) == before[1]
    assert music_mark(conn, "album", foreign_album) is None
    # a foreign album is never a song's parent
    with store.transaction() as tx:
        with pytest.raises(ItemError):
            tx.upsert(song("so2"), None, KodiRef("album", foreign_album, None, None))


def _map_album(conn, item_id, kodi_id):
    conn.execute("INSERT INTO jb.item_map(connection_id, item_id, library_id, kodi_type,"
                 " kodi_id, kodi_db) VALUES (?, ?, 'LM', 'album', ?, 'music')",
                 (CID, item_id, kodi_id))


def test_lost_album_mapping_reuses_our_album(music_db):
    store, conn = music_db.store, music_db.conn
    first = add(store, album("al1"))
    # the Kodi commit went through, the mapping write did not: existing is None again
    again = add(store, album("al1", plot="Rewritten."))
    assert again == first
    assert count(conn, "album") == 1
    assert one(conn, "SELECT strReview FROM album WHERE idAlbum = ?",
               (first.kodi_id,)) == ("Rewritten.",)


def test_same_title_albums_keep_their_own_rows(music_db):
    store, conn = music_db.store, music_db.conn
    first = add(store, album("al1", title="Greatest Hits", artists=("A",)))
    _map_album(conn, "al1", first.kodi_id)
    second = add(store, album("al2", title="Greatest Hits", artists=("B",)))
    assert second.kodi_id != first.kodi_id
    # two of them on one page: neither mapping is written yet
    with store.transaction() as tx:
        third = tx.upsert(album("al3", title="Best Of"), None)
        fourth = tx.upsert(album("al4", title="Best Of"), None)
    assert third.kodi_id != fourth.kodi_id
    assert count(conn, "album") == 4
    # another connection's album of that title is not ours to reuse
    other = add(store, album("al5", title="Best Of", cid="c2"))
    assert other.kodi_id not in (third.kodi_id, fourth.kodi_id)
