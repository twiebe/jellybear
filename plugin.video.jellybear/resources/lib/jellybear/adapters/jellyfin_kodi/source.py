"""jellyfin-kodi's jellyfin.db and settings.xml, read and never written (R-M5)."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import xml.etree.ElementTree as ET
from typing import Callable, List, Optional
from urllib.parse import quote

from ... import log
from ...domain.jellyfin_kodi import JfkMissing, JfkRow, JfkUnreadable, removal_order

_log = log.get("jfk")
ADDON_ID = "plugin.video.jellyfin"
_REQUIRED = ("jellyfin_id", "media_type", "kodi_id", "kodi_fileid", "kodi_pathid", "parent_id")


class JellyfinKodiSource:
    def __init__(self, database_dir: str, addon_data_dir: str,
                 has_addon: Callable[[str], bool],
                 addon_enabled: Callable[[str], bool]) -> None:
        """``has_addon``: installed, enabled or not; ``addon_enabled``: installed and on."""
        self._db_path = os.path.join(database_dir, "jellyfin.db")
        self._settings_path = os.path.join(addon_data_dir, "settings.xml")
        self._has_addon = has_addon
        self._addon_enabled = addon_enabled

    def found(self) -> bool:
        return bool(self._has_addon(ADDON_ID)) or os.path.exists(self._db_path)

    def enabled(self) -> bool:
        return bool(self._addon_enabled(ADDON_ID))

    def rows(self) -> List[JfkRow]:
        conn = self._connect()
        try:
            self._check_columns(conn)
            cur = conn.execute(
                "SELECT jellyfin_id, media_type, kodi_id, kodi_fileid, kodi_pathid, parent_id "
                "FROM jellyfin WHERE kodi_id IS NOT NULL ORDER BY rowid")
            found = []
            for r in cur.fetchall():
                try:
                    found.append(JfkRow(str(r[0]), str(r[1]), int(r[2]), _opt(r[3]), _opt(r[4]),
                                        _opt(r[5])))
                except (ValueError, TypeError):
                    _log.warning("jellyfin-kodi mapping row %s skipped: ids are not integers",
                                r[0])
        except sqlite3.Error as exc:
            raise JfkUnreadable(str(exc))
        finally:
            conn.close()
        return removal_order(found)

    def fingerprint(self) -> str:
        conn = self._connect()
        try:
            self._check_columns(conn)
            digest = hashlib.sha1()
            for r in conn.execute(
                    "SELECT jellyfin_id, media_type, kodi_id, kodi_fileid, kodi_pathid, parent_id "
                    "FROM jellyfin ORDER BY jellyfin_id, rowid"):
                digest.update(repr(tuple(r)).encode("utf-8"))
        except sqlite3.Error as exc:
            raise JfkUnreadable(str(exc))
        finally:
            conn.close()
        return digest.hexdigest()

    def direct_paths(self) -> bool:
        return self._setting("useDirectPaths") == "1"

    def _connect(self) -> sqlite3.Connection:
        if not os.path.exists(self._db_path):
            raise JfkMissing("no jellyfin.db")
        try:
            return sqlite3.connect("file:%s?mode=ro" % quote(self._db_path), uri=True, timeout=2)
        except sqlite3.Error as exc:
            raise JfkUnreadable(str(exc))

    @staticmethod
    def _check_columns(conn: sqlite3.Connection) -> None:
        try:
            have = {r[1] for r in conn.execute("PRAGMA table_info(jellyfin)").fetchall()}
        except sqlite3.Error as exc:
            raise JfkUnreadable(str(exc))
        missing = [c for c in _REQUIRED if c not in have]
        if missing:
            raise JfkUnreadable("jellyfin table lacks: %s" % ", ".join(missing))

    def _setting(self, name: str) -> str:
        try:
            for el in ET.parse(self._settings_path).getroot().iter("setting"):
                if el.get("id") == name:
                    return (el.text or "").strip()
        except (OSError, ET.ParseError):
            pass
        return ""


def _opt(value: object) -> Optional[int]:
    return None if value is None else int(value)  # type: ignore[call-overload]
