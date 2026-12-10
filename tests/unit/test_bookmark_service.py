from types import SimpleNamespace

import pytest

from jellybear.adapters.jellyfin.kodi_url import for_kodi
from jellybear.adapters.kodi_db.bookmarks import KodiBookmarks, Mark
from jellybear.adapters.mapping.bookmarks import BookmarkBase
from jellybear.app.bookmark_service import BookmarkService
from jellybear.domain import bookmarks as B
from jellybear.domain.model import ItemRef

SERVER = "http://jellyfin:8096"
OLD = "11111111111111111111111111111111"
NEW = "22222222222222222222222222222222"
OTHER = "33333333333333333333333333333333"
KEY = "movie/tmdb/603"


def url(item_id, name="stream"):
    return "%s/Videos/%s/%s?static=true&ApiKey=t" % (SERVER, item_id, name)


_SCHEMA = """
CREATE TABLE path (idPath integer primary key, strPath text, strContent text,
  strScraper text, strHash text, scanRecursive integer, useFolderNames bool,
  strSettings text, noUpdate bool, exclude bool, allAudio bool, dateAdded text,
  idParentPath integer);
CREATE TABLE files (idFile integer primary key, idPath integer, strFilename text,
  playCount integer, lastPlayed text, dateAdded text);
CREATE TABLE bookmark (idBookmark integer primary key, idFile integer, timeInSeconds double,
  totalTimeInSeconds double, thumbNailImage text, player text, playerState text,
  type integer);
"""


class FakeServer:
    def __init__(self):
        self.items = {}
        self.prefs = {}
        self.posts = 0
        self.gets = 0

    def add(self, item_id, key=KEY, chapters=(), backdrop=None):
        self.items[item_id] = B.BookmarkItem(item_id, key, 600.0, tuple(chapters), backdrop)

    def bookmark_items(self, ids):
        return [self.items[i] for i in ids if i in self.items]

    def bookmark_prefs(self):
        self.gets += 1
        return dict(self.prefs, tvhome="")

    def set_bookmark_prefs(self, prefs):
        self.posts += 1
        self.prefs = dict(prefs)

    def seconds(self, key=KEY):
        return B.decode(self.prefs.get(key))


@pytest.fixture
def world(tmp_path):
    import sqlite3
    kodi_path = str(tmp_path / "MyVideos131.db")
    conn = sqlite3.connect(kodi_path)
    conn.executescript(_SCHEMA)
    conn.close()
    server = FakeServer()
    base = BookmarkBase(str(tmp_path / "bookmarks.db"))
    kodi = KodiBookmarks(kodi_path)
    exists = set()
    on = [True]
    connection = SimpleNamespace(server_url=SERVER, verify_tls=True)
    service = BookmarkService(lambda cid: server, lambda cid: connection, base,
                              lambda: on[0], lambda t: t in exists, lambda: 0.0, for_kodi,
                              kodi)
    return SimpleNamespace(server=server, base=base, kodi=kodi, service=service,
                           exists=exists, on=on, kodi_path=kodi_path)


def kodi_seconds(w, item_id):
    return sorted(int(m.seconds) for m in w.kodi.read(SERVER, [item_id]).get(item_id, []))


def add_in_kodi(w, item_id, *seconds, thumb=""):
    path, name = B.kodi_file_key(url(item_id))
    current = w.kodi.read(SERVER, [item_id]).get(item_id, [])
    w.kodi.replace(path, name, list(current) + [Mark(s, 600, thumb) for s in seconds])


def play_and_stop(w, item_id):
    w.service.started(ItemRef("c1", item_id), SimpleNamespace(url=url(item_id)), 600)
    w.service.stopped()


def test_stop_uploads_kodis_bookmarks_under_the_stable_key(world):
    world.server.add(NEW)
    add_in_kodi(world, NEW, 106, 331)
    play_and_stop(world, NEW)
    assert world.server.seconds() == {106, 331}
    assert "tvhome" not in world.server.prefs


def test_before_play_restores_into_the_url_about_to_play(world):
    world.server.add(NEW, chapters=[B.Chapter(0, 0, "c0"), B.Chapter(200, 1, "c1")])
    world.server.prefs = {KEY: "106,331"}
    world.service.before_play("c1", NEW, url(NEW) + "|verifypeer=false")
    marks = world.kodi.read(SERVER, [NEW])[NEW]
    assert [(int(m.seconds), m.path.endswith("|verifypeer=false")) for m in marks] == \
        [(106, True), (331, True)]
    assert marks[1].thumb == SERVER + "/Items/%s/Images/Chapter/1?tag=c1" % NEW
    assert marks[0].total == 600.0


def test_a_reset_kodi_database_is_restored_not_emptied(world):
    world.server.add(NEW)
    add_in_kodi(world, NEW, 106)
    play_and_stop(world, NEW)
    import sqlite3
    conn = sqlite3.connect(world.kodi_path)
    conn.executescript("DELETE FROM bookmark; DELETE FROM files; DELETE FROM path;")
    conn.close()
    world.service.before_play("c1", NEW, url(NEW))
    assert world.server.seconds() == {106}
    assert kodi_seconds(world, NEW) == [106]


def test_deleting_the_last_bookmark_in_kodi_deletes_it_on_the_server(world):
    world.server.add(NEW)
    add_in_kodi(world, NEW, 106)
    play_and_stop(world, NEW)
    world.kodi.replace(*B.kodi_file_key(url(NEW)), [])
    play_and_stop(world, NEW)
    assert world.server.seconds() == frozenset()


def test_three_way_merge_with_another_box(world):
    world.server.add(NEW)
    add_in_kodi(world, NEW, 10, 20, 30)
    play_and_stop(world, NEW)
    world.server.prefs = {KEY: "10,30,50"}             # the other box: -20 +50
    world.kodi.replace(*B.kodi_file_key(url(NEW)), [Mark(10, 600, ""), Mark(20, 600, ""),
                                                    Mark(40, 600, "")])   # here: -30 +40
    play_and_stop(world, NEW)
    assert world.server.seconds() == {10, 40, 50}
    assert kodi_seconds(world, NEW) == [10, 40, 50]


def test_re_created_item_takes_over_the_old_rows_and_kodis_thumb(world):
    thumb = "special://masterprofile/Thumbnails/Video/Bookmarks/2eee7c9f_152.jpg"
    world.exists.add(thumb)
    world.server.add(OLD)
    add_in_kodi(world, OLD, 152, thumb=thumb)
    play_and_stop(world, OLD)
    del world.server.items[OLD]                         # Jellyfin re-created the item
    world.server.add(NEW)
    world.service.before_play("c1", NEW, url(NEW))
    marks = world.kodi.read(SERVER, [NEW, OLD])
    assert list(marks) == [NEW]
    assert [(int(m.seconds), m.thumb) for m in marks[NEW]] == [(152, thumb)]
    assert world.base.ids_of("c1", KEY) == {NEW}


def test_kodis_thumb_comes_back_after_a_reset(world):
    thumb = "special://masterprofile/Thumbnails/Video/Bookmarks/2eee7c9f_152.jpg"
    world.exists.add(thumb)
    world.server.add(NEW, backdrop=(NEW, "bd"))
    add_in_kodi(world, NEW, 152, thumb=thumb)
    play_and_stop(world, NEW)
    world.kodi.wipe(SERVER, [NEW])
    import sqlite3
    conn = sqlite3.connect(world.kodi_path)
    conn.executescript("DELETE FROM files; DELETE FROM path;")
    conn.close()
    world.service.before_play("c1", NEW, url(NEW))
    assert [m.thumb for m in world.kodi.read(SERVER)[NEW]] == [thumb]
    world.exists.clear()                                # the thumbnail file went
    world.kodi.replace(*B.kodi_file_key(url(NEW)), [Mark(152, 600, "")])
    world.service.before_play("c1", NEW, url(NEW))
    assert [m.thumb for m in world.kodi.read(SERVER)[NEW]] == \
        [SERVER + "/Items/%s/Images/Backdrop/0?tag=bd" % NEW]


def test_catch_up_uploads_everything_in_one_post(world):
    world.server.add(NEW)
    world.server.add(OTHER, key="movie/id/" + OTHER)
    add_in_kodi(world, NEW, 1)
    add_in_kodi(world, OTHER, 2)
    add_in_kodi(world, OLD, 3)                          # gone from the server, no key
    world.service.catch_up("c1")
    assert world.server.posts == 1 and world.server.gets == 1
    assert world.server.seconds() == {1}
    assert world.server.seconds("movie/id/" + OTHER) == {2}
    world.service.catch_up("c1")                        # nothing changed: no traffic
    assert (world.server.posts, world.server.gets) == (1, 1)


def test_setting_off_or_errors_never_reach_playback(world):
    world.server.add(NEW)
    add_in_kodi(world, NEW, 1)
    world.on[0] = False
    play_and_stop(world, NEW)
    world.service.catch_up("c1")
    assert world.server.posts == 0
    world.on[0] = True
    world.server.bookmark_prefs = lambda: (_ for _ in ()).throw(OSError("down"))
    world.service.before_play("c1", NEW, url(NEW))     # logged, no raise
    play_and_stop(world, NEW)


def test_nothing_without_kodis_database(world):
    world.service.kodi = None
    world.server.add(NEW)
    world.service.before_play("c1", NEW, url(NEW))
    assert world.server.gets == 0


def test_catch_up_once_per_connection_until_it_worked(world):
    import threading
    runs = []
    done = threading.Event()

    def catch_up(cid):
        runs.append(cid)
        done.set()
        return len(runs) > 1
    world.service.catch_up = catch_up
    for _ in range(3):
        done.clear()
        world.service.catch_up_once("c1")
        done.wait(2)
        import time
        time.sleep(0.05)
    assert runs == ["c1", "c1"]
