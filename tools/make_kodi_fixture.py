#!/usr/bin/env python3
"""Copy the schema of a Kodi video DB, plus version and videoversiontype rows.

Usage: make_kodi_fixture.py SRC.db OUT.db
       make_kodi_fixture.py --music SRC.db OUT.db

SRC is only read, through a private copy, so a live DB (with -wal/-shm) is
never opened in place. Output is deterministic: DDL in rowid order of
sqlite_master, no media rows, no personal data.

--music copies a Kodi music DB: the schema, the rows of version, role and
versiontagscan, and the artist row idArtist = 1 ([Missing Tag]). SRC is read
through an sqlite backup from a read-only connection (pool templates are in
WAL mode; stop Kodi first when SRC is a worker's DB).
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile

KEEP_ROWS = ("version", "videoversiontype")
MUSIC_ROWS = (("version", ""), ("role", ""), ("versiontagscan", ""),
              ("artist", " WHERE idArtist = 1"))


def _copy_source(src: str, workdir: str) -> str:
    dst = os.path.join(workdir, os.path.basename(src))
    shutil.copyfile(src, dst)
    for suffix in ("-wal", "-shm"):
        if os.path.exists(src + suffix):
            shutil.copyfile(src + suffix, dst + suffix)
    return dst


def _backup_source(src: str, workdir: str) -> str:
    dst = os.path.join(workdir, os.path.basename(src))
    s, d = sqlite3.connect("file:%s?mode=ro" % src, uri=True), sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()
    return dst


def make_fixture(src: str, out: str, music: bool = False) -> None:
    if os.path.exists(out):
        os.remove(out)
    keep = MUSIC_ROWS if music else tuple((t, "") for t in KEEP_ROWS)
    with tempfile.TemporaryDirectory() as work:
        copy = (_backup_source if music else _copy_source)(src, work)
        s = sqlite3.connect(copy)
        try:
            ddl = s.execute(
                "SELECT type, name, sql FROM sqlite_master "
                "WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
                "ORDER BY rowid"
            ).fetchall()
            o = sqlite3.connect(out)
            try:
                # tables first so indexes, triggers and views find them
                order = {"table": 0, "index": 1, "view": 2, "trigger": 3}
                ddl = sorted(ddl, key=lambda r: order.get(r[0], 9))
                for _t, _n, sql in (r for r in ddl if r[0] != "trigger"):
                    o.execute(sql)
                for table, where in keep:
                    rows = s.execute("SELECT * FROM %s%s ORDER BY 1" % (table, where)).fetchall()
                    if rows:
                        marks = ",".join("?" * len(rows[0]))
                        o.executemany("INSERT INTO %s VALUES (%s)" % (table, marks), rows)
                # triggers after the rows: the music DB's tgrInsertArtist would stamp
                # artist 1 with the time of this run
                for _t, _n, sql in (r for r in ddl if r[0] == "trigger"):
                    o.execute(sql)
                o.commit()
                o.execute("PRAGMA journal_mode=DELETE")
                o.execute("VACUUM")
            finally:
                o.close()
        finally:
            s.close()


def main(argv) -> int:
    args = argv[1:]
    music = args[:1] == ["--music"]
    if music:
        args = args[1:]
    if len(args) != 2:
        sys.stderr.write(__doc__)
        return 2
    make_fixture(args[0], args[1], music)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
