import contextlib

import pytest
import xbmc
import xbmcgui
import xbmcplugin

from jellybear.adapters.kodi import ipc, router
from jellybear.app.playback_service import Resolved


@pytest.fixture(autouse=True)
def english_browse_texts(monkeypatch):
    """The browse labels as strings.po (en_gb) has them; other ids answer their number."""
    import po
    import xbmcaddon
    lookup = po.lookup("en_gb")
    monkeypatch.setattr(xbmcaddon.Addon, "getLocalizedString",
                        lambda self, sid: lookup(sid) if 32240 <= sid <= 32246 else str(sid))

BASE = "plugin://plugin.video.jellybear/play/"


@pytest.mark.parametrize("url", [
    BASE + "../x", BASE + "c1/it'em", BASE + 'c1/"x"', BASE + "c1/Amélie", BASE + "c1/😀",
    BASE + "c1", BASE + "c1/i/extra", BASE + "c1/", "plugin://other/play/c1/i", "", BASE + "c1/i?x=1"])
def test_router_parses_ids_only(url):
    assert router.parse(url) is None


def test_router_parses_valid():
    assert router.parse(BASE + "c1-a/0abc-9Z") == ("c1-a", "0abc-9Z")


@pytest.mark.parametrize("url", [
    BASE + "c1/movie/i1", BASE + "c1/episode/i1", BASE + "c1/musicvideo/i1", BASE + "c1/i1"])
def test_router_parses_the_kind_and_the_old_form(url):
    assert router.parse(url) == ("c1", "i1")


def test_router_reads_a_kind_named_id_in_the_old_form_as_the_id():
    assert router.parse(BASE + "c1/movie") == ("c1", "movie")


@pytest.mark.parametrize("url", [
    BASE + "c1/song/i1", BASE + "c1/other/i1", BASE + "c1/Movie/i1", BASE + "c1/movie/i1/x",
    BASE + "c1/movie/movie/i1", BASE + "c1/movie/", BASE + "c1/movie/i1/",
    "plugin://plugin.video.jellybear/c1/movie/i1"])
def test_router_refuses_other_kinds_and_extra_segments(url):
    assert router.parse(url) is None


class Svc:
    def resolve(self, cid, iid):
        return Resolved("http://x/v", ["http://x/s.srt"], "ps", "DirectStream", "ms")


def run(url, request, fallback=None):
    router.run([url, "7", ""], 7, request=request, fallback=fallback)
    return xbmcplugin.RESOLVED


def test_run_resolves_via_ipc():
    seen = []

    def req(msg):
        seen.append(msg)
        return {"ok": True, "resolved": Resolved("http://x/v", [], "ps", "Transcode", "ms").to_json()}

    (h, ok, li), = run(BASE + "c1/i1", req)
    assert (h, ok, li.path) == (7, True, "http://x/v")
    assert seen == [{"op": "resolve", "connection_id": "c1", "item_id": "i1"}]
    assert Resolved.from_json(li.getProperty("jellybear.session")).play_session_id == "ps"
    # the player knows the item also when Kodi reports the resolved URL as playing file
    assert li.getProperty("jellybear.path") == BASE + "c1/i1"


def test_plugin_falls_back_without_service():
    def req(msg):
        raise ipc.IpcError("no port")

    (h, ok, li), = run(BASE + "c1/i1", req, fallback=lambda: Svc())
    assert ok and li.path == "http://x/v"
    assert li.subtitles == ["http://x/s.srt"]


def test_invalid_url_fails_without_exception():
    def req(msg):
        raise AssertionError("no ipc for bad url")

    (h, ok, li), = run(BASE + "../x", req)
    assert ok is False


def test_fallback_failure_resolves_false():
    class Boom:
        def resolve(self, c, i):
            raise RuntimeError("nope")

    def req(msg):
        raise ipc.IpcError("x")

    (_, ok, _), = run(BASE + "c1/i1", req, fallback=lambda: Boom())
    assert ok is False


ROOT = "plugin://plugin.video.jellybear/"


class Setup:
    """ConnectionService as the router sees it."""

    def __init__(self, has=False, result="conn", changed=True):
        self.has = has
        self.result = result
        self.changed = changed
        self.setups = 0
        self.manages = 0

    def has_connection(self):
        return self.has

    def setup(self):
        self.setups += 1
        return self.result

    def manage(self):
        self.manages += 1
        return self.changed


def recorder(answer=None, error=None):
    sent = []

    def req(msg):
        sent.append(msg)
        if error:
            raise error
        return answer or {"ok": True}
    return sent, req


class Move:
    """The plugin's read-only MoveService."""

    def __init__(self, pending=False, offer=False):
        self.is_pending = pending
        self.offer = offer
        self.offered = 0

    def pending(self):
        return self.is_pending

    def should_offer(self):
        return self.offer

    def mark_offered(self):
        self.offered += 1
        self.offer = False


def moves(move):
    return lambda: contextlib.nullcontext(move)


@pytest.fixture(autouse=True)
def move_enabled(monkeypatch):
    """The removal is dormant by default; these tests keep covering its code."""
    from jellybear.app import jellyfin_kodi_move
    monkeypatch.setattr(jellyfin_kodi_move, "MOVE_ENABLED", True)


def dormant(monkeypatch):
    from jellybear.app import jellyfin_kodi_move
    monkeypatch.setattr(jellyfin_kodi_move, "MOVE_ENABLED", False)


def act(query, setup=None, request=None, ui=None, url=ROOT, handle=3, failures=None,
        move=None):
    router.run([url, str(handle), query], handle, request=request or recorder()[1],
               connections=lambda: setup or Setup(), ui=ui,
               failures=failures or (lambda: []), move=moves(move or Move()))


def failed(n, tries=2, library_id="lib"):
    from jellybear.domain.model import FailedItem, ItemRef
    return [FailedItem(ItemRef("c1", "i%d" % i), "Name %d" % i, library_id, "bad", tries)
            for i in range(1, n + 1)]


def test_root_without_connection_starts_setup():
    svc, (sent, req) = Setup(has=False), recorder()
    act("", setup=svc, request=req)
    assert svc.setups == 1
    assert sent == [{"op": "connections_changed"}]

    svc, (sent, req) = Setup(has=True), recorder()
    act("", setup=svc, request=req)
    assert svc.setups == 0 and sent == []
    # with a connection the root shows only the setup entry
    entries = [(h, url, li.label, folder) for h, url, li, folder in xbmcplugin.ITEMS]
    assert entries[-1] == (3, ROOT + "?action=setup", "32002", False)
    assert xbmcplugin.ENDED[-1] == (3, True)
    assert xbmcplugin.RESOLVED == []


def test_root_stays_uncached_while_no_connection_is_stored():
    # cancelled: Kodi must run the root (and its setup) again on the next open
    act("", setup=Setup(has=False, result=None))
    assert xbmcplugin.END_CACHE[-1] is False

    class Stored(Setup):
        def setup(self):
            self.has = True
            return super().setup()
    act("", setup=Stored(has=False))
    assert xbmcplugin.END_CACHE[-1] is True

    act("", setup=Setup(has=True))
    assert xbmcplugin.END_CACHE[-1] is True


def test_setup_action_opens_manage_and_tells_the_service():
    svc, (sent, req) = Setup(), recorder()
    act("?action=setup", setup=svc, request=req, handle=-1)
    assert svc.manages == 1 and svc.setups == 0
    assert sent == [{"op": "connections_changed"}]
    assert xbmcplugin.RESOLVED == [] and xbmcplugin.ENDED == []

    svc, (sent, req) = Setup(changed=False), recorder()
    act("?action=setup", setup=svc, request=req, handle=-1)
    assert svc.manages == 1
    assert sent == []


def test_setup_action_ignores_a_service_that_is_not_running():
    svc = Setup()
    _, req = recorder(error=ipc.IpcError("service not running"))
    act("?action=setup", setup=svc, request=req)
    assert svc.manages == 1
    assert xbmcplugin.RESOLVED == []


def test_root_setup_cancelled_tells_nobody():
    sent, req = recorder()
    act("", setup=Setup(result=None), request=req)
    assert sent == []


def test_rebuild_asks_first_then_sends():
    from fakes import FakeUi
    ui = FakeUi()
    ui.yesnos = [True]
    sent, req = recorder()
    act("?action=rebuild", request=req, ui=ui)
    assert ui.of("yesno")[0][1] == "32150"
    assert sent == [{"op": "rebuild"}]
    assert ui.of("ok") == []

    ui = FakeUi()
    ui.yesnos = [False]
    sent, req = recorder()
    act("?action=rebuild", request=req, ui=ui)
    assert sent == []


def test_rebuild_without_service_says_so():
    from fakes import FakeUi
    ui = FakeUi()
    ui.yesnos = [True]
    _, req = recorder(error=ipc.IpcError("service not running"))
    act("?action=rebuild", request=req, ui=ui)
    assert ui.of("ok") == [("ok", "32150", "32152")]


def test_unknown_action_fails_without_exception():
    act("?action=nope")
    (_, ok, _), = xbmcplugin.RESOLVED
    assert ok is False


def test_setup_failure_never_reaches_kodi():
    class Boom(Setup):
        def manage(self):
            raise RuntimeError("token=secret")
    act("?action=setup", setup=Boom())
    import xbmc
    assert xbmcplugin.RESOLVED == []
    assert any("action failed" in msg and "Traceback" in msg and "RuntimeError" in msg
               for msg, _ in xbmc.LOGGED)


def test_root_failure_ends_the_listing():
    class Boom(Setup):
        def has_connection(self):
            raise RuntimeError("db locked")
    act("", setup=Boom())
    assert xbmcplugin.ENDED == [(3, False)]


def test_rebuild_refused_by_the_service_says_so():
    from fakes import FakeUi
    ui = FakeUi()
    ui.yesnos = [True]
    sent, req = recorder(answer={"ok": False, "error": "unknown op"})
    act("?action=rebuild", request=req, ui=ui)
    assert sent == [{"op": "rebuild"}]
    assert ui.of("ok") == [("ok", "32150", "32152")]


@pytest.mark.parametrize("error, label", [("newer", "32201"), ("damaged", "32202")])
def test_root_names_an_unusable_jellybear_db_in_its_error_line(error, label):
    from jellybear.ports.mapping_store import MappingDamaged, MappingTooNew
    problem = {"newer": MappingTooNew, "damaged": MappingDamaged}[error]

    def connections():
        raise problem("jellybear.db")
    sent, req = recorder()
    router.run([ROOT, "3", ""], 3, request=req, connections=connections,
               failures=lambda: failed(3))
    entries = [(url, li.label, folder) for _, url, li, folder in xbmcplugin.ITEMS]
    assert entries == [(ROOT + "?action=unusable", label, False)]
    assert xbmcplugin.ENDED == [(3, True)]
    assert sent == []


def test_the_unusable_line_does_nothing_when_chosen():
    sent, req = recorder()
    act("?action=unusable", request=req)
    assert sent == [] and xbmcplugin.RESOLVED == [] and xbmcplugin.ITEMS == []


def test_root_shows_the_error_line_first_when_items_keep_failing():
    act("", setup=Setup(has=True), failures=lambda: failed(3))
    entries = [(url, li.label, folder) for _, url, li, folder in xbmcplugin.ITEMS]
    assert entries == [(ROOT + "?action=retry", "32180", False),
                       (ROOT + "?action=setup", "32002", False)]


def test_root_without_failures_has_no_error_line():
    act("", setup=Setup(has=True), failures=lambda: [])
    assert [li.label for _, _, li, _ in xbmcplugin.ITEMS] == ["32002"]


def test_the_default_reads_only_items_that_failed_twice(kodi_profile):
    from jellybear import composition
    from jellybear.adapters.mapping.store import SqliteMappingStore
    from jellybear.domain.model import ItemRef
    store = SqliteMappingStore(composition.paths().db)
    for item_id, tries in (("a", 1), ("b", 2), ("c", 3)):
        for _ in range(tries):
            store.fail(ItemRef("c1", item_id), "bad", name=item_id.upper(), library_id="l")
    store.fail(ItemRef("c1", "old"), "bad")
    store.fail(ItemRef("c1", "old"), "bad")             # a v0.1 row: no name, no library
    store.close()
    assert [(f.ref.item_id, f.name) for f in composition.read_failures()] == \
        [("b", "B"), ("c", "C"), ("old", "")]


def test_a_failing_read_leaves_the_root_without_the_line():
    def boom():
        raise RuntimeError("db locked")
    act("", setup=Setup(has=True), failures=boom)
    assert [li.label for _, _, li, _ in xbmcplugin.ITEMS] == ["32002"]
    assert xbmcplugin.ENDED[-1] == (3, True)


def test_retry_action_lists_names_and_tells_the_service(monkeypatch):
    from fakes import FakeUi
    from jellybear import strings
    templates = {strings.FAILED_TEXT: "{names}[CR][CR]Jetzt erneut versuchen?",
                 strings.FAILED_MORE: "\u2026 und {count} weitere"}
    monkeypatch.setattr(strings, "get", lambda sid: templates.get(sid, str(sid)))
    ui = FakeUi()
    ui.yesnos = [True]
    sent, req = recorder()
    act("?action=retry", request=req, ui=ui, failures=lambda: failed(12))
    (_, heading, text, _), = ui.of("yesno")
    assert heading == "32181"
    names, _, question = text.split("[CR]")
    assert names.split("\n") == ["Name %d" % i for i in range(1, 11)] + ["\u2026 und 2 weitere"]
    assert question == "Jetzt erneut versuchen?"
    assert sent == [{"op": "retry_failed"}]
    assert ui.of("ok") == []
    assert xbmc.BUILTINS == ["Container.Refresh"]       # the error line shows the new state

    ui = FakeUi()
    act("?action=retry", ui=ui, failures=lambda: failed(10))     # exactly ten: no "more" line
    assert "weitere" not in ui.of("yesno")[0][2]


def test_retry_action_no_sends_nothing_and_a_down_service_says_so():
    from fakes import FakeUi
    ui = FakeUi()
    ui.yesnos = [False]
    sent, req = recorder()
    act("?action=retry", request=req, ui=ui, failures=lambda: failed(2))
    assert sent == []
    assert xbmc.BUILTINS == []

    ui = FakeUi()
    ui.yesnos = [True]
    _, req = recorder(error=ipc.IpcError("service not running"))
    act("?action=retry", request=req, ui=ui, failures=lambda: failed(2))
    assert ui.of("ok") == [("ok", "32181", "32152")]
    assert xbmc.BUILTINS == []


def test_retry_action_without_failures_does_nothing():
    from fakes import FakeUi
    ui = FakeUi()
    sent, req = recorder()
    act("?action=retry", request=req, ui=ui, failures=lambda: [])
    assert ui.calls == [] and sent == []


def test_a_v01_failure_without_a_name_is_listed_by_its_id(monkeypatch):
    from fakes import FakeUi
    from jellybear import strings
    monkeypatch.setattr(strings, "get", lambda sid: "{names}" if sid == strings.FAILED_TEXT
                        else str(sid))
    from jellybear.domain.model import FailedItem, ItemRef
    ui = FakeUi()
    old = [FailedItem(ItemRef("c1", "abc123"), "", "", "bad", 2)]
    act("?action=retry", ui=ui, failures=lambda: old)
    assert "abc123" in ui.of("yesno")[0][2]


def test_the_plugin_read_waits_only_briefly(monkeypatch, kodi_profile):
    from jellybear import composition
    seen = {}

    class Store:
        def __init__(self, path, timeout=30):
            seen["timeout"] = timeout

        def failed_items(self, **kw):
            return []

        def close(self):
            pass

    monkeypatch.setattr("jellybear.adapters.mapping.store.SqliteMappingStore", Store)
    composition.read_failures()
    assert seen["timeout"] <= 2


# ---- browse routes and root entries ----

from types import SimpleNamespace

from jellybear.domain.browse import BrowseEntry, Listing, listing_to_json, playlists_entry, view_entry
from jellybear.domain.model import Library

BR = ROOT + "browse/"


def conn(cid, name):
    return SimpleNamespace(id=cid, server_name=name, user_name="", name="")


class Conns(Setup):
    def __init__(self, conns, **kw):
        super().__init__(has=True, **kw)
        self._conns = conns

    def connections(self):
        return self._conns


def entry(cid, iid, folder=False, media="movie", kind=None):
    return BrowseEntry(cid, iid, kind or ("Folder" if folder else "Movie"), iid, folder,
                       "" if folder else media, {}, (0.0, 0.0), {}, (), {})


def views_of(cid, *names, playlists=0):
    out = [view_entry(Library(n, n, "movies"), cid) for n in names]
    if playlists:
        out.append(playlists_entry(cid, playlists))
    return Listing("files", tuple(out))


class Browse:
    """Both the IPC answers and the in-process fallback."""

    def __init__(self, listings=None, answer=None):
        self.listings = listings or {}
        self.answer = answer          # fixed answer overrides the listing
        self.sent = []
        self.fallback_calls = []

    def request(self, msg, timeout=5.0, max_answer=None):
        self.sent.append((msg, timeout, max_answer))
        if isinstance(self.answer, Exception):
            raise self.answer
        if self.answer is not None:
            return self.answer
        got = self.listings[(msg["connection_id"], msg["path"])]
        if isinstance(got, Exception):
            raise got
        return {"ok": True, "listing": listing_to_json(got)}

    def listing(self, cid, path):
        self.fallback_calls.append((cid, path))
        return self.listings[(cid, path)]


def browse_run(url, browse, choices=None, conns=None, query="", ui=None, handle=3, failures=None,
               move=None, used=None):
    from fakes import FakeUi
    ui = ui or FakeUi()
    conns = conns or Conns([conn("c1", "Home")])

    def no_service():
        raise AssertionError("a browse page reads names read-only")
    router.run([url, str(handle), query], handle, request=browse.request,
               connections=(lambda: conns) if url == ROOT else no_service, ui=ui,
               failures=failures or (lambda: []), browse=lambda: browse,
               browse_choices=lambda: {"c1": {"v1"}} if choices is None else choices,
               browse_connections=conns.connections, move=moves(move or Move()),
               used_libraries=lambda: ({"c1": {"v1"}} if choices is None else choices)
               if used is None else used)
    return ui


def shown():
    return [(url, li.label, folder) for _, url, li, folder in xbmcplugin.ITEMS]


def test_root_lists_browse_libraries_playlists_then_setup():
    b = Browse({("c1", "views"): views_of("c1", "v1", "v2", playlists=2)})
    browse_run(ROOT, b, choices={"c1": {"v1"}}, failures=lambda: failed(2))
    assert shown() == [
        (ROOT + "?action=retry", "32180", False),
        (BR + "c1/v1", "v1", True),
        (ROOT + "playlists/c1", "Playlists", True),
        (ROOT + "?action=setup", "32002", False)]
    assert b.sent[0][0] == {"op": "browse", "connection_id": "c1", "path": "views"}


def test_root_orders_error_move_libraries_playlists_setup():
    b = Browse({("c1", "views"): views_of("c1", "v1", "v2", playlists=2)})
    browse_run(ROOT, b, choices={"c1": {"v1"}}, failures=lambda: failed(2),
               move=Move(pending=True))
    assert shown() == [
        (ROOT + "?action=retry", "32180", False),
        (ROOT + "?action=move", "32280", False),
        (BR + "c1/v1", "v1", True),
        (ROOT + "playlists/c1", "Playlists", True),
        (ROOT + "?action=setup", "32002", False)]


def test_root_labels_with_the_connection_when_there_are_two():
    b = Browse({("c1", "views"): views_of("c1", "v1", playlists=1),
                ("c2", "views"): views_of("c2", "w1", playlists=1)})
    browse_run(ROOT, b, choices={"c1": {"v1"}, "c2": {"w1"}},
               conns=Conns([conn("c1", "Home"), conn("c2", "Work")]))
    assert [l for _, l, _ in shown()] == [
        "v1 (Home)", "w1 (Work)", "Playlists (Home)", "Playlists (Work)", "32002"]


def test_root_survives_one_failing_connection():
    b = Browse({("c1", "views"): RuntimeError("boom"), ("c2", "views"): views_of("c2", "w1")})
    browse_run(ROOT, b, choices={"c1": {"v1"}, "c2": {"w1"}},
               conns=Conns([conn("c1", "Home"), conn("c2", "Work")]))
    assert [l for _, l, _ in shown()] == ["w1 (Work)", "32002"]
    assert xbmcplugin.ENDED[-1] == (3, True)


def test_root_shows_a_named_connection_by_its_name():
    named = conn("c1", "Home")
    named.name = "Büro"
    b = Browse({("c1", "views"): views_of("c1", "v1"), ("c2", "views"): views_of("c2", "w1")})
    browse_run(ROOT, b, choices={"c1": {"v1"}, "c2": {"w1"}},
               conns=Conns([named, conn("c2", "Work")]))
    assert [l for _, l, _ in shown()] == ["v1 (Büro)", "w1 (Work)", "32002"]


def test_root_names_only_the_first_unreachable_connection():
    off = {"ok": False, "error": "unreachable"}
    b = Browse(answer=off)
    ui = browse_run(ROOT, b, choices={"c1": {"v1"}, "c2": {"w1"}},
                    conns=Conns([conn("c1", "Home"), conn("c2", "Work")]))
    assert ui.of("notify") == [("notify", "Home: server not reachable")]
    assert [l for _, l, _ in shown()] == ["32002"]


def test_root_asks_its_connections_at_the_same_time():
    import threading
    c2_asked = threading.Event()
    overlap = []

    class Slow(Browse):
        def request(self, msg, timeout=5.0, max_answer=None):
            if msg["connection_id"] == "c1":
                overlap.append(c2_asked.wait(5))   # c1 still waits while c2 is asked
            else:
                c2_asked.set()
            return super().request(msg, timeout, max_answer)
    b = Slow({("c1", "views"): views_of("c1", "v1", playlists=1),
              ("c2", "views"): views_of("c2", "w1", playlists=1)})
    browse_run(ROOT, b, choices={"c1": {"v1"}, "c2": {"w1"}},
               conns=Conns([conn("c1", "Home"), conn("c2", "Work")]))
    assert overlap == [True]
    assert [l for _, l, _ in shown()] == [            # B4 order whatever answered first
        "v1 (Home)", "w1 (Work)", "Playlists (Home)", "Playlists (Work)", "32002"]


def test_root_notice_names_the_first_unreachable_in_order():
    import threading
    c1_may_answer = threading.Event()

    class Late(Browse):
        def request(self, msg, timeout=5.0, max_answer=None):
            if msg["connection_id"] == "c1":
                c1_may_answer.wait(5)               # c2's answer comes first
            else:
                c1_may_answer.set()
            return {"ok": False, "error": "unreachable"}
    ui = browse_run(ROOT, Late(), choices={"c1": {"v1"}, "c2": {"w1"}},
                    conns=Conns([conn("c1", "Home"), conn("c2", "Work")]))
    assert ui.of("notify") == [("notify", "Home: server not reachable")]


def test_the_fallback_is_built_once_when_connections_ask_at_once():
    import threading
    import time
    from fakes import FakeUi
    b = Browse({("c1", "views"): views_of("c1", "v1"), ("c2", "views"): views_of("c2", "w1")},
               answer=ipc.IpcServiceDown("no port"))
    built = []

    def make():
        built.append(threading.current_thread().name)
        time.sleep(0.2)                         # a slow build: the other thread arrives meanwhile
        return b
    router.run([ROOT, "3", ""], 3, request=b.request,
               connections=lambda: Conns([conn("c1", "Home"), conn("c2", "Work")]), ui=FakeUi(),
               failures=lambda: [], browse=make,
               browse_choices=lambda: {"c1": {"v1"}, "c2": {"w1"}})
    assert len(built) == 1 and len(b.fallback_calls) == 2
    assert [l for _, l, _ in shown()] == ["v1 (Home)", "w1 (Work)", "32002"]


def test_root_skips_one_bad_library_entry(monkeypatch):
    from jellybear.adapters.kodi import browse_view
    real = browse_view.list_item

    def item(e, *rest):
        if e.item_id == "v1":
            raise TypeError("odd")
        return real(e, *rest)
    monkeypatch.setattr(browse_view, "list_item", item)
    b = Browse({("c1", "views"): views_of("c1", "v1", "v2", playlists=1)})
    browse_run(ROOT, b, choices={"c1": {"v1", "v2"}})
    assert [l for _, l, _ in shown()] == ["v2", "Playlists", "32002"]
    assert xbmcplugin.ENDED[-1] == (3, True)


def test_root_without_browse_choices_keeps_the_rest():
    def boom():
        raise RuntimeError("db")
    from fakes import FakeUi
    b = Browse()
    router.run([ROOT, "3", ""], 3, request=b.request, connections=lambda: Conns([conn("c1", "Home")]),
               ui=FakeUi(), failures=lambda: failed(1), browse=lambda: b, browse_choices=boom)
    assert [l for _, l, _ in shown()] == ["32180", "32002"]
    assert b.sent == []


def test_root_keeps_the_unusable_line_alone():
    from jellybear.ports.mapping_store import MappingDamaged
    b = Browse()

    def connections():
        raise MappingDamaged("jellybear.db")
    router.run([ROOT, "3", ""], 3, request=b.request, connections=connections,
               failures=lambda: [], browse=lambda: b, browse_choices=lambda: {})
    assert [u for u, _, _ in shown()] == [ROOT + "?action=unusable"]
    assert b.sent == []


def test_the_unusable_line_does_nothing():
    b = Browse()
    browse_run(ROOT, b, query="?action=unusable", handle=-1)
    assert xbmcplugin.ITEMS == [] and xbmc.BUILTINS == []


def test_browse_route_lists_children():
    b = Browse({("c1", "children/p"): Listing("movies", (entry("c1", "m1"), entry("c1", "f", True)))})
    browse_run(BR + "c1/p", b)
    assert shown() == [(ROOT + "play/c1/m1", "m1", False), (BR + "c1/f", "f", True)]
    assert b.sent[0] == ({"op": "browse", "connection_id": "c1", "path": "children/p"},
                         30, ipc.MAX_BROWSE_ANSWER)
    assert xbmcplugin.ENDED[-1] == (3, True)


def test_a_more_page_of_0_3_2_opens_the_whole_folder():
    """A ?start= kept from a 0.3.2 "More" row (favourite, history) lists the whole folder."""
    whole = Listing("movies", tuple(entry("c1", "m%d" % i) for i in range(250)))
    b = Browse({("c1", "children/p"): whole})
    for url, query in ((BR + "c1/p", "?start=200"), (BR + "c1/p?start=200", ""),
                       (BR + "c1/p", "?start=x")):
        xbmcplugin.ITEMS.clear()
        browse_run(url, b, query=query)
        assert b.sent[-1][0] == {"op": "browse", "connection_id": "c1", "path": "children/p"}
        assert len(shown()) == 250 and "start=" not in shown()[-1][0]


def _tagged(iid, playcount=0, genres=(), media="movie"):
    return BrowseEntry("c1", iid, "Movie", iid, False, media,
                       {"playcount": playcount, "genres": list(genres)}, (0.0, 0.0), {}, (), {})


def _filter_folder():
    return Listing("movies", (_tagged("a", 0, ["Drama"]), _tagged("b", 2, ["Drama", "Crime"]),
                              _tagged("c", 0, ["Comedy"])), "Kdev Movies")


def test_a_filtered_folder_shows_what_matches_and_advertises_the_whole():
    b = Browse({("c1", "children/p"): _filter_folder()})
    browse_run(BR + "c1/p", b, query="?watched=unwatched&genre=Drama&genre=Comedy&bogus=1")
    assert [l for _, l, _ in shown()] == ["a", "c"]
    assert b.sent[0][0]["path"] == "children/p"          # the whole folder, filtered here
    assert xbmcplugin.PROPERTIES["filter.genre"] == "Comedy|Crime|Drama"
    assert xbmcplugin.PROPERTIES["filter.active"] == "watched=unwatched&genre=Drama&genre=Comedy"
    assert xbmcplugin.PROPERTIES["filter.base"] == BR + "c1/p"
    assert xbmcplugin.CATEGORY == [(3, "Kdev Movies")]


def test_an_unfiltered_folder_advertises_an_empty_filter():
    b = Browse({("c1", "children/p"): _filter_folder()})
    browse_run(BR + "c1/p", b)
    assert len(shown()) == 3 and xbmcplugin.PROPERTIES["filter.active"] == ""
    assert xbmcplugin.PROPERTIES["filter.groups"] == "watched,genre,res,hdr,audio,channels,studio"


def test_a_plain_folder_has_no_filter():
    b = Browse({("c1", "children/p"): Listing("files", (entry("c1", "f", True),))})
    browse_run(BR + "c1/p", b, query="?watched=watched")
    assert [l for _, l, _ in shown()] == ["f"] and xbmcplugin.PROPERTIES == {}


def test_a_playlist_has_no_filter():
    b = Browse({("c1", "playlist/pl"): _filter_folder()})
    browse_run(ROOT + "playlist/c1/pl", b)
    assert xbmcplugin.PROPERTIES == {}


def _filter_action(query, b, dialog):
    from fakes import FakeUi
    router._filter(query, b.request, FakeUi(), Conns([conn("c1", "Home")]).connections,
                   lambda: b, lambda: {"c1": {"v1"}}, strings_text, dialog=dialog)


def strings_text(key, values):
    return key


class Dialog:
    def __init__(self, selects, multis=()):
        self.selects, self.multis = list(selects), list(multis)
        self.seen = []

    def select(self, heading, lines, preselect=-1):
        self.seen.append(("select", list(lines), preselect))
        return self.selects.pop(0)

    def multiselect(self, heading, options, preselect=None):
        self.seen.append(("multi", list(options), list(preselect or [])))
        return self.multis.pop(0)


def test_the_filter_action_opens_the_filtered_folder():
    import urllib.parse
    b = Browse({("c1", "children/p"): _filter_folder()})
    query = "?" + urllib.parse.urlencode({"action": "filter", "folder": BR + "c1/p",
                                          "query": "genre=Drama"})
    d = Dialog([1, 0], [[0]])                     # watched group: Unwatched; then show
    _filter_action(query, b, d)
    assert d.seen[1][0] == "multi" and d.seen[1][2] == []
    assert xbmc.BUILTINS[-1] == "Container.Update(%sc1/p?watched=unwatched&genre=Drama)" % BR


def test_the_filter_action_clears_and_backs_out():
    import urllib.parse
    b = Browse({("c1", "children/p"): _filter_folder()})
    query = "?" + urllib.parse.urlencode({"action": "filter", "folder": BR + "c1/p",
                                          "query": "genre=Drama"})
    _filter_action(query, b, Dialog([-1]))
    assert not xbmc.BUILTINS
    _filter_action(query, b, Dialog([8]))          # show, 7 groups, clear
    assert xbmc.BUILTINS == ["Container.Update(%sc1/p)" % BR]


def test_the_filter_action_runs_through_the_router():
    import urllib.parse
    b = Browse({("c1", "children/p"): _filter_folder()})
    xbmcgui.ANSWERS["select"] = [0]
    query = "?" + urllib.parse.urlencode({"action": "filter", "folder": BR + "c1/p",
                                          "query": "watched=watched"})
    router.run([ROOT, "-1", query], -1, request=b.request, browse=lambda: b,
               browse_choices=lambda: {"c1": {"v1"}},
               browse_connections=Conns([conn("c1", "Home")]).connections)
    assert xbmc.BUILTINS[-1] == "Container.Update(%sc1/p?watched=watched)" % BR


def test_the_filter_action_ignores_a_foreign_folder():
    b = Browse({})
    _filter_action("?action=filter&folder=plugin%3A%2F%2Fother%2Fbrowse%2Fc1%2Fp", b,
                   Dialog([]))
    assert not b.sent and not xbmc.BUILTINS


def test_browse_falls_back_without_service():
    b = Browse({("c1", "children/p"): Listing("movies", (entry("c1", "m1"),))},
               answer=ipc.IpcServiceDown("no port"))
    browse_run(BR + "c1/p", b)
    assert b.fallback_calls == [("c1", "children/p")]
    assert [l for _, l, _ in shown()] == ["m1"]


def test_browse_falls_back_when_nothing_listens():
    b = Browse({("c1", "children/p"): Listing("movies", (entry("c1", "m1"),))},
               answer=ipc.IpcServiceDown("refused"))
    browse_run(BR + "c1/p", b)
    assert b.fallback_calls == [("c1", "children/p")]


def test_a_slow_service_is_unreachable_without_a_second_fetch():
    b = Browse({("c1", "children/p"): Listing("movies", (entry("c1", "m1"),))},
               answer=ipc.IpcTimeout("slow"))
    ui = browse_run(BR + "c1/p", b)
    assert b.fallback_calls == []
    assert ui.of("notify") == [("notify", "Home: server not reachable")]
    assert shown() == [] and xbmcplugin.ENDED == [(3, True)]


def test_a_broken_answer_shows_empty_without_a_second_fetch():
    b = Browse({("c1", "children/p"): Listing("movies", (entry("c1", "m1"),))},
               answer=ipc.IpcError("bad answer"))
    ui = browse_run(BR + "c1/p", b)
    assert b.fallback_calls == [] and ui.of("notify") == []
    assert shown() == [] and xbmcplugin.ENDED == [(3, True)]


def test_a_slow_service_in_the_root_is_one_notice():
    b = Browse(answer=ipc.IpcTimeout("slow"))
    ui = browse_run(ROOT, b, choices={"c1": {"v1"}, "c2": {"w1"}},
                    conns=Conns([conn("c1", "Home"), conn("c2", "Work")]))
    assert b.fallback_calls == []
    assert ui.of("notify") == [("notify", "Home: server not reachable")]


def test_a_connection_the_service_does_not_know_yet_lists_in_process():
    """I3: right after setup, or before the service added its connections."""
    b = Browse({("c1", "views"): views_of("c1", "v1"),
                ("c1", "children/p"): Listing("movies", (entry("c1", "m1"),))},
               answer={"ok": False, "error": "unknown connection"})
    browse_run(ROOT, b, choices={"c1": {"v1"}})
    assert [l for _, l, _ in shown()] == ["v1", "32002"]
    xbmcplugin.reset()
    browse_run(BR + "c1/p", b)
    assert [l for _, l, _ in shown()] == ["m1"]
    assert b.fallback_calls == [("c1", "views"), ("c1", "children/p")]


def test_browse_falls_back_on_unknown_op():
    b = Browse({("c1", "children/p"): Listing("movies", (entry("c1", "m1"),))},
               answer={"ok": False, "error": "unknown op"})
    browse_run(BR + "c1/p", b)
    assert b.fallback_calls == [("c1", "children/p")]


def test_unknown_connection_shows_empty_list():
    b = Browse()
    browse_run(BR + "gone/p", b)                    # leaving: not in browse_choices
    assert b.sent == [] and b.fallback_calls == []
    assert shown() == [] and xbmcplugin.ENDED == [(3, True)]
    xbmcplugin.reset()
    b = Browse(answer={"ok": False, "error": "unknown connection"})     # nor in process
    ui = browse_run(BR + "c1/p", b)
    assert shown() == [] and xbmcplugin.ENDED == [(3, True)] and ui.of("notify") == []
    xbmcplugin.reset()
    b = Browse(answer={"ok": False, "error": "refused"})
    ui = browse_run(BR + "c1/p", b)
    assert shown() == [] and xbmcplugin.ENDED == [(3, True)] and ui.of("notify") == []


def test_unreachable_subfolder_notifies_and_shows_empty():
    b = Browse(answer={"ok": False, "error": "unreachable"})
    ui = browse_run(BR + "c1/p", b)
    assert ui.of("notify") == [("notify", "Home: server not reachable")]
    assert shown() == [] and xbmcplugin.ENDED == [(3, True)]


def test_playlists_route():
    b = Browse({("c1", "playlists"): Listing("files", (entry("c1", "pl", True, kind="Playlist"),))})
    browse_run(ROOT + "playlists/c1", b)
    assert shown() == [(ROOT + "playlist/c1/pl", "pl", True)]


@pytest.mark.parametrize("url, query", [
    (BR + "x/../y", ""), (BR + "c1/p/extra", ""), (BR + "c1", ""),
    (ROOT + "playlists/c1/x", ""), (ROOT + "playlist/c1", "")])
def test_bad_browse_url_fails_quietly(url, query):
    b = Browse()
    browse_run(url, b, query=query)
    assert xbmcplugin.ENDED == [(3, False)] and xbmcplugin.RESOLVED == []
    assert b.sent == []


def test_play_route_unchanged():
    b = Browse(answer={"ok": True, "resolved": Resolved("http://x/v", [], "ps", "Transcode", "ms").to_json()})
    browse_run(ROOT + "play/c1/i1", b)
    (h, ok, li), = xbmcplugin.RESOLVED
    assert ok and li.path == "http://x/v"


@pytest.mark.parametrize("listing, urls", [
    (Listing("movies", (entry("c1", "m1"),)), [ROOT + "play/c1/m1"]),
    (Listing("files", ()), []),
    (Listing("files", (entry("c1", "f", True),)), [BR + "c1/f"]),
    (None, [])])
def test_a_playlist_lists_only_its_titles(listing, urls):
    """No synthetic line: an empty playlist is an empty folder, the skin shows its empty state."""
    b = Browse(answer={"ok": False, "error": "refused"}) if listing is None \
        else Browse({("c1", "playlist/pl"): listing})
    browse_run(ROOT + "playlist/c1/pl", b)
    assert [u for u, _, _ in shown()] == urls
    assert xbmcplugin.ENDED == [(3, True)]


def test_old_play_all_and_noop_calls_do_nothing():
    """0.4.1 lines a user may have kept as a favourite: unknown actions now, no playback."""
    for query in ("?action=play_all&connection=c1&playlist=pl", "?action=noop"):
        b = Browse({("c1", "playlist/pl"): Listing("movies", (entry("c1", "m1"),))})
        browse_run(ROOT, b, query=query, handle=-1)
        assert b.sent == [] and xbmc.PLAYED == [] and xbmc.BUILTINS == []


def test_subfolder_survives_unreadable_browse_choices():
    from fakes import FakeUi
    b = Browse()

    def boom():
        raise RuntimeError("db busy")
    router.run([BR + "c1/p", "3", ""], 3, request=b.request, connections=lambda: Conns([]),
               ui=FakeUi(), browse=lambda: b, browse_choices=boom)
    assert shown() == [] and xbmcplugin.ENDED == [(3, True)]
    assert xbmcplugin.ENDED == [(3, True)] and b.sent == []


def test_unreachable_notice_survives_an_unreadable_connection_list():
    from fakes import FakeUi
    b = Browse(answer={"ok": False, "error": "unreachable"})
    ui = FakeUi()

    def busy():
        raise RuntimeError("db busy")
    router.run([BR + "c1/p", "3", ""], 3, request=b.request, connections=busy, ui=ui,
               browse=lambda: b, browse_choices=lambda: {"c1": set()}, browse_connections=busy)
    assert ui.of("notify") == [("notify", "c1: server not reachable")]
    assert shown() == [] and xbmcplugin.ENDED == [(3, True)]


def test_the_fallback_is_built_once_per_run():
    from fakes import FakeUi
    b = Browse({("c1", "views"): views_of("c1", "v1"), ("c2", "views"): views_of("c2", "w1")},
               answer=ipc.IpcServiceDown("no port"))
    built = []

    def make():
        built.append(1)
        return b
    router.run([ROOT, "3", ""], 3, request=b.request,
               connections=lambda: Conns([conn("c1", "Home"), conn("c2", "Work")]), ui=FakeUi(),
               failures=lambda: [], browse=make,
               browse_choices=lambda: {"c1": {"v1"}, "c2": {"w1"}})
    assert built == [1] and len(b.fallback_calls) == 2


def test_the_injected_text_labels_everything():
    from fakes import FakeUi
    b = Browse({("c1", "views"): views_of("c1", "v1", playlists=1),
                ("c1", "playlist/pl"): Listing("movies", (entry("c1", "m1"),)),
                ("c1", "children/e"): Listing("movies", ())})
    seen = []

    def text(key, values):
        seen.append(key)
        return "<%s>" % key
    kw = dict(request=b.request, connections=lambda: Conns([conn("c1", "Home")]), ui=FakeUi(),
              failures=lambda: [], browse=lambda: b, browse_choices=lambda: {"c1": {"v1"}},
              text=text)
    router.run([ROOT, "3", ""], 3, **kw)
    assert "<playlists>" in [l for _, l, _ in shown()]
    xbmcplugin.reset()
    router.run([ROOT + "playlist/c1/pl", "3", ""], 3, **kw)
    assert [l for _, l, _ in shown()] == ["m1"]
    xbmcplugin.reset()
    router.run([BR + "c1/e", "3", ""], 3, **kw)
    assert shown() == [] and "empty" not in seen and "play_all" not in seen


# jellyfin-kodi's rows (R-M7)


def labels():
    return [(url, li.label) for _, url, li, _ in xbmcplugin.ITEMS]


def test_root_lists_move_while_pending():
    act("", setup=Setup(has=True), move=Move(pending=True))
    assert labels() == [(ROOT + "?action=move", "32280"), (ROOT + "?action=setup", "32002")]


def test_root_hides_move_when_done():
    act("", setup=Setup(has=True), move=Move(pending=False))
    assert labels() == [(ROOT + "?action=setup", "32002")]


def test_root_keeps_its_entries_when_the_move_state_cannot_be_read():
    def broken():
        raise RuntimeError("database is locked")
    router.run([ROOT, "3", ""], 3, request=recorder()[1], connections=lambda: Setup(has=True),
               failures=lambda: [], move=broken)
    assert labels() == [(ROOT + "?action=setup", "32002")]
    assert xbmcplugin.ENDED == [(3, True)]


def test_move_action_confirms_then_tells_service():
    from fakes import FakeUi
    ui, (sent, req) = FakeUi(), recorder()
    ui.yesnos = [False]
    act("?action=move", request=req, ui=ui, move=Move(pending=True), handle=-1)
    assert ui.of("yesno") == [("yesno", "32280", "32281", False)]
    assert sent == []

    ui, (sent, req) = FakeUi(), recorder()
    ui.yesnos = [True]
    act("?action=move", request=req, ui=ui, move=Move(pending=True), handle=-1)
    assert sent == [{"op": "move_jellyfin_kodi"}]
    assert ui.of("notify") == [("notify", "32283")]
    assert ui.of("ok") == []
    assert xbmc.BUILTINS == []


def test_move_action_nothing_left():
    from fakes import FakeUi
    ui, (sent, req) = FakeUi(), recorder()
    act("?action=move", request=req, ui=ui, move=Move(pending=False), handle=-1)
    assert ui.of("yesno") == [] and sent == []
    assert ui.of("notify") == [("notify", "32286")]
    assert xbmc.BUILTINS == ["Container.Refresh"]       # the root drops the entry


def test_move_action_without_service_says_so():
    from fakes import FakeUi
    ui = FakeUi()
    ui.yesnos = [True]
    _, req = recorder(error=ipc.IpcError("service not running"))
    act("?action=move", request=req, ui=ui, move=Move(pending=True), handle=-1)
    assert ui.of("ok") == [("ok", "32280", "32152")]
    assert ui.of("notify") == []


def test_root_offers_once():
    from fakes import FakeUi
    ui, (sent, req), move = FakeUi(), recorder(), Move(pending=True, offer=True)
    ui.yesnos = [False]
    act("", setup=Setup(has=True), request=req, ui=ui, move=move)
    assert ui.of("yesno") == [("yesno", "32280", "32282", False)]
    assert move.offered == 1 and sent == []
    assert labels()[0] == (ROOT + "?action=move", "32280")     # listed after the offer

    act("", setup=Setup(has=True), request=req, ui=ui, move=move)
    assert len(ui.of("yesno")) == 1                             # once

    ui, (sent, req), move = FakeUi(), recorder(), Move(pending=True, offer=True)
    ui.yesnos = [True]
    act("", setup=Setup(has=True), request=req, ui=ui, move=move)
    assert move.offered == 1
    assert sent == [{"op": "move_jellyfin_kodi"}]


def test_root_offer_without_service_says_so():
    from fakes import FakeUi
    ui, move = FakeUi(), Move(pending=True, offer=True)
    ui.yesnos = [True]
    _, req = recorder(error=ipc.IpcError("service not running"))
    act("", setup=Setup(has=True), request=req, ui=ui, move=move)
    assert ui.of("ok") == [("ok", "32280", "32152")]
    assert move.offered == 1


def test_root_without_connection_leaves_the_offer_to_the_setup():
    from fakes import FakeUi
    ui, move = FakeUi(), Move(pending=True, offer=True)
    act("", setup=Setup(has=False, result=None), ui=ui, move=move)
    assert ui.of("yesno") == [] and move.offered == 0


def test_root_has_no_move_entry_or_offer_while_dormant(monkeypatch):
    from fakes import FakeUi
    dormant(monkeypatch)
    ui, move = FakeUi(), Move(pending=True, offer=True)
    act("", setup=Setup(has=True), ui=ui, move=move)
    assert labels() == [(ROOT + "?action=setup", "32002")]
    assert ui.of("yesno") == [] and move.offered == 0


def test_root_never_reads_the_move_state_while_dormant(monkeypatch):
    dormant(monkeypatch)

    class Spy(Move):
        def pending(self):
            raise AssertionError("pending() read while dormant")

        def should_offer(self):
            raise AssertionError("should_offer() read while dormant")
    act("", setup=Setup(has=True), move=Spy(pending=True, offer=True))
    assert labels() == [(ROOT + "?action=setup", "32002")]


def test_setup_end_offers_nothing_while_dormant(monkeypatch):
    from fakes import FakeUi
    from jellybear import composition
    dormant(monkeypatch)
    got = {}

    def build(**kw):
        got.update(kw)
        return Setup(has=True)
    monkeypatch.setattr(composition, "build_connection_service", build)
    ui, (sent, req), move = FakeUi(), recorder(), Move(pending=True, offer=True)
    ui.yesnos = [True]
    router.run([ROOT, "-1", "?action=setup"], -1, request=req, ui=ui,
               failures=lambda: [], move=moves(move))
    got["offer_move"]()
    assert ui.of("yesno") == [] and move.offered == 0
    assert {"op": "move_jellyfin_kodi"} not in sent


def test_move_action_does_nothing_while_dormant(monkeypatch):
    from fakes import FakeUi
    dormant(monkeypatch)
    ui, (sent, req) = FakeUi(), recorder()
    ui.yesnos = [True]
    act("?action=move", request=req, ui=ui, move=Move(pending=True), handle=-1)
    assert sent == [] and ui.calls == []


def test_the_setup_gets_the_offer(monkeypatch):
    """The default connection service offers at the end of a setup, through the router."""
    from fakes import FakeUi
    from jellybear import composition
    got = {}

    def build(**kw):
        got.update(kw)
        return Setup(has=True)
    monkeypatch.setattr(composition, "build_connection_service", build)
    ui, (sent, req), move = FakeUi(), recorder(), Move(pending=True, offer=True)
    ui.yesnos = [True]
    router.run([ROOT, "-1", "?action=setup"], -1, request=req, ui=ui,
               failures=lambda: [], move=moves(move))
    got["offer_move"]()
    assert ui.of("yesno") == [("yesno", "32280", "32282", False)]
    assert move.offered == 1
    assert {"op": "move_jellyfin_kodi"} in sent


def test_the_plugin_move_state_waits_only_briefly(monkeypatch, kodi_profile):
    from jellybear import composition
    seen = {}

    class Store:
        def __init__(self, path, timeout=30):
            seen["timeout"] = timeout

        def meta_get(self, key):
            return None

        def close(self):
            seen["closed"] = True

    monkeypatch.setattr("jellybear.adapters.mapping.store.SqliteMappingStore", Store)
    with composition.plugin_move() as move:
        assert move.pending() is False      # no jellyfin-kodi in the test profile
    assert seen == {"timeout": 2, "closed": True}


def test_a_failing_setup_offer_still_tells_the_service(monkeypatch):
    """The real ConnectionService calls the router's offer; a busy jellybear.db there must
    not keep connections_changed from the service."""
    import sqlite3
    from fakes import FakeUi
    from jellybear import composition

    class Busy:
        def __enter__(self):
            raise sqlite3.OperationalError("database is locked")

        def __exit__(self, *exc):
            return False

    class Offering(Setup):
        def __init__(self, offer):
            super().__init__(has=False)
            self.offer = offer

        def setup(self):
            self.offer()                # as ConnectionService does at the end of a setup
            return super().setup()

    def build(**kw):
        return Offering(kw["offer_move"])
    monkeypatch.setattr(composition, "build_connection_service", build)
    sent, req = recorder()
    router.run([ROOT, "3", ""], 3, request=req, ui=FakeUi(), failures=lambda: [],
               move=lambda: Busy())
    assert sent == [{"op": "connections_changed"}]


def test_move_action_with_a_busy_store_logs_and_sends_nothing():
    from fakes import FakeUi

    class Busy(Move):
        def pending(self):
            raise RuntimeError("database is locked")
    ui, (sent, req) = FakeUi(), recorder()
    assert router.handle_action([ROOT, "-1", "?action=move"], -1, request=req, ui=ui,
                                connections=lambda: Setup(), failures=lambda: [],
                                move=moves(Busy(pending=True))) is True
    assert sent == [] and ui.of("yesno") == []
    assert any("jellyfin-kodi's state not read" in msg for msg, _ in xbmc.LOGGED)


# v0.3 I5: rows of a former install (or another profile), removed on request

FORMER = "11111111111111111111111111111111"
OTHER_ID = "00000000000000000000000000000001"


@pytest.fixture
def strangers(monkeypatch):
    """What the root reads from jellybear.db's meta key; an exception: unreadable."""
    found = {"value": {}}

    def read():
        if isinstance(found["value"], Exception):
            raise found["value"]
        return found["value"]
    monkeypatch.setattr(router, "_default_strangers", read)
    return found


def test_root_lists_the_strangers_entry_while_the_key_names_rows(strangers):
    strangers["value"] = {FORMER: 3, OTHER_ID: 2}
    act("", setup=Setup(has=True))
    assert labels() == [(ROOT + "?action=strangers", "32320"), (ROOT + "?action=setup", "32002")]


def test_no_strangers_entry_while_the_service_runs_without_sync(strangers):
    """The service would refuse the Yes ("sync off"); the entry comes back with sync."""
    from jellybear.adapters.kodi.ui import mark_sync_off
    strangers["value"] = {FORMER: 3}
    mark_sync_off(True)
    act("", setup=Setup(has=True))
    assert labels() == [(ROOT + "?action=setup", "32002")]


def test_root_without_strangers_has_no_entry(strangers):
    act("", setup=Setup(has=True))
    assert labels() == [(ROOT + "?action=setup", "32002")]


def test_root_keeps_its_entries_when_the_strangers_cannot_be_read(strangers):
    strangers["value"] = RuntimeError("database is locked")
    act("", setup=Setup(has=True))
    assert labels() == [(ROOT + "?action=setup", "32002")]
    assert xbmcplugin.ENDED == [(3, True)]


def test_the_strangers_entry_counts_the_rows(strangers, monkeypatch):
    seen = []
    monkeypatch.setattr(router.strings, "text",
                        lambda sid, **values: seen.append((sid, values)) or str(sid))
    strangers["value"] = {FORMER: 3, OTHER_ID: 2}
    act("", setup=Setup(has=True))
    assert (32320, {"count": 5}) in seen


def test_strangers_action_asks_and_no_changes_nothing(strangers):
    from fakes import FakeUi
    strangers["value"] = {FORMER: 3}
    ui, (sent, req) = FakeUi(), recorder()
    ui.yesnos = [False]
    act("?action=strangers", request=req, ui=ui, handle=-1)
    assert ui.of("yesno") == [("yesno", "32321", "32322", False)]
    assert sent == [] and ui.of("notify") == [] and xbmc.BUILTINS == []


def test_strangers_action_yes_tells_the_service_the_ids(strangers):
    from fakes import FakeUi
    strangers["value"] = {OTHER_ID: 2, FORMER: 3}
    ui, (sent, req) = FakeUi(), recorder()
    ui.yesnos = [True]
    act("?action=strangers", request=req, ui=ui, handle=-1)
    assert sent == [{"op": "remove_strangers", "ids": [OTHER_ID, FORMER]}]
    assert ui.of("notify") == [("notify", "32323")]
    assert xbmc.BUILTINS == ["Container.Refresh"]       # the service dropped the key


def test_strangers_action_without_service_says_so(strangers):
    from fakes import FakeUi
    strangers["value"] = {FORMER: 3}
    ui = FakeUi()
    ui.yesnos = [True]
    _, req = recorder(error=ipc.IpcError("service not running"))
    act("?action=strangers", request=req, ui=ui, handle=-1)
    assert ui.of("ok") == [("ok", "32321", "32152")]
    assert ui.of("notify") == []


def test_strangers_action_with_nothing_left_refreshes_the_root(strangers):
    from fakes import FakeUi
    ui, (sent, req) = FakeUi(), recorder()
    act("?action=strangers", request=req, ui=ui, handle=-1)
    assert ui.of("yesno") == [] and sent == []
    assert xbmc.BUILTINS == ["Container.Refresh"]


def test_the_plugin_reads_the_strangers_key_read_only(kodi_profile):
    from jellybear import composition
    from jellybear.adapters.mapping.store import SqliteMappingStore
    from jellybear.app.rebuild_service import STRANGERS_KEY
    store = SqliteMappingStore(composition.paths().db)
    assert composition.read_strangers() == {}
    store.meta_set(STRANGERS_KEY, "%s:3,%s:2" % (FORMER, OTHER_ID))
    store.close()
    assert composition.read_strangers() == {FORMER: 3, OTHER_ID: 2}


# show/: our series and library top rows, there for Kodi's clean only


@pytest.mark.parametrize("url", [
    "plugin://plugin.video.jellybear/show/", "plugin://plugin.video.jellybear/show/c1/",
    "plugin://plugin.video.jellybear/show/c1/s1/", "plugin://plugin.video.jellybear/show/x/y/z"])
def test_a_listing_under_show_is_empty(url):
    """Kodi scanning a source someone added there gets nothing to add."""
    def req(msg):
        raise AssertionError("no service call: %r" % (msg,))
    router.run([url, "5", ""], 5, request=req, browse=lambda: None,
               connections=lambda: None)
    assert xbmcplugin.ENDED == [(5, True)]
    assert xbmcplugin.ITEMS == [] and xbmcplugin.RESOLVED == []


def test_check_exists_through_the_router_is_answered(kodi_profile):
    router.run(["plugin://plugin.video.jellybear/show/c1/s1/", "5",
                "?kodi_action=check_exists"], 5)
    # no jellybear.db: the row is kept
    assert [(h, ok) for h, ok, _ in xbmcplugin.RESOLVED] == [(5, True)]
    assert xbmcplugin.ENDED == []


def song_entry(item_id, track):
    return entry("c1", item_id, media="song")


def test_play_song_plays_the_album_from_that_song_on():
    album = Listing("songs", tuple(song_entry("s%d" % n, n) for n in (1, 2, 3, 4)))
    b = Browse({("c1", "children/alb"): album})
    browse_run(ROOT, b, query="?action=play_song&connection=c1&item=s2&list=children/alb",
               handle=-1)
    (playlist, _), = xbmc.PLAYED
    assert playlist.type == xbmc.PLAYLIST_MUSIC
    assert [u for u, _ in playlist.entries] == [ROOT + "play/c1/s%d" % n for n in (2, 3, 4)]
    assert xbmcplugin.ITEMS == []


def test_play_song_without_a_list_plays_that_song():
    b = Browse()
    browse_run(ROOT, b, query="?action=play_song&connection=c1&item=s2", handle=-1)
    (playlist, _), = xbmc.PLAYED
    assert playlist.type == xbmc.PLAYLIST_MUSIC
    assert [u for u, _ in playlist.entries] == [ROOT + "play/c1/s2"]
    assert b.sent == []


def test_play_song_not_in_its_list_plays_that_song():
    b = Browse({("c1", "children/alb"): Listing("songs", (song_entry("s1", 1),))})
    browse_run(ROOT, b, query="?action=play_song&connection=c1&item=s9&list=children/alb",
               handle=-1)
    assert [u for u, _ in xbmc.PLAYED[0][0].entries] == [ROOT + "play/c1/s9"]


@pytest.mark.parametrize("query", [
    "?action=play_song&connection=c1&item=../x", "?action=play_song&connection=../x&item=s1",
    "?action=play_song&connection=c1", "?action=play_song&connection=c1&item=s1&list=views"])
def test_play_song_with_bad_ids_does_nothing(query):
    b = Browse()
    browse_run(ROOT, b, query=query, handle=-1)
    assert b.sent == [] and xbmc.PLAYED == []


def test_play_song_resolved_by_kodi_gives_that_song_and_changes_no_playlist():
    """Context menu Play or Queue, a favourite, a widget, the info dialog: Kodi waits for
    setResolvedUrl, so the album queue is not built."""
    def req(msg):
        assert msg["item_id"] == "s2"
        return {"ok": True, "resolved": Resolved("http://x/a", [], "ps", "DirectPlay", "ms").to_json()}
    router.run([ROOT, "5", "?action=play_song&connection=c1&item=s2&list=children/alb&title=T"],
               5, request=req)
    (h, ok, li), = xbmcplugin.RESOLVED
    assert (h, ok, li.path) == (5, True, "http://x/a")
    assert li.getProperty("jellybear.path") == ROOT + "play/c1/s2"
    assert xbmc.PLAYED == []


def test_play_song_resolved_by_kodi_with_bad_ids_fails_cleanly():
    router.run([ROOT, "5", "?action=play_song&connection=c1&item=../x"], 5, request=None)
    assert [ok for _, ok, _ in xbmcplugin.RESOLVED] == [False] and xbmc.PLAYED == []


def test_a_song_row_of_0_3_2_with_a_start_plays_from_the_whole_list():
    album = Listing("songs", (song_entry("s7", 7), song_entry("s8", 8), song_entry("s9", 9)))
    b = Browse({("c1", "children/alb"): album})
    browse_run(ROOT, b, query="?action=play_song&connection=c1&item=s8&list=children/alb&start=200",
               handle=-1)
    assert b.sent[-1][0]["path"] == "children/alb" and "start" not in b.sent[-1][0]
    assert [u for u, _ in xbmc.PLAYED[0][0].entries] == [ROOT + "play/c1/s8", ROOT + "play/c1/s9"]


def test_song_rows_name_their_list_without_a_start():
    b = Browse({("c1", "children/p"): Listing("songs", (song_entry("s7", 7),))})
    browse_run(BR + "c1/p", b)
    assert "&list=children/p&title=" in shown()[0][0]


class _Actions:
    def __init__(self):
        self.added = []
        self.deleted = []
        self.states = []

    def mark(self, ref, watched):
        self.states.append((ref, watched))

    def reset_resume(self, ref):
        self.states.append((ref, "reset"))

    def add_to_playlist(self, ref, kind):
        self.added.append((ref, kind))

    def delete(self, ref, kind):
        self.deleted.append((ref, kind))


def test_the_playlist_action_hands_the_line_to_the_item_actions():
    from jellybear.domain.model import ItemRef
    actions = _Actions()
    query = "?action=add_to_playlist&connection=c1&item=i9&kind=album"
    assert router.handle_action([ROOT, "-1", query], -1, item_actions=lambda: actions)
    assert actions.added == [(ItemRef("c1", "i9"), "album")]
    assert router.handle_action([ROOT, "-1", "?action=add_to_playlist&connection=c1"], -1,
                                item_actions=lambda: actions)
    assert len(actions.added) == 1


def test_the_delete_action_hands_the_line_to_the_item_actions():
    from jellybear.domain.model import ItemRef
    actions = _Actions()
    query = "?action=delete&connection=c1&item=i9&kind=tvshow"
    assert router.handle_action([ROOT, "-1", query], -1, item_actions=lambda: actions)
    assert actions.deleted == [(ItemRef("c1", "i9"), "tvshow")]
    router.handle_action([ROOT, "-1", "?action=delete&item=i9"], -1,
                         item_actions=lambda: actions)
    assert len(actions.deleted) == 1


@pytest.mark.parametrize("action, done", [
    ("mark_watched", True), ("mark_unwatched", False), ("reset_resume", "reset")])
def test_the_play_state_actions_hand_the_line_to_the_item_actions(action, done):
    from jellybear.domain.model import ItemRef
    actions = _Actions()
    query = "?action=%s&connection=c1&item=i9&kind=episode" % action
    assert router.handle_action([ROOT, "-1", query], -1, item_actions=lambda: actions)
    assert actions.states == [(ItemRef("c1", "i9"), done)]
    assert router.handle_action([ROOT, "-1", "?action=%s&item=i9" % action], -1,
                                item_actions=lambda: actions)
    assert len(actions.states) == 1


# the played title's line: Kodi started by a URL alone shows what the resolved item carries

def pilot(cid="c1", iid="i1"):
    return BrowseEntry(cid, iid, "Episode", "Pilot", False, "episode",
                       {"tvshowtitle": "Kdev Show", "season": 1, "episode": 1}, (0.0, 0.0),
                       {"thumb": "http://x/t.png", "poster": "http://x/p.png"}, (), {})


def resolve_req(lines):
    def req(msg, timeout=5.0, max_answer=None):
        if msg["op"] == "resolve":
            return {"ok": True, "resolved": Resolved(
                "http://x/v", ["http://x/s.srt"], "ps", "DirectPlay", "ms").to_json()}
        got = lines[(msg["connection_id"], msg["path"])]
        if isinstance(got, Exception):
            raise got
        return {"ok": True, "listing": listing_to_json(got)}
    return req


def play_run(lines, mapped=False, url=BASE + "c1/episode/i1", query=""):
    router._default_mapped = lambda cid, iid: mapped
    router.run([url, "7", query], 7, request=resolve_req(lines),
               browse_choices=lambda: {"c1": set()})
    (h, ok, li), = xbmcplugin.RESOLVED
    return ok, li


@pytest.fixture(autouse=True)
def keep_mapped(monkeypatch):
    monkeypatch.setattr(router, "_default_mapped", router._default_mapped)


def test_a_browse_title_plays_with_its_lines_title_art_and_info():
    ok, li = play_run({("c1", "item/i1"): Listing("episodes", (pilot(),))})
    assert ok and li.path == "http://x/v" and li.label == "Pilot"
    assert li.art == {"thumb": "http://x/t.png", "poster": "http://x/p.png"}
    assert li.video_tag.args("setTitle") == [("Pilot",)]
    assert li.video_tag.args("setTvShowTitle") == [("Kdev Show",)]
    assert li.subtitles == ["http://x/s.srt"]
    assert li.getProperty("jellybear.path") == BASE + "c1/episode/i1"
    assert Resolved.from_json(li.getProperty("jellybear.session")).play_session_id == "ps"


def test_a_library_title_plays_bare_so_its_row_keeps_title_and_art():
    ok, li = play_run({}, mapped=True)
    assert ok and li.path == "http://x/v" and li.label == "" and li.art == {}
    assert li.video_tag.calls == []


@pytest.mark.parametrize("answer", [
    ipc.IpcError("broken"), ipc.IpcTimeout("slow"), Listing("files", ()),
    Listing("episodes", (pilot(iid="other"),))])
def test_a_title_whose_line_is_not_read_still_plays(answer):
    ok, li = play_run({("c1", "item/i1"): answer})
    assert ok and li.path == "http://x/v" and li.label == ""
    assert li.getProperty("jellybear.path") == BASE + "c1/episode/i1"


def test_a_failing_library_check_still_plays():
    def boom(cid, iid):
        raise RuntimeError("db busy")
    router._default_mapped = boom
    router.run([BASE + "c1/i1", "7", ""], 7, request=resolve_req({}),
               browse_choices=lambda: {"c1": set()})
    (_, ok, li), = xbmcplugin.RESOLVED
    assert ok and li.path == "http://x/v"


def test_a_song_resolved_by_kodi_plays_with_its_lines_info():
    song = BrowseEntry("c1", "s2", "Audio", "Song Two", False, "song",
                       {"artist": ["A"], "album": "Alb"}, (0.0, 0.0), {"thumb": "http://x/c.png"},
                       (), {})
    ok, li = play_run({("c1", "item/s2"): Listing("songs", (song,))}, url=ROOT,
                      query="?action=play_song&connection=c1&item=s2")
    assert ok and li.path == "http://x/v" and li.label == "Song Two"
    assert li.art == {"thumb": "http://x/c.png"}
    assert li.recorded_music.calls


def test_owned_asks_for_the_titles_that_can_have_a_row():
    from jellybear.adapters.kodi import router
    asked = []

    def read(cid, ids):
        asked.append((cid, list(ids)))
        return frozenset({"m1"})
    listing = Listing("files", (entry("c1", "m1"), entry("c1", "f", folder=True),
                                entry("c1", "s1", media="song")))
    assert router._owned(listing, read) == {"m1"}
    assert asked == [("c1", ["m1"])]
    assert router._owned(Listing("files", (entry("c1", "f", folder=True),)), read) == frozenset()
    assert len(asked) == 1


def test_an_unreadable_library_leaves_the_plain_urls():
    from jellybear.adapters.kodi import router

    def read(cid, ids):
        raise OSError("busy")
    assert router._owned(Listing("movies", (entry("c1", "m1"),)), read) == frozenset()


def test_the_listing_lists_a_title_of_the_library_by_its_row(monkeypatch):
    from jellybear.adapters.kodi import router
    monkeypatch.setattr(router, "_default_owned", lambda cid, ids: frozenset({"m2"}))
    b = Browse({("c1", "children/f"): Listing("movies", (entry("c1", "m1"), entry("c1", "m2")))})
    browse_run(BR + "c1/f", b)
    assert [u for u, _, _ in shown()] == [ROOT + "play/c1/m1", ROOT + "play/c1/movie/m2"]


def _typed_views(cid, kinds, counts):
    out = [view_entry(Library(i, i, t), cid) for i, t in kinds.items()]
    out.append(playlists_entry(cid, sum(counts.values()), counts))
    return Listing("files", tuple(out))


def _pl(iid, media_type):
    from dataclasses import replace
    return replace(entry("c1", iid, True, kind="Playlist"), properties={"jb_media_type": media_type})


def test_root_counts_only_playlists_that_fit_the_chosen_libraries():
    b = Browse({("c1", "views"): _typed_views("c1", {"v": "movies", "m": "music"},
                                              {"audio": 2, "video": 3})})
    browse_run(ROOT, b, choices={"c1": {"v"}})
    assert [(l, f) for _, l, f in shown()][:2] == [("v", True), ("Playlists", True)]
    assert xbmcplugin.ITEMS[1][2].getProperty("count") == "3"


def test_root_hides_playlists_when_none_fit():
    b = Browse({("c1", "views"): _typed_views("c1", {"v": "movies", "m": "music"}, {"audio": 2})})
    browse_run(ROOT, b, choices={"c1": {"v"}})
    assert [l for _, l, _ in shown()] == ["v", "32002"]


def test_playlists_folder_lists_only_the_fitting_ones():
    b = Browse({("c1", "views"): _typed_views("c1", {"v": "movies", "m": "music"}, {"audio": 1, "video": 1}),
                ("c1", "playlists"): Listing("files", (_pl("a", "Audio"), _pl("v", "Video"),
                                                      _pl("o", "Unknown")))})
    browse_run(ROOT + "playlists/c1", b, choices={"c1": {"m"}})
    assert [u for u, _, _ in shown()] == [ROOT + "playlist/c1/a", ROOT + "playlist/c1/o"]
    xbmcplugin.ITEMS.clear()
    browse_run(ROOT + "playlists/c1", b, choices={"c1": {"v"}})
    assert [u for u, _, _ in shown()] == [ROOT + "playlist/c1/v", ROOT + "playlist/c1/o"]


def test_playlists_folder_is_whole_without_type_information():
    b = Browse({("c1", "views"): views_of("c1", "v1", playlists=1),
                ("c1", "playlists"): Listing("files", (_pl("a", "Audio"),))})
    from dataclasses import replace
    old = Listing("files", tuple(replace(e, properties={}) for e in b.listings[("c1", "views")].entries))
    b.listings[("c1", "views")] = old
    browse_run(ROOT + "playlists/c1", b, choices={"c1": {"v1"}})
    assert [u for u, _, _ in shown()] == [ROOT + "playlist/c1/a"]


def test_synced_libraries_count_for_playlists():
    """A music library on sync is in use: its playlists show, though it is not on browse."""
    b = Browse({("c1", "views"): _typed_views("c1", {"v": "movies", "m": "music"},
                                              {"audio": 1, "video": 1}),
                ("c1", "playlists"): Listing("files", (_pl("a", "Audio"), _pl("v", "Video")))})
    browse_run(ROOT + "playlists/c1", b, choices={"c1": {"v"}}, used={"c1": {"v", "m"}})
    assert [u for u, _, _ in shown()] == [ROOT + "playlist/c1/a", ROOT + "playlist/c1/v"]
    xbmcplugin.ITEMS.clear()
    browse_run(ROOT, b, choices={"c1": {"v"}}, used={"c1": {"v", "m"}})
    assert [l for _, l, _ in shown()][:2] == ["v", "Playlists"]
    assert xbmcplugin.ITEMS[1][2].getProperty("count") == "2"
