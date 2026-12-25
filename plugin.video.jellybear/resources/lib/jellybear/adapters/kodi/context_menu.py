"""Entry of the "Jellybear …" context item: reads the list item (video or music library, or
a line of a Browse folder) and runs the menu."""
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
        if not kodi_type:
            return
        if kodi_id >= 0:
            build().menu(kodi_type, kodi_id)
            return
        from jellybear.adapters.kodi import router
        ref = router.title_of(listitem.getPath())     # Browse: no library id, its URL has it
        if ref is not None:
            build().browse_menu(ref, kodi_type)
    except Exception:
        _LOG.exception("context menu failed")
