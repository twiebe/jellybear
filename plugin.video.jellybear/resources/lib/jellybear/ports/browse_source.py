"""What browse mode needs from a media server, in domain types. The adapter raises
AuthRejected (401), ServerRefused (another error status) or ConnectionLost."""
from __future__ import annotations

from typing import List, Protocol, Tuple

from jellybear.domain.browse import BrowseEntry
from jellybear.domain.model import Library


class BrowseSource(Protocol):
    def views(self) -> List[Library]: ...

    def children(self, parent_id: str, start: int, limit: int) -> Tuple[List[BrowseEntry], int]:
        """One page of a folder's children and the server's total."""

    def playlists(self, view_id: str) -> List[BrowseEntry]: ...

    def playlist_items(self, playlist_id: str) -> List[BrowseEntry]:
        """All of one playlist, in server order."""
