"""Read-only view of jellyfin-kodi's state."""
from __future__ import annotations

from typing import List, Protocol

from ..domain.jellyfin_kodi import JfkRow


class JfkSource(Protocol):
    def found(self) -> bool:
        """The add-on is installed or its jellyfin.db exists."""

    def rows(self) -> List[JfkRow]:
        """The mapping in removal order. Raises JfkUnreadable."""

    def fingerprint(self) -> str:
        """sha1 hex over (jellyfin_id, media_type, kodi_id, kodi_fileid, kodi_pathid,
        parent_id) ordered by jellyfin_id, rowid. Raises JfkUnreadable."""

    def direct_paths(self) -> bool: ...

    def enabled(self) -> bool:
        """The add-on is installed and enabled."""
