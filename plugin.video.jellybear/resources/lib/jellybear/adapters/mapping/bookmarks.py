"""What this box knows about bookmarks between syncs: ``bookmarks.db`` in the add-on data.

- ``base``: per connection and key the seconds both sides held after the last sync, the
  base of the three-way merge with the server;
- ``file``: per Kodi stream file the seconds it held after the last sync, so a bookmark
  deleted in one file of an item (direct play, transcode, ``|`` options) counts as deleted
  and is not brought back from another file;
- ``item``: the key of each item id seen, so the Kodi rows of an id Jellyfin replaced
  (re-created item) and of other versions of the same title are found under the key;
- ``thumb``: the thumb Kodi made for a bookmark, so it comes back with a restore.

A file of its own, not jellybear.db, which the service loop owns: only the bookmark worker
(app/bookmark_service.py) reads and writes it.
"""
from __future__ import annotations

import sqlite3
import threading
from typing import Dict, FrozenSet, Iterable, List, Mapping, Optional, Set, Tuple

from jellybear.domain import bookmarks as B

FileKey = Tuple[str, str]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS base (connection_id TEXT NOT NULL, key TEXT NOT NULL,
    seconds TEXT NOT NULL, PRIMARY KEY (connection_id, key));
CREATE TABLE IF NOT EXISTS file (connection_id TEXT NOT NULL, path TEXT NOT NULL,
    name TEXT NOT NULL, key TEXT NOT NULL, seconds TEXT NOT NULL,
    PRIMARY KEY (connection_id, path, name));
CREATE INDEX IF NOT EXISTS file_key ON file (connection_id, key);
CREATE TABLE IF NOT EXISTS item (connection_id TEXT NOT NULL, item_id TEXT NOT NULL,
    key TEXT NOT NULL, PRIMARY KEY (connection_id, item_id));
CREATE INDEX IF NOT EXISTS item_key ON item (connection_id, key);
CREATE TABLE IF NOT EXISTS thumb (connection_id TEXT NOT NULL, key TEXT NOT NULL,
    second INTEGER NOT NULL, thumb TEXT NOT NULL, PRIMARY KEY (connection_id, key, second));
"""


class BookmarkBase:
    def __init__(self, path: str) -> None:
        self._path = path
        self._lock = threading.Lock()
        with self._lock:
            conn = self._open()
            try:
                conn.executescript(_SCHEMA)
            finally:
                conn.close()

    def _open(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=5)

    def _read(self, sql: str, args: tuple) -> list:
        with self._lock:
            conn = self._open()
            try:
                return conn.execute(sql, args).fetchall()
            finally:
                conn.close()

    def _write(self, statements: Iterable[tuple]) -> None:
        with self._lock:
            conn = self._open()
            try:
                with conn:
                    for sql, args in statements:
                        conn.execute(sql, args)
            finally:
                conn.close()

    def base(self, cid: str, key: str) -> FrozenSet[int]:
        rows = self._read("SELECT seconds FROM base WHERE connection_id = ? AND key = ?",
                          (cid, key))
        return B.decode(rows[0][0]) if rows else frozenset()

    def has_bases(self, cid: str) -> bool:
        """Whether a sync of this connection ever held bookmarks."""
        return bool(self._read("SELECT 1 FROM base WHERE connection_id = ? AND seconds != '' "
                               "LIMIT 1", (cid,)))

    def files(self, cid: str, key: Optional[str] = None) -> Dict[FileKey, Tuple[str, FrozenSet[int]]]:
        """The files synced (of ``key``): their key and seconds."""
        sql = "SELECT path, name, key, seconds FROM file WHERE connection_id = ?"
        args: tuple = (cid,)
        if key is not None:
            sql, args = sql + " AND key = ?", (cid, key)
        return {(p, n): (k, B.decode(s)) for p, n, k, s in self._read(sql, args)}

    def key_of(self, cid: str, item_id: str) -> Optional[str]:
        rows = self._read("SELECT key FROM item WHERE connection_id = ? AND item_id = ?",
                          (cid, item_id.lower()))
        return rows[0][0] if rows else None

    def note(self, cid: str, item_id: str, key: str) -> None:
        self._write([("INSERT OR REPLACE INTO item(connection_id, item_id, key) "
                      "VALUES (?, ?, ?)", (cid, item_id.lower(), key))])

    def ids_of(self, cid: str, key: str) -> Set[str]:
        return {r[0] for r in self._read(
            "SELECT item_id FROM item WHERE connection_id = ? AND key = ?", (cid, key))}

    def thumbs(self, cid: str, key: str) -> Dict[int, str]:
        return {second: thumb for second, thumb in self._read(
            "SELECT second, thumb FROM thumb WHERE connection_id = ? AND key = ?", (cid, key))}

    def commit(self, cid: str, key: str, seconds: Iterable[int],
               files: Iterable[FileKey], dropped_files: Iterable[FileKey],
               gone_ids: Iterable[str], thumbs: Mapping[int, str]) -> None:
        """One sync of ``key`` done, in one transaction: its base and the files written
        become ``seconds``; files Kodi no longer has and ids the server no longer has are
        forgotten; Kodi's thumbs of the kept seconds are remembered."""
        kept = sorted(set(seconds))
        value = B.encode(kept)
        statements: List[tuple] = [
            ("INSERT OR REPLACE INTO base(connection_id, key, seconds) VALUES (?, ?, ?)",
             (cid, key, value))]
        statements += [("INSERT OR REPLACE INTO file(connection_id, path, name, key, seconds) "
                        "VALUES (?, ?, ?, ?, ?)", (cid, path, name, key, value))
                       for path, name in files]
        statements += [("DELETE FROM file WHERE connection_id = ? AND path = ? AND name = ?",
                        (cid, path, name)) for path, name in dropped_files]
        statements += [("DELETE FROM item WHERE connection_id = ? AND item_id = ?",
                        (cid, i.lower())) for i in gone_ids]
        marks = ",".join("?" * len(kept))
        statements.append(("DELETE FROM thumb WHERE connection_id = ? AND key = ?"
                           + (" AND second NOT IN (%s)" % marks if kept else ""),
                           (cid, key, *kept)))
        statements += [("INSERT OR REPLACE INTO thumb(connection_id, key, second, thumb) "
                        "VALUES (?, ?, ?, ?)", (cid, key, second, thumb))
                       for second, thumb in thumbs.items() if second in kept]
        self._write(statements)
