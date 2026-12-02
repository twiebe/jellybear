"""Jellybear's music writer never changes rows of other sources."""
import dataclasses
import os
import shutil
import sqlite3

import pytest

from foreign_music_rows import JF_ARTIST, LOCAL_ARTIST, LOCAL_GENRE, foreign_hash, populate
from jellybear.adapters.kodi_db.schema_music import open_music_checked
from jellybear.domain.errors import ItemError, SchemaMismatch
from jellybear.domain.model import ItemRef
from kodi_music_helpers import (  # noqa: F401  (music_db is a fixture)
    FIXTURES, NO_USER_DATA, album, artist, count, music_db, rows, song,
)

CID = "0123456789abcdef0123456789abcdef"
_ORDER = {"song": 0, "album": 1, "artist": 2}


def _items():
    """Artists (one of them the foreign one, by name), an album with songs that share the
    foreign genre and artist, a song with an album of its own."""
    return [
        artist("ar1", "Kdev Artist", cid=CID),
        artist("ar2", LOCAL_ARTIST, cid=CID),
        album("al1", "Kdev Album", artists=("Kdev Artist", LOCAL_ARTIST), cid=CID,
              genres=(LOCAL_GENRE, "Own Genre")),
        song("so1", "One", 1, "al1", cid=CID, artists=("Kdev Artist", JF_ARTIST),
             genres=(LOCAL_GENRE,)),
        song("so2", "Two", 2, "al1", cid=CID, artists=(LOCAL_ARTIST, "Guest"),
             genres=("Own Genre",)),
        song("so3", "Lonely", album_id=None, cid=CID, artists=("Solo",), album_artists=()),
    ]


def _sync(db, items):
    """Each item in its own transaction, the mapping after the commit (R9)."""
    for item in items:
        existing = db.krefs.get(item.ref.item_id)
        parent = db.krefs.get(item.album_id) if item.album_id else None
        with db.store.transaction() as tx:
            kref = tx.upsert(item, existing, parent)
        db.mapping.put_item(item.ref, item.library_id, kref, item.etag, NO_USER_DATA,
                            kodi_db="music")
        db.krefs[item.ref.item_id] = kref


def _remove(db, item_ids):
    """Remove mapped items; the mapping goes after the commit, extras mapped back."""
    gone, extras = [], []
    with db.store.transaction() as tx:
        for item_id in item_ids:
            kref = db.krefs[item_id]
            with tx.item(item_id):
                if tx.exists(kref):
                    extras.extend(tx.remove(kref))
            gone.append(ItemRef(CID, item_id))
    for kref in extras:
        ref = db.mapping.ref_for_kodi(kref.kodi_type, kref.kodi_id)
        if ref is not None:
            gone.append(ref)
    for ref in gone:
        db.mapping.drop_item(ref)
        db.krefs.pop(ref.item_id, None)


def _assert_nothing_of_ours(conn):
    assert count(conn, "path", "strPath LIKE 'plugin://plugin.video.jellybear/%'") == 0
    assert conn.execute("SELECT count(*) FROM jb.shared_row WHERE kodi_db = 'music'"
                        ).fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM jb.item_map").fetchone()[0] == 0
    for name in ("Kdev Artist", "Guest", "Solo"):
        assert count(conn, "artist", "strArtist = ?", (name,)) == 0
    assert count(conn, "genre", "strGenre = 'Own Genre'") == 0
    assert count(conn, "album", "strAlbum IN ('Kdev Album', 'Lonely')") == 0


@pytest.fixture
def db(music_db):
    populate(music_db.conn)
    music_db.krefs = {}
    return music_db


def test_foreign_hash_sees_changes(db):
    conn = db.conn
    before = foreign_hash(conn)
    _sync(db, _items())
    assert foreign_hash(conn) == before
    for sql in ("UPDATE artist SET strBiography = 'x' WHERE strArtist = '%s'" % LOCAL_ARTIST,
                "DELETE FROM art WHERE media_type = 'artist'",
                "DELETE FROM song_genre WHERE idSong IN (SELECT idSong FROM song"
                " WHERE strTitle = 'Midnight Run')",
                "DELETE FROM album_artist WHERE strArtist = '%s'" % JF_ARTIST,
                "UPDATE path SET strHash = 'x' WHERE strPath LIKE 'http%'",
                "UPDATE song SET iTimesPlayed = 9 WHERE strTitle = 'Jf Song'",
                "DELETE FROM jb.shared_row WHERE kodi_db = 'video'"):
        conn.execute("SAVEPOINT probe")
        conn.execute(sql)
        assert foreign_hash(conn) != before, sql
        conn.execute("ROLLBACK TO probe")
        conn.execute("RELEASE probe")
    assert foreign_hash(conn) == before


def test_first_sync_update_remove_keep_foreign_rows(db):
    conn = db.conn
    before = foreign_hash(conn)
    items = _items()
    _sync(db, items)
    assert foreign_hash(conn) == before
    # the foreign artist and genre are linked, not written
    assert rows(conn, "SELECT strBiography FROM artist WHERE strArtist = ?",
                (LOCAL_ARTIST,)) == [("Their biography.",)]
    changes = {"ar2": {"plot": "Ours now?", "etag": "e2"},
               "al1": {"title": "Renamed Album", "genres": ("Other Genre",), "etag": "e2"},
               "so1": {"artists": (LOCAL_ARTIST,), "genres": ("Other Genre",), "etag": "e2"},
               "so3": {"title": "Renamed Single", "etag": "e2"}}
    _sync(db, [dataclasses.replace(i, **changes.get(i.ref.item_id, {})) for i in items])
    assert foreign_hash(conn) == before
    _remove(db, ["so1", "so3"])
    assert foreign_hash(conn) == before
    _remove(db, ["al1", "ar1", "ar2"])
    assert foreign_hash(conn) == before
    _assert_nothing_of_ours(conn)
    assert count(conn, "genre", "strGenre = 'Other Genre'") == 0


def test_rebuild_of_a_connection_keeps_foreign_rows(db):
    conn = db.conn
    before = foreign_hash(conn)
    _sync(db, _items())
    with db.store.reading() as reader:
        found = reader.own_rows(CID)
    # our mapped artist is listed last; the foreign one it maps by name is not
    assert [k.kodi_type for k in found][-1] == "artist"
    assert [k for k in found if k.kodi_type == "artist"] == [db.krefs["ar1"]]
    mapped = [k for k in db.krefs.values() if k.kodi_type == "artist"]
    todo = sorted(set(found) | set(mapped), key=lambda k: (_ORDER[k.kodi_type], k.kodi_id))
    for start in range(0, len(todo), 2):
        gone, extras = [], []
        with db.store.transaction() as tx:
            for kref in todo[start:start + 2]:
                try:
                    with tx.item("%s %d" % (kref.kodi_type, kref.kodi_id)):
                        if tx.exists(kref):
                            extras.extend(tx.remove(kref))
                except ItemError:
                    continue
                gone.append(kref)
        for kref in gone + extras:
            ref = db.mapping.ref_for_kodi(kref.kodi_type, kref.kodi_id)
            if ref is not None and ref.connection_id == CID:
                db.mapping.drop_item(ref)
        assert foreign_hash(conn) == before
    _assert_nothing_of_ours(conn)
    with db.store.reading() as reader:
        assert reader.own_rows(CID) == [] and reader.own_connection_ids() == []


def test_unknown_schema_leaves_the_file_byte_equal(tmp_path):
    for name in ("MyMusic83.db", "MyMusic84.db"):
        path = str(tmp_path / name)
        shutil.copyfile(os.path.join(FIXTURES, name), path)
        c = sqlite3.connect(path)
        c.execute("ATTACH DATABASE ? AS jb", (str(tmp_path / (name + ".jb")),))
        c.execute("CREATE TABLE jb.shared_row(kodi_db, kodi_table, row_id, name)")
        populate(c)
        for (view,) in c.execute("SELECT name FROM sqlite_master WHERE type = 'view'"
                                 ).fetchall():
            c.execute('DROP VIEW "%s"' % view)
        c.execute("ALTER TABLE album DROP COLUMN strReview")
        c.commit()
        c.close()
        with open(path, "rb") as fh:
            data = fh.read()
        names = sorted(os.listdir(str(tmp_path)))
        with pytest.raises(SchemaMismatch) as exc:
            open_music_checked(path)
        assert exc.value.missing == ["album.strReview"]
        with open(path, "rb") as fh:
            assert fh.read() == data
        assert sorted(os.listdir(str(tmp_path))) == names
