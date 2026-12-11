"""Bookmarks kept on the server, end to end in a kodi-dev worker (Kodi 21 and 22).

Run on one worker at a time (``KDEV_INSTANCE``), seeded with
``tools/kdev_seed.py --add tester:Movies``. The tests set bookmarks in Kodi's player, let
Jellybear back them up at the stop, take them out of Kodi's database the way a reset does
(bookmarks, files and path rows) and play again: the bookmarks are back before the player
opens. A second test plays an item whose bookmarks Kodi still keeps under an id Jellyfin
replaced (a re-created item): they move to the new id with Kodi's own thumbnail.
"""
import json
import os
import sqlite3

import pytest

from kdev_helpers import ours, play, position, read_db, seek, stop, wait_for

pytestmark = pytest.mark.kdev

TITLE = "Kdev Alpha"
PREFS = "/DisplayPreferences/jellybear-bookmarks?userId=%s&client=jellybear"
GONE = "0123456789abcdef0123456789abcdef"     # an id the server never had


def _item_id(movie: dict) -> str:
    return movie["file"].rstrip("/").rsplit("/", 1)[-1]


def _server(worker) -> dict:
    return worker.jf("GET", PREFS % worker.user_id).get("CustomPrefs") or {}


def _clear_server(worker) -> None:
    worker.jf("POST", PREFS % worker.user_id, {
        "Id": "jellybear-bookmarks", "Client": "jellybear", "CustomPrefs": {},
        "SortBy": "SortName", "SortOrder": "Ascending", "RememberIndexing": False,
        "RememberSorting": False, "ScrollDirection": "Horizontal", "ShowBackdrop": True,
        "ShowSidebar": False})


def _kodi_marks(worker, item_id: str) -> list:
    return read_db(worker.video_db,
                   "SELECT p.strPath, f.strFilename, b.timeInSeconds, b.thumbNailImage "
                   "FROM bookmark b JOIN files f ON f.idFile = b.idFile JOIN path p "
                   "ON p.idPath = f.idPath WHERE b.type = 0 AND lower(p.strPath) LIKE ? "
                   "ORDER BY b.timeInSeconds", ("%/videos/" + item_id.lower() + "/%",))


def _write_kodi(worker, sql_script: str, args_list=()) -> None:
    """A change to Kodi's video DB while Kodi runs, as another process would make it."""
    con = sqlite3.connect(worker.video_db, timeout=10)
    try:
        with con:
            if args_list:
                for sql, args in args_list:
                    con.execute(sql, args)
            else:
                con.executescript(sql_script)
    finally:
        con.close()


def _reset_kodi_rows(worker, item_id: str) -> None:
    """What Jellyfin for Kodi's "local database reset" does to the item's stream rows."""
    like = "%/videos/" + item_id.lower() + "/%"
    _write_kodi(worker, "", [
        ("DELETE FROM bookmark WHERE idFile IN (SELECT f.idFile FROM files f JOIN path p "
         "ON p.idPath = f.idPath WHERE lower(p.strPath) LIKE ?)", (like,)),
        ("DELETE FROM files WHERE idPath IN (SELECT idPath FROM path "
         "WHERE lower(strPath) LIKE ?)", (like,)),
        ("DELETE FROM path WHERE lower(strPath) LIKE ?", (like,))])


def _bookmarks_db(worker, sql: str, args: tuple = ()) -> list:
    con = sqlite3.connect(os.path.join(worker.addon_data, "bookmarks.db"), timeout=10)
    try:
        with con:
            return con.execute(sql, args).fetchall()
    finally:
        con.close()


def _bookmark_here(worker, kdev, seconds: int) -> None:
    seek(worker, seconds)
    # Kodi 21 lands on the keyframe before (150 -> 125 s); the test reads Kodi's seconds
    wait_for(lambda: abs(position(worker) - seconds) < 30, 15, "seek to %d" % seconds)
    kdev("action", "createbookmark")


@pytest.fixture
def movie(worker, stopped):
    movie = ours(worker, "movie")[TITLE]
    item_id = _item_id(movie)
    _clear_server(worker)
    _reset_kodi_rows(worker, item_id)
    _bookmarks_db(worker, "DELETE FROM base")
    _bookmarks_db(worker, "DELETE FROM item")
    _bookmarks_db(worker, "DELETE FROM thumb")
    _bookmarks_db(worker, "DELETE FROM doc")
    yield movie
    stop(worker)
    _reset_kodi_rows(worker, item_id)
    _reset_kodi_rows(worker, GONE)
    _clear_server(worker)


def test_bookmarks_survive_a_reset_kodi_database(worker, kdev, movie):
    item_id = _item_id(movie)
    play(worker, {"movieid": movie["movieid"]})
    _bookmark_here(worker, kdev, 60)
    _bookmark_here(worker, kdev, 150)
    local = wait_for(lambda: len(_kodi_marks(worker, item_id)) == 2 and
                     _kodi_marks(worker, item_id), 10, "two bookmarks in Kodi")
    seconds = sorted(int(r[2]) for r in local)
    assert local[0][1] == "stream"              # Kodi files them under the stream URL
    stop(worker)

    def on_server():
        ours_ = {k: v for k, v in _server(worker).items() if k.startswith("movie/")}
        return ours_ if ours_ else None
    prefs = wait_for(on_server, 20, "bookmarks on the server")
    (key, value), = prefs.items()
    # the document id goes through Jellyfin's DisplayPreferences unchanged
    doc_id = _server(worker).get("meta/jellybear/v1") or ""
    assert len(doc_id) == 32 and _bookmarks_db(worker, "SELECT doc_id FROM doc") == [(doc_id,)]
    assert value == ",".join(str(s) for s in seconds)
    assert _bookmarks_db(worker, "SELECT key FROM item WHERE item_id = ?", (item_id,)) == \
        [(key,)]

    _reset_kodi_rows(worker, item_id)
    assert _kodi_marks(worker, item_id) == []
    play(worker, {"movieid": movie["movieid"]})
    restored = _kodi_marks(worker, item_id)
    assert sorted(int(r[2]) for r in restored) == seconds
    assert all(r[1] == "stream" for r in restored)
    stop(worker)
    assert json.dumps(_server(worker).get(key)) == json.dumps(value)   # nothing deleted


def test_a_re_created_item_takes_over_its_old_bookmarks(worker, kdev, movie):
    item_id = _item_id(movie)
    play(worker, {"movieid": movie["movieid"]})
    stop(worker)                                # makes the item's key known
    key = wait_for(lambda: _bookmarks_db(worker, "SELECT key FROM item WHERE item_id = ?",
                                         (item_id,)), 20, "item key noted")[0][0]
    # Kodi still keeps a bookmark under the id the item had before Jellyfin re-created it
    thumb = "special://masterprofile/Thumbnails/Video/Bookmarks/0badc0de_77.jpg"
    thumb_file = os.path.join(os.path.dirname(worker.addon_data), "..", "Thumbnails", "Video",
                              "Bookmarks", "0badc0de_77.jpg")
    os.makedirs(os.path.dirname(thumb_file), exist_ok=True)
    with open(thumb_file, "wb") as f:
        f.write(b"\xff\xd8\xff\xd9")
    path = "http://jellyfin:8096/Videos/%s/" % GONE
    _write_kodi(worker, "", [
        ("INSERT INTO path(strPath) VALUES (?)", (path,)),
        ("INSERT INTO files(idPath, strFilename) SELECT idPath, 'stream' FROM path "
         "WHERE strPath = ?", (path,)),
        ("INSERT INTO bookmark(idFile, timeInSeconds, totalTimeInSeconds, thumbNailImage, "
         "player, playerState, type) SELECT f.idFile, 77, 300, ?, 'VideoPlayer', '', 0 "
         "FROM files f JOIN path p ON p.idPath = f.idPath WHERE p.strPath = ?",
         (thumb, path))])
    _bookmarks_db(worker, "INSERT INTO item(connection_id, item_id, key) "
                          "SELECT connection_id, ?, key FROM item WHERE item_id = ?",
                  (GONE, item_id))

    play(worker, {"movieid": movie["movieid"]})
    assert [(int(r[2]), r[3]) for r in _kodi_marks(worker, item_id)] == [(77, thumb)]
    assert _kodi_marks(worker, GONE) == []
    stop(worker)
    assert _server(worker).get(key) == "77"
    os.unlink(thumb_file)
