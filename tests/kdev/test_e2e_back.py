"""Back out of Jellybear's folders with Kodi's parent folder item hidden, the add-on opened as a
favourite opens it: ActivateWindow(10025,"plugin://plugin.video.jellybear/?content_type=video",return),
what Kodi writes for "Add to favourites" on the add-on.

A filter is a step of its own (docs/browse-filter.md): with Container.Update(...,replace) Kodi
built the history from the URL's path (browse/<cid>/, browse/), no folders of ours, and Back from
a filtered folder left the window, with no way up. An empty folder is an empty list (no line of
ours), and Back leaves it as any other.

Seeded with ``tools/kdev_seed.py --add "tester:Movies=browse,Music=browse" --add
"nopass:Shows=browse"``: two accounts, so
the root has a Playlists folder per account, as on a box with two users. Each account has the
playlists the module makes: Weekend has titles, Songs is empty (audio for tester, whose music
library is chosen; an audio playlist is listed only then, so a video one for nopass).
"""
import pytest

from browse_helpers import browse_url, cid_of_tester, gui_idle, labels
from kdev_helpers import (_booleans, choose, close_dialogs, context_menu, label,
                          pick_in_dialog, wait_for)

pytestmark = pytest.mark.kdev

# what Kodi writes for "Add to favourites" on the add-on itself (Kodi 21 and 22)
ROOT = "plugin://plugin.video.jellybear/?content_type=video"
PARENT_ITEMS = "filelists.showparentdiritems"
FILTER_ENTRY, FILTER_SHOW, FILTER_RES = 32246, 32248, 32253


@pytest.fixture(scope="module", autouse=True)
def playlists(worker):
    """Weekend (two films) and Songs (empty) for each account, for this module: a fresh worker
    has none, and Jellyfin shows the Playlists folder only once one exists."""
    users = {u["Name"]: u["Id"] for u in worker.jf("GET", "/Users")}
    films = [worker.seed["items"][name] for name in ("Kdev Alpha", "Kdev Beta")]
    made = [worker.jf("POST", "/Playlists", {"Name": name, "UserId": users[user],
                                             "MediaType": kind, "Ids": ids})["Id"]
            for user in ("tester", "nopass")
            for name, kind, ids in (("Weekend", "Video", films),
                                    ("Songs", "Audio" if user == "tester" else "Video", []))]
    yield
    for playlist in made:
        worker.jf("DELETE", "/Items/%s" % playlist)


@pytest.fixture
def favourite(worker, kdev):
    """No parent folder item, Jellybear opened as its favourite does it."""
    # a skin's startup window (Nightcity's Startup.xml) hands over to Home on its own: a window
    # opened before that has it as its previous one, and Back then lands there, not on Home
    home = "Window.IsActive(home)"
    wait_for(lambda: _booleans(worker, home)[home], 30, "Home after the skin's start", interval=0.5)
    was = worker.rpc("Settings.GetSettingValue", {"setting": PARENT_ITEMS})["value"]
    worker.rpc("Settings.SetSettingValue", {"setting": PARENT_ITEMS, "value": False})
    # the Videos window keeps a folder below the one asked for (",return"): start at the root
    kdev("builtin", 'ActivateWindow(10025,"%s",return)' % ROOT)
    _at(worker, ROOT)
    kdev("builtin", "Container.Update(%s,replace)" % ROOT)
    _at(worker, ROOT)
    _go_home(worker, kdev)
    try:
        yield lambda: kdev("builtin", 'ActivateWindow(10025,"%s",return)' % ROOT)
    finally:
        close_dialogs(kdev, worker)
        worker.rpc("Settings.SetSettingValue", {"setting": PARENT_ITEMS, "value": was})


def _now(worker) -> dict:
    return labels(worker, "Container.FolderPath", "Container.NumItems", "ListItem.Label")


def _at(worker, path: str) -> None:
    wait_for(lambda: _now(worker)["Container.FolderPath"] == path
             and _now(worker)["Container.NumItems"] not in ("", "0"), 15,
             "folder %s" % path, interval=0.5)


def _at_empty(worker, path: str) -> None:
    """An empty folder of ours: listed, no line, and no error dialog."""
    done = "!Container.IsUpdating + !Window.IsActive(busydialog) + !Window.IsActive(okdialog)"

    def empty():
        now = _now(worker)
        return now["Container.FolderPath"] == path and now["Container.NumItems"] == "0" \
            and _booleans(worker, done)[done]
    wait_for(empty, 15, "empty folder %s" % path, interval=0.5)
    assert not _booleans(worker, "Window.IsActive(okdialog)")["Window.IsActive(okdialog)"]


def _into(worker, kdev, starts: str) -> None:
    """Select the line whose label starts with ``starts``, as the user does."""
    kdev("builtin", "SetFocus(50,0,absolute)")
    first = "Integer.IsEqual(Container(50).CurrentItem,1) + !Container.IsUpdating"
    wait_for(lambda: _booleans(worker, first)[first], 10, "first line focused", interval=0.3)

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
    """4K only: the kdev media are SD, nothing is left."""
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
    _at_empty(worker, filtered)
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


def test_back_leaves_an_empty_playlist(worker, kdev, favourite):
    favourite()
    _at(worker, ROOT)
    _into(worker, kdev, "Playlists")
    wait_for(lambda: "/playlists/" in _now(worker)["Container.FolderPath"], 15, "playlists")
    playlists = _now(worker)["Container.FolderPath"]
    _into(worker, kdev, "Songs")
    wait_for(lambda: "/playlist/" in _now(worker)["Container.FolderPath"], 15, "the playlist")
    _at_empty(worker, _now(worker)["Container.FolderPath"])
    _back(worker, kdev, playlists)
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
    _at_empty(worker, filtered)
    _back(worker, kdev, movies)
    _back(worker, kdev, ROOT)


def _second_account_playlists(worker, kdev) -> str:
    """From the root: the Playlists folder of the second account."""
    _into(worker, kdev, "Playlists")
    wait_for(lambda: "/playlists/" in _now(worker)["Container.FolderPath"], 15, "playlists")
    first = _now(worker)["Container.FolderPath"]
    _back(worker, kdev, ROOT)
    second = "Integer.IsGreater(Container(50).CurrentItem,%s)" % labels(
        worker, "Container(50).CurrentItem")["Container(50).CurrentItem"]
    kdev("action", "down")
    wait_for(lambda: _booleans(worker, second)[second], 10, "next line", interval=0.3)
    wait_for(lambda: _now(worker)["ListItem.Label"].startswith("Playlists"), 10, "next account")
    worker.rpc("Input.Select")
    wait_for(lambda: "/playlists/" in _now(worker)["Container.FolderPath"]
             and _now(worker)["Container.FolderPath"] != first, 15, "the other account's playlists")
    return _now(worker)["Container.FolderPath"]


@pytest.mark.parametrize("playlist", ["Weekend", "Songs"])
def test_back_from_a_playlist_of_one_account(worker, kdev, favourite, playlist):
    """The owner's way, no filter: favourite, the Playlists of one account, a playlist (titles,
    or empty), Back up to the playlists, the root and Home. Left from inside the
    playlist, the favourite opens it again (Kodi's ",return"), and Back still goes up."""
    favourite()
    _at(worker, ROOT)
    playlists = _second_account_playlists(worker, kdev)
    _into(worker, kdev, playlist)
    wait_for(lambda: "/playlist/" in _now(worker)["Container.FolderPath"], 15, "the playlist")
    inside = _now(worker)["Container.FolderPath"]
    _back(worker, kdev, playlists)
    _back(worker, kdev, ROOT)
    kdev("action", "back")
    _home(worker)
    favourite()
    _at(worker, ROOT)
    _second_account_playlists(worker, kdev)
    _into(worker, kdev, playlist)
    at_inside = _at if playlist == "Weekend" else _at_empty
    at_inside(worker, inside)
    _go_home(worker, kdev)
    favourite()
    at_inside(worker, inside)
    _back(worker, kdev, playlists)
    _back(worker, kdev, ROOT)
