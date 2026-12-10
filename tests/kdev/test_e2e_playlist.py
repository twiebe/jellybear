"""Add to playlist end to end in a kodi-dev worker: from the "Jellybear …" menu of a synced
movie and from a Browse line's own menu, into an existing and a new Jellyfin playlist.

Run on one worker at a time (``KDEV_INSTANCE``), seeded with ``tools/kdev_seed.py --add
"tester:Movies,Shows=browse,Music=browse" --add nopass``. The playlists the tests make are named
"e2e …" and removed again.
"""
import pytest

from browse_helpers import browse_url, cid_of_tester, directory, gui_idle, labels, open_folder
from kdev_helpers import (_booleans, choose, close_dialogs, context_menu, focus_in_videos,
                          label, library_filter, ours, pick_in_dialog, wait_for)

pytestmark = pytest.mark.kdev

TITLE_ENTRY, PLAYLIST_ADD, PLAYLIST_NEW, PLAYLIST_ALREADY = 32190, 32203, 32205, 32206
PREFIX = "e2e "


def _playlists(worker) -> dict:
    """name -> id of tester's playlists."""
    answer = worker.jf("GET", "/Items?userId=%s&includeItemTypes=Playlist&recursive=true"
                       % worker.user_id)
    return {i["Name"]: i["Id"] for i in answer.get("Items") or []}


def _ids_in(worker, playlist_id: str) -> list:
    answer = worker.jf("GET", "/Playlists/%s/Items?userId=%s" % (playlist_id, worker.user_id))
    return [i["Id"] for i in answer.get("Items") or []]


def _make(worker, name: str, media: str) -> str:
    return worker.jf("POST", "/Playlists", {"Name": name, "MediaType": media,
                                            "UserId": worker.user_id})["Id"]


@pytest.fixture
def clean(worker):
    def drop():
        for name, pid in _playlists(worker).items():
            if name.startswith(PREFIX):
                worker.jf("DELETE", "/Items/%s" % pid)
    drop()
    yield
    drop()


def _ok_multiselect(worker, kdev) -> None:
    kdev("builtin", "SetFocus(5)")
    focus = "Control.HasFocus(5)"
    wait_for(lambda: _booleans(worker, focus)[focus], 5, "OK focused", interval=0.3)
    worker.rpc("Input.Select")


def _dialog_labels(worker) -> list:
    active = "Window.IsActive(selectdialog)"
    wait_for(lambda: _booleans(worker, active)[active], 10, "select dialog", interval=0.3)
    wait_for(lambda: labels(worker, "Container(3).NumItems")["Container(3).NumItems"]
             not in ("", "0"), 5, "dialog filled", interval=0.3)
    count = int(labels(worker, "Container(3).NumItems")["Container(3).NumItems"])
    keys = ["Container(3).ListItemAbsolute(%d).Label" % i for i in range(count)]
    found = labels(worker, *keys)
    return [found[k] for k in keys]


def _type(worker, text: str) -> None:
    active = "Window.IsActive(virtualkeyboard)"
    wait_for(lambda: _booleans(worker, active)[active], 10, "keyboard", interval=0.3)
    worker.rpc("Input.SendText", {"text": text, "done": True})


def _focus_label(worker, kdev, wanted: str) -> None:
    def focused():
        if labels(worker, "ListItem.Label")["ListItem.Label"] == wanted:
            return True
        kdev("action", "down")
        return False
    wait_for(focused, 15, "%s focused" % wanted, interval=0.4)


def test_a_synced_movie_goes_into_a_playlist_of_videos_only(worker, kdev, clean):
    """Only video playlists are offered; the tick and OK put the movie in on the server."""
    _make(worker, PREFIX + "videos", "Video")
    _make(worker, PREFIX + "songs", "Audio")
    wait_for(lambda: "Kdev Alpha" in ours(worker, "movie"), 120, "movies synced", interval=1)
    alpha = ours(worker, "movie")["Kdev Alpha"]
    try:
        focus_in_videos(worker, kdev, library_filter("movies", "Kdev Alpha"), alpha["movieid"])
        wanted = label(worker, TITLE_ENTRY)
        choose(worker, kdev, context_menu(worker, wanted), wanted)
        pick_in_dialog(worker, label(worker, PLAYLIST_ADD))
        shown = _dialog_labels(worker)
        assert shown[0] == label(worker, PLAYLIST_NEW)
        assert PREFIX + "videos" in shown and PREFIX + "songs" not in shown
        pick_in_dialog(worker, PREFIX + "videos")         # ticks, the dialog stays
        _ok_multiselect(worker, kdev)
        pid = _playlists(worker)[PREFIX + "videos"]
        wait_for(lambda: _ids_in(worker, pid) == [worker.seed["items"]["Kdev Alpha"]], 10,
                 "movie in the playlist", interval=0.5)
    finally:
        close_dialogs(kdev, worker)


def _album(worker):
    """(folder url, album name, song ids in track order) of an album under Music."""
    cid = cid_of_tester(worker)
    music = browse_url(cid, worker.seed["libraries"]["Music"])
    albums = worker.jf("GET", "/Items?userId=%s&parentId=%s&includeItemTypes=MusicAlbum"
                       "&recursive=true&sortBy=SortName" % (worker.user_id,
                                                            worker.seed["libraries"]["Music"]))
    album = next(a for a in albums["Items"] if (a.get("ChildCount") or 3) >= 2)
    songs = worker.jf("GET", "/Items?userId=%s&parentId=%s&isFolder=false&recursive=true"
                      "&sortBy=ParentIndexNumber,IndexNumber,SortName"
                      % (worker.user_id, album["Id"]))
    return music, album, [s["Id"] for s in songs["Items"]]


def _folder_holding(worker, url: str, wanted: str, depth: int = 0):
    """The Browse folder under ``url`` that lists ``wanted``."""
    entries = directory(worker, url)
    if any(e["label"] == wanted for e in entries):
        return url
    for entry in entries if depth < 3 else ():
        if entry["filetype"] == "directory":
            found = _folder_holding(worker, entry["file"], wanted, depth + 1)
            if found:
                return found
    return None


def test_a_browse_album_goes_into_a_new_playlist_and_is_marked_after(worker, kdev, clean):
    """From the line's own menu: a new playlist named on the keyboard gets the album's songs
    in track order; the next time it shows as already holding it."""
    music, album, songs = _album(worker)
    folder = _folder_holding(worker, music, album["Name"])
    assert folder, "album %s not found under Music" % album["Name"]
    name = PREFIX + "album"
    entry = label(worker, PLAYLIST_ADD)
    try:
        open_folder(worker, kdev, folder)
        gui_idle(worker)
        _focus_label(worker, kdev, album["Name"])
        choose(worker, kdev, context_menu(worker, entry), entry)
        pick_in_dialog(worker, label(worker, PLAYLIST_NEW))
        _ok_multiselect(worker, kdev)
        _type(worker, name)
        wait_for(lambda: name in _playlists(worker), 10, "new playlist", interval=0.5)
        pid = _playlists(worker)[name]
        wait_for(lambda: _ids_in(worker, pid) == songs, 10, "songs in order", interval=0.5)
        info = worker.jf("GET", "/Items/%s?userId=%s" % (pid, worker.user_id))
        assert info.get("MediaType") == "Audio"
        # the user's own, as the web client makes them: another user of the server sees none
        other = worker.seed["users"]["nopass"]["id"]
        theirs = worker.jf("GET", "/Items?userId=%s&includeItemTypes=Playlist&recursive=true"
                           % other)
        assert name not in [i["Name"] for i in theirs.get("Items") or []]

        gui_idle(worker)
        _focus_label(worker, kdev, album["Name"])
        choose(worker, kdev, context_menu(worker, entry), entry)
        marked = label(worker, PLAYLIST_ALREADY).format(name=name)
        assert marked in _dialog_labels(worker)
    finally:
        close_dialogs(kdev, worker)


def test_a_season_line_has_no_playlist_entry(worker, kdev):
    """A season would go in as today's episodes and never grow."""
    cid = cid_of_tester(worker)
    shows = browse_url(cid, worker.seed["libraries"]["Shows"])
    show = next(e for e in directory(worker, shows) if e["label"] == "Kdev Show")
    seasons = directory(worker, show["file"])
    assert seasons, "no season under Kdev Show"
    try:
        open_folder(worker, kdev, show["file"])
        gui_idle(worker)
        _focus_label(worker, kdev, seasons[0]["label"])
        found = context_menu(worker)
        assert label(worker, PLAYLIST_ADD) not in found
    finally:
        close_dialogs(kdev, worker)
