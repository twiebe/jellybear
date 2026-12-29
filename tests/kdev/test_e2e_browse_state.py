"""The "Jellybear …" menu of a Browse title end to end in a kodi-dev worker: what it offers
per kind; mark as watched or unwatched and reset the resume point, on the server and in the
list on screen.

Run on one worker at a time (``KDEV_INSTANCE``), seeded with
``tools/kdev_seed.py --add "tester:Movies,Shows=browse,Music=browse"``.
"""
import time

import pytest

from browse_helpers import (TITLE_ENTRY, browse_url, cid_of_tester, directory, focus_line,
                            from_the_start, gui_idle, gui_items, item_id, labels, open_folder,
                            open_title_menu, wait_shown)
from kdev_helpers import (OURS, _booleans, close_dialogs, context_menu, label, pick_in_dialog,
                          play, read_db, seek, stop, wait_for)

pytestmark = pytest.mark.kdev

MARK_WATCHED, MARK_UNWATCHED, RESET_RESUME = 32223, 32224, 32225
FAVORITE_ADD, FAVORITE_REMOVE, PLAYLIST_ENTRY = 32191, 32192, 32203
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


def _menu(worker, kdev) -> list:
    """Jellybear's menu of Second."""
    _settled(worker)
    return open_title_menu(worker, kdev, TITLE)


def _pick(worker, kdev, string_id: int) -> None:
    _menu(worker, kdev)
    pick_in_dialog(worker, label(worker, string_id))


def _kodi_offers_a_reset(worker, kdev) -> bool:
    _settled(worker)
    focus_line(worker, kdev, TITLE)
    offered = KODI_RESET in context_menu(worker, label(worker, TITLE_ENTRY))
    worker.rpc("Input.Back")
    return offered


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


def _walk(worker, url: str, kind: str, depth: int = 0):
    """(folder url, title) of the first line of Kodi media type ``kind`` below ``url``.
    Kodi's JSON-RPC names a season "unknown"."""
    entries = directory(worker, url)
    hit = next((e for e in entries if e.get("type") == kind.replace("season", "unknown")), None)
    if hit:
        return url, hit["label"]
    for entry in entries if depth < 3 else ():
        found = entry["filetype"] == "directory" and _walk(worker, entry["file"], kind, depth + 1)
        if found:
            return found
    return None


@pytest.mark.parametrize("library, kind, wanted", [
    ("Shows", "tvshow", [FAVORITE_ADD]), ("Shows", "season", [FAVORITE_ADD]),
    ("Shows", "episode", [MARK_WATCHED, PLAYLIST_ENTRY, FAVORITE_ADD]),
    ("Music", "album", [PLAYLIST_ENTRY, FAVORITE_ADD]),
    ("Music", "song", [PLAYLIST_ENTRY, FAVORITE_ADD])])
def test_what_each_kind_offers(worker, kdev, season, library, kind, wanted):
    """tester may not delete here. The entry is the last one of Kodi's menu."""
    root = browse_url(cid_of_tester(worker), worker.seed["libraries"][library])
    folder, title = (season, TITLE) if kind == "episode" else _walk(worker, root, kind)
    open_folder(worker, kdev, folder)
    _settled(worker)
    assert open_title_menu(worker, kdev, title) == [label(worker, i) for i in wanted]


def test_no_entry_on_libraries_and_artists(worker, kdev, season):
    cid = cid_of_tester(worker)
    music = browse_url(cid, worker.seed["libraries"]["Music"])
    for folder, title in ((OURS, "Shows"), _walk(worker, music, "artist")):
        open_folder(worker, kdev, folder)
        _settled(worker)
        focus_line(worker, kdev, title)
        entries = context_menu(worker)
        assert entries and label(worker, TITLE_ENTRY) not in entries, title
        close_dialogs(kdev, worker)


def test_a_favourite_from_the_menu(worker, kdev, season):
    path = "/UserFavoriteItems/%s?userId=%s" % (item_id(worker, NAME), worker.user_id)
    worker.jf("DELETE", path)
    open_folder(worker, kdev, season)
    try:
        _pick(worker, kdev, FAVORITE_ADD)
        wait_for(lambda: worker.jf("GET", "/UserItems/%s/UserData?userId=%s" % (
            item_id(worker, NAME), worker.user_id))["IsFavorite"], 5, "favourite on the server")
        assert label(worker, FAVORITE_REMOVE) in _menu(worker, kdev)
    finally:
        worker.jf("DELETE", path)


def test_a_resume_point_set_elsewhere_is_reset(worker, kdev, season):
    _open_with_a_point(worker, kdev, season)
    _pick(worker, kdev, RESET_RESUME)
    _server(worker, False, 0)
    _shown(worker, UNSEEN, "0")
    assert not _kodi_offers_a_reset(worker, kdev)
    entries = _menu(worker, kdev)
    assert entries[0] == label(worker, MARK_WATCHED)
    assert label(worker, RESET_RESUME) not in entries       # nothing left to reset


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
    assert not _kodi_offers_a_reset(worker, kdev)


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
