"""Helpers for the end-to-end tests: polling, DB reads on a copy, player, log, Kodi restart."""
import glob
import json
import logging
import os
import re
import sqlite3
import subprocess
import tempfile
import time
import urllib.parse

ADDON_ID = "plugin.video.jellybear"
OURS = "plugin://%s/" % ADDON_ID
PROFILE = "special://profile/addon_data/%s/" % ADDON_ID


def newest_db(pattern: str) -> str:
    found = sorted(glob.glob(pattern),
                   key=lambda p: int(os.path.basename(p)[len("MyVideos"):-len(".db")]))
    assert found, pattern
    return found[-1]


def read_db(path: str, sql: str, args: tuple = ()) -> list:
    """Rows of a query on a copy: Kodi may hold the file, and a test never writes it."""
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        src = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
            return dst.execute(sql, args).fetchall()
        finally:
            dst.close()
            src.close()
    finally:
        os.unlink(tmp)


def wait_for(check, timeout: float, what: str, interval: float = 0.25):
    """The first truthy result of ``check()`` within ``timeout`` seconds."""
    end = time.monotonic() + timeout
    while True:
        last = check()
        if last:
            return last
        if time.monotonic() > end:
            raise AssertionError("%s: not within %.0f s (last: %r)" % (what, timeout, last))
        time.sleep(interval)


def ours(worker, kind: str) -> dict:
    """Jellybear's movies, shows or episodes by title, from Kodi's JSON-RPC."""
    method, key, props = {
        "movie": ("VideoLibrary.GetMovies", "movies", ["file", "playcount", "resume", "title"]),
        "tvshow": ("VideoLibrary.GetTVShows", "tvshows", ["file", "title"]),
        "episode": ("VideoLibrary.GetEpisodes", "episodes",
                    ["file", "playcount", "resume", "title", "tvshowid"]),
    }[kind]
    answer = worker.rpc(method, {"properties": props})
    return {m["title"]: m for m in answer.get(key, []) if m["file"].startswith(OURS)}


def video_player(worker):
    return next((p["playerid"] for p in worker.rpc("Player.GetActivePlayers")
                 if p["type"] == "video"), None)


def position(worker) -> float:
    pid = video_player(worker)
    if pid is None:
        return 0.0
    t = worker.rpc("Player.GetProperties", {"playerid": pid, "properties": ["time"]})["time"]
    return t["hours"] * 3600 + t["minutes"] * 60 + t["seconds"] + t["milliseconds"] / 1000.0


def play(worker, item: dict, timeout: float = 30) -> None:
    worker.rpc("Player.Open", {"item": item})
    wait_for(lambda: position(worker) > 0, timeout, "playback start")


def seek(worker, seconds: int) -> None:
    worker.rpc("Player.Seek", {"playerid": video_player(worker), "value": {"time": {
        "hours": seconds // 3600, "minutes": seconds // 60 % 60, "seconds": seconds % 60,
        "milliseconds": 0}}})


# app/playback_reporter.py OWN_PLAYBACK_SECONDS: Kodi's writes after our own playback are
# left to the playback report for that long
OWN_PLAYBACK_SECONDS = 15.0
_last_stop = [0.0]


def stop(worker) -> None:
    players = worker.rpc("Player.GetActivePlayers")
    for p in players:
        worker.rpc("Player.Stop", {"playerid": p["playerid"]})
    wait_for(lambda: not worker.rpc("Player.GetActivePlayers"), 20, "player stop")
    if players:
        _last_stop[0] = time.monotonic()


def past_own_playback() -> None:
    """Wait until a library change in Kodi counts as the user's again, not the player's."""
    left = _last_stop[0] + OWN_PLAYBACK_SECONDS + 1 - time.monotonic()
    if left > 0:
        time.sleep(left)


def log_offset(worker) -> int:
    return os.path.getsize(worker.log)


def log_since(worker, offset: int) -> str:
    with open(worker.log, encoding="utf-8", errors="replace") as f:
        f.seek(offset)
        return f.read()


def remove_kodi(name: str) -> None:
    """Stop and remove the worker's Kodi container; Jellyfin keeps running.

    Removed, not stopped: a stopped container started again keeps PulseAudio's files in
    /tmp, PulseAudio then fails to start and every playback waits 10 s for its audio.
    """
    subprocess.run(["docker", "rm", "-f", "kodi-dev-%s-kodi-1" % name], check=True,
                   stdout=subprocess.DEVNULL)


def restart_kodi(worker, kdev, edit=None) -> None:
    """Remove Kodi, let ``edit()`` change the profile while it is gone, start it again."""
    subprocess.run(["docker", "stop", "-t", "30", "kodi-dev-%s-kodi-1" % worker.name],
                   check=True, stdout=subprocess.DEVNULL)
    remove_kodi(worker.name)
    if edit is not None:
        edit()
    kdev("up")
    wait_for(lambda: re.search(r"websocket of \S+ open", log_since(worker, 0)), 90, "jellybear service start",
             interval=1)


def _jellybear_db(worker, sql: str, args: tuple = ()):
    con = sqlite3.connect(os.path.join(worker.addon_data, "jellybear.db"))
    try:
        rows = con.execute(sql, args).fetchall()
        con.commit()
        return rows
    finally:
        con.close()


def connections(worker) -> dict:
    """Stored connections by user name: {name: (connection id, device id)}."""
    return {name: (cid, device) for cid, name, device in _jellybear_db(
        worker, "SELECT id, user_name, device_id FROM connection")}


def secrets(worker) -> dict:
    with open(os.path.join(worker.addon_data, "secrets.json"), encoding="utf-8") as f:
        return json.load(f)


def jellybear_db(worker, sql: str, args: tuple = ()):
    """Read or write jellybear.db; writes only while Kodi is stopped."""
    return _jellybear_db(worker, sql, args)


def to_schema_2(worker) -> None:
    """Turn jellybear.db back into what 0.2 made (schema 2); only while Kodi is stopped."""
    for sql in ("DROP INDEX item_map_kodi",
                "ALTER TABLE item_map DROP COLUMN kodi_db",
                "CREATE INDEX item_map_kodi ON item_map(kodi_type, kodi_id)",
                "CREATE TABLE shared_row_v2(kodi_table TEXT NOT NULL, row_id INTEGER NOT NULL,"
                " name TEXT NOT NULL, PRIMARY KEY(kodi_table, row_id))",
                "INSERT INTO shared_row_v2 SELECT kodi_table, row_id, name FROM shared_row",
                "DROP TABLE shared_row",
                "ALTER TABLE shared_row_v2 RENAME TO shared_row",
                "UPDATE meta SET value='2' WHERE key='schema_version'"):
        _jellybear_db(worker, sql)


def seed_tool():
    """tools/kdev_seed.py as a module."""
    import importlib.util
    path = os.path.join(os.path.dirname(__file__), "..", "..", "tools", "kdev_seed.py")
    spec = importlib.util.spec_from_file_location("kdev_seed", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def seed_connection(worker, user: str, *libraries: str) -> str:
    """Add one connection to the stored ones (tools/kdev_seed.py); only while Kodi is
    stopped. Its connection id."""
    return seed_tool().seed(worker.name, [(user, tuple(libraries))], replace=False)[0]


def server_url(worker) -> str:
    """The address of every connection; empty when they differ."""
    urls = {r[0] for r in _jellybear_db(worker, "SELECT server_url FROM connection")}
    return urls.pop() if len(urls) == 1 else ""


def set_server_url(worker, url: str) -> None:
    """Of every connection; only while Kodi is stopped."""
    _jellybear_db(worker, "UPDATE connection SET server_url=?", (url,))


def probe_playing_item(worker, kdev) -> dict:
    """What xbmc.Player().getPlayingItem() shows of our ListItem properties, read in Kodi."""
    # special://temp and the add-ons folder: Kodi reports scripts written there from the
    # host as missing; our addon_data works
    out = os.path.join(worker.addon_data, "jb_probe.json")
    script = os.path.join(worker.addon_data, "jb_probe.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write(
            "import json, xbmc, xbmcvfs\n"
            "item = xbmc.Player().getPlayingItem()\n"
            "data = {k: item.getProperty(k) for k in ('jellybear.session', 'jellybear.path')}\n"
            "data['file'] = xbmc.Player().getPlayingFile()\n"
            "with open(xbmcvfs.translatePath('%s'), 'w') as f:\n"
            "    json.dump(data, f)\n" % (PROFILE + "jb_probe.json"))
    if os.path.exists(out):
        os.unlink(out)
    try:
        kdev("builtin", "RunScript(%sjb_probe.py)" % PROFILE)
        wait_for(lambda: os.path.exists(out) and os.path.getsize(out) > 0, 15, "probe script")
        with open(out, encoding="utf-8") as f:
            return json.load(f)
    finally:
        for path in (out, script):
            if os.path.exists(path):
                os.unlink(path)


def _labels(worker, *labels) -> dict:
    return worker.rpc("XBMC.GetInfoLabels", {"labels": list(labels)})


def _booleans(worker, *conditions) -> dict:
    return worker.rpc("XBMC.GetInfoBooleans", {"booleans": list(conditions)})


def label(worker, string_id: int) -> str:
    """One of our strings in the worker's GUI language (Kodi falls back to en_gb)."""
    import po
    with open(os.path.join(os.path.dirname(worker.addon_data), "..", "guisettings.xml"),
              encoding="utf-8") as f:
        found = re.search(r'id="locale.language"[^>]*>resource\.language\.(\w+)<', f.read())
    language = found.group(1) if found else "en_gb"
    try:
        return po.lookup(language)(string_id)
    except (OSError, KeyError):
        return po.lookup("en_gb")(string_id)


def pick_in_dialog(worker, label: str, timeout: float = 10) -> None:
    """Select the first entry of the open select dialog whose label contains ``label``:
    moves there with Input.Down (Input.Up for an entry above the focus)."""
    active = "Window.IsActive(selectdialog)"
    focused_key = "Container(3).ListItem(0).Label"

    def found():
        if not _booleans(worker, active)[active]:
            return None
        info = _labels(worker, "Container(3).NumItems", "Container(3).CurrentItem")
        count = int(info["Container(3).NumItems"] or 0)
        current = int(info["Container(3).CurrentItem"] or 0)
        if not count or not current:
            return None
        offsets = list(range(1 - current, count - current + 1))
        keys = ["Container(3).ListItem(%d).Label" % n for n in offsets]
        labels = _labels(worker, *keys)
        hits = [n for n, key in zip(offsets, keys) if label in labels[key]]
        # first in list order; a tuple, since offset 0 is falsy
        return (min(hits, key=lambda n: n + current),) if hits else None
    offset = wait_for(found, timeout, "dialog entry %r" % label, interval=0.5)[0]
    for _ in range(abs(offset)):
        worker.rpc("Input.Down" if offset > 0 else "Input.Up")
    wait_for(lambda: label in _labels(worker, focused_key)[focused_key], 5,
             "entry %r focused" % label)
    worker.rpc("Input.Select")
    # the dialog closes (or a new one opens); never read the old one for the next pick
    try:
        wait_for(lambda: not _booleans(worker, active)[active]
                 or label not in _labels(worker, focused_key)[focused_key], 3, "dialog left",
                 interval=0.1)
    except AssertionError:
        logging.getLogger(__name__).warning(
            "pick %r: the dialog still shows it after 3 s; the next pick may read it", label)


def confirm_yes(worker, timeout: float = 10) -> None:
    """Press "Yes" in the open yes/no dialog."""
    active = "Window.IsActive(yesnodialog)"
    wait_for(lambda: _booleans(worker, active)[active], timeout, "yes/no dialog", interval=0.5)
    focus = "Control.HasFocus(11)"

    def focused():
        if _booleans(worker, focus)[focus]:
            return True
        worker.rpc("Input.ExecuteAction", {"action": "left"})
        return False
    wait_for(focused, 5, "yes focused", interval=0.3)
    worker.rpc("Input.Select")
    wait_for(lambda: not _booleans(worker, active)[active], timeout, "yes/no dialog closed",
             interval=0.3)


def focus_in_videos(worker, kdev, path: str, dbid: int) -> None:
    """Open the Videos window at ``path`` and move the focus to the item with ``dbid``."""
    kdev("builtin", "ActivateWindow(Videos,%s,return)" % path)
    wait_for(lambda: _labels(worker, "System.CurrentWindow")["System.CurrentWindow"]
             == "Videos", 10, "videos window")
    wait_for(lambda: _labels(worker, "Container.FolderPath")["Container.FolderPath"]
             .split("?")[0] == path.split("?")[0], 10, "folder %s" % path)

    def focused() -> bool:
        if _labels(worker, "ListItem.DBID")["ListItem.DBID"] == str(dbid):
            return True
        kdev("action", "down")
        return False
    wait_for(focused, 15, "item %d focused" % dbid, interval=0.5)


def context_menu(worker, wanted: str = "") -> dict:
    """Open Kodi's context menu of the focused item: {label: control id}, once it shows
    ``wanted`` (or any entry)."""
    worker.rpc("Input.ContextMenu")
    active = "Window.IsActive(contextmenu)"
    wait_for(lambda: _booleans(worker, active)[active], 10, "context menu", interval=0.3)
    keys = ["Control.GetLabel(%d)" % cid for cid in range(1001, 1041)]

    def entries():
        labels = _labels(worker, *keys)
        found = {labels[k]: 1001 + i for i, k in enumerate(keys) if labels[k]}
        return found if found and (not wanted or wanted in found) else None
    try:
        return wait_for(entries, 3, "menu entry %r" % wanted, interval=0.3)
    except AssertionError:
        return {}


def choose(worker, kdev, entries: dict, wanted: str) -> None:
    """Select ``wanted`` of an open context menu (from ``context_menu``)."""
    assert wanted in entries, (wanted, sorted(entries))
    cid = entries[wanted]
    kdev("builtin", "SetFocus(%d)" % cid)
    focus = "Control.HasFocus(%d)" % cid
    wait_for(lambda: _booleans(worker, focus)[focus], 5, "menu entry focused")
    worker.rpc("Input.Select")


_DIALOGS = ("selectdialog", "yesnodialog", "okdialog", "contextmenu")


def close_dialogs(kdev, worker=None) -> None:
    """Close open dialogs. Our menus reopen their parent when one closes: with ``worker``,
    close until none is left."""
    for _ in range(8):
        kdev("builtin", "Dialog.Close(all,true)")
        if worker is None:
            break
        time.sleep(0.5)
        conditions = ["Window.IsActive(%s)" % d for d in _DIALOGS]
        if not any(_booleans(worker, *conditions).values()):
            break
    kdev("builtin", "ActivateWindow(Home)")


def library_filter(kind: str, title: str) -> str:
    """A videodb path of our titles of that name."""
    xsp = json.dumps({"type": kind, "rules": {"and": [
        {"field": "path", "operator": "startswith", "value": [OURS]},
        {"field": "title", "operator": "is", "value": [title]}]}}, separators=(",", ":"))
    return "videodb://%s/titles/?xsp=%s" % (kind, urllib.parse.quote(xsp))


def reset_resume_from_menu(worker, kdev, movie: dict) -> None:
    """Kodi's own "Reset resume position" of the movie's context menu.

    JSON-RPC has no equivalent: SetMovieDetails with only a resume point announces no
    VideoLibrary.OnUpdate (Kodi announces it for a changed playcount or lastplayed only);
    the menu's job does (CVideoDatabase::DeleteResumeBookMark).
    """
    try:
        focus_in_videos(worker, kdev, library_filter("movies", movie["title"]),
                        movie["movieid"])
        entries = context_menu(worker, "Reset resume position")
        choose(worker, kdev, entries, "Reset resume position")
    finally:
        close_dialogs(kdev, worker)


def dialog_labels(worker) -> list:
    """The entries of the open select dialog, in list order; empty when none is open."""
    active = "Window.IsActive(selectdialog)"
    if not _booleans(worker, active)[active]:
        return []
    info = _labels(worker, "Container(3).NumItems", "Container(3).CurrentItem")
    count = int(info["Container(3).NumItems"] or 0)
    current = int(info["Container(3).CurrentItem"] or 0)
    if not count or not current:
        return []
    keys = ["Container(3).ListItem(%d).Label" % n for n in range(1 - current, count - current + 1)]
    labels = _labels(worker, *keys)
    return [labels[k] for k in keys]


INFO_WINDOW = "Window.IsActive(movieinformation)"
INFO_LABELS = ("DBID", "DBType", "Title", "FileNameAndPath")


def info_labels(worker, *extra: str):
    """The item of the open video info dialog: {"DBID", "DBType", "Title",
    "FileNameAndPath", *extra} from its ListItem labels; None while none shows one."""
    if not _booleans(worker, INFO_WINDOW)[INFO_WINDOW]:
        return None
    names = INFO_LABELS + extra
    labels = _labels(worker, *["ListItem.%s" % n for n in names])
    seen = {n: labels["ListItem.%s" % n] for n in names}
    return seen if seen["DBID"] else None


def no_info_dialog(worker, kdev) -> None:
    """Close every dialog and wait until no video info dialog is left."""
    close_dialogs(kdev)
    wait_for(lambda: not _booleans(worker, INFO_WINDOW)[INFO_WINDOW], 10, "info dialog closed",
             interval=0.3)


def open_info(worker, kdev, title: str, path: str, dbid: int, media_type: str,
              folder: bool = False):
    """Open Kodi's info dialog the way a skin script does: ``Dialog().info`` on a bare
    ``ListItem(title, path)`` that carries only its dbid and media type (Nightcity's
    next_episode and info). The dialog's item, read while it is open (``info_labels``);
    None when Kodi opened nothing. Closes the dialog."""
    out = os.path.join(worker.addon_data, "jb_info.json")
    script = os.path.join(worker.addon_data, "jb_info.py")
    no_info_dialog(worker, kdev)      # a dialog left open must not pass for this one
    with open(script, "w", encoding="utf-8") as f:
        f.write(
            "import json, xbmcgui, xbmcvfs\n"
            "item = xbmcgui.ListItem(%r, path=%r)\n"
            "%s"
            "tag = item.getVideoInfoTag()\n"
            "tag.setDbId(%d)\n"
            "tag.setMediaType(%r)\n"
            "shown = xbmcgui.Dialog().info(item)\n"
            # Dialog().info returns once the dialog is closed, or at once when none opened
            "with open(xbmcvfs.translatePath(%r), 'w') as f:\n"
            "    json.dump({'returned': shown}, f)\n"
            % (title, path, "item.setIsFolder(True)\n" if folder else "", dbid, media_type,
               PROFILE + "jb_info.json"))
    if os.path.exists(out):
        os.unlink(out)
    offset = log_offset(worker)
    failed = False
    try:
        kdev("builtin", "RunScript(%sjb_info.py)" % PROFILE)

        def shown():
            seen = info_labels(worker)
            if seen:
                return seen
            if os.path.exists(out) and os.path.getsize(out) > 0:
                return {"closed": True}       # the script ended: no dialog
            return None
        seen = wait_for(shown, 15, "info dialog of %s %d" % (media_type, dbid), interval=0.3)
        return None if "closed" in seen else seen
    except BaseException:
        failed = True
        # a probe script that raised in Kodi leaves its traceback only in kodi.log
        print("kodi.log of the info probe:\n" + "\n".join(
            line for line in log_since(worker, offset).splitlines()
            if "jb_info" in line or "Traceback" in line or "Error" in line))
        raise
    finally:
        try:
            no_info_dialog(worker, kdev)
            wait_for(lambda: os.path.exists(out), 10, "info script ended", interval=0.3)
        except Exception as exc:
            if not failed:
                raise
            # keep the first failure on top
            print("cleanup after the failed info probe: %s" % exc)
        finally:
            for name in (out, script):
                if os.path.exists(name):
                    os.unlink(name)


CLEAN_DONE = re.compile(r"Cleaning videodatabase done\. Operation took (\d+) ms")
CLEAN_REFUSED = "CleanLibrary is not possible while scanning or cleaning"
CHECK_EXISTS = "kodi_action=check_exists"
SCANNING = "Library.IsScanningVideo"


def kodi_clean(worker, params: dict, timeout: float = 300) -> dict:
    """Run Kodi's ``VideoLibrary.Clean`` and wait for its end in kodi.log. Kodi refuses a
    clean while a scan runs (our scan signal after a start): asked again until it runs.

    {"ms": Kodi's own "Operation took", "check_exists": the plugin paths Kodi asked us
    (one CScriptRunner line per call), "offset": the log offset before the clean}."""
    end = time.monotonic() + timeout

    def started():
        wait_for(lambda: not _booleans(worker, SCANNING)[SCANNING], 60, "no video scan")
        offset = log_offset(worker)
        worker.rpc("VideoLibrary.Clean", params)

        def answered():
            log = log_since(worker, offset)
            return "refused" if CLEAN_REFUSED in log else CLEAN_DONE.search(log)
        found = wait_for(answered, max(end - time.monotonic(), 1),
                         "Kodi's clean %r done" % (params,), interval=0.5)
        if found == "refused":
            print("Kodi refused the clean (a scan ran); asking again")
            return None
        return offset, found
    offset, found = wait_for(started, timeout, "Kodi's clean %r ran" % (params,), interval=1)
    lines = [line for line in log_since(worker, offset).splitlines()
             if "CScriptRunner: running add-on script" in line and CHECK_EXISTS in line]
    found_urls = [re.search(r"\('(plugin://[^']*)'", line) for line in lines]
    assert all(found_urls), "check_exists line of another shape: %r" % lines
    calls = [m.group(1) for m in found_urls]
    return {"ms": int(found.group(1)), "check_exists": calls, "offset": offset}


def container_ids(worker, media_type: str) -> list:
    """The DBIDs of the items of that type in the focused window's container, in order."""
    count = int(_labels(worker, "Container.NumItems")["Container.NumItems"] or 0)
    # absolute 0 is ".." when Kodi shows it; one more covers the last item then
    keys = [("Container.ListItemAbsolute(%d).DBID" % i,
             "Container.ListItemAbsolute(%d).DBType" % i) for i in range(count + 1)]
    labels = _labels(worker, *[k for pair in keys for k in pair])
    return [int(labels[i]) for i, t in keys if labels[t] == media_type and labels[i]]
