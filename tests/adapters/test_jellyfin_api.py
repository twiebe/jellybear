import json
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from jellybear.adapters.jellyfin.api import SYNC_FIELDS, JellyfinApi
from jellybear.adapters.jellyfin.artwork import ArtUrls
from jellybear.adapters.jellyfin.client import PLAYBACK_TIMEOUT
from jellybear.domain.errors import ConnectionLost, ServerRefused
from jellybear.domain.model import ItemKind, ItemRef, Library, Segment, SegmentKind

FIXTURES = Path(__file__).parent.parent / "fixtures" / "jellyfin"
Call = namedtuple("Call", "method path params json")


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeClient:
    base_url, verify_tls = "http://s:8096", True

    def __init__(self):
        self.calls = []
        self.timeouts = []
        self.answers = {"/Items": {"Items": [], "TotalRecordCount": 0}}

    def answer(self, path, value):
        self.answers[path] = value

    def _do(self, method, path, params, body):
        self.calls.append(Call(method, path, params, body))
        return self.answers.get(path)

    def get(self, path, params=None, timeout=None):
        self.timeouts.append(timeout)
        return self._do("GET", path, params, None)

    def post(self, path, json=None, params=None, timeout=None):
        self.timeouts.append(timeout)
        return self._do("POST", path, params, json)

    def delete(self, path, params=None):
        return self._do("DELETE", path, params, None)


@pytest.fixture
def fake():
    return FakeClient()


@pytest.fixture
def api(fake):
    return JellyfinApi(fake, "U1", "c1", ArtUrls("http://s:8096", 1080))


def test_public_users(api, fake):
    fake.answer("/Users/Public", [{"Name": "ann"}, {"Name": "bob"}])
    assert api.public_users() == ["ann", "bob"]
    fake.answer("/Users/Public", fixture("users_public.json"))
    assert api.public_users() == []


def test_user_name_of_the_signed_in_user(api, fake):
    fake.answer("/Users/Me", {"Name": "tester", "Id": "U1"})
    assert api.user_name() == "tester"
    assert fake.calls[-1].path == "/Users/Me" and fake.calls[-1].method == "GET"
    fake.answer("/Users/Me", None)
    assert api.user_name() == ""


def test_authenticate_returns_user_id_and_token(api, fake):
    fake.answer("/Users/AuthenticateByName", fixture("auth_by_name.json"))
    user_id, token = api.authenticate("tester", "pw")
    assert user_id == fixture("auth_by_name.json")["User"]["Id"]
    assert token == "ACCESS_TOKEN_PLACEHOLDER"
    assert fake.calls[0][:2] == ("POST", "/Users/AuthenticateByName")
    assert fake.calls[0].json == {"Username": "tester", "Pw": "pw"}


def test_quick_connect_enabled(api, fake):
    fake.answer("/QuickConnect/Enabled", fixture("quickconnect_enabled.json"))
    assert api.quick_connect_enabled() is True
    fake.answer("/QuickConnect/Enabled", False)
    assert api.quick_connect_enabled() is False


def test_quick_connect_uses_post_initiate(api, fake):
    fake.answer("/QuickConnect/Initiate", fixture("quickconnect_initiate.json"))
    secret, code = api.quick_connect_start()
    assert fake.calls[0][:2] == ("POST", "/QuickConnect/Initiate")
    assert secret == fixture("quickconnect_initiate.json")["Secret"]
    assert code == fixture("quickconnect_initiate.json")["Code"]


def test_quick_connect_state_reads_authenticated(api, fake):
    fake.answer("/QuickConnect/Connect", fixture("quickconnect_state.json"))
    assert api.quick_connect_state("S") is False
    assert fake.calls[0].params == {"secret": "S"}
    fake.answer("/QuickConnect/Connect", {"Authenticated": True})
    assert api.quick_connect_state("S") is True


def test_quick_connect_finish_posts_secret(api, fake):
    fake.answer("/Users/AuthenticateWithQuickConnect", fixture("auth_by_name.json"))
    user_id, token = api.quick_connect_finish("S")
    assert fake.calls[0][:2] == ("POST", "/Users/AuthenticateWithQuickConnect")
    assert fake.calls[0].json == {"Secret": "S"}
    assert token == "ACCESS_TOKEN_PLACEHOLDER" and user_id


def test_logout(api, fake):
    api.logout()
    assert fake.calls[0][:2] == ("POST", "/Sessions/Logout")
    api.logout(timeout=(3, 5))
    assert fake.timeouts == [None, (3, 5)]


def test_libraries_from_views(api, fake):
    fake.answer("/UserViews", fixture("views.json"))
    libs = api.libraries()
    assert fake.calls[0].params == {"userId": "U1"}
    assert Library("f137a2dd21bbc1b99aa5c0f6bf02a805", "Movies", "movies") in libs
    assert {lib.collection_type for lib in libs} >= {"movies", "tvshows"}


def test_items_always_sends_parent_types_recursive(api, fake):
    fake.answer("/Items", fixture("movies_page.json"))
    items, total = api.items("L", [ItemKind.MOVIE], 0, 100)
    p = fake.calls[-1].params
    assert fake.calls[-1][:2] == ("GET", "/Items")
    assert p["parentId"] == "L" and p["includeItemTypes"] == "Movie" and p["recursive"] == "true"
    assert p["sortBy"] == "DateCreated,SortName" and p["sortOrder"] == "Descending"
    assert p["userId"] == "U1" and p["fields"] == SYNC_FIELDS
    assert p["enableUserData"] == "true" and p["enableTotalRecordCount"] == "true"
    assert p["startIndex"] == 0 and p["limit"] == 100
    assert "minDateLastSaved" not in p and "ids" not in p
    assert total == fixture("movies_page.json")["TotalRecordCount"]
    assert [i.id for i in items] == [i["Id"] for i in fixture("movies_page.json")["Items"]]
    # domain items of this connection, placed in the library listed
    first = fixture("movies_page.json")["Items"][0]
    assert items[0].item.ref == ItemRef("c1", first["Id"]) and items[0].item.library_id == "L"
    assert items[0].item.title == first["Name"] and items[0].kind is ItemKind.MOVIE
    fake.answer("/Items", {"Items": [dict(first, ImageTags={"Primary": "t"})],
                           "TotalRecordCount": 1})
    poster = api.items("L", [ItemKind.MOVIE], 0, 1)[0][0].item.artwork["poster"]
    assert poster.startswith("http://s:8096/Items/%s/Images/Primary" % first["Id"])


def test_items_joins_several_kinds(api, fake):
    api.items("L", [ItemKind.SERIES, ItemKind.BOXSET], 0, 10)
    assert fake.calls[-1].params["includeItemTypes"] == "Series,BoxSet"


def test_items_since_uses_min_date_last_saved(api, fake):
    api.items("L", [ItemKind.MOVIE], 0, 10,
              since=datetime(2026, 11, 29, 20, 0, tzinfo=timezone(timedelta(hours=2))))
    p = fake.calls[-1].params
    assert p["minDateLastSaved"] == "2026-11-29T18:00:00Z"
    assert "minDateLastSavedForUser" not in p


def test_items_by_ids_drops_parent(api, fake):
    api.items("L", [ItemKind.MOVIE], 0, 10, ids=["a", "b"])
    p = fake.calls[-1].params
    assert p["ids"] == "a,b" and "parentId" not in p
    assert p["includeItemTypes"] == "Movie"


def test_items_of_a_parent_replace_the_library(api, fake):
    api.items("L", [ItemKind.MOVIE], 0, 10, parent_id="SET1")
    p = fake.calls[-1].params
    assert p["parentId"] == "SET1" and p["recursive"] == "true"


def test_server_date_comes_from_the_client(api, fake):
    moment = datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc)
    fake.server_date = lambda: moment
    assert api.server_date() == moment


def test_episodes_and_seasons(api, fake):
    fake.answer("/Shows/S1/Episodes", fixture("show_episodes.json"))
    fake.answer("/Shows/S1/Seasons", fixture("show_seasons.json"))
    episodes = api.episodes("S1")
    assert [e.kind for e in episodes] == [ItemKind.EPISODE] * 3
    assert episodes[0].series_id and episodes[0].season_id
    assert fake.calls[-1].params == {"userId": "U1", "fields": SYNC_FIELDS,
                                     "enableUserData": "true", "isMissing": "false"}
    assert [s.kind for s in api.seasons("S1")] == [ItemKind.SEASON]
    assert fake.calls[-1].params == {"userId": "U1", "fields": SYNC_FIELDS, "isMissing": "false"}


def test_count_uses_limit_zero(api, fake):
    fake.answer("/Items", {"Items": [], "TotalRecordCount": 42})
    assert api.count("L", [ItemKind.MOVIE]) == 42
    p = fake.calls[-1].params
    assert p["limit"] == 0 and p["enableTotalRecordCount"] == "true"
    assert p["parentId"] == "L" and p["includeItemTypes"] == "Movie"
    assert not {"fields", "enableUserData", "sortBy", "sortOrder"} & set(p)
    assert p["enableImages"] == "false"


def test_id_etags_reads_fixture(api, fake):
    fake.answer("/Items", fixture("movies_ids_etags.json"))
    etags = api.id_etags("L", [ItemKind.MOVIE])
    raw = fixture("movies_ids_etags.json")["Items"]
    assert etags == {i["Id"]: i["Etag"] for i in raw} and etags
    p = fake.calls[0].params
    assert p["fields"] == "Etag" and p["enableImages"] == "false" and p["enableUserData"] == "false"
    # a fixed order, so no id falls between two pages (Jellyfin ignores an unknown sortBy
    # such as Id; new items sort last)
    assert p["sortBy"] == "DateCreated,SortName" and p["sortOrder"] == "Ascending"


def test_id_etags_pages_by_1000(api, fake):
    def page(path, params=None):
        start = params["startIndex"]
        n = max(0, min(1000, 2300 - start))
        return {"TotalRecordCount": 2300,
                "Items": [{"Id": "i%d" % (start + k), "Etag": "e"} for k in range(n)]}
    fake.get = lambda path, params=None: (fake.calls.append(Call("GET", path, params, None)),
                                          page(path, params))[1]
    etags = api.id_etags("L", [ItemKind.MOVIE])
    assert len(etags) == 2300
    assert [c.params["startIndex"] for c in fake.calls] == [0, 1000, 2000]
    assert all(c.params["limit"] == 1000 for c in fake.calls)


def test_id_etags_stops_on_empty_page(api, fake):
    fake.answer("/Items", {"Items": [], "TotalRecordCount": 5})
    assert api.id_etags("L", [ItemKind.MOVIE]) == {}
    assert len(fake.calls) == 1


def test_user_data_get(api, fake):
    fake.answer("/UserItems/I/UserData", fixture("user_data.json"))
    assert api.user_data("I").play_count == 15
    assert fake.calls[0].params == {"userId": "U1"}


def test_set_user_data_posts_position_and_optional_played(api, fake):
    api.set_user_data("I", 600000000)
    api.set_user_data("I", 0, played=True)
    assert fake.calls[0][:2] == ("POST", "/UserItems/I/UserData")
    assert fake.calls[0].params == {"userId": "U1"}
    assert fake.calls[0].json == {"PlaybackPositionTicks": 600000000}
    assert fake.calls[1].json == {"PlaybackPositionTicks": 0, "Played": True}


def test_unmark_played_is_delete_user_played_items(api, fake):
    api.unmark_played("I")
    assert fake.calls[0][:2] == ("DELETE", "/UserPlayedItems/I")
    assert fake.calls[0].params == {"userId": "U1"}


def test_segments(api, fake):
    fake.answer("/MediaSegments/I", fixture("media_segments.json"))
    assert api.segments("I") == []
    fake.answer("/MediaSegments/I", {"Items": [{"Type": "Intro", "StartTicks": 1, "EndTicks": 2}]})
    assert api.segments("I")[0] == Segment(SegmentKind.INTRO, 1e-7, 2e-7)


def test_playback_info_body_and_bitrate(api, fake):
    fake.answer("/Items/I/PlaybackInfo", fixture("playback_info.json"))
    info = api.playback_info("I", {"Name": "p"}, 20000000)
    assert info["MediaSources"]
    c = fake.calls[0]
    assert c[:2] == ("POST", "/Items/I/PlaybackInfo")
    assert c.params == {"userId": "U1", "maxStreamingBitrate": 20000000}
    assert c.json == {"DeviceProfile": {"Name": "p"}, "EnableDirectPlay": True,
                      "EnableDirectStream": True, "EnableTranscoding": True,
                      "AutoOpenLiveStream": False}
    api.playback_info("I", {}, None)
    assert fake.calls[1].params == {"userId": "U1"}


def test_reports_post_to_sessions_playing(api, fake):
    api.report_start({"a": 1})
    api.report_progress({"b": 2})
    api.report_stop({"c": 3})
    assert [(c.path, c.json) for c in fake.calls] == [
        ("/Sessions/Playing", {"a": 1}), ("/Sessions/Playing/Progress", {"b": 2}),
        ("/Sessions/Playing/Stopped", {"c": 3})]
    assert all(c.method == "POST" for c in fake.calls)


def test_playback_calls_wait_only_briefly(api, fake):
    # M2: they share the worker with sync calls; a long wait makes a skip come late
    assert PLAYBACK_TIMEOUT == (3, 5)
    api.report_start({})
    api.report_progress({})
    api.report_stop({})
    fake.answer("/MediaSegments/I", {"Items": []})
    api.segments("I")
    assert fake.timeouts == [PLAYBACK_TIMEOUT] * 4


def test_capabilities_posted_full(api, fake):
    api.capabilities()
    assert fake.calls[0][:2] == ("POST", "/Sessions/Capabilities/Full")
    assert fake.calls[0].json == {"PlayableMediaTypes": ["Video", "Audio"],
                                  "SupportsMediaControl": False, "SupportedCommands": []}


def test_api_covers_the_media_server_port():
    from jellybear.ports.media_server import MediaServer
    names = [n for n in vars(MediaServer) if not n.startswith("_")]
    assert names and all(callable(getattr(JellyfinApi, n, None)) for n in names)


def test_set_favorite_uses_the_12x_route(api, fake):
    fake.answer("/UserFavoriteItems/m1", fixture("user_favorite.json"))
    api.set_favorite("m1", True)
    assert fake.calls[-1] == Call("POST", "/UserFavoriteItems/m1", {"userId": "U1"}, None)
    api.set_favorite("m1", False)
    assert fake.calls[-1] == Call("DELETE", "/UserFavoriteItems/m1", {"userId": "U1"}, None)


def test_the_recorded_favorite_answer_is_a_favorite(api, fake):
    fake.answer("/UserItems/m1/UserData", fixture("user_favorite.json"))
    assert api.user_data("m1").favorite is True


def test_refresh_asks_for_missing_metadata_only(api, fake):
    api.refresh("m1")
    assert fake.calls[-1] == Call("POST", "/Items/m1/Refresh", {
        "metadataRefreshMode": "FullRefresh", "imageRefreshMode": "FullRefresh",
        "replaceAllMetadata": "false", "replaceAllImages": "false"}, None)


def test_playlists_of_the_user_with_their_media_type(api, fake):
    fake.answer("/Items", fixture("user_playlists.json"))
    found = api.playlists()
    assert [(p.name, p.media_type) for p in found] == [
        ("Evening", "Video"), ("Songs", "Audio"), ("Weekend", "Video")]
    call = fake.calls[-1]
    assert call.params["includeItemTypes"] == "Playlist" and call.params["userId"] == "U1"
    assert call.params["fields"] == "MediaType" and "parentId" not in call.params


def test_playlist_item_ids_read_the_playlist_not_its_items(api, fake):
    fake.answer("/Playlists/P1", fixture("playlist_ids.json"))
    assert api.playlist_item_ids("P1") == ["334c6e0a50df245973358fed7db54cb8"]
    assert fake.calls[-1] == Call("GET", "/Playlists/P1", None, None)


def test_create_and_add_to_a_playlist(api, fake):
    fake.answer("/Playlists", {"Id": "NEW"})
    assert api.create_playlist("Friday", "Audio") == "NEW"
    assert fake.calls[-1] == Call("POST", "/Playlists", None, {
        "Name": "Friday", "MediaType": "Audio", "UserId": "U1", "IsPublic": False})
    api.add_to_playlist("NEW", ["a", "b"])
    assert fake.calls[-1] == Call("POST", "/Playlists/NEW/Items",
                                  {"ids": "a,b", "userId": "U1"}, None)
    count = len(fake.calls)
    api.add_to_playlist("NEW", [])
    assert len(fake.calls) == count


def test_remove_from_a_playlist_in_parts(api, fake):
    fake.answer("/Playlists/P1/Items", None)
    api.remove_from_playlist("P1", ["a", "b"])
    assert fake.calls == [Call("DELETE", "/Playlists/P1/Items", {"entryIds": "a,b"}, None)]
    api.remove_from_playlist("P1", [str(i) for i in range(101)])
    assert [len(c.params["entryIds"].split(",")) for c in fake.calls[1:]] == [100, 1]


def test_a_create_answer_without_an_id_is_connection_lost(api, fake):
    fake.answer("/Playlists", {})
    with pytest.raises(ConnectionLost):
        api.create_playlist("x", "Video")


def test_child_ids_of_an_album_in_track_order(api, fake):
    fake.answer("/Items", {"Items": [{"Id": "s1"}, {"Id": "s2"}, {}]})
    assert api.child_ids("A1") == ["s1", "s2"]
    params = fake.calls[-1].params
    assert params["parentId"] == "A1" and params["isFolder"] == "false"
    assert params["sortBy"] == "ParentIndexNumber,IndexNumber,SortName"


def test_menu_state_takes_one_light_call(api, fake):
    fake.answer("/Items", {"Items": [{"Id": "M1", "CanDelete": True, "UserData": {
        "Played": True, "IsFavorite": True, "PlaybackPositionTicks": 600000000}}]})
    state, can_delete = api.menu_state("M1")
    assert (state.played, state.favorite, state.position_seconds) == (True, True, 60.0)
    assert can_delete is True
    (call,) = fake.calls
    assert (call.params["ids"], call.params["fields"]) == ("M1", "CanDelete")


def test_menu_state_of_a_title_the_server_no_longer_has(api, fake):
    fake.answer("/Items", {"Items": []})
    with pytest.raises(ServerRefused) as error:
        api.menu_state("M1")
    assert error.value.status == 404


def test_delete_target_names_an_episode_with_its_series(api, fake):
    fake.answer("/Items/E1", {"Name": "Pilot", "Type": "Episode", "SeriesName": "Kdev Show",
                              "CanDelete": True, "IsFolder": False, "RecursiveItemCount": 9})
    target = api.delete_target("E1")
    assert (target.title, target.can_delete, target.count) == ("Kdev Show – Pilot", True, 0)
    assert fake.calls[-1].params["fields"] == "CanDelete,RecursiveItemCount"


def test_delete_target_of_a_folder_counts_its_titles_and_trusts_only_true(api, fake):
    fake.answer("/Items/S1", {"Name": "Kdev Show", "Type": "Series", "IsFolder": True,
                              "RecursiveItemCount": 3, "CanDelete": "yes"})
    target = api.delete_target("S1")
    assert (target.title, target.can_delete, target.count) == ("Kdev Show", False, 3)


def test_delete_and_everything_below(api, fake):
    fake.answer("/Items", {"Items": [{"Id": "s1"}, {"Id": "e1"}]})
    assert api.descendant_ids("S1") == ["s1", "e1"]
    assert fake.calls[-1].params["recursive"] == "true" and "isFolder" not in fake.calls[-1].params
    api.delete_item("S1")
    assert fake.calls[-1] == Call("DELETE", "/Items/S1", None, None)


def test_ancestors_contain_the_library_view_id(api, fake):
    views = {v.name: v.id for v in _libraries(api, fake)}
    fake.answer("/Items/m1/Ancestors", fixture("items_ancestors.json"))
    assert api.ancestor_ids("m1") == [a["Id"] for a in fixture("items_ancestors.json")]
    assert fake.calls[-1] == Call("GET", "/Items/m1/Ancestors", {"userId": "U1"}, None)
    assert views["Movies"] in api.ancestor_ids("m1")
    fake.answer("/Items/e1/Ancestors", fixture("items_ancestors_episode.json"))
    assert views["Shows"] in api.ancestor_ids("e1")


def _libraries(api, fake):
    fake.answer("/UserViews", fixture("views.json"))
    return api.libraries()


def test_empty_answers_give_empty_results(api, fake):
    # a 204 reaches the api as None
    assert api.libraries() == []
    assert api.episodes("s1") == []
    assert api.seasons("s1") == []
    fake.answers["/Items"] = None
    assert api.items("L", [ItemKind.MOVIE], 0, 10) == ([], 0)
    assert api.count("L", [ItemKind.MOVIE]) == 0
    assert api.id_etags("L", [ItemKind.MOVIE]) == {}
    assert api.segments("m1") == []
    assert api.ancestor_ids("m1") == []
    assert api.quick_connect_state("s") is False


def test_malformed_auth_answer_is_connection_lost(api, fake):
    for body in (None, [], {"User": {}}, {"AccessToken": "t"}):
        fake.answer("/Users/AuthenticateByName", body)
        with pytest.raises(ConnectionLost, match="unexpected answer"):
            api.authenticate("u", "p")
        fake.answer("/Users/AuthenticateWithQuickConnect", body)
        with pytest.raises(ConnectionLost, match="unexpected answer"):
            api.quick_connect_finish("s")


def test_fake_media_server_matches_the_new_calls():
    from fakes import FakeMediaServer
    fake_server = FakeMediaServer()
    fake_server.raws["L"] = [{"Id": "m1", "Type": "Movie"}]
    assert fake_server.ancestor_ids("m1") == ["L"]
    fake_server.ancestors["m1"] = ["x", "L"]
    assert fake_server.ancestor_ids("m1") == ["x", "L"]
    fake_server.set_favorite("m1", True)
    assert fake_server.favorites == {"m1"}
    fake_server.set_favorite("m1", False)
    assert fake_server.favorites == set()
    fake_server.refresh("m1")
    assert fake_server.refreshed == ["m1"]
    fake_server.refuse_refresh = True
    with pytest.raises(ServerRefused):
        fake_server.refresh("m2")
    assert fake_server.refreshed == ["m1"]


def test_every_listing_leaves_missing_episodes_out(api, fake):
    """Jellyfin 12.3 takes isMissing on /Items and /Shows/{id}/...; with false it keeps
    movies, collections, series and seasons (checked on the kdev server)."""
    api.items("L", [ItemKind.EPISODE], 0, 10)
    api.items("L", [ItemKind.MOVIE], 0, 10, ids=["a"])
    api.count("L", [ItemKind.EPISODE])
    api.id_etags("L", [ItemKind.EPISODE])
    api.episodes("S1")
    api.seasons("S1")
    assert [c.params.get("isMissing") for c in fake.calls] == ["false"] * 6


def test_the_fake_lists_collections_as_jellyfin_does():
    """Recorded on Jellyfin 12.3 with one collection of a Movies movie: under a library
    parent the collection is listed only when BoxSet is the one type asked for. A collection
    lists in every library that holds one of its movies; an empty one in none."""
    from fakes import FakeMediaServer
    alone = fixture("boxsets_ids_etags.json")["Items"]
    mixed = fixture("movies_boxsets_ids_etags.json")["Items"]
    assert [i["Type"] for i in alone] == ["BoxSet"]
    assert mixed and {i["Type"] for i in mixed} == {"Movie"}

    server = FakeMediaServer()
    server.raws["L"] = [{"Id": "m1", "Type": "Movie"}, {"Id": "b1", "Type": "BoxSet"}]
    movie, boxset = [ItemKind.MOVIE], [ItemKind.BOXSET]
    both = [ItemKind.MOVIE, ItemKind.BOXSET]
    assert [i.id for i in server.items("L", boxset, 0, 10)[0]] == ["b1"]
    assert [i.id for i in server.items("L", both, 0, 10)[0]] == ["m1"]
    assert server.count("L", both) == 1 and server.count("L", boxset) == 1
    assert set(server.id_etags("L", both)) == {"m1"}
    assert set(server.id_etags("L", boxset)) == {"b1"}
    assert server.count("L", movie) == 1


def test_play_states_list_ids_and_user_data_only(api, fake):
    fake.answer("/Items", {"TotalRecordCount": 4, "Items": [
        {"Id": "e1", "UserData": {"Played": True, "PlayCount": 2}},
        {"Id": "e2", "UserData": {"PlaybackPositionTicks": 600 * 10 ** 7}},
        {"Id": "e3"},                                   # no user data: left out
        {"Id": "e4", "UserData": {"PlayCount": "x"}}]})  # unreadable: left out
    states, size, total = api.play_states("L", [ItemKind.EPISODE], 1000, 1000)
    p = fake.calls[-1].params
    assert (p["parentId"], p["includeItemTypes"], p["startIndex"], p["limit"]) == (
        "L", "Episode", 1000, 1000)
    assert p["enableUserData"] == "true" and p["enableImages"] == "false"
    assert "fields" not in p and not any(k.startswith("minDate") for k in p)
    assert p["sortOrder"] == "Ascending"         # an item added meanwhile goes to the end
    assert (size, total) == (4, 4) and set(states) == {"e1", "e2"}
    assert (states["e1"].played, states["e1"].play_count) == (True, 2)
    assert states["e2"].position_seconds == 600.0


def test_page_ids_lists_one_window_in_the_order_of_items(api, fake):
    fake.answer("/Items", fixture("movies_ids_etags.json"))
    ids, total = api.page_ids("L", [ItemKind.MOVIE], 200, 100,
                              since=datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc))
    raw = fixture("movies_ids_etags.json")
    assert ids == [i["Id"] for i in raw["Items"]] and total == raw["TotalRecordCount"]
    p = fake.calls[-1].params
    assert p["parentId"] == "L" and p["includeItemTypes"] == "Movie"
    assert p["sortBy"] == "DateCreated,SortName" and p["sortOrder"] == "Descending"
    assert p["startIndex"] == 200 and p["limit"] == 100
    assert p["fields"] == "Etag" and p["enableImages"] == "false"
    assert p["enableUserData"] == "false" and p["isMissing"] == "false"
    assert p["minDateLastSaved"] == "2026-11-29T18:00:00Z"


@pytest.mark.parametrize("kw", [{}, {"connection_id": "c1"},
                                {"art": ArtUrls("http://s:8096", 1080)}])
def test_an_api_without_connection_and_art_reads_no_items(fake, kw):
    """Items carry their connection and art; a default would write them under ""."""
    bare = JellyfinApi(fake, "U1", **kw)
    fake.answer("/Items", {"Items": [{"Id": "m1", "Type": "Movie"}], "TotalRecordCount": 1})
    with pytest.raises(ValueError):
        bare.items("L", [ItemKind.MOVIE], 0, 10)
    with pytest.raises(ValueError):
        bare.episodes("S1")


def test_bookmark_prefs_read_and_replace(api, fake):
    fake.answer("/DisplayPreferences/jellybear-bookmarks",
                {"CustomPrefs": {"movie/tmdb/603": "106,331", "tvhome": ""}})
    assert api.bookmark_prefs() == {"movie/tmdb/603": "106,331", "tvhome": ""}
    get = fake.calls[-1]
    assert get.params == {"userId": "U1", "client": "jellybear"}
    api.set_bookmark_prefs({"movie/tmdb/603": "1"})
    post = fake.calls[-1]
    assert (post.method, post.path, post.params) == \
        ("POST", "/DisplayPreferences/jellybear-bookmarks", {"userId": "U1", "client": "jellybear"})
    assert post.json["CustomPrefs"] == {"movie/tmdb/603": "1"}
    assert post.json["Client"] == "jellybear"
    assert fake.timeouts[-2:] == [PLAYBACK_TIMEOUT, PLAYBACK_TIMEOUT]


def test_bookmark_items_reads_series_provider_ids_for_episodes(api, fake):
    answers = iter([
        {"Items": [{"Id": "e1", "Type": "Episode", "SeriesId": "s1", "ParentIndexNumber": 1,
                    "IndexNumber": 2},
                   {"Id": "m1", "Type": "Movie", "ProviderIds": {"Tmdb": "603"}}]},
        {"Items": [{"Id": "s1", "ProviderIds": {"Tvdb": "81189"}}]}])
    fake.answers["/Items"] = None
    fake._do = lambda method, path, params, body: (fake.calls.append(
        Call(method, path, params, body)), next(answers))[1]
    items = api.bookmark_items(["e1", "m1"])
    assert [i.key for i in items] == ["episode/tvdb/81189/001002", "movie/tmdb/603"]
    assert fake.calls[0].params["Ids"] == "e1,m1"
    assert fake.calls[0].params["Fields"] == "ProviderIds,Chapters"
    assert fake.calls[1].params["Ids"] == "s1"
    assert api.bookmark_items([]) == []


def _answering(fake, answer):
    def do(method, path, params, body):
        fake.calls.append(Call(method, path, params, body))
        return answer(params)
    fake._do = do


def test_bookmark_items_asks_in_chunks(api, fake):
    ids = ["i%03d" % n for n in range(250)]
    _answering(fake, lambda p: {"Items": [{"Id": i, "Type": "Movie"}
                                          for i in p["Ids"].split(",")]})
    assert [i.item_id for i in api.bookmark_items(ids)] == ids
    assert [len(c.params["Ids"].split(",")) for c in fake.calls] == [100, 100, 50]


def test_bookmark_items_never_rekeys_an_episode_without_its_series(api, fake):
    _answering(fake, lambda p: {"Items": [{"Id": "e1", "Type": "Episode", "SeriesId": "s1",
                                           "ParentIndexNumber": 1, "IndexNumber": 2}]}
               if p["Ids"] == "e1" else {"Items": []})
    (item,) = api.bookmark_items(["e1"])
    assert (item.item_id, item.key) == ("e1", "")
