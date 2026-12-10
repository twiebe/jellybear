"""What the player shows of a title played from Browse: its title and poster, not the item id
the play URL ends in. Clicked in a Browse folder, and opened by its URL alone (a widget, a
favourite, Kodi's resume of a path: no list item comes with it).

Run on one worker at a time (``KDEV_INSTANCE``), seeded with
``tools/kdev_seed.py --add "tester:Movies,Shows=browse,Music=browse"``.
"""
import base64
import os

import pytest
import requests

from browse_helpers import browse_url, cid_of_tester, directory, from_the_start, gui_idle, \
    item_id, labels, open_folder
from kdev_helpers import close_dialogs, play, stop, video_player, wait_for

pytestmark = pytest.mark.kdev

SHOWN = ("Player.Title", "VideoPlayer.Title", "VideoPlayer.TVShowTitle", "Player.Art(poster)",
         "Player.Art(thumb)", "VideoPlayer.Season", "VideoPlayer.Episode")


@pytest.fixture
def pilot_image(worker):
    """The seeded media have no images: the Pilot gets one for the test."""
    item = item_id(worker, "Kdev Show Pilot")
    url = "%s/Items/%s/Images/Primary" % (worker.jellyfin, item)
    auth = {"Authorization": 'MediaBrowser Token="%s"' % worker.seed["admin"]["api_key"]}
    icon = os.path.join(os.path.dirname(__file__), "..", "..", "plugin.video.jellybear",
                        "icon.png")
    with open(icon, "rb") as f:
        answer = requests.post(url, data=base64.b64encode(f.read()),
                               headers=dict(auth, **{"Content-Type": "image/png"}), timeout=30)
    assert answer.status_code == 204, answer.status_code
    try:
        yield
    finally:
        requests.delete(url, headers=auth, timeout=30)


def _season_url(worker, cid) -> str:
    shows = worker.seed["libraries"]["Shows"]
    found = worker.jf("GET", "/Items?ParentId=%s&userId=%s" % (shows, worker.user_id))
    series = next(i["Id"] for i in found["Items"] if i["Name"] == "Kdev Show")
    seasons = directory(worker, browse_url(cid, series), ["title"])
    return browse_url(cid, seasons[0]["file"].rsplit("/", 1)[1])


def _shown(worker) -> dict:
    return wait_for(lambda: (lambda now: now if now["Player.Title"] else None)(
        labels(worker, *SHOWN)), 15, "player labels")


def _assert_pilot(worker, now: dict) -> None:
    pilot = item_id(worker, "Kdev Show Pilot")
    assert now["Player.Title"] == "Pilot", now
    assert now["VideoPlayer.Title"] == "Pilot", now
    assert pilot not in now["Player.Title"], now
    assert now["VideoPlayer.TVShowTitle"] == "Kdev Show", now
    assert now["Player.Art(poster)"] or now["Player.Art(thumb)"], now


def test_a_clicked_episode_shows_its_title_and_art(worker, kdev, stopped, pilot_image):
    cid = cid_of_tester(worker)
    from_the_start(worker, "Kdev Show Pilot")
    before = worker.rpc("Settings.GetSettingValue", {"setting": "myvideos.selectaction"})["value"]
    major = worker.rpc("Application.GetProperties", {"properties": ["version"]})["version"]["major"]
    worker.rpc("Settings.SetSettingValue", {"setting": "myvideos.selectaction",
                                            "value": 1 if major < 22 else 8})
    try:
        gui_idle(worker)
        open_folder(worker, kdev, _season_url(worker, cid))

        def focused() -> bool:
            if labels(worker, "ListItem.Label")["ListItem.Label"] == "Pilot":
                return True
            kdev("action", "down")
            return False
        wait_for(focused, 20, "Pilot focused", interval=0.7)

        def asking() -> bool:     # Kodi's resume or start over, when it holds a point of the file
            return worker.rpc("XBMC.GetInfoBooleans", {
                "booleans": ["Window.IsVisible(contextmenu)"]}).popitem()[1]

        def started() -> bool:
            return video_player(worker) is not None or asking()
        # a Kodi just started (the seed restarts it) may swallow the first click while its
        # other add-ons start up: click again while the line still has the focus
        for _ in range(3):
            if labels(worker, "ListItem.Label")["ListItem.Label"] == "Pilot":
                worker.rpc("Input.Select")
            try:
                wait_for(started, 10, "playback start or Kodi asking", interval=0.5)
                break
            except AssertionError:
                pass
        if video_player(worker) is None:
            worker.rpc("Input.Select")
        wait_for(lambda: video_player(worker) is not None, 30, "playback start", interval=0.5)
        _assert_pilot(worker, _shown(worker))
    finally:
        worker.rpc("Settings.SetSettingValue", {"setting": "myvideos.selectaction",
                                                "value": before})
        stop(worker)
        close_dialogs(kdev)


def test_an_episode_opened_by_its_url_shows_its_title_and_art(worker, stopped, pilot_image):
    cid = cid_of_tester(worker)
    from_the_start(worker, "Kdev Show Pilot")
    url = next(f["file"] for f in directory(worker, _season_url(worker, cid))
               if f["label"] == "Pilot")
    gui_idle(worker)
    play(worker, {"file": url})
    try:
        _assert_pilot(worker, _shown(worker))
    finally:
        stop(worker)



def test_a_library_title_by_its_url_keeps_its_library_row(worker, stopped):
    """A synced title gets nothing from Browse: its library row carries title, art and the id
    Kodi keeps its watched state under."""
    movies = worker.rpc("VideoLibrary.GetMovies", {"properties": ["file", "title"]})["movies"]
    movie = next(m for m in movies if m["file"].startswith("plugin://plugin.video.jellybear/"))
    gui_idle(worker)
    play(worker, {"file": movie["file"]})
    try:
        now = _shown(worker)
        assert now["Player.Title"] == movie["title"], now
        dbid = labels(worker, "VideoPlayer.DBID")["VideoPlayer.DBID"]
        assert dbid == str(movie["movieid"]), dbid
    finally:
        stop(worker)
