"""Jellybear end to end in a kodi-dev worker: sync, playback, reporting, live changes.

Run on one worker at a time (``KDEV_INSTANCE``), seeded with tools/kdev_seed.py.
"""
import json
import re
import time

import pytest

from kdev_helpers import (OURS, log_offset, log_since, ours, past_own_playback, play, position,
                          probe_playing_item, read_db, reset_resume_from_menu, restart_kodi,
                          seek, stop, wait_for)

pytestmark = pytest.mark.kdev

TICKS = 10_000_000


def _item_id(worker, name):
    return worker.seed["items"][name]


def _movie(worker, title):
    return wait_for(lambda: ours(worker, "movie").get(title), 30, "our movie %s" % title)


# sync


def test_movies_and_episodes_synced(worker):
    # a fresh seed starts from an empty library: the first sync runs at Kodi's start
    wait_for(lambda: "Kdev Show" in ours(worker, "tvshow")
             and {"Kdev Alpha", "Kdev Beta"} <= set(ours(worker, "movie")), 120,
             "first sync", interval=1)
    movies = ours(worker, "movie")
    for m in movies.values():
        assert re.match(r"\Aplugin://plugin\.video\.jellybear/play/[0-9a-f]{32}/movie/[0-9a-f]{32}\Z",
                        m["file"]), m["file"]
    show = ours(worker, "tvshow")["Kdev Show"]
    episodes = worker.rpc("VideoLibrary.GetEpisodes", {"tvshowid": show["tvshowid"],
                                                       "properties": ["file", "title"]})
    assert len(episodes["episodes"]) == 3
    assert all(e["file"].startswith(OURS) for e in episodes["episodes"])


def _our_ids(worker, kodi_type):
    return {r[0] for r in read_db(worker.addon_data + "/jellybear.db",
                                  "SELECT kodi_id FROM item_map WHERE kodi_type=?",
                                  (kodi_type,))}


FOREIGN = {
    "movie": "SELECT idMovie, c00, idFile FROM movie",
    "tvshow": "SELECT idShow, c00, NULL FROM tvshow",
    "episode": "SELECT idEpisode, c00, idFile FROM episode",
}


def test_foreign_rows_of_other_addons_intact(worker):
    for kodi_type, sql in FOREIGN.items():
        mine = _our_ids(worker, kodi_type)
        assert mine, kodi_type
        before = set(read_db(worker.template_db, sql))
        now = {r for r in read_db(worker.video_db, sql) if r[0] not in mine}
        assert now == before, kodi_type
        assert not mine & {r[0] for r in before}, kodi_type
    paths = "SELECT idPath, strPath FROM path WHERE strPath LIKE 'plugin://plugin.video.jelly%'"
    foreign_paths = {r for r in read_db(worker.template_db, paths)}
    # another Jelly add-on's paths (Jellyfin for Kodi, JellyCon), whichever the template has
    assert foreign_paths and not any(OURS in p for _, p in foreign_paths)
    assert foreign_paths <= set(read_db(worker.video_db, paths))


# playback


def _jellybear_sessions(worker):
    return [s for s in worker.jf("GET", "/Sessions") if s.get("Client") == "Jellybear"]


def test_play_starts_and_reports(worker, kdev, stopped):
    alpha = _movie(worker, "Kdev Alpha")
    started = time.monotonic()
    play(worker, {"movieid": alpha["movieid"]})

    def now_playing():
        return [s["NowPlayingItem"]["Id"] for s in _jellybear_sessions(worker)
                if s.get("NowPlayingItem")]
    assert _item_id(worker, "Kdev Alpha") in wait_for(now_playing, 10, "NowPlayingItem")
    assert time.monotonic() - started < 40

    seen = probe_playing_item(worker, kdev)
    assert seen["jellybear.path"] == alpha["file"]
    session = json.loads(seen["jellybear.session"])
    assert session, seen


def test_stop_writes_resume_to_server(worker, stopped):
    alpha = _movie(worker, "Kdev Alpha")
    play(worker, {"movieid": alpha["movieid"]})
    seek(worker, 120)
    wait_for(lambda: position(worker) >= 100, 30, "seek to 120 s")
    time.sleep(2)
    stop(worker)

    def resumed():
        pos = worker.userdata("Kdev Alpha")["PositionSeconds"]
        return pos if 90 <= pos <= 150 else None
    wait_for(resumed, 10, "resume position on the server", interval=0.5)


def test_server_change_visible_within_10s(worker):
    beta = _movie(worker, "Kdev Beta")
    item = _item_id(worker, "Kdev Beta")
    query = "/UserPlayedItems/%s?userId=%s" % (item, worker.user_id)

    def playcount():
        return worker.rpc("VideoLibrary.GetMovieDetails", {
            "movieid": beta["movieid"], "properties": ["playcount"]})["moviedetails"]["playcount"]

    worker.jf("DELETE", query)
    wait_for(lambda: playcount() == 0, 10, "unplayed in Kodi", interval=0.5)
    started = time.monotonic()
    worker.jf("POST", query)
    wait_for(lambda: playcount() >= 1, 10, "played in Kodi", interval=0.5)
    print("server change visible after %.1f s" % (time.monotonic() - started))


def test_play_state_changed_while_kodi_was_off_arrives_at_the_start(worker, kdev):
    """Played on another client while Kodi is gone: the start's catch-up brings it (the
    websocket was not there to tell). Jellyfin 12 does not filter minDateLastSavedForUser
    by the play state, so 0.3.2 never saw it."""
    beta = _movie(worker, "Kdev Beta")
    query = "/UserPlayedItems/%s?userId=%s" % (_item_id(worker, "Kdev Beta"), worker.user_id)

    def playcount():
        return worker.rpc("VideoLibrary.GetMovieDetails", {
            "movieid": beta["movieid"], "properties": ["playcount"]})["moviedetails"]["playcount"]

    worker.jf("DELETE", query)
    wait_for(lambda: playcount() == 0, 10, "unplayed in Kodi", interval=0.5)
    try:
        restart_kodi(worker, kdev, lambda: worker.jf("POST", query))
        wait_for(lambda: playcount() >= 1, 30, "played in Kodi after the start", interval=0.5)
    finally:
        worker.jf("DELETE", query)


def test_resume_reset_in_kodi_reaches_server(worker, kdev):
    """Kodi's "Reset resume position" reaches the server within 5 s and stays unplayed."""
    alpha = _movie(worker, "Kdev Alpha")
    item = _item_id(worker, "Kdev Alpha")
    worker.jf("DELETE", "/UserPlayedItems/%s?userId=%s" % (item, worker.user_id))
    seconds = 200 + int(time.time()) % 100  # a new value each run: an unchanged one is no event
    worker.jf("POST", "/UserItems/%s/UserData?userId=%s" % (item, worker.user_id),
              {"PlaybackPositionTicks": seconds * TICKS})

    def kodi_resume():
        return worker.rpc("VideoLibrary.GetMovieDetails", {
            "movieid": alpha["movieid"], "properties": ["resume"]})["moviedetails"]["resume"]
    wait_for(lambda: kodi_resume()["position"] == seconds, 10, "server resume in Kodi",
             interval=0.5)
    past_own_playback()

    reset_resume_from_menu(worker, kdev, alpha)
    wait_for(lambda: worker.userdata("Kdev Alpha")["PositionSeconds"] == 0, 5,
             "resume reset on the server", interval=0.25)
    assert worker.userdata("Kdev Alpha")["Played"] is False


# widgets

SCAN_DIR = "special://profile/addon_data/plugin.video.jellybear/no-such-dir/"
OUR_SCAN = "directory '%s' does not exist" % SCAN_DIR


def test_widgets_refresh_without_source_scan(worker):
    beta = _movie(worker, "Kdev Beta")
    item = _item_id(worker, "Kdev Beta")
    dto = worker.jf("GET", "/Items/%s?userId=%s" % (item, worker.user_id))
    old = dto.get("Overview") or ""
    new = "Jellybear e2e %d" % time.time()
    offset = log_offset(worker)
    worker.jf("POST", "/Items/%s" % item, dict(dto, Overview=new))
    try:
        def plot():
            return worker.rpc("VideoLibrary.GetMovieDetails", {
                "movieid": beta["movieid"], "properties": ["plot"]})["moviedetails"]["plot"]
        # Jellyfin holds LibraryChanged for LibraryUpdateDuration (the seed sets 2 s), restarted
        # by every further change
        wait_for(lambda: plot() == new, 45, "changed plot in Kodi", interval=0.5)
        wait_for(lambda: OUR_SCAN in log_since(worker, offset), 10, "our scan", interval=0.5)
        wait_for(lambda: "VideoInfoScanner: Finished scan" in log_since(worker, offset)
                 .split(OUR_SCAN, 1)[1], 10, "scan finished (OnScanFinished)", interval=0.5)
        # a scan of a source logs its directories; Jellyfin for Kodi's own UpdateLibrary(video)
        # at its start has none here
        log = log_since(worker, offset)
        assert not re.search(r"VideoInfoScanner: (Skipping|Scanning|Rescanning) dir", log)
        missing = re.findall(r"directory '([^']*)' does not exist", log)
        assert missing and set(missing) == {SCAN_DIR}, missing
    finally:
        worker.jf("POST", "/Items/%s" % item, dict(dto, Overview=old))


# segments: the canned answer needs the add-on behind the fault proxy (conftest)


def _home_property(worker, name):
    label = "Window(10000).Property(%s)" % name
    return worker.rpc("XBMC.GetInfoLabels", {"labels": [label]})[label]


def test_segments_published(worker, kdev, via_faultproxy):
    alpha = _movie(worker, "Kdev Alpha")
    item = _item_id(worker, "Kdev Alpha")
    body = {"Items": [{"Id": "0" * 32, "ItemId": item, "Type": "Intro",
                       "StartTicks": 5 * TICKS, "EndTicks": 65 * TICKS}],
            "TotalRecordCount": 1, "StartIndex": 0}
    kdev("fault", "add", "/MediaSegments/", "--body", json.dumps(body))
    play(worker, {"movieid": alpha["movieid"]})
    wait_for(lambda: _home_property(worker, "segments.intro.start") == "5", 10,
             "segments.intro.start")
    assert _home_property(worker, "segments.intro.end") == "65"
    assert _home_property(worker, "segments.item") == item
    assert _home_property(worker, "segments.provider") == "plugin.video.jellybear"
    assert "/MediaSegments/" in kdev("fault", "show")
