from datetime import datetime

from jellybear.adapters.kodi_db.bookmarks import KodiBookmarks, Mark
from jellybear.domain.bookmarks import kodi_file_key

SERVER = "http://jellyfin:8096"
A = "334c6e0a50df245973358fed7db54cb8"
B = "cedfb6ab7d75f5d40e181822143df219"
URL = SERVER + "/Videos/%s/stream?static=true&ApiKey=t" % A
FILE = kodi_file_key(URL)


def marks(kb, item=A):
    return sorted((m.seconds, m.thumb, m.name) for f in kb.snapshot(SERVER, [item]).values()
                  for m in f.marks)


def test_apply_makes_rows_like_kodi_and_snapshot_reads_them(db):
    kb = KodiBookmarks(db.path, now=lambda: datetime(2026, 12, 11, 9, 30))
    kb.apply(*FILE, [Mark(331, 600, ""), Mark(106, 600, "t.jpg")], [])
    assert marks(kb) == [(106.0, "t.jpg", "stream"), (331.0, "", "stream")]
    row = db.conn.execute(
        "SELECT p.strPath, p.dateAdded, f.strFilename, f.dateAdded, b.player, b.playerState "
        "FROM bookmark b JOIN files f USING(idFile) JOIN path p USING(idPath) "
        "WHERE b.timeInSeconds = 106").fetchone()
    assert row == (SERVER + "/Videos/%s/" % A, "2026-12-11 09:30:00", "stream",
                   "2026-12-11 09:30:00", "VideoPlayer", "")


def test_apply_touches_only_the_rows_it_names(db):
    kb = KodiBookmarks(db.path)
    kb.apply(*FILE, [Mark(10, 600, ""), Mark(20, 600, "")], [])
    file_id = db.conn.execute("SELECT idFile FROM files WHERE strFilename = 'stream'").fetchone()[0]
    db.conn.execute("INSERT INTO bookmark(idFile, timeInSeconds, type) VALUES (?, 50, 1)",
                    (file_id,))
    db.conn.execute("INSERT INTO bookmark(idFile, timeInSeconds, totalTimeInSeconds, "
                    "thumbNailImage, type) VALUES (?, 30.6, 600, 'k.jpg', 0)", (file_id,))
    db.conn.commit()                            # the user set 30 meanwhile
    kb.apply(*FILE, [Mark(20, 600, "new.jpg"), Mark(40, 600, "")], [10])
    assert marks(kb) == [(20.0, "", "stream"), (30.6, "k.jpg", "stream"),
                         (40.0, "", "stream")]
    kb.apply(*FILE, [], [30])                   # a whole second matches Kodi's 30.6
    assert [m[0] for m in marks(kb)] == [20.0, 40.0]
    assert db.conn.execute("SELECT count(*) FROM bookmark WHERE type = 1").fetchone()[0] == 1


def test_apply_with_nothing_to_add_makes_no_rows(db):
    kb = KodiBookmarks(db.path)
    before = db.conn.execute("SELECT count(*) FROM files").fetchone()[0]
    kb.apply(*FILE, [], [1])
    assert db.conn.execute("SELECT count(*) FROM files").fetchone()[0] == before


def test_snapshot_by_item_other_server_transcode_and_empty_files(db):
    kb = KodiBookmarks(db.path)
    kb.apply(*FILE, [Mark(1, 0, "")], [])
    kb.apply(*kodi_file_key(SERVER + "/videos/%s/master.m3u8?x" % A), [Mark(2, 0, "")], [])
    kb.apply(*kodi_file_key(SERVER + "/Videos/%s/stream|verifypeer=false" % B),
             [Mark(3, 0, "")], [])
    kb.apply(*kodi_file_key("http://other:8096/Videos/%s/stream" % B), [Mark(4, 0, "")], [])
    kb.apply(*FILE, [], [1])                    # the user deleted the last one: file stays
    snap = kb.snapshot(SERVER)
    assert snap[FILE].item_id == A and snap[FILE].marks == []
    assert sorted((f[1], [m.seconds for m in s.marks]) for f, s in snap.items()
                  if s.item_id == A) == [("master.m3u8", [2]), ("stream", [])]
    assert {s.item_id for s in kb.snapshot(SERVER, [B.upper()]).values()} == {B}
    assert [m.seconds for s in kb.snapshot("http://other:8096").values() for m in s.marks] == [4]
    db.conn.execute("DELETE FROM files")         # a reset
    db.conn.commit()
    assert kb.snapshot(SERVER) == {}


def test_wipe_takes_only_the_items_user_bookmarks(db):
    kb = KodiBookmarks(db.path)
    kb.apply(*FILE, [Mark(1, 0, ""), Mark(2, 0, "")], [])
    kb.apply(*kodi_file_key(SERVER + "/Videos/%s/stream" % B), [Mark(3, 0, "")], [])
    assert kb.wipe(SERVER, [A]) == 2
    assert marks(kb) == [] and marks(kb, B) == [(3.0, "", "stream")]
    assert kb.wipe(SERVER, []) == 0


def test_a_file_made_anew_has_another_identity(db):
    clock = iter(range(100))
    kb = KodiBookmarks(db.path, now=lambda: datetime(2026, 12, 11, 9, 30, next(clock)))
    first = kb.apply(*FILE, [Mark(1, 0, "")], [])
    assert kb.snapshot(SERVER)[FILE].ident == first
    assert kb.apply(*FILE, [Mark(2, 0, "")], [1]) == first
    db.conn.executescript("DELETE FROM bookmark; DELETE FROM files; DELETE FROM path;")
    again = kb.apply(*FILE, [Mark(1, 0, "")], [])
    assert again != first
    assert kb.apply(("http://x/", "none")[0], "none", [], [1]) is None
