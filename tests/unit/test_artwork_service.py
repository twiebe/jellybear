import dataclasses

import pytest

from fakes import FakeLibraryStore, GuardedMapping
from jellybear import log
from jellybear.adapters.jellyfin.artwork import ArtUrls
from jellybear.app.artwork_service import (
    ACTORS_KEY, ART_KEY, CURSOR_KEY, TARGET_KEY, ArtworkService,
)
from jellybear.domain.gate import KodiState
from jellybear.domain.model import Connection, ItemRef, KodiRef, UserData

NO_USER_DATA = UserData(False, 0, 0.0, None, False)
CID = "a" * 32


def state(idle=True, playing=False):
    return KodiState(video_playing=playing, playing=None, modal_dialog=False,
                     idle_seconds=999 if idle else 0, screensaver=False, seconds_since_stop=999.0)


def rig(items=250, height=2160, idle=True, batch=100):
    store = FakeLibraryStore()
    mapping = GuardedMapping(store)
    for i in range(items):
        mapping.put_item(ItemRef(CID, "i%03d" % i), "L", KodiRef("movie", i + 1, i + 1, 1),
                         "e", NO_USER_DATA, kodi_db="video")
    box = {"state": state(idle)}
    art = ArtUrls("", height)
    box["art"] = art
    svc = ArtworkService(store, mapping, art, lambda: box["state"], batch=batch)
    return svc, store, mapping, box


def test_widths_follow_the_gui_height():
    assert ArtUrls("", 2160).widths() == {"poster": 800, "thumb": 1280, "fanart": 3840,
                                          "logo": 1600}
    assert ArtUrls("", 1080).widths()["poster"] == 400


def test_first_start_stores_the_key_without_work():
    svc, store, mapping, _ = rig()
    assert svc.due() is False
    assert mapping.meta_get(ART_KEY) == ArtUrls("", 2160).key()
    assert store.commits == 0


def test_due_when_the_key_differs():
    svc, _, mapping, _ = rig()
    mapping.meta_set(ART_KEY, ArtUrls("", 1080).key())
    assert svc.due() is True


def test_artwork_service_runs_only_while_idle():
    svc, store, mapping, box = rig()
    mapping.meta_set(ART_KEY, "old")
    box["state"] = state(idle=False)
    assert svc.step() is False
    box["state"] = state(playing=True)
    assert svc.step() is False
    assert store.commits == 0 and mapping.meta_get(CURSOR_KEY) is None


def test_artwork_service_resumes_at_its_cursor():
    svc, store, mapping, _ = rig(250)
    mapping.meta_set(ART_KEY, "old")
    assert svc.step() is False
    assert mapping.meta_get(CURSOR_KEY) == "%s/i099" % CID
    assert mapping.meta_get(ART_KEY) == "old"
    assert svc.step() is False
    assert mapping.meta_get(CURSOR_KEY) == "%s/i199" % CID
    assert svc.step() is True
    assert mapping.meta_get(CURSOR_KEY) == ""
    assert mapping.meta_get(ART_KEY) == ArtUrls("", 2160).key()
    assert svc.due() is False
    assert [k.kodi_id for k, _ in store.art_calls] == list(range(1, 251))
    assert store.actor_art_calls == [(ArtUrls("", 2160).widths(), 0, 100)]
    assert store.commits == 3


def test_a_new_resolution_restarts_the_run():
    svc, store, mapping, box = rig(250)
    mapping.meta_set(ART_KEY, "old")
    svc.step()
    box["art"].set_height(720)
    svc.step()
    assert mapping.meta_get(CURSOR_KEY) == "%s/i099" % CID
    assert store.art_calls[100][0].kodi_id == 1
    assert store.art_calls[100][1] == ArtUrls("", 720).widths()


def test_an_interrupted_run_is_due_again_when_the_gui_goes_back():
    svc, store, mapping, box = rig(250)
    stored = ArtUrls("", 1080).key()
    mapping.meta_set(ART_KEY, stored)
    svc.step()                                  # pages 1..100 now carry the 2160 widths
    assert svc.due() is True
    box["art"].set_height(1080)                 # back at the stored key
    assert svc.due() is True                    # a cursor towards another key is still due
    svc.step()
    assert store.art_calls[100][0].kodi_id == 1
    assert store.art_calls[100][1] == ArtUrls("", 1080).widths()


def test_actors_are_paged_like_the_items():
    svc, store, mapping, _ = rig(items=10, batch=100)
    store.actors = 230
    mapping.meta_set(ART_KEY, "old")
    assert svc.step() is False                  # the items and the first 100 actors
    assert mapping.meta_get(ACTORS_KEY) == "100"
    assert mapping.meta_get(ART_KEY) == "old"
    assert svc.step() is False
    assert svc.step() is True
    assert [(a, n) for _, a, n in store.actor_art_calls] == [(0, 100), (100, 100), (200, 100)]
    assert mapping.meta_get(ART_KEY) == ArtUrls("", 2160).key()
    assert not mapping.meta_get(ACTORS_KEY) and not mapping.meta_get(TARGET_KEY)


def test_a_settled_key_is_not_read_from_meta_again(monkeypatch):
    svc, _, mapping, _ = rig(items=3)
    mapping.meta_set(ART_KEY, "old")
    assert svc.step() is True
    monkeypatch.setattr(mapping, "meta_get", lambda key: pytest.fail("read " + key))
    assert svc.due() is False


def test_a_failed_commit_of_the_last_page_leaves_the_key_unsettled(monkeypatch):
    import contextlib
    svc, _, mapping, _ = rig(items=3)
    mapping.meta_set(ART_KEY, "old")

    real = mapping.batch

    @contextlib.contextmanager
    def failing_commit():           # the body runs, then the commit fails: rolled back
        with real():
            yield
            raise RuntimeError("database is locked")
    monkeypatch.setattr(mapping, "batch", failing_commit)
    with pytest.raises(RuntimeError):
        svc.step()
    assert svc.due() is True        # meta still holds "old": the run is not over


def test_cursor_and_target_are_written_in_one_batch():
    svc, _, mapping, _ = rig(250)
    mapping.meta_set(ART_KEY, "old")
    svc.step()
    assert mapping.batches == 1


def test_an_item_that_fails_is_logged_and_skipped(caplog):
    svc, store, mapping, _ = rig(5)
    store.broken_art = {3}
    mapping.meta_set(ART_KEY, "old")
    logger = log.get("artwork")         # does not propagate: hook the capture in
    logger.addHandler(caplog.handler)
    try:
        assert svc.step() is True
    finally:
        logger.removeHandler(caplog.handler)
    assert [k.kodi_id for k, _ in store.art_calls] == [1, 2, 4, 5]
    assert "i002" in caplog.text


UNCHECKED = Connection(CID, "s1", "https://self:8920/", "Keller", "u1", "anna", False, "d1")
CHECKED = Connection("b" * 32, "s2", "https://good:8920", "Buero", "u2", "bob", True, "d2")


def test_a_connection_that_skips_the_check_makes_its_stored_art_due():
    # v0.2 stored its art without |verifypeer=false: Kodi loads none of it
    svc, store, mapping, _ = rig(items=3)
    mapping.save_connection(CHECKED)
    assert svc.due() is False                   # first start, check on everywhere
    assert mapping.meta_get(ART_KEY) == ArtUrls("", 2160).key()   # no change for them
    mapping.save_connection(UNCHECKED)
    assert svc.due() is True
    assert svc.step() is True
    verify_of = store.verify_ofs[0]
    assert all(v is verify_of for v in store.verify_ofs)
    assert verify_of("https://self:8920/Items/x/Images/Primary/0?tag=t&maxWidth=800") is False
    assert verify_of("https://good:8920/Items/x/Images/Primary/0?tag=t&maxWidth=800") is True
    assert verify_of("http://elsewhere/Items/x/Images/Primary/0") is None
    assert svc.due() is False


def test_switching_the_check_on_again_rewrites_once_more():
    svc, store, mapping, _ = rig(items=3)
    mapping.save_connection(UNCHECKED)
    mapping.meta_set(ART_KEY, ArtUrls("", 2160).key())
    assert svc.step() is True and svc.due() is False
    off_key = mapping.meta_get(ART_KEY)
    mapping.save_connection(dataclasses.replace(UNCHECKED, verify_tls=True))
    assert svc.due() is True
    assert svc.step() is True
    assert store.verify_ofs[-1]("https://self:8920/Items/x/Images/Primary/0") is True
    assert mapping.meta_get(ART_KEY) == ArtUrls("", 2160).key() != off_key


# v0.3: music rows live in Kodi's music database (the routed store)

def music_rig(kinds, batch=4):
    from jellybear.adapters.kodi_db.routed_store import RoutedLibraryStore
    from jellybear.domain.music import kodi_db_of
    from music_fakes import BothStores
    video, music = FakeLibraryStore(), FakeLibraryStore()
    mapping = GuardedMapping(BothStores(video, music))
    for i, kind in enumerate(kinds):
        mapping.put_item(ItemRef(CID, "i%03d" % i), "L", KodiRef(kind, i + 1, None, None),
                         "e", NO_USER_DATA, kodi_db=kodi_db_of(kind))
    svc = ArtworkService(RoutedLibraryStore(video, music), mapping, ArtUrls("", 2160),
                         lambda: state(), batch=batch)
    return svc, video, music, mapping


def test_art_page_rewrites_video_then_music():
    svc, video, music, mapping = music_rig(["song", "movie", "album", "episode", "artist"])
    mapping.meta_set(ART_KEY, "old")

    assert svc.step() is False
    # one switch: the video rows of the page, then its music rows
    assert [k.kodi_id for k, _ in video.art_calls] == [2, 4]
    assert [k.kodi_id for k, _ in music.art_calls] == [1, 3]
    assert (video.commits, music.commits) == (1, 1)
    assert mapping.meta_get(CURSOR_KEY) == "%s/i003" % CID     # the last in mapping order

    # the last page: its actors are video too, before the music rows
    assert svc.step() is True
    assert [k.kodi_id for k, _ in music.art_calls] == [1, 3, 5]
    assert len(video.actor_art_calls) == 1
    assert (video.commits, music.commits) == (2, 2)
    assert mapping.meta_get(ART_KEY) == ArtUrls("", 2160).key()


def test_verify_toggle_rewrites_music_art():
    svc, video, music, mapping = music_rig(["album", "song"])
    mapping.save_connection(CHECKED)
    assert svc.due() is False
    mapping.save_connection(UNCHECKED)

    assert svc.due() is True
    assert svc.step() is True

    assert [k.kodi_type for k, _ in music.art_calls] == ["album", "song"]
    verify_of = music.verify_ofs[0]
    assert verify_of("https://self:8920/Items/al/Images/Primary/0?tag=t") is False
    assert verify_of("https://good:8920/Items/al/Images/Primary/0?tag=t") is True
    assert svc.due() is False


# M8: no music DB this run

def no_music_rig(kinds, batch=4):
    from jellybear.adapters.kodi_db.routed_store import RoutedLibraryStore
    from jellybear.domain.music import kodi_db_of
    from music_fakes import BothStores
    video, music = FakeLibraryStore(), FakeLibraryStore()
    mapping = GuardedMapping(BothStores(video, music))
    for i, kind in enumerate(kinds):
        mapping.put_item(ItemRef(CID, "i%03d" % i), "L", KodiRef(kind, i + 1, None, None),
                         "e", NO_USER_DATA, kodi_db=kodi_db_of(kind))
    svc = ArtworkService(RoutedLibraryStore(video, None), mapping, ArtUrls("", 2160),
                         lambda: state(), batch=batch)
    return svc, video, mapping


def test_music_art_without_a_music_db_is_quiet_and_leaves_the_key_open(caplog):
    import logging
    svc, video, mapping = no_music_rig(["song", "movie", "album", "episode", "artist"])
    mapping.meta_set(ART_KEY, "old")
    logger = log.get("artwork")
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.DEBUG):
            assert svc.step() is False
            assert svc.step() is True
    finally:
        logger.removeHandler(caplog.handler)

    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert caplog.text.count("music database not usable") == 1
    assert [k.kodi_id for k, _ in video.art_calls] == [2, 4]    # video art is done
    assert mapping.meta_get(ART_KEY) == "old"                   # music art still open
    assert svc.due() is False                                   # no second run this session

    # next start, music back: a fresh run redoes everything and stores the key
    again, video2, music2, mapping2 = music_rig(["song", "movie", "album", "episode", "artist"])
    mapping2.meta_set(ART_KEY, "old")
    assert again.step() is False and again.step() is True
    assert mapping2.meta_get(ART_KEY) == ArtUrls("", 2160).key()


def test_a_restart_in_a_run_that_skipped_music_does_not_store_the_key():
    svc, video, mapping = no_music_rig(["song", "movie", "album", "episode", "artist"])
    mapping.meta_set(ART_KEY, "old")
    assert svc.step() is False                      # page 1 skipped music
    from jellybear.adapters.kodi_db.routed_store import RoutedLibraryStore
    from music_fakes import BothStores
    music = FakeLibraryStore()
    restarted = ArtworkService(RoutedLibraryStore(video, music), mapping, ArtUrls("", 2160),
                               lambda: state(), batch=4)
    assert restarted.step() is True                 # the rest, music present now
    assert mapping.meta_get(ART_KEY) == "old"       # earlier music rows were not done
