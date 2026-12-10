"""Delete from server end to end in a kodi-dev worker: the entry only where the setting and
the user's right allow it, a synced movie and a Browse series deleted with their files.

Run on one worker at a time (``KDEV_INSTANCE``), prepared with
``tools/kdev_scratch.py --instance NAME`` and seeded with
``tools/kdev_seed.py --add "tester:Movies,Scratch Movies,Scratch Shows=browse"``.
The seed media are never deleted: kodi-dev mounts them read-only. The tests put hard links
of a seed movie into the scratch libraries, which Jellyfin may write, and delete only those.
tester gets the right to delete for the tests that need it and loses it again.
"""
import os
import re
import shutil
import sys

import pytest

from browse_helpers import browse_url, cid_of_tester, gui_idle, labels, open_folder
from kdev_helpers import (_booleans, choose, close_dialogs, confirm_yes, context_menu,
                          focus_in_videos, label, library_filter, ours, pick_in_dialog,
                          restart_kodi, wait_for)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import kdev_scratch  # noqa: E402

pytestmark = pytest.mark.kdev

TITLE_ENTRY, DELETE_ENTRY, DELETE_EPISODES = 32190, 32213, 32216
GONE_MOVIE, GONE_SHOW = "Kdev Gone", "Kdev Gone Show"
SOURCE = os.path.join("movies", "Kdev Alpha (2001)", "Kdev Alpha (2001).mkv")


def _source(worker) -> str:
    return os.path.join(kdev_scratch.KDEV, "instances", worker.name, "data", "media", SOURCE)


def _link(source: str, target: str) -> None:
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if not os.path.exists(target):
        try:
            os.link(source, target)
        except OSError:
            shutil.copyfile(source, target)


def _scan(worker, library: str) -> None:
    """The whole scan: a library's own refresh does not find new folders (Jellyfin 12)."""
    worker.jf("POST", "/Library/Refresh")


def _scanned(worker, check, what: str) -> None:
    """Scan until ``check`` holds: the host's new files reach the container with a delay."""
    for _ in range(6):
        _scan(worker, "")
        try:
            wait_for(check, 15, what, interval=1)
            return
        except AssertionError:
            continue
    raise AssertionError("%s: not after 6 scans" % what)


def _find(worker, name: str, kind: str):
    answer = worker.jf("GET", "/Items?userId=%s&recursive=true&includeItemTypes=%s"
                       "&searchTerm=%s" % (worker.user_id, kind, name.replace(" ", "%20")))
    return next((i for i in answer.get("Items") or [] if i["Name"] == name), None)


def _set_right(worker, allowed: bool) -> None:
    user = worker.jf("GET", "/Users/%s" % worker.user_id)
    policy = dict(user["Policy"], EnableContentDeletion=allowed)
    worker.jf("POST", "/Users/%s/Policy" % worker.user_id, policy)


@pytest.fixture
def may_delete(worker):
    _set_right(worker, True)
    yield
    _set_right(worker, False)


@pytest.fixture
def gone_movie(worker):
    """A hard link of Kdev Alpha as "Kdev Gone" in Scratch Movies, synced to Kodi. Without
    metadata fetchers and nfo, Jellyfin names it after the folder, year and all."""
    folder = os.path.join(kdev_scratch.host_folder(worker.name, "movies"), GONE_MOVIE)
    _link(_source(worker), os.path.join(folder, GONE_MOVIE + ".mkv"))
    _scanned(worker, lambda: _find(worker, GONE_MOVIE, "Movie"), "copy on the server")
    yield folder
    shutil.rmtree(folder, ignore_errors=True)
    _scan(worker, "Scratch Movies")


@pytest.fixture
def gone_show(worker):
    """A series of two episodes (hard links) in Scratch Shows, which is on Browse."""
    folder = os.path.join(kdev_scratch.host_folder(worker.name, "tvshows"), GONE_SHOW)
    for n in (1, 2):
        _link(_source(worker), os.path.join(folder, "Season 1",
                                            "%s S01E0%d.mkv" % (GONE_SHOW, n)))

    def two_episodes():
        series = _find(worker, GONE_SHOW, "Series")
        return series and len(worker.jf(
            "GET", "/Items?userId=%s&parentId=%s&recursive=true&includeItemTypes=Episode" % (
                worker.user_id, series["Id"]))["Items"]) == 2
    _scanned(worker, two_episodes, "series on the server")
    yield folder
    shutil.rmtree(folder, ignore_errors=True)
    _scan(worker, "Scratch Shows")


def _menu_of_alpha(worker, kdev) -> dict:
    wait_for(lambda: "Kdev Alpha" in ours(worker, "movie"), 120, "movies synced", interval=1)
    alpha = ours(worker, "movie")["Kdev Alpha"]
    focus_in_videos(worker, kdev, library_filter("movies", "Kdev Alpha"), alpha["movieid"])
    wanted = label(worker, TITLE_ENTRY)
    choose(worker, kdev, context_menu(worker, wanted), wanted)
    active = "Window.IsActive(selectdialog)"
    wait_for(lambda: _booleans(worker, active)[active], 10, "the entry's list", interval=0.3)
    count = int(labels(worker, "Container(3).NumItems")["Container(3).NumItems"] or 0)
    keys = ["Container(3).ListItemAbsolute(%d).Label" % i for i in range(count)]
    return labels(worker, *keys)


def test_no_delete_entry_without_the_right(worker, kdev):
    _set_right(worker, False)
    try:
        shown = _menu_of_alpha(worker, kdev).values()
        assert label(worker, DELETE_ENTRY) not in shown
    finally:
        close_dialogs(kdev, worker)


def test_a_synced_movie_is_deleted_with_its_file_and_leaves_kodi(worker, kdev, may_delete,
                                                                gone_movie):
    wait_for(lambda: GONE_MOVIE in ours(worker, "movie"), 120, "copy synced", interval=1)
    movie = ours(worker, "movie")[GONE_MOVIE]
    try:
        focus_in_videos(worker, kdev, library_filter("movies", GONE_MOVIE), movie["movieid"])
        wanted = label(worker, TITLE_ENTRY)
        choose(worker, kdev, context_menu(worker, wanted), wanted)
        pick_in_dialog(worker, label(worker, DELETE_ENTRY))
        confirm_yes(worker)
        wait_for(lambda: not os.path.exists(gone_movie), 20, "file removed", interval=0.5)
        wait_for(lambda: _find(worker, GONE_MOVIE, "Movie") is None, 20, "gone on the server",
                 interval=0.5)
        # before the server's own announcement could matter: the flush after 2 s
        wait_for(lambda: GONE_MOVIE not in ours(worker, "movie"), 15, "gone in Kodi",
                 interval=0.5)
        assert "Kdev Alpha" in ours(worker, "movie")
    finally:
        close_dialogs(kdev, worker)


def test_a_browse_series_is_deleted_with_its_episodes(worker, kdev, may_delete, gone_show):
    cid = cid_of_tester(worker)
    folder = browse_url(cid, worker.seed["libraries"]["Scratch Shows"])
    entry = label(worker, DELETE_ENTRY)
    try:
        open_folder(worker, kdev, folder)
        gui_idle(worker)

        def focused():
            if labels(worker, "ListItem.Label")["ListItem.Label"] == GONE_SHOW:
                return True
            kdev("action", "down")
            return False
        wait_for(focused, 15, "series focused", interval=0.4)
        choose(worker, kdev, context_menu(worker, entry), entry)
        active = "Window.IsActive(yesnodialog)"
        wait_for(lambda: _booleans(worker, active)[active], 10, "question", interval=0.3)
        text = labels(worker, "Control.GetLabel(9)")["Control.GetLabel(9)"]
        assert GONE_SHOW in text and re.search(r"\b2\b", text), text
        confirm_yes(worker)
        wait_for(lambda: not os.path.exists(gone_show), 20, "files removed", interval=0.5)
        wait_for(lambda: _find(worker, GONE_SHOW, "Series") is None, 20, "gone on the server",
                 interval=0.5)
        wait_for(lambda: labels(worker, "Container.NumItems")["Container.NumItems"] in ("", "0")
                 or GONE_SHOW not in [labels(worker, "Container.ListItemAbsolute(%d).Label" % i)[
                     "Container.ListItemAbsolute(%d).Label" % i] for i in range(3)],
                 15, "the folder listed again without it", interval=0.5)
    finally:
        close_dialogs(kdev, worker)


def _setting_off(worker):
    path = os.path.join(worker.addon_data, "settings.xml")
    text = open(path, encoding="utf-8").read() if os.path.exists(path) else (
        '<settings version="2">\n</settings>\n')
    text = re.sub(r'\s*<setting id="context.delete"[^>]*>[^<]*</setting>', "", text)
    text = text.replace("</settings>",
                        '    <setting id="context.delete">false</setting>\n</settings>')
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _setting_back(worker):
    path = os.path.join(worker.addon_data, "settings.xml")
    if os.path.exists(path):
        text = open(path, encoding="utf-8").read()
        with open(path, "w", encoding="utf-8") as f:
            f.write(re.sub(r'\s*<setting id="context.delete"[^>]*>[^<]*</setting>', "", text))


def test_no_delete_entry_with_the_setting_off(worker, kdev, may_delete):
    restart_kodi(worker, kdev, lambda: _setting_off(worker))
    try:
        shown = _menu_of_alpha(worker, kdev).values()
        assert label(worker, DELETE_ENTRY) not in shown
    finally:
        close_dialogs(kdev, worker)
        restart_kodi(worker, kdev, lambda: _setting_back(worker))
