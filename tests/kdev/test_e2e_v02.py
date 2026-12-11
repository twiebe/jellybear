"""Jellybear 0.2 end to end in a kodi-dev worker: two connections, removal, migration,
context menu, the error line, a reset kept through an outage, the artwork rewrite.

Run on one worker at a time (``KDEV_INSTANCE``), seeded with
``tools/kdev_seed.py --add tester:Movies --add nopass:Shows``. Tests that remove the nopass
connection leave it removed; ``two_connections`` adds it again where a test needs it.
"""
import base64
import os
import re
import time
from datetime import datetime, timezone

import pytest
import requests

from kdev_helpers import (OURS, choose, close_dialogs, confirm_yes, connections, context_menu,
                          dialog_labels, focus_in_videos, jellybear_db, label, library_filter, ours,
                          past_own_playback, pick_in_dialog, play, read_db,
                          reset_resume_from_menu, restart_kodi, secrets, seed_connection,
                          seed_tool, stop, to_schema_2, wait_for)

pytestmark = pytest.mark.kdev

TICKS = 10_000_000
ROOT = "plugin://plugin.video.jellybear/"
# strings.po ids
TITLE_ENTRY, FAVORITE_ADD, FAVORITE_REMOVE, REFRESH = 32190, 32191, 32192, 32193
REMOVE_CONNECTION, LIBRARIES_ENTRY, DONE, FAILED_LINE = 32166, 32164, 32125, 32180
LIB_SYNC, LIB_OFF = 32127, 32128


def _play_url_cid(url):
    found = re.match(r"\Aplugin://plugin\.video\.jellybear/play/([0-9a-f]{32})/", url)
    return found.group(1) if found else None


def _our_episodes(worker):
    answer = worker.rpc("VideoLibrary.GetEpisodes", {"properties": ["file", "title", "tvshowid"]})
    return [e for e in answer.get("episodes", []) if e["file"].startswith(OURS)]


def _server_episodes(worker):
    answer = worker.jf("GET", "/Items?ParentId=%s&Recursive=true&IncludeItemTypes=Episode"
                       % worker.seed["libraries"]["Shows"])
    return answer["TotalRecordCount"]


def _item_map(worker, cid):
    return set(read_db(worker.addon_data + "/jellybear.db",
                       "SELECT item_id, kodi_type, kodi_id FROM item_map WHERE connection_id=?",
                       (cid,)))


@pytest.fixture
def two_connections(worker, kdev):
    """tester on Movies and nopass on Shows, both synced."""
    if "nopass" not in connections(worker):
        restart_kodi(worker, kdev, lambda: seed_connection(worker, "nopass", "Shows"))
    expected = _server_episodes(worker)
    wait_for(lambda: len(_our_episodes(worker)) == expected, 120, "episodes of nopass synced",
             interval=1)
    wait_for(lambda: {"Kdev Alpha", "Kdev Beta"} <= set(ours(worker, "movie")), 120,
             "movies of tester synced", interval=1)
    return connections(worker)


def _session_token_ok(worker, device_id, token):
    header = seed_tool()._auth(device_id, token)     # Version from jellybear.__version__
    return requests.get(worker.jellyfin + "/Users/Me", headers={"Authorization": header},
                        timeout=10).status_code


# two connections


def test_two_connections_sync_side_by_side(worker, two_connections):
    tester, nopass = two_connections["tester"], two_connections["nopass"]
    movies = ours(worker, "movie")
    assert movies and {_play_url_cid(m["file"]) for m in movies.values()} == {tester[0]}
    episodes = _our_episodes(worker)
    assert episodes and {_play_url_cid(e["file"]) for e in episodes} == {nopass[0]}
    movie_titles = [m["title"] for m in worker.rpc("VideoLibrary.GetMovies", {
        "properties": ["file", "title"]})["movies"] if m["file"].startswith(OURS)]
    assert len(movie_titles) == len(set(movie_titles))
    show_files = [s["file"] for s in worker.rpc("VideoLibrary.GetTVShows", {
        "properties": ["file"]})["tvshows"] if s["file"].startswith(OURS)]
    assert len(show_files) == len(set(show_files))
    assert len({e["file"] for e in episodes}) == len(episodes)

    # R27: one device id per connection, so neither sign-in ends the other's session
    assert tester[1] != nopass[1]
    sessions = {(s.get("UserName"), s.get("DeviceId")) for s in worker.jf("GET", "/Sessions")
                if s.get("Client") == "Jellybear"}
    assert {("tester", tester[1]), ("nopass", nopass[1])} <= sessions
    devices = {d["Id"] for d in worker.jf("GET", "/Devices")["Items"]}
    assert {tester[1], nopass[1]} <= devices
    tokens = secrets(worker)
    for cid, device in (tester, nopass):
        assert _session_token_ok(worker, device, tokens[cid]["token"]) == 200


# migration


def _to_schema_1(worker):
    """What a 0.1 jellybear.db lacks: the queue table, failed_item's name and library, and
    schema 3's Kodi database key."""
    to_schema_2(worker)
    for sql in ("DROP TABLE queued_user_data", "DROP INDEX failed_item_library",
                "ALTER TABLE failed_item DROP COLUMN name",
                "ALTER TABLE failed_item DROP COLUMN library_id",
                "UPDATE meta SET value='1' WHERE key='schema_version'"):
        jellybear_db(worker, sql)


def _schema(worker):
    db = worker.addon_data + "/jellybear.db"
    version = read_db(db, "SELECT value FROM meta WHERE key='schema_version'")[0][0]
    columns = {r[1] for r in read_db(db, "PRAGMA table_info(failed_item)")}
    tables = {r[0] for r in read_db(db, "SELECT name FROM sqlite_master WHERE type='table'")}
    return version, columns, tables


def test_v1_profile_is_migrated(worker, kdev, two_connections):
    conns = sorted(two_connections.values())
    items = {cid: _item_map(worker, cid) for cid, _ in conns}
    movies = set(ours(worker, "movie"))

    def edit():
        _to_schema_1(worker)
        assert _schema(worker)[0] == "1"
    restart_kodi(worker, kdev, edit)

    version, columns, tables = _schema(worker)
    assert version == "4"
    assert {"name", "library_id"} <= columns
    assert "queued_user_data" in tables
    assert sorted(connections(worker).values()) == conns
    assert {cid: _item_map(worker, cid) for cid, _ in conns} == items
    assert set(ours(worker, "movie")) == movies


# removing a connection


FOREIGN = {
    "movie": "SELECT idMovie, c00, idFile FROM movie",
    "tvshow": "SELECT idShow, c00, NULL FROM tvshow",
    "episode": "SELECT idEpisode, c00, idFile FROM episode",
}


def _foreign_rows(worker):
    mine = {(t, i) for t, i in read_db(worker.addon_data + "/jellybear.db",
                                       "SELECT kodi_type, kodi_id FROM item_map")}
    return {kind: {r for r in read_db(worker.video_db, sql) if (kind, r[0]) not in mine}
            for kind, sql in FOREIGN.items()}


def _open_manage(worker, kdev):
    kdev("builtin", "RunPlugin(%s?action=setup)" % ROOT)


def _close_select(worker):
    active = "Window.IsActive(selectdialog)"
    wait_for(lambda: worker.rpc("XBMC.GetInfoBooleans", {"booleans": [active]})[active], 10,
             "select dialog", interval=0.3)
    shown = dialog_labels(worker)
    worker.rpc("Input.Back")

    def closed():
        # the menu under it is a select dialog too and can open before a poll sees the gap
        if not worker.rpc("XBMC.GetInfoBooleans", {"booleans": [active]})[active]:
            return True
        return dialog_labels(worker) not in ([], shown)
    wait_for(closed, 10, "select dialog closed", interval=0.3)


def test_remove_connection_from_the_manage_dialog(worker, kdev, two_connections, stopped):
    tester_cid = two_connections["tester"][0]
    nopass_cid, nopass_device = two_connections["nopass"]
    token = secrets(worker)[nopass_cid]["token"]
    foreign = _foreign_rows(worker)
    movies = set(ours(worker, "movie"))

    # playing holds the removal back (gate)
    play(worker, {"movieid": ours(worker, "movie")["Kdev Alpha"]["movieid"]})
    try:
        _open_manage(worker, kdev)
        pick_in_dialog(worker, "(nopass)")
        pick_in_dialog(worker, label(worker, REMOVE_CONNECTION))
        confirm_yes(worker)
        _close_select(worker)       # manage shows the list again; closing it tells the service
        time.sleep(10)
        assert _our_episodes(worker), "removed while a video played"
    finally:
        close_dialogs(kdev, worker)
        stop(worker)

    wait_for(lambda: not _our_episodes(worker), 30, "episodes of nopass removed", interval=1)
    assert set(ours(worker, "movie")) == movies
    wait_for(lambda: "nopass" not in connections(worker), 10, "connection row removed")
    assert nopass_cid not in secrets(worker)
    assert not _item_map(worker, nopass_cid)
    assert _item_map(worker, tester_cid)
    # signed out: the token is gone on the server
    wait_for(lambda: _session_token_ok(worker, nopass_device, token) == 401, 10,
             "token of nopass revoked")
    assert _foreign_rows(worker) == foreign


def test_orphan_connection_rows_removed_at_start(worker, kdev, two_connections):
    nopass_cid = two_connections["nopass"][0]
    assert _our_episodes(worker)
    restart_kodi(worker, kdev, lambda: jellybear_db(
        worker, "DELETE FROM connection WHERE id=?", (nopass_cid,)))
    wait_for(lambda: not _our_episodes(worker), 30, "episodes of the orphan removed",
             interval=1)
    assert not _item_map(worker, nopass_cid)
    assert nopass_cid not in secrets(worker)
    assert {"Kdev Alpha", "Kdev Beta"} <= set(ours(worker, "movie"))


# libraries


def test_library_switched_off_is_removed(worker, kdev, two_connections):
    episodes = len(_our_episodes(worker))

    def movies_entry():
        return next((e for e in dialog_labels(worker) if e.startswith("Movies: ")), None)

    def toggle_movies(until):
        """Press Movies (sync goes to browse, browse to off, off to sync) until it shows
        ``until``, at most three times."""
        _open_manage(worker, kdev)
        pick_in_dialog(worker, "(tester)")
        pick_in_dialog(worker, label(worker, LIBRARIES_ENTRY))
        wanted = "Movies: %s" % label(worker, until)
        for _ in range(3):
            shown = wait_for(movies_entry, 10, "Movies in the library dialog", interval=0.5)
            if shown == wanted:
                break
            pick_in_dialog(worker, shown)
            wait_for(lambda: movies_entry() not in (None, shown), 10, "Movies moved on",
                     interval=0.3)
        assert movies_entry() == wanted
        pick_in_dialog(worker, label(worker, DONE))
        _close_select(worker)       # the connection's menu
        _close_select(worker)       # manage
    try:
        toggle_movies(LIB_OFF)
        wait_for(lambda: not ours(worker, "movie"), 30, "movies removed", interval=1)
        assert len(_our_episodes(worker)) == episodes
    finally:
        close_dialogs(kdev, worker)
        if not ours(worker, "movie"):
            toggle_movies(LIB_SYNC)
    wait_for(lambda: {"Kdev Alpha", "Kdev Beta"} <= set(ours(worker, "movie")), 120,
             "movies synced again", interval=1)


# context menu


def _favorite(worker, name):
    item = worker.seed["items"][name]
    return worker.jf("GET", "/UserItems/%s/UserData?userId=%s" % (item, worker.user_id))[
        "IsFavorite"]


def _movie_menu(worker, kdev, movie, title=None):
    focus_in_videos(worker, kdev, library_filter("movies", title or movie["title"]),
                    movie["movieid"])
    wanted = label(worker, TITLE_ENTRY)
    choose(worker, kdev, context_menu(worker, wanted), wanted)


def test_context_menu_favorite_reaches_server(worker, kdev, two_connections):
    alpha = ours(worker, "movie")["Kdev Alpha"]
    item = worker.seed["items"]["Kdev Alpha"]
    worker.jf("DELETE", "/UserFavoriteItems/%s?userId=%s" % (item, worker.user_id))
    try:
        _movie_menu(worker, kdev, alpha)
        pick_in_dialog(worker, label(worker, FAVORITE_ADD))
        wait_for(lambda: _favorite(worker, "Kdev Alpha"), 5, "favourite on the server")
        close_dialogs(kdev, worker)
        _movie_menu(worker, kdev, alpha)
        pick_in_dialog(worker, label(worker, FAVORITE_REMOVE))
        wait_for(lambda: not _favorite(worker, "Kdev Alpha"), 5, "favourite removed")
    finally:
        close_dialogs(kdev, worker)
        worker.jf("DELETE", "/UserFavoriteItems/%s?userId=%s" % (item, worker.user_id))


@pytest.fixture
def seasons_listed(worker):
    """Kodi skips the season level of a show with one season unless told not to."""
    key = "videolibrary.flattentvshows"
    before = worker.rpc("Settings.GetSettingValue", {"setting": key})["value"]
    worker.rpc("Settings.SetSettingValue", {"setting": key, "value": 0})
    yield
    worker.rpc("Settings.SetSettingValue", {"setting": key, "value": before})


@pytest.mark.parametrize("kind", ["movie", "tvshow", "season", "episode"])
def test_context_menu_entry_on_each_type(worker, kdev, two_connections, seasons_listed, kind):
    """The entry shows on our movies, shows, seasons and episodes, and its list opens."""
    show = next(s for s in worker.rpc("VideoLibrary.GetTVShows", {
        "properties": ["file", "title"]})["tvshows"]
        if s["title"] == "Kdev Show" and s["file"].startswith(OURS))
    if kind == "movie":
        path, dbid = library_filter("movies", "Kdev Alpha"), ours(worker, "movie")[
            "Kdev Alpha"]["movieid"]
    elif kind == "tvshow":
        path, dbid = library_filter("tvshows", "Kdev Show"), show["tvshowid"]
    elif kind == "season":
        season = worker.rpc("VideoLibrary.GetSeasons", {"tvshowid": show["tvshowid"]})[
            "seasons"][0]
        path, dbid = "videodb://tvshows/titles/%d/" % show["tvshowid"], season["seasonid"]
    else:
        episode = worker.rpc("VideoLibrary.GetEpisodes", {
            "tvshowid": show["tvshowid"], "properties": ["season"]})["episodes"][0]
        path = "videodb://tvshows/titles/%d/%d/" % (show["tvshowid"], episode["season"])
        dbid = episode["episodeid"]
    wanted = label(worker, TITLE_ENTRY)
    try:
        focus_in_videos(worker, kdev, path, dbid)
        choose(worker, kdev, context_menu(worker, wanted), wanted)
        # the list ends with the refresh, whatever the title offers before it
        def last():
            count = worker.rpc("XBMC.GetInfoLabels", {"labels": ["Container(3).NumItems"]})[
                "Container(3).NumItems"]
            key = "Container(3).ListItemAbsolute(%d).Label" % (int(count or 0) - 1)
            return worker.rpc("XBMC.GetInfoLabels", {"labels": [key]})[key]
        wait_for(lambda: last() == label(worker, REFRESH), 10, "the entry's list")
    finally:
        close_dialogs(kdev, worker)


def test_context_menu_refresh_rewrites_the_title(worker, kdev, two_connections):
    alpha = ours(worker, "movie")["Kdev Alpha"]
    worker.rpc("VideoLibrary.SetMovieDetails", {"movieid": alpha["movieid"], "title": "Local"})

    def title():
        return worker.rpc("VideoLibrary.GetMovieDetails", {
            "movieid": alpha["movieid"], "properties": ["title"]})["moviedetails"]["title"]
    try:
        assert title() == "Local"
        _movie_menu(worker, kdev, alpha, title="Local")
        pick_in_dialog(worker, label(worker, REFRESH))
        wait_for(lambda: title() == "Kdev Alpha", 15, "title from the server", interval=0.5)
    finally:
        close_dialogs(kdev, worker)
        if title() != "Kdev Alpha":
            worker.rpc("VideoLibrary.SetMovieDetails", {"movieid": alpha["movieid"],
                                                        "title": "Kdev Alpha"})


# the error line


def _failed(worker):
    return read_db(worker.addon_data + "/jellybear.db",
                   "SELECT item_id, tries FROM failed_item")


def test_error_line_and_retry(worker, kdev, two_connections, via_faultproxy):
    """A movie keeps failing (the proxy fails its fetch, so the retry at start fails too)
    until the fault is gone; then the line's retry brings it back.

    The Matrix, not Kdev Beta: the catch-up's delta looks 5 min back from its watermark
    (sync_plan.SAFETY) and would write Beta, which earlier tests change on the server."""
    tester_cid = two_connections["tester"][0]
    title = "The Matrix"
    item = worker.seed["items"][title]
    movies = worker.seed["libraries"]["Movies"]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    def edit():
        jellybear_db(worker, "DELETE FROM item_map WHERE connection_id=? AND item_id=?",
                     (tester_cid, item))
        jellybear_db(worker, "INSERT INTO failed_item(connection_id, item_id, error, tries,"
                     " last_try, name, library_id) VALUES(?,?,?,?,?,?,?)",
                     (tester_cid, item, "e2e", 3, now, title, movies))
    kdev("fault", "add", "Ids=[^&]*%s" % item)
    restart_kodi(worker, kdev, edit)

    line = label(worker, FAILED_LINE).format(count=1)
    root = worker.rpc("Files.GetDirectory", {"directory": ROOT})
    assert line in [f["label"] for f in root.get("files", [])], (root, _failed(worker))
    assert title not in ours(worker, "movie")
    kdev("fault", "clear")
    try:
        kdev("builtin", "RunPlugin(%s?action=retry)" % ROOT)
        confirm_yes(worker)
    finally:
        close_dialogs(kdev, worker)
    wait_for(lambda: not _failed(worker), 20, "failures retried", interval=0.5)
    assert item in {i for i, _, _ in _item_map(worker, tester_cid)}
    assert title in ours(worker, "movie")
    root = worker.rpc("Files.GetDirectory", {"directory": ROOT})
    assert line not in [f["label"] for f in root.get("files", [])]


# play state kept through an outage


def test_reset_while_server_down_is_sent_later(worker, kdev, two_connections, via_faultproxy):
    alpha = wait_for(lambda: ours(worker, "movie").get("Kdev Alpha"), 30, "Kdev Alpha")
    item = worker.seed["items"]["Kdev Alpha"]
    worker.jf("DELETE", "/UserPlayedItems/%s?userId=%s" % (item, worker.user_id))
    seconds = 200 + int(time.time()) % 100
    worker.jf("POST", "/UserItems/%s/UserData?userId=%s" % (item, worker.user_id),
              {"PlaybackPositionTicks": seconds * TICKS})

    def kodi_resume():
        return worker.rpc("VideoLibrary.GetMovieDetails", {
            "movieid": alpha["movieid"], "properties": ["resume"]})["moviedetails"]["resume"]
    wait_for(lambda: kodi_resume()["position"] == seconds, 10, "server resume in Kodi",
             interval=0.5)
    past_own_playback()

    kdev("fault", "add", ".", "--drop")         # the websocket stays: it is piped through
    try:
        reset_resume_from_menu(worker, kdev, alpha)
        wait_for(lambda: read_db(worker.addon_data + "/jellybear.db",
                                 "SELECT item_id FROM queued_user_data"), 30,
                 "reset queued", interval=0.5)
        assert worker.userdata("Kdev Alpha")["PositionSeconds"] == seconds
    finally:
        kdev("fault", "clear")
    wait_for(lambda: worker.userdata("Kdev Alpha")["PositionSeconds"] == 0, 150,
             "reset sent once the server is back", interval=2)
    assert worker.userdata("Kdev Alpha")["Played"] is False
    assert kodi_resume()["position"] == 0


# artwork


def _our_art(worker):
    mine = set(read_db(worker.addon_data + "/jellybear.db",
                       "SELECT kodi_type, kodi_id FROM item_map"))
    art = read_db(worker.video_db, "SELECT media_type, media_id, type, url FROM art")
    return [(t, url) for media_type, media_id, t, url in art
            if (media_type, media_id) in mine and "maxWidth=" in url]


def _art_key(worker):
    return read_db(worker.addon_data + "/jellybear.db",
                   "SELECT value FROM meta WHERE key='art_key'")[0][0]


def _widths(urls):
    return sorted({re.search(r"maxWidth=(\d+)", url).group(1) for _, url in urls})


@pytest.fixture
def alpha_poster(worker, kdev, two_connections):
    """The seeded media have no images: Kdev Alpha gets a poster for the test."""
    item = worker.seed["items"]["Kdev Alpha"]
    url = "%s/Items/%s/Images/Primary" % (worker.jellyfin, item)
    auth = {"Authorization": 'MediaBrowser Token="%s"' % worker.seed["admin"]["api_key"]}
    icon = os.path.join(os.path.dirname(__file__), "..", "..", "plugin.video.jellybear",
                        "icon.png")
    with open(icon, "rb") as f:
        answer = requests.post(url, data=base64.b64encode(f.read()),
                               headers=dict(auth, **{"Content-Type": "image/png"}), timeout=30)
    assert answer.status_code == 204, answer.status_code
    try:
        # Jellyfin announces it after LibraryUpdateDuration (the seed sets 2 s)
        wait_for(lambda: _our_art(worker), 90, "poster in our rows", interval=1)
        # the catch-up at a start writes what changed since its watermark: let one start
        # take the poster, so the next one leaves Kdev Alpha's rows to the rewrite
        restart_kodi(worker, kdev)
        yield
    finally:
        requests.delete(url, headers=auth, timeout=30)


def test_artwork_widths_rewritten_in_idle(worker, kdev, alpha_poster):
    before = sorted(_our_art(worker))
    assert before and "1" not in _widths(before)
    poster = next(re.search(r"maxWidth=(\d+)", url).group(1) for kind, url in before
                  if kind == "poster")

    def edit():
        import sqlite3
        jellybear_db(worker, "UPDATE meta SET value='p1-t1-f1-l1' WHERE key='art_key'")
        mine = jellybear_db(worker, "SELECT kodi_type, kodi_id FROM item_map")
        con = sqlite3.connect(worker.video_db)
        try:
            for kodi_type, kodi_id in mine:
                for art_id, url in con.execute(
                        "SELECT art_id, url FROM art WHERE media_type=? AND media_id=?",
                        (kodi_type, kodi_id)).fetchall():
                    con.execute("UPDATE art SET url=? WHERE art_id=?",
                                (re.sub(r"maxWidth=\d+", "maxWidth=1", url), art_id))
            con.commit()
        finally:
            con.close()
    restart_kodi(worker, kdev, edit)
    assert _widths(_our_art(worker)) == ["1"]

    kdev("builtin", "ActivateScreensaver")
    try:
        wait_for(lambda: sorted(_our_art(worker)) == before, 60, "art sizes rewritten",
                 interval=1)
        key = wait_for(lambda: (lambda k: k if k != "p1-t1-f1-l1" else None)(
            _art_key(worker)), 10, "the new key stored")
        assert key.startswith("p%s-" % poster)
    finally:
        worker.rpc("Input.ExecuteAction", {"action": "noop"})
