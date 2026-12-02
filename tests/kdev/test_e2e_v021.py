"""Jellybear 0.2.1 end to end in a kodi-dev worker: a collection made after the first sync,
a profile of 0.2 migrated, Kodi's library clean, a series the server fails in a first sync.

Run on one worker at a time (``KDEV_INSTANCE``), seeded with
``tools/kdev_seed.py --add tester:Movies --add nopass:Shows``.
"""
import time

import pytest

from kdev_helpers import (OURS, connections, jellybear_db, log_offset, log_since, ours, read_db,
                          restart_kodi, seed_connection, set_server_url, to_schema_2, wait_for)

FAULTPROXY = "http://faultproxy:8096"     # conftest.FAULTPROXY

pytestmark = pytest.mark.kdev


def _kodi_set(worker, cid, item_id):
    """The Kodi set id Jellybear mapped the collection to, or None."""
    rows = read_db(worker.addon_data + "/jellybear.db",
                   "SELECT kodi_id FROM item_map WHERE connection_id=? AND item_id=?"
                   " AND kodi_type='set'", (cid, item_id))
    return rows[0][0] if rows else None


def _set_titles(worker):
    answer = worker.rpc("VideoLibrary.GetMovieSets", {"properties": ["title"]})
    return {s["title"] for s in answer.get("sets", [])}


def test_a_collection_made_after_the_first_sync_arrives_at_the_catch_up(worker, kdev):
    """Made while Kodi is gone, so no live event brings it: only the start's catch-up,
    which asks for collections in a call of their own."""
    tester = connections(worker)["tester"][0]
    alpha = worker.seed["items"]["Kdev Alpha"]
    wait_for(lambda: "Kdev Alpha" in ours(worker, "movie"), 120, "Kdev Alpha synced",
             interval=1)
    name = "Kdev Collection %d" % (int(time.time()) % 100000)
    made = {}

    def create():
        made.update(worker.jf("POST", "/Collections?name=%s&ids=%s"
                              % (name.replace(" ", "%20"), alpha)))
    try:
        restart_kodi(worker, kdev, create)
        kodi_id = wait_for(lambda: _kodi_set(worker, tester, made["Id"]), 90,
                           "collection mapped", interval=1)
        assert name in _set_titles(worker)
        details = worker.rpc("VideoLibrary.GetMovieSetDetails", {
            "setid": kodi_id, "movies": {"properties": ["title"]}})["setdetails"]
        assert [m["title"] for m in details["movies"]] == ["Kdev Alpha"]
    finally:
        if made.get("Id"):
            worker.jf("DELETE", "/Items/%s" % made["Id"])
    wait_for(lambda: name not in _set_titles(worker), 90, "collection removed again",
             interval=1)


def _our_episodes(worker):
    answer = worker.rpc("VideoLibrary.GetEpisodes", {"properties": ["file", "showtitle"]})
    return {(e["showtitle"], e["label"]) for e in answer.get("episodes", [])
            if e["file"].startswith(OURS)}


def _item_map(worker):
    return set(read_db(worker.addon_data + "/jellybear.db",
                       "SELECT connection_id, item_id, kodi_type, kodi_id FROM item_map"))


def _schema(worker):
    db = worker.addon_data + "/jellybear.db"
    version = read_db(db, "SELECT value FROM meta WHERE key='schema_version'")[0][0]
    item_map = {r[1] for r in read_db(db, "PRAGMA table_info(item_map)")}
    shared = {r[1] for r in read_db(db, "PRAGMA table_info(shared_row)")}
    return version, item_map, shared


def _watermarks(worker):
    """The libraries with a finished first sync: their moment moves at every catch-up."""
    return set(read_db(worker.addon_data + "/jellybear.db",
                       "SELECT connection_id, library_id FROM watermark"))


@pytest.fixture
def synced(worker, kdev):
    """tester on Movies and nopass on Shows, both synced."""
    if "nopass" not in connections(worker):
        restart_kodi(worker, kdev, lambda: seed_connection(worker, "nopass", "Shows"))
    wait_for(lambda: {"Kdev Alpha", "Kdev Beta"} <= set(ours(worker, "movie")), 120,
             "movies of tester synced", interval=1)
    wait_for(lambda: len(_our_episodes(worker)) == _server_episodes(worker), 120,
             "episodes of nopass synced", interval=1)
    return connections(worker)


def _server_episodes(worker):
    return worker.jf("GET", "/Items?ParentId=%s&Recursive=true&IncludeItemTypes=Episode"
                     "&Limit=0" % worker.seed["libraries"]["Shows"])["TotalRecordCount"]


# migration


def test_v2_profile_is_migrated(worker, kdev, synced):
    """A 0.2 jellybear.db (schema 2) becomes schema 4 at the start, with every item kept."""
    items = _item_map(worker)
    shared = set(read_db(worker.addon_data + "/jellybear.db",
                         "SELECT kodi_table, row_id, name FROM shared_row"))
    movies, episodes = set(ours(worker, "movie")), _our_episodes(worker)
    watermarks = _watermarks(worker)
    assert watermarks

    def edit():
        to_schema_2(worker)
        assert _schema(worker)[0] == "2" and "kodi_db" not in _schema(worker)[1]
    restart_kodi(worker, kdev, edit)

    version, item_map, shared_row = _schema(worker)
    assert version == "4"
    assert "kodi_db" in item_map and "kodi_db" in shared_row
    assert _item_map(worker) == items
    assert set(read_db(worker.addon_data + "/jellybear.db",
                       "SELECT kodi_db FROM item_map")) == {("video",)}
    assert set(read_db(worker.addon_data + "/jellybear.db",
                       "SELECT kodi_table, row_id, name FROM shared_row")) == shared
    assert connections(worker) == synced
    # no sync from scratch: the rows stay what they were while the catch-up runs
    time.sleep(10)
    assert _item_map(worker) == items
    # kept through the migration, so the start runs a catch-up, not a first sync
    assert _watermarks(worker) == watermarks
    log = log_since(worker, 0)
    assert "catch-up (start)" in log and "has no finished first sync" not in log
    assert set(ours(worker, "movie")) == movies and _our_episodes(worker) == episodes


# Kodi's library clean


def test_kodi_library_clean_keeps_our_titles(worker, synced):
    """Kodi cannot look at a plugin path; the movies' parent path and the repair after
    OnCleanFinished keep Jellybear's titles in the library (or bring them back)."""
    movies, episodes = set(ours(worker, "movie")), _our_episodes(worker)
    shows = set(ours(worker, "tvshow"))
    assert movies and episodes and shows
    offset = log_offset(worker)
    worker.rpc("VideoLibrary.Clean", {"showdialogs": False})
    # the call returns at once; Kodi cleans in the background
    wait_for(lambda: "Cleaning videodatabase done" in log_since(worker, offset), 60,
             "Kodi's clean finished", interval=1)
    wait_for(lambda: set(ours(worker, "movie")) == movies and _our_episodes(worker) == episodes
             and set(ours(worker, "tvshow")) == shows, 60, "our titles after the clean",
             interval=1)
    time.sleep(5)       # the clean may still be running: the titles stay
    assert set(ours(worker, "movie")) == movies and _our_episodes(worker) == episodes


# one series the server fails


def test_a_series_the_server_fails_does_not_stop_the_first_sync(worker, kdev, synced,
                                                                 via_faultproxy):
    """nopass signs in afresh (a first sync) while the server fails Kdev Show's episode
    listing: the series is recorded as failed, the first sync goes on and ends (Breaking
    Bad, the watermark), and the catch-up right after it brings Kdev Show by id."""
    shows = worker.seed["libraries"]["Shows"]
    series = {i["Name"]: i["Id"] for i in worker.jf(
        "GET", "/Items?ParentId=%s&Recursive=true&IncludeItemTypes=Series" % shows)["Items"]}
    failing = series["Kdev Show"]
    old = synced["nopass"][0]

    restart_kodi(worker, kdev, lambda: jellybear_db(       # the old rows go as an orphan's
        worker, "DELETE FROM connection WHERE id=?", (old,)))
    wait_for(lambda: not _our_episodes(worker), 60, "episodes of the old nopass removed",
             interval=1)

    kdev("fault", "add", "/Shows/%s/Episodes" % failing)

    def add_again():
        seed_connection(worker, "nopass", "Shows")
        set_server_url(worker, FAULTPROXY)
    restart_kodi(worker, kdev, add_again)
    new = connections(worker)["nopass"][0]
    assert new != old
    wait_for(lambda: "item %s failed: 500" % failing in log_since(worker, 0), 60,
             "Kdev Show failed in the first sync", interval=1)
    wait_for(lambda: read_db(worker.addon_data + "/jellybear.db",
                             "SELECT 1 FROM watermark WHERE connection_id=? AND library_id=?",
                             (new, shows)), 60, "first sync of Shows finished", interval=1)
    wait_for(lambda: len(_our_episodes(worker)) == _server_episodes(worker), 60,
             "every episode synced, Kdev Show's by id", interval=1)
    assert {s for s, _ in _our_episodes(worker)} == {"Breaking Bad", "Kdev Show"}
    assert {"Kdev Alpha", "Kdev Beta"} <= set(ours(worker, "movie"))
    assert not read_db(worker.addon_data + "/jellybear.db", "SELECT * FROM failed_item")
