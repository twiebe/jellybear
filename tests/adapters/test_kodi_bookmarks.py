from datetime import datetime

from jellybear.adapters.kodi_db.bookmarks import KodiBookmarks, Mark
from jellybear.domain.bookmarks import kodi_file_key

SERVER = "http://jellyfin:8096"
A = "334c6e0a50df245973358fed7db54cb8"
B = "cedfb6ab7d75f5d40e181822143df219"
URL = SERVER + "/Videos/%s/stream?static=true&ApiKey=t" % A


def marks(kb, item=A):
    return [(m.seconds, m.thumb, m.name) for m in kb.read(SERVER).get(item, [])]


def test_replace_makes_rows_like_kodi_and_reads_back(db):
    kb = KodiBookmarks(db.path, now=lambda: datetime(2026, 12, 11, 9, 30))
    path, name = kodi_file_key(URL)
    kb.replace(path, name, [Mark(331, 600, ""), Mark(106, 600, "t.jpg")])
    assert marks(kb) == [(106.0, "t.jpg", "stream"), (331.0, "", "stream")]
    row = db.conn.execute(
        "SELECT p.strPath, p.dateAdded, f.strFilename, f.dateAdded, b.player, b.playerState "
        "FROM bookmark b JOIN files f USING(idFile) JOIN path p USING(idPath) "
        "WHERE b.timeInSeconds = 106").fetchone()
    assert row == (SERVER + "/Videos/%s/" % A, "2026-12-11 09:30:00", "stream",
                   "2026-12-11 09:30:00", "VideoPlayer", "")


def test_replace_reuses_the_rows_and_keeps_the_resume_point(db):
    kb = KodiBookmarks(db.path)
    path, name = kodi_file_key(URL)
    kb.replace(path, name, [Mark(10, 600, "")])
    file_id = db.conn.execute("SELECT idFile FROM files WHERE strFilename = 'stream'").fetchone()[0]
    db.conn.execute("INSERT INTO bookmark(idFile, timeInSeconds, type) VALUES (?, 50, 1)",
                    (file_id,))
    db.conn.commit()
    kb.replace(path, name, [Mark(20, 600, "")])
    assert marks(kb) == [(20.0, "", "stream")]
    assert db.conn.execute("SELECT count(*) FROM files WHERE strFilename = 'stream'"
                           ).fetchone()[0] == 1
    assert db.conn.execute("SELECT count(*) FROM bookmark WHERE type = 1 AND idFile = ?",
                           (file_id,)).fetchone()[0] == 1


def test_replace_with_nothing_makes_no_rows(db):
    kb = KodiBookmarks(db.path)
    before = db.conn.execute("SELECT count(*) FROM files").fetchone()[0]
    kb.replace(*kodi_file_key(URL), [])
    assert db.conn.execute("SELECT count(*) FROM files").fetchone()[0] == before


def test_read_by_item_other_server_and_transcode(db):
    kb = KodiBookmarks(db.path)
    kb.replace(*kodi_file_key(URL), [Mark(1, 0, "")])
    kb.replace(*kodi_file_key(SERVER + "/videos/%s/master.m3u8?x" % A), [Mark(2, 0, "")])
    kb.replace(*kodi_file_key(SERVER + "/Videos/%s/stream|verifypeer=false" % B), [Mark(3, 0, "")])
    kb.replace(*kodi_file_key("http://other:8096/Videos/%s/stream" % B), [Mark(4, 0, "")])
    found = kb.read(SERVER)
    assert sorted(m.seconds for m in found[A]) == [1, 2]
    assert [m.seconds for m in found[B]] == [3]
    assert set(kb.read(SERVER, [B.upper()])) == {B}
    assert [m.seconds for m in kb.read("http://other:8096")[B]] == [4]


def test_wipe_takes_only_the_items_user_bookmarks(db):
    kb = KodiBookmarks(db.path)
    kb.replace(*kodi_file_key(URL), [Mark(1, 0, ""), Mark(2, 0, "")])
    kb.replace(*kodi_file_key(SERVER + "/Videos/%s/stream" % B), [Mark(3, 0, "")])
    assert kb.wipe(SERVER, [A]) == 2
    assert set(kb.read(SERVER)) == {B}
    assert kb.wipe(SERVER, []) == 0


def test_known_tells_a_deleted_last_bookmark_from_a_reset(db):
    kb = KodiBookmarks(db.path)
    kb.replace(*kodi_file_key(URL), [Mark(1, 0, "")])
    kb.replace(*kodi_file_key(URL), [])         # the user deleted the last one
    assert kb.known(SERVER, [A, B]) == {A}
    db.conn.execute("DELETE FROM files")         # a reset
    db.conn.commit()
    assert kb.known(SERVER, [A]) == set()
