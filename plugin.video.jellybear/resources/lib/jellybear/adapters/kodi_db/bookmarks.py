"""Kodi's user bookmarks (``bookmark.type = 0``) of the streams of one server.

Kodi keys them by the files row of the stream URL it played (domain/bookmarks.py). These
path and files rows are Kodi's, not ours: a rebuild leaves them alone, and Jellybear only
ever touches their bookmarks of type 0. The tables are the same in MyVideos131 (Kodi 21)
and the Kodi 22 family.

Each call opens its own short connection: bookmarks are written from the IPC thread (before
Kodi plays) and from the service loop (after a stop), never inside the library writer's
transaction, and the rows are none of the writer's.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set

from jellybear.domain import bookmarks as B
from jellybear.domain.bookmarks import Mark

USER = 0  # CBookmark::STANDARD; 1 is the resume point, 2 an episode bookmark
PLAYER = "VideoPlayer"
TIMEOUT = 2.0


class KodiBookmarks:
    def __init__(self, db_path: str, timeout: float = TIMEOUT,
                 now: Callable[[], datetime] = datetime.now) -> None:
        self._path = db_path
        self._timeout = timeout
        self._now = now

    def _open(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=self._timeout, isolation_level=None)

    def read(self, server_url: str,
             item_ids: Optional[Iterable[str]] = None) -> Dict[str, List[Mark]]:
        """The user bookmarks of every stream of ``server_url`` (or of ``item_ids``), by
        item id, oldest position first."""
        wanted = {i.lower() for i in item_ids} if item_ids is not None else None
        conn = self._open()
        try:
            rows = conn.execute(
                "SELECT p.strPath, f.strFilename, b.timeInSeconds, b.totalTimeInSeconds, "
                "b.thumbNailImage FROM bookmark b JOIN files f ON f.idFile = b.idFile "
                "JOIN path p ON p.idPath = f.idPath WHERE b.type = ? AND p.strPath LIKE ? "
                "ORDER BY b.timeInSeconds", (USER, _like(server_url))).fetchall()
        finally:
            conn.close()
        found: Dict[str, List[Mark]] = {}
        for path, name, seconds, total, thumb in rows:
            item = B.item_of_stream_dir(server_url, path)
            if item and (wanted is None or item in wanted):
                found.setdefault(item, []).append(
                    Mark(seconds, total or 0.0, thumb or "", path, name))
        return found

    def known(self, server_url: str, item_ids: Iterable[str]) -> Set[str]:
        """The items of ``item_ids`` Kodi has a stream row for. Kodi keeps the row when the
        user deletes the last bookmark; a reset of its database (Jellyfin for Kodi's "local
        database reset", a new database) takes it."""
        wanted = {i.lower() for i in item_ids}
        conn = self._open()
        try:
            paths = [r[0] for r in conn.execute(
                "SELECT p.strPath FROM files f JOIN path p ON p.idPath = f.idPath "
                "WHERE p.strPath LIKE ?", (_like(server_url),)).fetchall()]
        finally:
            conn.close()
        return {i for i in (B.item_of_stream_dir(server_url, p) for p in paths)
                if i in wanted}

    def replace(self, path: str, name: str, marks: Sequence[Mark]) -> None:
        """The user bookmarks of one stream become ``marks``; the resume point stays. The
        path and files rows are made as Kodi's ``AddFile`` makes them, if missing."""
        self._write(lambda conn: self._replace(conn, path, name, marks))

    def wipe(self, server_url: str, item_ids: Iterable[str]) -> int:
        """Remove the user bookmarks of every stream of ``item_ids``; how many went."""
        wanted = {i.lower() for i in item_ids}
        if not wanted:
            return 0

        def run(conn: sqlite3.Connection) -> int:
            files = [file_id for file_id, path in conn.execute(
                "SELECT f.idFile, p.strPath FROM files f JOIN path p ON p.idPath = f.idPath "
                "WHERE p.strPath LIKE ?", (_like(server_url),)).fetchall()
                if B.item_of_stream_dir(server_url, path) in wanted]
            return sum(conn.execute("DELETE FROM bookmark WHERE idFile = ? AND type = ?",
                                    (file_id, USER)).rowcount for file_id in files)
        return self._write(run)

    def _write(self, run):
        conn = self._open()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                result = run(conn)
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            return result
        finally:
            conn.close()

    def _replace(self, conn: sqlite3.Connection, path: str, name: str,
                 marks: Sequence[Mark]) -> None:
        file_id = self._file_id(conn, path, name, create=bool(marks))
        if file_id is None:
            return
        conn.execute("DELETE FROM bookmark WHERE idFile = ? AND type = ?", (file_id, USER))
        conn.executemany(
            "INSERT INTO bookmark(idFile, timeInSeconds, totalTimeInSeconds, thumbNailImage, "
            "player, playerState, type) VALUES (?, ?, ?, ?, ?, '', ?)",
            [(file_id, float(m.seconds), float(m.total), m.thumb, PLAYER, USER)
             for m in marks])

    def _file_id(self, conn: sqlite3.Connection, path: str, name: str,
                 create: bool) -> Optional[int]:
        added = self._now().strftime("%Y-%m-%d %H:%M:%S")
        row = conn.execute("SELECT idPath FROM path WHERE strPath = ?", (path,)).fetchone()
        if row:
            path_id = row[0]
        elif create:
            path_id = conn.execute("INSERT INTO path(strPath, dateAdded) VALUES (?, ?)",
                                   (path, added)).lastrowid
        else:
            return None
        row = conn.execute("SELECT idFile FROM files WHERE idPath = ? AND strFilename = ?",
                           (path_id, name)).fetchone()
        if row:
            return row[0]
        if not create:
            return None
        return conn.execute("INSERT INTO files(idPath, strFilename, dateAdded) VALUES (?, ?, ?)",
                            (path_id, name, added)).lastrowid


def _like(server_url: str) -> str:
    """LIKE pattern for the paths under ``server_url``; ``item_of_stream_dir`` checks each
    row exactly, so a ``_`` or ``%`` in the URL only widens the candidates."""
    return server_url.rstrip("/") + "/%"
