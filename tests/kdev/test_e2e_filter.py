"""The browse filter end to end in a kodi-dev worker (docs/browse-filter.md): query
parameters on a folder URL, the container properties and heading a skin reads, and
Jellybear's own "Filter …" context menu flow.

Run on one worker at a time (``KDEV_INSTANCE``), seeded with
``tools/kdev_seed.py --add "tester:Movies,Shows=browse,Music=browse"``. Bulk (1000 movies with
genres, studios and five actors each) is opened by URL, it needs no choice.
"""
from urllib.parse import quote

import pytest

from browse_helpers import (browse_url, cid_of_tester, directory, gui_idle, labels,
                            open_folder, set_played)
from kdev_helpers import (_booleans, choose, close_dialogs, context_menu, label,
                          pick_in_dialog, wait_for)

pytestmark = pytest.mark.kdev

FILTER_ENTRY, FILTER_SHOW, FILTER_CLEAR = 32246, 32248, 32249
FILTER_WATCHED, FILTER_SEEN = 32251, 32260
PROPS = ("filter.groups", "filter.genre", "filter.studio", "filter.base", "filter.active")


def _view(worker, name: str) -> str:
    views = worker.jf("GET", "/UserViews?userId=%s" % worker.user_id)["Items"]
    return next(v["Id"] for v in views if v["Name"] == name)


def _names(worker, url: str) -> list:
    return [f["label"] for f in directory(worker, url)]


def _movies(worker) -> str:
    return browse_url(cid_of_tester(worker), worker.seed["libraries"]["Movies"])


@pytest.fixture
def beta_watched(worker):
    set_played(worker, "Kdev Beta", True)
    yield
    set_played(worker, "Kdev Beta", False)


def test_watched_and_stream_groups_by_url(worker, beta_watched):
    movies = _movies(worker)
    all_three = ["Kdev Alpha", "Kdev Beta", "The Matrix"]
    # the service drops its listing once the server announces the change
    wait_for(lambda: _names(worker, movies + "?watched=watched") == ["Kdev Beta"], 20,
             "watched filter follows the server", interval=1)
    assert _names(worker, movies + "?watched=unwatched") == ["Kdev Alpha", "The Matrix"]
    assert _names(worker, movies + "?watched=unwatched&watched=watched") == all_three
    # 640x360 SDR, one AAC mono track
    assert _names(worker, movies + "?res=480&hdr=sdr&audio=aac") == all_three
    assert _names(worker, movies + "?res=480&res=2160&bogus=1&watched=nope") == all_three
    assert len(_names(worker, movies + "?res=2160")) == 1      # the empty line only
    assert len(_names(worker, movies + "?channels=6")) == 1


def test_genre_and_studio_on_a_big_folder(worker):
    bulk = browse_url(cid_of_tester(worker), _view(worker, "Bulk"))
    raw = worker.jf("GET", "/Items?parentId=%s&userId=%s&fields=Genres,Studios"
                    % (_view(worker, "Bulk"), worker.user_id))["Items"]
    genre = raw[0]["Genres"][-1]
    studio = raw[1]["Studios"][0]["Name"]
    by_genre = sorted(i["Name"] for i in raw if genre in i["Genres"])
    by_both = sorted(i["Name"] for i in raw if genre in i["Genres"]
                     and studio in [s["Name"] for s in i["Studios"]])
    assert 0 < len(by_genre) < len(raw)
    assert sorted(_names(worker, bulk + "?genre=" + quote(genre))) == by_genre
    got = _names(worker, "%s?genre=%s&studio=%s" % (bulk, quote(genre), quote(studio)))
    assert sorted(got) == by_both or (not by_both and len(got) == 1)


def test_music_albums_filter_by_genre(worker):
    music = browse_url(cid_of_tester(worker), worker.seed["libraries"]["Music"])
    albums = worker.jf("GET", "/Items?parentId=%s&userId=%s&recursive=true&includeItemTypes="
                       "MusicAlbum&fields=Genres" % (worker.seed["libraries"]["Music"],
                                                     worker.user_id))["Items"]
    artist = next(f for f in directory(worker, music) if f["filetype"] == "directory")
    theirs = directory(worker, artist["file"])
    genres = {g for a in albums if a["Name"] in {f["label"] for f in theirs}
              for g in a["Genres"]}
    assert genres
    genre = sorted(genres)[0]
    expected = sorted(a["Name"] for a in albums
                      if genre in a["Genres"] and a["Name"] in {f["label"] for f in theirs})
    assert sorted(_names(worker, artist["file"] + "?genre=" + quote(genre))) == expected


def _props(worker) -> dict:
    keys = ["Container.Property(%s)" % p for p in PROPS] + ["Container.PluginCategory"]
    got = labels(worker, *keys)
    return {k.split("(", 1)[-1].rstrip(")") if "Property" in k else k: got[k] for k in keys}


def test_properties_and_heading_in_the_gui(worker, kdev):
    bulk_id = _view(worker, "Bulk")
    bulk = browse_url(cid_of_tester(worker), bulk_id)
    raw = worker.jf("GET", "/Items?parentId=%s&userId=%s&fields=Genres,Studios"
                    % (bulk_id, worker.user_id))["Items"]
    genres = sorted({g for i in raw for g in i["Genres"]}, key=str.casefold)
    studios = sorted({s["Name"] for i in raw for s in i["Studios"]}, key=str.casefold)
    try:
        open_folder(worker, kdev, bulk + "?watched=unwatched")
        wait_for(lambda: _props(worker)["filter.groups"], 10, "filter properties")
        props = _props(worker)
        assert props["filter.groups"] == "watched,genre,res,hdr,audio,channels,studio"
        assert props["filter.base"] == bulk
        assert props["filter.active"] == "watched=unwatched"
        assert props["filter.genre"].split("|") == genres
        assert props["filter.studio"].split("|") == studios
        assert props["Container.PluginCategory"] == "Bulk"
        # a plain folder: the library list advertises no filter
        open_folder(worker, kdev, "plugin://plugin.video.jellybear/")
        assert not any(v for k, v in _props(worker).items() if k.startswith("filter."))
    finally:
        close_dialogs(kdev, worker)


def _ok_multiselect(worker, kdev) -> None:
    kdev("builtin", "SetFocus(5)")
    focus = "Control.HasFocus(5)"
    wait_for(lambda: _booleans(worker, focus)[focus], 5, "OK focused", interval=0.3)
    worker.rpc("Input.Select")


def _folder_path(worker) -> str:
    return labels(worker, "Container.FolderPath")["Container.FolderPath"]


def _focus_a_title(worker, kdev) -> None:
    def focused():
        if labels(worker, "ListItem.Label")["ListItem.Label"] in ("Kdev Alpha", "Kdev Beta",
                                                                  "The Matrix"):
            return True
        kdev("action", "down")
        return False
    wait_for(focused, 10, "a title focused", interval=0.5)


def test_the_context_menu_filters_and_clears(worker, kdev, beta_watched):
    movies = _movies(worker)
    wait_for(lambda: _names(worker, movies + "?watched=watched") == ["Kdev Beta"], 20,
             "Kdev Beta watched", interval=1)
    try:
        open_folder(worker, kdev, movies)
        gui_idle(worker)
        _focus_a_title(worker, kdev)
        entry = label(worker, FILTER_ENTRY)
        choose(worker, kdev, context_menu(worker, entry), entry)
        pick_in_dialog(worker, label(worker, FILTER_WATCHED))
        pick_in_dialog(worker, label(worker, FILTER_SEEN))      # toggles, the dialog stays
        _ok_multiselect(worker, kdev)
        pick_in_dialog(worker, label(worker, FILTER_SHOW).format(count=1))
        wait_for(lambda: _folder_path(worker) == movies + "?watched=watched", 15,
                 "filtered folder", interval=0.5)
        wait_for(lambda: labels(worker, "Container.NumItems")["Container.NumItems"] == "1",
                 10, "one title", interval=0.5)
        assert labels(worker, "Container.Property(filter.active)")[
            "Container.Property(filter.active)"] == "watched=watched"

        gui_idle(worker)
        _focus_a_title(worker, kdev)
        choose(worker, kdev, context_menu(worker, entry), entry)
        pick_in_dialog(worker, label(worker, FILTER_CLEAR))
        wait_for(lambda: _folder_path(worker) == movies, 15, "filter cleared", interval=0.5)
        wait_for(lambda: labels(worker, "Container.NumItems")["Container.NumItems"] == "3",
                 10, "all titles", interval=0.5)
    finally:
        close_dialogs(kdev, worker)


def test_cast_ids_and_more_metadata(worker):
    """A folder of one page carries cast; Bulk (1000) does not, by design."""
    cid = cid_of_tester(worker)
    movies = directory(worker, _movies(worker), ["uniqueid", "cast", "title"])
    matrix = next(m for m in movies if m["label"] == "The Matrix")
    assert matrix["uniqueid"] == {"imdb": "tt0133093", "tmdb": "603"}
    bulk = directory(worker, browse_url(cid, _view(worker, "Bulk")), ["cast", "genre", "studio"])
    assert bulk[0]["genre"] and bulk[0]["studio"] and not bulk[0]["cast"]
    shows = directory(worker, browse_url(cid, worker.seed["libraries"]["Shows"]),
                      ["uniqueid"])
    bb = next(s for s in shows if s["label"] == "Breaking Bad")
    assert bb["uniqueid"]["tvdb"] == "81189"
