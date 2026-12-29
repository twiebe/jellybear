"""What Jellybear needs from a media server, in domain types: the adapter reads the wire
format, raises AuthRejected (401), ServerRefused (another error status) or ConnectionLost."""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional, Protocol, Sequence, Tuple

from jellybear.domain.model import (ItemKind, Library, PlaySource, Segment, ServerItem,
                                    UserData)
from jellybear.domain.deleting import Target
from jellybear.domain.playlists import Playlist


class MediaServer(Protocol):
    def public_users(self) -> List[str]: ...
    def authenticate(self, user: str, password: str) -> Tuple[str, str]: ...
    def quick_connect_enabled(self) -> bool: ...
    def quick_connect_start(self) -> Tuple[str, str]: ...
    def quick_connect_state(self, secret: str) -> bool: ...
    def quick_connect_finish(self, secret: str) -> Tuple[str, str]: ...
    def user_name(self) -> str: ...
    def logout(self, timeout: Optional[Tuple[float, float]] = None) -> None: ...

    def libraries(self) -> List[Library]: ...
    def items(self, library_id: str, kinds: Sequence[ItemKind], start: int, limit: int,
              since: Optional[datetime] = None,
              ids: Optional[Sequence[str]] = None,
              parent_id: Optional[str] = None) -> Tuple[List[ServerItem], int]:
        """Newest first. ``parent_id`` (e.g. a boxset) replaces the library as parent. The
        items carry ``library_id``; with ``ids`` that is only the caller's guess."""
    def page_ids(self, library_id: str, kinds: Sequence[ItemKind], start: int, limit: int,
                 since: Optional[datetime] = None) -> Tuple[List[str], int]:
        """The ids of the same window of ``items`` (same order), and the total."""
    def play_states(self, library_id: str, kinds: Sequence[ItemKind], start: int,
                    limit: int) -> Tuple[Dict[str, UserData], int, int]:
        """The user's play state of one window of the library's items, oldest first (item
        id -> state), the number of items the server listed in it, and the total. Jellyfin has no filter for play states changed since a time
        (minDateLastSavedForUser filters by the item's save date), so a catch-up lists
        them all; the answer carries no other fields."""
    def episodes(self, series_id: str) -> List[ServerItem]: ...
    def seasons(self, series_id: str) -> List[ServerItem]: ...
    def count(self, library_id: str, kinds: Sequence[ItemKind]) -> int: ...
    def id_etags(self, library_id: str, kinds: Sequence[ItemKind]) -> Dict[str, str]: ...
    def server_date(self) -> Optional[datetime]:
        """The server's clock from the last answer (its Date header), UTC; None before one."""

    def user_data(self, item_id: str) -> UserData: ...

    def menu_state(self, item_id: str) -> Tuple[UserData, bool]:
        """What the context menu shows, in one call: the play state and favourite, and
        whether this user may delete the title. ServerRefused 404 for one that is gone."""

    def set_user_data(self, item_id: str, position_ticks: int,
                      played: Optional[bool] = None) -> None: ...
    def unmark_played(self, item_id: str) -> None: ...
    def set_favorite(self, item_id: str, favorite: bool) -> None: ...
    def refresh(self, item_id: str) -> None:
        """Search for missing metadata; ServerRefused 403 for a non-admin."""
    def ancestor_ids(self, item_id: str) -> List[str]:
        """Ids of the item's parents up to the root, library view included."""

    # playlists of the user
    def playlists(self) -> List[Playlist]: ...
    def playlist_item_ids(self, playlist_id: str) -> List[str]:
        """The ids in the playlist, in its order (repeats kept)."""
    def create_playlist(self, name: str, media_type: str) -> str:
        """A new empty playlist of the user; its id."""
    def remove_from_playlist(self, playlist_id: str, item_ids: Sequence[str]) -> None:
        """Every entry of these items goes, repeats too."""
    def add_to_playlist(self, playlist_id: str, item_ids: Sequence[str]) -> None:
        """Appended in this order."""
    def child_ids(self, folder_id: str) -> List[str]:
        """The ids of a folder's titles (an album's songs), in server order."""

    # deleting on the server
    def delete_target(self, item_id: str) -> Target:
        """Its name, whether this user may delete it, and the titles a folder holds."""
    def descendant_ids(self, item_id: str) -> List[str]:
        """Every item below a folder (seasons and episodes of a series, songs of an album)."""
    def delete_item(self, item_id: str) -> None:
        """Remove the item and its files on the server; a folder with all below it."""

    def segments(self, item_id: str) -> List[Segment]: ...
    def play_source(self, item_id: str, max_bitrate: Optional[int] = None) -> PlaySource:
        """What Kodi opens to play the item; ItemError when it has no media source."""
    def report_start(self, body: dict) -> None: ...
    def report_progress(self, body: dict) -> None: ...
    def report_stop(self, body: dict) -> None: ...
    def capabilities(self) -> None: ...
