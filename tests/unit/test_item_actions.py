import pytest
import sqlite3

from fakes import FakeMediaServer, FakeUi, http_error
from jellybear import strings
from jellybear.adapters.kodi import ipc
from jellybear.app.item_actions import ItemActions
from jellybear.domain.errors import AuthRejected, ConnectionLost, ItemError
from jellybear.domain.model import ItemRef

REF = ItemRef("c1", "m1")
PLAYLIST, FAVORITE, REFRESH = 0, 1, 2     # a movie: playlist, favourite, refresh


class Rig:
    def __init__(self, mapped=True, answer=None):
        self.server = FakeMediaServer()
        self.ui = FakeUi()
        self.sent = []
        self.answer = answer if answer is not None else {"ok": True}
        self.looked = []
        self.mapped = mapped
        self.lookup_error = None
        self.actions = ItemActions(self._lookup, self._api_for, self.ui, self._request,
                                   label_of=lambda cid: "Home (ann)")

    def _lookup(self, kodi_type, kodi_id):
        self.looked.append((kodi_type, kodi_id))
        if self.lookup_error:
            raise self.lookup_error
        return REF if self.mapped else None

    def _api_for(self, cid):
        assert cid == REF.connection_id
        return self.server

    def _request(self, msg):
        self.sent.append(msg)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def menu(self, kodi_type="movie"):
        self.actions.menu(kodi_type, 7)

    def browse(self, kodi_type="movie", pick=None):
        """The menu of a Browse line; ``pick``: the string id of the entry chosen."""
        self.ui.selects = [] if pick is None else [str(pick)]
        self.actions.browse_menu(REF, kodi_type)


def texts(ui, kind):
    return [c[1:] for c in ui.of(kind)]


def test_context_on_foreign_item_does_nothing():
    rig = Rig(mapped=False)
    rig.menu()
    assert rig.ui.of("notify") == [("notify", str(strings.NOT_OURS))]
    assert rig.server.calls == [] and rig.sent == [] and rig.ui.of("select") == []


def test_favorite_label_follows_the_server_state():
    rig = Rig()
    rig.menu()
    assert rig.ui.of("select")[0][1:3] == (str(strings.TITLE), [
        str(strings.PLAYLIST_ENTRY), str(strings.FAVORITE_ADD), str(strings.REFRESH)])
    rig = Rig()
    rig.server.user_datas["m1"] = {"IsFavorite": True}
    rig.menu()
    assert rig.ui.of("select")[0][2] == [str(strings.PLAYLIST_ENTRY), str(strings.FAVORITE_REMOVE),
                                         str(strings.REFRESH)]


def test_favorite_toggles_on_the_server():
    rig = Rig()
    rig.ui.selects = [FAVORITE]
    rig.menu()
    assert rig.server.favorites == {"m1"}
    assert rig.ui.of("notify") == [("notify", str(strings.FAVORITE_ADDED))]
    rig.ui.selects = [FAVORITE]
    rig.server.user_datas["m1"] = {"IsFavorite": True}
    rig.menu()
    assert rig.server.favorites == set()
    assert rig.ui.of("notify")[-1] == ("notify", str(strings.FAVORITE_REMOVED))
    assert rig.sent == []


def test_back_does_nothing():
    rig = Rig()
    rig.menu()
    assert [c[0] for c in rig.server.calls] == ["menu_state"]
    assert rig.ui.of("notify") == [] and rig.sent == []


def test_refresh_asks_server_and_service():
    rig = Rig()
    rig.ui.selects = [REFRESH]
    rig.menu()
    assert rig.server.refreshed == ["m1"]
    assert rig.sent == [{"op": "refresh_item", "connection_id": "c1", "item_id": "m1"}]
    assert rig.ui.of("notify") == [("notify", str(strings.REFRESH_STARTED))]


def test_refresh_refused_by_server_still_rewrites_locally():
    rig = Rig()
    rig.server.refuse_refresh = True
    rig.ui.selects = [REFRESH]
    rig.menu()
    assert len(rig.sent) == 1
    assert rig.ui.of("notify") == [("notify", str(strings.REFRESH_LOCAL_ONLY))]
    assert rig.ui.of("ok") == []


def test_refresh_with_both_failing_says_the_service_is_down():
    for answer in (ipc.IpcError("down"), {"ok": False, "error": "sync off"}):
        rig = Rig(answer=answer)
        rig.server.refuse_refresh = True
        rig.ui.selects = [REFRESH]
        rig.menu()
        assert rig.ui.of("ok") == [("ok", str(strings.TITLE), str(strings.SERVICE_DOWN))]
        assert rig.ui.of("notify") == []


def test_server_accepted_but_service_down_still_reports_the_refresh():
    rig = Rig(answer=ipc.IpcError("down"))
    rig.ui.selects = [REFRESH]
    rig.menu()
    assert rig.ui.of("notify") == [("notify", str(strings.REFRESH_STARTED))]


def test_a_lost_server_shows_unreachable_and_sends_nothing():
    for where in ("menu_state", "set_favorite", "refresh"):
        rig = Rig()
        rig.server.fail_on[where] = ConnectionLost("gone")
        rig.ui.selects = [FAVORITE if where == "set_favorite" else REFRESH]
        rig.menu()
        assert rig.ui.of("ok") == [("ok", str(strings.TITLE), str(strings.SERVER_UNREACHABLE))]
        assert rig.sent == [] and rig.ui.of("notify") == []


def test_other_http_errors_say_the_server_refused_and_send_nothing():
    for status in (404, 500):
        rig = Rig()
        rig.server.fail_on["refresh"] = http_error(status)
        rig.ui.selects = [REFRESH]
        rig.menu()
        assert rig.ui.of("ok") == [("ok", str(strings.TITLE), str(strings.SERVER_REFUSED))]
        assert rig.sent == [] and rig.ui.of("notify") == []


def test_a_rejected_login_asks_to_sign_in_again():
    for where in ("menu_state", "set_favorite"):
        rig = Rig()
        rig.server.fail_on[where] = AuthRejected("401")
        rig.ui.selects = [FAVORITE]
        rig.menu()
        assert rig.ui.of("ok") == [("ok", str(strings.TITLE), str(strings.RELOGIN))]
        assert rig.sent == []


def test_an_unknown_connection_is_not_ours():
    rig = Rig()
    rig._api_for = None
    rig.actions = ItemActions(rig._lookup, lambda cid: (_ for _ in ()).throw(ItemError("x")),
                              rig.ui, rig._request)
    rig.menu()
    assert rig.ui.of("notify") == [("notify", str(strings.NOT_OURS))]


def test_a_failed_lookup_says_to_try_again():
    for error in (sqlite3.OperationalError("database is locked"), OSError("gone")):
        rig = Rig()
        rig.lookup_error = error
        rig.menu()
        assert rig.ui.of("notify") == [("notify", str(strings.TRY_AGAIN))]
        assert rig.server.calls == [] and rig.sent == []


# the playlists of a title

NEW = 0


def lists(rig, **named):
    """name=(media type, ids) -> playlist ids p_<name>."""
    for name, (media, ids) in named.items():
        rig.server.lists["p_" + name] = (name, media, list(ids))


def labels(rig):
    return rig.ui.of("multiselect")[0][2]


@pytest.mark.parametrize("kind", ["tvshow", "season", "set"])
def test_no_playlist_entry_for_shows_and_seasons(kind):
    """A show or season would go in as today's episodes and never grow."""
    rig = Rig()
    rig.menu(kind)
    assert str(strings.PLAYLIST_ENTRY) not in rig.ui.of("select")[0][2]


def test_only_playlists_of_the_media_type_are_offered_by_name():
    rig = Rig()
    lists(rig, Zeta=("Video", []), songs=("Audio", []), alpha=("Video", ["x"]))
    rig.ui.selects = [PLAYLIST]
    rig.menu()
    assert rig.ui.of("multiselect")[0][1] == str(strings.PLAYLIST_HEADING)
    assert labels(rig) == [str(strings.PLAYLIST_NEW), "alpha", "Zeta"]


def test_adds_to_every_ticked_playlist_and_tells_once():
    rig = Rig()
    lists(rig, a=("Video", []), b=("Video", ["x"]), c=("Video", []))
    rig.ui.selects = [PLAYLIST]
    rig.ui.multiselects = [[1, 3]]
    rig.menu()
    assert rig.server.lists["p_a"][2] == ["m1"] and rig.server.lists["p_c"][2] == ["m1"]
    assert rig.server.lists["p_b"][2] == ["x"]
    assert rig.ui.of("notify") == [("notify", str(strings.PLAYLIST_CHANGED_MANY))]
    assert rig.sent == [{"op": "browse_drop", "connection_id": "c1"}]


def ticked(rig):
    return rig.ui.of("multiselect")[0][3]


def changes(rig):
    return [c for c in rig.server.calls if c[0] in ("add_to_playlist", "remove_from_playlist",
                                                    "create_playlist")]


def test_playlists_that_hold_it_are_ticked_and_left_so_nothing_happens():
    rig = Rig()
    lists(rig, a=("Video", ["m1"]), b=("Video", []))
    rig.ui.selects = [PLAYLIST]
    rig.ui.multiselects = [[1]]
    rig.menu()
    assert labels(rig)[1:] == ["a", "b"] and ticked(rig) == [1]
    assert changes(rig) == [] and rig.ui.of("notify") == [] and rig.sent == []


def test_a_tick_taken_away_removes_it():
    rig = Rig()
    lists(rig, a=("Video", ["x", "m1", "m1"]), b=("Video", ["m1"]))
    rig.ui.selects = [PLAYLIST]
    rig.ui.multiselects = [[2]]
    rig.menu()
    assert rig.server.lists["p_a"][2] == ["x"] and rig.server.lists["p_b"][2] == ["m1"]
    assert rig.ui.of("notify") == [("notify", str(strings.PLAYLIST_REMOVED_ONE))]
    assert rig.sent == [{"op": "browse_drop", "connection_id": "c1"}]
    assert rig.ui.of("refresh") == []       # Kodi's library does not list playlists


def test_no_tick_left_removes_it_everywhere_and_back_nowhere():
    for picks, left in (([], []), (None, ["m1"])):
        rig = Rig()
        lists(rig, a=("Video", ["m1"]), b=("Video", ["m1"]))
        rig.ui.selects = [PLAYLIST]
        rig.ui.multiselects = [picks]
        rig.menu()
        assert rig.server.lists["p_a"][2] == left and rig.server.lists["p_b"][2] == left


def test_adds_and_removes_in_one_go():
    rig = Rig()
    lists(rig, a=("Video", ["m1"]), b=("Video", []))
    rig.ui.selects = [PLAYLIST]
    rig.ui.multiselects = [[2]]
    rig.menu()
    assert rig.server.lists["p_a"][2] == [] and rig.server.lists["p_b"][2] == ["m1"]
    assert rig.ui.of("notify") == [("notify", str(strings.PLAYLIST_CHANGED_MANY))]


def test_a_browse_folder_lists_again_after_a_removal():
    rig = Rig()
    lists(rig, s=("Audio", ["m1"]))
    rig.ui.multiselects = [[]]
    rig.browse("song", strings.PLAYLIST_ENTRY)
    assert rig.server.lists["p_s"][2] == [] and len(rig.ui.of("refresh")) == 1


def test_a_server_lost_halfway_still_drops_the_old_listings():
    rig = Rig()
    lists(rig, a=("Video", []), b=("Video", ["m1"]))
    rig.ui.selects = [PLAYLIST]
    rig.ui.multiselects = [[1]]
    rig.server.fail_on["remove_from_playlist"] = ConnectionLost("down")
    rig.menu()
    assert rig.sent == [{"op": "browse_drop", "connection_id": "c1"}]
    assert texts(rig.ui, "ok") == [(str(strings.TITLE), str(strings.SERVER_UNREACHABLE))]


def test_a_server_lost_while_reading_a_playlist_says_unreachable():
    rig = Rig()
    lists(rig, a=("Video", []))
    rig.ui.selects = [PLAYLIST]
    rig.server.fail_on["playlist_item_ids"] = ConnectionLost("down")
    rig.menu()
    assert rig.ui.of("multiselect") == []
    assert texts(rig.ui, "ok") == [(str(strings.TITLE), str(strings.SERVER_UNREACHABLE))]


def test_a_new_playlist_gets_the_media_type_and_the_title():
    rig = Rig()
    lists(rig, a=("Video", []))
    rig.ui.selects = [PLAYLIST]
    rig.ui.multiselects = [[NEW, 1]]
    rig.ui.inputs = ["  Friday  "]
    rig.menu("musicvideo")
    assert ("create_playlist", "Friday", "Video") in rig.server.calls
    new = next(k for k, v in rig.server.lists.items() if v[0] == "Friday")
    assert rig.server.lists[new][2] == ["m1"] and rig.server.lists["p_a"][2] == ["m1"]
    assert rig.ui.of("notify") == [("notify", str(strings.PLAYLIST_CHANGED_MANY))]


def test_a_new_playlist_without_a_name_adds_nothing():
    rig = Rig()
    rig.ui.selects = [PLAYLIST]
    rig.ui.multiselects = [[NEW]]
    rig.ui.inputs = [""]
    rig.menu()
    assert not [c for c in rig.server.calls if c[0] in ("create_playlist", "add_to_playlist")]
    assert rig.ui.of("notify") == [] and rig.sent == []


def test_back_or_nothing_ticked_adds_nothing():
    for picks in (None, []):
        rig = Rig()
        lists(rig, a=("Video", []))
        rig.ui.selects = [PLAYLIST]
        rig.ui.multiselects = [picks]
        rig.menu()
        assert rig.server.lists["p_a"][2] == [] and rig.ui.of("notify") == []


def test_an_album_goes_in_as_its_songs_without_repeats():
    """Jellyfin would expand the album too, but it would add the songs a playlist already
    holds a second time."""
    rig = Rig()
    rig.server.kids["m1"] = ["s1", "s2", "s3"]
    lists(rig, mix=("Audio", ["s2"]), full=("Audio", ["s3", "s1", "s2"]), vid=("Video", []))
    rig.ui.selects = [PLAYLIST]
    rig.ui.multiselects = [[1, 2]]
    rig.menu("album")
    assert labels(rig) == [str(strings.PLAYLIST_NEW), "full", str(strings.PLAYLIST_PART)]
    assert ticked(rig) == [1]
    assert rig.server.lists["p_mix"][2] == ["s2", "s1", "s3"]
    assert rig.server.lists["p_full"][2] == ["s3", "s1", "s2"]
    assert rig.ui.of("notify") == [("notify", str(strings.PLAYLIST_ADDED_ONE))]


def test_an_empty_album_says_so():
    rig = Rig()
    rig.ui.selects = [PLAYLIST]
    rig.menu("album")
    assert rig.ui.of("multiselect") == []
    assert rig.ui.of("notify") == [("notify", str(strings.PLAYLIST_NOTHING))]


def test_another_users_playlist_is_not_offered():
    rig = Rig()
    lists(rig, mine=("Video", []), theirs=("Video", []))
    rig.server.locked.add("p_theirs")
    rig.ui.selects = [PLAYLIST]
    rig.menu()
    assert labels(rig) == [str(strings.PLAYLIST_NEW), "mine"]


def test_a_refused_add_is_named_and_the_others_still_go_in():
    rig = Rig()
    lists(rig, a=("Video", []), b=("Video", []))
    rig.ui.selects = [PLAYLIST]
    rig.ui.multiselects = [[1, 2]]
    rig.server.fail_on["add_to_playlist"] = http_error(500)
    rig.menu()
    assert rig.server.lists["p_b"][2] == ["m1"]
    assert texts(rig.ui, "ok") == [(str(strings.TITLE), str(strings.PLAYLIST_FAILED))]
    assert rig.sent == [{"op": "browse_drop", "connection_id": "c1"}]


def test_a_lost_server_while_listing_playlists_says_unreachable():
    rig = Rig()
    rig.ui.selects = [PLAYLIST]
    rig.server.fail_on["playlists"] = ConnectionLost("down")
    rig.menu()
    assert texts(rig.ui, "ok") == [(str(strings.TITLE), str(strings.SERVER_UNREACHABLE))]


def test_a_browse_line_goes_into_a_playlist_without_the_mapping():
    rig = Rig()
    lists(rig, s=("Audio", []))
    rig.ui.multiselects = [[1]]
    rig.browse("song", strings.PLAYLIST_ENTRY)
    assert rig.looked == []
    assert rig.server.lists["p_s"][2] == ["m1"]


def test_the_service_down_still_adds():
    rig = Rig(answer=ipc.IpcError("down"))
    lists(rig, a=("Video", []))
    rig.ui.selects = [PLAYLIST]
    rig.ui.multiselects = [[1]]
    rig.menu()
    assert rig.server.lists["p_a"][2] == ["m1"]
    assert rig.ui.of("notify") == [("notify", str(strings.PLAYLIST_ADDED_ONE))]


# delete from the server

DELETE = 2      # after playlist and favourite on a movie, before refresh


def deletable(rig, title="Kdev Alpha", count=0, item="m1"):
    rig.server.targets[item] = (title, True, count)


def test_no_delete_entry_without_the_right_or_with_the_setting_off():
    rig = Rig()
    rig.menu()
    assert str(strings.DELETE_ENTRY) not in rig.ui.of("select")[0][2]
    rig = Rig()
    deletable(rig)
    rig.actions = ItemActions(rig._lookup, rig._api_for, rig.ui, rig._request,
                              offer_delete=lambda: False)
    rig.menu()
    assert str(strings.DELETE_ENTRY) not in rig.ui.of("select")[0][2]
    assert not [c for c in rig.server.calls if c[0] == "delete_target"]


@pytest.mark.parametrize("kind", ["movie", "episode", "season", "tvshow", "musicvideo", "video",
                                  "song", "album"])
def test_the_delete_entry_on_every_kind_the_server_lets_go(kind):
    rig = Rig()
    deletable(rig)
    rig.menu(kind)
    assert rig.ui.of("select")[0][2][-2:] == [str(strings.DELETE_ENTRY), str(strings.REFRESH)]


def test_no_means_nothing_is_deleted():
    rig = Rig()
    deletable(rig)
    rig.ui.selects = [DELETE]
    rig.ui.yesnos = [False]
    rig.menu()
    (_, heading, text, default_yes), = rig.ui.of("yesno")
    assert heading == str(strings.DELETE_HEADING) and text == str(strings.DELETE_ONE)
    assert default_yes is False
    assert rig.server.deleted == [] and rig.sent == []


def test_yes_deletes_and_kodi_lets_go_at_once():
    rig = Rig()
    deletable(rig)
    rig.ui.selects = [DELETE]
    rig.ui.yesnos = [True]
    rig.menu()
    assert rig.server.deleted == ["m1"]
    assert rig.sent == [{"op": "item_deleted", "connection_id": "c1", "item_ids": ["m1"]}]
    assert rig.ui.of("gone") == [("gone",)]
    assert rig.ui.of("notify") == [("notify", str(strings.DELETED))]


@pytest.mark.parametrize("kind, question", [("season", strings.DELETE_EPISODES),
                                            ("tvshow", strings.DELETE_EPISODES),
                                            ("album", strings.DELETE_SONGS)])
def test_a_folder_names_its_count_and_takes_all_below_along(kind, question):
    rig = Rig()
    deletable(rig, count=3)
    rig.server.below["m1"] = ["s1", "e1", "e2", "e3"]
    rig.ui.yesnos = [True]
    rig.browse(kind, strings.DELETE_ENTRY)
    assert rig.ui.of("yesno")[0][2] == str(question)
    assert rig.server.deleted == ["m1"]
    assert rig.sent[0]["item_ids"] == ["m1", "s1", "e1", "e2", "e3"]


def test_a_refusal_says_so_and_kodi_keeps_the_title():
    rig = Rig()
    deletable(rig)
    rig.server.fail_on["delete_item"] = http_error(500)
    rig.ui.yesnos = [True]
    rig.browse("movie", strings.DELETE_ENTRY)
    assert texts(rig.ui, "ok") == [(str(strings.DELETE_HEADING), str(strings.DELETE_FAILED))]
    assert rig.sent == [] and rig.ui.of("gone") == []


def test_a_right_lost_since_the_menu_opened_is_said():
    rig = Rig()
    deletable(rig)
    opened = rig.server.menu_state
    rig.server.menu_state = lambda i: (opened(i), rig.server.targets.clear())[0]
    rig.browse("movie", strings.DELETE_ENTRY)
    assert rig.ui.of("yesno") == [] and rig.server.deleted == []
    assert rig.ui.of("notify") == [("notify", str(strings.SERVER_REFUSED))]


def test_the_service_down_still_deletes_and_refreshes():
    rig = Rig(answer=ipc.IpcError("down"))
    deletable(rig)
    rig.ui.yesnos = [True]
    rig.browse("movie", strings.DELETE_ENTRY)
    assert rig.server.deleted == ["m1"] and rig.ui.of("gone") == [("gone",)]


# the play state of a Browse title: Kodi's own entries never reach the server

DROP = {"op": "browse_drop", "connection_id": "c1"}
WATCHED, UNWATCHED, RESET = strings.MARK_WATCHED, strings.MARK_UNWATCHED, strings.RESET_RESUME


def state(rig, played, minutes=1):
    rig.server.user_datas["m1"] = {"Played": played,
                                   "PlaybackPositionTicks": minutes * 600000000}


@pytest.mark.parametrize("played, minutes, offered", [
    (False, 0, [WATCHED]), (False, 1, [WATCHED, RESET]),
    (True, 0, [UNWATCHED]), (True, 1, [UNWATCHED, RESET])])
def test_the_play_state_entries_follow_the_server(played, minutes, offered):
    rig = Rig()
    state(rig, played, minutes)
    deletable(rig)
    rig.browse()
    assert rig.ui.of("select")[0][1:3] == (str(strings.TITLE), [str(i) for i in offered + [
        strings.PLAYLIST_ENTRY, strings.FAVORITE_ADD, strings.DELETE_ENTRY]])
    assert rig.server.calls == [("menu_state", "m1")] and rig.looked == []     # one call


@pytest.mark.parametrize("kind, offered", [
    ("movie", [UNWATCHED, RESET, strings.PLAYLIST_ENTRY]),
    ("episode", [UNWATCHED, RESET, strings.PLAYLIST_ENTRY]),
    ("musicvideo", [UNWATCHED, RESET, strings.PLAYLIST_ENTRY]),
    ("video", [UNWATCHED, RESET, strings.PLAYLIST_ENTRY]),
    ("song", [strings.PLAYLIST_ENTRY]), ("album", [strings.PLAYLIST_ENTRY]),
    ("season", []), ("tvshow", [])])
def test_what_each_kind_of_a_browse_line_offers(kind, offered):
    rig = Rig()
    state(rig, True)
    deletable(rig)
    rig.browse(kind)
    assert rig.ui.of("select")[0][2] == [str(i) for i in offered + [
        strings.FAVORITE_ADD, strings.DELETE_ENTRY]]


def test_a_library_title_keeps_its_menu():
    """Kodi's own entries work there; the server hears of them through the library."""
    rig = Rig()
    state(rig, True)
    rig.menu()
    assert rig.ui.of("select")[0][2] == [str(i) for i in (
        strings.PLAYLIST_ENTRY, strings.FAVORITE_ADD, strings.REFRESH)]


def test_a_browse_line_without_the_right_or_the_setting_has_no_delete():
    rig = Rig()
    rig.browse()
    assert str(strings.DELETE_ENTRY) not in rig.ui.of("select")[0][2]
    rig = Rig()
    deletable(rig)
    rig.actions = ItemActions(rig._lookup, rig._api_for, rig.ui, rig._request,
                              offer_delete=lambda: False)
    rig.browse()
    assert str(strings.DELETE_ENTRY) not in rig.ui.of("select")[0][2]


# the entry, the title's watched mark before, what goes to the server
STATE_ACTIONS = [(WATCHED, False, True), (UNWATCHED, True, False), (RESET, True, None)]


@pytest.mark.parametrize("entry, before, played", STATE_ACTIONS)
def test_a_play_state_goes_to_the_server_and_the_folder_lists_again(entry, before, played):
    rig = Rig()
    state(rig, before)
    rig.browse(pick=entry)
    assert rig.server.calls[1:] == [("set_user_data", "m1", 0, played)]
    assert rig.sent == [DROP] and rig.ui.calls[1:] == [("refresh",)]


@pytest.mark.parametrize("status", [403, 404])
@pytest.mark.parametrize("entry, before", [(UNWATCHED, True), (RESET, False)])
def test_a_refused_route_falls_back_to_the_played_route(entry, before, status):
    rig = Rig()
    state(rig, before)
    rig.server.fail_on["set_user_data"] = http_error(status)
    rig.browse(pick=entry)
    assert rig.server.calls[-1] == ("unmark_played", "m1")
    assert rig.sent == [DROP] and rig.ui.calls[1:] == [("refresh",)]


@pytest.mark.parametrize("entry, before", [(WATCHED, False), (RESET, True)])
def test_a_refusal_never_costs_the_watched_mark(entry, before):
    """The played route would mark a watched title unwatched."""
    rig = Rig()
    state(rig, before)
    rig.server.fail_on["set_user_data"] = http_error(403)
    rig.browse(pick=entry)
    assert not [c for c in rig.server.calls if c[0] == "unmark_played"]
    assert rig.sent == []
    assert rig.ui.calls[1:] == [("ok", str(strings.TITLE), str(strings.SERVER_REFUSED))]


def test_both_routes_refused_says_so():
    rig = Rig()
    state(rig, True)
    rig.server.fail_on = {"set_user_data": http_error(403), "unmark_played": http_error(403)}
    rig.browse(pick=UNWATCHED)
    assert rig.sent == []
    assert rig.ui.calls[1:] == [("ok", str(strings.TITLE), str(strings.SERVER_REFUSED))]


@pytest.mark.parametrize("error, shown", [
    (ConnectionLost("down"), ("ok", str(strings.TITLE), str(strings.SERVER_UNREACHABLE))),
    (http_error(500), ("notify", str(strings.TRY_AGAIN)))])
def test_a_play_state_the_server_did_not_take_changes_nothing(error, shown):
    rig = Rig()
    state(rig, False)
    rig.server.fail_on["set_user_data"] = error
    rig.browse(pick=RESET)
    assert rig.server.calls[1:] == [("set_user_data", "m1", 0, None)]
    assert rig.sent == [] and rig.ui.calls[1:] == [shown]


def test_a_play_state_without_the_service_still_lists_again():
    rig = Rig(answer=ipc.IpcError("down"))
    rig.browse(pick=WATCHED)
    assert rig.ui.calls[1:] == [("refresh",)]
