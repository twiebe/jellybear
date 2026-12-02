"""jellybear.db: SQLite implementation of the mapping store.

No in-process caching: each Kodi DB writer attaches this file to its own connection as
schema ``jb`` and edits ``shared_row`` directly. Rows that name a Kodi row carry the Kodi
database (``kodi_db``: ``video`` or ``music``) in their key.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from ...domain.choice import can_choose
from ...domain.dates import parse
from ...domain.model import (Connection, FailedItem, ItemRef, KodiRef, LibraryChoice, Mode,
                             QueuedUserData, UserData)
from ...domain.music import KODI_DBS, kodi_db_of
from ...ports.mapping_store import MappingDamaged, MappingTooNew

SCHEMA_VERSION = 4

# frozen: the schema v0.1 made. Every install starts here and runs the migrations.
_SCHEMA_V1 = """
CREATE TABLE connection(
    id TEXT PRIMARY KEY, server_id TEXT NOT NULL, server_url TEXT NOT NULL,
    server_name TEXT NOT NULL, user_id TEXT NOT NULL, user_name TEXT NOT NULL,
    verify_tls INTEGER NOT NULL, device_id TEXT NOT NULL);
CREATE TABLE library_choice(
    server_id TEXT NOT NULL, library_id TEXT NOT NULL, connection_id TEXT NOT NULL,
    mode TEXT NOT NULL, UNIQUE(server_id, library_id));
CREATE TABLE item_map(
    connection_id TEXT NOT NULL, item_id TEXT NOT NULL, library_id TEXT NOT NULL,
    kodi_type TEXT NOT NULL, kodi_id INTEGER NOT NULL, file_id INTEGER, path_id INTEGER,
    etag TEXT NOT NULL DEFAULT '', played INTEGER NOT NULL DEFAULT 0,
    play_count INTEGER NOT NULL DEFAULT 0, position REAL NOT NULL DEFAULT 0,
    runtime REAL NOT NULL DEFAULT 0,
    PRIMARY KEY(connection_id, item_id));
CREATE INDEX item_map_kodi ON item_map(kodi_type, kodi_id);
CREATE INDEX item_map_library ON item_map(connection_id, library_id);
CREATE TABLE shared_row(
    kodi_table TEXT NOT NULL, row_id INTEGER NOT NULL, name TEXT NOT NULL,
    PRIMARY KEY(kodi_table, row_id));
CREATE TABLE watermark(
    connection_id TEXT NOT NULL, library_id TEXT NOT NULL, server_time TEXT NOT NULL,
    PRIMARY KEY(connection_id, library_id));
CREATE TABLE sync_progress(
    connection_id TEXT NOT NULL, library_id TEXT NOT NULL, kind TEXT NOT NULL,
    start_index INTEGER NOT NULL, PRIMARY KEY(connection_id, library_id, kind));
CREATE TABLE failed_item(
    connection_id TEXT NOT NULL, item_id TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
    tries INTEGER NOT NULL DEFAULT 1, last_try TEXT NOT NULL,
    PRIMARY KEY(connection_id, item_id));
"""

# target version -> SQL that takes the previous version to it
_MIGRATIONS: Dict[int, str] = {
    2: """
ALTER TABLE failed_item ADD COLUMN name TEXT NOT NULL DEFAULT '';
ALTER TABLE failed_item ADD COLUMN library_id TEXT NOT NULL DEFAULT '';
CREATE TABLE queued_user_data(
    connection_id TEXT NOT NULL, item_id TEXT NOT NULL, played INTEGER,
    play_count INTEGER NOT NULL DEFAULT 0, queued_at TEXT NOT NULL,
    PRIMARY KEY(connection_id, item_id));
CREATE INDEX failed_item_library ON failed_item(connection_id, library_id);
""",
    # the Kodi database joins the keys; a primary key changes only by a table rebuild
    3: """
ALTER TABLE item_map ADD COLUMN kodi_db TEXT NOT NULL DEFAULT 'video';
DROP INDEX item_map_kodi;
CREATE INDEX item_map_kodi ON item_map(kodi_db, kodi_type, kodi_id);
CREATE TABLE shared_row_v3(
    kodi_db TEXT NOT NULL DEFAULT 'video', kodi_table TEXT NOT NULL, row_id INTEGER NOT NULL,
    name TEXT NOT NULL, PRIMARY KEY(kodi_db, kodi_table, row_id));
INSERT INTO shared_row_v3(kodi_db, kodi_table, row_id, name)
    SELECT 'video', kodi_table, row_id, name FROM shared_row;
DROP TABLE shared_row;
ALTER TABLE shared_row_v3 RENAME TO shared_row;
""",
    # no DDL: 0.3.0 adds rows (music, music videos, browse) that 0.2.1 would take for drift.
    # The number alone makes 0.2.1 refuse the file (MappingTooNew) after a downgrade.
    4: "",
}

# tables whose rows belong to a connection, with the column naming it
_CONNECTION_TABLES = (("connection", "id"), ("library_choice", "connection_id"),
                      ("item_map", "connection_id"), ("watermark", "connection_id"),
                      ("sync_progress", "connection_id"), ("failed_item", "connection_id"),
                      ("queued_user_data", "connection_id"))

_CHUNK = 500

_ITEM_COLS = "kodi_type, kodi_id, file_id, path_id, etag"


def _utc_text(dt: datetime) -> str:
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _kref(row) -> KodiRef:
    return KodiRef(row[0], row[1], row[2], row[3])


def _run(db: sqlite3.Connection, script: str) -> None:
    for stmt in script.split(";"):
        if stmt.strip():
            db.execute(stmt)


class SqliteMappingStore:
    def __init__(self, path: str, timeout: float = 30) -> None:
        self._db = sqlite3.connect(path, timeout=timeout, isolation_level=None)
        try:
            self._migrate()
        except sqlite3.OperationalError:   # e.g. locked: the file may be fine
            self._db.close()
            raise
        except (sqlite3.DatabaseError, ValueError) as exc:
            self._db.close()
            raise MappingDamaged("jellybear.db is not readable: %s" % exc) from exc
        except BaseException:
            self._db.close()
            raise

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def _txn(self) -> Iterator[sqlite3.Connection]:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield self._db
            self._db.execute("COMMIT")
        except BaseException:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            raise

    @contextmanager
    def batch(self) -> Iterator[None]:
        with self._txn():
            yield

    def _schema_version(self) -> Optional[int]:
        has_meta = self._db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
        if has_meta is None:
            return None
        row = self._db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        return None if row is None else int(row[0])

    def _migrate(self) -> None:
        # a read first: the write lock only when the schema has to be made or migrated
        version = self._schema_version()
        if version is None or version < SCHEMA_VERSION:
            with self._txn() as db:
                db.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
                version = self._schema_version()   # another process may have done it
                if version is None:
                    _run(db, _SCHEMA_V1)
                    db.execute("INSERT INTO meta(key, value) VALUES('schema_version', '1')")
                    version = 1
                for step in range(version + 1, SCHEMA_VERSION + 1):
                    _run(db, _MIGRATIONS[step])
                    db.execute("UPDATE meta SET value=? WHERE key='schema_version'",
                               (str(step),))
                    version = step
        if version > SCHEMA_VERSION:
            raise MappingTooNew("jellybear.db schema %s is newer than supported %d"
                               % (version, SCHEMA_VERSION))
        self._add_connection_name()

    def _add_connection_name(self) -> None:
        """connection.name (0.3.2) is additive, with no schema number: 0.3.1 after a downgrade
        ignores the column and its upsert leaves it alone."""
        if self._db.execute("SELECT 1 FROM pragma_table_info('connection') WHERE name='name'"
                            ).fetchone() is not None:
            return
        with self._txn() as db:
            if db.execute("SELECT 1 FROM pragma_table_info('connection') WHERE name='name'"
                          ).fetchone() is None:     # another process may have added it
                db.execute("ALTER TABLE connection ADD COLUMN name TEXT NOT NULL DEFAULT ''")

    # connections
    def connections(self) -> List[Connection]:
        rows = self._db.execute(
            "SELECT id, server_id, server_url, server_name, user_id, user_name, verify_tls,"
            " device_id, name FROM connection ORDER BY rowid").fetchall()
        return [Connection(r[0], r[1], r[2], r[3], r[4], r[5], bool(r[6]), r[7], r[8])
                for r in rows]

    def save_connection(self, c: Connection) -> None:
        self._db.execute(
            "INSERT INTO connection(id, server_id, server_url, server_name, user_id, user_name,"
            " verify_tls, device_id, name) VALUES(?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(id) DO UPDATE SET server_id=excluded.server_id,"
            " server_url=excluded.server_url, server_name=excluded.server_name,"
            " user_id=excluded.user_id, user_name=excluded.user_name,"
            " verify_tls=excluded.verify_tls, device_id=excluded.device_id,"
            " name=excluded.name",
            (c.id, c.server_id, c.server_url, c.server_name, c.user_id, c.user_name,
             int(c.verify_tls), c.device_id, c.name))

    def remove_connection(self, cid: str) -> None:
        if self._db.in_transaction:     # inside batch(): commits or rolls back with it
            self._remove_connection(cid)
            return
        with self._txn():
            self._remove_connection(cid)

    def _remove_connection(self, cid: str) -> None:
        for table, col in _CONNECTION_TABLES:
            self._db.execute("DELETE FROM %s WHERE %s=?" % (table, col), (cid,))
        # meta keys of one connection are "<name>:<cid>" or "<name>:<cid>:<more>"
        keys = [row[0] for row in self._db.execute("SELECT key FROM meta WHERE instr(key, ?)",
                                                   (":" + cid,))
                if row[0].split(":")[1:2] == [cid]]
        self._db.executemany("DELETE FROM meta WHERE key=?", [(key,) for key in keys])

    # choices
    def choices(self) -> List[LibraryChoice]:
        rows = self._db.execute(
            "SELECT server_id, library_id, connection_id, mode FROM library_choice"
            " ORDER BY rowid").fetchall()
        return [LibraryChoice(r[0], r[1], r[2], Mode(r[3])) for r in rows]

    def set_choice(self, c: LibraryChoice) -> None:
        with self._txn() as db:
            held = [LibraryChoice(r[0], r[1], r[2], Mode(r[3])) for r in db.execute(
                "SELECT server_id, library_id, connection_id, mode FROM library_choice")]
            if not can_choose(held, c.server_id, c.library_id, c.connection_id):
                raise ValueError("library %s is held by another connection" % c.library_id)
            # can_choose passed: any row here is ours or another connection's OFF row
            db.execute("INSERT INTO library_choice(server_id, library_id, connection_id, mode)"
                       " VALUES(?,?,?,?) ON CONFLICT(server_id, library_id) DO UPDATE SET"
                       " connection_id=excluded.connection_id, mode=excluded.mode",
                       (c.server_id, c.library_id, c.connection_id, c.mode.value))

    # items
    def get_item(self, ref: ItemRef, *,
                 kodi_db: Optional[str] = None) -> Optional[Tuple[KodiRef, str]]:
        sql = "SELECT %s FROM item_map WHERE connection_id=? AND item_id=?" % _ITEM_COLS
        args: tuple = (ref.connection_id, ref.item_id)
        if kodi_db is not None:
            sql += " AND kodi_db=?"
            args += (kodi_db,)
        row = self._db.execute(sql, args).fetchone()
        return (_kref(row), row[4]) if row else None

    def put_item(self, ref: ItemRef, library_id: str, kref: KodiRef, etag: str,
                 user_data: UserData, *, kodi_db: str, runtime_seconds: float = 0.0) -> None:
        if kodi_db not in KODI_DBS:
            raise ValueError("unknown Kodi database %r" % (kodi_db,))
        if kodi_db != kodi_db_of(kref.kodi_type):
            raise ValueError("a %s row does not live in the %s database"
                             % (kref.kodi_type, kodi_db))
        self._db.execute(
            "INSERT INTO item_map(connection_id, item_id, library_id, kodi_db, kodi_type,"
            " kodi_id, file_id, path_id, etag, played, play_count, position, runtime)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(connection_id, item_id) DO UPDATE SET library_id=excluded.library_id,"
            " kodi_db=excluded.kodi_db, kodi_type=excluded.kodi_type, kodi_id=excluded.kodi_id,"
            " file_id=excluded.file_id,"
            " path_id=excluded.path_id, etag=excluded.etag, played=excluded.played,"
            " play_count=excluded.play_count, position=excluded.position,"
            " runtime=excluded.runtime",
            (ref.connection_id, ref.item_id, library_id, kodi_db, kref.kodi_type, kref.kodi_id,
             kref.file_id, kref.path_id, etag, int(user_data.played), user_data.play_count,
             user_data.position_seconds, float(runtime_seconds)))

    def set_user_data(self, ref: ItemRef, user_data: UserData) -> None:
        self._db.execute(
            "UPDATE item_map SET played=?, play_count=?, position=?"
            " WHERE connection_id=? AND item_id=?",
            (int(user_data.played), user_data.play_count, user_data.position_seconds,
             ref.connection_id, ref.item_id))

    def drop_item(self, ref: ItemRef, *, kodi_db: Optional[str] = None) -> None:
        sql = "DELETE FROM item_map WHERE connection_id=? AND item_id=?"
        args: tuple = (ref.connection_id, ref.item_id)
        if kodi_db is not None:
            sql += " AND kodi_db=?"
            args += (kodi_db,)
        self._db.execute(sql, args)

    def items_of(self, connection_id: str,
                 library_id: Optional[str] = None, *,
                 kodi_db: Optional[str] = None) -> Dict[str, Tuple[KodiRef, str]]:
        sql = "SELECT item_id, %s FROM item_map WHERE connection_id=?" % _ITEM_COLS
        args: tuple = (connection_id,)
        if library_id is not None:
            sql += " AND library_id=?"
            args += (library_id,)
        if kodi_db is not None:
            sql += " AND kodi_db=?"
            args += (kodi_db,)
        return {r[0]: (_kref(r[1:]), r[5]) for r in self._db.execute(sql, args)}

    def libraries_of(self, connection_id: str, item_ids: Sequence[str], *,
                     kodi_db: Optional[str] = None) -> Dict[str, str]:
        """Item id to library id for those of ``item_ids`` that are mapped."""
        ids = list(item_ids)
        out: Dict[str, str] = {}
        for start in range(0, len(ids), _CHUNK):
            chunk = ids[start:start + _CHUNK]
            sql = ("SELECT item_id, library_id FROM item_map WHERE connection_id=?"
                   " AND item_id IN (%s)" % ",".join("?" * len(chunk)))
            args = [connection_id] + chunk
            if kodi_db is not None:
                sql += " AND kodi_db=?"
                args.append(kodi_db)
            out.update(self._db.execute(sql, args).fetchall())
        return out

    def items_after(self, cursor: Tuple[str, str],
                    limit: int, *,
                    kodi_db: Optional[str] = None) -> List[Tuple[ItemRef, KodiRef]]:
        """The next ``limit`` mapped items after ``cursor`` (connection id, item id), in
        that order; ``("", "")`` starts at the beginning."""
        cid, iid = cursor
        sql = ("SELECT connection_id, item_id, kodi_type, kodi_id, file_id, path_id FROM item_map"
               " WHERE (connection_id>? OR (connection_id=? AND item_id>?))")
        args: tuple = (cid, cid, iid)
        if kodi_db is not None:
            sql += " AND kodi_db=?"
            args += (kodi_db,)
        rows = self._db.execute(sql + " ORDER BY connection_id, item_id LIMIT ?",
                                args + (limit,)).fetchall()
        return [(ItemRef(r[0], r[1]), _kref(r[2:])) for r in rows]

    def orphan_connection_ids(self) -> List[str]:
        """Connection ids that rows still name but the connection table no longer has."""
        union = " UNION ".join("SELECT connection_id FROM %s" % table
                               for table, col in _CONNECTION_TABLES if table != "connection")
        rows = self._db.execute(
            "SELECT connection_id FROM (%s) WHERE connection_id NOT IN"
            " (SELECT id FROM connection) ORDER BY connection_id" % union).fetchall()
        return [r[0] for r in rows]

    def ref_for_kodi(self, kodi_type: str, kodi_id: int, *,
                     kodi_db: Optional[str] = None) -> Optional[ItemRef]:
        if kodi_db is None:
            kodi_db = kodi_db_of(kodi_type)
        row = self._db.execute(
            "SELECT connection_id, item_id FROM item_map WHERE kodi_db=? AND kodi_type=?"
            " AND kodi_id=? ORDER BY connection_id, item_id LIMIT 1",
            (kodi_db, kodi_type, kodi_id)).fetchone()
        return ItemRef(row[0], row[1]) if row else None

    def refs_for_kodi(self, kodi_type: str, kodi_id: int) -> List[ItemRef]:
        rows = self._db.execute(
            "SELECT connection_id, item_id FROM item_map WHERE kodi_db=? AND kodi_type=?"
            " AND kodi_id=? ORDER BY connection_id, item_id",
            (kodi_db_of(kodi_type), kodi_type, kodi_id)).fetchall()
        return [ItemRef(r[0], r[1]) for r in rows]

    def runtime_of(self, ref: ItemRef) -> Optional[float]:
        row = self._db.execute(
            "SELECT runtime FROM item_map WHERE connection_id=? AND item_id=?",
            (ref.connection_id, ref.item_id)).fetchone()
        return float(row[0]) if row else None

    def user_data_of(self, ref: ItemRef) -> Optional[UserData]:
        row = self._db.execute(
            "SELECT played, play_count, position FROM item_map"
            " WHERE connection_id=? AND item_id=?", (ref.connection_id, ref.item_id)).fetchone()
        if row is None:
            return None
        return UserData(bool(row[0]), row[1], float(row[2]), None, False)

    # ``shared_row``, the rows Jellybear created in Kodi's tables, is edited by the Kodi DB
    # writers through the attached database, not here.

    # sync state
    def watermark(self, cid: str, lib: str) -> Optional[datetime]:
        row = self._db.execute(
            "SELECT server_time FROM watermark WHERE connection_id=? AND library_id=?",
            (cid, lib)).fetchone()
        return parse(row[0]) if row else None

    def set_watermark(self, cid: str, lib: str, dt: datetime) -> None:
        self._db.execute(
            "INSERT INTO watermark(connection_id, library_id, server_time) VALUES(?,?,?)"
            " ON CONFLICT(connection_id, library_id) DO UPDATE SET"
            " server_time=excluded.server_time", (cid, lib, _utc_text(dt)))

    def clear_watermark(self, cid: str, lib: str) -> None:
        self._db.execute("DELETE FROM watermark WHERE connection_id=? AND library_id=?",
                         (cid, lib))

    def progress(self, cid: str, lib: str, kind: str) -> int:
        row = self._db.execute(
            "SELECT start_index FROM sync_progress"
            " WHERE connection_id=? AND library_id=? AND kind=?", (cid, lib, kind)).fetchone()
        return row[0] if row else 0

    def set_progress(self, cid: str, lib: str, kind: str, start_index: int) -> None:
        self._db.execute(
            "INSERT INTO sync_progress(connection_id, library_id, kind, start_index)"
            " VALUES(?,?,?,?) ON CONFLICT(connection_id, library_id, kind)"
            " DO UPDATE SET start_index=excluded.start_index", (cid, lib, kind, start_index))

    def clear_progress(self, cid: str, lib: str) -> None:
        self._db.execute("DELETE FROM sync_progress WHERE connection_id=? AND library_id=?",
                         (cid, lib))

    def fail(self, ref: ItemRef, error: str, *, name: str = "", library_id: str = "",
             at: Optional[datetime] = None) -> None:
        """Count a try at ``at`` (default: now); an empty ``name`` or ``library_id`` keeps
        the stored one."""
        self._db.execute(
            "INSERT INTO failed_item(connection_id, item_id, error, tries, last_try, name,"
            " library_id) VALUES(?,?,?,1,?,?,?) ON CONFLICT(connection_id, item_id) DO UPDATE"
            " SET error=excluded.error, tries=tries+1, last_try=excluded.last_try,"
            " name=CASE WHEN excluded.name='' THEN name ELSE excluded.name END,"
            " library_id=CASE WHEN excluded.library_id='' THEN library_id"
            " ELSE excluded.library_id END",
            (ref.connection_id, ref.item_id, error,
             _utc_text(at or datetime.now(timezone.utc)), name, library_id))

    def failed_items(self, connection_id: Optional[str] = None,
                     min_tries: int = 1) -> List[FailedItem]:
        sql = ("SELECT connection_id, item_id, name, library_id, error, tries, last_try"
               " FROM failed_item WHERE tries>=?")
        args: tuple = (min_tries,)
        if connection_id is not None:
            sql += " AND connection_id=?"
            args += (connection_id,)
        rows = self._db.execute(sql + " ORDER BY rowid", args).fetchall()
        return [FailedItem(ItemRef(r[0], r[1]), r[2], r[3], r[4], r[5], last_try=parse(r[6]))
                for r in rows]

    def failures(self, cid: str) -> List[Tuple[ItemRef, int]]:
        return [(f.ref, f.tries) for f in self.failed_items(cid)]

    def clear_failures(self, connection_id: str, library_id: Optional[str] = None) -> None:
        sql = "DELETE FROM failed_item WHERE connection_id=?"
        args: tuple = (connection_id,)
        if library_id is not None:
            sql += " AND library_id=?"
            args += (library_id,)
        self._db.execute(sql, args)

    def unmapped_failures(self, connection_id: str, library_id: str) -> int:
        """Failed items of the library that have no item_map row."""
        row = self._db.execute(
            "SELECT COUNT(*) FROM failed_item f WHERE f.connection_id=? AND f.library_id=?"
            " AND NOT EXISTS(SELECT 1 FROM item_map m"
            " WHERE m.connection_id=f.connection_id AND m.item_id=f.item_id)",
            (connection_id, library_id)).fetchone()
        return row[0]

    # user data waiting for the server
    def queue_user_data(self, ref: ItemRef, played: Optional[bool], play_count: int,
                        queued_at: datetime) -> None:
        """Upsert: the latest call wins."""
        self._db.execute(
            "INSERT INTO queued_user_data(connection_id, item_id, played, play_count, queued_at)"
            " VALUES(?,?,?,?,?) ON CONFLICT(connection_id, item_id) DO UPDATE SET"
            " played=excluded.played, play_count=excluded.play_count,"
            " queued_at=excluded.queued_at",
            (ref.connection_id, ref.item_id, None if played is None else int(played),
             play_count, _utc_text(queued_at)))

    def queued_user_data(self, connection_id: str) -> List[QueuedUserData]:
        rows = self._db.execute(
            "SELECT item_id, played, play_count, queued_at FROM queued_user_data"
            " WHERE connection_id=? ORDER BY rowid", (connection_id,)).fetchall()
        return [QueuedUserData(ItemRef(connection_id, r[0]),
                               None if r[1] is None else bool(r[1]), r[2], parse(r[3]))
                for r in rows]

    def drop_queued_user_data(self, ref: ItemRef) -> None:
        self._db.execute("DELETE FROM queued_user_data WHERE connection_id=? AND item_id=?",
                         (ref.connection_id, ref.item_id))

    def clear_failure(self, ref: ItemRef) -> None:
        self._db.execute("DELETE FROM failed_item WHERE connection_id=? AND item_id=?",
                         (ref.connection_id, ref.item_id))

    def meta_get(self, key: str) -> Optional[str]:
        row = self._db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def meta_set(self, key: str, value: str) -> None:
        self._db.execute("INSERT INTO meta(key, value) VALUES(?,?)"
                         " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def meta_delete(self, key: str) -> None:
        self._db.execute("DELETE FROM meta WHERE key=?", (key,))
