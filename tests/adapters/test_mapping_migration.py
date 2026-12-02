import sqlite3
from dataclasses import replace
import threading

import pytest

from jellybear.adapters.mapping import store as store_mod
from jellybear.adapters.mapping.store import SqliteMappingStore
from jellybear.domain.model import (Connection, FailedItem, ItemRef, KodiRef, LibraryChoice,
                                    Mode)
from jellybear.ports.mapping_store import MappingTooNew
from shared_marks import is_marked

CONN = Connection("c1", "s1", "http://x", "Srv", "u1", "bob", True, "dev")
CHOICE = LibraryChoice("s1", "L", "c1", Mode.SYNC)
REF = ItemRef("c1", "i1")
KREF = KodiRef("movie", 7, 3, 2)


# Frozen literal copies: a migration test starts from the previous version's schema as it was
# shipped, never from the live migration code it tests.
SCHEMA_V1 = """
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

# schema 1 with what step 2 added folded in (columns of failed_item, queued_user_data)
SCHEMA_V2 = """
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
    name TEXT NOT NULL DEFAULT '', library_id TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(connection_id, item_id));
CREATE TABLE queued_user_data(
    connection_id TEXT NOT NULL, item_id TEXT NOT NULL, played INTEGER,
    play_count INTEGER NOT NULL DEFAULT 0, queued_at TEXT NOT NULL,
    PRIMARY KEY(connection_id, item_id));
CREATE INDEX failed_item_library ON failed_item(connection_id, library_id);
"""

# the schema 0.2.1 shipped (v0.2 with step 3 folded in): shared_row and item_map carry kodi_db
SCHEMA_V3 = SCHEMA_V2.replace(
    "CREATE INDEX item_map_kodi ON item_map(kodi_type, kodi_id);",
    "CREATE INDEX item_map_kodi ON item_map(kodi_db, kodi_type, kodi_id);"
).replace(
    "    runtime REAL NOT NULL DEFAULT 0,\n    PRIMARY KEY(connection_id, item_id));\nCREATE INDEX item_map_kodi",
    "    runtime REAL NOT NULL DEFAULT 0, kodi_db TEXT NOT NULL DEFAULT 'video',\n"
    "    PRIMARY KEY(connection_id, item_id));\nCREATE INDEX item_map_kodi"
).replace(
    "CREATE TABLE shared_row(\n    kodi_table TEXT NOT NULL, row_id INTEGER NOT NULL, name TEXT NOT NULL,\n"
    "    PRIMARY KEY(kodi_table, row_id));",
    "CREATE TABLE shared_row(\n    kodi_db TEXT NOT NULL DEFAULT 'video', kodi_table TEXT NOT NULL,"
    " row_id INTEGER NOT NULL,\n    name TEXT NOT NULL, PRIMARY KEY(kodi_db, kodi_table, row_id));")


def _make(tmp_path, schema, version):
    path = tmp_path / "jellybear.db"
    db = sqlite3.connect(str(path), isolation_level=None)
    db.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
    for stmt in schema.split(";"):
        if stmt.strip():
            db.execute(stmt)
    db.execute("INSERT INTO meta(key, value) VALUES('schema_version', ?)", (version,))
    db.execute("INSERT INTO connection VALUES('c1','s1','http://x','Srv','u1','bob',1,'dev')")
    db.execute("INSERT INTO library_choice VALUES('s1','L','c1','sync')")
    db.execute("INSERT INTO item_map(connection_id, item_id, library_id, kodi_type, kodi_id,"
               " file_id, path_id, etag) VALUES('c1','i1','L','movie',7,3,2,'etag1')")
    if "kodi_db TEXT NOT NULL DEFAULT 'video', kodi_table" in schema:
        db.execute("INSERT INTO shared_row VALUES('video', 'genre', 1, 'Drama')")
    else:
        db.execute("INSERT INTO shared_row VALUES('genre', 1, 'Drama')")
    db.execute("INSERT INTO watermark VALUES('c1','L','2026-01-01T00:00:00.000000Z')")
    db.execute("INSERT INTO sync_progress VALUES('c1','L','Movie',100)")
    db.execute("INSERT INTO failed_item(connection_id, item_id, error, tries, last_try)"
               " VALUES('c1','i1','boom',1,'2026-01-01T00:00:00.000000Z')")
    return db, path


def make_v1(tmp_path):
    """A jellybear.db as v0.1 made it: meta plus the literal schema 1, one row per table."""
    db, path = _make(tmp_path, SCHEMA_V1, "1")
    db.close()
    return path


def make_v2(tmp_path):
    """A jellybear.db as v0.2 made it: the literal schema 2, rows of both."""
    db, path = _make(tmp_path, SCHEMA_V2, "2")
    db.execute("INSERT INTO meta(key, value) VALUES('shared_sets:c1:L', '4')")
    db.execute("UPDATE failed_item SET name='Film', library_id='L'")
    db.execute("INSERT INTO queued_user_data VALUES('c1','i1',1,3,'2026-01-02T00:00:00.000000Z')")
    db.execute("INSERT INTO shared_row VALUES('actor', 1, 'Kdev Actor')")
    db.close()
    return path


def make_v3(tmp_path):
    """A jellybear.db as 0.2.1 made it: the literal schema 3."""
    db, path = _make(tmp_path, SCHEMA_V3, "3")
    db.execute("INSERT INTO shared_row(kodi_db, kodi_table, row_id, name)"
               " VALUES('video', 'actor', 1, 'Kdev Actor')")
    db.close()
    return path


def columns(path, table):
    db = sqlite3.connect(str(path))
    try:
        return [r[1] for r in db.execute("PRAGMA table_info(%s)" % table)]
    finally:
        db.close()


def primary_key(path, table):
    db = sqlite3.connect(str(path))
    try:
        cols = [(r[5], r[1]) for r in db.execute("PRAGMA table_info(%s)" % table) if r[5]]
        return [name for _, name in sorted(cols)]
    finally:
        db.close()


def index_columns(path, index):
    db = sqlite3.connect(str(path))
    try:
        return [r[2] for r in db.execute("PRAGMA index_info(%s)" % index)]
    finally:
        db.close()


def rows(path, sql):
    db = sqlite3.connect(str(path))
    try:
        return db.execute(sql).fetchall()
    finally:
        db.close()


def test_v1_db_migrates_to_v4_keeping_rows(tmp_path):
    db = make_v1(tmp_path)
    store = SqliteMappingStore(str(db))
    try:
        assert store.meta_get("schema_version") == "4"
        assert store.connections() == [CONN] and store.choices() == [CHOICE]
        assert store.get_item(REF) == (KREF, "etag1")
        assert is_marked(store, "genre", 1, "Drama")
        assert store.watermark("c1", "L") is not None
        assert store.progress("c1", "L", "Movie") == 100
        assert store.failed_items() == [FailedItem(REF, "", "", "boom", 1)]
        assert store.queued_user_data("c1") == []
    finally:
        store.close()


def test_v2_db_migrates_to_v3_keying_rows_by_kodi_db(tmp_path):
    path = make_v2(tmp_path)
    store = SqliteMappingStore(str(path))
    try:
        assert store.meta_get("schema_version") == "4"
        assert store.meta_get("shared_sets:c1:L") == "4"
        assert store.connections() == [CONN] and store.choices() == [CHOICE]
        assert store.get_item(REF) == (KREF, "etag1")
        assert store.ref_for_kodi("movie", 7) == REF
        assert is_marked(store, "genre", 1, "Drama") and is_marked(store, "actor", 1, "Kdev Actor")
        assert store.failed_items() == [FailedItem(REF, "Film", "L", "boom", 1)]
        assert [q.play_count for q in store.queued_user_data("c1")] == [3]
    finally:
        store.close()
    assert rows(path, "SELECT kodi_db, kodi_table, row_id, name FROM shared_row"
                      " ORDER BY kodi_table") == [("video", "actor", 1, "Kdev Actor"),
                                                  ("video", "genre", 1, "Drama")]
    assert rows(path, "SELECT kodi_db, item_id FROM item_map") == [("video", "i1")]
    assert primary_key(path, "shared_row") == ["kodi_db", "kodi_table", "row_id"]
    assert index_columns(path, "item_map_kodi") == ["kodi_db", "kodi_type", "kodi_id"]
    assert rows(path, "SELECT name FROM sqlite_master WHERE type='table'"
                      " AND name LIKE 'shared_row%'") == [("shared_row",)]


def test_v3_db_migrates_to_v4_and_changes_no_data(tmp_path):
    path = make_v3(tmp_path)
    before = {t: rows(path, "SELECT * FROM %s" % t)
              for t in ("connection", "item_map", "shared_row", "watermark", "failed_item")}
    before["connection"] = [r + ("",) for r in before["connection"]]    # the name column (0.3.2)
    store = SqliteMappingStore(str(path))
    try:
        assert store.meta_get("schema_version") == "4"
        assert store.connections() == [CONN] and store.choices() == [CHOICE]
        assert store.get_item(REF) == (KREF, "etag1")
    finally:
        store.close()
    assert before == {t: rows(path, "SELECT * FROM %s" % t) for t in before}
    assert primary_key(path, "shared_row") == ["kodi_db", "kodi_table", "row_id"]


def test_schema_4_db_without_a_name_column_gets_it_and_keeps_its_rows(tmp_path):
    path = make_v3(tmp_path)
    db = sqlite3.connect(str(path))
    db.execute("UPDATE meta SET value='4' WHERE key='schema_version'")   # 4 had no DDL
    db.commit()
    db.close()
    assert "name" not in columns(path, "connection")
    store = SqliteMappingStore(str(path))
    try:
        assert store.meta_get("schema_version") == "4"      # no number bump
        assert store.connections() == [CONN]
        assert store.connections()[0].name == ""
        store.save_connection(replace(CONN, name="Büro"))
        assert store.connections()[0].name == "Büro"
    finally:
        store.close()
    assert "name" in columns(path, "connection")
    SqliteMappingStore(str(path)).close()       # a second open adds nothing


def test_a_0_3_1_upsert_leaves_the_name_alone(tmp_path):
    path = make_v3(tmp_path)
    store = SqliteMappingStore(str(path))
    store.save_connection(replace(CONN, name="Büro"))
    store.close()
    db = sqlite3.connect(str(path))     # the column list 0.3.1 writes
    db.execute("INSERT INTO connection(id, server_id, server_url, server_name, user_id,"
               " user_name, verify_tls, device_id) VALUES('c1','s1','http://y','Srv2','u2',"
               "'bob',0,'dev2') ON CONFLICT(id) DO UPDATE SET server_id=excluded.server_id,"
               " server_url=excluded.server_url, server_name=excluded.server_name,"
               " user_id=excluded.user_id, user_name=excluded.user_name,"
               " verify_tls=excluded.verify_tls, device_id=excluded.device_id")
    db.commit()
    db.close()
    store = SqliteMappingStore(str(path))
    try:
        assert store.connections()[0].name == "Büro"
    finally:
        store.close()


def test_the_name_column_is_added_once_when_another_process_was_first(tmp_path, monkeypatch):
    path = make_v3(tmp_path)
    real = SqliteMappingStore._add_connection_name
    other = sqlite3.connect(str(path), isolation_level=None)

    def late(self):
        # the other process adds the column after this one's first look, before its lock
        other.execute("ALTER TABLE connection ADD COLUMN name TEXT NOT NULL DEFAULT ''")
        other.close()
        real(self)
    monkeypatch.setattr(SqliteMappingStore, "_add_connection_name", late)
    store = SqliteMappingStore(str(path))
    store.close()
    assert columns(path, "connection").count("name") == 1


def test_fresh_db_runs_the_migration_path(tmp_path, monkeypatch):
    ran = []

    class Recording(dict):
        def __getitem__(self, version):
            ran.append(version)
            return dict.__getitem__(self, version)

    monkeypatch.setattr(store_mod, "_MIGRATIONS", Recording(store_mod._MIGRATIONS))
    path = tmp_path / "jellybear.db"
    store = SqliteMappingStore(str(path))
    try:
        assert store.meta_get("schema_version") == "4"
    finally:
        store.close()
    assert ran == [2, 3, 4]
    assert columns(path, "failed_item") == ["connection_id", "item_id", "error", "tries",
                                            "last_try", "name", "library_id"]
    assert columns(path, "queued_user_data") == ["connection_id", "item_id", "played",
                                                 "play_count", "queued_at"]
    db = sqlite3.connect(str(path))
    try:
        assert db.execute("SELECT 1 FROM sqlite_master WHERE type='index'"
                          " AND name='failed_item_library'").fetchone() is not None
    finally:
        db.close()
    assert columns(path, "shared_row") == ["kodi_db", "kodi_table", "row_id", "name"]
    assert columns(path, "item_map")[-1] == "kodi_db"
    assert primary_key(path, "shared_row") == ["kodi_db", "kodi_table", "row_id"]
    assert index_columns(path, "item_map_kodi") == ["kodi_db", "kodi_type", "kodi_id"]


@pytest.mark.parametrize("make", [make_v1, make_v2])
def test_two_openers_migrate_once(tmp_path, make):
    path = str(make(tmp_path))
    barrier = threading.Barrier(2, timeout=5)
    seen, errors = [], []

    def open_it():
        try:
            barrier.wait()
            s = SqliteMappingStore(path)
            seen.append(s.meta_get("schema_version"))
            s.close()
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=open_it) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert errors == []
    assert seen == ["4", "4"]
    assert columns(path, "failed_item").count("name") == 1
    assert columns(path, "item_map").count("kodi_db") == 1
    assert rows(path, "SELECT kodi_db, kodi_table, row_id FROM shared_row"
                      " WHERE kodi_table='genre'") == [("video", "genre", 1)]


def test_newer_schema_closes_handle_and_raises(tmp_path, monkeypatch):
    path = str(tmp_path / "jellybear.db")
    s = SqliteMappingStore(path)
    s.meta_set("schema_version", str(store_mod.SCHEMA_VERSION + 1))
    s.close()
    opened = []
    connect = sqlite3.connect

    def recording(*a, **kw):
        opened.append(connect(*a, **kw))
        return opened[-1]

    monkeypatch.setattr(sqlite3, "connect", recording)
    with pytest.raises(MappingTooNew):
        SqliteMappingStore(path)
    monkeypatch.undo()
    with pytest.raises(sqlite3.ProgrammingError):     # closed, not left open
        opened[0].execute("SELECT 1")
    writer = sqlite3.connect(path, timeout=0, isolation_level=None)
    try:
        writer.execute("BEGIN EXCLUSIVE")
        writer.execute("ROLLBACK")
    finally:
        writer.close()
