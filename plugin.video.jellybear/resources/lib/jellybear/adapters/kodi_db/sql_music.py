"""SQL for Kodi's MyMusic DB, the rules ported from jellyfin-kodi objects/kodi/queries_music.py.

Rewritten without explicit IDs: every INSERT leaves the primary key to SQLite and the caller
reads ``cursor.lastrowid``; no INSERT OR REPLACE. Only strings live here; music_writer.py
holds the logic. Every statement is a top-level UPPERCASE string: the columns an INSERT or
UPDATE names must be in schema_music.REQUIRED_MUSIC (tests/adapters/test_schema_music.py
reads them from this module). Every statement on ``jb.*`` binds ``kodi_db`` (MUSIC_DB).
"""
from __future__ import annotations

from typing import Dict

from .shared_rows import _Marks, _Table
from .sql_video import PLAY_PREFIX

MUSIC_DB = "music"

# Kodi's ROLE_ARTIST (CMusicDatabase): a constant, the role rows are never read or written
ROLE_ARTIST = 1

# path: one per connection, PLAY_PREFIX + connection id + "/"; a song's strFileName is its
# item id. The exact strPath is ours; no LIKE needed

GET_OUR_PATH = """
SELECT      idPath
FROM        path
WHERE       strPath = ?
ORDER BY    idPath
LIMIT       1
"""
ADD_PATH = """
INSERT INTO     path(strPath)
VALUES          (?)
"""
# every path under our play prefix; LIKE ignores ASCII case, the caller takes the exact one
GET_OUR_PATHS = """
SELECT      strPath
FROM        path
WHERE       strPath LIKE '""" + PLAY_PREFIX + """%'
"""
GET_PATH_HAS_SONGS = """
SELECT      1
FROM        song
WHERE       idPath = ?
LIMIT       1
"""
DELETE_PATH = """
DELETE FROM     path
WHERE           idPath = ?
"""

# artist (shared by name, SharedRows)

ALL_ARTIST = """
SELECT      idArtist, strArtist
FROM        artist
ORDER BY    idArtist
"""
ADD_ARTIST = """
INSERT INTO     artist(strArtist)
VALUES          (?)
"""
DELETE_ARTIST = """
DELETE FROM     artist
WHERE           idArtist = ?
"""
# the lowest row with exactly this name, by Kodi's idxArtist (strArtist is not unique)
GET_ARTIST_BY_NAME = """
SELECT      idArtist
FROM        artist
WHERE       strArtist = ?
ORDER BY    idArtist
LIMIT       1
"""
# Kodi's artist for a song or album without artists (Artist.h BLANKARTIST_NAME); its
# scanner links that row, and Kodi lists no song without an artist link. Found by name,
# row 1 first when it carries the name (BLANKARTIST_ID); never written
MISSING_TAG = "[Missing Tag]"
GET_MISSING_TAG = """
SELECT      idArtist
FROM        artist
WHERE       strArtist = ?
ORDER BY    idArtist = 1 DESC, idArtist
LIMIT       1
"""
GET_ARTIST_NAME = """
SELECT      strArtist
FROM        artist
WHERE       idArtist = ?
"""
# M2: an artist row with a mapping row is held
GET_ARTIST_MAPPED = """
SELECT      1
FROM        jb.item_map
WHERE       kodi_db = ?
AND         kodi_type = 'artist'
AND         kodi_id = ?
LIMIT       1
"""
# the artist rows a connection's artist items map to
GET_MAPPED_ARTISTS_OF = """
SELECT DISTINCT kodi_id
FROM        jb.item_map
WHERE       connection_id = ?
AND         kodi_db = ?
AND         kodi_type = 'artist'
ORDER BY    kodi_id
"""
# (connection_id, kodi_id) of every artist item's mapping row
GET_MAPPED_ARTISTS = """
SELECT DISTINCT connection_id, kodi_id
FROM        jb.item_map
WHERE       kodi_db = ?
AND         kodi_type = 'artist'
ORDER BY    connection_id, kodi_id
"""
# (mapping rows, connections) of an artist row: on the removal of an artist item, its own
# one is still there (R9)
GET_ARTIST_MAPPINGS = """
SELECT      count(*), count(DISTINCT connection_id)
FROM        jb.item_map
WHERE       kodi_db = ?
AND         kodi_type = 'artist'
AND         kodi_id = ?
"""
UPDATE_ARTIST = """
UPDATE      artist
SET         strSortName = ?, strBiography = ?, strGenres = ?, strMusicBrainzArtistID = ?,
            dateAdded = ?
WHERE       idArtist = ?
"""
# M4: Kodi's unique index idxArtist1
GET_ARTIST_MBID_TAKEN = """
SELECT      1
FROM        artist
WHERE       strMusicBrainzArtistID = ?
AND         idArtist IS NOT ?
LIMIT       1
"""

# genre (shared by name, SharedRows)

ALL_GENRE = """
SELECT      idGenre, strGenre
FROM        genre
ORDER BY    idGenre
"""
ADD_GENRE = """
INSERT INTO     genre(strGenre)
VALUES          (?)
"""
DELETE_GENRE = """
DELETE FROM     genre
WHERE           idGenre = ?
"""
GET_GENRE_NAME = """
SELECT      strGenre
FROM        genre
WHERE       idGenre = ?
"""

# album; a single (M3) is an album row too

ADD_ALBUM = """
INSERT INTO     album(strAlbum, strArtistDisp, strGenres, strReleaseDate, strReview,
                strReleaseType, strMusicBrainzAlbumID, strReleaseGroupMBID, fRating,
                dateAdded)
VALUES          (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
UPDATE_ALBUM = """
UPDATE      album
SET         strAlbum = ?, strArtistDisp = ?, strGenres = ?, strReleaseDate = ?,
            strReview = ?, strReleaseType = ?, strMusicBrainzAlbumID = ?,
            strReleaseGroupMBID = ?, fRating = ?, dateAdded = ?
WHERE       idAlbum = ?
"""
GET_ALBUM_NAME = """
SELECT      strAlbum
FROM        album
WHERE       idAlbum = ?
"""
# M4: Kodi's unique index idxAlbum_2
GET_ALBUM_MBID_TAKEN = """
SELECT      1
FROM        album
WHERE       strMusicBrainzAlbumID = ?
AND         idAlbum IS NOT ?
LIMIT       1
"""
# our album rows of this title (the second ? NULL, or the title: an empty title also finds
# a NULL one) marked with this "{connection_id}/{strAlbum}" that no mapping row holds. Kodi's
# idxAlbum finds the rows of the title, the mark and the mapping are read by key: no scan
# of all marks (CROSS JOIN keeps that order)
GET_UNMAPPED_ALBUMS = """
SELECT      album.idAlbum
FROM        album
CROSS JOIN  jb.shared_row AS mark
WHERE       (album.strAlbum = ? OR album.strAlbum IS ?)
AND         mark.kodi_db = ?
AND         mark.kodi_table = ?
AND         mark.row_id = album.idAlbum
AND         mark.name = ?
AND         NOT EXISTS (
    SELECT      1
    FROM        jb.item_map
    WHERE       kodi_db = ?
    AND         kodi_type = 'album'
    AND         kodi_id = album.idAlbum)
ORDER BY    album.idAlbum
"""
GET_ALBUM_HAS_SONGS = """
SELECT      1
FROM        song
WHERE       idAlbum = ?
LIMIT       1
"""
# (idSong, idPath, strPath) of every song on an album, a foreign one too
GET_ALBUM_SONGS = """
SELECT      song.idSong, song.idPath, path.strPath
FROM        song
LEFT JOIN   path ON path.idPath = song.idPath
WHERE       song.idAlbum = ?
ORDER BY    song.idSong
"""
# Kodi's tgrDeleteAlbum takes the album's songs, album_artist and art rows along
DELETE_ALBUM = """
DELETE FROM     album
WHERE           idAlbum = ?
"""
ADD_ALBUM_ARTIST = """
INSERT INTO     album_artist(idArtist, idAlbum, iOrder, strArtist)
VALUES          (?, ?, ?, ?)
"""
GET_ALBUM_ARTISTS = """
SELECT      idArtist
FROM        album_artist
WHERE       idAlbum = ?
"""
DELETE_ALBUM_ARTISTS = """
DELETE FROM     album_artist
WHERE           idAlbum = ?
"""

# song

ADD_SONG = """
INSERT INTO     song(idAlbum, idPath, strArtistDisp, strGenres, strTitle, iTrack, iDuration,
                strReleaseDate, strFileName, strMusicBrainzTrackID, iTimesPlayed, lastplayed,
                rating, comment, iBitRate, iSampleRate, iChannels, dateAdded)
VALUES          (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
UPDATE_SONG = """
UPDATE      song
SET         idAlbum = ?, idPath = ?, strArtistDisp = ?, strGenres = ?, strTitle = ?,
            iTrack = ?, iDuration = ?, strReleaseDate = ?, strFileName = ?,
            strMusicBrainzTrackID = ?, iTimesPlayed = ?, lastplayed = ?, rating = ?,
            comment = ?, iBitRate = ?, iSampleRate = ?, iChannels = ?, dateAdded = ?
WHERE       idSong = ?
"""
# (idAlbum, strFileName, strPath) of a song
GET_SONG = """
SELECT      song.idAlbum, song.strFileName, path.strPath
FROM        song
JOIN        path ON path.idPath = song.idPath
WHERE       song.idSong = ?
"""
# our song on our path: written before, but its mapping was lost
GET_SONG_BY_FILE = """
SELECT      idSong
FROM        song
WHERE       idPath = ?
AND         strFileName = ?
ORDER BY    idSong
LIMIT       1
"""
# (idAlbum, idPath, strPath) of a song
GET_SONG_PATH = """
SELECT      song.idAlbum, song.idPath, path.strPath
FROM        song
JOIN        path ON path.idPath = song.idPath
WHERE       song.idSong = ?
"""
# (idSong, idPath) of the songs on one exact path
GET_PATH_SONGS = """
SELECT      idSong, idPath
FROM        song
WHERE       idPath IN (
    SELECT      idPath
    FROM        path
    WHERE       strPath = ?)
ORDER BY    idSong
"""
UPDATE_SONG_PLAYED = """
UPDATE      song
SET         iTimesPlayed = ?, lastplayed = ?
WHERE       idSong = ?
"""
# Kodi's tgrDeleteSong takes the song's song_artist, song_genre and art rows along
DELETE_SONG = """
DELETE FROM     song
WHERE           idSong = ?
"""
# M4: Kodi's unique index idxSong7 (idAlbum, iTrack, strMusicBrainzTrackID); the id first,
# as for the artist and album
GET_SONG_MBID_TAKEN = """
SELECT      1
FROM        song
WHERE       strMusicBrainzTrackID = ?
AND         idAlbum = ?
AND         iTrack = ?
AND         idSong IS NOT ?
LIMIT       1
"""
ADD_SONG_ARTIST = """
INSERT INTO     song_artist(idArtist, idSong, idRole, iOrder, strArtist)
VALUES          (?, ?, ?, ?, ?)
"""
GET_SONG_ARTISTS = """
SELECT      idArtist
FROM        song_artist
WHERE       idSong = ?
"""
DELETE_SONG_ARTISTS = """
DELETE FROM     song_artist
WHERE           idSong = ?
"""
ADD_SONG_GENRE = """
INSERT INTO     song_genre(idGenre, idSong, iOrder)
VALUES          (?, ?, ?)
"""
GET_SONG_GENRES = """
SELECT      idGenre
FROM        song_genre
WHERE       idSong = ?
"""
DELETE_SONG_GENRES = """
DELETE FROM     song_genre
WHERE           idSong = ?
"""

# art

ADD_ART = """
INSERT INTO     art(media_id, media_type, type, url)
VALUES          (?, ?, ?, ?)
"""
DELETE_ART = """
DELETE FROM     art
WHERE           media_id = ?
AND             media_type = ?
"""
# the Jellyfin image URLs of a row's art (see video GET_ART_URLS)
GET_ART_URLS = """
SELECT      art_id, type, url
FROM        art
WHERE       media_id = ?
AND         media_type = ?
AND         url LIKE '%/Images/%'
"""
UPDATE_ART_URL = """
UPDATE      art
SET         url = ?
WHERE       art_id = ?
"""

# Jellybear's marks in the attached jellybear.db (schema jb), all under kodi_db = MUSIC_DB:
# artist and genre by name (SharedRows); album and single as "{connection_id}/{strAlbum}"

# a new row at a reused ID replaces a stale mark's name
MARK_SHARED = """
INSERT INTO     jb.shared_row(kodi_db, kodi_table, row_id, name)
VALUES          (?, ?, ?, ?)
ON CONFLICT(kodi_db, kodi_table, row_id) DO UPDATE SET name = excluded.name
"""
GET_SHARED_MARK = """
SELECT      name
FROM        jb.shared_row
WHERE       kodi_db = ?
AND         kodi_table = ?
AND         row_id = ?
"""
UNMARK_SHARED = """
DELETE FROM     jb.shared_row
WHERE           kodi_db = ?
AND             kodi_table = ?
AND             row_id = ?
"""
# (row_id, name, strAlbum) of the album and single marks (the two tables bound), with
# the album row at that id; the caller compares the name. A mark whose row is gone is not
# listed, nor a single (the single table bound again) that still has a song: it is never
# mapped and goes with its last song, so only one left without a song (a crash leftover)
# is listed. Nor an album with a song that is not on our play prefix (the last two
# parameters: its length and the prefix): removing it would keep it, it goes once that
# song is gone
GET_ALBUM_MARKS = """
SELECT      s.row_id, s.name, album.strAlbum
FROM        jb.shared_row s
JOIN        album ON album.idAlbum = s.row_id
WHERE       s.kodi_db = ?
AND         s.kodi_table IN (?, ?)
AND         (s.kodi_table <> ? OR NOT EXISTS (
    SELECT      1
    FROM        song
    WHERE       song.idAlbum = s.row_id))
AND         NOT EXISTS (
    SELECT      1
    FROM        song
    LEFT JOIN   path ON path.idPath = song.idPath
    WHERE       song.idAlbum = s.row_id
    AND         (path.strPath IS NULL OR substr(path.strPath, 1, ?) <> ?))
ORDER BY    s.row_id
"""
# the same for the marks whose name starts with ? (of length ?): "{connection_id}/"
GET_ALBUM_MARKS_OF = """
SELECT      s.row_id, s.name, album.strAlbum
FROM        jb.shared_row s
JOIN        album ON album.idAlbum = s.row_id
WHERE       s.kodi_db = ?
AND         s.kodi_table IN (?, ?)
AND         (s.kodi_table <> ? OR NOT EXISTS (
    SELECT      1
    FROM        song
    WHERE       song.idAlbum = s.row_id))
AND         substr(s.name, 1, ?) = ?
AND         NOT EXISTS (
    SELECT      1
    FROM        song
    LEFT JOIN   path ON path.idPath = song.idPath
    WHERE       song.idAlbum = s.row_id
    AND         (path.strPath IS NULL OR substr(path.strPath, 1, ?) <> ?))
ORDER BY    s.row_id
"""
# {LinkTable} and {IdColumn}: is a shared row still referenced by anyone
GET_SHARED_IN_USE = """
SELECT      1
FROM        {LinkTable}
WHERE       {IdColumn} = ?
LIMIT       1
"""

# drift repair: (item_id, kodi_id, ...) of a connection's mapped rows of one type that are
# still in Kodi, one statement per type instead of one per item; the caller checks each
# row as exists() does. CROSS JOIN reads the mapping first, then Kodi's rows by key.
GET_MAPPED_SONGS = """
SELECT      m.item_id, m.kodi_id, song.idAlbum, song.idPath, path.strPath, song.strFileName
FROM        jb.item_map AS m
CROSS JOIN  song
JOIN        path ON path.idPath = song.idPath
WHERE       m.connection_id = ?
AND         m.kodi_db = ?
AND         m.kodi_type = 'song'
AND         song.idSong = m.kodi_id
"""
# the album's title and its marks as an album and as a single (NULL without one)
GET_MAPPED_ALBUMS = """
SELECT      m.item_id, m.kodi_id, album.strAlbum, a.name, s.name
FROM        jb.item_map AS m
CROSS JOIN  album
LEFT JOIN   jb.shared_row AS a ON a.kodi_db = m.kodi_db AND a.kodi_table = 'album'
                              AND a.row_id = album.idAlbum
LEFT JOIN   jb.shared_row AS s ON s.kodi_db = m.kodi_db AND s.kodi_table = 'single'
                              AND s.row_id = album.idAlbum
WHERE       m.connection_id = ?
AND         m.kodi_db = ?
AND         m.kodi_type = 'album'
AND         album.idAlbum = m.kodi_id
"""
# mapped albums Kodi cannot open (GetAlbum fails): no album_artist row or no song;
# with their artist display and whether they have a song
GET_UNLINKED_ALBUMS = """
SELECT      m.item_id, m.kodi_id, album.strArtistDisp,
            EXISTS (SELECT 1 FROM song WHERE song.idAlbum = album.idAlbum)
FROM        jb.item_map AS m
CROSS JOIN  album
WHERE       m.connection_id = ?
AND         m.kodi_db = ?
AND         m.kodi_type = 'album'
AND         album.idAlbum = m.kodi_id
AND         (NOT EXISTS (SELECT 1 FROM album_artist WHERE album_artist.idAlbum = album.idAlbum)
             OR NOT EXISTS (SELECT 1 FROM song WHERE song.idAlbum = album.idAlbum))
"""
# mapped songs without a song_artist row (their album does not open either), with their
# artist display
GET_UNLINKED_SONGS = """
SELECT      m.item_id, m.kodi_id, song.strArtistDisp, 1
FROM        jb.item_map AS m
CROSS JOIN  song
WHERE       m.connection_id = ?
AND         m.kodi_db = ?
AND         m.kodi_type = 'song'
AND         song.idSong = m.kodi_id
AND         NOT EXISTS (SELECT 1 FROM song_artist WHERE song_artist.idSong = song.idSong)
"""
GET_MAPPED_ARTISTS_THERE = """
SELECT      m.item_id, m.kodi_id
FROM        jb.item_map AS m
CROSS JOIN  artist
WHERE       m.connection_id = ?
AND         m.kodi_db = ?
AND         m.kodi_type = 'artist'
AND         artist.idArtist = m.kodi_id
"""

MUSIC_MARKS = _Marks(MARK_SHARED, GET_SHARED_MARK, UNMARK_SHARED, GET_SHARED_IN_USE, (MUSIC_DB,))

MUSIC_TABLES: Dict[str, _Table] = {
    "artist": _Table(ALL_ARTIST, ADD_ARTIST, DELETE_ARTIST, GET_ARTIST_NAME,
                     (("album_artist", "idArtist"), ("song_artist", "idArtist")),
                     GET_ARTIST_BY_NAME, holds=(GET_ARTIST_MAPPED,)),
    "genre": _Table(ALL_GENRE, ADD_GENRE, DELETE_GENRE, GET_GENRE_NAME,
                    (("song_genre", "idGenre"),)),
}
