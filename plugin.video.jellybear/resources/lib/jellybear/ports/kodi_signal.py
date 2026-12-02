"""Telling Kodi that library content changed."""
from __future__ import annotations

from typing import Optional, Protocol, Sequence

from ..domain.model import ItemRef, KodiRef, UserData


class KodiSignal(Protocol):
    def apply_user_data(self, kref: KodiRef, ud: UserData, *,
                        total: Optional[float] = None, of: ItemRef) -> None:
        """Write play state through Kodi itself; the resulting update is an echo. Only on
        a row that still plays the URL of ``of``, the item mapped to ``kref``: a row gone
        or playing another file raises NotOurRow and counts as drift."""

    def owner(self, kodi_type: str, kodi_id: int,
              refs: Sequence[ItemRef]) -> Optional[ItemRef]:
        """The one of ``refs`` (the items mapped to that row) whose URL the row plays;
        None for none. The others count as drift."""

    def take_drift(self) -> bool:
        """True once after a mapped row was found gone or playing another file: the
        service loop runs the drift repair."""

    def batch_written(self) -> None:
        """Rows were written straight into the DB: make Kodi and skins refresh."""

    def tick(self) -> None:
        """Called by the service loop: send the one pending scan once Kodi is idle."""

    def is_echo(self, kodi_type: str, kodi_id: int) -> bool:
        """True once for an update we caused ourselves."""
