import json
from collections import namedtuple
from pathlib import Path

import pytest

from jellybear import log
from jellybear.adapters.jellyfin.artwork import ArtUrls
from jellybear.adapters.jellyfin.browse_api import (
    BROWSE_FIELDS, PAGE_SIZE, JellyfinBrowse, JellyfinBrowseSource,
)
from jellybear.domain.errors import ConnectionLost, ServerRefused
from jellybear.domain.model import Library

FIXTURES = Path(__file__).parent.parent / "fixtures" / "jellyfin"
Call = namedtuple("Call", "path params")


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeClient:
    def __init__(self):
        self.calls = []
        self.timeouts = []
        self.answers = {}
        self.error = None

    def get(self, path, params=None, timeout=None):
        self.calls.append(Call(path, params))
        self.timeouts.append(timeout)
        if self.error:
            raise self.error
        answer = self.answers.get(path)
        return answer(params) if callable(answer) else answer


@pytest.fixture
def fake():
    return FakeClient()


@pytest.fixture
def browse(fake):
    return JellyfinBrowse(fake, "U1")


def test_children_query(browse, fake):
    fake.answers["/Items"] = fixture("browse_movies.json")
    raws = browse.children("P")
    assert fake.calls == [Call("/Items", {
        "parentId": "P", "recursive": "false", "excludeItemTypes": "Photo,PhotoAlbum",
        "userId": "U1", "sortBy": "ParentIndexNumber,IndexNumber,SortName", "startIndex": 0, "limit": 200,
        "fields": BROWSE_FIELDS + ",People", "enableUserData": "true",
        "enableTotalRecordCount": "true"})]
    assert raws == fixture("browse_movies.json")["Items"]


def test_a_folder_of_one_page_keeps_its_cast(browse, fake):
    fake.answers["/Items"] = {"Items": [{"Id": "a", "People": [{"Name": "X"}]}],
                              "TotalRecordCount": 1}
    assert browse.children("P") == [{"Id": "a", "People": [{"Name": "X"}]}]


def test_a_bigger_folder_comes_without_cast(browse, fake):
    """People costs too much on a big folder: asked on the first page only, and dropped
    there when more pages follow, so either all titles carry cast or none."""
    def page(params):
        start = params["startIndex"]
        people = "People" in params["fields"].split(",")
        return {"Items": [dict({"Id": "i%d" % n}, **({"People": [{"Name": "X"}]} if people
                                                      else {}))
                          for n in range(start, min(start + params["limit"], 250))],
                "TotalRecordCount": 250}

    fake.answers["/Items"] = page
    raws = browse.children("P")
    assert len(raws) == 250 and not any("People" in r for r in raws)
    assert [("People" in c.params["fields"]) for c in fake.calls] == [True, False]
    assert fake.calls[1].params["fields"] == BROWSE_FIELDS


def test_children_of_every_level(browse, fake):
    for name in ("browse_series", "browse_seasons", "browse_episodes"):
        fake.answers["/Items"] = fixture(name + ".json")
        assert [r["Name"] for r in browse.children("P")]


def test_a_big_folder_comes_whole_in_server_order(browse, fake):
    """Kodi gets every child at once: the skin's own jump and sort see the whole folder."""
    everything = [{"Id": "i%d" % n} for n in range(1003)]

    def page(params):
        start = params["startIndex"]
        return {"Items": everything[start:start + params["limit"]], "TotalRecordCount": 1003}

    fake.answers["/Items"] = page
    assert browse.children("P") == everything
    assert [c.params["startIndex"] for c in fake.calls] == [0, 200, 400, 600, 800, 1000]
    assert {c.params["parentId"] for c in fake.calls} == {"P"}


def test_a_folder_without_a_total_reads_until_a_short_page(browse, fake):
    everything = [{"Id": "i%d" % n} for n in range(250)]

    def page(params):
        start = params["startIndex"]
        return {"Items": everything[start:start + params["limit"]], "TotalRecordCount": None}

    fake.answers["/Items"] = page
    assert browse.children("P") == everything
    assert [c.params["startIndex"] for c in fake.calls] == [0, 200]


def test_views_include_the_playlists_view(browse, fake):
    fake.answers["/UserViews"] = fixture("browse_views.json")
    views = browse.views()
    assert fake.calls == [Call("/UserViews", {"userId": "U1"})]
    assert {(v.name, v.collection_type) for v in views} >= {
        ("Playlists", "playlists"), ("Movies", "movies"), ("Shows", "tvshows")}


def test_playlists_of_the_view(browse, fake):
    fake.answers["/Items"] = fixture("browse_playlists.json")
    raws = browse.playlists("V")
    assert fake.calls == [Call("/Items", {
        "parentId": "V", "includeItemTypes": "Playlist", "recursive": "true", "userId": "U1",
        "fields": BROWSE_FIELDS, "enableUserData": "true"})]
    assert [r["Type"] for r in raws] == ["Playlist"] * len(raws) and raws


def test_playlist_items_in_order(browse, fake):
    fake.answers["/Playlists/PL/Items"] = fixture("browse_playlist_items.json")
    raws = browse.playlist_items("PL")
    assert fake.calls == [Call("/Playlists/PL/Items", {
        "userId": "U1", "startIndex": 0, "limit": 200, "fields": BROWSE_FIELDS,
        "enableUserData": "true"})]
    assert [r["Type"] for r in raws] == ["Movie", "Episode"]
    assert raws[0]["Name"] == "Kdev Alpha"


def test_playlist_items_read_every_page(browse, fake):
    everything = [{"Id": "i%d" % n} for n in range(250)]

    def page(params):
        start = params["startIndex"]
        return {"Items": everything[start:start + params["limit"]], "TotalRecordCount": 250}

    fake.answers["/Playlists/PL/Items"] = page
    assert browse.playlist_items("PL") == everything
    assert [c.params["startIndex"] for c in fake.calls] == [0, 200]
    assert PAGE_SIZE == 200


def test_playlist_items_without_a_total_read_until_a_short_page(browse, fake):
    everything = [{"Id": "i%d" % n} for n in range(250)]

    def page(params):
        start = params["startIndex"]
        return {"Items": everything[start:start + params["limit"]]}

    fake.answers["/Playlists/PL/Items"] = page
    assert browse.playlist_items("PL") == everything
    assert [c.params["startIndex"] for c in fake.calls] == [0, 200]


def test_a_null_total_does_not_raise(browse, fake):
    fake.answers["/Items"] = {"Items": [{"Id": "a"}], "TotalRecordCount": None}
    assert browse.children("P") == [{"Id": "a"}]
    fake.answers["/Playlists/PL/Items"] = {"Items": [{"Id": "a"}], "TotalRecordCount": None}
    assert browse.playlist_items("PL") == [{"Id": "a"}]


def test_empty_answers(browse, fake):
    assert browse.views() == []
    assert browse.children("P") == []
    assert browse.playlists("V") == []
    assert browse.playlist_items("PL") == []
    fake.answers["/Items"] = {}
    assert browse.children("P") == []


@pytest.mark.parametrize("error", [ServerRefused(500), ConnectionLost("down")])
def test_server_errors_pass_through(browse, fake, error):
    fake.error = error
    for call in (browse.views, lambda: browse.children("P"),
                 lambda: browse.playlists("V"), lambda: browse.playlist_items("PL")):
        with pytest.raises(type(error)):
            call()


class FakeBrowse:
    def __init__(self):
        self.raws = fixture("browse_movies.json")["Items"]

    def views(self):
        return [Library("V1", "Movies", "movies")]

    def children(self, parent_id):
        return list(self.raws)

    def playlists(self, view_id):
        return fixture("browse_playlists.json")["Items"]

    def playlist_items(self, playlist_id):
        return fixture("browse_playlist_items.json")["Items"]

    def item(self, item_id):
        return [r for r in self.raws if r["Id"] == item_id]


@pytest.fixture
def source():
    api = FakeBrowse()
    return JellyfinBrowseSource(api, "c1", ArtUrls("https://jf.example", 1080)), api


def test_source_returns_entries(source):
    src, _ = source
    entries = src.children("P")
    assert [e.title for e in entries][0] == "Kdev Alpha" and len(entries) == 3
    assert {e.connection_id for e in entries} == {"c1"}
    assert src.views() == [Library("V1", "Movies", "movies")]
    assert [e.kind for e in src.playlists("V")] == ["Playlist"] * 4
    assert [e.media for e in src.playlist_items("PL")] == ["movie", "episode"]


def test_source_skips_a_bad_raw(source, caplog):
    src, api = source
    del api.raws[1]["Id"]
    logger = log.get("browse")          # does not propagate: hook the capture in
    logger.addHandler(caplog.handler)
    try:
        entries = src.children("P")
    finally:
        logger.removeHandler(caplog.handler)
    assert len(entries) == 2
    assert api.raws[1]["Name"] in caplog.text
    api.raws[0] = "junk"
    assert len(src.children("P")) == 1


def test_views_skip_one_without_an_id(browse, fake, caplog):
    fake.answers["/UserViews"] = {"Items": [{"Name": "Odd"}, {"Id": "V1", "Name": "Movies",
                                                              "CollectionType": "movies"}]}
    logger = log.get("browse")          # does not propagate: hook the capture in
    logger.addHandler(caplog.handler)
    try:
        views = browse.views()
    finally:
        logger.removeHandler(caplog.handler)
    assert views == [Library("V1", "Movies", "movies")]
    assert "Odd" in caplog.text


def test_every_read_waits_at_most_15_s(browse, fake):
    """A slow server shows unreachable before the plugin's 30 s IPC wait runs out."""
    fake.answers = {"/UserViews": {"Items": [{"Id": "v", "CollectionType": "movies"}]},
                    "/Items": {"Items": [], "TotalRecordCount": 0},
                    "/Playlists/pl/Items": {"Items": [], "TotalRecordCount": 0}}
    browse.views()
    browse.children("p")
    browse.playlists("v")
    browse.playlist_items("pl")
    assert fake.timeouts == [(5, 15)] * 4


def test_name_of_a_folder(browse, fake):
    fake.answers["/Items/F1"] = {"Id": "F1", "Name": "Season 1"}
    assert browse.name("F1") == "Season 1"
    assert fake.calls == [Call("/Items/F1", {"userId": "U1"})]
    fake.answers["/Items/F2"] = None
    assert browse.name("F2") == ""


def test_one_title_is_read_as_a_folder_line_with_its_cast(browse, fake):
    fake.answers["/Items"] = {"Items": fixture("browse_movies.json")["Items"][:1]}
    raws = browse.item("I1")
    assert fake.calls == [Call("/Items", {
        "ids": "I1", "userId": "U1", "fields": BROWSE_FIELDS + ",People",
        "enableUserData": "true"})]
    assert raws == fixture("browse_movies.json")["Items"][:1]


def test_one_title_the_server_lacks_is_none(browse, fake):
    fake.answers["/Items"] = {"Items": []}
    assert browse.item("gone") == []


def test_source_maps_one_title(source):
    src, api = source
    first = api.raws[0]
    entries = src.item(first["Id"])
    assert [(e.item_id, e.title) for e in entries] == [(first["Id"], "Kdev Alpha")]


def test_a_home_videos_folder_lists_folders_and_videos_but_no_pictures(source):
    src, api = source
    api.raws = [
        {"Id": "f", "Name": "2019", "Type": "Folder", "IsFolder": True},
        {"Id": "v", "Name": "Beach", "Type": "Video", "IsFolder": False,
         "RunTimeTicks": 600 * 10_000_000,
         "UserData": {"PlaybackPositionTicks": 60 * 10_000_000, "Played": False}},
        {"Id": "p", "Name": "IMG_1", "Type": "Photo", "IsFolder": False},
        {"Id": "a", "Name": "Album", "Type": "PhotoAlbum", "IsFolder": True},
    ]
    entries = src.children("P")
    assert [(e.title, e.folder, e.media) for e in entries] == [
        ("2019", True, ""), ("Beach", False, "video")]
    assert entries[1].resume == (60.0, 600.0)


def test_first_media_type_reads_one_item(browse, fake):
    fake.answers["/Playlists/PL/Items"] = {"Items": [{"Id": "x", "MediaType": "Video"}]}
    assert browse.first_media_type("PL") == "Video"
    assert fake.calls == [Call("/Playlists/PL/Items", {
        "userId": "U1", "startIndex": 0, "limit": 1, "enableUserData": "false",
        "enableImages": "false"})]


def test_first_media_type_of_an_empty_playlist(browse, fake):
    fake.answers["/Playlists/PL/Items"] = {"Items": []}
    assert browse.first_media_type("PL") == ""
