"""Builders for a jellyfin-kodi jellyfin.db and settings.xml."""
import os
import sqlite3

from jellybear.domain.jellyfin_kodi import JfkRow

_FULL = """CREATE TABLE jellyfin(
    jellyfin_id TEXT UNIQUE, media_folder TEXT, jellyfin_type TEXT, media_type TEXT,
    kodi_id INTEGER, kodi_fileid INTEGER, kodi_pathid INTEGER, parent_id INTEGER,
    checksum INTEGER, jellyfin_parent_id TEXT, sync_checksum TEXT)"""
_LEGACY = """CREATE TABLE jellyfin(
    jellyfin_id TEXT UNIQUE, media_folder TEXT, jellyfin_type TEXT, media_type TEXT,
    kodi_id INTEGER, kodi_fileid INTEGER, kodi_pathid INTEGER, parent_id INTEGER,
    checksum INTEGER)"""


def make_jellyfin_db(path, rows, *, legacy=False):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(_LEGACY if legacy else _FULL)
    conn.execute("CREATE TABLE view(view_id TEXT UNIQUE, view_name TEXT, media_type TEXT)")
    conn.execute("CREATE TABLE version(idVersion TEXT)")
    conn.commit()
    add_rows(conn, rows)
    conn.close()


def add_rows(conn, rows):
    for r in rows:
        conn.execute(
            "INSERT INTO jellyfin(jellyfin_id, media_type, kodi_id, kodi_fileid, kodi_pathid, "
            "parent_id) VALUES (?,?,?,?,?,?)",
            (r.jellyfin_id, r.media_type, r.kodi_id, r.file_id, r.path_id, r.parent_id))
    conn.commit()


def row(jid, media_type, kodi_id, file_id=None, path_id=None, parent_id=None):
    return JfkRow(jid, media_type, kodi_id, file_id, path_id, parent_id)


def write_settings(addon_data_dir, server="", username="", direct="0"):
    os.makedirs(addon_data_dir, exist_ok=True)
    with open(os.path.join(addon_data_dir, "settings.xml"), "w") as f:
        f.write('<settings version="2">\n'
                '    <setting id="username">%s</setting>\n'
                '    <setting id="server">%s</setting>\n'
                '    <setting id="useDirectPaths">%s</setting>\n'
                '</settings>\n' % (username, server, direct))


JFK = "plugin://plugin.video.jellyfin/"
MOVIE_LIB = "f137a2dd21bbc1b99aa5c0f6bf02a805"
SHOW_LIB = "a656b907eb3a73532e40e44b968d0225"
SERIES = "c285982ef5b2accd35fa86a92d3e71b0"
MV_LIB = "4d07c167562fcf2a80d493ed1145228f"
ONLY_ACTOR = "Jf Only Actor"
ONLY_GENRE = "Jf Genre"
ONLY_TAG = "Jf Tag"
SAGA = "Jf Saga"


def jid(n):
    return "%032x" % (0xf0000 + n)


def _named(cur, table, column, name):
    row = cur.execute("SELECT %s FROM %s WHERE name = ?" % (column, table), (name,)).fetchone()
    if row:
        return row[0]
    return cur.execute("INSERT INTO %s(name) VALUES (?)" % table, (name,)).lastrowid


def _path(cur, path, content=None, parent=None):
    return cur.execute("INSERT INTO path(strPath, strContent, idParentPath) VALUES (?, ?, ?)",
                       (path, content, parent)).lastrowid


def _file(cur, path_id, path, name, jf_id, dbid, direct):
    if direct:
        filename = name
    else:
        filename = "%s?filename=%s&id=%s&dbid=%d&mode=play" % (
            path, name.replace(" ", "+"), jf_id, dbid)
    file_id = cur.execute("INSERT INTO files(idPath, strFilename, playCount) VALUES (?, ?, 1)",
                          (path_id, filename)).lastrowid
    cur.execute("INSERT INTO bookmark(idFile, timeInSeconds, totalTimeInSeconds, type)"
                " VALUES (?, 60, 600, 1)", (file_id,))
    cur.execute("INSERT INTO streamdetails(idFile, iStreamType, strVideoCodec) VALUES (?, 0,"
                " 'hevc')", (file_id,))
    return file_id


def _details(cur, media_id, media_type, n):
    cur.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, ?, 'poster', ?)",
                (media_id, media_type, "http://jf/%s/%d.jpg" % (media_type, n)))
    cur.execute("INSERT INTO uniqueid(media_id, media_type, value, type) VALUES (?, ?, ?, 'tmdb')",
                (media_id, media_type, "jf-%d" % n))
    if media_type != "musicvideo":
        cur.execute("INSERT INTO rating(media_id, media_type, rating_type, rating, votes)"
                    " VALUES (?, ?, 'default', 7.0, 10)", (media_id, media_type))


def _link(cur, table, column, row_id, media_id, media_type):
    if table == "actor_link":
        cur.execute("INSERT INTO actor_link(actor_id, media_id, media_type, role, cast_order)"
                    " VALUES (?, ?, ?, 'Jf Role', 0)", (row_id, media_id, media_type))
    else:
        cur.execute("INSERT INTO %s(%s, media_id, media_type) VALUES (?, ?, ?)"
                    % (table, column), (row_id, media_id, media_type))


def populate_jellyfin_kodi_video(conn, direct=False):
    """What jellyfin-kodi leaves in MyVideos: two movies in a set, a show with two seasons
    and three episodes, a music video. ``direct``: real file system paths (useDirectPaths).

    Returns the matching jellyfin.db rows."""
    cur = conn.cursor()
    cur.execute("BEGIN")
    rows = []
    only_actor = _named(cur, "actor", "actor_id", ONLY_ACTOR)
    cur.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'actor', 'thumb',"
                " 'http://jf/actor.jpg')", (only_actor,))
    kdev_actor = _named(cur, "actor", "actor_id", "Kdev Actor")
    director = _named(cur, "actor", "actor_id", "Jf Director")
    drama = _named(cur, "genre", "genre_id", "Drama")
    only_genre = _named(cur, "genre", "genre_id", ONLY_GENRE)
    studio = _named(cur, "studio", "studio_id", "Jf Studio")
    country = _named(cur, "country", "country_id", "Jf Land")
    tag = _named(cur, "tag", "tag_id", ONLY_TAG)

    # movies in a set
    cur.execute("INSERT INTO sets(strSet) VALUES (?)", (SAGA,))
    set_id = cur.lastrowid
    cur.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'set', 'poster',"
                " 'http://jf/set.jpg')", (set_id,))
    rows.append(JfkRow(jid(1), "set", set_id, None, None, None))
    if direct:
        lib = _path(cur, "/nas/movies/", "movies")
    else:
        lib = _path(cur, JFK + MOVIE_LIB + "/", "movies")
    for n, title in ((2, "Jf One"), (3, "Jf Two")):
        if direct:
            folder = "/nas/movies/%s/" % title
            path_id = _path(cur, folder, None, lib)
        else:
            folder, path_id = JFK + MOVIE_LIB + "/", lib
        file_id = _file(cur, path_id, folder, title + ".mkv", jid(n), n, direct)
        movie_id = cur.execute("INSERT INTO movie(idFile, c00, idSet) VALUES (?, ?, ?)",
                               (file_id, title, set_id)).lastrowid
        _details(cur, movie_id, "movie", n)
        for table, column, row_id in (("actor_link", "actor_id", only_actor),
                                      ("actor_link", "actor_id", kdev_actor),
                                      ("director_link", "actor_id", director),
                                      ("writer_link", "actor_id", director),
                                      ("genre_link", "genre_id", drama),
                                      ("genre_link", "genre_id", only_genre),
                                      ("studio_link", "studio_id", studio),
                                      ("country_link", "country_id", country),
                                      ("tag_link", "tag_id", tag)):
            _link(cur, table, column, row_id, movie_id, "movie")
        rows.append(JfkRow(jid(n), "movie", movie_id, file_id, path_id, set_id))

    # a show: root, library and series paths
    if direct:
        root = _path(cur, "/nas/tv/", "tvshows")
        lib_path = root
        series_path = "/nas/tv/Kdev Show/"
    else:
        root = _path(cur, JFK, "tvshows")
        lib_path = _path(cur, JFK + SHOW_LIB + "/", None, root)
        series_path = JFK + SHOW_LIB + "/" + SERIES + "/"
    series_id = _path(cur, series_path, None, lib_path)
    show = cur.execute("INSERT INTO tvshow(c00) VALUES ('Jf Show')").lastrowid
    cur.execute("INSERT INTO tvshowlinkpath(idShow, idPath) VALUES (?, ?)", (show, series_id))
    _details(cur, show, "tvshow", 10)
    _link(cur, "genre_link", "genre_id", only_genre, show, "tvshow")
    _link(cur, "actor_link", "actor_id", only_actor, show, "tvshow")
    rows.append(JfkRow(SERIES, "tvshow", show, None, series_id, None))
    cur.execute("INSERT INTO seasons(idShow, season) VALUES (?, -1)", (show,))  # Kodi's "all"
    seasons = {}
    for n, number in ((11, 1), (12, 2)):
        season = cur.execute("INSERT INTO seasons(idShow, season) VALUES (?, ?)",
                             (show, number)).lastrowid
        cur.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'season',"
                    " 'poster', ?)", (season, "http://jf/season/%d.jpg" % n))
        seasons[number] = season
        rows.append(JfkRow(jid(n), "season", season, None, None, show))
    for n, number, ep in ((21, 1, 1), (22, 1, 2), (23, 2, 1)):
        name = "Kdev Show S%02dE%02d.mkv" % (number, ep)
        file_id = _file(cur, series_id, series_path, name, jid(n), n, direct)
        episode = cur.execute(
            "INSERT INTO episode(idFile, c00, c12, c13, idShow, idSeason) VALUES (?, ?, ?, ?,"
            " ?, ?)", (file_id, "Jf Episode %d" % n, str(number), str(ep), show,
                       seasons[number])).lastrowid
        _details(cur, episode, "episode", n)
        _link(cur, "actor_link", "actor_id", only_actor, episode, "episode")
        rows.append(JfkRow(jid(n), "episode", episode, file_id, series_id, seasons[number]))

    # a music video
    if direct:
        mv_path, mv_folder = _path(cur, "/nas/clips/", "musicvideos"), "/nas/clips/"
    else:
        mv_folder = JFK + MV_LIB + "/"
        mv_path = _path(cur, mv_folder, "musicvideos")
    file_id = _file(cur, mv_path, mv_folder, "Jf Clip.mkv", jid(30), 30, direct)
    clip = cur.execute("INSERT INTO musicvideo(idFile, c00) VALUES (?, 'Jf Clip')",
                       (file_id,)).lastrowid
    _details(cur, clip, "musicvideo", 30)
    _link(cur, "actor_link", "actor_id", only_actor, clip, "musicvideo")
    _link(cur, "genre_link", "genre_id", only_genre, clip, "musicvideo")
    rows.append(JfkRow(jid(30), "musicvideo", clip, file_id, mv_path, None))
    cur.execute("COMMIT")
    return rows


JF_SERVER = "http://jellyfin:8096"
SAINTS = "Chrome Saints"
DRIFT = "Neon Drift"  # foreign_music_rows' local artist: a local song links it too
SAINTS_ALBUM = "Jf Saints Album"
DRIFT_ALBUM = "Jf Drift Album"
MUSIC_GENRE = "Jf Music Genre"
SHARED_GENRE = "Synthwave"  # foreign_music_rows' local genre


def _music_named(cur, table, id_column, name_column, name):
    row = cur.execute("SELECT %s FROM %s WHERE %s = ?" % (id_column, table, name_column),
                      (name,)).fetchone()
    if row:
        return row[0]
    return cur.execute("INSERT INTO %s(%s) VALUES (?)" % (table, name_column),
                       (name,)).lastrowid


def populate_jellyfin_kodi_music(conn, direct=False):
    """What jellyfin-kodi leaves in MyMusic: artists Chrome Saints and Neon Drift (by name,
    an existing row is linked), one album each, two songs per album, each song on its own
    path. ``direct``: real file system paths (useDirectPaths).

    Returns the matching jellyfin.db rows."""
    cur = conn.cursor()
    cur.execute("BEGIN")
    rows = []
    own_genre = _music_named(cur, "genre", "idGenre", "strGenre", MUSIC_GENRE)
    shared_genre = _music_named(cur, "genre", "idGenre", "strGenre", SHARED_GENRE)
    n = 40
    for name, title in ((SAINTS, SAINTS_ALBUM), (DRIFT, DRIFT_ALBUM)):
        existing = cur.execute("SELECT idArtist FROM artist WHERE strArtist = ?",
                               (name,)).fetchone()
        if existing:
            artist_id = existing[0]
        else:
            artist_id = cur.execute("INSERT INTO artist(strArtist, strBiography) VALUES (?,"
                                    " 'From Jellyfin.')", (name,)).lastrowid
            cur.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'artist',"
                        " 'thumb', ?)", (artist_id, JF_SERVER + "/Items/%d/thumb" % n))
        rows.append(JfkRow(jid(n), "artist", artist_id, None, None, None))
        album_id = cur.execute("INSERT INTO album(strAlbum, strArtistDisp, strReleaseType)"
                               " VALUES (?, ?, 'album')", (title, name)).lastrowid
        cur.execute("INSERT INTO album_artist(idArtist, idAlbum, iOrder, strArtist)"
                    " VALUES (?, ?, 0, ?)", (artist_id, album_id, name))
        cur.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'album',"
                    " 'thumb', ?)", (album_id, JF_SERVER + "/Items/%d/thumb" % (n + 1)))
        rows.append(JfkRow(jid(n + 1), "album", album_id, None, None, artist_id))
        for track in (1, 2):
            song_jid = jid(n + 1 + track)
            if direct:
                path = "/nas/music/%s/" % title
                filename = "%02d.flac" % track
            else:
                path = "%s/Audio/%s/" % (JF_SERVER, song_jid)
                filename = "stream.flac?static=true"
            got = cur.execute("SELECT idPath FROM path WHERE strPath = ?", (path,)).fetchone()
            path_id = got[0] if got else cur.execute(
                "INSERT INTO path(strPath) VALUES (?)", (path,)).lastrowid
            song_id = cur.execute(
                "INSERT INTO song(idAlbum, idPath, strArtistDisp, strTitle, iTrack, iDuration,"
                " strFileName) VALUES (?, ?, ?, ?, ?, 180, ?)",
                (album_id, path_id, name, "%s %d" % (title, track), track,
                 filename)).lastrowid
            cur.execute("INSERT INTO song_artist(idArtist, idSong, idRole, iOrder, strArtist)"
                        " VALUES (?, ?, 1, 0, ?)", (artist_id, song_id, name))
            for order, genre in enumerate((own_genre, shared_genre)):
                cur.execute("INSERT INTO song_genre(idGenre, idSong, iOrder) VALUES (?, ?, ?)",
                            (genre, song_id, order))
            cur.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'song',"
                        " 'thumb', ?)", (song_id, JF_SERVER + "/Items/%s/thumb" % song_jid))
            rows.append(JfkRow(song_jid, "song", song_id, None, path_id, album_id))
        n += 10
    cur.execute("COMMIT")
    return rows
