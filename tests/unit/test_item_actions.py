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

    def menu(self):
        self.actions.menu("movie", 7)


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
    assert rig.ui.of("select")[0][1:3] == (str(strings.TITLE), [str(strings.FAVORITE_ADD),
                                                                 str(strings.REFRESH)])
    rig = Rig()
    rig.server.user_datas["m1"] = {"IsFavorite": True}
    rig.menu()
    assert rig.ui.of("select")[0][2] == [str(strings.FAVORITE_REMOVE), str(strings.REFRESH)]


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
