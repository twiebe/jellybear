"""Media types of playlists the server lists as Unknown, told by their first item once."""
from __future__ import annotations

from typing import Dict, Optional, Protocol


class PlaylistTypes(Protocol):
    def get(self, key: str) -> Optional[str]: ...

    def put(self, found: Dict[str, str]) -> None: ...
