"""KodiMusicSignal, RoutedSignal and the music clean notification."""
import json
import queue
from datetime import datetime, timezone

import pytest

import xbmc
import xbmcvfs
from fakes import FakeClock
from jellybear.adapters.kodi.monitor import KodiMonitor
from jellybear.adapters.kodi.music_signal import KodiMusicSignal, RoutedSignal
from jellybear.adapters.kodi.signal import ADVANCED_SETTINGS, cleans_on_update
from jellybear.domain.errors import ItemError
from jellybear.domain.model import ItemRef, KodiRef, UserData

PROFILE = "/profile/addon_data/plugin.video.jellybear/"
PLAY = "plugin://plugin.video.jellybear/play/"
IT = ItemRef("c1", "it")
SONG = KodiRef("song", 7, None, 3)
MOVIE = KodiRef("movie", 1, 1, 1)


def sent():
    return [json.loads(r) for r in xbmc.JSONRPC]


def calls(method):
    return [r["params"] for r in sent() if r["method"] == method]


def music_scans():
    return calls("AudioLibrary.Scan")


def ud(**kw):
    base = dict(played=True, play_count=3, position_seconds=0.0,
                last_played=datetime(2026, 3, 4, 5, 6, 7, tzinfo=timezone.utc), favorite=False)
    base.update(kw)
    return UserData(**base)


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def sig(clock):
    return KodiMusicSignal(PROFILE, clock)


def kodi_song(file=PLAY + "c1/it"):
    """Kodi's answer to AudioLibrary.GetSongDetails; a file of None: no such song."""
    def reply(req):
        if req["method"] == "AudioLibrary.GetSongDetails":
            if file is None:
                return {"jsonrpc": "2.0", "id": 1,
                        "error": {"code": -32602, "message": "Invalid params."}}
            return {"jsonrpc": "2.0", "id": 1, "result": {"songdetails": {"file": file}}}
        return {"jsonrpc": "2.0", "id": 1, "result": "OK"}
    xbmc.JSONRPC_REPLY["value"] = reply


@pytest.fixture(autouse=True)
def our_song():
    kodi_song()


def test_song_play_count_goes_to_audio_library(sig):
    sig.apply_user_data(SONG, ud(), total=215.0, of=IT)
    assert calls("AudioLibrary.SetSongDetails") == [
        {"songid": 7, "playcount": 3, "lastplayed": "2026-03-04 05:06:07"}]


def test_song_without_last_played_sends_the_play_count_only(sig):
    sig.apply_user_data(SONG, ud(last_played=None, play_count=0, played=False), of=IT)
    assert calls("AudioLibrary.SetSongDetails") == [{"songid": 7, "playcount": 0}]


@pytest.mark.parametrize("played,count,kodi", [(True, 0, 1), (False, 3, 0), (True, 3, 3)])
def test_song_play_count_follows_played_as_for_video(sig, played, count, kodi):
    # the video rule (signal.py) and the music writer's: a played song counts at least
    # once, and Jellyfin's count of an unplayed song is no play in Kodi
    sig.apply_user_data(SONG, ud(played=played, play_count=count, last_played=None),
                        of=IT)
    assert calls("AudioLibrary.SetSongDetails") == [{"songid": 7, "playcount": kodi}]


def test_albums_and_artists_have_no_play_state(sig):
    sig.apply_user_data(KodiRef("album", 4, None, None), ud(), of=IT)
    sig.apply_user_data(KodiRef("artist", 5, None, None), ud(), of=IT)
    assert sent() == []



@pytest.mark.parametrize("file", [PLAY + "c1/other", "smb://nas/music/song.flac", None,
                                  PLAY + "c1/song/it", PLAY + "c1/movie/it"])
def test_song_play_state_is_not_written_on_a_row_that_is_not_the_items(sig, file):
    """I4: the song row at the mapped id plays another file, or Kodi no longer has it."""
    kodi_song(file)
    with pytest.raises(ItemError):
        sig.apply_user_data(SONG, ud(), of=IT)
    assert calls("AudioLibrary.SetSongDetails") == []
    assert "file" in calls("AudioLibrary.GetSongDetails")[0]["properties"]
    assert sig.take_drift() is True
    assert sig.take_drift() is False


def test_song_play_state_is_written_on_the_items_row(sig):
    sig.apply_user_data(SONG, ud(), of=IT)
    assert len(calls("AudioLibrary.SetSongDetails")) == 1
    assert sig.take_drift() is False


def test_song_owner(sig):
    assert sig.owner("song", 7, [ItemRef("c1", "x"), IT]) == IT
    assert sig.take_drift() is True

def test_music_scan_scans_a_missing_dir_without_dialogs(sig):
    sig.batch_written()
    assert music_scans() == [{"directory": PROFILE + "no-such-dir/", "showdialogs": False}]
    assert calls("VideoLibrary.Scan") == []


def test_music_scan_waits_while_kodi_scans_music(sig, clock):
    xbmc.COND_VISIBILITY["Library.IsScanningMusic"] = True
    for _ in range(3):
        sig.batch_written()
    sig.tick()
    assert music_scans() == []
    xbmc.COND_VISIBILITY["Library.IsScanningMusic"] = False
    sig.tick()
    assert len(music_scans()) == 1
    clock.advance(5)
    sig.tick()
    assert len(music_scans()) == 1


def test_a_video_scan_does_not_hold_the_music_scan(sig):
    xbmc.COND_VISIBILITY["Library.IsScanningVideo"] = True
    sig.batch_written()
    assert len(music_scans()) == 1


def test_calls_during_our_own_music_scan_fold_into_one(sig, clock):
    sig.batch_written()
    sig.batch_written()
    assert len(music_scans()) == 1
    clock.advance(2)
    sig.tick()
    assert len(music_scans()) == 2
    clock.advance(2)
    sig.tick()
    assert len(music_scans()) == 2


def failing_scans():
    def fail(req):
        if req["method"] == "AudioLibrary.Scan":
            return {"jsonrpc": "2.0", "id": 1, "error": {"code": -1, "message": "no"}}
        return {"jsonrpc": "2.0", "id": 1, "result": "OK"}
    xbmc.JSONRPC_REPLY["value"] = fail


def test_music_scan_failure_retries_after_60_s(sig, clock):
    failing_scans()
    sig.batch_written()
    for _ in range(3):
        sig.tick()
        sig.batch_written()
    assert len(music_scans()) == 1           # paused for 60 s
    xbmc.JSONRPC_REPLY["value"] = None
    clock.advance(61)
    sig.tick()
    assert len(music_scans()) == 2
    clock.advance(61)
    sig.tick()                               # went through: nothing pending
    assert len(music_scans()) == 2
    assert len([m for m, _ in xbmc.LOGGED if "music scan signal failed" in m]) == 1


CLEAN_ON = ("<advancedsettings>"
            "<musiclibrary><cleanonupdate>true</cleanonupdate></musiclibrary>"
            "<videolibrary><cleanonupdate>true</cleanonupdate></videolibrary>"
            "</advancedsettings>")


def test_kodi21_music_cleanonupdate_still_scans(kodi_profile, clock):
    # Task 2 check 3: with <musiclibrary><cleanonupdate> on, the empty AudioLibrary.Scan
    # runs no music clean on Kodi 21 or 22, so the music signal has no exception: the
    # scan goes out with cleanonupdate on, where Kodi and the video signal read it
    (kodi_profile / "advancedsettings.xml").write_text(CLEAN_ON, encoding="utf-8")
    assert cleans_on_update(xbmcvfs.translatePath(ADVANCED_SETTINGS))   # the file is live
    sig = KodiMusicSignal(PROFILE, clock)
    sig.batch_written()
    clock.advance(5)
    sig.batch_written()
    assert len(music_scans()) == 2 and xbmc.BUILTINS == []


class FakeSignal:
    def __init__(self, refresh_only=False):
        self.calls = []
        self.refresh_only = refresh_only
        self.drift = False

    def apply_user_data(self, kref, ud, *, total=None, of):
        self.calls.append(("apply_user_data", kref, total, of))

    def owner(self, kodi_type, kodi_id, refs):
        self.calls.append(("owner", kodi_type, kodi_id))
        return refs[0]

    def take_drift(self):
        self.calls.append(("take_drift",))
        return self.drift

    def batch_written(self):
        self.calls.append(("batch_written",))

    def tick(self):
        self.calls.append(("tick",))

    def is_echo(self, kodi_type, kodi_id):
        self.calls.append(("is_echo", kodi_type, kodi_id))
        return True


def routed_signal(written):
    video, music = FakeSignal(), FakeSignal()
    return RoutedSignal(video, music, lambda: written), video, music


def test_routed_signal_scans_what_was_written():
    sig, video, music = routed_signal(frozenset({"music"}))
    sig.batch_written()
    assert video.calls == [] and music.calls == [("batch_written",)]
    sig, video, music = routed_signal(frozenset())
    sig.batch_written()
    assert video.calls == [("batch_written",)] and music.calls == []
    sig, video, music = routed_signal(frozenset({"video", "music"}))
    sig.batch_written()
    assert video.calls == [("batch_written",)] and music.calls == [("batch_written",)]


def test_routed_signal_routes_user_data_by_kodi_db():
    sig, video, music = routed_signal(frozenset())
    sig.apply_user_data(SONG, ud(), total=1.0, of=IT)
    sig.apply_user_data(MOVIE, ud(), total=2.0, of=IT)
    assert music.calls == [("apply_user_data", SONG, 1.0, IT)]
    assert video.calls == [("apply_user_data", MOVIE, 2.0, IT)]


def test_routed_signal_asks_the_owner_in_the_row_s_db():
    sig, video, music = routed_signal(frozenset())
    assert sig.owner("song", 7, [IT]) == IT
    assert sig.owner("movie", 1, [IT]) == IT
    assert music.calls == [("owner", "song", 7)] and video.calls == [("owner", "movie", 1)]


def test_routed_signal_takes_the_drift_of_both():
    sig, video, music = routed_signal(frozenset())
    assert sig.take_drift() is False
    music.drift = True
    assert sig.take_drift() is True
    assert video.calls.count(("take_drift",)) == 2 and music.calls.count(("take_drift",)) == 2


def test_routed_signal_ticks_both_and_leaves_the_rest_to_video():
    sig, video, music = routed_signal(frozenset())
    sig.tick()
    assert sig.is_echo("song", 7) is True
    assert music.calls == [("tick",)]
    assert video.calls == [("tick",), ("is_echo", "song", 7)]


def test_routed_signal_without_music():
    video = FakeSignal()
    sig = RoutedSignal(video, None, lambda: frozenset({"music"}))
    sig.batch_written()
    sig.tick()
    with pytest.raises(ItemError, match="music library not available"):
        sig.apply_user_data(SONG, ud(), of=IT)     # the callers keep the old mapped play state
    assert video.calls == [("tick",)]


def refresh_routed(written, *, refresh_only=True, with_music=True):
    video = FakeSignal(refresh_only)
    music, scan_only = FakeSignal(), FakeSignal()
    sig = RoutedSignal(video, music if with_music else None, lambda: written,
                       scan_only=scan_only)
    return sig, video, music, scan_only


def test_kodi21_refresh_only_video_write_resets_the_flags_with_one_music_scan():
    sig, video, music, scan_only = refresh_routed(frozenset({"video"}))
    sig.batch_written()
    assert video.calls == [("batch_written",)]
    assert music.calls == [("batch_written",)] and scan_only.calls == []


def test_video_and_music_written_send_one_music_scan():
    sig, video, music, scan_only = refresh_routed(frozenset({"video", "music"}))
    sig.batch_written()
    assert music.calls == [("batch_written",)] and scan_only.calls == []


def test_no_flag_reset_when_the_video_scan_resets_them_itself():
    sig, video, music, scan_only = refresh_routed(frozenset({"video"}), refresh_only=False)
    sig.batch_written()
    assert music.calls == [] and scan_only.calls == []


def test_a_music_only_batch_sends_one_music_scan_and_no_video_call():
    sig, video, music, scan_only = refresh_routed(frozenset({"music"}))
    sig.batch_written()
    assert video.calls == [] and music.calls == [("batch_written",)]


def test_music_written_without_a_music_signal_sends_no_scan():
    sig, video, music, scan_only = refresh_routed(frozenset({"music"}), with_music=False)
    sig.batch_written()
    assert video.calls == [] and scan_only.calls == []


def test_without_music_the_scan_only_signal_resets_the_flags_and_is_ticked():
    sig, video, music, scan_only = refresh_routed(frozenset({"video"}), with_music=False)
    sig.batch_written()
    sig.tick()
    with pytest.raises(ItemError):
        sig.apply_user_data(SONG, ud(), of=IT)
    assert scan_only.calls == [("batch_written",), ("tick",)]
    assert music.calls == []


def test_monitor_queues_the_music_clean():
    events = queue.Queue()
    KodiMonitor(events).onNotification("xbmc", "AudioLibrary.OnCleanFinished", "null")
    KodiMonitor(events).onNotification("xbmc", "AudioLibrary.OnScanFinished", "null")
    assert [n.method for n in events.queue] == ["AudioLibrary.OnCleanFinished"]
