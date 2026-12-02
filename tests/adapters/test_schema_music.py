"""Music DB locator and schema gate."""
import re
import shutil
import sqlite3
from pathlib import Path

import pytest

from jellybear.adapters.kodi_db import schema_music
from jellybear.adapters.kodi_db.locate import music_db_path
from jellybear.adapters.kodi_db.schema_music import REQUIRED_MUSIC, open_music_checked
from jellybear.domain.errors import SchemaMismatch
from jellybear.ports.library_store import StoreBusy

FIXTURES = Path(__file__).parent.parent / "fixtures" / "kodi_db"


def _touch(tmp_path, *names):
    for n in names:
        (tmp_path / n).write_bytes(b"")


def test_kodi21_takes_mymusic83_only(tmp_path):
    _touch(tmp_path, "MyMusic83.db", "MyMusic84.db")
    assert music_db_path(str(tmp_path), 21) == str(tmp_path / "MyMusic83.db")
    _touch(tmp_path, "MyMusic83.db-wal", "MyMusic83.db-shm")
    assert music_db_path(str(tmp_path), 21) == str(tmp_path / "MyMusic83.db")


def test_kodi21_without_83_is_refused(tmp_path):
    _touch(tmp_path, "MyMusic84.db")
    with pytest.raises(SchemaMismatch) as exc:
        music_db_path(str(tmp_path), 21)
    assert "MyMusic" in exc.value.missing[0]


def test_kodi22_takes_the_highest_of_84_and_85(tmp_path):
    _touch(tmp_path, "MyMusic83.db", "MyMusic84.db", "MyMusic85.db")
    assert music_db_path(str(tmp_path), 22) == str(tmp_path / "MyMusic85.db")
    other = tmp_path / "o"
    other.mkdir()
    _touch(other, "MyMusic84.db", "MyMusic86.db")
    assert music_db_path(str(other), 22) == str(other / "MyMusic84.db")


@pytest.mark.parametrize("major", [23, 20, None])
def test_other_majors_are_refused(tmp_path, major):
    _touch(tmp_path, "MyMusic83.db", "MyMusic85.db")
    with pytest.raises(SchemaMismatch) as exc:
        music_db_path(str(tmp_path), major)
    assert exc.value.missing[0].startswith("MyMusic for Kodi")


def test_no_music_db_is_file_not_found(tmp_path):
    _touch(tmp_path, "MyVideos131.db", "MyMusic83.db-wal")
    with pytest.raises(FileNotFoundError):
        music_db_path(str(tmp_path), 21)


@pytest.mark.parametrize("name,version", [("MyMusic83.db", 83), ("MyMusic84.db", 84)])
def test_both_fixtures_pass_the_gate(tmp_path, name, version):
    path = tmp_path / name
    shutil.copy(FIXTURES / name, path)
    conn, profile = open_music_checked(str(path))
    conn.close()
    assert profile.version == version
    assert "comment" in profile.columns["song"]


def _copy(tmp_path, name="MyMusic84.db"):
    path = tmp_path / name
    shutil.copy(FIXTURES / name, path)
    return path


def test_version_86_is_refused(tmp_path):
    path = _copy(tmp_path)
    c = sqlite3.connect(path)
    c.execute("UPDATE version SET idVersion = 86")
    c.commit()
    c.close()
    with pytest.raises(SchemaMismatch):
        open_music_checked(str(path))


def test_unknown_music_schema_is_refused(tmp_path):
    path = _copy(tmp_path)
    c = sqlite3.connect(path)
    for (view,) in c.execute("SELECT name FROM sqlite_master WHERE type = 'view'").fetchall():
        c.execute('DROP VIEW "%s"' % view)
    c.execute("ALTER TABLE song DROP COLUMN comment")
    c.commit()
    c.close()
    before = path.read_bytes()
    with pytest.raises(SchemaMismatch) as exc:
        open_music_checked(str(path))
    assert exc.value.missing == ["song.comment"]
    assert path.read_bytes() == before


def _written_columns(statements):
    """(table, column) for every INSERT column list and UPDATE SET in the SQL strings."""
    out = set()
    for sql in statements:
        for table, cols in re.findall(
                r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+([\w.]+)\s*\(([^)]*)\)", sql):
            out.update((table, c.strip()) for c in cols.split(","))
        for table, sets in re.findall(r"UPDATE\s+(\w+)\s+SET\s+(.*?)\s+WHERE", sql, re.S):
            out.update((table, a.split("=")[0].strip()) for a in sets.split(","))
    return {(t, c) for t, c in out if not t.startswith("jb.")}


def _missing(written):
    allowed = {(t, c) for t, cs in REQUIRED_MUSIC.items() for c in cs}
    return sorted(written - allowed)


def test_parser_finds_insert_and_update_columns():
    written = _written_columns([
        "INSERT INTO song (idSong, strTitle) VALUES (?, ?)",
        "UPDATE album SET strAlbum = ?, fRating = ? WHERE idAlbum = ?",
        "INSERT INTO jb.item_map (a) VALUES (?)",
    ])
    assert written == {("song", "idSong"), ("song", "strTitle"),
                       ("album", "strAlbum"), ("album", "fRating")}
    assert _missing(written) == []


def test_parser_reports_a_column_the_gate_lacks():
    written = _written_columns(["UPDATE song SET strTitle = ?, bogus = ? WHERE idSong = ?"])
    assert _missing(written) == [("song", "bogus")]


def test_every_written_column_is_required():
    from jellybear.adapters.kodi_db import sql_music

    statements = [v for k, v in vars(sql_music).items()
                  if not k.startswith("_") and isinstance(v, str)]
    written = _written_columns(statements)
    assert written, "the collector found no INSERT or UPDATE in sql_music"
    assert _missing(written) == []


def test_required_names_exist_in_both_fixtures():
    for name in ("MyMusic83.db", "MyMusic84.db"):
        c = sqlite3.connect("file:%s?mode=ro" % (FIXTURES / name), uri=True)
        cols = schema_music._columns(c)
        c.close()
        for table, names in REQUIRED_MUSIC.items():
            assert set(names) <= cols.get(table, frozenset()), (name, table)


def test_a_locked_music_db_is_busy_not_unknown(tmp_path):
    db = str(tmp_path / "MyMusic83.db")
    shutil.copyfile(str(FIXTURES / "MyMusic83.db"), db)
    holder = sqlite3.connect(db, isolation_level=None)
    holder.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(StoreBusy):
            open_music_checked(db, timeout=0)
    finally:
        holder.close()
    conn, profile = open_music_checked(db, timeout=0)
    conn.close()
    assert profile.version == 83
