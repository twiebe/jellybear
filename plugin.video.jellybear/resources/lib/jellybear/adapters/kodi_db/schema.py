"""Kodi video DB schema gate: which family it is and whether it has our columns."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Tuple

from jellybear.domain.errors import SchemaMismatch
from jellybear.ports.library_store import StoreBusy

# The video DB versions Jellybear writes to, tested: Kodi 21 is MyVideos131 only; the Kodi 22
# family runs from 143 (22.0a3) to 150 (22.0rc2) and 151 (master). A later version is
# refused until a release raises the bound.
KODI21_VERSION = 131
KODI22_VERSIONS = (143, 151)

# Columns the video SQL (sql_video.py) writes or reads, per table. The gate refuses a DB
# without them. Every column an INSERT or UPDATE in sql_video.py names must be here or in
# OPTIONAL_VIDEO; tests/adapters/test_schema.py checks that against the SQL text.
REQUIRED_VIDEO: Dict[str, Tuple[str, ...]] = {
    "path": ("idPath", "strPath", "strContent", "strScraper", "noUpdate", "idParentPath",
             "useFolderNames"),
    "files": ("idFile", "idPath", "strFilename", "playCount", "lastPlayed", "dateAdded"),
    "movie": (
        "idMovie", "idFile", "c00", "c01", "c02", "c03", "c04", "c05", "c06", "c07",
        "c09", "c10", "c11", "c12", "c14", "c15", "c16", "c18", "c19", "c21", "c23",
        "premiered", "idSet",
    ),
    "tvshow": (
        "idShow", "c00", "c01", "c02", "c04", "c05", "c08", "c09", "c10", "c12",
        "c13", "c14", "c15", "c16",
    ),
    "tvshowlinkpath": ("idShow", "idPath"),
    "seasons": ("idSeason", "idShow", "season", "name"),
    "episode": (
        "idEpisode", "idFile", "c00", "c01", "c03", "c04", "c05", "c09", "c10",
        "c12", "c13", "c14", "c15", "c16", "c18", "c19", "c20", "idShow", "idSeason",
    ),
    "musicvideo": (
        "idMVideo", "idFile", "c00", "c04", "c05", "c06", "c08", "c09", "c10", "c11",
        "c12", "c13", "c14", "c15", "premiered",
    ),
    "sets": ("idSet", "strSet", "strOverview"),
    "uniqueid": ("uniqueid_id", "media_id", "media_type", "value", "type"),
    "rating": ("rating_id", "media_id", "media_type", "rating_type", "rating", "votes"),
    "genre": ("genre_id", "name"),
    "genre_link": ("genre_id", "media_id", "media_type"),
    "studio": ("studio_id", "name"),
    "studio_link": ("studio_id", "media_id", "media_type"),
    "country": ("country_id", "name"),
    "country_link": ("country_id", "media_id", "media_type"),
    "actor": ("actor_id", "name"),
    "actor_link": ("actor_id", "media_id", "media_type", "role", "cast_order"),
    "director_link": ("actor_id", "media_id", "media_type"),
    "writer_link": ("actor_id", "media_id", "media_type"),
    "art": ("art_id", "media_id", "media_type", "type", "url"),
    "streamdetails": (
        "idFile", "iStreamType", "strVideoCodec", "fVideoAspect", "iVideoWidth",
        "iVideoHeight", "iVideoDuration", "strStereoMode", "strHdrType",
        "strAudioCodec", "iAudioChannels", "strAudioLanguage", "strSubtitleLanguage",
    ),
    "bookmark": ("idBookmark", "idFile", "timeInSeconds", "totalTimeInSeconds", "player", "type"),
    "videoversion": ("idFile", "idMedia", "media_type", "itemType", "idType"),
    "videoversiontype": ("id", "name", "owner", "itemType"),
    "tag": ("tag_id", "name"),
    "tag_link": ("tag_id", "media_id", "media_type"),
}

# Kodi 22 columns, written only when the profile's `columns` has them.
OPTIONAL_VIDEO: Dict[str, Tuple[str, ...]] = {
    "movie": ("originalLanguage",),
    "streamdetails": ("strHdrDetail",),
}


@dataclass(frozen=True)
class SchemaProfile:
    family: str  # "kodi21" | "kodi22"
    version: int
    itemtype_version: int
    itemtype_extra: int
    columns: Dict[str, FrozenSet[str]] = field(default_factory=dict)


def is_busy(exc: sqlite3.Error) -> bool:
    """SQLITE_BUSY or SQLITE_LOCKED: another connection holds the lock, try again later."""
    msg = str(exc).lower()
    return isinstance(exc, sqlite3.OperationalError) and (
        "database is locked" in msg or "busy" in msg)


def _probe_failed(what: str, exc: sqlite3.Error) -> Exception:
    """A locked DB is busy, not unknown: the caller tries again later (I3)."""
    if is_busy(exc):
        return StoreBusy("Kodi DB locked while reading %s: %s" % (what, exc))
    return SchemaMismatch(["%s: %s" % (what, exc)])


def _version(conn: sqlite3.Connection) -> int:
    try:
        row = conn.execute("SELECT idVersion FROM version").fetchone()
    except sqlite3.Error as exc:
        raise _probe_failed("version table", exc) from exc
    if row is None:
        raise SchemaMismatch(["version"])
    return int(row[0])


def _columns(conn: sqlite3.Connection) -> Dict[str, FrozenSet[str]]:
    out: Dict[str, FrozenSet[str]] = {}
    try:
        tables = [
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        ]
        for table in tables:
            out[table] = frozenset(
                r[1] for r in conn.execute('PRAGMA table_info("%s")' % table.replace('"', '""'))
            )
    except sqlite3.Error as exc:
        raise _probe_failed("columns", exc) from exc
    return out


def detect(conn: sqlite3.Connection) -> SchemaProfile:
    v = _version(conn)
    if v == KODI21_VERSION:
        family, itype = "kodi21", (0, 1)
    elif KODI22_VERSIONS[0] <= v <= KODI22_VERSIONS[1]:
        family, itype = "kodi22", (1, 2)
    else:
        raise SchemaMismatch(["version %d" % v])
    return SchemaProfile(family, v, itype[0], itype[1], _columns(conn))


def check(conn: sqlite3.Connection, profile: SchemaProfile) -> List[str]:
    cols = profile.columns or _columns(conn)
    missing: List[str] = []
    for table, names in REQUIRED_VIDEO.items():
        have = cols.get(table, frozenset())
        missing.extend("%s.%s" % (table, n) for n in names if n not in have)
    return missing


def open_checked(path: str, timeout: float = 5.0) -> Tuple[sqlite3.Connection, SchemaProfile]:
    """Open the DB and gate it; the file is not modified.

    Opened read-only (uri mode=ro) for the check, waiting ``timeout`` seconds for a lock.
    On success the read-only connection is closed and a normal one is returned for the
    writer. A DB still locked raises StoreBusy, an unknown one SchemaMismatch.
    """
    probe = sqlite3.connect("file:%s?mode=ro" % _quote(path), uri=True, timeout=timeout)
    try:
        profile = detect(probe)
        missing = check(probe, profile)
    finally:
        probe.close()
    if missing:
        raise SchemaMismatch(missing)
    return sqlite3.connect(path, timeout=30), profile


def _quote(path: str) -> str:
    from urllib.parse import quote

    return quote(path)
