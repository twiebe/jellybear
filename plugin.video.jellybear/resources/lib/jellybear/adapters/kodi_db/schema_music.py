"""Kodi music DB schema gate: the version is a tested one and it has our columns."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Tuple

from jellybear.domain.errors import SchemaMismatch

from .schema import _columns, _quote, _version

# The music DB versions Jellybear writes to, tested: Kodi 21 is MyMusic83 only; Kodi 22 is
# 84 (22.0rc2) and 85 (master, adds AUTOINCREMENT only). A later version is refused until a
# release raises the bound.
KODI21_MUSIC = 83
KODI22_MUSIC = (84, 85)

# Columns the music SQL (sql_music.py) writes or reads, per table. Every column an INSERT or
# UPDATE in sql_music.py names must be here; tests/adapters/test_schema_music.py checks it.
REQUIRED_MUSIC: Dict[str, Tuple[str, ...]] = {
    "version": ("idVersion",),
    "path": ("idPath", "strPath", "strHash"),
    "artist": (
        "idArtist", "strArtist", "strSortName", "strMusicBrainzArtistID", "strBiography",
        "strGenres", "dateAdded",
    ),
    "album": (
        "idAlbum", "strAlbum", "strArtistDisp", "strArtistSort", "strGenres",
        "strReleaseDate", "strOrigReleaseDate", "bCompilation", "strReview",
        "strReleaseType", "strMusicBrainzAlbumID", "strReleaseGroupMBID", "fRating",
        "iVotes", "dateAdded",
    ),
    "album_artist": ("idArtist", "idAlbum", "iOrder", "strArtist"),
    "song": (
        "idSong", "idAlbum", "idPath", "strArtistDisp", "strGenres", "strTitle", "iTrack",
        "iDuration", "strReleaseDate", "strFileName", "strMusicBrainzTrackID",
        "iTimesPlayed", "lastplayed", "rating", "votes", "comment", "iBitRate",
        "iSampleRate", "iChannels", "dateAdded",
    ),
    "song_artist": ("idArtist", "idSong", "idRole", "iOrder", "strArtist"),
    "song_genre": ("idGenre", "idSong", "iOrder"),
    "genre": ("idGenre", "strGenre"),
    "role": ("idRole", "strRole"),
    "art": ("art_id", "media_id", "media_type", "type", "url"),
}


@dataclass(frozen=True)
class MusicSchemaProfile:
    version: int
    columns: Dict[str, FrozenSet[str]] = field(default_factory=dict)


def detect(conn: sqlite3.Connection) -> MusicSchemaProfile:
    v = _version(conn)
    if v != KODI21_MUSIC and not KODI22_MUSIC[0] <= v <= KODI22_MUSIC[1]:
        raise SchemaMismatch(["version %d" % v])
    return MusicSchemaProfile(v, _columns(conn))


def check(profile: MusicSchemaProfile) -> List[str]:
    missing: List[str] = []
    for table, names in REQUIRED_MUSIC.items():
        have = profile.columns.get(table, frozenset())
        missing.extend("%s.%s" % (table, n) for n in names if n not in have)
    return missing


def open_music_checked(path: str,
                       timeout: float = 5.0) -> Tuple[sqlite3.Connection, MusicSchemaProfile]:
    """Open the music DB and gate it; the file is not modified (probe is mode=ro). Locked
    past ``timeout``: StoreBusy, as for the video DB."""
    probe = sqlite3.connect("file:%s?mode=ro" % _quote(path), uri=True, timeout=timeout)
    try:
        profile = detect(probe)
    finally:
        probe.close()
    missing = check(profile)
    if missing:
        raise SchemaMismatch(missing)
    return sqlite3.connect(path, timeout=30), profile
