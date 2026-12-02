import json
from datetime import datetime, timezone

import pytest

import xbmc
from fakes import FakeClock
from jellybear.adapters.kodi import jsonrpc
from jellybear.adapters.kodi.signal import KodiJsonRpcSignal
from jellybear.domain.errors import ItemError
from jellybear.domain.model import ItemRef, KodiRef, UserData

PROFILE = "/profile/addon_data/plugin.video.jellybear/"
PLAY = "plugin://plugin.video.jellybear/play/"
IT = ItemRef("c1", "it")        # the mapped item; Kodi's row plays its URL unless told
OWN = object()                  # kodi_has: the row plays IT's URL of the asked kind


def sent():
    return [json.loads(r) for r in xbmc.JSONRPC]


def scans():
    return [r for r in sent() if r["method"] == "VideoLibrary.Scan"]


def details_sent():
    return [r for r in sent() if r["method"].startswith("VideoLibrary.Set")]


def kodi_has(playcount=None, lastplayed=None, file=OWN):
    """Kodi's answer to Get*Details: the row's file, its current playcount and lastplayed
    (None: not in the answer). A file of None: Kodi has no such row."""
    def reply(req):
        if req["method"].startswith("VideoLibrary.Get"):
            if file is None:
                return {"jsonrpc": "2.0", "id": 1,
                        "error": {"code": -32602, "message": "Invalid params."}}
            key = ("musicvideodetails" if "MusicVideo" in req["method"] else
                   "moviedetails" if "Movie" in req["method"] else "episodedetails")
            kind = key[:-len("details")]
            row = {"file": PLAY + "c1/%s/it" % kind if file is OWN else file}
            if playcount is not None:
                row.update(playcount=playcount, lastplayed=lastplayed)
            return {"jsonrpc": "2.0", "id": 1, "result": {key: row}}
        return {"jsonrpc": "2.0", "id": 1, "result": "OK"}
    xbmc.JSONRPC_REPLY["value"] = reply


@pytest.fixture(autouse=True)
def our_row():
    """By default Kodi's row plays IT's URL and its play count is not known."""
    kodi_has()


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def sig(clock):
    return KodiJsonRpcSignal(PROFILE, clock)


def ud(**kw):
    base = dict(played=True, play_count=2, position_seconds=0.0,
                last_played=datetime(2026, 3, 4, 5, 6, 7, tzinfo=timezone.utc), favorite=False)
    base.update(kw)
    return UserData(**base)


def test_call_raises_on_error():
    xbmc.JSONRPC_REPLY["value"] = lambda req: {"jsonrpc": "2.0", "id": 1,
                                                "error": {"code": -32602, "message": "bad"}}
    with pytest.raises(RuntimeError, match="bad"):
        jsonrpc.call("Foo.Bar", x=1)


def test_call_returns_result():
    xbmc.JSONRPC_REPLY["value"] = lambda req: {"jsonrpc": "2.0", "id": 1, "result": {"a": req["params"]["x"]}}
    assert jsonrpc.call("Foo.Bar", x=1) == {"a": 1}


def test_user_data_goes_through_set_details_and_is_an_echo(sig):
    sig.apply_user_data(KodiRef("movie", 7, 1, 2), ud(position_seconds=90.5), total=7200.0,
                        of=IT)
    req = details_sent()[0]
    assert req["method"] == "VideoLibrary.SetMovieDetails"
    assert req["params"] == {"movieid": 7, "playcount": 2, "lastplayed": "2026-03-04 05:06:07",
                             "resume": {"position": 90.5, "total": 7200.0}}
    assert sig.is_echo("movie", 7) is True
    assert sig.is_echo("movie", 7) is False  # consumed
    assert sig.is_echo("movie", 8) is False


def test_musicvideo_play_state_through_jsonrpc(sig):
    sig.apply_user_data(KodiRef("musicvideo", 9, 1, 2), ud(position_seconds=42.5), total=210.0,
                        of=IT)
    req = details_sent()[0]
    assert req["method"] == "VideoLibrary.SetMusicVideoDetails"
    assert req["params"] == {"musicvideoid": 9, "playcount": 2, "lastplayed": "2026-03-04 05:06:07",
                             "resume": {"position": 42.5, "total": 210.0}}


def test_musicvideo_echo_is_dropped(sig):
    kodi_has(0, None)
    sig.apply_user_data(KodiRef("musicvideo", 9, 1, 2), ud(), of=IT)
    assert sig.is_echo("musicvideo", 9) is True
    assert sig.is_echo("musicvideo", 9) is False   # consumed


def test_musicvideo_echo_not_armed_when_kodi_already_has_the_state(sig):
    kodi_has(2, "2026-03-04 05:06:07")
    sig.apply_user_data(KodiRef("musicvideo", 9, 1, 2), ud(), of=IT)
    assert sig.is_echo("musicvideo", 9) is False


def test_episode_without_total_sends_position_only(sig):
    sig.apply_user_data(KodiRef("episode", 3, 1, 2), ud(last_played=None), of=IT)
    req = details_sent()[0]
    assert req["method"] == "VideoLibrary.SetEpisodeDetails"
    assert req["params"] == {"episodeid": 3, "playcount": 2, "resume": {"position": 0.0}}


def test_echo_expires_after_10s(sig, clock):
    sig.apply_user_data(KodiRef("movie", 7, 1, 2), ud(), of=IT)
    clock.advance(10.5)
    assert sig.is_echo("movie", 7) is False


def test_echo_still_valid_before_10s(sig, clock):
    sig.apply_user_data(KodiRef("movie", 7, 1, 2), ud(), of=IT)
    clock.advance(9.0)
    assert sig.is_echo("movie", 7) is True



def gets():
    return [r for r in sent() if r["method"].startswith("VideoLibrary.Get")]


@pytest.mark.parametrize("kind", ["movie", "musicvideo", "episode"])
def test_play_state_is_written_on_a_row_that_plays_the_items_url(sig, kind):
    sig.apply_user_data(KodiRef(kind, 7, 1, 2), ud(), of=IT)
    assert "file" in gets()[0]["params"]["properties"]
    assert len(details_sent()) == 1
    assert sig.take_drift() is False


@pytest.mark.parametrize("file", [PLAY + "c1/movie/other", PLAY + "c2/movie/it",
                                  PLAY + "c1/movie/it/", PLAY + "c1/it", PLAY + "c1/episode/it",
                                  PLAY + "c1/Movie/it", "smb://nas/plex/Film.mkv", None])
def test_play_state_is_not_written_on_a_row_that_is_not_the_items_any_more(sig, file):
    """I4: Kodi reused the id (another add-on's row, another item of ours) or the row is
    gone: nothing goes to Kodi, no echo is armed, and the row counts as drift."""
    kodi_has(0, "", file=file)
    with pytest.raises(ItemError):
        sig.apply_user_data(KodiRef("movie", 7, 1, 2), ud(), of=IT)
    assert details_sent() == []
    assert sig.is_echo("movie", 7) is False
    assert sig.take_drift() is True
    assert sig.take_drift() is False        # once


@pytest.mark.parametrize("kind", ["movie", "musicvideo", "episode"])
def test_the_row_must_play_the_kind_url_not_the_old_one(sig, kind):
    """0.3.1: a video row plays play/<cid>/<kind>/<id>; a row still holding the old form
    play/<cid>/<id> is not the item's (Task 4 moves it first)."""
    kodi_has(file=PLAY + "c1/%s/it" % kind)
    sig.apply_user_data(KodiRef(kind, 7, 1, 2), ud(), of=IT)
    assert sig.owner(kind, 7, [IT]) == IT
    assert sig.take_drift() is False
    kodi_has(file=PLAY + "c1/it")
    with pytest.raises(ItemError):
        sig.apply_user_data(KodiRef(kind, 7, 1, 2), ud(), of=IT)
    assert sig.owner(kind, 7, [IT]) is None
    assert sig.take_drift() is True


def test_an_unreadable_row_is_not_written(sig):
    xbmc.JSONRPC_REPLY["value"] = lambda req: {"jsonrpc": "2.0", "id": 1, "result": "OK"}
    with pytest.raises(ItemError):
        sig.apply_user_data(KodiRef("episode", 3, 1, 2), ud(), of=IT)
    assert details_sent() == []


def test_owner_is_the_mapped_item_whose_url_the_row_plays(sig):
    other = ItemRef("c1", "other")
    assert sig.owner("movie", 7, [other, IT]) == IT
    assert sig.take_drift() is True         # the other mapping row names a row not its own
    assert sig.owner("episode", 3, [IT]) == IT
    assert sig.take_drift() is False
    assert "file" in gets()[0]["params"]["properties"]


@pytest.mark.parametrize("file", ["smb://nas/plex/Film.mkv", None, PLAY + "c1/it",
                                  PLAY + "c1/episode/it"])
def test_no_owner_for_a_row_that_plays_none_of_the_mapped_items(sig, file):
    kodi_has(file=file)
    assert sig.owner("movie", 7, [IT]) is None
    assert sig.take_drift() is True

def test_batch_signal_scans_a_missing_dir_without_dialogs(sig):
    sig.batch_written()
    assert [r["params"] for r in scans()] == [
        {"directory": PROFILE + "no-such-dir/", "showdialogs": False}]


def test_batch_signal_is_single_flight_while_scanning(sig, clock):
    xbmc.COND_VISIBILITY["Library.IsScanningVideo"] = True
    for _ in range(5):
        sig.batch_written()
    sig.tick()
    assert scans() == []
    xbmc.COND_VISIBILITY["Library.IsScanningVideo"] = False
    sig.tick()
    assert len(scans()) == 1
    clock.advance(5)
    sig.tick()
    assert len(scans()) == 1


def test_calls_during_our_own_outstanding_scan_fold_into_one(sig, clock):
    sig.batch_written()
    sig.batch_written()
    sig.batch_written()
    assert len(scans()) == 1
    clock.advance(2)
    sig.tick()
    assert len(scans()) == 2
    clock.advance(2)
    sig.tick()
    assert len(scans()) == 2


def test_never_calls_update_library_without_path(sig):
    xbmc.COND_VISIBILITY["Library.IsScanningVideo"] = True
    sig.batch_written()
    xbmc.COND_VISIBILITY["Library.IsScanningVideo"] = False
    sig.tick()
    assert not [b for b in xbmc.BUILTINS if b.startswith("UpdateLibrary")]


@pytest.mark.parametrize("played, count, kodi", [(False, 27, 0), (True, 0, 1), (True, 3, 3)])
def test_kodi_playcount_follows_played_not_the_servers_play_count(sig, played, count, kodi):
    """Kodi counts an item with a play count as watched; Jellyfin counts plays of unplayed
    items too. As the DB writer does."""
    sig.apply_user_data(KodiRef("episode", 3, 1, 2), ud(played=played, play_count=count),
                        of=IT)
    assert details_sent()[0]["params"]["playcount"] == kodi


def test_resume_alone_is_no_echo_since_kodi_announces_nothing(sig):
    """Kodi announces OnUpdate for SetMovieDetails only when playcount or lastplayed change;
    an armed echo would swallow the user's next reset from Kodi's menu."""
    kodi_has(2, "2026-03-04 05:06:07")
    sig.apply_user_data(KodiRef("movie", 7, 1, 2), ud(position_seconds=90.5), total=7200.0,
                        of=IT)
    assert details_sent()[0]["params"]["resume"] == {"position": 90.5, "total": 7200.0}
    assert sig.is_echo("movie", 7) is False


@pytest.mark.parametrize("playcount, lastplayed", [(1, "2026-03-04 05:06:07"),
                                                    (2, "2026-01-01 00:00:00"), (0, "")])
def test_changed_playcount_or_lastplayed_is_an_echo(sig, playcount, lastplayed):
    kodi_has(playcount, lastplayed)
    sig.apply_user_data(KodiRef("episode", 3, 1, 2), ud(), of=IT)
    assert sig.is_echo("episode", 3) is True


def test_without_last_played_only_the_playcount_counts(sig):
    kodi_has(2, "2026-01-01 00:00:00")
    sig.apply_user_data(KodiRef("episode", 3, 1, 2), ud(last_played=None), of=IT)
    assert sig.is_echo("episode", 3) is False


def failing_scans():
    def fail(req):
        if req["method"] == "VideoLibrary.Scan":
            return {"jsonrpc": "2.0", "id": 1, "error": {"code": -1, "message": "no"}}
        return {"jsonrpc": "2.0", "id": 1, "result": "OK"}
    xbmc.JSONRPC_REPLY["value"] = fail


def test_failed_scan_stays_pending(sig, clock):
    failing_scans()
    sig.batch_written()                      # not busy: scans at once and fails
    assert len(scans()) == 1
    xbmc.JSONRPC_REPLY["value"] = None
    clock.advance(61)
    sig.tick()                               # still pending: scans again
    assert len(scans()) == 2
    clock.advance(5)
    sig.tick()                               # the second one went through
    assert len(scans()) == 2


def test_a_scan_that_keeps_failing_backs_off_and_warns_once(sig, clock):
    failing_scans()
    sig.batch_written()
    for _ in range(5):
        sig.tick()
        sig.batch_written()
    assert len(scans()) == 1                 # paused for 60 s
    clock.advance(61)
    sig.tick()
    clock.advance(61)
    sig.tick()
    assert len(scans()) == 3
    assert len([m for m, _ in xbmc.LOGGED if "scan signal failed" in m]) == 1


CLEAN_ON = ("<advancedsettings><videolibrary><cleanonupdate>true</cleanonupdate>"
            "</videolibrary></advancedsettings>")


def signal_on(clock, tmp_path, major, text=None):
    path = tmp_path / "advancedsettings.xml"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    return KodiJsonRpcSignal(PROFILE, clock, kodi_major=major, advanced_settings=str(path))


def test_kodi21_with_cleanonupdate_refreshes_the_container_instead_of_scanning(clock,
                                                                               tmp_path):
    # Kodi 21 cleans the whole library after a scan of a missing dir: no scan at all
    sig = signal_on(clock, tmp_path, 21, CLEAN_ON)
    sig.batch_written()
    clock.advance(5)
    sig.batch_written()
    sig.tick()
    assert scans() == []
    assert xbmc.BUILTINS == ["Container.Refresh", "Container.Refresh"]
    told = [m for m, level in xbmc.LOGGED if "cleanonupdate" in m]
    assert len(told) == 1 and "widgets" in told[0]


def test_kodi21_refresh_waits_for_the_video_to_end(clock, tmp_path):
    sig = signal_on(clock, tmp_path, 21, CLEAN_ON)
    xbmc.COND_VISIBILITY["Player.HasVideo"] = True
    sig.batch_written()
    sig.tick()
    assert xbmc.BUILTINS == []
    xbmc.COND_VISIBILITY["Player.HasVideo"] = False
    sig.tick()
    sig.tick()
    assert xbmc.BUILTINS == ["Container.Refresh"] and scans() == []


def test_kodi21_refresh_waits_for_the_user_to_leave_a_jellybear_folder(clock, tmp_path):
    # a refresh re-runs the plugin (server round trip, busy dialog): hold it, send it later
    folder = "String.StartsWith(Container.FolderPath,plugin://plugin.video.jellybear/)"
    sig = signal_on(clock, tmp_path, 21, CLEAN_ON)
    xbmc.COND_VISIBILITY[folder] = True
    sig.batch_written()
    sig.tick()
    assert xbmc.BUILTINS == []
    xbmc.COND_VISIBILITY[folder] = False
    sig.tick()
    sig.tick()
    assert xbmc.BUILTINS == ["Container.Refresh"] and scans() == []


@pytest.mark.parametrize("major,text,expected", [
    (21, CLEAN_ON, True), (22, CLEAN_ON, False), (21, None, False)])
def test_refresh_only_tells_whether_kodi_21_cleans_on_update(clock, tmp_path, major, text,
                                                              expected):
    assert signal_on(clock, tmp_path, major, text).refresh_only is expected


@pytest.mark.parametrize("major,text", [
    (22, CLEAN_ON),             # Kodi 22 skips the clean for a scan that found nothing
    (21, None),                 # no advancedsettings.xml
    (21, "<advancedsettings><videolibrary><cleanonupdate>false</cleanonupdate>"
         "</videolibrary></advancedsettings>"),
    (21, "<advancedsettings><videolibrary>"),           # broken: off
    (21, "<other><videolibrary><cleanonupdate>true</cleanonupdate></videolibrary></other>"),
    (None, CLEAN_ON),
])
def test_scan_signal_stays_without_kodi21_cleanonupdate(clock, tmp_path, major, text):
    sig = signal_on(clock, tmp_path, major, text)
    sig.batch_written()
    assert len(scans()) == 1 and xbmc.BUILTINS == []


def test_cleanonupdate_is_read_once(clock, tmp_path):
    sig = signal_on(clock, tmp_path, 21, None)
    (tmp_path / "advancedsettings.xml").write_text(CLEAN_ON, encoding="utf-8")
    sig.batch_written()
    assert len(scans()) == 1
