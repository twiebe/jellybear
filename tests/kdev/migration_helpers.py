"""Helpers for the jellyfin-kodi removal end to end: the worker's preparation, copies of its
Kodi DBs, the rows jellyfin-kodi owns, and which rows the removal may take.

jellyfin-kodi lives in the pool template: its movies, episodes, shows and songs are in the
template's Kodi DBs, its mapping in ``Database/jellyfin.db`` (Kodi's database folder,
R-M5). ``prepare`` seeds Jellybear on top of that (the seed copies the template's video and
music DBs over the worker's; the template's jellyfin.db goes with them), turns
jellyfin-kodi's "The Matrix" into a stale mapping row whose ids a local movie reuses, and
adds a PKC movie.
"""
import collections
import glob
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time

from kdev_helpers import (OURS, _booleans, _labels, jellybear_db, ours, read_db,
                          restart_kodi, seed_tool, wait_for)
from music_helpers import all_synced, copy_db, music_db, our_songs

JFK = "plugin://plugin.video.jellyfin/"
JFK_SONG_PATH = re.compile(r"^https?://.+/Audio/[0-9a-f]{32}/$")
MOVE_KEY = "jellyfin_kodi.move"
MOVE = "RunPlugin(%s?action=move)" % OURS
LIBRARIES = ("Movies", "Shows", "Music")

OUR_MOVIES = {"Kdev Alpha", "Kdev Beta", "The Matrix"}      # tester's Movies library
OUR_SHOWS = {"Breaking Bad", "Kdev Show"}
OUR_EPISODES = 6
STALE_TITLE = "The Matrix"          # jellyfin-kodi's row deleted, its ids reused
LOCAL_TITLE = "Kdev Local Movie"
LOCAL_PATH = "/media/movies/"
PKC_TITLE = "Kdev Plex Movie"
PKC_PATH = "plugin://plugin.video.plexkodiconnect.movies/"
PKC_FILE = PKC_PATH + "?id=1&mode=play"
LOCAL_SONG, LOCAL_ALBUM, LOCAL_ARTIST = "Kdev Local Song", "Kdev Local Album", "Kdev Local Artist"
LOCAL_MUSIC_PATH = "/media/music/Kdev Local Album/"
SHARED_MUSIC_GENRE = "Synthwave"    # on jellyfin-kodi's songs too
SHARED_GENRE = "Drama"              # on 1000 of jellyfin-kodi's movies, linked to ours too
MISSING_TAG = "[Missing Tag]"


# jellyfin-kodi's mapping and its rows in Kodi


def jellyfin_db(worker) -> str:
    return os.path.join(os.path.dirname(worker.video_db), "jellyfin.db")


def mapping(worker) -> dict:
    """jellyfin-kodi's mapping: {media_type: {kodi_id}}."""
    found = collections.defaultdict(set)
    for kind, kodi_id in read_db(jellyfin_db(worker),
                                 "SELECT media_type, kodi_id FROM jellyfin"):
        found[kind].add(kodi_id)
    return found


def orphans(worker) -> dict:
    """jellyfin-kodi's files rows that no media row and no mapping row names (a transcoded
    play's row): R-M1 leaves them, and the paths that hold them (R-M4)."""
    mapped = {f for (f,) in read_db(jellyfin_db(worker), "SELECT kodi_fileid FROM jellyfin"
                                                         " WHERE kodi_fileid IS NOT NULL")}
    rows = read_db(video_db(worker), "SELECT idFile, strFilename, strPath FROM files"
                   " JOIN path USING(idPath) WHERE strFilename LIKE ?"
                   " AND idFile NOT IN (SELECT idFile FROM movie UNION SELECT idFile FROM"
                   " episode UNION SELECT idFile FROM musicvideo)", (JFK + "%",))
    rows = [r for r in rows if r[0] not in mapped]
    return {"files": sorted((r[1],) for r in rows),
            "paths": sorted({(r[2],) for r in rows}), "song paths": []}


def video_db(worker) -> str:
    """The worker's MyVideos as the session found it (conftest: the newest one); the seed
    and Kodi 22's migration at the start keep that name."""
    return worker.video_db


def jfk_files(worker) -> int:
    return read_db(video_db(worker), "SELECT COUNT(*) FROM files WHERE strFilename LIKE ?",
                   (JFK + "%",))[0][0]


def counts(worker) -> dict:
    """What the report lists: jellyfin-kodi's, Jellybear's and all rows of each kind."""
    v, m = video_db(worker), music_db(worker)

    def one(db, sql, args=()):
        return read_db(db, sql, args)[0][0]
    out = {}
    for kind in ("movie", "episode"):
        sql = ("SELECT COUNT(*) FROM %s JOIN files USING(idFile) WHERE strFilename LIKE ?"
               % kind)
        out[kind] = {"jfk": one(v, sql, (JFK + "%",)), "jb": one(v, sql, (OURS + "%",)),
                     "all": one(v, "SELECT COUNT(*) FROM %s" % kind)}
    show = ("SELECT COUNT(DISTINCT idShow) FROM tvshowlinkpath JOIN path USING(idPath)"
            " WHERE strPath LIKE ?")
    out["tvshow"] = {"jfk": one(v, show, (JFK + "%",)), "jb": one(v, show, (OURS + "%",)),
                     "all": one(v, "SELECT COUNT(*) FROM tvshow")}
    songs = read_db(m, "SELECT strPath FROM song JOIN path USING(idPath)")
    out["song"] = {"jfk": sum(1 for (p,) in songs if JFK_SONG_PATH.match(p)),
                   "jb": len(our_songs(worker)), "all": len(songs)}
    out["video paths jfk"] = one(v, "SELECT COUNT(*) FROM path WHERE strPath LIKE ?",
                                 (JFK + "%",))
    return out


def jfk_left(worker) -> dict:
    """jellyfin-kodi's files and paths left in both DBs."""
    v, m = video_db(worker), music_db(worker)
    return {
        "files": sorted(read_db(v, "SELECT strFilename FROM files WHERE strFilename LIKE ?",
                                (JFK + "%",))),
        "paths": sorted(read_db(v, "SELECT strPath FROM path WHERE strPath LIKE ?",
                                (JFK + "%",))),
        "song paths": [p for (p,) in read_db(m, "SELECT strPath FROM path")
                       if JFK_SONG_PATH.match(p)],
    }


class FirstChunkHold:
    """Holds Kodi's video DB write lock as soon as the removal's first chunk has committed
    (fewer than ``full`` of jellyfin-kodi's files left), so the run cannot go on: a chunk
    takes ~0.2 s, a Kodi stop seen after the drop would come too late. Watches from a
    thread, started before the run is."""

    def __init__(self, worker, full: int) -> None:
        self._con = sqlite3.connect(video_db(worker), timeout=30, isolation_level=None,
                                    check_same_thread=False)
        self._full = full
        self._held, self._stop = threading.Event(), threading.Event()
        self._error = None
        self._thread = threading.Thread(target=self._watch, daemon=True)

    def __enter__(self) -> "FirstChunkHold":
        self._thread.start()
        return self

    def _watch(self) -> None:
        try:
            while not self._stop.is_set():
                left = self._con.execute("SELECT COUNT(*) FROM files WHERE strFilename"
                                         " LIKE ?", (JFK + "%",)).fetchone()[0]
                if left < self._full:
                    self._con.execute("BEGIN IMMEDIATE")
                    self._held.set()
                    return
                time.sleep(0.01)
        except Exception as error:      # noqa: BLE001 - told by wait()
            self._error = error

    def wait(self, timeout: float = 120) -> None:
        assert self._held.wait(timeout), "first chunk not seen: %r" % (self._error,)

    def release(self) -> None:
        if self._held.is_set():
            self._con.execute("ROLLBACK")
            self._held.clear()

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._thread.join(5)
        self.release()
        self._con.close()


def move_key(worker):
    rows = jellybear_db(worker, "SELECT value FROM meta WHERE key=?", (MOVE_KEY,))
    return rows[0][0] if rows else None


# preparation


def add_foreign_rows(db: str) -> None:
    """In the template copy, Kodi stopped: jellyfin-kodi's "The Matrix" goes as a user's
    "Remove from library" would (Kodi's triggers clean its links), and a local movie takes
    its ids as Kodi's next scan would (no AUTOINCREMENT: the highest id comes back); its
    mapping row is then stale. A PKC movie with a bookmark. Both link the genre jellyfin-kodi's
    movies use."""
    con = sqlite3.connect(db)
    try:
        cur = con.cursor()
        cur.execute("BEGIN")
        movie_id, file_id = cur.execute(
            "SELECT idMovie, idFile FROM movie JOIN files USING(idFile)"
            " WHERE c00=? AND strFilename LIKE ?", (STALE_TITLE, JFK + "%")).fetchone()
        assert movie_id == cur.execute("SELECT MAX(idMovie) FROM movie").fetchone()[0]
        cur.execute("DELETE FROM movie WHERE idMovie=?", (movie_id,))
        cur.execute("DELETE FROM files WHERE idFile=?", (file_id,))
        genre = cur.execute("SELECT genre_id FROM genre WHERE name=?",
                            (SHARED_GENRE,)).fetchone()[0]
        for path, filename, title, ids in (
                (LOCAL_PATH, "Kdev Local Movie (2020).mkv", LOCAL_TITLE, (file_id, movie_id)),
                (PKC_PATH, PKC_FILE, PKC_TITLE, (None, None))):
            cur.execute("INSERT INTO path(strPath, strContent) VALUES (?, 'movies')", (path,))
            path_id = cur.lastrowid
            cur.execute("INSERT INTO files(idFile, idPath, strFilename) VALUES (?, ?, ?)",
                        (ids[0], path_id, filename))
            new_file = cur.lastrowid
            cur.execute("INSERT INTO movie(idMovie, idFile, c00, c22, c23)"
                        " VALUES (?, ?, ?, ?, ?)", (ids[1], new_file, title,
                                                    path + filename, path_id))
            cur.execute("INSERT INTO genre_link(genre_id, media_id, media_type)"
                        " VALUES (?, ?, 'movie')", (genre, cur.lastrowid))
            cur.execute("INSERT INTO bookmark(idFile, timeInSeconds, totalTimeInSeconds,"
                        " type) VALUES (?, 42, 600, 1)", (new_file,))
        cur.execute("COMMIT")
    finally:
        con.close()


def add_foreign_song(db: str) -> None:
    """A local song as Kodi's music scan would add it, in the template copy, Kodi stopped:
    its own path, album and artist, and the genre jellyfin-kodi's songs use."""
    con = sqlite3.connect(db)
    try:
        cur = con.cursor()
        cur.execute("BEGIN")
        cur.execute("INSERT INTO path(strPath) VALUES (?)", (LOCAL_MUSIC_PATH,))
        path_id = cur.lastrowid
        cur.execute("INSERT INTO artist(strArtist) VALUES (?)", (LOCAL_ARTIST,))
        artist = cur.lastrowid
        cur.execute("INSERT INTO album(strAlbum, strArtistDisp, strReleaseType)"
                    " VALUES (?, ?, 'album')", (LOCAL_ALBUM, LOCAL_ARTIST))
        album = cur.lastrowid
        cur.execute("INSERT INTO album_artist(idArtist, idAlbum, iOrder, strArtist)"
                    " VALUES (?, ?, 0, ?)", (artist, album, LOCAL_ARTIST))
        cur.execute("INSERT INTO song(idAlbum, idPath, strArtistDisp, strTitle, iTrack,"
                    " strFileName, iTimesPlayed) VALUES (?, ?, ?, ?, 1, '01.mp3', 3)",
                    (album, path_id, LOCAL_ARTIST, LOCAL_SONG))
        song = cur.lastrowid
        cur.execute("INSERT INTO song_artist(idArtist, idSong, idRole, iOrder, strArtist)"
                    " VALUES (?, ?, 1, 0, ?)", (artist, song, LOCAL_ARTIST))
        genre = cur.execute("SELECT idGenre FROM genre WHERE strGenre=?",
                            (SHARED_MUSIC_GENRE,)).fetchone()[0]
        cur.execute("INSERT INTO song_genre(idGenre, idSong, iOrder) VALUES (?, ?, 0)",
                    (genre, song))
        cur.execute("COMMIT")
    finally:
        con.close()


def _jfk_settings(worker) -> str:
    return os.path.join(os.path.dirname(worker.addon_data), "plugin.video.jellyfin",
                        "settings.xml")


def jellyfin_kodi_setting(worker, key: str, line: str) -> str:
    """Replace one of jellyfin-kodi's setting lines; its old line. Only while Kodi is
    stopped (Kodi writes the file when it quits)."""
    path = _jfk_settings(worker)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    found = re.findall(r'<setting id="%s"[^>]*>[^<]*</setting>' % key, text)
    assert len(found) == 1, key
    with open(path, "w", encoding="utf-8") as f:
        f.write(text.replace(found[0], line))
    return found[0]


CONNECT_MSG_OFF = '<setting id="connectMsg">false</setting>'
CONNECT_MSG_ON = '<setting id="connectMsg" default="true">true</setting>'


def synced(worker) -> bool:
    """Jellybear's first sync of tester's Movies, Shows and Music is in Kodi."""
    return (set(ours(worker, "movie")) == OUR_MOVIES
            and set(ours(worker, "tvshow")) == OUR_SHOWS
            and _our_episodes(worker) == OUR_EPISODES and all_synced(worker))


def _our_episodes(worker) -> int:
    """ours() keys by title, and two of tester's episodes are called "Pilot"."""
    answer = worker.rpc("VideoLibrary.GetEpisodes", {"properties": ["file"]})
    return sum(1 for e in answer.get("episodes", []) if e["file"].startswith(OURS))


def fresh_jellyfin_db(worker) -> None:
    """The template's jellyfin.db over the worker's, Kodi stopped: the mapping that belongs
    to the template's Kodi rows the seed copied. The worker's own has drifted (jellyfin-kodi
    wrote Kdev Alpha and Beta again into a video DB a later seed reset)."""
    target = jellyfin_db(worker)
    for extra in ("-wal", "-shm"):
        if os.path.exists(target + extra):
            os.unlink(target + extra)
    copy_db(os.path.join(os.path.dirname(worker.template_db), "jellyfin.db"), target)


def prepare(worker, kdev) -> None:
    """Jellybear seeded over the template (jellyfin-kodi's rows and mapping), the foreign
    rows added, jellyfin-kodi's connect toast off (``restore_settings`` puts it back), Kodi
    up and Jellybear's first sync done."""
    def edit():
        seed_tool().seed(worker.name, [("tester", LIBRARIES)], replace=True)
        fresh_jellyfin_db(worker)
        # the seed left the template's MyVideos131 only; Kodi 22 migrates it at its start
        found = sorted(glob.glob(os.path.join(os.path.dirname(worker.video_db),
                                              "MyVideos*.db")))
        assert len(found) == 1, found
        add_foreign_rows(found[0])
        found = glob.glob(os.path.join(os.path.dirname(worker.video_db), "MyMusic*.db"))
        assert len(found) == 1, found
        add_foreign_song(found[0])
        # its "connected" toast would pass for Jellybear's resumed-run notice
        jellyfin_kodi_setting(worker, "connectMsg", CONNECT_MSG_OFF)
    restart_kodi(worker, kdev, edit)
    wait_for(lambda: synced(worker), 300, "Jellybear's first sync", interval=2)


def enable_jellyfin_kodi(worker) -> None:
    """jellyfin-kodi enabled in Kodi's add-on DB; only while Kodi is stopped."""
    folder = os.path.dirname(worker.video_db)
    db = max(glob.glob(os.path.join(folder, "Addons*.db")),
             key=lambda p: int(os.path.basename(p)[len("Addons"):-len(".db")]))
    con = sqlite3.connect(db)
    try:
        con.execute("UPDATE installed SET enabled=1 WHERE addonID='plugin.video.jellyfin'")
        con.commit()
    finally:
        con.close()


# copies of the DBs


def restore_settings(worker, kdev) -> None:
    restart_kodi(worker, kdev,
                 lambda: jellyfin_kodi_setting(worker, "connectMsg", CONNECT_MSG_ON))


def _db_files(worker) -> dict:
    return {"video": video_db(worker), "music": music_db(worker),
            "jellybear": os.path.join(worker.addon_data, "jellybear.db")}


def snapshot(worker, folder: str) -> None:
    """Consistent copies of the Kodi DBs and jellybear.db (Kodi may run)."""
    os.makedirs(folder, exist_ok=True)
    for name, path in _db_files(worker).items():
        copy_db(path, os.path.join(folder, name + ".db"))


def restore(worker, kdev, folder: str, while_stopped=None) -> None:
    """Put the copies back with Kodi stopped, then start it again. ``while_stopped()``
    runs after the copy, Kodi still down."""
    def edit():
        for name, path in _db_files(worker).items():
            for extra in ("-wal", "-shm"):
                if os.path.exists(path + extra):
                    os.unlink(path + extra)
            shutil.copyfile(os.path.join(folder, name + ".db"), path)
        if while_stopped is not None:
            while_stopped()
    restart_kodi(worker, kdev, edit)


# the DBs as rows, and what the removal may take


def dump(db: str) -> dict:
    """{table: (columns, Counter of rows)} of every table."""
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        copy_db(db, tmp)
        con = sqlite3.connect(tmp)
        try:
            tables = [r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
                " AND name NOT LIKE 'sqlite_%'")]
            out = {}
            for table in tables:
                cols = [r[1] for r in con.execute('PRAGMA table_info("%s")' % table)]
                rows = con.execute('SELECT * FROM "%s"' % table).fetchall()
                out[table] = (cols, collections.Counter(rows))
            return out
        finally:
            con.close()
    finally:
        os.unlink(tmp)


def changes(before: dict, after: dict) -> dict:
    """{table: (rows gone, rows new)} as lists of {column: value}."""
    out = {}
    for table in sorted(set(before) | set(after)):
        cols, old = before.get(table, (after[table][0], collections.Counter()))
        new = after.get(table, (cols, collections.Counter()))[1]
        gone = [dict(zip(cols, r)) for r in (old - new).elements()]
        added = [dict(zip(cols, r)) for r in (new - old).elements()]
        if gone or added:
            out[table] = (gone, added)
    return out


def _rows(dumped: dict, table: str):
    cols, rows = dumped.get(table, ([], collections.Counter()))
    return [dict(zip(cols, r)) for r in rows]


_VIDEO_MEDIA = {"movie": "idMovie", "episode": "idEpisode", "musicvideo": "idMVideo",
                "tvshow": "idShow", "seasons": "idSeason"}
_VIDEO_TYPE = {"seasons": "season"}
_VIDEO_LOOKUP = {"actor": ("actor_id", ("actor_link", "director_link", "writer_link")),
                 "genre": ("genre_id", ("genre_link",)), "studio": ("studio_id", ("studio_link",)),
                 "country": ("country_id", ("country_link",)), "tag": ("tag_id", ("tag_link",)),
                 "sets": ("idSet", ("movie",))}


def _ours(jb: str, db: str):
    items = {(t, i) for t, i in read_db(jb, "SELECT kodi_type, kodi_id FROM item_map"
                                            " WHERE kodi_db=?", (db,))}
    files = {f for (f,) in read_db(jb, "SELECT file_id FROM item_map WHERE kodi_db=?"
                                       " AND file_id IS NOT NULL", (db,))}
    shared = {(t, i) for t, i in read_db(jb, "SELECT kodi_table, row_id FROM shared_row"
                                             " WHERE kodi_db=?", (db,))}
    return items, files, shared


def video_may_go(before: dict, after: dict, jfk: dict, jb: str):
    """``f(table, row) -> bool``: the row is jellyfin-kodi's (R-M1..R-M4 on the DB before
    the run), so the removal may take it."""
    items, our_files, shared = _ours(jb, "video")
    files = {r["idFile"]: r["strFilename"] for r in _rows(before, "files")}
    paths = {r["idPath"]: r["strPath"] for r in _rows(before, "path")}
    their_files = {f for f, name in files.items()
                   if name.startswith(JFK) and f not in our_files}
    media = set()
    for table in ("movie", "episode", "musicvideo"):
        kind, key = _VIDEO_TYPE.get(table, table), _VIDEO_MEDIA[table]
        media |= {(kind, r[key]) for r in _rows(before, table)
                  if r[key] in jfk.get(kind, ()) and r["idFile"] in their_files
                  and (kind, r[key]) not in items}
    shows = {r["idShow"] for r in _rows(before, "tvshowlinkpath")
             if paths.get(r["idPath"], "").startswith(JFK)}
    media |= {("tvshow", s) for s in shows
              if s in jfk.get("tvshow", ()) and ("tvshow", s) not in items}
    # Kodi's delete_tvshow trigger takes all of a show's seasons, also its "all seasons"
    # row (season -1) that no mapping lists
    media |= {("season", r["idSeason"]) for r in _rows(before, "seasons")
              if ("tvshow", r["idShow"]) in media and ("season", r["idSeason"]) not in items}
    linked, theirs = {}, {}
    for table, (key, links) in _VIDEO_LOOKUP.items():
        linked[table] = {r[key] for link in links for r in _rows(after, link)
                         if r.get(key) is not None}
        # only a lookup row one of their media rows linked before the run may go
        theirs[table] = {r[key] for link in links for r in _rows(before, link)
                         if r.get(key) is not None and _linker(link, r) in media}

    def may_go(table: str, row: dict) -> bool:
        if table in _VIDEO_MEDIA:
            return (_VIDEO_TYPE.get(table, table), row[_VIDEO_MEDIA[table]]) in media
        if table == "files":
            return row["idFile"] in their_files
        if table == "path":
            return row["strPath"].startswith(JFK)
        if table in _VIDEO_LOOKUP:
            key = _VIDEO_LOOKUP[table][0]
            return ((table, row[key]) not in shared and row[key] not in linked[table]
                    and row[key] in theirs[table])
        if table == "tvshowlinkpath":
            return ("tvshow", row["idShow"]) in media
        if table == "movielinktvshow":
            return ("movie", row["idMovie"]) in media or ("tvshow", row["idShow"]) in media
        if "media_id" in row and "media_type" in row:
            return (row["media_type"], row["media_id"]) in media
        if "idMedia" in row and "media_type" in row:            # videoversion
            return (row["media_type"], row["idMedia"]) in media
        if "idFile" in row:
            return row["idFile"] in their_files
        return False
    return may_go


def _linker(link: str, row: dict):
    """The media item a link row (or a movie's set column) belongs to."""
    if link == "movie":
        return ("movie", row["idMovie"])
    return (row["media_type"], row["media_id"])


_MUSIC_LINKS = {"song_artist": "idSong", "song_genre": "idSong", "album_artist": "idAlbum",
                "discography": "idArtist", "album_source": "idAlbum"}


def music_may_go(before: dict, after: dict, jfk: dict, jb: str):
    items, _, shared = _ours(jb, "music")
    paths = {r["idPath"]: r["strPath"] for r in _rows(before, "path")}
    gone = {("song", r["idSong"]) for r in _rows(before, "song")
            if r["idSong"] in jfk.get("song", ()) and ("song", r["idSong"]) not in items
            and JFK_SONG_PATH.match(paths.get(r["idPath"], ""))}
    songs = [r for r in _rows(before, "song") if ("song", r["idSong"]) in gone]
    their_albums = {r["idAlbum"] for r in songs}
    their_artists = ({r["idArtist"] for r in _rows(before, "song_artist")
                      if ("song", r["idSong"]) in gone}
                     | {r["idArtist"] for r in _rows(before, "album_artist")
                        if r["idAlbum"] in their_albums})
    their_genres = {r["idGenre"] for r in _rows(before, "song_genre")
                    if ("song", r["idSong"]) in gone}
    left_songs = _rows(after, "song")
    album_linked = {r["idAlbum"] for r in left_songs}
    artist_linked = ({r["idArtist"] for r in _rows(after, "song_artist")}
                     | {r["idArtist"] for r in _rows(after, "album_artist")})
    genre_linked = {r["idGenre"] for r in _rows(after, "song_genre")}
    for r in _rows(before, "album"):
        if (r["idAlbum"] not in album_linked and r["idAlbum"] in their_albums
                and ("album", r["idAlbum"]) not in shared
                and ("album", r["idAlbum"]) not in items):
            gone.add(("album", r["idAlbum"]))
    for r in _rows(before, "artist"):
        if (r["idArtist"] not in artist_linked and r["idArtist"] in their_artists
                and r["strArtist"] != MISSING_TAG
                and ("artist", r["idArtist"]) not in shared
                and ("artist", r["idArtist"]) not in items):
            gone.add(("artist", r["idArtist"]))
    for r in _rows(before, "genre"):
        if (r["idGenre"] not in genre_linked and r["idGenre"] in their_genres
                and ("genre", r["idGenre"]) not in shared):
            gone.add(("genre", r["idGenre"]))
    ids = {"song": "idSong", "album": "idAlbum", "artist": "idArtist", "genre": "idGenre"}

    def may_go(table: str, row: dict) -> bool:
        if table in ids:
            return (table, row[ids[table]]) in gone
        if table == "path":
            return bool(JFK_SONG_PATH.match(row["strPath"]))
        if table in _MUSIC_LINKS:
            key = _MUSIC_LINKS[table]
            return (key[2:].lower(), row[key]) in gone
        if "media_id" in row and "media_type" in row:
            return (row["media_type"], row["media_id"]) in gone
        return False
    return may_go


# Kodi's own bookkeeping of a removal: the triggers of tgrDeleteSongArtist/AlbumArtist
KODI_WRITES = {"removed_link"}


def kodi_own(table: str, row: dict) -> bool:
    """A row Kodi wrote by itself meanwhile: the compress count of its version row, the
    thumb it extracts for a local file listed (CVideoThumbLoader)."""
    return table == "version" or (table == "art" and row["url"].startswith("image://video@"))


def kodi_own_gone(table: str, row: dict) -> bool:
    """A row Kodi itself replaced: only its version row (the thumbs are new rows only)."""
    return table == "version"


def unexpected(before: dict, after: dict, may_go) -> dict:
    """{table: (rows gone that were not jellyfin-kodi's, rows new)}: empty when every other
    row is as before, Kodi's own writes aside."""
    out = {}
    for table, (gone, added) in changes(before, after).items():
        bad = [r for r in gone if not may_go(table, r) and not kodi_own_gone(table, r)]
        new = [] if table in KODI_WRITES else [r for r in added if not kodi_own(table, r)]
        if bad or new:
            out[table] = (bad[:5], new[:5], len(bad), len(new))
    return out


def same_state(a: dict, b: dict) -> dict:
    """{table: (rows only in a, rows only in b)} of two dumps, the rows Kodi writes by
    itself (``kodi_own``) left out of both: empty when they hold the same rows."""
    out = {}
    for table, (gone, added) in changes(a, b).items():
        gone = [r for r in gone if not kodi_own(table, r)]
        added = [r for r in added if not kodi_own(table, r)]
        if gone or added:
            out[table] = (gone[:5], added[:5], len(gone), len(added))
    return out


def jfk_mapping_rows(worker) -> list:
    """jellyfin-kodi's mapping rows; equal before and after: it wrote nothing meanwhile."""
    return read_db(jellyfin_db(worker), "SELECT * FROM jellyfin ORDER BY jellyfin_id")


def done_at(log_text: str):
    """The Kodi log time of the last "jellyfin-kodi move done" line (Jellybear writes it
    right before its notification), or None."""
    found = re.findall(r"^(\S+ \S+) .*jellyfin-kodi move done", log_text, re.M)
    return found[-1] if found else None


def never_active(worker, window: str, seconds: float = 3) -> bool:
    """``window`` does not open within ``seconds`` (polled)."""
    active = "Window.IsActive(%s)" % window
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if _booleans(worker, active)[active]:
            return False
        time.sleep(0.2)
    return True


# the GUI


def dialog_text(worker, window: str, timeout: float = 120) -> str:
    """The text of the open ``okdialog``/``yesnodialog`` (Kodi's control 9)."""
    active = "Window.IsActive(%s)" % window
    wait_for(lambda: _booleans(worker, active)[active], timeout, window, interval=0.5)
    return _labels(worker, "Control.GetLabel(9)")["Control.GetLabel(9)"]


def toast_seen(worker, timeout: float = 15) -> bool:
    """A notification toast shows within ``timeout``. Its text cannot be read: Kodi's
    Control.GetLabel looks at the focused window, and a toast takes no focus."""
    active = "Window.IsVisible(notification)"
    try:
        return wait_for(lambda: _booleans(worker, active)[active], timeout, "notification",
                        interval=0.2)
    except AssertionError:
        return False
