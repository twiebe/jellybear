"""The jellyfin-kodi removal end to end in a kodi-dev worker (design step 4, R-M1..R-M10).

    KDEV_INSTANCE=jellybear-1 .venv/bin/pytest -m kdev tests/kdev/test_e2e_migration.py -v

The worker carries jellyfin-kodi signed in as tester: its Kodi rows come with the pool
template, its mapping is the worker's ``Database/jellyfin.db``. The module prepares the
worker itself (``migration_helpers.prepare``: Jellybear seeded with tester's Movies, Shows
and Music, a stale mapping row whose ids a local movie reuses, a PKC movie, a local song,
jellyfin-kodi's connect toast off, Jellybear's first sync) and keeps copies of the DBs before the first run, which the interrupted run
starts from again. Run the tests in file order, on one worker at a time; only on
jellybear-1 and jellybear22-1 (skipped elsewhere).
"""
import os
import re
from types import SimpleNamespace

import pytest

from conftest import INSTANCE
from jellybear.app.jellyfin_kodi_move import MOVE_ENABLED
from kdev_helpers import (_booleans, close_dialogs, confirm_yes, label, log_offset,
                          log_since, ours, read_db, restart_kodi, wait_for)
from migration_helpers import (JFK, LOCAL_ALBUM, LOCAL_SONG, LOCAL_TITLE, MOVE, OUR_MOVIES,
                               OUR_SHOWS, PKC_TITLE, STALE_TITLE, FirstChunkHold, changes,
                               counts, dialog_text, done_at, dump, enable_jellyfin_kodi,
                               jellyfin_db, jfk_files, jfk_left, jfk_mapping_rows, mapping,
                               move_key, music_may_go, never_active, orphans, prepare,
                               restore, restore_settings, same_state, snapshot, toast_seen,
                               unexpected, video_db, video_may_go)
from music_helpers import music_db, our_songs

MOVE_ENTRY, MOVE_ADVICE = 32280, 32285
WORKERS = ("jellybear-1", "jellybear22-1")      # this step's own workers
# the module reseeds the worker and stops its Kodi: only on those, skipped before any fixture
pytestmark = [pytest.mark.kdev, pytest.mark.skipif(
    INSTANCE not in WORKERS,
    reason="KDEV_INSTANCE=%s: run on %s" % (INSTANCE, " or ".join(WORKERS))),
    pytest.mark.skipif(not MOVE_ENABLED, reason="jellyfin_kodi_move.MOVE_ENABLED is off")]
DONE_LINE = re.compile(r"jellyfin-kodi move done: (\d+) rows removed, (\d+) shared, (\d+) kept")


@pytest.fixture(scope="module")
def run(worker, kdev, tmp_path_factory):
    """The prepared worker and what the tests hand on: the copies before the first run,
    the counts and the DB rows before and after it."""
    prepare(worker, kdev)
    state = SimpleNamespace(pre=str(tmp_path_factory.mktemp("pre-run")), after=None)
    snapshot(worker, state.pre)
    state.jfk, state.files = mapping(worker), jfk_files(worker)
    # outside the mapping: R-M1 leaves them, R-M4 their path
    state.orphans = orphans(worker)
    state.counts = {"before": counts(worker)}
    state.mapping_rows = jfk_mapping_rows(worker)
    print("\n%s before: %s" % (worker.name, state.counts["before"]))
    yield state
    close_dialogs(kdev, worker)
    restore_settings(worker, kdev)


def _dumps(worker) -> dict:
    return {"video": dump(video_db(worker)), "music": dump(music_db(worker))}


def _jellybear_db(worker) -> str:
    return os.path.join(worker.addon_data, "jellybear.db")


def _their_titles(worker) -> dict:
    v = video_db(worker)
    movies = {t for (t,) in read_db(v, "SELECT c00 FROM movie JOIN files USING(idFile)"
                                       " WHERE strFilename LIKE ?", (JFK + "%",))}
    shows = {t for (t,) in read_db(v, "SELECT DISTINCT c00 FROM tvshow JOIN tvshowlinkpath"
                                      " USING(idShow) JOIN path USING(idPath)"
                                      " WHERE strPath LIKE ?", (JFK + "%",))}
    songs = {t for (t,) in read_db(music_db(worker), "SELECT strTitle FROM song JOIN path"
                                                     " USING(idPath) WHERE strPath LIKE ?",
                                   ("%/Audio/%",))}
    return {"movie": movies, "tvshow": shows, "song": songs}


def _start_move(worker, kdev) -> None:
    """What the user does: the root entry, then "Yes"."""
    kdev("builtin", MOVE)
    confirm_yes(worker, timeout=20)


def _done_line(worker, offset: int):
    found = DONE_LINE.findall(log_since(worker, offset))
    return tuple(int(n) for n in found[-1]) if found else None


def _titles(worker, method: str, key: str) -> list:
    return sorted(m["label"] for m in worker.rpc(method, {}).get(key, []))


def _songs(worker) -> set:
    return {s["label"] for s in worker.rpc("AudioLibrary.GetSongs").get("songs", [])}


def _albums(worker) -> set:
    return {a["label"] for a in worker.rpc("AudioLibrary.GetAlbums").get("albums", [])}


def _root(worker) -> list:
    answer = worker.rpc("Files.GetDirectory", {"directory": "plugin://plugin.video.jellybear/",
                                                "media": "files"})
    return [f["label"] for f in answer.get("files", [])]


def test_duplicates_before(worker, run):
    theirs = _their_titles(worker)
    assert {"Kdev Alpha", "Kdev Beta"} <= theirs["movie"] & set(ours(worker, "movie"))
    assert OUR_SHOWS <= theirs["tvshow"] & set(ours(worker, "tvshow"))
    songs = {s["title"] for s in our_songs(worker).values()}
    assert len(songs) == 30 and songs == theirs["song"]
    # the stale row: jellyfin-kodi still maps "The Matrix" at the id the local movie took
    local = worker.rpc("VideoLibrary.GetMovies", {"filter": {
        "field": "title", "operator": "is", "value": LOCAL_TITLE}})["movies"][0]["movieid"]
    stale = read_db(jellyfin_db(worker), "SELECT kodi_id FROM jellyfin WHERE"
                    " media_type='movie' AND kodi_id=?", (local,))
    assert stale and STALE_TITLE not in theirs["movie"]
    assert LOCAL_SONG in _songs(worker) and LOCAL_ALBUM in _albums(worker)
    assert move_key(worker) is None


def test_move_removes_only_jellyfin_kodi(worker, kdev, run):
    before = _dumps(worker)
    offset = log_offset(worker)
    _start_move(worker, kdev)
    wait_for(lambda: (move_key(worker) or "").startswith("done:"), 600, "move done",
             interval=1)
    removed, shared, kept = wait_for(lambda: _done_line(worker, offset), 30, "done line")
    # jellyfin-kodi is enabled and the user asked in this session: the OK dialog advises
    assert dialog_text(worker, "okdialog") == label(worker, MOVE_ADVICE).format(count=removed)
    close_dialogs(kdev, worker)
    after = _dumps(worker)
    run.after, run.done_line = after, (removed, shared, kept)
    run.counts["after"] = counts(worker)
    print("\n%s after: %s, log: %d removed, %d shared, %d kept"
          % (worker.name, run.counts["after"], removed, shared, kept))

    assert kept == 0
    assert jfk_left(worker) == run.orphans
    jb = _jellybear_db(worker)
    video = unexpected(before["video"], after["video"],
                       video_may_go(before["video"], after["video"], run.jfk, jb))
    music = unexpected(before["music"], after["music"],
                       music_may_go(before["music"], after["music"], run.jfk, jb))
    assert video == {} and music == {}
    # the count is titles: movies, shows, seasons, episodes and songs that went; Kodi's
    # "all seasons" rows (season -1) went with their shows uncounted
    def gone(db: str, table: str, keep=lambda row: True) -> int:
        return sum(1 for row in changes(before[db], after[db]).get(table, ([], []))[0]
                   if keep(row))
    titles = {t: gone("video", t) for t in ("movie", "tvshow", "episode")}
    titles["season"] = gone("video", "seasons", lambda row: row["season"] != -1)
    titles["song"] = gone("music", "song")
    assert removed == sum(titles.values()), titles
    print("%s titles gone: %s" % (worker.name, titles))
    assert titles["movie"] == len(run.jfk["movie"]) - 1         # the stale one stays
    assert _titles(worker, "VideoLibrary.GetMovies", "movies") == sorted(
        OUR_MOVIES | {LOCAL_TITLE, PKC_TITLE})
    assert _titles(worker, "VideoLibrary.GetTVShows", "tvshows") == sorted(OUR_SHOWS)
    assert len(our_songs(worker)) == 30
    assert LOCAL_SONG in _songs(worker) and LOCAL_ALBUM in _albums(worker)
    # jellyfin-kodi wrote nothing meanwhile (its sync only follows the server's events)
    assert jfk_mapping_rows(worker) == run.mapping_rows


def test_second_run_is_idempotent(worker, kdev, run):
    assert run.after is not None, "needs test_move_removes_only_jellyfin_kodi"
    key, before, offset = move_key(worker), _dumps(worker), log_offset(worker)
    kdev("builtin", MOVE)
    # MOVE_NOTHING: a toast instead of the yes/no dialog, the service is not told
    assert toast_seen(worker)
    assert not _booleans(worker, "Window.IsActive(yesnodialog)")[
        "Window.IsActive(yesnodialog)"]
    assert move_key(worker) == key
    assert "jellyfin-kodi move" not in log_since(worker, offset)
    assert _dumps(worker) == before
    root = _root(worker)
    assert root and label(worker, MOVE_ENTRY) not in root


def test_interrupted_run_resumes(worker, kdev, run):
    assert run.after is not None, "needs test_move_removes_only_jellyfin_kodi"
    restore(worker, kdev, run.pre)
    full = jfk_files(worker)
    assert move_key(worker) is None and full == run.files
    seen = {}
    with FirstChunkHold(worker, full) as hold:
        _start_move(worker, kdev)
        hold.wait()

        def while_stopped():
            seen["key"], seen["left"] = move_key(worker), jfk_files(worker)
            hold.release()
        # a real stop: Kodi quits while the run waits for its next chunk
        restart_kodi(worker, kdev, while_stopped)
    print("\n%s stopped with %d of %d jellyfin-kodi files left, key %r"
          % (worker.name, seen["left"], full, seen["key"]))
    assert seen["key"] == "due" and 0 < seen["left"] < full
    # restart_kodi started a new kodi.log: its done line is the resumed run's. No toast
    # before it (jellyfin-kodi's connect toast is off), one right after it: Jellybear's
    # MOVE_ADVICE, written right after that line
    early = []

    def done():
        if done_at(log_since(worker, 0)):
            return True
        early.append(toast_seen(worker, timeout=0))
        return False
    wait_for(done, 120, "resumed run's done line", interval=0.2)
    notice = toast_seen(worker, timeout=3)
    print("%s toasts before the done line: %d of %d polls; after it: %r"
          % (worker.name, sum(early), len(early), notice))
    assert not any(early) and notice
    assert (move_key(worker) or "").startswith("done:")
    resumed = _done_line(worker, 0)
    assert 0 < resumed[0] < run.done_line[0]
    # resumed at the start, not asked in this Kodi session: no OK dialog
    assert never_active(worker, "okdialog", 3)
    after = _dumps(worker)
    assert jfk_left(worker) == run.orphans
    for db in ("video", "music"):
        assert same_state(run.after[db], after[db]) == {}, db


def test_addon_is_enabled_follows_jellyfin_kodi(worker, kdev):
    """R-M10's owner check: System.AddonIsEnabled is False for a disabled jellyfin-kodi,
    System.HasAddon stays True (installed). Enabled again with Kodi stopped: starting its
    service again in the running Kodi crashes Kodi 21 (segfault in Python's threading at
    the restart of jellyfin-kodi's service)."""
    conditions = ("System.HasAddon(plugin.video.jellyfin)",
                  "System.AddonIsEnabled(plugin.video.jellyfin)")
    assert all(_booleans(worker, *conditions).values())
    try:
        worker.rpc("Addons.SetAddonEnabled", {"addonid": "plugin.video.jellyfin",
                                              "enabled": False})
        disabled = _booleans(worker, *conditions)
    finally:
        restart_kodi(worker, kdev, lambda: enable_jellyfin_kodi(worker))
    print("\n%s disabled: %s" % (worker.name, disabled))
    assert disabled == {conditions[0]: True, conditions[1]: False}
    assert all(_booleans(worker, *conditions).values())
