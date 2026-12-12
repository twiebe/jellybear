"""What browse mode needs from a media server, in domain types. The adapter raises
AuthRejected (401), ServerRefused (another error status) or ConnectionLost."""
from __future__ import annotations

from typing import List, Protocol

from jellybear.domain.browse import BrowseEntry
from jellybear.domain.model import Library


class BrowseSource(Protocol):
    def views(self) -> List[Library]: ...

    def children(self, parent_id: str) -> List[BrowseEntry]:
        """All of one folder's children, in server order: Kodi gets the whole list, so the
        skin's own jump and sort work on all of it."""

    def playlists(self, view_id: str) -> List[BrowseEntry]: ...

    def name(self, item_id: str) -> str:
        """A folder's or playlist's name, "" when the server gives none."""

    def playlist_items(self, playlist_id: str) -> List[BrowseEntry]:
        """All of one playlist, in server order."""

    def first_media_type(self, playlist_id: str) -> str:
        """The MediaType of a playlist's first item, "" for an empty playlist."""

    def item(self, item_id: str) -> List[BrowseEntry]:
        """One title as its line in a folder shows it, cast included; [] when the server has
        none of that id for the user."""
