import hashlib
import os
import shutil
import sqlite3

import pytest

from jellybear.adapters.kodi_db.locate import kodi_major, video_db_path
from jellybear.adapters.kodi_db.schema import (REQUIRED_VIDEO, SchemaProfile, _version, check,
                                               detect, open_checked)
from jellybear.domain.errors import SchemaMismatch
from jellybear.ports.library_store import StoreBusy

FIXTURES = os.path.join(os.path.dirname(__file__), "..", "fixtures", "kodi_db")


def copy_fixture(name, tmp_path):
    dst = str(tmp_path / name)
    shutil.copyfile(os.path.join(FIXTURES, name), dst)
    return dst


def sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def drop_column(db, table, column):
    c = sqlite3.connect(db)
    c.execute("ALTER TABLE %s DROP COLUMN %s" % (table, column))
    c.commit()
    c.close()


def set_version(db, v):
    c = sqlite3.connect(db)
    c.execute("UPDATE version SET idVersion = ?", (v,))
    c.commit()
    c.close()


@pytest.fixture(params=["MyVideos131.db", "MyVideos150.db"])
def fixture_db(request):
    return request.param, os.path.join(FIXTURES, request.param)


@pytest.mark.parametrize("name,family,itype", [
    ("MyVideos131.db", "kodi21", (0, 1)),
    ("MyVideos150.db", "kodi22", (1, 2)),
])
def test_detect_families(name, family, itype):
    conn = sqlite3.connect(os.path.join(FIXTURES, name))
    p = detect(conn)
    assert (p.family, (p.itemtype_version, p.itemtype_extra)) == (family, itype)
    assert p.version == int(name[8:11])
    assert "premiered" in p.columns["movie"]
    assert check(conn, p) == []


def test_fixtures_hold_no_media(fixture_db):
    _, path = fixture_db
    conn = sqlite3.connect(path)
    for table in ("movie", "tvshow", "episode", "musicvideo", "files", "path", "actor", "art", "sets",
                  "streamdetails", "bookmark", "videoversion", "uniqueid", "rating"):
        assert conn.execute("SELECT count(*) FROM %s" % table).fetchone()[0] == 0, table
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    filled = {n for n in names
              if conn.execute('SELECT count(*) FROM "%s"' % n).fetchone()[0]}
    assert filled <= {"version", "videoversiontype"}


def test_every_required_table_exists_in_both_fixtures(fixture_db):
    _, path = fixture_db
    conn = sqlite3.connect(path)
    assert check(conn, detect(conn)) == []
    assert all(REQUIRED_VIDEO[t] for t in REQUIRED_VIDEO)


def test_missing_column_is_reported_and_nothing_written(tmp_path):
    db = copy_fixture("MyVideos150.db", tmp_path)
    drop_column(db, "movie", "premiered")
    before = sha256(db)
    with pytest.raises(SchemaMismatch) as e:
        open_checked(db)
    assert "movie.premiered" in e.value.missing
    assert sha256(db) == before
    assert sorted(os.listdir(str(tmp_path))) == ["MyVideos150.db"]


def test_open_checked_returns_connection_and_profile(tmp_path):
    db = copy_fixture("MyVideos131.db", tmp_path)
    conn, profile = open_checked(db)
    try:
        assert profile.family == "kodi21"
        assert conn.execute("SELECT idVersion FROM version").fetchone()[0] == 131
    finally:
        conn.close()


def test_unknown_version_is_a_mismatch(tmp_path):
    db = copy_fixture("MyVideos150.db", tmp_path)
    for tested in (150, 151):           # 22.0rc2, master
        set_version(db, tested)
        conn, profile = open_checked(db)
        conn.close()
        assert profile.family == "kodi22" and profile.version == tested
    # above the newest tested database: Jellybear does not know that Kodi yet
    for later in (152, 200):
        set_version(db, later)
        with pytest.raises(SchemaMismatch) as e:
            open_checked(db)
        assert e.value.missing == ["version %d" % later]
    set_version(db, 143)
    conn, profile = open_checked(db)
    conn.close()
    assert profile.family == "kodi22" and profile.version == 143
    set_version(db, 120)
    with pytest.raises(SchemaMismatch) as e:
        open_checked(db)
    assert e.value.missing == ["version 120"]
    set_version(db, 142)
    with pytest.raises(SchemaMismatch):
        open_checked(db)


def locked(db):
    """A second connection holding the write lock, as Kodi's clean or another add-on's
    commit does: readers get "database is locked"."""
    holder = sqlite3.connect(db, isolation_level=None)
    holder.execute("BEGIN EXCLUSIVE")
    return holder


def test_a_locked_db_is_busy_not_unknown(tmp_path):
    db = copy_fixture("MyVideos131.db", tmp_path)
    holder = locked(db)
    try:
        with pytest.raises(StoreBusy):
            open_checked(db, timeout=0)
    finally:
        holder.rollback()
        holder.close()
    conn, profile = open_checked(db, timeout=0)     # free again: the gate passes
    conn.close()
    assert profile.version == 131


def test_a_lock_between_the_version_and_the_columns_is_busy(tmp_path):
    db = copy_fixture("MyVideos131.db", tmp_path)
    probe = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=0)
    try:
        assert _version(probe) == 131
        holder = locked(db)
        try:
            with pytest.raises(StoreBusy):
                check(probe, SchemaProfile("kodi21", 131, 0, 1))    # reads the columns now
        finally:
            holder.close()
    finally:
        probe.close()


def test_locate_picks_the_db_of_the_running_kodi_and_ignores_wal(tmp_path):
    for n in ("MyVideos119.db", "MyVideos131.db", "MyVideos99.db", "MyVideos150.db-wal",
              "MyVideos160.db-shm", "MyVideos170.db-journal", "MyMusic83.db", "Other.db"):
        (tmp_path / n).write_bytes(b"")
    assert video_db_path(str(tmp_path), 21) == str(tmp_path / "MyVideos131.db")
    (tmp_path / "MyVideos150.db").write_bytes(b"")
    # Kodi 21 keeps using 131 next to a newer DB that a Kodi 22 test run left behind
    assert video_db_path(str(tmp_path), 21) == str(tmp_path / "MyVideos131.db")
    assert video_db_path(str(tmp_path), 22) == str(tmp_path / "MyVideos150.db")
    (tmp_path / "MyVideos143.db").write_bytes(b"")
    assert video_db_path(str(tmp_path), 22) == str(tmp_path / "MyVideos150.db")


def test_locate_writes_only_for_the_tested_kodi_majors(tmp_path):
    for n in ("MyVideos131.db", "MyVideos150.db", "MyVideos151.db", "MyVideos160.db"):
        (tmp_path / n).write_bytes(b"")
    # Kodi 22 takes the newest tested database, not one a later Kodi left behind
    assert video_db_path(str(tmp_path), 22) == str(tmp_path / "MyVideos151.db")
    # a later major is not known yet, whatever databases lie there
    with pytest.raises(SchemaMismatch) as e:
        video_db_path(str(tmp_path), 23)
    assert e.value.missing == ["MyVideos for Kodi 23"]
    (tmp_path / "MyVideos150.db").unlink()
    (tmp_path / "MyVideos151.db").unlink()
    with pytest.raises(SchemaMismatch) as e:
        video_db_path(str(tmp_path), 22)
    assert e.value.missing == ["MyVideos143-151 for Kodi 22"]


def test_locate_without_a_db_of_this_kodi_is_a_schema_mismatch(tmp_path):
    (tmp_path / "MyVideos131.db").write_bytes(b"")
    with pytest.raises(SchemaMismatch) as e:
        video_db_path(str(tmp_path), 22)
    assert e.value.missing == ["MyVideos143-151 for Kodi 22"]
    (tmp_path / "MyVideos150.db").write_bytes(b"")
    (tmp_path / "MyVideos131.db").unlink()
    with pytest.raises(SchemaMismatch) as e:
        video_db_path(str(tmp_path), 21)
    assert e.value.missing == ["MyVideos131 for Kodi 21"]
    for major in (20, None):
        with pytest.raises(SchemaMismatch):
            video_db_path(str(tmp_path), major)


@pytest.mark.parametrize("label, major", [
    ("21.2 (21.2.0) Git:20250105-00000000", 21), ("22.0-ALPHA3 (21.90.803) Git:x", 22),
    ("", None), ("Kodi", None)])
def test_kodi_major_from_build_version(label, major):
    assert kodi_major(label) == major


def test_locate_without_db_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        video_db_path(str(tmp_path), 21)
    assert os.listdir(str(tmp_path)) == []


def _written_columns():
    """(table, column) for every INSERT column list and UPDATE SET in sql_video.py."""
    import re

    from jellybear.adapters.kodi_db import sql_video

    out = set()
    for name, sql in vars(sql_video).items():
        if name.startswith("_") or not isinstance(sql, str):
            continue
        tables_for = {"{LinkType}": ("director_link", "writer_link")}
        for table, cols in re.findall(r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+([\w.{}]+)\s*\(([^)]*)\)",
                                      sql):
            for t in tables_for.get(table, (table,)):
                out.update((t, c.strip()) for c in cols.split(","))
        for table, sets in re.findall(r"UPDATE\s+(\w+)\s+SET\s+(.*?)\s+WHERE", sql, re.S):
            out.update((table, a.split("=")[0].strip()) for a in sets.split(","))
    return {(t, c) for t, c in out if not t.startswith("jb.")}


def test_every_written_column_is_gated():
    from jellybear.adapters.kodi_db.schema import OPTIONAL_VIDEO

    written = _written_columns()
    assert ("movie", "c00") in written and ("streamdetails", "strHdrDetail") in written
    allowed = {(t, c) for t, cs in REQUIRED_VIDEO.items() for c in cs}
    allowed |= {(t, c) for t, cs in OPTIONAL_VIDEO.items() for c in cs}
    assert sorted(written - allowed) == []


def test_musicvideo_columns_are_gated():
    # the columns of VIDEODB_ID_MUSICVIDEO_* that the writer fills; c13 is gated, not written
    assert set(REQUIRED_VIDEO["musicvideo"]) >= {
        "idMVideo", "idFile", "c00", "c04", "c05", "c06", "c08", "c09", "c10", "c11", "c12",
        "c13", "c14", "c15", "premiered"}
    written = {c for t, c in _written_columns() if t == "musicvideo"}
    assert written >= {"c00", "c09", "c10", "c12", "c14", "c15", "premiered"}
    assert "c13" not in written


def test_optional_kodi22_columns_recorded_in_150_absent_in_131():
    from jellybear.adapters.kodi_db.schema import OPTIONAL_VIDEO

    p131 = detect(sqlite3.connect(os.path.join(FIXTURES, "MyVideos131.db")))
    p150 = detect(sqlite3.connect(os.path.join(FIXTURES, "MyVideos150.db")))
    for table, cols in OPTIONAL_VIDEO.items():
        assert not set(cols) & set(REQUIRED_VIDEO.get(table, ())), table
        for col in cols:
            assert col in p150.columns[table], (table, col)
            assert col not in p131.columns[table], (table, col)
