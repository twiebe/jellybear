"""Helpers for the browse end-to-end tests: plugin URLs, listings through JSON-RPC and the
GUI, the "Kdev Mix" playlist, and the bytes of the databases browse must not write."""
import glob
import hashlib
import os
import time

import pytest

import kdev_helpers
from kdev_helpers import (OURS, _booleans, choose, connections, context_menu, dialog_labels,
                          label, log_offset, log_since, wait_for)

TITLE_ENTRY = 32190         # "Jellybear …"

MIX = "Kdev Mix"
LIST_AFTER_STOP = 3.0       # Kodi lists the plugin folder again after it leaves the player
MIX_TITLES = ("Kdev Alpha", "Kdev Show Pilot")      # seed.json names, in playlist order
# our warnings and errors: a skipped entry, a lost or refused listing, a failed action
_LEVELS = (" warning <", " error <")


def cid_of_tester(worker) -> str:
    """The connection id of tester."""
    return connections(worker)["tester"][0]


def browse_url(cid: str, item_id: str) -> str:
    return "%sbrowse/%s/%s" % (OURS, cid, item_id)


def playlist_url(cid: str, playlist_id: str) -> str:
    return "%splaylist/%s/%s" % (OURS, cid, playlist_id)


def item_id(worker, name: str) -> str:
    return worker.seed["items"][name]


def directory(worker, url: str, properties=()) -> list:
    """The entries of a plugin folder (Files.GetDirectory); asserts that Jellybear logged no
    warning or error meanwhile."""
    offset = log_offset(worker)
    answer = worker.rpc("Files.GetDirectory", {"directory": url, "media": "files",
                                               "properties": list(properties)})
    lost = [line for line in log_since(worker, offset).splitlines()
            if "[jellybear]" in line and any(level in line for level in _LEVELS)]
    assert not lost, lost
    return answer.get("files", [])


def root_entries(worker) -> list:
    """The plugin root without the removal entry of Jellyfin for Kodi, which every worker
    whose template carries Jellyfin for Kodi's rows lists (its action opens a dialog)."""
    return [f for f in directory(worker, OURS) if not f["file"].endswith("?action=move")]


def labels(worker, *names) -> dict:
    return worker.rpc("XBMC.GetInfoLabels", {"labels": list(names)})


def open_folder(worker, kdev, url: str) -> None:
    """The Videos window on a plugin folder, filled. Activated right after it was left,
    Kodi may reopen the window on its last folder instead: then Container.Update moves it."""
    def shown():
        now = labels(worker, "Container.FolderPath", "Container.NumItems")
        return now["Container.FolderPath"] == url and now["Container.NumItems"] not in ("", "0")
    kdev("builtin", "ActivateWindow(Videos,%s,return)" % url)
    try:
        wait_for(shown, 5, "folder %s shown" % url, interval=0.5)
    except AssertionError:
        kdev("builtin", "Container.Update(%s)" % url)
        wait_for(shown, 10, "folder %s shown" % url, interval=0.5)


def gui_items(worker, *infos) -> dict:
    """The shown folder's items by label: {label: {info: value}} for each ListItem info
    (e.g. "PercentPlayed", "Property(TotalEpisodes)")."""
    count = int(labels(worker, "Container.NumItems")["Container.NumItems"] or 0)
    # index 0 is ".." while Kodi shows the parent item; one more covers it
    keys = {(i, info): "Container.ListItemAbsolute(%d).%s" % (i, info)
            for i in range(count + 1) for info in ("Label",) + infos}
    values = labels(worker, *keys.values())
    out = {}
    for i in range(count + 1):
        name = values[keys[(i, "Label")]]
        if name and name != "..":
            out[name] = {info: values[keys[(i, info)]] for info in infos}
    return out


def database_bytes(worker) -> dict:
    """{file: sha1} of jellybear.db and Kodi's video and music databases, with their -wal
    files."""
    database = os.path.dirname(worker.video_db)
    paths = glob.glob(os.path.join(worker.addon_data, "jellybear.db*")) + glob.glob(
        os.path.join(database, "MyVideos*.db*")) + glob.glob(
        os.path.join(database, "MyMusic*.db*"))
    out = {}
    for path in sorted(paths):
        if path.endswith("-shm"):       # an index of the -wal file, rewritten by any reader
            continue
        with open(path, "rb") as f:
            out[os.path.basename(path)] = hashlib.sha1(f.read()).hexdigest()
    return out


def set_played(worker, name: str, played: bool) -> None:
    """On the server; marking played also moves the position back to 0."""
    worker.jf("POST" if played else "DELETE", "/UserPlayedItems/%s?userId=%s"
              % (item_id(worker, name), worker.user_id))


def from_the_start(worker, name: str) -> None:
    """Unplayed at position 0 on the server (played, then unplayed again)."""
    set_played(worker, name, True)
    set_played(worker, name, False)
    wait_for(lambda: worker.userdata(name)["PositionSeconds"] == 0, 10, "%s at 0" % name)


@pytest.fixture(scope="session")
def kdev_mix(worker):
    """tester's playlist "Kdev Mix" (Kdev Alpha, Kdev Show S01E01) for the session; its id.
    Deleted at the end, so a re-seeded worker starts clean."""
    made = worker.jf("POST", "/Playlists", {
        "Name": MIX, "UserId": worker.user_id, "MediaType": "Video",
        "Ids": [item_id(worker, name) for name in MIX_TITLES]})
    yield made["Id"]
    worker.jf("DELETE", "/Items/%s" % made["Id"])


def wait_shown(worker, name: str, expected: dict, timeout: float, refresh=None) -> None:
    """Wait until the shown folder's item ``name`` has these ListItem infos; ``refresh()``
    is called every 2 s meanwhile (Kodi may drop a Container.Refresh while it lists)."""
    seen = []
    last = [time.monotonic()]

    def check():
        seen.append(gui_items(worker, *expected).get(name))
        if seen[-1] != expected and refresh is not None and time.monotonic() - last[0] > 2:
            refresh()
            last[0] = time.monotonic()
        return seen[-1] == expected
    try:
        wait_for(check, timeout, "%s shown as %r" % (name, expected), interval=0.25)
    except AssertionError as error:
        raise AssertionError("%s; last shown: %r" % (error, seen[-1:])) from None


def databases_at_rest(worker, quiet: float = 3, timeout: float = 60) -> dict:
    """The databases' bytes once they stayed the same for ``quiet`` seconds."""
    def settled():
        before = database_bytes(worker)
        time.sleep(quiet)
        return before if database_bytes(worker) == before else None
    return wait_for(settled, timeout, "databases at rest", interval=0)


def gui_idle(worker, timeout: float = 10) -> None:
    """Wait until Kodi's own listing after our last stop is past and Kodi lists nothing and
    shows no busy dialog. A plugin play URL resolved while the window lists a plugin folder
    makes Kodi exit ("two concurrent busydialogs, this is a known issue")."""
    # the service sees the stop after the test does, and polls each second
    left = kdev_helpers._last_stop[0] + LIST_AFTER_STOP + 4 - time.monotonic()
    if left > 0:
        time.sleep(left)
    busy = ["Container.IsUpdating", "Window.IsActive(busydialog)",
            "Window.IsActive(busydialognocancel)"]

    def idle():
        return not any(worker.rpc("XBMC.GetInfoBooleans", {"booleans": busy}).values())
    wait_for(idle, timeout, "Kodi idle", interval=0.2)
    time.sleep(0.5)
    wait_for(idle, timeout, "Kodi idle", interval=0.2)


def focus_line(worker, kdev, title: str) -> None:
    """Move the focus of the shown folder to the line ``title``."""
    def focused():
        if labels(worker, "ListItem.Label")["ListItem.Label"] == title:
            return True
        kdev("action", "down")
        return False
    wait_for(focused, 15, "%s focused" % title, interval=0.4)


def open_title_menu(worker, kdev, title: str) -> list:
    """Jellybear's own menu of a Browse line, from the last entry of Kodi's context menu:
    its entries."""
    focus_line(worker, kdev, title)
    wanted = label(worker, TITLE_ENTRY)
    entries = context_menu(worker, wanted)
    assert list(entries)[-1:] == [wanted], (title, list(entries))
    choose(worker, kdev, entries, wanted)
    active = "Window.IsActive(selectdialog)"
    wait_for(lambda: _booleans(worker, active)[active], 10, "Jellybear's menu", interval=0.1)
    return wait_for(lambda: dialog_labels(worker), 5, "its entries", interval=0.1)
