import pytest
import sqlite3

from fakes import FakeMediaServer, FakeUi, http_error
from jellybear import strings
from jellybear.adapters.kodi import ipc
from jellybear.app.item_actions import ItemActions
from jellybear.domain.errors import AuthRejected, ConnectionLost, ItemError
from jellybear.domain.model import ItemRef

REF = ItemRef("c1", "m1")
FAVORITE, REFRESH = 0, 1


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
        str(strings.FAVORITE_ADD), str(strings.REFRESH), str(strings.PLAYLIST_ADD)])
    rig = Rig()
    rig.server.user_datas["m1"] = {"IsFavorite": True}
    rig.menu()
    assert rig.ui.of("select")[0][2] == [str(strings.FAVORITE_REMOVE), str(strings.REFRESH),
                                         str(strings.PLAYLIST_ADD)]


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
    assert [c[0] for c in rig.server.calls] == ["user_data"]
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
    for where in ("user_data", "set_favorite", "refresh"):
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
    for where in ("user_data", "set_favorite"):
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


# add to playlist

PLAYLIST = 2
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
    assert str(strings.PLAYLIST_ADD) not in rig.ui.of("select")[0][2]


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
    assert rig.ui.of("notify") == [("notify", str(strings.PLAYLIST_ADDED_MANY))]
    assert rig.sent == [{"op": "browse_drop", "connection_id": "c1"}]


def test_a_playlist_that_holds_it_is_marked_and_skipped():
    rig = Rig()
    lists(rig, a=("Video", ["m1"]), b=("Video", []))
    rig.ui.selects = [PLAYLIST]
    rig.ui.multiselects = [[1]]
    rig.menu()
    assert labels(rig)[1] == str(strings.PLAYLIST_ALREADY)
    assert not [c for c in rig.server.calls if c[0] == "add_to_playlist"]
    assert rig.ui.of("notify") == [("notify", str(strings.PLAYLIST_HAD_IT))]
    assert rig.sent == []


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
    assert rig.ui.of("notify") == [("notify", str(strings.PLAYLIST_ADDED_MANY))]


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
    assert labels(rig) == [str(strings.PLAYLIST_NEW), str(strings.PLAYLIST_ALREADY), "mix"]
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


def test_a_browse_line_goes_straight_to_the_playlists_without_the_mapping():
    rig = Rig()
    lists(rig, s=("Audio", []))
    rig.ui.multiselects = [[1]]
    rig.actions.add_to_playlist(REF, "song")
    assert rig.looked == [] and rig.ui.of("select") == []
    assert rig.server.lists["p_s"][2] == ["m1"]


def test_the_service_down_still_adds():
    rig = Rig(answer=ipc.IpcError("down"))
    lists(rig, a=("Video", []))
    rig.ui.selects = [PLAYLIST]
    rig.ui.multiselects = [[1]]
    rig.menu()
    assert rig.server.lists["p_a"][2] == ["m1"]
    assert rig.ui.of("notify") == [("notify", str(strings.PLAYLIST_ADDED_ONE))]
