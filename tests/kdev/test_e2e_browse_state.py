"""The play state entries of a Browse title end to end in a kodi-dev worker: mark as watched
or unwatched and reset the resume point, on the server and in the list on screen.

Run on one worker at a time (``KDEV_INSTANCE``), seeded with
``tools/kdev_seed.py --add "tester:Movies,Shows=browse,Music=browse"``.
"""
import time

import pytest

from browse_helpers import (browse_url, cid_of_tester, directory, from_the_start, gui_idle,
                            gui_items, item_id, labels, open_folder, wait_shown)
from kdev_helpers import (OURS, _booleans, choose, close_dialogs, context_menu, label, play,
                          read_db, seek, stop, wait_for)

pytestmark = pytest.mark.kdev

MARK_WATCHED, MARK_UNWATCHED, RESET_RESUME = 32223, 32224, 32225
KODI_RESET = "Reset resume position"        # Kodi's 38209; kdev workers run en_gb
NAME, TITLE = "Kdev Show Second", "Second"
SCAN_SECONDS = 4
SECONDS = 240       # Kodi keeps no bookmark of its own below 180 s
PERCENT = "40"
SEEN, UNSEEN = "OverlayWatched.png", "OverlayUnwatched.png"


@pytest.fixture
def season(worker, kdev):
    """The URL of the season folder; its title Second is unwatched at 0 before and after."""
    cid = cid_of_tester(worker)
    from_the_start(worker, NAME)
    shows = directory(worker, browse_url(cid, worker.seed["libraries"]["Shows"]))
    series = next(e["file"] for e in shows if e["label"] == "Kdev Show")
    yield directory(worker, series)[0]["file"]
    close_dialogs(kdev, worker)
    from_the_start(worker, NAME)


def _open_with_a_point(worker, kdev, season, played: bool = False) -> None:
    """The season on screen with a resume point set on another device: this Kodi has no row
    of its own for it. Opened once the plugin lists the new state."""
    worker.jf("POST", "/UserItems/%s/UserData?userId=%s" % (item_id(worker, NAME),
                                                            worker.user_id),
              {"PlaybackPositionTicks": SECONDS * 10**7, "Played": played})
    wait_for(lambda: [e for e in directory(worker, season, ["resume"])
                      if e["label"] == TITLE and round(e["resume"]["position"]) == SECONDS],
             20, "resume point listed", interval=1)
    open_folder(worker, kdev, season)
    wait_shown(worker, TITLE, {"PercentPlayed": PERCENT}, 10)


def _bookmarks(worker) -> list:
    """Kodi's own resume points of the title's play URL."""
    return [round(r[0]) for r in read_db(
        worker.video_db, "SELECT timeInSeconds FROM bookmark JOIN files USING (idFile)"
        " WHERE type = 1 AND strFilename LIKE ?",
        ("%splay/%%/%s" % (OURS, item_id(worker, NAME)),))]


def _settled(worker) -> None:
    """Past the second listing of a play state change: a moment after the server's event
    Jellybear starts an empty scan, and Kodi lists the open folder again. A key pressed
    meanwhile gets lost."""
    time.sleep(SCAN_SECONDS)
    gui_idle(worker)


def _menu(worker, kdev, wanted: str) -> dict:
    """The context menu of Second."""
    def focused():
        if labels(worker, "ListItem.Label")["ListItem.Label"] == TITLE:
            return True
        kdev("action", "down")
        return False
    _settled(worker)
    wait_for(focused, 10, "%s focused" % TITLE, interval=0.5)
    return context_menu(worker, wanted)


def _pick(worker, kdev, string_id: int) -> None:
    wanted = label(worker, string_id)
    choose(worker, kdev, _menu(worker, kdev, wanted), wanted)


def _server(worker, played: bool, seconds: int) -> None:
    def there():
        state = worker.userdata(NAME)
        return state["Played"] is played and round(state["PositionSeconds"]) == seconds
    wait_for(there, 10, "server: played %s at %d s" % (played, seconds), interval=0.3)


def _shown(worker, overlay: str, percent: str) -> None:
    """On screen without a refresh of the test's, and still so after the next listing."""
    expected = {"Overlay": overlay, "PercentPlayed": percent}
    wait_shown(worker, TITLE, expected, 10)
    _settled(worker)
    assert gui_items(worker, *expected)[TITLE] == expected


def test_a_resume_point_set_elsewhere_is_reset(worker, kdev, season):
    _open_with_a_point(worker, kdev, season)
    _pick(worker, kdev, RESET_RESUME)
    _server(worker, False, 0)
    _shown(worker, UNSEEN, "0")
    entries = _menu(worker, kdev, label(worker, MARK_WATCHED))
    assert label(worker, MARK_WATCHED) in entries
    assert label(worker, RESET_RESUME) not in entries       # nothing left to reset
    assert KODI_RESET not in entries


def test_a_reset_keeps_the_watched_mark(worker, kdev, season):
    _open_with_a_point(worker, kdev, season, played=True)
    _pick(worker, kdev, RESET_RESUME)
    _server(worker, True, 0)
    _shown(worker, SEEN, "0")


def test_watched_and_back(worker, kdev, season):
    _open_with_a_point(worker, kdev, season)
    _pick(worker, kdev, MARK_WATCHED)
    _server(worker, True, 0)
    _shown(worker, SEEN, "0")
    _pick(worker, kdev, MARK_UNWATCHED)
    _server(worker, False, 0)
    _shown(worker, UNSEEN, "0")


def test_kodis_own_bookmark_does_not_bring_the_point_back(worker, kdev, season, stopped):
    """Played here, so Kodi has a bookmark of the play URL too: it stays, the list shows the
    server's state."""
    open_folder(worker, kdev, season)
    url = next(e["file"] for e in directory(worker, season) if e["label"] == TITLE)
    gui_idle(worker)
    play(worker, {"file": url})
    seek(worker, SECONDS)
    time.sleep(2)
    stop(worker)
    wait_for(lambda: worker.userdata(NAME)["PositionSeconds"] >= SECONDS, 20,
             "server position", interval=0.5)
    wait_for(lambda: _bookmarks(worker), 10, "Kodi's own bookmark")
    gui_idle(worker)
    wait_shown(worker, TITLE, {"PercentPlayed": PERCENT}, 10)
    _pick(worker, kdev, RESET_RESUME)
    _server(worker, False, 0)
    _shown(worker, UNSEEN, "0")
    assert _bookmarks(worker)
    assert KODI_RESET not in _menu(worker, kdev, label(worker, MARK_WATCHED))


def test_a_lost_server_says_so_and_keeps_the_state(worker, kdev, via_faultproxy, season):
    """via_faultproxy: the add-on's calls fail, the test's own go to Jellyfin directly."""
    # Kodi was restarted: a window opened before Home is up is replaced by it
    wait_for(lambda: labels(worker, "System.CurrentWindow")["System.CurrentWindow"] == "Home",
             30, "Home", interval=0.5)
    gui_idle(worker)
    _open_with_a_point(worker, kdev, season)
    kdev("fault", "add", "/UserData", "--method", "POST", "--drop")
    _pick(worker, kdev, RESET_RESUME)
    active = "Window.IsActive(okdialog)"
    wait_for(lambda: _booleans(worker, active)[active], 20, "error dialog", interval=0.3)
    kdev("fault", "clear")
    assert round(worker.userdata(NAME)["PositionSeconds"]) == SECONDS
