"""Kodi's user bookmarks (``bookmark.type = 0``) of the streams of one server.

Kodi keys them by the files row of the stream URL it played (domain/bookmarks.py). These
path and files rows are Kodi's, not ours: a rebuild leaves them alone, and Jellybear only
ever touches their bookmarks of type 0. The tables are the same in MyVideos131 (Kodi 21)
and the Kodi 22 family.

Only the bookmark worker (app/bookmark_service.py) calls this, one call at a time; each
call opens its own short connection, outside the library writer's transactions, whose rows
these are not (docs/design.md, "Bookmarks").
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

from jellybear.domain import bookmarks as B
from jellybear.domain.bookmarks import Mark

USER = 0  # CBookmark::STANDARD; 1 is the resume point, 2 an episode bookmark
PLAYER = "VideoPlayer"
TIMEOUT = 2.0

FileKey = Tuple[str, str]       # Kodi's path and file name of a stream


FileId = Tuple[int, str]        # Kodi's idFile and files.dateAdded: which row it is


class StreamFile(NamedTuple):
    item_id: str
    marks: List[Mark]       # its user bookmarks, oldest position first; may be none
    ident: FileId           # a reset Kodi database makes the row anew, with another one


class KodiBookmarks:
    def __init__(self, db_path: str, timeout: float = TIMEOUT,
                 now: Callable[[], datetime] = datetime.now) -> None:
        self._path = db_path
        self._timeout = timeout
        self._now = now

    def _open(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=self._timeout, isolation_level=None)

    def snapshot(self, server_url: str,
                 item_ids: Optional[Iterable[str]] = None) -> Dict[FileKey, StreamFile]:
        """Every stream file Kodi keeps of ``server_url`` (or of ``item_ids``), with its user
        bookmarks. A file without bookmarks is in it too: Kodi keeps the row when the user
        deletes the last one, a reset of its database (Jellyfin for Kodi's "local database
        reset", a new database) takes it."""
        wanted = {i.lower() for i in item_ids} if item_ids is not None else None
        conn = self._open()
        try:
            rows = conn.execute(
                "SELECT p.strPath, f.strFilename, f.idFile, f.dateAdded, b.timeInSeconds, "
                "b.totalTimeInSeconds, b.thumbNailImage FROM files f JOIN path p ON p.idPath = f.idPath "
                "LEFT JOIN bookmark b ON b.idFile = f.idFile AND b.type = ? "
                "WHERE p.strPath LIKE ? ORDER BY b.timeInSeconds",
                (USER, _like(server_url))).fetchall()
        finally:
            conn.close()
        found: Dict[FileKey, StreamFile] = {}
        for path, name, file_id, added, seconds, total, thumb in rows:
            item = B.item_of_stream_dir(server_url, path)
            if not item or (wanted is not None and item not in wanted):
                continue
            stream = found.setdefault((path, name),
                                      StreamFile(item, [], (file_id, added or "")))
            if seconds is not None:
                stream.marks.append(Mark(seconds, total or 0.0, thumb or "", path, name))
        return found

    def apply(self, path: str, name: str, add: Sequence[Mark],
              remove: Iterable[int]) -> Optional[FileId]:
        """Insert ``add`` (a second already there stays as it is) and delete the user
        bookmarks at the whole seconds in ``remove``; every other row stays, also one the
        user set meanwhile. The path and files rows are made as Kodi's ``AddFile`` makes
        them, if missing. Returns the file's identity, None without a file."""
        gone = sorted({int(s) for s in remove})
        return self._write(lambda conn: self._apply(conn, path, name, add, gone))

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

    def _apply(self, conn: sqlite3.Connection, path: str, name: str, add: Sequence[Mark],
               gone: List[int]) -> Optional[FileId]:
        file_id = self._file_id(conn, path, name, create=bool(add))
        if file_id is None:
            return None
        for second in gone:
            conn.execute("DELETE FROM bookmark WHERE idFile = ? AND type = ? "
                         "AND CAST(timeInSeconds AS INTEGER) = ?", (file_id, USER, second))
        there = {int(r[0]) for r in conn.execute(
            "SELECT timeInSeconds FROM bookmark WHERE idFile = ? AND type = ?",
            (file_id, USER))}
        conn.executemany(
            "INSERT INTO bookmark(idFile, timeInSeconds, totalTimeInSeconds, thumbNailImage, "
            "player, playerState, type) VALUES (?, ?, ?, ?, ?, '', ?)",
            [(file_id, float(m.seconds), float(m.total), m.thumb, PLAYER, USER)
             for m in add if int(m.seconds) not in there])
        added = conn.execute("SELECT dateAdded FROM files WHERE idFile = ?",
                             (file_id,)).fetchone()[0]
        return file_id, added or ""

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
