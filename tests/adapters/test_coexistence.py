"""Jellybear's Kodi DB writer never changes rows of other sources."""
import dataclasses
import os
import shutil
from types import SimpleNamespace

import pytest

from foreign_rows import FOREIGN_SET, fingerprint, populate, populate_musicvideos
from jellybear.adapters.kodi_db.schema import open_checked
from jellybear.adapters.kodi_db.video_writer import KodiVideoStore
from jellybear.adapters.mapping.store import SqliteMappingStore
from jellybear.domain.errors import SchemaMismatch
from jellybear.domain.model import ItemRef
from kodi_video_helpers import (
    FIXTURES, NO_USER_DATA, boxset, count, episode, movie, one, season, series,
)
from kodi_musicvideo_helpers import musicvideo
from shared_marks import is_marked, mark_shared

SCENARIOS = ["first_sync", "update", "remove", "remove_connection", "rebuild"]
CID = "c1"


@pytest.fixture(params=["MyVideos131.db", "MyVideos150.db"])
def kodi_db(request, tmp_path):
    path = str(tmp_path / request.param)
    shutil.copyfile(os.path.join(FIXTURES, request.param), path)
    jb_path = str(tmp_path / "jellybear.db")
    mapping = SqliteMappingStore(jb_path)
    conn, profile = open_checked(path)
    store = KodiVideoStore(conn, profile, jb_path)
    populate(conn, profile)
    populate_musicvideos(conn)
    yield SimpleNamespace(path=path, jb_path=jb_path, conn=conn, profile=profile,
                          mapping=mapping, store=store, krefs={})
    conn.close()
    mapping.close()


def put(db, item, kref):
    """Map the row after the commit (R9)."""
    db.mapping.put_item(item.ref, item.library_id, kref, item.etag, NO_USER_DATA,
                        kodi_db="video")
    db.krefs[item.ref.item_id] = kref


def sync(db, changes=None, cid=CID):
    """Upsert two movies, a show with two seasons, two boxsets and a music video."""
    changes = changes or {}
    store = db.store

    def up(item, parent=None, members=()):
        item = dataclasses.replace(item, **changes.get(item.ref.item_id, {}))
        existing = db.krefs.get(item.ref.item_id)
        with store.transaction() as tx:
            kref = tx.upsert(item, existing, parent, members=members)
        put(db, item, kref)
        return kref

    # shares genre Drama, studio, actor and the set name with the foreign rows
    m1 = up(movie("m1", cid, genres=("Drama", "Kdev Genre")))
    m2 = up(movie("m2", cid, title="Second", studios=("Own Studio",)))
    show = up(series("s1", cid))
    s1 = up(season("se1", 1, "s1", cid), parent=show)
    s2 = up(season("se2", 2, "s1", cid), parent=show)
    up(episode("e1", 1, 1, "s1", "se1", cid), parent=s1)
    up(episode("e2", 1, 2, "s1", "se1", cid), parent=s1)
    up(episode("e3", 2, 1, "s1", "se2", cid), parent=s2)
    up(boxset("b1", FOREIGN_SET, cid), members=[m1])
    up(boxset("b2", "Kdev Saga", cid), members=[m2])
    # its artist shares the foreign artist's name; its director the foreign actor's
    up(musicvideo("mv1", cid, genres=("Drama",)))


def drop(db, item_ids):
    for item_id in item_ids:
        db.mapping.drop_item(ItemRef(CID, item_id))
        db.krefs.pop(item_id, None)


def remove(db):
    """Remove one movie, the boxsets, the series with its children and the music video."""
    store, k = db.store, db.krefs
    kids = ["e1", "e2", "e3", "se1", "se2"]
    with store.transaction() as tx:
        gone = [tx.remove(k["m2"])]
        gone.append(tx.remove(k["b2"], children=[k["m2"]]))
        gone.append(tx.remove(k["b1"], children=[k["m1"]]))
        gone.append(tx.remove(k["s1"], children=[k[i] for i in kids]))
        gone.append(tx.remove(k["mv1"]))
    extra = [r for rows in gone for r in rows]
    drop(db, ["m2", "b2", "b1", "s1", "mv1"] + kids)
    for kref in extra:
        ref = db.mapping.ref_for_kodi(kref.kodi_type, kref.kodi_id)
        if ref is not None:
            db.mapping.drop_item(ref)
    with store.transaction() as tx:
        tx.remove(k["m1"])
    drop(db, ["m1"])


class NoSecrets:
    def ids(self):
        return []

    def forget(self, cid):
        pass


class NoSignal:
    def batch_written(self):
        pass


def rebuild_service(db, scenario):
    from jellybear.app.rebuild_service import RebuildService
    service = RebuildService(db.store, db.mapping, NoSecrets(), NoSignal())
    if scenario == "rebuild":
        service.rebuild(CID)
    else:
        service.remove_rows(CID)
        db.mapping.remove_connection(CID)


def run(db, scenario):
    if scenario == "first_sync":
        sync(db)
    elif scenario == "update":
        sync(db)
        sync(db, {"m1": {"title": "Renamed", "etag": "e2", "plot": "New", "genres": ("Horror",)},
                  "s1": {"plot": "Changed show", "etag": "e2"},
                  "e1": {"title": "New title", "etag": "e2"},
                  "b1": {"plot": "Other"},
                  "mv1": {"title": "Renamed clip", "etag": "e2", "album": "Other",
                          "genres": ("Horror",)}})
    elif scenario == "remove":
        sync(db)
        remove(db)
    else:  # remove_connection, rebuild
        sync(db)
        rebuild_service(db, scenario)


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_foreign_rows_unchanged(kodi_db, scenario):
    assert scenario in SCENARIOS
    before = fingerprint(kodi_db.conn)
    run(kodi_db, scenario)
    assert fingerprint(kodi_db.conn) == before


def test_fingerprint_sees_a_changed_foreign_row(kodi_db):
    before = fingerprint(kodi_db.conn)
    kodi_db.conn.execute("UPDATE movie SET c01 = 'x' WHERE c00 = 'Local'")
    assert fingerprint(kodi_db.conn) != before


@pytest.mark.parametrize("sql", [
    "DELETE FROM actor_link WHERE media_type = 'movie'",
    "UPDATE sets SET strOverview = 'x'",
    "UPDATE path SET strContent = 'x' WHERE strPath = '/media/movies/'",
    "UPDATE art SET url = 'x' WHERE media_type = 'set'",
    "DELETE FROM art WHERE media_type = 'set'",
    "DELETE FROM actor_link WHERE media_type = 'episode'",
    "UPDATE episode SET c00 = 'x'",
    "DELETE FROM seasons",
    "DELETE FROM movielinktvshow",
    "UPDATE musicvideo SET c00 = 'x' WHERE c00 = 'Plex Clip'",
    "DELETE FROM actor_link WHERE media_type = 'musicvideo' AND role IS NULL",
    "UPDATE art SET url = 'x' WHERE media_type = 'actor'",
    "DELETE FROM bookmark",
])
def test_fingerprint_sees_more_changes(kodi_db, sql):
    sync(kodi_db)  # our rows exist; the foreign set is item_map-mapped but not ours
    before = fingerprint(kodi_db.conn)
    kodi_db.conn.execute(sql)
    assert fingerprint(kodi_db.conn) != before


def test_fingerprint_ignores_our_rows(kodi_db):
    before = fingerprint(kodi_db.conn)
    sync(kodi_db)
    assert count(kodi_db.conn, "movie") > 3
    assert fingerprint(kodi_db.conn) == before


def test_remove_leaves_only_the_foreign_rows(kodi_db):
    c = kodi_db.conn
    sync(kodi_db)
    remove(kodi_db)
    assert count(c, "movie") == 3 and count(c, "tvshow") == 1 and count(c, "episode") == 1
    assert count(c, "musicvideo") == 2
    assert count(c, "seasons") == 1 and count(c, "sets") == 1
    assert count(c, "path", "strPath LIKE 'plugin://plugin.video.jellybear/%'") == 0
    assert count(c, "files", "strFilename LIKE 'plugin://plugin.video.jellybear/%'") == 0
    assert c.execute("SELECT count(*) FROM jb.shared_row").fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM jb.item_map").fetchone()[0] == 0
    assert sorted(r[0] for r in c.execute("SELECT name FROM genre")) == ["Drama"]
    assert sorted(r[0] for r in c.execute("SELECT name FROM studio")) == ["Kdev Studio"]


def test_schema_mismatch_leaves_db_byte_identical(kodi_db, tmp_path):
    kodi_db.conn.close()
    broken = str(tmp_path / "broken.db")
    shutil.copyfile(kodi_db.path, broken)
    import sqlite3
    raw = sqlite3.connect(broken)
    raw.execute("ALTER TABLE movie DROP COLUMN premiered")
    raw.commit()
    raw.close()
    with open(broken, "rb") as fh:
        before = fh.read()
    names = sorted(os.listdir(str(tmp_path)))
    with pytest.raises(SchemaMismatch) as e:
        open_checked(broken)
    assert "movie.premiered" in e.value.missing
    with open(broken, "rb") as fh:
        assert fh.read() == before
    assert sorted(os.listdir(str(tmp_path))) == names
    kodi_db.conn = sqlite3.connect(kodi_db.path)  # for the fixture teardown


def test_schema_without_a_musicvideo_column_is_refused(kodi_db, tmp_path):
    import sqlite3
    kodi_db.conn.close()
    broken = str(tmp_path / "broken.db")
    shutil.copyfile(kodi_db.path, broken)
    raw = sqlite3.connect(broken)
    raw.execute("DROP INDEX ixMusicVideoBasePath")
    raw.execute("ALTER TABLE musicvideo DROP COLUMN c14")
    raw.commit()
    raw.close()
    with open(broken, "rb") as fh:
        before = fh.read()
    with pytest.raises(SchemaMismatch) as e:
        open_checked(broken)
    assert e.value.missing == ["musicvideo.c14"]
    with open(broken, "rb") as fh:
        assert fh.read() == before
    kodi_db.conn = sqlite3.connect(kodi_db.path)  # for the fixture teardown


def test_foreign_movie_without_videoversion_stays_without(kodi_db):
    c = kodi_db.conn
    local = one(c, "SELECT idFile FROM movie WHERE c00 = 'Local'")[0]
    assert count(c, "videoversion", "idFile = ?", (local,)) == 0
    sync(kodi_db)
    assert count(c, "videoversion", "idFile = ?", (local,)) == 0
    assert count(c, "videoversion") >= 1  # our movies have one; the foreign one does not
    remove(kodi_db)
    assert count(c, "videoversion", "idFile = ?", (local,)) == 0
    assert count(c, "videoversion") == 0


def test_same_named_set_and_people_are_shared_not_owned(kodi_db):
    c = kodi_db.conn
    ids = {t: {r[1]: r[0] for r in c.execute("SELECT %s, name FROM %s" % (col, t))}
           for t, col in (("actor", "actor_id"), ("genre", "genre_id"), ("studio", "studio_id"))}
    set_id = one(c, "SELECT idSet FROM sets WHERE strSet = ?", (FOREIGN_SET,))[0]
    sync(kodi_db)
    # reused by name: same row, no duplicate, no mark
    assert one(c, "SELECT actor_id FROM actor WHERE name = 'Kdev Actor'")[0] == ids["actor"][
        "Kdev Actor"]
    assert count(c, "actor", "name = 'Kdev Actor'") == 1
    assert count(c, "genre", "name = 'Drama'") == 1 and count(c, "studio", "name = 'Kdev Studio'") == 1
    assert one(c, "SELECT idSet FROM sets WHERE strSet = ?", (FOREIGN_SET,))[0] == set_id
    assert count(c, "sets", "strSet = ?", (FOREIGN_SET,)) == 1
    marked = {(r[0], r[1]) for r in c.execute("SELECT kodi_table, row_id FROM jb.shared_row")}
    assert ("actor", ids["actor"]["Kdev Actor"]) not in marked
    assert ("genre", ids["genre"]["Drama"]) not in marked
    assert ("studio", ids["studio"]["Kdev Studio"]) not in marked
    assert ("sets", set_id) not in marked
    assert not is_marked(kodi_db.mapping, "sets", set_id)
    # our boxset joined the foreign set; its overview stays Kodi's own
    assert one(c, "SELECT strOverview FROM sets WHERE idSet = ?", (set_id,))[0] == "Kodi's own"
    assert one(c, "SELECT idSet FROM movie WHERE idMovie = ?", (kodi_db.krefs["m1"].kodi_id,))[
        0] == set_id
    assert one(c, "SELECT url FROM art WHERE media_id = ? AND media_type = 'set'", (set_id,)) == (
        "http://foreign/set.jpg",)
    # removing everything of ours never deletes them
    remove(kodi_db)
    assert one(c, "SELECT idSet FROM sets WHERE strSet = ?", (FOREIGN_SET,))[0] == set_id
    for table, name in (("actor", "Kdev Actor"), ("genre", "Drama"), ("studio", "Kdev Studio")):
        assert count(c, table, "name = ?", (name,)) == 1


def test_orphan_removal_keeps_foreign_rows(kodi_db):
    """Task 7: rows under our prefix of a connection id no longer stored go; nothing else."""
    from jellybear.app.rebuild_service import RebuildService
    gone = "fedcba9876543210fedcba9876543210"
    before = fingerprint(kodi_db.conn)
    sync(kodi_db, cid=gone)
    service = RebuildService(kodi_db.store, kodi_db.mapping, NoSecrets(), NoSignal())
    assert service.remove_orphans(set()).rows > 0
    assert fingerprint(kodi_db.conn) == before
    assert count(kodi_db.conn, "files", "strFilename LIKE ?",
                 ("plugin://plugin.video.jellybear/play/%",)) == 0
    # the set we created goes with its last movie; the foreign-named one stays
    assert count(kodi_db.conn, "sets", "strSet = ?", ("Kdev Saga",)) == 0
    assert count(kodi_db.conn, "sets", "strSet = ?", (FOREIGN_SET,)) == 1
    assert count(kodi_db.conn, "musicvideo") == 2
    assert count(kodi_db.conn, "path", "strPath LIKE ?",
                 ("plugin://plugin.video.jellybear/play/%",)) == 0


PLAY_FOLDERS = "SELECT strPath FROM path WHERE strPath LIKE 'plugin://plugin.video.jellybear/play/%'"


def _folders(conn, cid):
    return sorted(r[0][len("plugin://plugin.video.jellybear/play/"):] for r in
                  conn.execute(PLAY_FOLDERS) if r[0].split("/")[4] == cid)


@pytest.mark.parametrize("how", ["remove_rows", "remove_orphans"])
def test_removing_a_connection_drops_its_play_folders(kodi_db, how):
    """Its play/<cid>/<kind>/ rows go with its last file of that kind; another
    connection's stay, and foreign rows are untouched."""
    from jellybear.app.rebuild_service import RebuildService
    gone, kept = "fedcba9876543210fedcba9876543210", "0123456789abcdef0123456789abcdef"
    before = fingerprint(kodi_db.conn)
    sync(kodi_db, cid=kept)
    kodi_db.krefs.clear()
    sync(kodi_db, cid=gone)
    kinds = ["%s/" % k for k in ("episode", "movie", "musicvideo")]
    assert _folders(kodi_db.conn, gone) == [gone + "/" + k for k in kinds]
    service = RebuildService(kodi_db.store, kodi_db.mapping, NoSecrets(), NoSignal())
    if how == "remove_rows":
        assert service.remove_rows(gone)
    else:
        assert service.remove_orphans({kept}).rows > 0
    assert _folders(kodi_db.conn, gone) == []
    assert _folders(kodi_db.conn, kept) == [kept + "/" + k for k in kinds]
    service.remove_rows(kept)
    assert _folders(kodi_db.conn, kept) == []
    assert fingerprint(kodi_db.conn) == before


def test_rewrite_art_leaves_a_foreign_set_and_foreign_actors_alone(kodi_db):
    sync(kodi_db)
    conn = kodi_db.conn
    url = "http://jf:8096/Items/x/Images/Primary/0?tag=t&maxWidth=400"
    foreign_set = one(conn, "SELECT idSet FROM sets WHERE strSet=?", (FOREIGN_SET,))[0]
    foreign_actor = one(conn, "SELECT actor_id FROM actor WHERE name='Kdev Actor'")[0]
    conn.execute("UPDATE art SET url=? WHERE media_id=? AND media_type='set'", (url, foreign_set))
    conn.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'actor',"
                 " 'thumb', ?)", (foreign_actor, url))
    conn.commit()
    # a mark of the music database at the same id and name does not make it ours
    mark_shared(kodi_db.mapping, "actor", foreign_actor, "Kdev Actor", kodi_db="music")
    before = fingerprint(conn)
    widths = {"poster": 800, "thumb": 1280, "fanart": 3840, "logo": 1600}
    with kodi_db.store.transaction() as tx:
        for kref in kodi_db.krefs.values():
            tx.rewrite_art(kref, widths)
        tx.rewrite_actor_art(widths, 0, 1000)
    assert fingerprint(conn) == before
