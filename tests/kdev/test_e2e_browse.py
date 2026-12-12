"""Browse mode end to end in a kodi-dev worker: libraries on Durchsuchen walked as plugin
folders, a title played and reported from there, a playlist played whole by Kodi. No DB writes.

Run on one worker at a time (``KDEV_INSTANCE``), seeded with
``tools/kdev_seed.py --add "tester:Movies,Shows=browse,Music=browse"``.
"""
import time
from urllib.parse import parse_qs, urlparse

import pytest

from browse_helpers import (browse_url, cid_of_tester, database_bytes, databases_at_rest,
                            directory, from_the_start, gui_idle, gui_items, item_id, labels,
                            open_folder, playlist_url, root_entries, set_played,
                            wait_shown)
from browse_helpers import kdev_mix  # noqa: F401  (session fixture)
from music_helpers import audio_player, audio_position, our_songs
from kdev_helpers import (OURS, choose, close_dialogs, context_menu, jellybear_db, label,
                          log_offset, log_since, ours, play, position, read_db, restart_kodi, seek, stop,
                          video_player, wait_for)

pytestmark = pytest.mark.kdev

SETUP, PLAYLISTS = 32002, 32241


def _series(worker) -> str:
    shows = worker.seed["libraries"]["Shows"]
    found = worker.jf("GET", "/Items?ParentId=%s&userId=%s" % (shows, worker.user_id))
    return next(i["Id"] for i in found["Items"] if i["Name"] == "Kdev Show")


def _season(worker, cid) -> str:
    seasons = directory(worker, browse_url(cid, _series(worker)), ["title"])
    assert [s["label"] for s in seasons] == ["Season 1"]
    return seasons[0]["file"].rsplit("/", 1)[1]


def _kodi_rows_of(worker, item: str) -> dict:
    """Kodi's rows for our play URL of the item: files, bookmark, and any library row."""
    files = read_db(worker.video_db,
                    "SELECT idFile FROM files WHERE strFilename LIKE ?",
                    ("%s%%/%s" % (OURS + "play/", item),))
    ids = tuple(r[0] for r in files) or (-1,)
    marks = ",".join("?" * len(ids))
    return {
        "files": len(files),
        "bookmark": [round(r[0]) for r in read_db(
            worker.video_db, "SELECT timeInSeconds FROM bookmark WHERE idFile IN (%s)" % marks,
            ids)],
        "library": sum(read_db(worker.video_db,
                               "SELECT count(*) FROM %s WHERE idFile IN (%s)" % (t, marks),
                               ids)[0][0] for t in ("movie", "episode", "musicvideo")),
    }


def _mapped(worker, item: str) -> list:
    return read_db(worker.addon_data + "/jellybear.db",
                   "SELECT kodi_type, kodi_id FROM item_map WHERE item_id=?", (item,))


def test_root_shows_browse_libraries_and_playlists(worker, kdev_mix):
    """kdev_mix: Jellyfin shows the Playlists view only once a playlist was made, and a
    fresh worker has none."""
    cid = cid_of_tester(worker)
    root = root_entries(worker)
    names = [f["label"] for f in root]
    # the server's view order (Music before Shows), then playlists, then the setup
    assert names == ["Music", "Shows", label(worker, PLAYLISTS), label(worker, SETUP)]
    assert root[1]["file"] == browse_url(cid, worker.seed["libraries"]["Shows"])
    assert root[2]["file"] == "%splaylists/%s" % (OURS, cid)
    assert [f["filetype"] for f in root] == ["directory"] * 3 + ["file"]


def _choose_modes(worker, modes: dict) -> None:
    """Libraries (by name) on browse or off; the plugin reads the choice on every listing."""
    for name, mode in modes.items():
        jellybear_db(worker, "UPDATE library_choice SET mode=? WHERE library_id=?",
                     (mode, worker.seed["libraries"][name]))


def test_playlists_fit_the_chosen_libraries(worker, kdev_mix):
    """An audio playlist needs a chosen music library, a video playlist a chosen video one;
    the root's Playlists entry hides when none fits."""
    cid = cid_of_tester(worker)
    songs = worker.jf("POST", "/Playlists", {"Name": "Kdev Songs", "MediaType": "Audio",
                                             "UserId": worker.user_id})["Id"]
    url = "%splaylists/%s" % (OURS, cid)
    saved = jellybear_db(worker, "SELECT library_id, mode FROM library_choice")

    def listed():
        return {f["label"] for f in directory(worker, url)} & {"Kdev Mix", "Kdev Songs"}

    def root_has_playlists():
        return label(worker, PLAYLISTS) in [f["label"] for f in root_entries(worker)]
    try:
        # the service caches its answers for a moment: wait until both playlists are in
        wait_for(lambda: listed() == {"Kdev Mix", "Kdev Songs"}, 30, "both playlists", interval=1)
        _choose_modes(worker, {"Music": "off"})
        assert listed() == {"Kdev Mix"} and root_has_playlists()
        _choose_modes(worker, {"Music": "browse", "Movies": "off", "Shows": "off"})
        assert listed() == {"Kdev Songs"} and root_has_playlists()
        _choose_modes(worker, {"Music": "off"})
        assert not directory(worker, url) and not root_has_playlists()
    finally:
        for library_id, mode in saved:
            jellybear_db(worker, "UPDATE library_choice SET mode=? WHERE library_id=?",
                         (mode, library_id))
        worker.jf("DELETE", "/Items/%s" % songs)
    assert "Kdev Mix" in listed()


def test_root_lists_in_process_without_the_service(worker, kdev):
    """No service port: the root's threads (one per connection) list in the plugin process,
    with Kodi's getters called from those threads."""
    port = labels(worker, "Window(10000).Property(jellybear.ipc.port)")
    port = port["Window(10000).Property(jellybear.ipc.port)"]
    assert port
    expected = [f["label"] for f in directory(worker, OURS)]
    offset = log_offset(worker)
    kdev("builtin", "ClearProperty(jellybear.ipc.port,10000)")
    try:
        assert [f["label"] for f in directory(worker, OURS)] == expected
        shows = directory(worker, browse_url(cid_of_tester(worker), worker.seed["libraries"]["Shows"]))
        assert {"Breaking Bad", "Kdev Show"} <= {f["label"] for f in shows}
    finally:
        kdev("builtin", "SetProperty(jellybear.ipc.port,%s,10000)" % port)
    log = log_since(worker, offset)
    assert "listing in-process" in log
    assert "Traceback" not in "\n".join(l for l in log.splitlines() if "jellybear" in l)


def test_show_tree_down_to_episodes(worker):
    cid = cid_of_tester(worker)
    episodes = directory(worker, browse_url(cid, _season(worker, cid)), [
        "title", "season", "episode", "showtitle", "runtime", "streamdetails", "resume"])
    assert [(e["label"], e["season"], e["episode"]) for e in episodes] == [
        ("Pilot", 1, 1), ("Second", 1, 2), ("Third", 1, 3)]
    for e in episodes:
        assert e["filetype"] == "file" and e["type"] == "episode"
        assert e["file"].startswith(OURS + "play/%s/" % cid)
        assert e["showtitle"] == "Kdev Show" and e["runtime"] == 600
        video = e["streamdetails"]["video"][0]      # VideoStreamDetail(hdrtype=…) taken
        assert video["codec"] == "h264" and video["width"] == 640 and video["hdrtype"] == ""
        assert e["streamdetails"]["audio"][0]["codec"] == "aac"


def test_a_big_folder_lists_whole(worker, kdev):
    """Bulk (1000 movies, not chosen: a folder URL needs only a known connection): all 1000
    in one list with no "More" row, so the skin's jump and Kodi's sort see the whole folder.
    A ?start= of a 0.3.2 "More" row opens the whole folder too."""
    views = worker.jf("GET", "/UserViews?userId=%s" % worker.user_id)["Items"]
    bulk = browse_url(cid_of_tester(worker),
                      next(v["Id"] for v in views if v["Name"] == "Bulk"))
    whole = directory(worker, bulk)
    # the music e2e renames a title on the same worker: the number is the order
    assert [e["label"][:9] for e in whole] == ["Bulk %04d" % i for i in range(1000)]
    assert {e["filetype"] for e in whole} == {"file"}
    assert len(directory(worker, bulk + "?start=200")) == 1000

    open_folder(worker, kdev, bulk)
    try:
        kdev("builtin", "Container.SetSortMethod(1)")       # SortByLabel
        kdev("builtin", "Container.SetSortDirection")
        order = "Container.SortOrder"
        wait_for(lambda: labels(worker, order)[order] == "Descending", 5, "descending")
        shown = labels(worker, "Container.NumItems", "Container.ListItemAbsolute(1).Label",
                       "Container.ListItemAbsolute(1000).Label")
        assert shown == {"Container.NumItems": "1000",
                         "Container.ListItemAbsolute(1).Label": "Bulk 0999",
                         "Container.ListItemAbsolute(1000).Label": "Bulk 0000"}
    finally:
        kdev("builtin", "Container.SetSortDirection")       # Kodi keeps it for the path
        close_dialogs(kdev)


def test_series_properties_reach_kodi(worker, kdev):
    open_folder(worker, kdev, browse_url(cid_of_tester(worker), worker.seed["libraries"]["Shows"]))
    try:
        shows = gui_items(worker, "Property(TotalEpisodes)")
        assert shows["Kdev Show"]["Property(TotalEpisodes)"] == "3"
    finally:
        close_dialogs(kdev)


def test_episode_plays_and_reports(worker, stopped):
    cid = cid_of_tester(worker)
    pilot = item_id(worker, "Kdev Show Pilot")
    from_the_start(worker, "Kdev Show Pilot")
    files = directory(worker, browse_url(cid, _season(worker, cid)))
    url = next(f["file"] for f in files if f["label"] == "Pilot")
    gui_idle(worker)
    play(worker, {"file": url})

    def now_playing():
        return [s for s in worker.jf("GET", "/Sessions")
                if s.get("NowPlayingItem", {}).get("Id") == pilot]
    wait_for(now_playing, 15, "Pilot in /Sessions", interval=0.5)
    seek(worker, 120)
    wait_for(lambda: now_playing()[0]["PlayState"].get("PositionTicks", 0) > 110e7, 20,
             "position 120 s reported", interval=1)
    stop(worker)
    wait_for(lambda: 110 <= worker.userdata("Kdev Show Pilot")["PositionSeconds"] <= 135, 20,
             "server position ~120 s", interval=0.5)
    # no row of ours: not mapped, no library row; Kodi's own file state is Kodi's
    assert _mapped(worker, pilot) == []
    # Kodi saves its file state of the play URL a moment after the stop
    def saved():
        rows = _kodi_rows_of(worker, pilot)
        return rows if rows["files"] else None
    rows = wait_for(saved, 10, "Kodi's files row")
    assert rows["library"] == 0, rows


def test_list_refreshes_after_stop(worker, kdev, stopped):
    """The season list on screen shows Second's new resume point within 5 s of the stop.
    No refresh of ours: Kodi lists the folder again itself when it leaves the player, and
    the stop dropped the cached listing, so that listing has the new point."""
    cid = cid_of_tester(worker)
    from_the_start(worker, "Kdev Show Second")
    season = browse_url(cid, _season(worker, cid))
    open_folder(worker, kdev, season)
    try:
        wait_shown(worker, "Second", {"PercentPlayed": "0"}, 10)
        url = next(f["file"] for f in directory(worker, season) if f["label"] == "Second")
        gui_idle(worker)
        play(worker, {"file": url})
        seek(worker, 180)
        time.sleep(2)       # Kodi plays on from 180 s
        stop(worker)
        stopped_at = time.monotonic()
        wait_for(lambda: labels(worker, "Container.FolderPath")["Container.FolderPath"]
                 == season, 5, "season list back")
        wait_shown(worker, "Second", {"PercentPlayed": "30"},
                   max(0.1, 5 - (time.monotonic() - stopped_at)))
        assert time.monotonic() - stopped_at < 5
    finally:
        close_dialogs(kdev)


def test_server_state_wins_over_kodis_own(worker, kdev, stopped):
    """P3: started from the list, Third gets a bookmark of Kodi's own at 240 s. Marked
    played on the server (position 0), the list shows it watched at 0 % although Kodi's
    bookmark stays, and starting it again asks nothing and plays from the start."""
    cid = cid_of_tester(worker)
    from_the_start(worker, "Kdev Show Third")
    season = browse_url(cid, _season(worker, cid))
    third = item_id(worker, "Kdev Show Third")
    open_folder(worker, kdev, season)
    try:
        # started from the list, so Kodi saves its own bookmark of the play URL
        def focused():
            if labels(worker, "ListItem.Label")["ListItem.Label"] == "Third":
                return True
            kdev("action", "down")
            return False
        menu = "Window.IsActive(contextmenu)"

        def started():
            if worker.rpc("XBMC.GetInfoBooleans", {"booleans": [menu]})[menu]:
                return "asked"
            return position(worker) > 0

        def start_third() -> None:
            """Kodi's play key on Third; "Resume from …" fails it."""
            for attempt in range(3):    # a key pressed while the list reloads gets lost
                wait_for(focused, 10, "Third focused", interval=0.5)
                gui_idle(worker)
                worker.rpc("Input.ExecuteAction", {"action": "play"})
                try:
                    outcome = wait_for(started, 8, "Third playing")
                    break
                except AssertionError:
                    if attempt == 2 or worker.rpc("Player.GetActivePlayers"):
                        raise
            assert outcome is True, "Kodi offers to resume from its own bookmark"
        start_third()
        seek(worker, 240)
        time.sleep(2)
        stop(worker)
        wait_for(lambda: [s for s in _kodi_rows_of(worker, third)["bookmark"] if s >= 230], 10,
                 "Kodi's own bookmark")
        wait_for(lambda: worker.userdata("Kdev Show Third")["PositionSeconds"] > 200, 20,
                 "server position ~240 s")

        # the stop report is in: a late one would move the position back after the mark
        wait_for(lambda: not [x for x in worker.jf("GET", "/Sessions")
                              if x.get("NowPlayingItem", {}).get("Id") == third], 20,
                 "Third's session ended", interval=0.5)
        set_played(worker, "Kdev Show Third", True)     # watched elsewhere: position 0
        wait_for(lambda: worker.userdata("Kdev Show Third")["PositionSeconds"] == 0, 10,
                 "Third at 0 on the server")
        # the websocket event drops the cached listing; the plugin lists the server's state
        listed = []

        def server_state_listed():
            listed[:] = [(e["resume"]["position"], e["playcount"])
                         for e in directory(worker, season, ["resume", "playcount"])
                         if e["label"] == "Third"]
            return listed[0][0] == 0 and listed[0][1] > 0
        try:
            wait_for(server_state_listed, 20, "server state listed", interval=1)
        except AssertionError:
            raise AssertionError("listed %r, server %r" % (
                listed, worker.userdata("Kdev Show Third")))
        # the server's state over Kodi's bookmark
        kdev("builtin", "Container.Refresh")
        wait_shown(worker, "Third", {"PercentPlayed": "0", "Overlay": "OverlayWatched.png"}, 10,
                   refresh=lambda: kdev("builtin", "Container.Refresh"))
        assert _kodi_rows_of(worker, third)["bookmark"]      # still there, still Kodi's

        # started again: no "Resume from …" (Kodi shows it as a context menu), from 0
        start_third()
        assert position(worker) < 30
    finally:
        stop(worker)
        close_dialogs(kdev)
        # after the stop report, which would move the position again
        wait_for(lambda: not [x for x in worker.jf("GET", "/Sessions")
                              if x.get("NowPlayingItem", {}).get("Id") == third], 20,
                 "Third's session ended", interval=0.5)
        from_the_start(worker, "Kdev Show Third")


PLAY_FROM_HERE = "Play from here"     # Kodi's 13412; kdev workers run en_gb


def _play_folder(worker, kdev, url: str) -> None:
    """Play the folder whole the way a user does with no "Play all" line: Kodi's own "Play
    from here" on its first entry. PlayMedia(url,isdir) cannot: Kodi plays a plugin folder
    only as an item marked playable, and a bare path carries no such mark."""
    if labels(worker, "Container.FolderPath")["Container.FolderPath"] != url:
        open_folder(worker, kdev, url)
    first = directory(worker, url)[0]["label"]

    def focused():
        if labels(worker, "ListItem.Label")["ListItem.Label"] == first:
            return True
        kdev("action", "down")
        return False
    wait_for(focused, 10, "%s focused" % first, interval=0.5)
    choose(worker, kdev, context_menu(worker, PLAY_FROM_HERE), PLAY_FROM_HERE)


def test_kodi_plays_a_playlist_whole(worker, kdev, kdev_mix, stopped):
    cid = cid_of_tester(worker)
    url = playlist_url(cid, kdev_mix)
    assert [f["label"] for f in directory(worker, url)] == ["Kdev Alpha", "Pilot"]
    gui_idle(worker)
    _play_folder(worker, kdev, url)
    try:
        wait_for(lambda: worker.rpc("Player.GetActivePlayers"), 30, "playback start")
        items = worker.rpc("Playlist.GetItems", {"playlistid": 1})["items"]
        assert [i["label"] for i in items] == ["Kdev Alpha", "Pilot"]
        pid = worker.rpc("Player.GetActivePlayers")[0]["playerid"]
        wait_for(lambda: worker.rpc("Player.GetItem", {"playerid": pid})["item"]["label"]
                 == "Kdev Alpha", 15, "Kdev Alpha playing")
    finally:
        stop(worker)
        worker.rpc("Playlist.Clear", {"playlistid": 1})


def test_a_played_playlist_shows_the_new_point_after_the_last_stop(worker, kdev, kdev_mix,
                                                                  stopped):
    """The playlist folder on screen, played whole: Kdev Alpha stops at 120 s while Pilot
    starts, then Pilot stops. Kodi still runs (no refresh of ours meets Pilot's busy dialog),
    and within 5 s of the last stop the list shows Kdev Alpha's new resume point."""
    cid = cid_of_tester(worker)
    url = playlist_url(cid, kdev_mix)
    alpha = item_id(worker, "Kdev Alpha")
    from_the_start(worker, "Kdev Alpha")
    open_folder(worker, kdev, url)
    try:
        wait_shown(worker, "Kdev Alpha", {"PercentPlayed": "0"}, 10)
        gui_idle(worker)
        _play_folder(worker, kdev, url)
        wait_for(lambda: position(worker) > 0, 30, "Kdev Alpha playing")
        seek(worker, 120)
        time.sleep(2)       # Kodi plays on from 120 s
        worker.rpc("Player.GoTo", {"playerid": video_player(worker), "to": "next"})

        def second():
            pid = video_player(worker)
            return pid is not None and worker.rpc("Player.GetItem", {"playerid": pid})[
                "item"]["label"] == "Pilot" and position(worker) > 0
        wait_for(second, 30, "Pilot playing")
        wait_for(lambda: worker.userdata("Kdev Alpha")["PositionSeconds"] >= 110, 20,
                 "server position of Kdev Alpha", interval=0.5)
        runtime = worker.jf("GET", "/Items/%s?userId=%s" % (alpha, worker.user_id))[
            "RunTimeTicks"] / 1e7
        percent = int(worker.userdata("Kdev Alpha")["PositionSeconds"] * 100 / runtime)
        time.sleep(4)
        assert worker.rpc("Player.GetActivePlayers")         # Kodi still runs
        stop(worker)
        stopped_at = time.monotonic()
        wait_for(lambda: labels(worker, "Container.FolderPath")["Container.FolderPath"]
                 == url, 5, "playlist folder back")

        def shown():
            got = gui_items(worker, "PercentPlayed").get("Kdev Alpha", {}).get("PercentPlayed")
            return got if got and abs(int(got) - percent) <= 1 else None
        wait_for(shown, max(0.1, 5 - (time.monotonic() - stopped_at)),
                 "Kdev Alpha shown at ~%d %%" % percent, interval=0.25)
        assert time.monotonic() - stopped_at < 5
    finally:
        stop(worker)
        close_dialogs(kdev)
        worker.rpc("Playlist.Clear", {"playlistid": 1})
        wait_for(lambda: not [x for x in worker.jf("GET", "/Sessions")
                              if x.get("NowPlayingItem", {}).get("Id") in (alpha,)], 20,
                 "Kdev Alpha's session ended", interval=0.5)
        from_the_start(worker, "Kdev Alpha")


def _first_song(worker, url, depth=0):
    for entry in directory(worker, url):
        if entry["filetype"] == "file":
            return entry
        found = _first_song(worker, entry["file"], depth + 1) if depth < 4 else None
        if found:
            return found


def test_song_plays_from_browse(worker, kdev, stopped):
    """A song of the Music library on Durchsuchen plays as audio from the Audio stream,
    shows in /Sessions, reports its stop, and leaves no row of ours in MyMusic."""
    root = directory(worker, OURS)
    music = next(f for f in root if f["label"].startswith("Music"))
    song = _first_song(worker, music["file"])
    assert song, "no song under the Music folder"
    item = parse_qs(urlparse(song["file"]).query)["item"][0]    # the row is the play_song action
    play = "%splay/%s/%s" % (OURS, cid_of_tester(worker), item)
    gui_idle(worker)        # a play URL resolved over a listing makes Kodi 21 exit
    worker.rpc("Player.Open", {"item": {"file": play}})
    try:
        wait_for(lambda: audio_player(worker) is not None and audio_position(worker) > 0,
                 30, "audio playing", interval=0.5)
        assert not video_player(worker)
        playing = worker.rpc("Player.GetItem", {
            "playerid": audio_player(worker), "properties": ["file"]})["item"]
        assert "/Audio/" in playing["file"], playing
        wait_for(lambda: [s for s in worker.jf("GET", "/Sessions")
                          if (s.get("NowPlayingItem") or {}).get("Id") == item], 20,
                 "song in /Sessions", interval=0.5)
        time.sleep(3)
    finally:
        stop(worker)
    wait_for(lambda: not [s for s in worker.jf("GET", "/Sessions")
                          if (s.get("NowPlayingItem") or {}).get("Id") == item], 20,
             "session ended", interval=0.5)
    assert not our_songs(worker)


def _album_of_songs(worker, url, depth=0):
    """(url, entries) of the first folder under url holding 3 or more songs."""
    entries = directory(worker, url)
    songs = [e for e in entries if e["filetype"] == "file"]
    if len(songs) >= 3:
        return url, songs
    for entry in entries if depth < 4 else ():
        if entry["filetype"] == "directory":
            found = _album_of_songs(worker, entry["file"], depth + 1)
            if found:
                return found


def _kodi_major(worker) -> int:
    return worker.rpc("Application.GetProperties", {"properties": ["version"]})["version"]["major"]


@pytest.fixture
def keep_selectaction(worker):
    """myvideos.selectaction as the test found it."""
    before = worker.rpc("Settings.GetSettingValue", {"setting": "myvideos.selectaction"})["value"]
    yield
    worker.rpc("Settings.SetSettingValue", {"setting": "myvideos.selectaction", "value": before})


@pytest.mark.parametrize("action", ["info", "play"])
def test_a_song_plays_on_click_for_every_select_action(worker, kdev, stopped, keep_selectaction,
                                                       action):
    """In the Videos window on an album, Input.Select on track 2 plays it whatever
    myvideos.selectaction says (Nightcity sets Info; Kodi sends a playable plugin song to
    the video info page there): PAPlayer plays track 2 and the music playlist holds tracks
    2 to n. No error dialog, no empty listing window on top, no row of ours in MyMusic."""
    value = 3 if action == "info" else (1 if _kodi_major(worker) < 22 else 8)
    worker.rpc("Settings.SetSettingValue", {"setting": "myvideos.selectaction", "value": value})
    root = directory(worker, OURS)
    music = next(f for f in root if f["label"].startswith("Music"))
    found = _album_of_songs(worker, music["file"])
    assert found, "no album with 3 songs under the Music folder"
    album, songs = found
    assert "?action=play_song" in songs[1]["file"], songs[1]
    worker.rpc("Playlist.Clear", {"playlistid": 0})
    gui_idle(worker)
    open_folder(worker, kdev, album)

    def focused() -> bool:
        if labels(worker, "ListItem.Label")["ListItem.Label"] == songs[1]["label"]:
            return True
        kdev("action", "down")
        return False
    wait_for(focused, 20, "track 2 focused", interval=0.7)
    gui_idle(worker)        # a select during Kodi's own re-listing after the last stop is lost
    worker.rpc("Input.Select")
    try:
        wait_for(lambda: audio_player(worker) is not None and audio_position(worker) > 0,
                 30, "audio playing", interval=0.5)
        assert not video_player(worker)
        playing = worker.rpc("Player.GetItem", {
            "playerid": audio_player(worker), "properties": ["file", "title"]})["item"]
        assert playing["title"] == songs[1]["label"] and "/Audio/" in playing["file"], playing
        queued = worker.rpc("Playlist.GetItems", {"playlistid": 0}).get("items")
        assert [i["label"] for i in queued] == [s["label"] for s in songs[1:]]
        assert not worker.rpc("Playlist.GetItems", {"playlistid": 1}).get("items")
        assert not our_songs(worker)
        assert not worker.rpc("XBMC.GetInfoBooleans", {"booleans": [
            "Window.IsVisible(DialogConfirm.xml)"]}).popitem()[1]
    finally:
        stop(worker)
        close_dialogs(kdev)
        worker.rpc("Playlist.Clear", {"playlistid": 0})


def test_kodi_resolving_the_song_action_plays_that_song(worker, kdev, stopped):
    """Context menu Play, a favourite or a widget make Kodi resolve the row's action URL
    (a real handle): that one song plays, the music playlist is not rebuilt, Kodi stays up."""
    music = next(f for f in directory(worker, OURS) if f["label"].startswith("Music"))
    found = _album_of_songs(worker, music["file"])
    assert found, "no album with 3 songs under the Music folder"
    song = found[1][1]
    assert "?action=play_song" in song["file"]
    worker.rpc("Playlist.Clear", {"playlistid": 0})
    gui_idle(worker)
    worker.rpc("Player.Open", {"item": {"file": song["file"]}})
    try:
        wait_for(lambda: audio_player(worker) is not None and audio_position(worker) > 0,
                 30, "audio playing", interval=0.5)
        playing = worker.rpc("Player.GetItem", {
            "playerid": audio_player(worker), "properties": ["file", "title"]})["item"]
        assert "/Audio/" in playing["file"], playing
        assert not video_player(worker)
        time.sleep(3)
        assert audio_player(worker) is not None         # Kodi is up and still playing
    finally:
        stop(worker)
        close_dialogs(kdev)
        worker.rpc("Playlist.Clear", {"playlistid": 0})


@pytest.mark.parametrize("action", ["info", "play"])
def test_an_episode_acts_as_before(worker, kdev, stopped, keep_selectaction, action):
    """An episode in Browse: its info page under Info, playback under Play, as without the song
    change."""
    value = 3 if action == "info" else (1 if _kodi_major(worker) < 22 else 8)
    worker.rpc("Settings.SetSettingValue", {"setting": "myvideos.selectaction", "value": value})
    cid = cid_of_tester(worker)
    gui_idle(worker)
    open_folder(worker, kdev, browse_url(cid, _season(worker, cid)))

    def focused() -> bool:      # off ".."
        if labels(worker, "ListItem.DBType")["ListItem.DBType"] == "episode":
            return True
        kdev("action", "down")
        return False
    wait_for(focused, 20, "episode focused", interval=0.7)
    worker.rpc("Input.Select")
    try:
        if action == "play":
            # plays, or asks resume or start over when Kodi holds a resume point of it
            wait_for(lambda: video_player(worker) or worker.rpc("XBMC.GetInfoBooleans", {
                "booleans": ["Window.IsVisible(contextmenu)"]}).popitem()[1], 30,
                "episode playing or asking", interval=0.5)
        else:
            wait_for(lambda: worker.rpc("XBMC.GetInfoBooleans", {"booleans": [
                "Window.IsActive(movieinformation)"]}).popitem()[1], 10, "info page",
                interval=0.5)
            assert not worker.rpc("Player.GetActivePlayers")
    finally:
        stop(worker)
        close_dialogs(kdev)


def test_no_database_written_while_browsing(worker, kdev):
    """A walk through every folder kind, no playback: jellybear.db and Kodi's video
    databases keep their bytes."""
    cid = cid_of_tester(worker)
    before = databases_at_rest(worker)
    root = root_entries(worker)
    for folder in root[:3]:
        for entry in directory(worker, folder["file"])[:3]:
            if entry["filetype"] == "directory":
                directory(worker, entry["file"])
    directory(worker, browse_url(cid, _season(worker, cid)))
    open_folder(worker, kdev, browse_url(cid, worker.seed["libraries"]["Shows"]))
    close_dialogs(kdev)
    time.sleep(2)
    assert database_bytes(worker) == before


def test_sync_to_browse_moves_the_library(worker, kdev):
    """Movies from Synchronisieren to Durchsuchen while Kodi is gone: its titles leave Kodi's
    library, and Movies is in the root. Last: the worker keeps Movies on browse."""
    movies = worker.seed["libraries"]["Movies"]
    wait_for(lambda: "Kdev Alpha" in ours(worker, "movie"), 120, "Kdev Alpha synced",
             interval=1)
    restart_kodi(worker, kdev, lambda: jellybear_db(
        worker, "UPDATE library_choice SET mode='browse' WHERE library_id=?", (movies,)))
    wait_for(lambda: not ours(worker, "movie"), 90, "our movies removed", interval=1)
    assert not read_db(worker.addon_data + "/jellybear.db",
                       "SELECT 1 FROM item_map WHERE kodi_type='movie'")
    names = [f["label"] for f in directory(worker, OURS)]
    assert "Movies" in names and names[-1] == label(worker, SETUP)
