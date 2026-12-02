import os
import sqlite3
import time

import pytest

from jfk_helpers import add_rows, make_jellyfin_db, row, write_settings
from jellybear.adapters.jellyfin_kodi.source import JellyfinKodiSource
from jellybear.domain.jellyfin_kodi import JfkMissing, JfkUnreadable

ALL = [
    row("a1", "artist", 1), row("a2", "album", 2, parent_id=None), row("a3", "song", 3, 0, 9, 2),
    row("b1", "set", 4), row("b2", "musicvideo", 6, 50, 51), row("b3", "movie", 5, 60, 61, 4),
    row("c1", "tvshow", 7, None, 71), row("c2", "season", 8, None, None, 7),
    row("c3", "episode", 9, 90, 91, 8),
]


@pytest.fixture
def paths(tmp_path):
    db_dir = tmp_path / "Database"
    db_dir.mkdir()
    return str(db_dir), str(tmp_path / "addon_data")


def source(paths, addon=False, enabled=None):
    on = addon if enabled is None else enabled
    return JellyfinKodiSource(paths[0], paths[1], lambda _id: addon, lambda _id: on)


def db_file(paths):
    return os.path.join(paths[0], "jellyfin.db")


def test_rows_in_removal_order(paths):
    make_jellyfin_db(db_file(paths), ALL)
    got = source(paths).rows()
    assert [r.media_type for r in got] == [
        "episode", "season", "tvshow", "movie", "musicvideo", "set", "song", "album", "artist"]
    tv = [r for r in got if r.media_type == "tvshow"][0]
    assert tv.file_id is None and tv.path_id == 71
    assert [r.kodi_db for r in got] == ["video"] * 6 + ["music"] * 3
    assert [r for r in got if r.media_type == "episode"][0].parent_id == 8


def test_pooled_show_listed_once(paths):
    make_jellyfin_db(db_file(paths), [row("x1", "tvshow", 7), row("x2", "tvshow", 7)])
    got = source(paths).rows()
    assert [(r.jellyfin_id, r.kodi_id) for r in got] == [("x1", 7)]


def test_rows_sharing_a_kodi_id_are_all_tried(paths):
    make_jellyfin_db(db_file(paths), [row("x1", "movie", 5, 60, 61), row("x2", "movie", 5, 70, 61)])
    got = source(paths).rows()
    assert sorted((r.jellyfin_id, r.file_id) for r in got) == [("x1", 60), ("x2", 70)]


def test_unknown_media_types_dropped(paths):
    make_jellyfin_db(db_file(paths), [row("x1", "photo", 1), row("x2", "movie", 2)])
    assert [r.media_type for r in source(paths).rows()] == ["movie"]


def test_legacy_columns_are_optional(paths):
    make_jellyfin_db(db_file(paths), ALL, legacy=True)
    assert len(source(paths).rows()) == 9
    assert source(paths).fingerprint()


def test_missing_column_raises_unreadable(paths):
    conn = sqlite3.connect(db_file(paths))
    conn.execute("CREATE TABLE jellyfin(jellyfin_id TEXT, media_type TEXT, kodi_id INTEGER, "
                 "kodi_pathid INTEGER, parent_id INTEGER)")
    conn.commit()
    conn.close()
    with pytest.raises(JfkUnreadable):
        source(paths).rows()
    with pytest.raises(JfkUnreadable):
        source(paths).fingerprint()


def test_missing_table_or_file_raises_unreadable(paths):
    with pytest.raises(JfkUnreadable):
        source(paths).rows()
    sqlite3.connect(db_file(paths)).close()
    with pytest.raises(JfkUnreadable):
        source(paths).rows()


def test_locked_db_raises_unreadable(paths):
    make_jellyfin_db(db_file(paths), ALL)
    other = sqlite3.connect(db_file(paths), isolation_level=None)
    other.execute("PRAGMA journal_mode=DELETE")
    other.execute("BEGIN EXCLUSIVE")
    try:
        start = time.monotonic()
        with pytest.raises(JfkUnreadable):
            source(paths).rows()
        assert time.monotonic() - start < 3
    finally:
        other.execute("ROLLBACK")
        other.close()


def snapshot(paths):
    st = os.stat(db_file(paths))
    return open(db_file(paths), "rb").read(), st.st_mtime_ns


def test_read_only(paths):
    make_jellyfin_db(db_file(paths), ALL)
    before = snapshot(paths)
    src = source(paths)
    assert len(src.rows()) == 9
    src.fingerprint()
    assert snapshot(paths) == before
    # a read-only WAL open may leave -wal/-shm files (SQLite behaviour, acceptable)
    assert not os.path.exists(db_file(paths) + "-journal")


def test_wal_content_is_seen(paths):
    make_jellyfin_db(db_file(paths), ALL)
    writer = sqlite3.connect(db_file(paths))
    writer.execute("PRAGMA wal_autocheckpoint=0")
    add_rows(writer, [row("w1", "movie", 99, 1, 2)])
    try:
        assert os.path.getsize(db_file(paths) + "-wal") > 0
        assert 99 in [r.kodi_id for r in source(paths).rows()]
    finally:
        writer.close()


def test_fingerprint_changes_with_rows(paths):
    make_jellyfin_db(db_file(paths), ALL)
    src = source(paths)
    first = src.fingerprint()
    assert src.fingerprint() == first
    conn = sqlite3.connect(db_file(paths))
    add_rows(conn, [row("n1", "movie", 50, 1, 2)])
    conn.close()
    assert src.fingerprint() != first


def test_found_by_db_or_addon(paths):
    assert not source(paths).found()
    assert source(paths, addon=True).found()
    assert source(paths, addon=True).enabled()
    make_jellyfin_db(db_file(paths), [])
    assert source(paths).found()
    assert not source(paths).enabled()


def test_disabled_addon_is_found_but_not_enabled(paths):
    # System.HasAddon is true for an installed, disabled add-on
    disabled = source(paths, addon=True, enabled=False)
    assert disabled.found()
    assert not disabled.enabled()


def test_settings_values(paths):
    write_settings(paths[1], server="http://jf:8096", username="tester", direct="1")
    src = source(paths)
    assert src.direct_paths()
    write_settings(paths[1], server="x", username="y", direct="0")
    assert not src.direct_paths()


def test_missing_settings_are_empty(paths):
    src = source(paths)
    assert not src.direct_paths()
    os.makedirs(paths[1])
    with open(os.path.join(paths[1], "settings.xml"), "w") as f:
        f.write("<settings><oops")
    assert not src.direct_paths()


def test_fingerprint_sees_an_uncheckpointed_update(paths):
    make_jellyfin_db(db_file(paths), ALL)
    src = source(paths)
    first = src.fingerprint()
    assert src.fingerprint() == first
    writer = sqlite3.connect(db_file(paths))
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("UPDATE jellyfin SET kodi_id = 77 WHERE jellyfin_id = 'b3'")
    writer.commit()
    try:
        assert os.path.getsize(db_file(paths) + "-wal") > 0
        assert src.fingerprint() != first
    finally:
        writer.close()


def raw_insert(paths, jid, media_type, kodi_id, file_id=None):
    conn = sqlite3.connect(db_file(paths))
    conn.execute("INSERT INTO jellyfin(jellyfin_id, media_type, kodi_id, kodi_fileid) "
                 "VALUES (?,?,?,?)", (jid, media_type, kodi_id, file_id))
    conn.commit()
    conn.close()


def test_null_kodi_id_row_is_not_returned(paths):
    make_jellyfin_db(db_file(paths), [row("ok", "movie", 1, 2, 3)])
    raw_insert(paths, "nul", "movie", None)
    assert [r.jellyfin_id for r in source(paths).rows()] == ["ok"]


def test_malformed_row_is_skipped_not_fatal(paths):
    make_jellyfin_db(db_file(paths), [row("ok", "movie", 1, 2, 3)])
    raw_insert(paths, "bad1", "movie", "abc")
    raw_insert(paths, "bad2", "movie", 5, "x1")
    assert [r.jellyfin_id for r in source(paths).rows()] == ["ok"]


def test_no_jellyfin_db_is_missing_not_just_unreadable(paths):
    for read in (source(paths).rows, source(paths).fingerprint):
        with pytest.raises(JfkMissing):
            read()
    sqlite3.connect(db_file(paths)).close()     # a file without the table stays unreadable
    with pytest.raises(JfkUnreadable) as caught:
        source(paths).rows()
    assert not isinstance(caught.value, JfkMissing)
