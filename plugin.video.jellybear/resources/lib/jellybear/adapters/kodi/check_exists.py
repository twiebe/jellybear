"""Kodi's clean asks whether a path row with content still exists: for a plugin path under
its medialibraryscanpath it runs the plugin at that path with ``?kodi_action=check_exists``
(CPluginDirectory::CheckExists) and takes a resolved True as yes, and on Kodi 21 it deletes
the row otherwise, and with a series row its tvshowlinkpath and the show.

default.py answers here before its heavy imports: one plugin run per show and clean. Kodi
starts a fresh interpreter for each, so every module imported here is imported again each time:
only os (default.py's anyway), sqlite3 and the domain's add-on URLs, no re, urllib or typing.
Kodi 21 on x86 measured about 18 ms of script time per call, 15 of them sqlite3's own imports
(collections, functools), against 58 ms with re, urllib and typing and 165 ms with the
router's imports."""
import os
import sqlite3

from jellybear.domain.addon import SHOW_URL

# where the add-on keeps jellybear.db (composition.ADDON_DATA and DB_NAME, which this must not
# import)
ADDON_DATA = "special://profile/addon_data/plugin.video.jellybear/"
DB_NAME = "jellybear.db"
TIMEOUT_S = 0.5
_ACTION = "kodi_action=check_exists"


def asked(argv: list) -> bool:
    """The plugin call is Kodi's check_exists."""
    query = argv[2] if len(argv) > 2 else ""
    return _ACTION in query.lstrip("?").split("&")


def exists(url: str, db_path: str) -> bool:
    """``url`` is show/<cid>/<id>/ of a connection in jellybear.db, ``id`` its mapped show or a
    library of it. False for any other path. An unreadable jellybear.db (missing, locked,
    damaged) says True: a false "gone" deletes the show and its ids, a stray kept is removed
    by the drift repair."""
    row = _row(url or "")
    if row is None:
        return False
    cid, item_id = row
    try:
        db = sqlite3.connect(_read_only(db_path), uri=True, timeout=TIMEOUT_S)
    except sqlite3.Error:
        return True
    try:
        if db.execute("SELECT 1 FROM connection WHERE id = ?", (cid,)).fetchone() is None:
            return False
        return db.execute(
            "SELECT 1 FROM item_map WHERE connection_id = ? AND item_id = ?"
            " AND kodi_type = 'tvshow'"
            " UNION ALL SELECT 1 FROM item_map WHERE connection_id = ? AND library_id = ?"
            " AND kodi_type = 'tvshow'"
            " UNION ALL SELECT 1 FROM library_choice WHERE connection_id = ? AND library_id = ?"
            " LIMIT 1", (cid, item_id, cid, item_id, cid, item_id)).fetchone() is not None
    except sqlite3.Error:
        return True
    finally:
        db.close()


def _row(url: str):
    """(cid, id) of exactly SHOW_URL + <cid>/<id>/, else None."""
    if not url.startswith(SHOW_URL):
        return None
    parts = url[len(SHOW_URL):].split("/")
    if len(parts) != 3 or parts[2]:
        return None
    for part in parts[:2]:
        if part in ("", ".", "..") or "?" in part or "#" in part:
            return None
    return parts[0], parts[1]


def _read_only(path: str) -> str:
    """SQLite's URI of ``path`` for reading only: "%", "?" and "#" escaped as in a URI."""
    return "file:%s?mode=ro" % (
        path.replace("%", "%25").replace("?", "%3f").replace("#", "%23"))


def answer(argv: list) -> bool:
    """Resolve Kodi's check_exists call; False (nothing done) for any other call."""
    if not asked(argv):
        return False
    import xbmcgui
    import xbmcplugin
    try:
        import xbmcvfs
        verdict = exists(argv[0], os.path.join(xbmcvfs.translatePath(ADDON_DATA), DB_NAME))
    except Exception:   # unresolved is "gone" for Kodi: it would delete the show and its ids
        verdict = True
    xbmcplugin.setResolvedUrl(int(argv[1]), verdict, xbmcgui.ListItem())
    return True
