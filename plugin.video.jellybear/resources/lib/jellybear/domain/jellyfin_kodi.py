"""jellyfin-kodi's mapping rows, as Jellybear's migration sees them."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional, Set, Tuple

from .errors import JellybearError
from .model import removal_rank

VIDEO_TYPES = ("episode", "season", "tvshow", "movie", "musicvideo", "set")
MUSIC_TYPES = ("song", "album", "artist")


class JfkUnreadable(JellybearError):
    """jellyfin.db is missing, locked or not shaped as expected."""


class JfkMissing(JfkUnreadable):
    """There is no jellyfin.db: jellyfin-kodi is installed but never synced."""


@dataclass(frozen=True)
class JfkRow:
    jellyfin_id: str
    media_type: str
    kodi_id: int
    file_id: Optional[int]
    path_id: Optional[int]
    parent_id: Optional[int]

    @property
    def kodi_db(self) -> str:
        return "music" if self.media_type in MUSIC_TYPES else "video"


def removal_order(rows: Iterable[JfkRow]) -> List[JfkRow]:
    """Children before parents, then by Kodi id; exact duplicates (pooled shows) once, unknown
    types dropped. Rows that share a Kodi id but differ otherwise are all kept: the identity
    check decides which one is live."""
    seen: Set[Tuple[str, int, Optional[int], Optional[int], Optional[int]]] = set()
    kept: List[JfkRow] = []
    for row in rows:
        if row.media_type not in VIDEO_TYPES and row.media_type not in MUSIC_TYPES:
            continue
        key = (row.media_type, row.kodi_id, row.file_id, row.path_id, row.parent_id)
        if key in seen:
            continue
        seen.add(key)
        kept.append(row)
    return sorted(kept, key=lambda r: (removal_rank(r.media_type), r.kodi_id))
