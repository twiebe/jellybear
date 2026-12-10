"""What this box knows about bookmarks between syncs: ``bookmarks.db`` in the add-on data.

- ``base``: per connection and key the seconds both sides held after the last sync, the
  base of the three-way merge;
- ``item``: the key of each item id seen, so the Kodi rows of an id Jellyfin replaced
  (re-created item) are found under the key;
- ``thumb``: the thumb Kodi made for a bookmark, so it comes back with a restore.

A file of its own, not jellybear.db: the IPC thread reads and writes it before Kodi plays,
while the service loop owns jellybear.db. Every call takes the lock and its own connection.
"""
from __future__ import annotations

import sqlite3
import threading
from typing import Dict, FrozenSet, Iterable, Optional, Set

from jellybear.domain import bookmarks as B

_SCHEMA = """
CREATE TABLE IF NOT EXISTS base (connection_id TEXT NOT NULL, key TEXT NOT NULL,
    seconds TEXT NOT NULL, PRIMARY KEY (connection_id, key));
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

    def set_base(self, cid: str, key: str, seconds: Iterable[int]) -> None:
        self._write([("INSERT OR REPLACE INTO base(connection_id, key, seconds) "
                      "VALUES (?, ?, ?)", (cid, key, B.encode(seconds)))])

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

    def forget_ids(self, cid: str, item_ids: Iterable[str]) -> None:
        self._write([("DELETE FROM item WHERE connection_id = ? AND item_id = ?",
                      (cid, i.lower())) for i in item_ids])

    def thumbs(self, cid: str, key: str) -> Dict[int, str]:
        return {second: thumb for second, thumb in self._read(
            "SELECT second, thumb FROM thumb WHERE connection_id = ? AND key = ?", (cid, key))}

    def remember_thumbs(self, cid: str, key: str, thumbs: Dict[int, str],
                        keep: Iterable[int]) -> None:
        """Kodi's thumbs of ``key``; those of seconds no longer in ``keep`` go."""
        kept = list(keep)
        marks = ",".join("?" * len(kept))
        statements = [("DELETE FROM thumb WHERE connection_id = ? AND key = ?"
                       + (" AND second NOT IN (%s)" % marks if kept else ""),
                       (cid, key, *kept))]
        statements += [("INSERT OR REPLACE INTO thumb(connection_id, key, second, thumb) "
                        "VALUES (?, ?, ?, ?)", (cid, key, second, thumb))
                       for second, thumb in thumbs.items()]
        self._write(statements)
