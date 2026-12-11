"""What this box knows about bookmarks between syncs: ``bookmarks.db`` in the add-on data.

- ``base``: per connection and key the seconds both sides held after the last sync, the
  base of the three-way merge with the server, and the id of the server document it was
  merged with (a key missing from another document says nothing);
- ``item``: the key of each item id seen, so the Kodi rows of an id Jellyfin replaced
  (re-created item) and of other versions of the same title are found under the key;
- ``thumb``: the thumb Kodi made for a bookmark, so it comes back with a restore.

A file of its own, not jellybear.db, which the service loop owns: only the bookmark worker
(app/bookmark_service.py) reads and writes it.
"""
from __future__ import annotations

import sqlite3
import threading
from typing import Dict, FrozenSet, Iterable, List, Mapping, Optional, Set

from jellybear.domain import bookmarks as B

_SCHEMA = """
CREATE TABLE IF NOT EXISTS base (connection_id TEXT NOT NULL, key TEXT NOT NULL,
    seconds TEXT NOT NULL, doc_id TEXT, PRIMARY KEY (connection_id, key));
CREATE TABLE IF NOT EXISTS item (connection_id TEXT NOT NULL, item_id TEXT NOT NULL,
    key TEXT NOT NULL, PRIMARY KEY (connection_id, item_id));
CREATE INDEX IF NOT EXISTS item_key ON item (connection_id, key);
CREATE TABLE IF NOT EXISTS thumb (connection_id TEXT NOT NULL, key TEXT NOT NULL,
    second INTEGER NOT NULL, thumb TEXT NOT NULL, PRIMARY KEY (connection_id, key, second));
DROP TABLE IF EXISTS file;
DROP TABLE IF EXISTS doc;
"""
# file (per-file bases, 0.4.1~beta2/3) and doc (one document id per connection, beta4):
# no longer used


class BookmarkBase:
    def __init__(self, path: str) -> None:
        self._path = path
        self._lock = threading.Lock()
        with self._lock:
            conn = self._open()
            try:
                conn.executescript(_SCHEMA)
                if "doc_id" not in {r[1] for r in conn.execute("PRAGMA table_info(base)")}:
                    conn.execute("ALTER TABLE base ADD COLUMN doc_id TEXT")   # beta4 and older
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

    def doc_of(self, cid: str, key: str) -> Optional[str]:
        """The id of the server document ``key``'s base was merged with."""
        rows = self._read("SELECT doc_id FROM base WHERE connection_id = ? AND key = ?",
                          (cid, key))
        return rows[0][0] if rows else None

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

    def commit(self, cid: str, key: str, seconds: Iterable[int], doc_id: str,
               gone_ids: Iterable[str], thumbs: Mapping[int, str]) -> None:
        """One sync of ``key`` with document ``doc_id`` done, in one transaction: its base
        becomes ``seconds``, ids the server no longer has are forgotten, Kodi's thumbs of
        the kept seconds kept."""
        kept = sorted(set(seconds))
        statements: List[tuple] = [
            ("INSERT OR REPLACE INTO base(connection_id, key, seconds, doc_id) "
             "VALUES (?, ?, ?, ?)", (cid, key, B.encode(kept), doc_id))]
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
