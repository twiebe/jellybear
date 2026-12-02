"""Helpers for the music end-to-end tests: the worker's music DB, the hash of the rows
Jellybear does not own in it, our songs and albums, the music player, Kodi's notifications.
"""
import glob
import hashlib
import importlib.util
import json
import os
import sqlite3
import tempfile
import time
from contextlib import contextmanager

from kdev_helpers import OURS, PROFILE, _labels, read_db, wait_for

LIBRARY = "Music"                   # seed.json
SONGS, ALBUMS = 30, 7               # the kdev Music library
ARTISTS = {"The Low Orbit", "Kaito Mori", "Chrome Saints", "Neon Drift"}


def _newest(pattern: str, prefix: str) -> str:
    found = sorted(glob.glob(pattern),
                   key=lambda p: int(os.path.basename(p)[len(prefix):-len(".db")]))
    assert found, pattern
    return found[-1]


def music_db(worker) -> str:
    """The newest ``MyMusic*.db`` of the worker: Kodi 22 keeps the template's 83 next to
    the 84 it migrated."""
    return _newest(os.path.join(os.path.dirname(worker.video_db), "MyMusic*.db"), "MyMusic")


def template_music_db(worker) -> str:
    """The pool template's music DB, which the seed copied over the worker's."""
    return _newest(os.path.join(os.path.dirname(worker.template_db), "MyMusic*.db"),
                   "MyMusic")


def _coexistence_rows():
    """tests/adapters/foreign_music_rows.py: one definition of the rows that are ours."""
    path = os.path.join(os.path.dirname(__file__), "..", "adapters", "foreign_music_rows.py")
    spec = importlib.util.spec_from_file_location("foreign_music_rows", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def copy_db(path: str, dest: str) -> None:
    """A consistent copy of a DB Kodi may hold (WAL included)."""
    src, dst = sqlite3.connect("file:%s?mode=ro" % path, uri=True), sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


# Kodi's own bookkeeping the unit hash leaves out too (removed_link), and what Kodi 22's
# migration of the template's 83 to 84 at its start changes: the schema version, the scan
# flags (versiontagscan 83/0 becomes 83/73) and its built-in "Music add-ons" source
_SKIPPED_TABLES = ("removed_link", "versiontagscan")
_SKIPPED_COLUMNS = {"version": ("idVersion",)}
_KODI_ROWS = {"source": "strMultipath NOT LIKE 'addons://%'"}


def foreign_music_tables(db: str, jb: str = None) -> dict:
    """{table: rows} of every row in the music DB ``db`` that Jellybear does not own, with
    their links: not under our prefix, not marked ours in ``jb`` (jellybear.db; None: no
    mark, as before the first sync)."""
    where = _coexistence_rows()._foreign_where
    tmp = tempfile.mkdtemp()
    try:
        music, marks = os.path.join(tmp, "music.db"), os.path.join(tmp, "jb.db")
        copy_db(db, music)
        if jb is None:
            con = sqlite3.connect(marks)
            con.execute("CREATE TABLE shared_row(kodi_db TEXT NOT NULL, kodi_table TEXT NOT"
                        " NULL, row_id INTEGER NOT NULL, name TEXT NOT NULL)")
            con.commit()
            con.close()
        else:
            copy_db(jb, marks)
        con = sqlite3.connect(music)
        try:
            con.execute("ATTACH DATABASE ? AS jb", (marks,))
            tables = sorted(r[0] for r in con.execute(
                "SELECT name FROM main.sqlite_master WHERE type = 'table'"
                " AND name NOT LIKE 'sqlite_%'"))
            found = {}
            for table in tables:
                if table in _SKIPPED_TABLES:
                    continue
                cols = [r[1] for r in con.execute('PRAGMA main.table_info("%s")' % table)
                        if r[1] not in _SKIPPED_COLUMNS.get(table, ())]
                order = ", ".join('"%s"' % c for c in cols)
                cond = where(table)
                if table in _KODI_ROWS:
                    cond = "(%s) AND %s" % (cond, _KODI_ROWS[table])
                found[table] = con.execute('SELECT %s FROM main."%s" WHERE %s ORDER BY %s' % (
                    order, table, cond, order)).fetchall()
            return found
        finally:
            con.close()
    finally:
        for name in os.listdir(tmp):
            os.unlink(os.path.join(tmp, name))
        os.rmdir(tmp)


def _digest(tables: dict) -> str:
    digest = hashlib.sha256()
    for table in sorted(tables):
        digest.update(repr((table, tables[table])).encode("utf-8"))
    return digest.hexdigest()


def foreign_music_hash(worker) -> str:
    """sha256 over the worker's music rows Jellybear does not own, with their links."""
    return _digest(foreign_music_tables(music_db(worker),
                                        os.path.join(worker.addon_data, "jellybear.db")))


def template_music_hash(worker) -> str:
    """The same over the pool template's music DB: the worker's before its first sync."""
    return _digest(foreign_music_tables(template_music_db(worker)))


def table_diff(before: dict, after: dict) -> dict:
    """{table: (rows only before, rows only after)} of the tables that differ."""
    return {t: (sorted(set(before.get(t, [])) - set(after.get(t, [])), key=repr),
                sorted(set(after.get(t, [])) - set(before.get(t, [])), key=repr))
            for t in sorted(set(before) | set(after)) if before.get(t) != after.get(t)}


# our rows through Kodi


def our_songs(worker) -> dict:
    """Jellybear's songs by Jellyfin item id (the file name of our play URL)."""
    answer = worker.rpc("AudioLibrary.GetSongs", {"properties": [
        "file", "title", "albumid", "playcount", "track", "artist"]})
    return {s["file"].rsplit("/", 1)[1]: s for s in answer.get("songs", [])
            if s["file"].startswith(OURS)}


def song_details(worker, songid: int, *props: str) -> dict:
    return worker.rpc("AudioLibrary.GetSongDetails", {
        "songid": songid, "properties": list(props)})["songdetails"]


def album_title(worker, albumid: int) -> str:
    return worker.rpc("AudioLibrary.GetAlbumDetails", {
        "albumid": albumid, "properties": ["title"]})["albumdetails"]["title"]


def mapped(worker, kodi_type: str) -> dict:
    """Jellybear's mapping of one music kind: {item id: Kodi id}."""
    return dict(read_db(os.path.join(worker.addon_data, "jellybear.db"),
                        "SELECT item_id, kodi_id FROM item_map WHERE kodi_db='music'"
                        " AND kodi_type=?", (kodi_type,)))


def server_items(worker, kind: str) -> dict:
    """The Music library's items of one Jellyfin type: {item id: item}."""
    answer = worker.jf("GET", "/Items?ParentId=%s&Recursive=true&IncludeItemTypes=%s"
                       "&Fields=ParentId" % (worker.seed["libraries"][LIBRARY], kind))
    return {i["Id"]: i for i in answer["Items"]}


def all_synced(worker) -> bool:
    return len(our_songs(worker)) == SONGS and len(mapped(worker, "album")) == ALBUMS


# the music player and window


def audio_player(worker):
    return next((p["playerid"] for p in worker.rpc("Player.GetActivePlayers")
                 if p["type"] == "audio"), None)


def audio_position(worker) -> float:
    pid = audio_player(worker)
    if pid is None:
        return 0.0
    t = worker.rpc("Player.GetProperties", {"playerid": pid, "properties": ["time"]})["time"]
    return t["hours"] * 3600 + t["minutes"] * 60 + t["seconds"] + t["milliseconds"] / 1000.0


def play_from_album(worker, kdev, albumid: int, songid: int) -> None:
    """What a user does: the album in the Music window, the song focused, select."""
    path = "musicdb://albums/%d/" % albumid
    kdev("builtin", 'ActivateWindow(Music,"%s",return)' % path)
    # Kodi shows it as musicdb://albums/<id>/-2/?albumid=<id> (-2: every artist)
    wait_for(lambda: _labels(worker, "Container.FolderPath")["Container.FolderPath"]
             .startswith(path), 15, "folder %s" % path, interval=0.5)

    def focused() -> bool:
        info = _labels(worker, "ListItem.DBID", "ListItem.DBTYPE")
        if info["ListItem.DBTYPE"] == "song" and info["ListItem.DBID"] == str(songid):
            return True
        kdev("action", "down")
        return False
    wait_for(focused, 20, "song %d focused" % songid, interval=0.5)
    worker.rpc("Input.Select")


# Kodi's notifications: Kodi's log does not show them


@contextmanager
def notifications(worker, kdev):
    """A script in Kodi that writes every notification it sees; yields ``read() -> list``
    of (sender, method, data)."""
    out = os.path.join(worker.addon_data, "jb_listen.log")
    stop = os.path.join(worker.addon_data, "jb_listen.stop")
    script = os.path.join(worker.addon_data, "jb_listen.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write(
            "import json, os, xbmc, xbmcvfs\n"
            "out = xbmcvfs.translatePath('%(p)sjb_listen.log')\n"
            "stop = xbmcvfs.translatePath('%(p)sjb_listen.stop')\n"
            "class M(xbmc.Monitor):\n"
            "    def onNotification(self, sender, method, data):\n"
            "        with open(out, 'a') as f:\n"
            "            f.write(json.dumps([sender, method, data]) + '\\n')\n"
            "m = M()\n"
            "open(out, 'a').close()\n"
            "while not os.path.exists(stop) and not m.waitForAbort(0.2):\n"
            "    pass\n" % {"p": PROFILE})
    for path in (out, stop):
        if os.path.exists(path):
            os.unlink(path)

    def read() -> list:
        if not os.path.exists(out):
            return []
        with open(out, encoding="utf-8") as f:
            return [tuple(json.loads(line)) for line in f if line.strip()]
    try:
        kdev("builtin", "RunScript(%sjb_listen.py)" % PROFILE)
        wait_for(lambda: os.path.exists(out), 15, "listener script")
        yield read
    finally:
        open(stop, "w").close()
        time.sleep(1)       # the script looks every 0.2 s
        for path in (out, script, stop):
            if os.path.exists(path):
                os.unlink(path)


# a song without an album: one file of the worker's own media, at the library's top


LOOSE = "Kdev Loose"
LOOSE_ARTIST = "Neon Drift"


def media_dir(worker) -> str:
    """The worker's Music library on the host (instances/<worker>/data/media/music)."""
    return os.path.normpath(os.path.join(os.path.dirname(worker.log), "..", "..", "media",
                                         "music"))


def _id3_frame(frame: str, text: str) -> bytes:
    body = b"\x00" + text.encode("latin-1")     # ISO-8859-1
    return frame.encode("ascii") + len(body).to_bytes(4, "big") + b"\x00\x00" + body


def album_less_mp3(source: str, dest: str, title: str, artist: str = "") -> None:
    """A copy of the mp3 ``source`` whose only tags are ``title`` and ``artist`` (ID3v2.3;
    no artist tag for an empty one): no album."""
    with open(source, "rb") as f:
        data = f.read()
    if data[:3] == b"ID3":
        size = 0
        for byte in data[6:10]:         # syncsafe: 7 bits per byte
            size = size << 7 | (byte & 0x7F)
        data = data[10 + size + (10 if data[5] & 0x10 else 0):]
    if data[-128:-125] == b"TAG":
        data = data[:-128]
    frames = _id3_frame("TIT2", title) + (_id3_frame("TPE1", artist) if artist else b"")
    size = bytes((len(frames) >> shift) & 0x7F for shift in (21, 14, 7, 0))
    with open(dest, "wb") as f:
        f.write(b"ID3\x03\x00\x00" + size + frames + data)


def refresh_library(worker, check, what: str, timeout: float = 120):
    """Jellyfin scans the Music library again (a file added or removed) until ``check()``
    holds; its result. A scan asked for while one runs can be dropped: ask again."""
    end = time.monotonic() + timeout
    while True:
        worker.jf("POST", "/Items/%s/Refresh?Recursive=true"
                  % worker.seed["libraries"][LIBRARY])
        try:
            return wait_for(check, min(20, max(1, end - time.monotonic())), what, interval=2)
        except AssertionError:
            if time.monotonic() > end:
                raise


def loose_items(worker) -> dict:
    """The album-less songs as tester sees them (what Jellybear lists)."""
    answer = worker.jf("GET", "/Items?userId=%s&ParentId=%s&Recursive=true"
                       "&IncludeItemTypes=Audio&isMissing=false" % (
                           worker.user_id, worker.seed["libraries"][LIBRARY]))
    return {i["Id"]: i for i in answer["Items"] if i["Name"] == LOOSE}
