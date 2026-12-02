"""Rows of other sources in a Kodi music DB, and a hash that proves they stay put.

``populate`` adds what a local music source and Jellyfin for Kodi leave behind (the kdev
template has the latter), plus a video-DB mark at the id of the foreign genre: the music
writer must never read it. ``foreign_hash`` needs a connection with jellybear.db attached
as ``jb`` (KodiMusicStore does that).
"""
import hashlib

LOCAL_PATH = "/media/music/Neon Drift/Afterglow Avenue/"
LOCAL_ALBUM = "Afterglow Avenue"
LOCAL_ARTIST = "Neon Drift"
LOCAL_GENRE = "Synthwave"
LOCAL_MBID = "8f3c5e2a-6c1d-4f3e-9a4b-1d2e3f4a5b6c"
JF_PATH = "http://jellyfin:8096/Audio/5b2f9c0a1e4d4c3b8a7f6e5d4c3b2a19/"
JF_ALBUM = "Jf Album"
JF_ARTIST = "Jf Artist"

_OURS = "plugin://plugin.video.jellybear/%"
_OUR_SONG = ("EXISTS (SELECT 1 FROM song s JOIN path p ON p.idPath = s.idPath"
             " WHERE s.idSong = %s AND p.strPath LIKE '" + _OURS.replace("%", "%%") + "')")
_MARKED = ("EXISTS (SELECT 1 FROM jb.shared_row m WHERE m.kodi_db = 'music'"
           " AND m.kodi_table IN (%s) AND m.row_id = %s)")
_OUR_ALBUM = _MARKED % ("'album', 'single'", "%s")
_OUR_ARTIST = _MARKED % ("'artist'", "%s")


def _song(cur, album_id, path_id, title, track, filename, artist_id, artist, genre_id):
    cur.execute("INSERT INTO song(idAlbum, idPath, strArtistDisp, strGenres, strTitle, iTrack,"
                " iDuration, strFileName, iTimesPlayed, comment) VALUES (?, ?, ?, ?, ?, ?, 200,"
                " ?, 3, 'their own')", (album_id, path_id, artist, LOCAL_GENRE, title, track,
                                        filename))
    song_id = cur.lastrowid
    cur.execute("INSERT INTO song_artist(idArtist, idSong, idRole, iOrder, strArtist)"
                " VALUES (?, ?, 1, 0, ?)", (artist_id, song_id, artist))
    cur.execute("INSERT INTO song_genre(idGenre, idSong, iOrder) VALUES (?, ?, 0)",
                (genre_id, song_id))
    return song_id


def _album(cur, title, artist_id, artist, image):
    cur.execute("INSERT INTO album(strAlbum, strArtistDisp, strGenres, strReview,"
                " strReleaseType) VALUES (?, ?, ?, 'their review', 'album')",
                (title, artist, LOCAL_GENRE))
    album_id = cur.lastrowid
    cur.execute("INSERT INTO album_artist(idArtist, idAlbum, iOrder, strArtist)"
                " VALUES (?, ?, 0, ?)", (artist_id, album_id, artist))
    cur.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'album', 'thumb',"
                " ?)", (album_id, image))
    return album_id


def populate(conn):
    """Insert a local source's album and a Jellyfin-for-Kodi song; returns their ids."""
    cur = conn.cursor()
    cur.execute("BEGIN")
    cur.execute("INSERT INTO artist(strArtist, strBiography, strMusicBrainzArtistID)"
                " VALUES (?, 'Their biography.', ?)", (LOCAL_ARTIST, LOCAL_MBID))
    artist_id = cur.lastrowid
    cur.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'artist', 'thumb',"
                " 'http://jf:8096/Items/x/Images/Primary/0?tag=t&maxWidth=400')", (artist_id,))
    cur.execute("INSERT INTO genre(strGenre) VALUES (?)", (LOCAL_GENRE,))
    genre_id = cur.lastrowid
    cur.execute("INSERT INTO path(strPath) VALUES (?)", (LOCAL_PATH,))
    local_path = cur.lastrowid
    cur.execute("INSERT INTO source(strName, strMultipath) VALUES ('Music', ?)", (LOCAL_PATH,))
    source_id = cur.lastrowid
    cur.execute("INSERT INTO source_path(idSource, idPath, strPath) VALUES (?, ?, ?)",
                (source_id, local_path, LOCAL_PATH))
    local_album = _album(cur, LOCAL_ALBUM, artist_id, LOCAL_ARTIST,
                         "http://jf:8096/Items/y/Images/Primary/0?tag=t&maxWidth=400")
    cur.execute("INSERT INTO album_source(idSource, idAlbum) VALUES (?, ?)",
                (source_id, local_album))
    songs = [_song(cur, local_album, local_path, title, track, "%02d.flac" % track, artist_id,
                   LOCAL_ARTIST, genre_id)
             for track, title in ((1, "Midnight Run"), (2, "Chrome Sunset"))]
    # Jellyfin for Kodi: its own artist, album and http path (kdev template)
    cur.execute("INSERT INTO artist(strArtist, strBiography) VALUES (?, 'From Jellyfin.')",
                (JF_ARTIST,))
    jf_artist = cur.lastrowid
    cur.execute("INSERT INTO path(strPath) VALUES (?)", (JF_PATH,))
    jf_path = cur.lastrowid
    jf_album = _album(cur, JF_ALBUM, jf_artist, JF_ARTIST, "http://jellyfin:8096/Items/z/Images/"
                      "Primary/0?tag=t")
    songs.append(_song(cur, jf_album, jf_path, "Jf Song", 1, "stream.flac", jf_artist,
                       JF_ARTIST, genre_id))
    # a mark of the video DB at the id of the foreign music genre: it holds nothing here
    cur.execute("INSERT INTO jb.shared_row(kodi_db, kodi_table, row_id, name)"
                " VALUES ('video', 'genre', ?, ?)", (genre_id, LOCAL_GENRE))
    cur.execute("COMMIT")
    return {"artist": artist_id, "genre": genre_id, "album": local_album, "jf_album": jf_album,
            "jf_artist": jf_artist, "songs": songs, "path": local_path, "jf_path": jf_path}


def _foreign_where(table):
    """SQL condition that holds for the rows of ``table`` that Jellybear does not own."""
    if table == "song":
        return "NOT " + _OUR_SONG % "song.idSong"
    if table in ("song_artist", "song_genre"):
        return "NOT " + _OUR_SONG % ("%s.idSong" % table)
    if table == "album":
        return "NOT " + _OUR_ALBUM % "idAlbum"
    if table in ("album_artist", "album_source"):
        return "NOT " + _OUR_ALBUM % ("%s.idAlbum" % table)
    if table == "artist":
        return "NOT " + _OUR_ARTIST % "idArtist"
    if table == "genre":
        return ("NOT EXISTS (SELECT 1 FROM jb.shared_row m WHERE m.kodi_db = 'music'"
                " AND m.kodi_table = 'genre' AND m.row_id = idGenre)")
    if table == "path":
        return "strPath NOT LIKE '%s'" % _OURS
    if table == "art":
        return ("NOT CASE media_type WHEN 'album' THEN " + _OUR_ALBUM % "media_id"
                + " WHEN 'artist' THEN " + _OUR_ARTIST % "media_id"
                + " WHEN 'song' THEN " + _OUR_SONG % "media_id" + " ELSE 0 END")
    return "1"


# Kodi's own bookkeeping that its triggers write for our rows too: removed_link logs every
# deleted artist link (tgrDeleteSongArtist, tgrDeleteAlbumArtist), and tgrInsertGenre stamps
# versiontagscan.genresupdated for any new genre
_SKIPPED_TABLES = ("removed_link",)
_SKIPPED_COLUMNS = {"versiontagscan": ("genresupdated",)}


def foreign_hash(conn):
    """sha256 over every row Jellybear does not own, with its links, and the video marks."""
    return _hash(conn, _foreign_where, "video")


def fingerprint(conn):
    """sha256 over every row, Jellybear's too, and every mark (Kodi's bookkeeping left out)."""
    return _hash(conn, lambda table: "1", None)


def _hash(conn, where, marks_of):
    digest = hashlib.sha256()
    tables = sorted(r[0] for r in conn.execute(
        "SELECT name FROM main.sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"))
    for table in tables:
        if table in _SKIPPED_TABLES:
            continue
        cols = [r[1] for r in conn.execute('PRAGMA main.table_info("%s")' % table)
                if r[1] not in _SKIPPED_COLUMNS.get(table, ())]
        order = ", ".join('"%s"' % c for c in cols)
        rows = conn.execute('SELECT %s FROM main."%s" WHERE %s ORDER BY %s'
                            % (order, table, where(table), order)).fetchall()
        digest.update(repr((table, rows)).encode("utf-8"))
    marks = conn.execute("SELECT kodi_db, kodi_table, row_id, name FROM jb.shared_row"
                         " WHERE kodi_db = coalesce(?, kodi_db) ORDER BY 1, 2, 3",
                         (marks_of,)).fetchall()
    digest.update(repr(("marks", marks)).encode("utf-8"))
    return digest.hexdigest()
