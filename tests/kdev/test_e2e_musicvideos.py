"""Jellybear's music videos end to end in a kodi-dev worker: the rows, playback and resume,
play state both ways, the context menu, a library switched off, Kodi's library clean.

Run on one worker at a time (``KDEV_INSTANCE``), seeded with the "Music Videos" library of
``tools/kdev_musicvideos.py`` and
``tools/kdev_seed.py --add "tester:Movies,Music Videos" --add nopass:Shows``.

Kodi's library clean (test_musicvideos_survive_kodi_clean) removes the template's foreign
plugin movies, which test_e2e.py compares against: run test_e2e.py before this file, or
re-seed after it.
"""
import json
import time

import pytest

from kdev_helpers import (choose, close_dialogs, context_menu, jellybear_db, label, log_offset,
                          log_since, ours, past_own_playback, pick_in_dialog, play, position,
                          restart_kodi, seek, stop, wait_for)
from musicvideo_helpers import (LIBRARY, clip_ids, diff, focus_musicvideo, mapped,
                                musicvideo_details, musicvideo_links, musicvideo_row,
                                our_musicvideos, reset_resume_of_musicvideo, videoversions)

pytestmark = pytest.mark.kdev

TICKS = 10_000_000
CLIPS = {"Kdev Clip One", "Kdev Clip Two", "Kdev Clip Three"}
# strings.po ids
TITLE_ENTRY, FAVORITE_ADD = 32190, 32191


@pytest.fixture
def synced(worker):
    """Our three music videos and tester's movies are in Kodi."""
    wait_for(lambda: set(our_musicvideos(worker)) == CLIPS, 120, "music videos synced",
             interval=1)
    wait_for(lambda: {"Kdev Alpha", "Kdev Beta"} <= set(ours(worker, "movie")), 120,
             "movies synced", interval=1)
    return our_musicvideos(worker)


def test_musicvideos_synced(worker, synced):
    assert synced["Kdev Clip Two"]["artist"] == ["Neon Drift", "Kaito Mori"]
    assert synced["Kdev Clip One"]["album"] == "Afterglow Avenue"
    one = musicvideo_row(worker, synced["Kdev Clip One"]["musicvideoid"])
    two = musicvideo_row(worker, synced["Kdev Clip Two"]["musicvideoid"])
    assert one["c09"] == "Afterglow Avenue"
    assert two["c10"] == "Neon Drift / Kaito Mori"
    for mv in synced.values():
        row = musicvideo_row(worker, mv["musicvideoid"])
        # the parent path Kodi's clean reads, as movie.c23
        assert row["c14"] == str(row["idPath"]), row
        # the default uniqueid row's id; the kdev clips carry no provider id, so none, and
        # c15 stays NULL as movie.c09 of a movie without one (Kodi itself writes "-1")
        uniqueid = {r[0] for r in musicvideo_links(worker, mv["musicvideoid"])["uniqueid"]}
        if uniqueid:
            assert row["c15"] is not None and int(row["c15"]) in uniqueid, row
        else:
            assert row["c15"] in (None, "-1"), row
        assert [r[2] for r in mapped(worker, mv["musicvideoid"])] == ["video"]
    assert videoversions(worker, [mv["musicvideoid"] for mv in synced.values()]) == []


def test_musicvideo_plays_reports_and_resumes(worker, synced, stopped):
    one = synced["Kdev Clip One"]
    item = clip_ids(worker)["Kdev Clip One"]
    worker.jf("DELETE", "/UserPlayedItems/%s?userId=%s" % (item, worker.user_id))
    play(worker, {"musicvideoid": one["musicvideoid"]})
    seek(worker, 120)
    wait_for(lambda: position(worker) >= 100, 30, "seek to 120 s")
    time.sleep(2)
    stop(worker)

    def on_server():
        pos = worker.userdata(item)["PositionSeconds"]
        return pos if 90 <= pos <= 150 else None
    wait_for(on_server, 10, "resume position on the server", interval=0.5)

    def in_kodi():
        pos = musicvideo_details(worker, one["musicvideoid"], "resume")["resume"]["position"]
        return pos if 90 <= pos <= 150 else None
    wait_for(in_kodi, 10, "resume position in Kodi", interval=0.5)


def _snapshot(worker, mvid):
    return {"row": musicvideo_row(worker, mvid), "links": musicvideo_links(worker, mvid),
            "mapped": mapped(worker, mvid)}


def test_watched_from_the_server(worker, synced):
    """Kodi applies the server's played state through VideoLibrary.SetMusicVideoDetails,
    which rewrites the whole row and its links (Kodi 21.3 VideoLibrary.cpp:838): the row
    stays ours, its parent path stays, and no echo goes back to the server."""
    three = synced["Kdev Clip Three"]
    mvid = three["musicvideoid"]
    item = clip_ids(worker)["Kdev Clip Three"]
    query = "/UserPlayedItems/%s?userId=%s" % (item, worker.user_id)

    def playcount():
        return musicvideo_details(worker, mvid, "playcount")["playcount"]
    worker.jf("DELETE", query)
    wait_for(lambda: playcount() == 0, 10, "unplayed in Kodi", interval=0.5)
    past_own_playback()
    before = _snapshot(worker, mvid)
    offset = log_offset(worker)
    started = time.monotonic()
    worker.jf("POST", query)
    wait_for(lambda: playcount() >= 1, 10, "played in Kodi", interval=0.5)
    print("server change visible after %.1f s" % (time.monotonic() - started))
    time.sleep(5)        # room for an echo
    after = _snapshot(worker, mvid)
    try:
        assert after["row"]["c14"] == before["row"]["c14"] == str(after["row"]["idPath"])
        assert after["row"]["strFilename"] == before["row"]["strFilename"] == three["file"]
        assert after["mapped"] == before["mapped"] and after["mapped"]
        # sent, refused or kept: any of them would be an echo
        assert "play state of %s" % item not in log_since(worker, offset)
        assert worker.userdata(item)["Played"] is True
    finally:
        print("SetMusicVideoDetails row diff:",
              json.dumps(diff(before["row"], after["row"]), default=str))
        print("SetMusicVideoDetails link diff:", json.dumps(
            diff(before["links"], after["links"]), default=str))
        worker.jf("DELETE", query)


def test_resume_reset_from_kodi(worker, kdev, synced):
    """Kodi's "Reset resume position" on a music video reaches the server within 10 s."""
    two = synced["Kdev Clip Two"]
    item = clip_ids(worker)["Kdev Clip Two"]
    worker.jf("DELETE", "/UserPlayedItems/%s?userId=%s" % (item, worker.user_id))
    seconds = 200 + int(time.time()) % 100  # a new value each run: an unchanged one is no event
    worker.jf("POST", "/UserItems/%s/UserData?userId=%s" % (item, worker.user_id),
              {"PlaybackPositionTicks": seconds * TICKS})
    wait_for(lambda: musicvideo_details(worker, two["musicvideoid"], "resume")["resume"][
        "position"] == seconds, 10, "server resume in Kodi", interval=0.5)
    past_own_playback()

    reset_resume_of_musicvideo(worker, kdev, two)
    wait_for(lambda: worker.userdata(item)["PositionSeconds"] == 0, 10,
             "resume reset on the server", interval=0.25)
    assert worker.userdata(item)["Played"] is False


def _favorite(worker, item):
    return worker.jf("GET", "/UserItems/%s/UserData?userId=%s" % (item, worker.user_id))[
        "IsFavorite"]


def test_context_menu_on_a_musicvideo(worker, kdev, synced):
    """The entry's condition holds on a music video (DBTYPE musicvideo); its favourite
    reaches the server."""
    one = synced["Kdev Clip One"]
    item = clip_ids(worker)["Kdev Clip One"]
    worker.jf("DELETE", "/UserFavoriteItems/%s?userId=%s" % (item, worker.user_id))
    wanted = label(worker, TITLE_ENTRY)
    try:
        focus_musicvideo(worker, kdev, one)
        dbtype = worker.rpc("XBMC.GetInfoLabels", {"labels": ["ListItem.DBTYPE"]})
        assert dbtype["ListItem.DBTYPE"] == "musicvideo"
        choose(worker, kdev, context_menu(worker, wanted), wanted)
        pick_in_dialog(worker, label(worker, FAVORITE_ADD))
        wait_for(lambda: _favorite(worker, item), 5, "favourite on the server")
    finally:
        close_dialogs(kdev, worker)
        worker.jf("DELETE", "/UserFavoriteItems/%s?userId=%s" % (item, worker.user_id))


def _ids(worker):
    """{title: (idMVideo, idFile)} of our music videos."""
    return {title: (mv["musicvideoid"], musicvideo_row(worker, mv["musicvideoid"])["idFile"])
            for title, mv in our_musicvideos(worker).items()}


def test_musicvideos_survive_kodi_clean(worker, synced):
    """Kodi cannot look at a plugin path; c14 (the parent path) and the repair after
    OnCleanFinished keep our music videos (or bring them back). The ids must stay: a row
    removed and re-added by the repair would get new ones."""
    movies = set(ours(worker, "movie"))
    rows = _ids(worker)
    print("before the clean:", sorted(rows.items()))
    offset = log_offset(worker)
    worker.rpc("VideoLibrary.Clean", {"showdialogs": False})
    # the call returns at once; Kodi cleans in the background
    wait_for(lambda: "Cleaning videodatabase done" in log_since(worker, offset), 60,
             "Kodi's clean finished", interval=1)
    wait_for(lambda: set(our_musicvideos(worker)) == CLIPS, 60,
             "our music videos after the clean", interval=1)
    time.sleep(5)       # the clean may still be running: they stay
    assert set(our_musicvideos(worker)) == CLIPS
    print("after the clean:", sorted(_ids(worker).items()))
    assert _ids(worker) == rows
    assert set(ours(worker, "movie")) == movies


def _set_mode(worker, mode):
    jellybear_db(worker, "UPDATE library_choice SET mode=? WHERE library_id=?",
                 (mode, worker.seed["libraries"][LIBRARY]))


def test_library_off_removes_musicvideos(worker, kdev, synced):
    movies = set(ours(worker, "movie"))
    try:
        restart_kodi(worker, kdev, lambda: _set_mode(worker, "off"))
        wait_for(lambda: not our_musicvideos(worker), 60, "music videos removed", interval=1)
        assert set(ours(worker, "movie")) == movies
        assert not jellybear_db(worker, "SELECT 1 FROM item_map WHERE kodi_type='musicvideo'")
    finally:
        restart_kodi(worker, kdev, lambda: _set_mode(worker, "sync"))
    wait_for(lambda: set(our_musicvideos(worker)) == CLIPS, 120, "music videos synced again",
             interval=1)
