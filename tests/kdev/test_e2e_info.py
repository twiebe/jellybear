"""Kodi's info dialog on a bare item of ours, a show through Arctic Fuse 3's routes and
Kodi's clean, 0.3.0 and 0.3.1~beta1 rows moved in place, the old play URL.

A skin script (Nightcity's next_episode and info) opens the info dialog with
``Dialog().info`` on a ``ListItem(title, path=file)`` that carries only its dbid and media
type. Kodi then finds the content from the file's folder (GUIWindowVideoBase::OnItemInfo,
CVideoDatabase::GetScraperForPath): our kind folders play/<cid>/<kind>/ carry it, and for a
show its series row show/<cid>/<series>/. Kodi's clean asks us (check_exists) whether a
series row still exists, so the show keeps its ids.

Run on one worker at a time (``KDEV_INSTANCE``), seeded with the "Music Videos" library of
``tools/kdev_musicvideos.py`` and
``tools/kdev_seed.py --add "tester:Movies,Music Videos" --add nopass:Shows``.
"""
import os
import re
import sqlite3
import time

import pytest

from kdev_helpers import (OURS, container_ids, focus_in_videos, info_labels, kodi_clean,
                          library_filter, log_since, no_info_dialog, open_info, ours, play,
                          read_db, restart_kodi, stop, wait_for)
from musicvideo_helpers import our_musicvideos

pytestmark = pytest.mark.kdev

CLIPS = {"Kdev Clip One", "Kdev Clip Two", "Kdev Clip Three"}
MOVED = "files of ours moved to their kind folder"


def _episodes(worker, show):
    answer = worker.rpc("VideoLibrary.GetEpisodes", {"tvshowid": show["tvshowid"],
                                                     "properties": ["file", "title"]})
    return {e["title"]: e for e in answer.get("episodes", [])}


@pytest.fixture
def synced(worker):
    """Our movies, Kdev Show with its episodes and our music videos are in Kodi."""
    def ready():
        shows = ours(worker, "tvshow")
        return ({"Kdev Alpha", "Kdev Beta"} <= set(ours(worker, "movie"))
                and "Kdev Show" in shows and len(_episodes(worker, shows["Kdev Show"])) == 3
                and set(our_musicvideos(worker)) == CLIPS)
    wait_for(ready, 120, "movies, episodes and music videos synced", interval=1)


def _seen(worker, kdev, title, file, dbid, media_type, folder=False):
    seen = open_info(worker, kdev, title, file, dbid, media_type, folder)
    print("info of %s %d: %r" % (media_type, dbid, seen))
    assert seen is not None, "no info dialog for %s %d (%s)" % (media_type, dbid, file)
    return seen


def _ids(worker, table, key):
    return {r[0] for r in read_db(worker.video_db, "SELECT %s FROM %s" % (key, table))}


def test_info_opens_movie_from_bare_item(worker, kdev, synced):
    alpha = ours(worker, "movie")["Kdev Alpha"]
    seen = _seen(worker, kdev, alpha["title"], alpha["file"], alpha["movieid"], "movie")
    assert (seen["DBID"], seen["DBType"], seen["Title"]) == (
        str(alpha["movieid"]), "movie", "Kdev Alpha")
    assert seen["FileNameAndPath"] == alpha["file"]


def test_info_opens_episode_from_bare_item(worker, kdev, synced):
    """Kodi reads the episode, not a movie of the same id: prefer an episode whose id is
    a movie's too (the template's movies reach far)."""
    episodes = _episodes(worker, ours(worker, "tvshow")["Kdev Show"])
    movie_ids = _ids(worker, "movie", "idMovie")
    episode = sorted(episodes.values(),
                     key=lambda e: (e["episodeid"] not in movie_ids, e["episodeid"]))[0]
    print("episode %d is a movie id too: %s" % (episode["episodeid"],
                                                episode["episodeid"] in movie_ids))
    seen = _seen(worker, kdev, episode["title"], episode["file"], episode["episodeid"],
                 "episode")
    assert (seen["DBID"], seen["DBType"], seen["Title"]) == (
        str(episode["episodeid"]), "episode", episode["title"])
    assert seen["FileNameAndPath"] == episode["file"]


SHOWS = OURS + "show/"
# a series row: strContent, strScraper, useFolderNames, noUpdate
SERIES = ("tvshows", "metadata.local", 1, 1)


def _bare_show(worker, kdev, show_id):
    """The info of a bare show item opens with our show: Kodi finds the content on its
    series row show/<cid>/<series>/."""
    details = worker.rpc("VideoLibrary.GetTVShowDetails", {
        "tvshowid": show_id, "properties": ["file", "title"]})["tvshowdetails"]
    assert details["file"].startswith(SHOWS), details
    seen = _seen(worker, kdev, details["title"], details["file"], show_id, "tvshow",
                 folder=True)
    assert (seen["DBID"], seen["DBType"], seen["Title"]) == (
        str(show_id), "tvshow", details["title"]), seen


def test_info_opens_show_from_bare_item(worker, kdev, synced):
    """A show is a folder: without setIsFolder Kodi reads the episode of the show's id
    (GUIWindowVideoBase::ShowInfo, GetEpisodeInfo), for every add-on's show."""
    _bare_show(worker, kdev, ours(worker, "tvshow")["Kdev Show"]["tvshowid"])


# Arctic Fuse 3 opens a library show through Kodi's own routes (no Dialog().info): a widget
# click is CDirectoryProvider::OnClick, ActivateWindow(videos,videodb://tvshows/titles/<id>/,
# return); its info key and library views send Action(Info) on the full videodb item


def test_af3_widget_click_lists_our_episodes(worker, kdev, synced):
    show = ours(worker, "tvshow")["Kdev Show"]
    episodes = _episodes(worker, show)
    no_info_dialog(worker, kdev)
    try:
        worker.rpc("GUI.ActivateWindow", {"window": "videos", "parameters": [
            "videodb://tvshows/titles/%d/" % show["tvshowid"], "return"]})

        def listed():
            labels = worker.rpc("XBMC.GetInfoLabels", {"labels": [
                "System.CurrentWindow", "Container.FolderPath", "Container.Content"]})
            if (labels["System.CurrentWindow"] != "Videos" or "tvshows/titles/%d/" % show[
                    "tvshowid"] not in labels["Container.FolderPath"]):
                return None
            return labels if container_ids(worker, "episode") else None
        labels = wait_for(listed, 15, "episodes of show %d" % show["tvshowid"], interval=0.3)
        print("widget click:", labels, container_ids(worker, "episode"))
        assert labels["Container.Content"] == "episodes"
        assert sorted(container_ids(worker, "episode")) == sorted(
            e["episodeid"] for e in episodes.values())
    finally:
        no_info_dialog(worker, kdev)


def test_af3_library_info_opens_our_show(worker, kdev, synced):
    show = ours(worker, "tvshow")["Kdev Show"]
    no_info_dialog(worker, kdev)
    try:
        focus_in_videos(worker, kdev, library_filter("tvshows", "Kdev Show"),
                        show["tvshowid"])
        worker.rpc("Input.ExecuteAction", {"action": "info"})
        seen = wait_for(lambda: info_labels(worker), 15, "info of show %d" % show["tvshowid"],
                        interval=0.3)
        print("library info:", seen)
        assert (seen["DBID"], seen["DBType"], seen["Title"]) == (
            str(show["tvshowid"]), "tvshow", "Kdev Show")
    finally:
        no_info_dialog(worker, kdev)


def test_nightcity_next_episode_opens_our_show(worker, kdev, synced):
    """Nightcity sends a click on a library show to next_episode, which opens the info of
    the show's next episode from a bare episode item (scripts/nightcity.py next_episode)."""
    skin = worker.rpc("Settings.GetSettingValue", {"setting": "lookandfeel.skin"})["value"]
    has = "System.HasAddon(skin.nightcity)"
    if skin != "skin.nightcity" or not worker.rpc(
            "XBMC.GetInfoBooleans", {"booleans": [has]})[has]:
        pytest.skip("Nightcity is not the active skin (%s)" % skin)
    show = ours(worker, "tvshow")["Kdev Show"]
    episodes = _episodes(worker, show)
    no_info_dialog(worker, kdev)
    try:
        kdev("builtin", "NotifyAll(nightcity,next_episode:%d)" % show["tvshowid"])
        seen = wait_for(lambda: info_labels(worker, "TVShowTitle"), 15,
                        "nightcity's info of show %d" % show["tvshowid"], interval=0.3)
        print("nightcity next_episode:", seen)
        assert seen["DBType"] == "episode"
        assert seen["TVShowTitle"] == "Kdev Show"
        assert (seen["DBID"], seen["Title"]) in {
            (str(e["episodeid"]), e["title"]) for e in episodes.values()}
    finally:
        no_info_dialog(worker, kdev)


def test_info_opens_musicvideo_from_bare_item(worker, kdev, synced):
    one = our_musicvideos(worker)["Kdev Clip One"]
    seen = _seen(worker, kdev, one["title"], one["file"], one["musicvideoid"], "musicvideo")
    assert (seen["DBID"], seen["DBType"], seen["Title"]) == (
        str(one["musicvideoid"]), "musicvideo", "Kdev Clip One")
    assert seen["FileNameAndPath"] == one["file"]


def test_movie_dbid_never_opens_as_episode(worker, kdev, synced):
    episode_ids = _ids(worker, "episode", "idEpisode")
    shared = [m for m in ours(worker, "movie").values() if m["movieid"] in episode_ids]
    if not shared:
        pytest.skip("no movie of ours has an id that is an episode's too (movies %s, "
                    "episodes up to %d)" % (sorted(m["movieid"] for m in ours(
                        worker, "movie").values()), max(episode_ids)))
    movie = shared[0]
    seen = _seen(worker, kdev, movie["title"], movie["file"], movie["movieid"], "movie")
    assert (seen["DBID"], seen["DBType"], seen["Title"]) == (
        str(movie["movieid"]), "movie", movie["title"])


# 0.3.0 rows


def _old(url):
    """0.3.0's play URL of a kind URL: play/<cid>/<id>."""
    head, kind, item = url.rsplit("/", 2)
    assert kind in ("movie", "episode", "musicvideo") and head.startswith(OURS + "play/"), url
    return head + "/" + item


def _row(worker, table, key, dbid):
    """(idFile, strFilename, idPath, playCount) of a movie's or episode's file."""
    return read_db(worker.video_db,
                   "SELECT f.idFile, f.strFilename, f.idPath, f.playCount FROM %s m"
                   " JOIN files f ON f.idFile = m.idFile WHERE m.%s = ?" % (table, key),
                   (dbid,))[0]


def _folder_rows(worker, folders):
    """The kind folder rows: {strPath: (strContent, strScraper, useFolderNames, noUpdate)}."""
    return {r[0]: r[1:] for r in read_db(
        worker.video_db, "SELECT strPath, strContent, strScraper, useFolderNames, noUpdate"
        " FROM path WHERE strPath IN (%s)" % ",".join("?" * len(folders)), tuple(folders))}


COUNTED = ("movie", "episode", "tvshow", "seasons", "files", "path", "bookmark")


def _counts(worker):
    return {t: read_db(worker.video_db, "SELECT COUNT(*) FROM %s" % t)[0][0] for t in COUNTED}


CATCH_UP = "sync_service: catch-up (start)"
STILL = 5.0     # s the row counts must not change


def _settled(worker, timeout: float = 60):
    """Wait until the row counts stayed the same for STILL seconds."""
    last = [_counts(worker), time.monotonic()]

    def still():
        now = _counts(worker)
        if now != last[0]:
            print("rows still changing:", now)
            last[:] = [now, time.monotonic()]
        return time.monotonic() - last[1] >= STILL
    wait_for(still, timeout, "row counts settled", interval=1)


def test_0_3_0_rows_move_on_start(worker, kdev, synced):
    """A 0.3.0 library: the files of a movie and an episode hold play/<cid>/<id>, with a
    bookmark and a play count, and no kind folder row exists. At the start they get the
    kind URL in place: the same idFile and Kodi ids, the bookmark and play count kept, the
    two folder rows back and no other new row, the info opens."""
    beta = ours(worker, "movie")["Kdev Beta"]
    second = _episodes(worker, ours(worker, "tvshow")["Kdev Show"])["Second"]
    targets = (("movie", "idMovie", beta["movieid"], beta),
               ("episode", "idEpisode", second["episodeid"], second))
    before = {t: _row(worker, t, k, i) for t, k, i, _ in targets}
    folders = {item["file"].rsplit("/", 1)[0] + "/" for _, _, _, item in targets}
    folder_rows = _folder_rows(worker, folders)
    assert len(folder_rows) == 2, folder_rows

    def edit():
        con = sqlite3.connect(worker.video_db)
        try:
            for table, key, dbid, item in targets:
                file_id = before[table][0]
                con.execute("UPDATE files SET strFilename = ?, playCount = 3,"
                            " lastPlayed = '2026-11-30 20:00:00' WHERE idFile = ?",
                            (_old(item["file"]), file_id))
                con.execute("DELETE FROM bookmark WHERE idFile = ?", (file_id,))
                con.execute("INSERT INTO bookmark(idFile, timeInSeconds, totalTimeInSeconds,"
                            " player, type) VALUES (?, 777, 1800, 'VideoPlayer', 1)",
                            (file_id,))
            # 0.3.0 wrote the URL into the episode's base path (c18) too
            con.execute("UPDATE episode SET c18 = ? WHERE idEpisode = ?",
                        (_old(second["file"]), second["episodeid"]))
            con.executemany("DELETE FROM path WHERE strPath = ?", [(f,) for f in folders])
            con.commit()
        finally:
            con.close()
        counts[0] = _counts(worker)

    counts = [None]
    restart_kodi(worker, kdev, edit)
    # the log starts over with the new container; one line per connection (movie, episode)
    wait_for(lambda: log_since(worker, 0).count(MOVED) >= 2, 60, "0.3.0 files moved",
             interval=1)
    print([line for line in log_since(worker, 0).splitlines() if "drift" in line])
    # a second row the start must not add would come from its catch-up; the service logs
    # no end of it, so: both connections' catch-up started, then the rows stay still
    wait_for(lambda: log_since(worker, 0).count(CATCH_UP) >= 2, 60, "catch-up of both",
             interval=1)
    _settled(worker)

    for table, key, dbid, item in targets:
        file_id, name, path_id, playcount = _row(worker, table, key, dbid)
        assert (file_id, name, path_id) == (before[table][0], item["file"], before[table][2])
        assert playcount == 3, table
        marks = read_db(worker.video_db, "SELECT timeInSeconds, type FROM bookmark"
                        " WHERE idFile = ?", (file_id,))
        assert [(round(t), kind) for t, kind in marks] == [(777, 1)], table
    # the episode's base path moves with its file
    assert read_db(worker.video_db, "SELECT c18 FROM episode WHERE idEpisode = ?",
                   (second["episodeid"],))[0][0] == second["file"]
    after = _counts(worker)
    assert _folder_rows(worker, folders) == folder_rows
    assert after == dict(counts[0], path=counts[0]["path"] + 2), (counts[0], after)
    assert ours(worker, "movie")["Kdev Beta"]["movieid"] == beta["movieid"]
    assert _episodes(worker, ours(worker, "tvshow")["Kdev Show"])["Second"]["episodeid"] \
        == second["episodeid"]
    details = worker.rpc("VideoLibrary.GetMovieDetails", {
        "movieid": beta["movieid"], "properties": ["playcount", "resume"]})["moviedetails"]
    assert details["playcount"] == 3 and round(details["resume"]["position"]) == 777

    for table, key, dbid, item in targets:
        seen = _seen(worker, kdev, item["title"], item["file"], dbid, table)
        assert (seen["DBID"], seen["DBType"], seen["FileNameAndPath"]) == (
            str(dbid), table, item["file"])


def _show_state(worker):
    """Our shows by their series rows, with their seasons and episodes:
    {"shows": {idShow: (idPath, strPath, strContent, strScraper, useFolderNames, noUpdate,
    idParentPath)}, "seasons": [...], "episodes": [...]}."""
    shows = {r[0]: r[1:] for r in read_db(
        worker.video_db, "SELECT l.idShow, p.idPath, p.strPath, p.strContent, p.strScraper,"
        " p.useFolderNames, p.noUpdate, p.idParentPath FROM tvshowlinkpath l"
        " JOIN path p ON p.idPath = l.idPath WHERE p.strPath LIKE ?", (OURS + "%",))}
    ids = ",".join(str(i) for i in shows) or "NULL"
    return {
        "shows": shows,
        "seasons": read_db(worker.video_db, "SELECT idSeason, idShow, season FROM seasons"
                           " WHERE idShow IN (%s) ORDER BY idSeason" % ids),
        "episodes": read_db(worker.video_db, "SELECT idEpisode, idShow, idSeason, idFile, c19"
                            " FROM episode WHERE idShow IN (%s) ORDER BY idEpisode" % ids)}


def _tops(worker, state):
    """The library tops of our series rows: {idPath: (strPath, strContent, strScraper)}."""
    parents = {row[-1] for row in state["shows"].values()}
    return {r[0]: r[1:] for r in read_db(
        worker.video_db, "SELECT idPath, strPath, strContent, strScraper FROM path"
        " WHERE idPath IN (%s)" % (",".join(str(i) for i in parents) or "NULL"))}


def _assert_series(state):
    assert state["shows"] and state["episodes"], state
    for row in state["shows"].values():
        assert row[1].startswith(SHOWS) and row[2:6] == SERIES, row


SHOWS_MOVED = "show paths of ours moved under show/"


def test_beta1_show_rows_move_on_start(worker, kdev, synced):
    """A 0.3.0 or 0.3.1~beta1 library: series rows at <cid>/<series>/ without content, the
    library top at <cid>/<lib>/. At the start they move under show/ in place: the same
    idPath, show, season and episode ids, the series rows get their content, no new row,
    the bare show info opens."""
    before = _show_state(worker)
    _assert_series(before)
    tops = _tops(worker, before)
    assert tops and all(t[0].startswith(SHOWS) for t in tops.values()), tops

    def old(path):
        return OURS + path[len(SHOWS):]

    def edit():
        con = sqlite3.connect(worker.video_db)
        try:
            for row in before["shows"].values():
                con.execute("UPDATE path SET strPath = ?, strContent = NULL, strScraper = NULL,"
                            " useFolderNames = NULL WHERE idPath = ?", (old(row[1]), row[0]))
            for path_id, top in tops.items():
                con.execute("UPDATE path SET strPath = ? WHERE idPath = ?", (old(top[0]), path_id))
            con.commit()
        finally:
            con.close()
        counts[0] = _counts(worker)
        print("beta1 shape:", _show_state(worker)["shows"], _tops(worker, before))

    counts = [None]
    restart_kodi(worker, kdev, edit)
    wait_for(lambda: SHOWS_MOVED in log_since(worker, 0), 60, "show paths moved", interval=1)
    print([line for line in log_since(worker, 0).splitlines() if "drift" in line])
    wait_for(lambda: log_since(worker, 0).count(CATCH_UP) >= 2, 60, "catch-up of both",
             interval=1)
    _settled(worker)

    after = _show_state(worker)
    assert after == before
    assert _tops(worker, before) == tops
    assert _counts(worker) == counts[0]
    _bare_show(worker, kdev, ours(worker, "tvshow")["Kdev Show"]["tvshowid"])


# the old play URL


def test_old_url_still_plays(worker, synced, stopped):
    """Favourites and strm files of 0.3.0 hold play/<cid>/<id>: it still plays."""
    alpha = ours(worker, "movie")["Kdev Alpha"]
    old = _old(alpha["file"])
    play(worker, {"file": old})
    playing = worker.rpc("Player.GetItem", {"playerid": 1, "properties": ["file"]})["item"]
    print("playing:", playing)
    item_id = worker.seed["items"]["Kdev Alpha"]
    assert old.endswith("/" + item_id)
    # the route resolves to Alpha's stream: /Videos/<item id>/stream?...
    assert "/Videos/%s/" % item_id in playing["file"], playing
    stop(worker)


# Kodi's clean
# keep these tests last: a full clean deletes the pool template's jellyfin-kodi movies
# (their parent path is empty), so a test below them would run on a changed worker


def _kind_folders(worker):
    """Our kind folder rows play/<cid>/<kind>/: {strPath: (strContent, strScraper)}."""
    return {r[0]: r[1:] for r in read_db(
        worker.video_db, "SELECT strPath, strContent, strScraper FROM path"
        " WHERE strPath LIKE ? AND strContent IS NOT NULL", (OURS + "play/%",))}


# Kodi 22's first video DB (MyVideos150)
KODI22_DB = 150


def _db_version(worker) -> int:
    name = os.path.basename(worker.video_db)
    return int(name[len("MyVideos"):-len(".db")])


def _asked_rows(worker):
    """Our rows under show/ that Kodi's clean asks about, by Kodi's own query
    (CVideoDatabase::CleanDatabase, "Cleaning paths that don't exist and have content set").
    Kodi 21 asks for every one; Kodi 22 skips a row that files or a show with episodes
    still use, so only the tops."""
    sql = ("SELECT strPath FROM path WHERE strPath LIKE ?"
           " AND NOT ((strContent IS NULL OR strContent = '')"
           " AND (strSettings IS NULL OR strSettings = '')"
           " AND (strHash IS NULL OR strHash = '')"
           " AND (exclude IS NULL OR exclude != 1))")
    if _db_version(worker) >= KODI22_DB:
        sql += (" AND NOT EXISTS (SELECT 1 FROM files WHERE files.idPath = path.idPath)"
                " AND NOT EXISTS (SELECT 1 FROM tvshowlinkpath JOIN episode ON"
                " episode.idShow = tvshowlinkpath.idShow"
                " WHERE tvshowlinkpath.idPath = path.idPath)")
    return [r[0] for r in read_db(worker.video_db, sql, (SHOWS + "%",))]


RESTORED = "path rows of ours restored"


@pytest.mark.parametrize("params", [
    {"showdialogs": False},                      # Clean library, silent
    # a partial clean, as cleanonupdate runs it after a scan of our source: in the background
    # (with dialogs Kodi cleans on its GUI thread and the RPC call waits for it). Kodi logs its
    # end only when the folder holds files in its database
    {"directory": OURS, "showdialogs": False},
], ids=["full", "partial"])
def test_kodis_clean_keeps_our_shows(worker, kdev, synced, params):
    """Kodi's clean asks us whether our series rows and library tops exist (check_exists,
    one call per row under show/ it asks about, none for play/): the shows keep their ids,
    links, seasons, episodes and the series rows' content, and the bare show info opens.
    The kind folders Kodi deletes come back by our repair."""
    before = _show_state(worker)
    _assert_series(before)
    tops = _tops(worker, before)
    assert tops and all(t[0].startswith(SHOWS) and t[1] for t in tops.values()), tops
    folders = _kind_folders(worker)
    asked = _asked_rows(worker)
    clean = kodi_clean(worker, params)
    calls = clean["check_exists"]
    print("clean %r: Kodi took %d ms, %d check_exists calls for %d shows: %s" % (
        params, clean["ms"], len(calls), len(before["shows"]), calls))
    assert calls and all(c.startswith(SHOWS) for c in calls), calls
    assert sorted(calls) == sorted(asked)

    # the tops keep their row: a top Kodi deleted would come back by our repair under a
    # new idPath, its series rows' idParentPath dangling until then
    assert _show_state(worker) == before
    assert _tops(worker, before) == tops
    wait_for(lambda: _kind_folders(worker) == folders, 30, "kind folders back", interval=1)
    time.sleep(STILL)       # a late repair of the other connection
    drift = [line for line in log_since(worker, clean["offset"]).splitlines()
             if "drift" in line]
    print(drift)
    # our repair wrote back only the kind folders Kodi took, no top and no series row
    assert sum(int(re.search(r"drift: (\d+) " + RESTORED, line).group(1))
               for line in drift if RESTORED in line) == len(folders), drift
    _bare_show(worker, kdev, ours(worker, "tvshow")["Kdev Show"]["tvshowid"])
