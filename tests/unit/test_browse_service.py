import json
import threading

import pytest

from jellybear import log

from browse_fakes import FakeBrowseSource, make_entry, sources_of
from fakes import FakeClock
from jellybear.app.browse_service import BrowseService, ipc_handler
from jellybear.domain.browse import listing_from_json
from jellybear.domain.errors import AuthRejected, ConnectionLost, ServerRefused
from jellybear.domain.model import Library


def service(*sources, **kw):
    clock = FakeClock()
    mapping = {"c%d" % (i + 1): s for i, s in enumerate(sources)}
    return BrowseService(sources_of(mapping), clock, **kw), clock


def test_a_folder_comes_whole_in_one_listing():
    src = FakeBrowseSource(total=1203)
    svc, _ = service(src)
    listing = svc.listing("c1", "children/P")
    assert len(listing.entries) == 1203
    assert listing.entries[0].item_id == "P-0" and listing.entries[-1].item_id == "P-1202"
    svc.listing("c1", "children/P")
    assert src.calls == [("children", "P")]


def test_a_folder_of_10000_is_still_cached():
    src = FakeBrowseSource(total=10000)
    svc, _ = service(src)
    svc.listing("c1", "children/P")
    svc.listing("c1", "children/P")
    assert len(src.calls) == 1


def test_playlist_listing_is_whole():
    src = FakeBrowseSource(playlist_items=[make_entry("i%d" % i) for i in range(250)])
    svc, _ = service(src)
    listing = svc.listing("c1", "playlist/L")
    assert len(listing.entries) == 250
    assert src.calls == [("playlist_items", "L")]


def test_second_listing_comes_from_the_cache():
    src = FakeBrowseSource(total=3)
    svc, _ = service(src)
    assert svc.listing("c1", "children/P") == svc.listing("c1", "children/P")
    assert len(src.calls) == 1


def test_cache_expires_after_ttl():
    src = FakeBrowseSource(total=3)
    svc, clock = service(src)
    svc.listing("c1", "children/P")
    clock.advance(599)
    svc.listing("c1", "children/P")
    assert len(src.calls) == 1
    clock.advance(2)
    svc.listing("c1", "children/P")
    assert len(src.calls) == 2


def test_cache_is_bounded_by_entries_not_listings():
    src = FakeBrowseSource(total=4)
    svc, _ = service(src, size=10)
    for name in "ABC":
        svc.listing("c1", "children/" + name)   # 12 entries: A is pushed out
    n = len(src.calls)
    svc.listing("c1", "children/C")
    svc.listing("c1", "children/B")
    assert len(src.calls) == n
    svc.listing("c1", "children/A")
    assert len(src.calls) == n + 1


def test_many_small_listings_are_kept_up_to_the_entry_bound():
    src = FakeBrowseSource(total=1)
    svc, _ = service(src, size=150)
    for i in range(150):
        svc.listing("c1", "children/P%d" % i)
    n = len(src.calls)
    svc.listing("c1", "children/P0")            # more than 100 listings, still cached
    assert len(src.calls) == n


def test_one_listing_larger_than_the_bound_is_served_not_kept():
    """It is built in full anyway; kept, it would push every other listing out."""
    src = FakeBrowseSource(playlist_items=[make_entry("i%d" % i) for i in range(30)])
    svc, _ = service(src, size=10)
    svc.listing("c1", "children/X")
    assert len(svc.listing("c1", "playlist/L").entries) == 30
    n = len(src.calls)
    svc.listing("c1", "children/X")             # the others stay
    assert len(src.calls) == n
    assert len(svc.listing("c1", "playlist/L").entries) == 30
    assert len(src.calls) > n                   # fetched again
    assert svc._entries <= 10


def test_expired_listings_leave_on_insert():
    src = FakeBrowseSource(total=4)
    svc, clock = service(src, size=10)
    svc.listing("c1", "children/A")
    svc.listing("c1", "children/B")             # 8 entries
    clock.advance(601)
    svc.listing("c1", "children/C")             # purges A and B; C alone is 4
    svc.listing("c1", "children/D")             # 8: nothing live was pushed out
    n = len(src.calls)
    svc.listing("c1", "children/C")
    assert len(src.calls) == n
    assert len(svc._cache) == 2


def test_cache_drops_least_recently_used():
    src = FakeBrowseSource(total=1)
    svc, _ = service(src, size=2)
    svc.listing("c1", "children/A")
    svc.listing("c1", "children/B")
    svc.listing("c1", "children/A")         # A is now the newest use
    svc.listing("c1", "children/C")         # drops B
    n = len(src.calls)
    svc.listing("c1", "children/A")
    assert len(src.calls) == n
    svc.listing("c1", "children/B")
    assert len(src.calls) == n + 1


def test_drop_item_drops_only_listings_holding_it():
    a = FakeBrowseSource(playlist_items=[make_entry("x1"), make_entry("x2")])
    svc, _ = service(a)
    svc.listing("c1", "playlist/A")
    a._playlist_items = [make_entry("y1")]
    svc.listing("c1", "playlist/B")
    n = len(a.calls)
    svc.drop_item("c1", "x2")
    svc.listing("c1", "playlist/B")
    assert len(a.calls) == n                    # B stays
    svc.listing("c1", "playlist/A")
    assert len(a.calls) == n + 1                # A is fetched again


def test_drop_item_with_unknown_or_empty_id_keeps_all():
    src = FakeBrowseSource(playlist_items=[make_entry("x1")])
    svc, _ = service(src)
    svc.listing("c1", "playlist/A")
    n = len(src.calls)
    svc.drop_item("c1", "nope")
    svc.drop_item("c1", "")
    svc.drop_item("c2", "x1")
    svc.listing("c1", "playlist/A")
    assert len(src.calls) == n


def test_drop_forgets_the_connection():
    a, b = FakeBrowseSource(total=1), FakeBrowseSource(total=1)
    svc, _ = service(a, b)
    svc.listing("c1", "children/P")
    svc.listing("c2", "children/P")
    svc.drop("c1")
    svc.listing("c1", "children/P")
    svc.listing("c2", "children/P")
    assert len(a.calls) == 2 and len(b.calls) == 1


def test_clear_forgets_everything():
    a = FakeBrowseSource(total=1)
    svc, _ = service(a)
    svc.listing("c1", "children/P")
    svc.clear()
    svc.listing("c1", "children/P")
    assert len(a.calls) == 2


def _libs():
    return [Library("m", "Movies", "movies"), Library("b", "Books", "books"),
            Library("h", "Home", "homevideos"), Library("t", "Shows", "tvshows"),
            Library("x", "Mixed", ""), Library("p", "Playlists", "playlists")]


def test_views_hide_unsupported_types_and_add_playlists():
    src = FakeBrowseSource(libraries=_libs(), playlists=[make_entry("L", True)])
    svc, _ = service(src)
    titles = [e.title for e in svc.listing("c1", "views").entries]
    assert titles == ["Movies", "Home", "Shows", "Mixed", "Playlists"]
    assert ("playlists", "p") in src.calls
    last = svc.listing("c1", "views").entries[-1]
    assert last.kind == "Playlists" and last.properties["count"] == "1"


def test_views_without_playlists_have_no_playlists_entry():
    src = FakeBrowseSource(libraries=_libs())
    svc, _ = service(src)
    assert [e.title for e in svc.listing("c1", "views").entries] == ["Movies", "Home", "Shows", "Mixed"]


def test_playlists_path_lists_the_playlists():
    src = FakeBrowseSource(libraries=_libs(), playlists=[make_entry("L", True)])
    svc, _ = service(src)
    assert [e.item_id for e in svc.listing("c1", "playlists").entries] == ["L"]


def test_unknown_connection_raises_key_error():
    svc, _ = service(FakeBrowseSource())
    with pytest.raises(KeyError):
        svc.listing("nope", "views")


def test_server_down_caches_nothing():
    src = FakeBrowseSource(total=1)
    src.error = ConnectionLost("down")
    svc, clock = service(src)
    with pytest.raises(ConnectionLost):
        svc.listing("c1", "children/P")
    src.error = None
    clock.advance(30)
    svc.listing("c1", "children/P")
    assert len(src.calls) == 2


def test_a_down_server_answers_at_once_for_30_s():
    src, other = FakeBrowseSource(total=1), FakeBrowseSource(total=1)
    src.error = ConnectionLost("down")
    svc, clock = service(src, other)
    with pytest.raises(ConnectionLost):
        svc.listing("c1", "views")
    src.error = None
    clock.advance(29)
    for path in ("views", "children/P", "playlists"):
        with pytest.raises(ConnectionLost):
            svc.listing("c1", path)
    assert src.calls == [("views",)]
    svc.listing("c2", "views")                  # only that connection
    clock.advance(1)
    svc.listing("c1", "views")
    assert len(src.calls) == 2


def test_a_cached_listing_still_shows_while_the_server_is_down():
    src = FakeBrowseSource(total=1)
    svc, _ = service(src)
    svc.listing("c1", "children/A")
    src.error = ConnectionLost("down")
    with pytest.raises(ConnectionLost):
        svc.listing("c1", "children/B")
    assert len(svc.listing("c1", "children/A").entries) == 1


@pytest.mark.parametrize("op", ["drop", "clear"])
def test_drop_and_clear_forget_a_down_server(op):
    src = FakeBrowseSource(total=1)
    src.error = ConnectionLost("down")
    svc, _ = service(src)
    with pytest.raises(ConnectionLost):
        svc.listing("c1", "views")
    src.error = None
    svc.drop("c1") if op == "drop" else svc.clear()
    svc.listing("c1", "views")
    assert len(src.calls) == 2


def test_auth_rejected_is_not_remembered():
    src = FakeBrowseSource(total=1)
    src.error = AuthRejected("401")
    svc, _ = service(src)
    with pytest.raises(AuthRejected):
        svc.listing("c1", "views")
    src.error = None
    svc.listing("c1", "views")
    assert len(src.calls) == 2


def test_a_failure_from_before_a_drop_is_not_remembered():
    src = FakeBrowseSource(total=1)
    svc, _ = service(src)
    src.entered, src.gate = threading.Event(), threading.Event()
    src.error = ConnectionLost("down")
    t = threading.Thread(target=lambda: pytest.raises(ConnectionLost, svc.listing, "c1", "views"))
    t.start()
    assert src.entered.wait(5)
    svc.drop("c1")                              # e.g. the socket came back
    src.gate.set()
    t.join(5)
    src.entered = src.gate = src.error = None
    svc.listing("c1", "views")
    assert len(src.calls) == 2


def test_a_source_swapped_while_it_is_looked_up_is_not_cached():
    """M1: make_parts stores the new source, then drops; a lookup between the two hands out
    the old source, whose answer must not be kept."""
    old, new = FakeBrowseSource(total=1), FakeBrowseSource(total=2)
    current = {"c1": old}
    svc = None

    def sources(cid):
        got = current[cid]
        if got is old:              # the swap lands right after this lookup
            current[cid] = new
            svc.drop(cid)
        return got
    svc = BrowseService(sources, FakeClock())
    assert len(svc.listing("c1", "children/P").entries) == 1
    assert len(svc.listing("c1", "children/P").entries) == 2


@pytest.mark.parametrize("path", [
    "children/../x", "children/", "nope", "children/a/b", "", "playlist/", "views/x"])
def test_bad_path_raises_value_error(path):
    svc, _ = service(FakeBrowseSource())
    with pytest.raises(ValueError):
        svc.listing("c1", path)


def test_listing_does_not_hold_the_lock_while_fetching():
    src = FakeBrowseSource(total=1)
    svc, _ = service(src)
    svc.listing("c1", "children/cached")
    src.entered, src.gate = threading.Event(), threading.Event()
    t = threading.Thread(target=svc.listing, args=("c1", "children/slow"))
    t.start()
    assert src.entered.wait(5)
    got = []
    r = threading.Thread(target=lambda: got.append(svc.listing("c1", "children/cached")))
    r.start()
    r.join(2)
    assert not r.is_alive() and got
    src.gate.set()
    t.join(5)


@pytest.mark.parametrize("op", ["drop", "clear"])
def test_drop_during_fetch_does_not_cache_the_old_listing(op):
    src = FakeBrowseSource(total=1)
    svc, _ = service(src)
    src.entered, src.gate = threading.Event(), threading.Event()
    t = threading.Thread(target=svc.listing, args=("c1", "children/P"))
    t.start()
    assert src.entered.wait(5)
    if op == "drop":
        svc.drop("c1")
    else:
        svc.clear()
    src.gate.set()
    t.join(5)
    src.entered = src.gate = None
    svc.listing("c1", "children/P")
    assert len(src.calls) == 2


@pytest.mark.parametrize("item", ["P-0", "unrelated"])
def test_play_state_change_during_fetch_does_not_cache_the_listing(item):
    src = FakeBrowseSource(total=1)
    svc, _ = service(src)
    src.entered, src.gate = threading.Event(), threading.Event()
    t = threading.Thread(target=svc.listing, args=("c1", "children/P"))
    t.start()
    assert src.entered.wait(5)
    svc.drop_item("c1", item)           # nothing cached yet, so nothing to hit
    src.gate.set()
    t.join(5)
    src.entered = src.gate = None
    svc.listing("c1", "children/P")
    assert len(src.calls) == 2


def test_drop_of_another_connection_does_not_block_the_store():
    a, b = FakeBrowseSource(total=1), FakeBrowseSource(total=1)
    svc, _ = service(a, b)
    a.entered, a.gate = threading.Event(), threading.Event()
    t = threading.Thread(target=svc.listing, args=("c1", "children/P"))
    t.start()
    assert a.entered.wait(5)
    svc.drop("c2")
    a.gate.set()
    t.join(5)
    a.entered = a.gate = None
    svc.listing("c1", "children/P")
    assert len(a.calls) == 1


# ipc

def ask(svc, **req):
    return ipc_handler(svc)(dict({"op": "browse", "connection_id": "c1", "path": "children/P"}, **req))


def test_ipc_ok_carries_the_listing_json():
    svc, _ = service(FakeBrowseSource(total=2))
    out = ask(svc)
    assert out["ok"] is True
    assert len(listing_from_json(out["listing"]).entries) == 2
    json.dumps(out)


def test_ipc_unknown_connection():
    svc, _ = service(FakeBrowseSource())
    assert ask(svc, connection_id="zz") == {"ok": False, "error": "unknown connection"}


@pytest.mark.parametrize("exc", [ConnectionLost("x"), AuthRejected("x")])
def test_ipc_unreachable(exc):
    src = FakeBrowseSource(total=1)
    src.error = exc
    svc, _ = service(src)
    assert ask(svc) == {"ok": False, "error": "unreachable"}


def test_server_down_answers_unreachable_and_caches_nothing():
    src = FakeBrowseSource(total=1)
    src.error = ConnectionLost("x")
    svc, _ = service(src)
    assert ask(svc)["error"] == "unreachable"
    src.error = None
    svc.drop("c1")
    assert ask(svc)["ok"] is True
    assert len(src.calls) == 2


def _logged(caplog):
    logger = log.get("app.browse")      # does not propagate: hook the capture in
    logger.addHandler(caplog.handler)
    return logger


def test_refused_listing_answers_refused(caplog):
    src = FakeBrowseSource(total=1)
    src.error = ServerRefused(404)
    svc, _ = service(src)
    logger = _logged(caplog)
    try:
        assert ask(svc) == {"ok": False, "error": "refused"}
    finally:
        logger.removeHandler(caplog.handler)
    assert "404" in caplog.text
    src.error = None
    assert ask(svc)["ok"] is True
    assert len(src.calls) == 2


@pytest.mark.parametrize("exc", [KeyError("Id"), ValueError("odd")])
def test_a_bug_in_the_fetch_is_refused_and_logged(exc, caplog):
    src = FakeBrowseSource(total=1)
    src.error = exc
    svc, _ = service(src)
    logger = _logged(caplog)
    try:
        assert ask(svc) == {"ok": False, "error": "refused"}
    finally:
        logger.removeHandler(caplog.handler)
    assert "Traceback" in caplog.text or exc.__class__.__name__ in caplog.text


@pytest.mark.parametrize("req", [
    {"path": "children/../x"}, {"path": "nope"}, {"path": 5},
    {"connection_id": 5}, {"connection_id": None}])
def test_bad_path_is_a_bad_request(req):
    svc, _ = service(FakeBrowseSource(total=1))
    assert ask(svc, **req) == {"ok": False, "error": "bad request"}


def test_ipc_ignores_a_start_of_a_0_3_2_plugin():
    svc, _ = service(FakeBrowseSource(total=250))
    out = ask(svc, start=200)
    assert out["ok"] is True and len(listing_from_json(out["listing"]).entries) == 250


def test_a_folder_listed_before_names_its_own_listing():
    src = FakeBrowseSource([Library("L1", "Kdev Movies", "movies")])
    svc, _ = service(src)
    svc.listing("c1", "views")
    assert svc.listing("c1", "children/L1").title == "Kdev Movies"
    assert src.named == []


def test_a_folder_opened_directly_asks_the_server_its_name_once():
    src = FakeBrowseSource(total=1)
    src.names["P"] = "Season 1"
    svc, _ = service(src)
    assert svc.listing("c1", "children/P").title == "Season 1"
    assert svc.listing("c1", "children/P").title == "Season 1"      # cached with it
    assert src.named == ["P"]
    assert svc.listing("c1", "views").title == ""


def test_a_name_the_server_cannot_give_leaves_no_heading():
    src = FakeBrowseSource(total=1)

    def broken(item_id):
        raise ServerRefused(404)
    src.name = broken
    svc, _ = service(src)
    assert svc.listing("c1", "children/P").title == ""


def test_one_title_is_read_fresh_each_time():
    src = FakeBrowseSource()
    svc, _ = service(src)
    listing = svc.listing("c1", "item/E1")
    assert [e.item_id for e in listing.entries] == ["E1"]
    svc.listing("c1", "item/E1")
    assert src.calls == [("item", "E1"), ("item", "E1")]


def test_one_title_of_an_unknown_connection_raises():
    from jellybear.app.browse_service import UnknownConnection
    svc, _ = service(FakeBrowseSource())
    with pytest.raises(UnknownConnection):
        svc.listing("c9", "item/E1")


@pytest.mark.parametrize("path", ["item/", "item/a/b", "item/../x"])
def test_a_bad_title_path_is_refused(path):
    from jellybear.app.browse_service import BadBrowsePath
    svc, _ = service(FakeBrowseSource())
    with pytest.raises(BadBrowsePath):
        svc.listing("c1", path)


def test_one_title_answers_over_ipc():
    svc, _ = service(FakeBrowseSource())
    answer = ipc_handler(svc)({"connection_id": "c1", "path": "item/E1"})
    assert answer["ok"]
    assert [e.item_id for e in listing_from_json(answer["listing"]).entries] == ["E1"]


def _typed(iid, media_type):
    from dataclasses import replace
    e = make_entry(iid, True)
    return replace(e, kind="Playlist", properties={"jb_media_type": media_type})


def test_views_carry_collection_types_and_playlist_counts_by_media():
    src = FakeBrowseSource(libraries=_libs(), playlists=[
        _typed("a", "Audio"), _typed("v", "Video"), _typed("w", "Video"), _typed("u", "")])
    svc, _ = service(src)
    entries = svc.listing("c1", "views").entries
    assert [e.properties["jb_collection_type"] for e in entries[:-1]] == [
        "movies", "homevideos", "tvshows", ""]
    assert entries[-1].properties == {"count": "4", "jb_count_audio": "1",
                                      "jb_count_video": "2", "jb_count_other": "1"}


class _MemTypes:
    def __init__(self, known=None):
        self.known = dict(known or {})
        self.puts = []

    def get(self, key):
        return self.known.get(key)

    def put(self, found):
        self.puts.append(dict(found))
        self.known.update(found)


def _typed_service(src, types):
    return BrowseService(sources_of({"c1": src}), FakeClock(), playlist_types=types)


def _media(listing):
    return {e.item_id: e.properties.get("jb_media_type") for e in listing.entries}


def test_untyped_playlists_take_the_type_of_their_first_item_and_keep_it():
    src = FakeBrowseSource(libraries=_libs(), playlists=[
        _typed("a", "Audio"), _typed("u", "Unknown"), _typed("v", ""), _typed("e", "Unknown")])
    src.first_types = {"u": "Audio", "v": "Video"}      # e is empty
    types = _MemTypes()
    svc = _typed_service(src, types)
    assert _media(svc.listing("c1", "playlists")) == {
        "a": "Audio", "u": "Audio", "v": "Video", "e": "Unknown"}
    assert sorted(src.typed) == ["e", "u", "v"]
    assert types.known == {"c1/u": "Audio", "c1/v": "Video"}


def test_a_kept_type_is_not_asked_again():
    src = FakeBrowseSource(libraries=_libs(), playlists=[_typed("u", "Unknown")])
    svc = _typed_service(src, _MemTypes({"c1/u": "Video"}))
    entries = svc.listing("c1", "views").entries
    assert src.typed == []
    assert entries[-1].properties["jb_count_video"] == "1"


def test_a_failed_read_leaves_the_playlist_untyped_and_shown():
    src = FakeBrowseSource(libraries=_libs(), playlists=[_typed("u", "Unknown")])
    src.type_error = ConnectionLost("gone")
    types = _MemTypes()
    svc = _typed_service(src, types)
    assert _media(svc.listing("c1", "playlists")) == {"u": "Unknown"}
    assert types.known == {}


def test_without_a_store_untyped_playlists_are_not_asked():
    src = FakeBrowseSource(libraries=_libs(), playlists=[_typed("u", "Unknown")])
    svc, _ = service(src)
    svc.listing("c1", "playlists")
    assert src.typed == []


def test_types_not_read_in_time_are_left_for_the_next_listing():
    from jellybear.app.browse_service import _first_types
    src = FakeBrowseSource()
    src.first_types = {"fast": "Audio", "slow": "Video"}
    gate = threading.Event()
    real = src.first_media_type

    def slow_one(pid):
        if pid == "slow":
            gate.wait(5)
        return real(pid)
    src.first_media_type = slow_one
    try:
        assert _first_types(src, ["fast", "slow"], seconds=0.2) == {"fast": "Audio"}
    finally:
        gate.set()
