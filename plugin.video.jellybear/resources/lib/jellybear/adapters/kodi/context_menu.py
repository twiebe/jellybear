"""Entry of the "Jellybear …" context item: reads the list item (video or music library)
and runs the menu."""
from __future__ import annotations

from typing import Callable

from jellybear import log

_LOG = log.get("context")


def _build():
    from jellybear import composition
    return composition.build_item_actions()


def run(listitem, build: Callable[[], object] = _build) -> None:
    """Never raises to Kodi: a context item that fails must not take the list down."""
    try:
        tag = listitem.getVideoInfoTag()
        kodi_type, kodi_id = tag.getMediaType(), int(tag.getDbId())
        if not kodi_type:       # a song or album of the music library
            tag = listitem.getMusicInfoTag()
            kodi_type, kodi_id = tag.getMediaType(), int(tag.getDbId())
        if not kodi_type or kodi_id < 0:
            return
        build().menu(kodi_type, kodi_id)
    except Exception:
        _LOG.exception("context menu failed")
