"""Rows of other sources in a Kodi video DB, and a fingerprint that proves they stay put.

``fingerprint`` needs a connection with jellybear.db attached as ``jb`` (KodiVideoStore does that).
"""
import hashlib

FOREIGN_SET = "Kdev Collection"
PKC_FILE = "plugin://plugin.video.plexkodiconnect.movies/?id=1&mode=play"
JELLYFIN_FILE = "plugin://plugin.video.jellyfin/Movies/abc/?mode=play"
PKC_MUSICVIDEO_FILE = "plugin://plugin.video.plexkodiconnect.musicvideos/?id=7&mode=play"
FOREIGN_ARTIST = "Neon Drift"
FOREIGN_ARTIST_THUMB = "http://foreign/neon-drift.jpg"

# media_type of an item_map row for each Kodi table whose primary key is a media id
_MEDIA_KEYED = {"movie": ("idMovie", "movie"), "tvshow": ("idShow", "tvshow"),
                "episode": ("idEpisode", "episode"), "seasons": ("idSeason", "season"),
                "musicvideo": ("idMVideo", "musicvideo")}
# rows that belong to one media item (media_id, media_type)
_MEDIA_LINKS = ("genre_link", "studio_link", "country_link", "actor_link", "director_link",
                "writer_link", "tag_link", "art", "rating", "uniqueid")
# lookup tables whose rows Jellybear may own, by jb.shared_row
_SHARED = {"genre": ("genre_id", "genre"), "studio": ("studio_id", "studio"),
           "country": ("country_id", "country"), "actor": ("actor_id", "actor"),
           "tag": ("tag_id", "tag"), "sets": ("idSet", "sets")}
# rows that belong to one file
_FILE_LINKS = ("streamdetails", "bookmark", "stacktimes", "settings", "videoversion")

_OWN_MEDIA = ("EXISTS (SELECT 1 FROM jb.item_map m WHERE m.kodi_db = 'video'"
              " AND m.kodi_type = %s AND m.kodi_id = %s)")


def populate(conn, profile=None):
    """Insert what Kodi's scanner, PKC and jellyfin-kodi would have left in the DB."""
    cur = conn.cursor()
    cur.execute("BEGIN")
    movies = []
    for path, content, filename, title in (
            ("/media/movies/", "movies", "Local.mkv", "Local"),
            ("plugin://plugin.video.plexkodiconnect.movies/", "movies", PKC_FILE, "Plex Movie"),
            ("plugin://plugin.video.jellyfin/Movies/", "movies", JELLYFIN_FILE, "Jf Movie")):
        cur.execute("INSERT INTO path(strPath, strContent) VALUES (?, ?)", (path, content))
        path_id = cur.lastrowid
        cur.execute("INSERT INTO files(idPath, strFilename) VALUES (?, ?)", (path_id, filename))
        file_id = cur.lastrowid
        cur.execute("INSERT INTO movie(idFile, c00) VALUES (?, ?)", (file_id, title))
        movies.append(cur.lastrowid)
    local = movies[0]
    cur.execute("INSERT INTO sets(strSet, strOverview) VALUES (?, 'Kodi''s own')", (FOREIGN_SET,))
    set_id = cur.lastrowid
    cur.execute("UPDATE movie SET idSet = ? WHERE idMovie = ?", (set_id, movies[1]))
    cur.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'set', 'poster',"
                " 'http://foreign/set.jpg')", (set_id,))
    for table, column, name in (("actor", "actor_id", "Kdev Actor"), ("genre", "genre_id", "Drama"),
                                ("studio", "studio_id", "Kdev Studio")):
        cur.execute("INSERT INTO %s(name) VALUES (?)" % table, (name,))
        link = "actor_link" if table == "actor" else table + "_link"
        extra = ", role, cast_order" if table == "actor" else ""
        values = ", 'Lead', 0" if table == "actor" else ""
        cur.execute("INSERT INTO %s(%s, media_id, media_type%s) VALUES (?, ?, 'movie'%s)"
                    % (link, column, extra, values), (cur.lastrowid, local))
    cur.execute("INSERT INTO tag(name) VALUES ('Favorite movies')")
    cur.execute("INSERT INTO tag_link(tag_id, media_id, media_type) VALUES (?, ?, 'movie')",
                (cur.lastrowid, local))
    _populate_show(cur, movies[0])
    cur.execute("COMMIT")
    return movies


def populate_musicvideos(conn):
    """A music video of a scanned source and one of PKC; the local one's artist has art.

    Returns their KodiRefs (local, PKC)."""
    from jellybear.domain.model import KodiRef

    cur = conn.cursor()
    cur.execute("BEGIN")
    cur.execute("INSERT INTO actor(name) VALUES (?)", (FOREIGN_ARTIST,))
    artist = cur.lastrowid
    cur.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'actor', 'thumb', ?)",
                (artist, FOREIGN_ARTIST_THUMB))
    refs = []
    for path, filename, title in (
            ("/music videos/", "clip.mkv", "Local Clip"),
            ("plugin://plugin.video.plexkodiconnect.musicvideos/", PKC_MUSICVIDEO_FILE,
             "Plex Clip")):
        cur.execute("INSERT INTO path(strPath, strContent) VALUES (?, 'musicvideos')", (path,))
        path_id = cur.lastrowid
        cur.execute("INSERT INTO files(idPath, strFilename) VALUES (?, ?)", (path_id, filename))
        file_id = cur.lastrowid
        cur.execute("INSERT INTO musicvideo(idFile, c00, c10, c14) VALUES (?, ?, ?, ?)",
                    (file_id, title, FOREIGN_ARTIST, str(path_id)))
        mv_id = cur.lastrowid
        # Kodi links an artist without a role (CVideoDatabase::AddActorLinksToItem)
        cur.execute("INSERT INTO actor_link(actor_id, media_id, media_type) VALUES (?, ?,"
                    " 'musicvideo')", (artist, mv_id))
        cur.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'musicvideo',"
                    " 'thumb', ?)", (mv_id, "http://foreign/%d.jpg" % mv_id))
        cur.execute("INSERT INTO bookmark(idFile, timeInSeconds, totalTimeInSeconds, type)"
                    " VALUES (?, 30, 200, 1)", (file_id,))
        refs.append(KodiRef("musicvideo", mv_id, file_id, path_id))
    cur.execute("COMMIT")
    return refs


def _populate_show(cur, movie_id):
    """A show from Kodi's own scanner: season, episode, a link to a movie, shared-name actor."""
    cur.execute("INSERT INTO path(strPath) VALUES ('/media/tv/Local Show/')")
    path_id = cur.lastrowid
    cur.execute("INSERT INTO tvshow(c00) VALUES ('Local Show')")
    show_id = cur.lastrowid
    cur.execute("INSERT INTO tvshowlinkpath(idShow, idPath) VALUES (?, ?)", (show_id, path_id))
    cur.execute("INSERT INTO seasons(idShow, season) VALUES (?, 1)", (show_id,))
    season_id = cur.lastrowid
    cur.execute("INSERT INTO files(idPath, strFilename) VALUES (?, 'e1.mkv')", (path_id,))
    file_id = cur.lastrowid
    cur.execute("INSERT INTO episode(idFile, c00, c12, c13, idShow, idSeason)"
                " VALUES (?, 'Local Episode', '1', '1', ?, ?)", (file_id, show_id, season_id))
    episode_id = cur.lastrowid
    cur.execute("INSERT INTO movielinktvshow(idMovie, IDShow) VALUES (?, ?)", (movie_id, show_id))
    actor_id = cur.execute("SELECT actor_id FROM actor WHERE name = 'Kdev Actor'").fetchone()[0]
    for kind, media in (("tvshow", show_id), ("episode", episode_id)):
        cur.execute("INSERT INTO actor_link(actor_id, media_id, media_type, role, cast_order)"
                    " VALUES (?, ?, ?, 'Guest', 1)", (actor_id, media, kind))
    cur.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'season', 'poster',"
                " 'http://foreign/s1.jpg')", (season_id,))
    cur.execute("INSERT INTO streamdetails(idFile, iStreamType, strVideoCodec) VALUES (?, 0, 'h264')",
                (file_id,))


def _foreign_where(conn, table):
    """SQL condition that holds for the rows of ``table`` that Jellybear does not own."""
    if table in _MEDIA_KEYED:
        column, kind = _MEDIA_KEYED[table]
        return "NOT " + _OWN_MEDIA % ("'%s'" % kind, column)
    if table in _MEDIA_LINKS:
        # a set row we reuse by name is in item_map but not ours: only a mark makes it ours
        return ("NOT CASE WHEN media_type = 'set' THEN EXISTS (SELECT 1 FROM jb.shared_row s"
                " WHERE s.kodi_db = 'video' AND s.kodi_table = 'sets' AND s.row_id = media_id) ELSE "
                + _OWN_MEDIA % ("media_type", "media_id") + " END")
    if table in _SHARED:
        column, kind = _SHARED[table]
        return ("NOT EXISTS (SELECT 1 FROM jb.shared_row s WHERE s.kodi_db = 'video'"
                " AND s.kodi_table = '%s'"
                " AND s.row_id = %s)" % (kind, column))
    if table == "files" or table in _FILE_LINKS:
        return ("NOT EXISTS (SELECT 1 FROM jb.item_map m WHERE m.kodi_db = 'video'"
                " AND m.file_id = idFile)")
    if table == "path":
        return "strPath NOT LIKE 'plugin://plugin.video.jellybear/%'"
    if table == "tvshowlinkpath":
        return "NOT " + _OWN_MEDIA % ("'tvshow'", "idShow")
    if table == "movielinktvshow":
        return "NOT " + _OWN_MEDIA % ("'movie'", "idMovie")
    return "1"


def fingerprint(conn):
    """sha256 over every row of every table that Jellybear does not own."""
    digest = hashlib.sha256()
    tables = sorted(r[0] for r in conn.execute(
        "SELECT name FROM main.sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"))
    for table in tables:
        cols = [r[1] for r in conn.execute('PRAGMA main.table_info("%s")' % table)]
        order = ", ".join('"%s"' % c for c in cols)
        rows = conn.execute('SELECT %s FROM main."%s" WHERE %s ORDER BY %s'
                            % (order, table, _foreign_where(conn, table), order)).fetchall()
        digest.update(repr((table, rows)).encode("utf-8"))
    return digest.hexdigest()
