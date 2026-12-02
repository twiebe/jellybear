"""One connection per library and server. OFF holds nothing."""
from __future__ import annotations

from typing import Iterable, Optional

from .model import LibraryChoice, Mode


def blocked_by(existing: Iterable[LibraryChoice], server_id: str, library_id: str,
               connection_id: str) -> Optional[str]:
    """Return the connection_id of another connection holding the library, else None."""
    for choice in existing:
        if (choice.server_id == server_id and choice.library_id == library_id
                and choice.mode != Mode.OFF and choice.connection_id != connection_id):
            return choice.connection_id
    return None


def can_choose(existing: Iterable[LibraryChoice], server_id: str, library_id: str,
               connection_id: str) -> bool:
    return blocked_by(existing, server_id, library_id, connection_id) is None
