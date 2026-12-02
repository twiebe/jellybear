"""Helpers for the onboarding end to end: a worker with no Jellybear connection, jellyfin-kodi
switched on or off and its mapping, the yes/no dialog's buttons, screenshots.

The worker keeps jellyfin-kodi signed in from the pool template (its rows in Kodi's DBs, its
mapping in ``Database/jellyfin.db``). ``start_fresh`` seeds Jellybear with no connection over
that. ``save_state`` and ``restore_state`` put back what the worker had before.
"""
import glob
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time

from kdev_helpers import (OURS, _booleans, _labels, jellybear_db, log_since, remove_kodi,
                          seed_tool, wait_for)
from migration_helpers import (CONNECT_MSG_OFF, _jfk_settings, fresh_jellyfin_db, jellyfin_db,
                               jellyfin_kodi_setting, restore, snapshot)

JFK_ID = "plugin.video.jellyfin"
OPEN_ROOT = "ActivateWindow(Videos,%s,return)" % OURS
YES, NO, CUSTOM = 11, 10, 12   # the yes/no dialog's buttons
HEADING, TEXT = 1, 9        # its heading and text
# app/onboarding.py
CONTINUED_KEY = "jellyfin_kodi.continued"
DISABLE_OFFERED_KEY = "jellyfin_kodi.disable_offered"
_STARTED = "jellybear.composition: video database"      # the service's first line


def _addons_db(worker) -> str:
    folder = os.path.dirname(worker.video_db)
    return max(glob.glob(os.path.join(folder, "Addons*.db")),
               key=lambda p: int(os.path.basename(p)[len("Addons"):-len(".db")]))


def jfk_enabled_in_db(worker) -> bool:
    con = sqlite3.connect(_addons_db(worker))
    try:
        return bool(con.execute("SELECT enabled FROM installed WHERE addonID=?",
                                (JFK_ID,)).fetchone()[0])
    finally:
        con.close()


def set_jfk_enabled(worker, on: bool) -> None:
    """jellyfin-kodi on or off in Kodi's add-on DB; only while Kodi is stopped."""
    con = sqlite3.connect(_addons_db(worker))
    try:
        con.execute("UPDATE installed SET enabled=? WHERE addonID=?", (int(on), JFK_ID))
        con.commit()
    finally:
        con.close()
    _keep_jfk_off(worker, not on)


def _keep_jfk_off(worker, off: bool) -> None:
    """jellyfin-kodi in kdev's keep-disabled list or not: ``kdev up`` enables every mounted
    add-on that is not in it."""
    keep = os.path.join(os.path.dirname(worker.log), "kodi-dev-keep-disabled")
    try:
        with open(keep, encoding="utf-8") as f:
            ids = set(f.read().split())
    except FileNotFoundError:
        ids = set()
    ids = ids | {JFK_ID} if off else ids - {JFK_ID}
    if ids:
        with open(keep, "w", encoding="utf-8") as f:
            f.write("\n".join(sorted(ids)) + "\n")
    elif os.path.exists(keep):
        os.unlink(keep)


def jfk_enabled(worker) -> bool:
    """jellyfin-kodi's state as the running Kodi has it."""
    return worker.rpc("Addons.GetAddonDetails",
                      {"addonid": JFK_ID, "properties": ["enabled"]})["addon"]["enabled"]


def empty_jfk_mapping(worker) -> None:
    """jellyfin-kodi's mapping without rows (its views stay); only while Kodi is stopped."""
    con = sqlite3.connect(jellyfin_db(worker))
    try:
        con.execute("DELETE FROM jellyfin")
        con.commit()
    finally:
        con.close()


def jfk_library_names(worker) -> list:
    """The names jellyfin-kodi's "remove libraries" lists: its synced libraries."""
    folder = os.path.join(os.path.dirname(worker.addon_data), JFK_ID)
    with open(os.path.join(folder, "sync.json"), encoding="utf-8") as f:
        whitelist = [x.replace("Mixed:", "") for x in json.load(f)["Whitelist"]]
    con = sqlite3.connect("file:%s?mode=ro" % jellyfin_db(worker), uri=True)
    try:
        names = dict(con.execute("SELECT view_id, view_name FROM view").fetchall())
    finally:
        con.close()
    return [names[x] for x in whitelist if x in names]


def skin_onboarded(worker) -> None:
    """Nightcity's tour marked done (it covers every window otherwise); Kodi stopped."""
    path = os.path.join(os.path.dirname(worker.addon_data), "skin.nightcity", "settings.xml")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        text = f.read()
    done = '<setting id="nc.onboard" type="string">done</setting>'
    found = re.findall(r'<setting id="nc.onboard"[^>]*>[^<]*</setting>|'
                       r'<setting id="nc.onboard"[^>]*/>', text)
    if found:
        text = text.replace(found[0], done)
    else:
        text = text.replace("</settings>", "    %s\n</settings>" % done)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def restart(worker, kdev, edit=None) -> None:
    """Remove Kodi, ``edit()`` the profile, start it again; returns once our service runs
    and Home shows. Unlike ``restart_kodi`` it needs no connection (no websocket)."""
    subprocess.run(["docker", "stop", "-t", "30", "kodi-dev-%s-kodi-1" % worker.name],
                   check=True, stdout=subprocess.DEVNULL)
    remove_kodi(worker.name)
    skin_onboarded(worker)
    if edit is not None:
        edit()
    kdev("up")
    wait_for(lambda: _STARTED in log_since(worker, 0), 90, "jellybear service start",
             interval=1)
    home = "Window.IsActive(home)"
    wait_for(lambda: _booleans(worker, home)[home], 60, "home window", interval=1)


def start_fresh(worker, kdev, jfk_on: bool) -> None:
    """Jellybear with no connection, Kodi's DBs and jellyfin-kodi's mapping from the
    template, jellyfin-kodi on or off, its connect toast off."""
    def edit():
        seed_tool().seed(worker.name, [], replace=True)
        fresh_jellyfin_db(worker)
        set_jfk_enabled(worker, jfk_on)
        jellyfin_kodi_setting(worker, "connectMsg", CONNECT_MSG_OFF)
    restart(worker, kdev, edit)


def save_state(worker, folder: str) -> dict:
    """Copies of the DBs, jellyfin-kodi's mapping and settings and Jellybear's secrets."""
    snapshot(worker, folder)
    shutil.copyfile(os.path.join(worker.addon_data, "secrets.json"),
                    os.path.join(folder, "secrets.json"))
    con = sqlite3.connect(os.path.join(folder, "jellyfin.db"))
    src = sqlite3.connect("file:%s?mode=ro" % jellyfin_db(worker), uri=True)
    try:
        src.backup(con)
    finally:
        src.close()
        con.close()
    with open(_jfk_settings(worker), encoding="utf-8") as f:
        connect_msg = re.findall(r'<setting id="connectMsg"[^>]*>[^<]*</setting>', f.read())
    assert len(connect_msg) == 1, connect_msg
    return {"enabled": jfk_enabled_in_db(worker), "connectMsg": connect_msg[0]}


def restore_state(worker, kdev, folder: str, saved: dict) -> None:
    """``save_state``'s copies back, Kodi started again."""
    def extras():
        shutil.copyfile(os.path.join(folder, "secrets.json"),
                        os.path.join(worker.addon_data, "secrets.json"))
        target = jellyfin_db(worker)
        for extra in ("-wal", "-shm"):
            if os.path.exists(target + extra):
                os.unlink(target + extra)
        shutil.copyfile(os.path.join(folder, "jellyfin.db"), target)
        set_jfk_enabled(worker, saved["enabled"])
        jellyfin_kodi_setting(worker, "connectMsg", saved["connectMsg"])
        skin_onboarded(worker)
    restore(worker, kdev, folder, extras)


def meta(worker, key: str) -> str:
    rows = jellybear_db(worker, "SELECT value FROM meta WHERE key=?", (key,))
    return rows[0][0] if rows else ""


def stored_connections(worker) -> int:
    return jellybear_db(worker, "SELECT COUNT(*) FROM connection")[0][0]


def heading(worker) -> str:
    return _labels(worker, "Control.GetLabel(%d)" % HEADING)["Control.GetLabel(%d)" % HEADING]


def text(worker) -> str:
    return _labels(worker, "Control.GetLabel(%d)" % TEXT)["Control.GetLabel(%d)" % TEXT]


def wait_dialog(worker, wanted_heading: str, timeout: float = 30) -> None:
    """The yes/no dialog headed ``wanted_heading`` is open."""
    active = "Window.IsActive(yesnodialog)"
    wait_for(lambda: _booleans(worker, active)[active] and heading(worker) == wanted_heading,
             timeout, "dialog %r" % wanted_heading, interval=0.5)


def press(worker, kdev, button: int) -> None:
    """Press one of the yes/no dialog's buttons; the dialog closes. A click, not Input.Select:
    a key right after Kodi's start can go to a notification and get lost."""
    before = heading(worker)
    kdev("builtin", "SendClick(%d)" % button)
    active = "Window.IsActive(yesnodialog)"
    wait_for(lambda: not _booleans(worker, active)[active] or heading(worker) != before, 10,
             "dialog %r closed" % before, interval=0.2)


def screenshot(worker, kdev, name: str) -> str:
    """A PNG of the screen; copied into ``$KDEV_SCREENSHOTS`` when set. Its path."""
    toast = "Window.IsActive(notification)"
    # another add-on's start-up toast would cover the shot
    wait_for(lambda: not _booleans(worker, toast)[toast], 20, "toast gone", interval=0.5)
    time.sleep(1)       # the dialog's opening animation and focus
    prefix = "k22" if "22" in worker.name.rsplit("-", 1)[0] else "k21"
    path = kdev("screenshot", "%s-%s" % (prefix, name)).strip().splitlines()[-1]
    wait_for(lambda: os.path.exists(path), 10, "screenshot %s" % path)
    target = os.environ.get("KDEV_SCREENSHOTS")
    if target:
        os.makedirs(target, exist_ok=True)
        path = shutil.copy(path, os.path.join(target, "%s-%s.png" % (prefix, name)))
    print("\nscreenshot: %s" % path)
    return path
