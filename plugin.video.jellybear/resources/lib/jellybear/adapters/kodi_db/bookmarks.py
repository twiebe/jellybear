"""Kodi's user bookmarks (``bookmark.type = 0``) of the streams of one server (prototype).

Kodi keys them by the files row of the stream URL it played (see domain/bookmarks.py);
these path and files rows are Kodi's, not ours: a rebuild leaves them alone.
"""
from __future__ import annotations

import sqlite3
from typing import Dict, List, NamedTuple, Sequence

from jellybear.domain import bookmarks as B

USER = 0  # CBookmark::STANDARD; 1 is the resume point, 2 an episode bookmark


class Mark(NamedTuple):
    seconds: float
    total: float
    thumb: str
    file: str  # path + file name of the row, to tell direct play from transcode


def read(conn: sqlite3.Connection, server_url: str) -> Dict[str, List[Mark]]:
    """The user bookmarks of every stream of ``server_url``, by item id."""
    rows = conn.execute(
        "SELECT p.strPath, f.strFilename, b.timeInSeconds, b.totalTimeInSeconds, "
        "b.thumbNailImage FROM bookmark b JOIN files f ON f.idFile = b.idFile "
        "JOIN path p ON p.idPath = f.idPath WHERE b.type = ? AND p.strPath LIKE ? "
        "ORDER BY b.timeInSeconds", (USER, server_url.rstrip("/") + "/%"))
    found: Dict[str, List[Mark]] = {}
    for path, name, seconds, total, thumb in rows:
        item = B.item_of_stream_dir(server_url, path)
        if item:
            found.setdefault(item, []).append(Mark(seconds, total or 0.0, thumb or "",
                                                   path + name))
    return found


def _file_id(conn: sqlite3.Connection, path: str, name: str) -> int:
    """The files row Kodi's ``AddFile`` would use for the stream, made if missing."""
    row = conn.execute("SELECT idPath FROM path WHERE strPath = ?", (path,)).fetchone()
    path_id = row[0] if row else conn.execute(
        "INSERT INTO path(strPath) VALUES (?)", (path,)).lastrowid
    row = conn.execute("SELECT idFile FROM files WHERE idPath = ? AND strFilename = ?",
                       (path_id, name)).fetchone()
    if row:
        return row[0]
    return conn.execute("INSERT INTO files(idPath, strFilename) VALUES (?, ?)",
                        (path_id, name)).lastrowid


def stream_key(server_url: str, item_id: str, name: str = "stream",
               protocol_options: str = "") -> tuple:
    """Path and file name Kodi files a direct play of ``item_id`` under (``Videos`` as our
    play URL spells it; a ``|verifypeer=false`` of an unchecked certificate goes on the
    path)."""
    path = "%s/Videos/%s/" % (server_url.rstrip("/"), item_id)
    return (path + ("|" + protocol_options if protocol_options else "")), name


def replace(conn: sqlite3.Connection, path: str, name: str, marks: Sequence[Mark]) -> None:
    """The user bookmarks of one stream become ``marks``; resume point untouched."""
    with conn:
        file_id = _file_id(conn, path, name)
        conn.execute("DELETE FROM bookmark WHERE idFile = ? AND type = ?", (file_id, USER))
        conn.executemany(
            "INSERT INTO bookmark(idFile, timeInSeconds, totalTimeInSeconds, "
            "thumbNailImage, player, playerState, type) VALUES (?, ?, ?, ?, ?, '', ?)",
            [(file_id, float(m.seconds), float(m.total), m.thumb, "VideoPlayer", USER)
             for m in marks])


def wipe(conn: sqlite3.Connection, server_url: str, item_id: str) -> int:
    """Remove the user bookmarks of every stream of one item; returns how many."""
    base = server_url.rstrip("/") + "/%"
    with conn:
        ids = [r[0] for r in conn.execute(
            "SELECT f.idFile, p.strPath FROM files f JOIN path p ON p.idPath = f.idPath "
            "WHERE p.strPath LIKE ?", (base,)) if B.item_of_stream_dir(server_url, r[1])
            == item_id.lower()]
        count = 0
        for file_id in ids:
            count += conn.execute("DELETE FROM bookmark WHERE idFile = ? AND type = ?",
                                  (file_id, USER)).rowcount
    return count
