"""Kodi's advancedsettings.xml, read in one place for what Jellybear needs of it."""
from __future__ import annotations

import xml.etree.ElementTree as ElementTree
from typing import NamedTuple, Optional

from ... import log

_log = log.get("advanced_settings")
ADVANCED_SETTINGS = "special://userdata/advancedsettings.xml"


class ExternalDbs(NamedTuple):
    video: bool     # <videodatabase>: Kodi's video library is not the local file
    music: bool     # <musicdatabase>: likewise the music library


def read_root(path: str) -> Optional[ElementTree.Element]:
    """The ``<advancedsettings>`` element; None for a missing file, a broken one (logged)
    or another root."""
    try:
        root = ElementTree.parse(path).getroot()
    except OSError:
        return None
    except ElementTree.ParseError as exc:
        _log.warning("advancedsettings.xml is not valid XML, read as empty: %s", exc)
        return None
    return root if root.tag.lower() == "advancedsettings" else None


def external_databases(path: str) -> ExternalDbs:
    """Which libraries Kodi keeps somewhere else than its local default file. As Kodi
    reads it (Database.cpp): a block is local only with an empty or sqlite3 ``<type>`` and
    no ``<host>`` (the folder of the file) and no ``<name>`` (replaces MyVideos/MyMusic);
    anything else, MySQL/MariaDB included, is elsewhere."""
    root = read_root(path)
    if root is None:
        return ExternalDbs(False, False)

    def text(element: ElementTree.Element, tag: str) -> str:
        return (element.findtext(tag) or "").strip()

    def external(tag: str) -> bool:
        element = root.find(tag)
        if element is None:
            return False
        return (text(element, "type").lower() not in ("", "sqlite3")
                or bool(text(element, "host")) or bool(text(element, "name")))

    return ExternalDbs(external("videodatabase"), external("musicdatabase"))
