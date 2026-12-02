"""Helpers shared by jfk_video and jfk_music."""
from __future__ import annotations

from typing import Callable, ContextManager

from ... import log
from ...domain.errors import ItemError

LOG = log.get("kodi_db.jfk")


def attempt(item: Callable[[str], ContextManager[None]], name: str,
            drop: Callable[[], bool]) -> bool:
    """``drop`` in its own ``item`` savepoint; an ItemError keeps the row (False)."""
    try:
        with item("jellyfin-kodi %s" % name):
            return drop()
    except ItemError as exc:
        LOG.warning("kept jellyfin-kodi's %s: %s", name, exc)
        return False
