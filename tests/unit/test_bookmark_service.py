import sqlite3
import threading
import time
from datetime import datetime, timedelta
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
        self.after_post = None      # another box writing right after us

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
        if self.after_post is not None:
            self.after_post, other = None, self.after_post
            other(self)

    def seconds(self, key=KEY):
        return B.decode(self.prefs.get(key))


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


@pytest.fixture
def world(tmp_path):
    kodi_path = str(tmp_path / "MyVideos131.db")
    conn = sqlite3.connect(kodi_path)
    conn.executescript(_SCHEMA)
    conn.close()
    server = FakeServer()
    base = BookmarkBase(str(tmp_path / "bookmarks.db"))
    tick = iter(range(10 ** 6))     # Kodi's dateAdded: a second further at each new row
    kodi = KodiBookmarks(kodi_path, now=lambda: datetime(2026, 12, 11) + timedelta(seconds=next(tick)))
    exists = set()
    on = [True]
    clock = Clock()
    connection = SimpleNamespace(server_url=SERVER, verify_tls=True)
    service = BookmarkService(lambda cid: server, lambda cid: connection, base,
                              lambda: on[0], lambda t: t in exists, clock, for_kodi, kodi)
    yield SimpleNamespace(server=server, base=base, kodi=kodi, service=service,
                          exists=exists, on=on, kodi_path=kodi_path, clock=clock)
    assert service.wait_idle(5)


def idle(w):
    assert w.service.wait_idle(5)


def kodi_marks(w, item_id, name=None):
    return sorted(int(m.seconds) for f, s in w.kodi.snapshot(SERVER, [item_id]).items()
                  if name is None or f[1] == name for m in s.marks)


def add_in_kodi(w, item_id, *seconds, name="stream", thumb=""):
    w.kodi.apply(*B.kodi_file_key(url(item_id, name)), [Mark(s, 600, thumb) for s in seconds], [])


def delete_in_kodi(w, item_id, *seconds, name="stream"):
    w.kodi.apply(*B.kodi_file_key(url(item_id, name)), [], seconds)


def reset_kodi(w):
    conn = sqlite3.connect(w.kodi_path)
    conn.executescript("DELETE FROM bookmark; DELETE FROM files; DELETE FROM path;")
    conn.close()


def play_and_stop(w, item_id, name="stream", during=None):
    """One play of ours; ``during`` is what the user does in Kodi's bookmark dialog."""
    w.service.started(ItemRef("c1", item_id), SimpleNamespace(url=url(item_id, name)), 600)
    idle(w)
    if during is not None:
        during()
    w.service.stopped()
    idle(w)


def catch_up(w):
    w.service.catch_up_once("c1")
    idle(w)


# the basics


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
    (f, stream), = world.kodi.snapshot(SERVER, [NEW]).items()
    assert f[0].endswith("|verifypeer=false")
    assert [int(m.seconds) for m in stream.marks] == [106, 331]
    assert stream.marks[1].thumb == SERVER + "/Items/%s/Images/Chapter/1?tag=c1" % NEW
    assert stream.marks[0].total == 600.0


def test_a_reset_kodi_database_is_restored_not_emptied(world):
    world.server.add(NEW)
    add_in_kodi(world, NEW, 106)
    play_and_stop(world, NEW)
    reset_kodi(world)
    world.service.before_play("c1", NEW, url(NEW))
    assert world.server.seconds() == {106}
    assert kodi_marks(world, NEW) == [106]


def test_deleting_the_last_bookmark_in_kodi_deletes_it_on_the_server(world):
    world.server.add(NEW)
    add_in_kodi(world, NEW, 106)
    play_and_stop(world, NEW)
    play_and_stop(world, NEW, during=lambda: delete_in_kodi(world, NEW, 106))
    assert world.server.seconds() == frozenset()


def test_three_way_merge_with_another_box(world):
    world.server.add(NEW)
    add_in_kodi(world, NEW, 10, 20, 30)
    play_and_stop(world, NEW)
    world.server.prefs = {KEY: "10,30,50",              # the other box: -20 +50
                          B.MARKER: world.base.doc_of("c1", KEY)}
    play_and_stop(world, NEW, during=lambda: (          # here: -30 +40
        delete_in_kodi(world, NEW, 30), add_in_kodi(world, NEW, 40)))
    assert world.server.seconds() == {10, 40, 50}
    assert kodi_marks(world, NEW) == [10, 40, 50]


def test_re_created_item_takes_over_the_old_rows_and_kodis_thumb(world):
    thumb = "special://masterprofile/Thumbnails/Video/Bookmarks/2eee7c9f_152.jpg"
    world.exists.add(thumb)
    world.server.add(OLD)
    add_in_kodi(world, OLD, 152, thumb=thumb)
    play_and_stop(world, OLD)
    del world.server.items[OLD]                         # Jellyfin re-created the item
    world.server.add(NEW)
    world.service.before_play("c1", NEW, url(NEW))
    snap = world.kodi.snapshot(SERVER, [NEW, OLD])
    assert [(int(m.seconds), m.thumb) for s in snap.values() if s.item_id == NEW
            for m in s.marks] == [(152, thumb)]
    assert kodi_marks(world, OLD) == []
    assert world.base.ids_of("c1", KEY) == {NEW}


def test_kodis_thumb_comes_back_after_a_reset_while_the_file_exists(world):
    thumb = "special://masterprofile/Thumbnails/Video/Bookmarks/2eee7c9f_152.jpg"
    world.exists.add(thumb)
    world.server.add(NEW, backdrop=(NEW, "bd"))
    add_in_kodi(world, NEW, 152, thumb=thumb)
    play_and_stop(world, NEW)
    reset_kodi(world)
    world.service.before_play("c1", NEW, url(NEW))
    assert [m.thumb for s in world.kodi.snapshot(SERVER).values() for m in s.marks] == [thumb]
    reset_kodi(world)
    world.exists.clear()                                # the thumbnail file went
    world.service.before_play("c1", NEW, url(NEW))
    assert [m.thumb for s in world.kodi.snapshot(SERVER).values() for m in s.marks] == \
        [SERVER + "/Items/%s/Images/Backdrop/0?tag=bd" % NEW]


def test_catch_up_uploads_everything_in_one_post(world):
    world.server.add(NEW)
    world.server.add(OTHER, key="movie/id/" + OTHER)
    add_in_kodi(world, NEW, 1)
    add_in_kodi(world, OTHER, 2)
    add_in_kodi(world, OLD, 3)                          # gone from the server, no key
    catch_up(world)
    assert world.server.posts == 1
    assert world.server.seconds() == {1}
    assert world.server.seconds("movie/id/" + OTHER) == {2}
    gets = world.server.gets
    world.service._caught_up.clear()
    catch_up(world)                                     # nothing changed: no traffic
    assert (world.server.posts, world.server.gets) == (1, gets)


def test_setting_off_or_errors_never_reach_playback(world):
    world.server.add(NEW)
    add_in_kodi(world, NEW, 1)
    world.on[0] = False
    play_and_stop(world, NEW)
    catch_up(world)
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


# review findings


def test_1_a_failed_kodi_write_keeps_no_base_and_loses_nothing(world):
    world.server.add(OLD, key="movie/tmdb/1")
    world.server.add(NEW, key="movie/tmdb/2")
    add_in_kodi(world, OLD, 100)
    add_in_kodi(world, NEW, 200)
    world.server.prefs = {"movie/tmdb/1": "50", "movie/tmdb/2": "60"}
    real = world.kodi.apply

    def locked(path, name, add, remove):
        if OLD in path:
            raise sqlite3.OperationalError("database is locked")
        return real(path, name, add, remove)
    world.kodi.apply = locked
    catch_up(world)
    world.kodi.apply = real
    assert world.base.base("c1", "movie/tmdb/1") == frozenset()
    assert world.base.base("c1", "movie/tmdb/2") == {60, 200}
    play_and_stop(world, OLD)
    assert kodi_marks(world, OLD) == [50, 100]
    assert world.server.seconds("movie/tmdb/1") == {50, 100}
    assert kodi_marks(world, NEW) == [60, 200]


def test_1_a_failed_post_keeps_no_base(world):
    world.server.add(NEW)
    add_in_kodi(world, NEW, 100)
    world.server.set_bookmark_prefs = lambda prefs: (_ for _ in ()).throw(OSError("down"))
    play_and_stop(world, NEW)
    assert world.base.base("c1", KEY) == frozenset()
    del world.server.set_bookmark_prefs
    play_and_stop(world, NEW)
    assert world.server.seconds() == {100}


def test_2_an_episode_past_999_keeps_its_bookmark(world):
    key = B.stable_key("episode", OLD, {}, "s1", {"Tvdb": "9"}, 1, 1001)
    world.server.add(OLD, key=key)
    add_in_kodi(world, OLD, 100)
    play_and_stop(world, OLD)
    play_and_stop(world, OLD)
    assert kodi_marks(world, OLD) == [100]
    assert world.server.seconds(key) == {100}


def test_3_two_versions_of_one_title_share_their_bookmarks(world):
    world.server.add(OLD)
    world.server.add(NEW)                               # same key, both exist (4K, 1080p)
    add_in_kodi(world, OLD, 100)
    play_and_stop(world, OLD)
    add_in_kodi(world, NEW, 200)
    play_and_stop(world, NEW)
    assert world.server.seconds() == {100, 200}
    assert kodi_marks(world, OLD) == [100, 200]
    assert kodi_marks(world, NEW) == [100, 200]
    play_and_stop(world, OLD)
    assert world.server.seconds() == {100, 200}


def test_4_a_document_without_our_keys_is_unknown_not_empty(world):
    world.server.add(NEW)
    add_in_kodi(world, NEW, 100)
    play_and_stop(world, NEW)
    world.server.prefs = {}                             # e.g. the user's prefs were reset
    play_and_stop(world, NEW)
    assert kodi_marks(world, NEW) == [100]
    assert world.server.seconds() == {100}


def test_5_another_box_writing_between_our_post_and_read_back(world):
    world.server.add(NEW)
    world.server.add(OTHER, key="movie/tmdb/9")
    add_in_kodi(world, NEW, 100)
    play_and_stop(world, NEW)
    add_in_kodi(world, NEW, 200)
    # the other box read before our POST and writes its own change over ours
    world.server.after_post = lambda s: s.prefs.update({KEY: "100", "movie/tmdb/9": "5"})
    play_and_stop(world, NEW)
    assert world.server.seconds() == {100, 200}
    assert world.server.seconds("movie/tmdb/9") == {5}
    play_and_stop(world, NEW)
    assert kodi_marks(world, NEW) == [100, 200]


def test_6_a_delete_in_one_file_is_not_brought_back_from_another(world):
    world.server.add(OLD)
    add_in_kodi(world, OLD, 100, name="stream")
    add_in_kodi(world, OLD, 100, name="master.m3u8")
    play_and_stop(world, OLD)
    play_and_stop(world, OLD, during=lambda: delete_in_kodi(world, OLD, 100, name="stream"))
    assert world.server.seconds() == frozenset()
    assert kodi_marks(world, OLD) == []


def test_7_stop_does_not_wait_for_the_server(world):
    world.server.add(NEW)
    add_in_kodi(world, NEW, 100)
    gate = threading.Event()
    real = world.server.bookmark_prefs

    def slow():
        gate.wait(5)
        return real()
    world.server.bookmark_prefs = slow
    world.service.started(ItemRef("c1", NEW), SimpleNamespace(url=url(NEW)), 600)
    done = threading.Event()
    threading.Thread(target=lambda: (world.service.stopped(), done.set())).start()
    assert done.wait(1)
    gate.set()
    idle(world)
    assert world.server.seconds() == {100}


def test_8_every_kodi_access_runs_on_the_one_worker(world):
    threads = set()
    for name in ("snapshot", "apply", "wipe"):
        real = getattr(world.kodi, name)

        def spy(*a, _real=real, **k):
            threads.add(threading.current_thread().name)
            return _real(*a, **k)
        setattr(world.kodi, name, spy)
    world.server.add(NEW)
    world.server.prefs = {KEY: "7"}
    add_in_kodi(world, NEW, 100)
    threads.clear()
    t = threading.Thread(target=world.service.before_play, args=("c1", NEW, url(NEW)))
    t.start()
    t.join()
    play_and_stop(world, NEW)
    catch_up(world)
    assert threads == {"jellybear-bookmarks"}


def test_9_a_late_play_job_writes_nothing_into_kodi(world):
    world.server.add(NEW)
    world.server.prefs = {KEY: "100"}
    gate = threading.Event()
    real = world.server.bookmark_items

    def slow(ids):
        gate.wait(5)
        return real(ids)
    world.server.bookmark_items = slow
    world.service.before_play("c1", NEW, url(NEW), wait=0.2)    # gives up waiting
    world.clock.now = 10.0                                       # the play went on
    gate.set()
    idle(world)
    assert kodi_marks(world, NEW) == []
    assert world.base.base("c1", KEY) == frozenset()


def test_12_an_incomplete_lookup_changes_nothing(world):
    world.server.add(NEW)
    add_in_kodi(world, NEW, 100)
    play_and_stop(world, NEW)
    world.service._items.clear()
    world.server.add(NEW, key="")                       # its series did not come back
    play_and_stop(world, NEW, during=lambda: delete_in_kodi(world, NEW, 100))
    assert world.server.seconds() == {100}              # nothing synced, nothing lost
    assert world.base.base("c1", KEY) == {100}


def test_catch_up_once_per_connection_until_it_worked(world):
    world.server.add(NEW)
    add_in_kodi(world, NEW, 1)
    world.server.bookmark_prefs = lambda: (_ for _ in ()).throw(OSError("down"))
    catch_up(world)
    assert "c1" not in world.service._caught_up
    del world.server.bookmark_prefs
    catch_up(world)
    assert "c1" in world.service._caught_up
    posts = world.server.posts
    catch_up(world)
    assert world.server.posts == posts


# re-review


def _late_before_play(w, item_id):
    real = w.server.bookmark_prefs

    def slow():
        w.clock.now += 5                                # the play went on meanwhile
        return real()
    w.server.bookmark_prefs = slow
    w.service.before_play("c1", item_id, url(item_id))
    idle(w)
    w.server.bookmark_prefs = real


def test_n1_a_new_kodi_file_after_a_reset_deletes_nothing(world):
    world.server.add(OLD)
    add_in_kodi(world, OLD, 100)
    play_and_stop(world, OLD)
    reset_kodi(world)
    _late_before_play(world, OLD)
    add_in_kodi(world, OLD, 1)                          # Kodi files its resume point:
    delete_in_kodi(world, OLD, 1)                       # a new files row, no bookmarks
    play_and_stop(world, OLD)
    assert world.server.seconds() == {100}
    assert kodi_marks(world, OLD) == [100]
    play_and_stop(world, OLD,                           # a real delete still counts
                  during=lambda: delete_in_kodi(world, OLD, 100))
    assert world.server.seconds() == frozenset()


def test_n1_kodis_database_opening_late_after_a_reset(world):
    world.server.add(OLD)
    add_in_kodi(world, OLD, 100)
    play_and_stop(world, OLD)
    reset_kodi(world)
    kodi, world.service.kodi = world.service.kodi, None
    world.service.before_play("c1", OLD, url(OLD))     # nothing yet
    world.service.kodi = kodi
    add_in_kodi(world, OLD, 1)
    delete_in_kodi(world, OLD, 1)
    play_and_stop(world, OLD)
    assert world.server.seconds() == {100}


def test_n2_the_last_bookmark_deleted_on_another_box_stays_deleted(world):
    world.server.add(OLD)
    add_in_kodi(world, OLD, 100)
    play_and_stop(world, OLD)
    world.server.prefs = {k: v for k, v in world.server.prefs.items() if k != KEY}
    play_and_stop(world, OLD)
    assert world.server.seconds() == frozenset()
    assert kodi_marks(world, OLD) == []


def test_n3_a_document_without_the_marker_never_deletes(world):
    world.server.add(OLD)
    world.server.add(NEW, key="movie/tmdb/2")
    add_in_kodi(world, OLD, 100)
    add_in_kodi(world, NEW, 200)
    catch_up(world)
    world.server.prefs = {"movie/tmdb/2": "200,300"}   # reset, then an older box wrote
    play_and_stop(world, OLD)
    play_and_stop(world, NEW)
    assert world.server.seconds() == {100}
    assert world.server.seconds("movie/tmdb/2") == {200, 300}
    assert kodi_marks(world, NEW) == [200, 300]
    assert B.MARKER in world.server.prefs


def test_n4_an_incomplete_item_is_left_out_and_the_rest_syncs(world):
    world.server.add(OLD, key="")                       # its series never comes back
    world.server.add(NEW)
    add_in_kodi(world, OLD, 1)
    add_in_kodi(world, NEW, 2)
    catch_up(world)
    assert world.server.seconds() == {2}
    assert kodi_marks(world, OLD) == [1]
    assert "c1" in world.service._caught_up


def test_n4_an_incomplete_other_version_is_neither_gone_nor_merged(world):
    world.server.add(OLD)
    world.server.add(NEW)
    add_in_kodi(world, OLD, 1)
    play_and_stop(world, OLD)
    play_and_stop(world, NEW)                           # both ids known under the key
    world.server.add(OLD, key="")
    add_in_kodi(world, NEW, 2)
    play_and_stop(world, NEW)
    assert world.server.seconds() == {1, 2}
    assert kodi_marks(world, OLD) == [1]                # not written, not wiped
    assert OLD in world.base.ids_of("c1", KEY)


def test_n5_a_job_ending_the_worker_does_not_stop_later_jobs(world):
    class Odd(BaseException):
        pass

    def odd():
        raise Odd()
    world.service._worker.submit(1, odd)
    idle(world)
    world.service._worker.submit(1, lambda: (_ for _ in ()).throw(SystemExit()))
    idle(world)
    world.server.add(NEW)
    world.server.prefs = {KEY: "7", B.MARKER: "1"}
    done = threading.Event()
    threading.Thread(target=lambda: (world.service.before_play("c1", NEW, url(NEW)),
                                     done.set())).start()
    assert done.wait(1.5)
    assert kodi_marks(world, NEW) == [7]


# round 3: deletions only as observed; the server document's id


def test_r3_a_reset_with_reused_kodi_rows_deletes_nothing(world):
    world.server.add(OLD)
    add_in_kodi(world, OLD, 100)
    play_and_stop(world, OLD)
    conn = sqlite3.connect(world.kodi_path)
    conn.execute("DELETE FROM bookmark")                # same files rows, same ids, no marks
    conn.commit()
    conn.close()
    play_and_stop(world, OLD)
    assert world.server.seconds() == {100}


def test_r3_a_server_reset_does_not_delete_on_the_second_box(world):
    world.server.add(OLD)
    add_in_kodi(world, OLD, 100)
    play_and_stop(world, OLD)
    other = "f" * 32                                    # box A's document after the reset
    world.server.prefs = {"movie/tmdb/999": "5", B.MARKER: other}
    play_and_stop(world, OLD)
    assert kodi_marks(world, OLD) == [100]
    assert world.server.seconds() == {100} and world.server.seconds("movie/tmdb/999") == {5}
    assert world.server.prefs[B.MARKER] == other         # adopted, not replaced
    world.server.prefs = {k: v for k, v in world.server.prefs.items() if k != KEY}
    play_and_stop(world, OLD)                           # now a missing key is a delete
    assert kodi_marks(world, OLD) == []


def test_r3_a_delete_outside_a_session_of_ours_is_not_taken(world):
    world.server.add(OLD)
    add_in_kodi(world, OLD, 100)
    play_and_stop(world, OLD)
    delete_in_kodi(world, OLD, 100)                     # not while we watched it play
    catch_up(world)
    play_and_stop(world, OLD)
    assert world.server.seconds() == {100}
    assert kodi_marks(world, OLD) == [100]


def test_r3_a_job_submitted_while_the_worker_ends_still_runs(world):
    worker = world.service._worker
    ran = threading.Event()
    real_get = worker._jobs.get

    def get_then_submit(*a, **k):
        item = real_get(*a, **k)
        if item[2] is exit_job:
            worker._jobs.get = real_get
            worker.submit(1, ran.set)                   # lands while the thread is ending
        return item

    def exit_job():
        raise SystemExit()
    worker._jobs.get = get_then_submit
    worker.submit(1, exit_job)
    assert ran.wait(2)


# round 4


K2 = "movie/tmdb/2"


def test_l1_an_adopted_document_id_protects_every_key_until_it_synced(world):
    world.server.add(OLD)
    world.server.add(NEW, key=K2)
    add_in_kodi(world, OLD, 100)
    add_in_kodi(world, NEW, 200)
    play_and_stop(world, OLD)
    play_and_stop(world, NEW)
    world.server.prefs = {"movie/tmdb/999": "5", B.MARKER: "ab" * 16}   # reset, other box
    play_and_stop(world, OLD)                           # adopts the id for KEY only
    play_and_stop(world, NEW)                           # K2 never synced with that document
    assert kodi_marks(world, NEW) == [200]
    assert world.server.seconds(K2) == {200}
    world.server.prefs = {k: v for k, v in world.server.prefs.items() if k != K2}
    play_and_stop(world, NEW)                           # now it did: a missing key is a delete
    assert kodi_marks(world, NEW) == []


def _other_kodi_rows(w, count=5):
    """A real MyVideos holds other files rows: a stream's idFile is not 1."""
    conn = sqlite3.connect(w.kodi_path)
    conn.executemany("INSERT INTO files(idPath, strFilename) VALUES (999, ?)",
                     [("other%d.mkv" % n,) for n in range(count)])
    conn.commit()
    conn.close()


def test_l2_kodi_rows_made_anew_during_a_play_delete_nothing(world):
    _other_kodi_rows(world)
    world.server.add(OLD)
    add_in_kodi(world, OLD, 100)
    play_and_stop(world, OLD)

    def during():
        reset_kodi(world)                               # e.g. a reset while it plays
        add_in_kodi(world, OLD, 1)                      # Kodi's resume write at the stop
        delete_in_kodi(world, OLD, 1)
    play_and_stop(world, OLD, during=during)
    assert world.server.seconds() == {100}


def test_replay_while_the_stop_sync_waits_keeps_the_delete(world):
    world.server.add(OLD)
    add_in_kodi(world, OLD, 100, 200)
    play_and_stop(world, OLD)
    world.service.started(ItemRef("c1", OLD), SimpleNamespace(url=url(OLD)), 600)
    idle(world)
    delete_in_kodi(world, OLD, 100)                     # in play 1
    gate = threading.Event()
    world.service._worker.submit(1, lambda: gate.wait(5))   # the worker is busy
    world.service.stopped()                             # play 1's sync waits in the queue
    replay = threading.Thread(target=world.service.before_play, args=("c1", OLD, url(OLD)))
    replay.start()                                      # repeat-one: play 2 resolves
    gate.set()
    replay.join()
    idle(world)
    assert kodi_marks(world, OLD) == [200]
    assert world.server.seconds() == {200}


def test_replay_resolving_before_play_1_reported_its_stop_keeps_the_delete(world):
    world.server.add(OLD)
    add_in_kodi(world, OLD, 100, 200)
    play_and_stop(world, OLD)
    world.service.started(ItemRef("c1", OLD), SimpleNamespace(url=url(OLD)), 600)
    idle(world)
    delete_in_kodi(world, OLD, 100)
    world.service.before_play("c1", OLD, url(OLD))     # play 2 resolves first
    world.service.stopped()                             # then the loop handles play 1's end
    idle(world)
    assert kodi_marks(world, OLD) == [200]
    assert world.server.seconds() == {200}


# service stop: Kodi waits for every thread of ours before it quits


def _worker_thread(w):
    return w.service._worker._thread


def test_stop_ends_the_idle_worker_and_takes_no_new_job(world):
    catch_up(world)
    thread = _worker_thread(world)
    assert thread is not None and thread.is_alive()     # waiting for jobs
    world.service.stop(1.0)
    thread.join(1.0)
    assert not thread.is_alive()
    world.server.add(NEW)
    add_in_kodi(world, NEW, 100)
    catch_up(world)
    world.service.before_play("c1", NEW, url(NEW), wait=0.5)
    assert _worker_thread(world) is None
    assert world.server.posts == 0


def test_stop_lets_a_queued_stop_sync_finish(world):
    world.server.add(NEW)
    add_in_kodi(world, NEW, 100)
    gate = threading.Event()
    real = world.server.bookmark_prefs

    def slow():
        gate.wait(5)
        return real()
    world.server.bookmark_prefs = slow
    world.service.catch_up_once("c1")           # busy with the server
    world.service.started(ItemRef("c1", NEW), SimpleNamespace(url=url(NEW)), 600)
    world.service.stopped()                     # queued behind it
    threading.Timer(0.2, gate.set).start()
    world.service.stop(3.0)
    assert _worker_thread(world) is None
    assert world.server.seconds() == {100}
    assert world.base.base("c1", KEY) == {100}


def test_stop_gives_up_in_time_and_leaves_the_base_of_a_job_not_run(world):
    world.server.add(NEW)
    world.server.add(OLD, key="movie/tmdb/604")
    add_in_kodi(world, NEW, 100)
    add_in_kodi(world, OLD, 200)
    gate = threading.Event()
    real = world.server.bookmark_prefs

    def slow():
        gate.wait(5)
        return real()
    world.server.bookmark_prefs = slow
    world.service.started(ItemRef("c1", NEW), SimpleNamespace(url=url(NEW)), 600)
    world.service.stopped()                     # hangs on the server
    world.service.started(ItemRef("c1", OLD), SimpleNamespace(url=url(OLD)), 600)
    world.service.stopped()                     # queued behind it
    thread = _worker_thread(world)
    began = time.monotonic()
    world.service.stop(0.3)
    assert time.monotonic() - began < 1.0
    gate.set()
    thread.join(2.0)
    assert not thread.is_alive()
    assert world.base.base("c1", "movie/tmdb/604") == frozenset()   # not run, nothing kept
    assert B.decode(world.server.prefs.get("movie/tmdb/604")) == frozenset()


def test_stop_ends_a_catch_up_waiting_for_its_connection(world):
    world.service._connection_of = lambda cid: None
    world.service.catch_up_once("c1")
    helper = next(t for t in threading.enumerate() if t.name == "jellybear-bookmarks-ready")
    world.service.stop(1.0)
    helper.join(1.0)
    assert not helper.is_alive()
    assert _worker_thread(world) is None
