"""Find Kodi's video database without touching it."""
from __future__ import annotations

import os
import re
from typing import Optional, Tuple

from jellybear.domain.errors import SchemaMismatch

from .schema import KODI21_VERSION, KODI22_VERSIONS
from .schema_music import KODI21_MUSIC, KODI22_MUSIC

_NAME = re.compile(r"^MyVideos(\d+)\.db$")
_MAJOR = re.compile(r"^\s*(\d+)\.")

_KODI21 = (KODI21_VERSION, KODI21_VERSION)


def kodi_major(build_version: str) -> Optional[int]:
    """The major version from ``System.BuildVersion`` ("21.2 (21.2.0) Git:…"), else None."""
    m = _MAJOR.match(build_version or "")
    return int(m.group(1)) if m else None


def _versions(major: Optional[int]) -> Optional[Tuple[int, int]]:
    """The video DB versions of a tested Kodi major; None for any other (M9: a later
    Kodi may change what a column means without changing the columns)."""
    if major == 21:
        return _KODI21
    if major == 22:
        return KODI22_VERSIONS
    return None


def _wanted(major: Optional[int]) -> str:
    versions = _versions(major)
    if versions is None:
        return "MyVideos for Kodi %s" % (major if major is not None else "unknown")
    low, high = versions
    span = "%d" % low if high == low else "%d-%d" % (low, high)
    return "MyVideos%s for Kodi %d" % (span, major)


def video_db_path(database_dir: str, major: Optional[int]) -> str:
    """Return the video DB of the running Kodi (``major``, see kodi_major): the highest
    MyVideos<N>.db in that version's range. A newer DB left by another Kodi is not ours.

    -wal/-shm/-journal files never match. Does not ask Kodi to create or update anything;
    raises FileNotFoundError when there is no video DB at all and SchemaMismatch when
    none belongs to this Kodi version.
    """
    found = [int(m.group(1)) for m in map(_NAME.match, os.listdir(database_dir)) if m]
    if not found:
        raise FileNotFoundError("no MyVideos<N>.db in %s" % database_dir)
    versions = _versions(major)
    if versions is not None:
        low, high = versions
        fitting = [n for n in found if low <= n <= high]
        if fitting:
            return os.path.join(database_dir, "MyVideos%d.db" % max(fitting))
    raise SchemaMismatch([_wanted(major)])


_MUSIC_NAME = re.compile(r"^MyMusic(\d+)\.db$")


def _music_versions(major: Optional[int]) -> Optional[Tuple[int, int]]:
    if major == 21:
        return (KODI21_MUSIC, KODI21_MUSIC)
    if major == 22:
        return KODI22_MUSIC
    return None


def music_db_path(database_dir: str, major: Optional[int]) -> str:
    """Return the music DB of the running Kodi: MyMusic83 on Kodi 21, the highest of
    MyMusic84-85 on Kodi 22. Same rules as video_db_path."""
    found = [int(m.group(1)) for m in map(_MUSIC_NAME.match, os.listdir(database_dir)) if m]
    if not found:
        raise FileNotFoundError("no MyMusic<N>.db in %s" % database_dir)
    versions = _music_versions(major)
    if versions is not None:
        low, high = versions
        fitting = [n for n in found if low <= n <= high]
        if fitting:
            return os.path.join(database_dir, "MyMusic%d.db" % max(fitting))
    raise SchemaMismatch(["MyMusic for Kodi %s" % (major if major is not None else "unknown")])
