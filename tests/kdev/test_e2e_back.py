"""Back out of Jellybear's folders with Kodi's parent folder item hidden, the add-on opened as a
favourite opens it (ActivateWindow(Videos,plugin://plugin.video.jellybear/,return)).

A filter is a step of its own (docs/browse-filter.md): with Container.Update(...,replace) Kodi
built the history from the URL's path (browse/<cid>/, browse/), no folders of ours, and Back from
a filtered folder left the window, with no way up. OK on the empty line goes back too.

Seeded with ``tools/kdev_seed.py --add "tester:Movies=browse"``; tester's playlists come from
the kdev seed (Songs is an audio playlist: in the Videos window it lists nothing).
"""
import pytest

from browse_helpers import browse_url, cid_of_tester, gui_idle, labels
from kdev_helpers import (_booleans, choose, close_dialogs, context_menu, label,
                          pick_in_dialog, wait_for)

pytestmark = pytest.mark.kdev

ROOT = "plugin://plugin.video.jellybear/"
PARENT_ITEMS = "filelists.showparentdiritems"
EMPTY = 32243
FILTER_ENTRY, FILTER_SHOW, FILTER_RES = 32246, 32248, 32253


@pytest.fixture
def favourite(worker, kdev):
    """No parent folder item, Jellybear opened as its favourite does it."""
    was = worker.rpc("Settings.GetSettingValue", {"setting": PARENT_ITEMS})["value"]
    worker.rpc("Settings.SetSettingValue", {"setting": PARENT_ITEMS, "value": False})
    # the Videos window keeps a folder below the one asked for (",return"): start at the root
    kdev("builtin", "ActivateWindow(Videos,%s,return)" % ROOT)
    _at(worker, ROOT)
    kdev("builtin", "Container.Update(%s,replace)" % ROOT)
    _at(worker, ROOT)
    _go_home(worker, kdev)
    try:
        yield lambda: kdev("builtin", "ActivateWindow(Videos,%s,return)" % ROOT)
    finally:
        close_dialogs(kdev, worker)
        worker.rpc("Settings.SetSettingValue", {"setting": PARENT_ITEMS, "value": was})


def _now(worker) -> dict:
    return labels(worker, "Container.FolderPath", "Container.NumItems", "ListItem.Label")


def _at(worker, path: str) -> None:
    wait_for(lambda: _now(worker)["Container.FolderPath"] == path
             and _now(worker)["Container.NumItems"] not in ("", "0"), 15,
             "folder %s" % path, interval=0.5)


def _into(worker, kdev, starts: str) -> None:
    """Select the line whose label starts with ``starts``, as the user does."""
    kdev("builtin", "SetFocus(50,0,absolute)")

    def focused():
        if _now(worker)["ListItem.Label"].startswith(starts):
            return True
        kdev("action", "down")
        return False
    wait_for(focused, 15, "line %r focused" % starts, interval=0.5)
    worker.rpc("Input.Select")


def _back(worker, kdev, path: str) -> None:
    kdev("action", "back")
    _at(worker, path)


def _home(worker) -> None:
    home = "Window.IsActive(home)"
    wait_for(lambda: _booleans(worker, home)[home], 10, "Home", interval=0.5)


def _go_home(worker, kdev) -> None:
    """Home, asked again while Kodi still lists (it drops the call then)."""
    home = "Window.IsActive(home)"

    def there():
        if _booleans(worker, home)[home]:
            return True
        kdev("builtin", "ActivateWindow(Home)")
        return False
    wait_for(there, 15, "Home", interval=1)


def _filter_to_nothing(worker, kdev, folder: str) -> str:
    """4K only: the kdev media are SD, the empty line alone is left."""
    gui_idle(worker)
    entry = label(worker, FILTER_ENTRY)
    choose(worker, kdev, context_menu(worker, entry), entry)
    pick_in_dialog(worker, label(worker, FILTER_RES))
    pick_in_dialog(worker, "4K")
    kdev("builtin", "SetFocus(5)")
    ok = "Control.HasFocus(5)"
    wait_for(lambda: _booleans(worker, ok)[ok], 5, "OK focused", interval=0.3)
    worker.rpc("Input.Select")
    pick_in_dialog(worker, label(worker, FILTER_SHOW).format(count=0))
    filtered = folder + "?res=2160"
    _at(worker, filtered)
    assert _now(worker)["ListItem.Label"] == label(worker, EMPTY)
    return filtered


def test_back_steps_out_of_a_filtered_empty_folder(worker, kdev, favourite):
    movies = browse_url(cid_of_tester(worker), worker.seed["libraries"]["Movies"])
    favourite()
    _at(worker, ROOT)
    _into(worker, kdev, "Movies")
    _at(worker, movies)
    _filter_to_nothing(worker, kdev, movies)
    _back(worker, kdev, movies)
    _back(worker, kdev, ROOT)
    kdev("action", "back")
    _home(worker)


def test_ok_on_an_empty_folder_goes_back(worker, kdev, favourite):
    favourite()
    _at(worker, ROOT)
    _into(worker, kdev, "Playlists")
    wait_for(lambda: "/playlists/" in _now(worker)["Container.FolderPath"], 15, "playlists")
    playlists = _now(worker)["Container.FolderPath"]
    _into(worker, kdev, "Songs")
    wait_for(lambda: _now(worker)["ListItem.Label"] == label(worker, EMPTY), 15, "empty line")
    worker.rpc("Input.Select")
    _at(worker, playlists)
    _back(worker, kdev, ROOT)


def test_the_favourite_reopens_where_it_was_left_and_back_goes_up(worker, kdev, favourite):
    """Kodi's ",return" keeps a folder the window is still below (CGUIMediaWindow); from
    there Back reaches the favourite's folder."""
    movies = browse_url(cid_of_tester(worker), worker.seed["libraries"]["Movies"])
    favourite()
    _at(worker, ROOT)
    _into(worker, kdev, "Movies")
    _at(worker, movies)
    filtered = _filter_to_nothing(worker, kdev, movies)
    _go_home(worker, kdev)
    favourite()
    _at(worker, filtered)
    _back(worker, kdev, movies)
    _back(worker, kdev, ROOT)
