"""Artwork URLs sized to the GUI, after jellyfin-kodi's auto sizes."""
from __future__ import annotations

from typing import Dict, Optional

from .kodi_url import for_kodi

# Widths at a GUI of 1080 lines (jellyfin_kodi/helper/api.py ART_AUTO_1080).
ART_AUTO_1080 = {"poster": 400, "thumb": 640, "fanart": 1920, "logo": 800}

# Kodi art type -> width kind. Types not listed here are never resized.
KIND_OF_ART = {"poster": "poster", "thumb": "thumb", "fanart": "fanart", "landscape": "thumb",
               "clearlogo": "logo", "banner": "logo"}

# Items whose primary image is a still, not a poster.
_STILL_TYPES = {"Episode", "MusicVideo", "Video"}


class ArtUrls:
    def __init__(self, server_url: str, gui_height: int, verify_tls: bool = True) -> None:
        self._server = server_url.rstrip("/")
        self._verify_tls = verify_tls
        self._widths: Dict[str, int] = {}
        self.set_height(gui_height)

    def set_height(self, gui_height: int) -> None:
        """The GUI height changed; later URLs and ``widths()`` follow it."""
        self._height = gui_height or 1080
        screen_width = self._height * 16 // 9
        self._widths = {}
        for kind, base in ART_AUTO_1080.items():
            width = int(round(base * self._height / 1080.0))
            if kind == "fanart":
                width = min(width, screen_width)
            self._widths[kind] = width

    def widths(self) -> Dict[str, int]:
        return dict(self._widths)

    def key(self) -> str:
        w = self._widths
        return "p%d-t%d-f%d-l%d" % (w["poster"], w["thumb"], w["fanart"], w["logo"])

    def _url(self, item_id: str, image: str, index: int, tag: str, kind: str) -> str:
        return for_kodi("%s/Items/%s/Images/%s/%d?tag=%s&maxWidth=%d" % (
            self._server, item_id, image, index, tag, self._widths[kind]), self._verify_tls)

    def person(self, raw_person: dict) -> Optional[str]:
        tag = raw_person.get("PrimaryImageTag")
        person_id = raw_person.get("Id")
        if not tag or not person_id:
            return None
        return self._url(person_id, "Primary", 0, tag, "poster")

    def for_item(self, raw: dict) -> Dict[str, str]:
        item_id = raw.get("Id")
        if not item_id:
            return {}
        tags = raw.get("ImageTags") or {}
        backdrops = raw.get("BackdropImageTags") or []
        still = raw.get("Type") in _STILL_TYPES
        art: Dict[str, str] = {}

        def put(key: str, owner: str, image: str, index: int, tag: Optional[str], kind: str) -> bool:
            if tag and owner and key not in art:
                art[key] = self._url(owner, image, index, tag, kind)
                return True
            return False

        if still:
            put("thumb", item_id, "Primary", 0, tags.get("Primary"), "thumb")
            put("poster", raw.get("SeriesId"), "Primary", 0,
                raw.get("SeriesPrimaryImageTag"), "poster")
        else:
            put("poster", item_id, "Primary", 0, tags.get("Primary"), "poster")
        put("fanart", item_id, "Backdrop", 0, backdrops[0] if backdrops else None, "fanart")
        if "fanart" not in art:
            parent_tags = raw.get("ParentBackdropImageTags") or []
            put("fanart", raw.get("ParentBackdropItemId"), "Backdrop", 0,
                parent_tags[0] if parent_tags else None, "fanart")
        put("landscape", item_id, "Thumb", 0, tags.get("Thumb"), "thumb")
        put("thumb", item_id, "Thumb", 0, tags.get("Thumb"), "thumb")
        put("clearlogo", item_id, "Logo", 0, tags.get("Logo"), "logo")
        put("clearlogo", raw.get("ParentLogoItemId"), "Logo", 0,
            raw.get("ParentLogoImageTag"), "logo")
        put("banner", item_id, "Banner", 0, tags.get("Banner"), "logo")
        return art

    def music(self, raw: dict) -> Dict[str, str]:
        """Art of an artist or album. A song has none of its own: Kodi shows its album's."""
        item_id = raw.get("Id")
        if not item_id or raw.get("Type") == "Audio":
            return {}
        tags = raw.get("ImageTags") or {}
        backdrops = raw.get("BackdropImageTags") or []
        wanted = (("thumb", "Primary", tags.get("Primary")),
                  ("fanart", "Backdrop", backdrops[0] if backdrops else None),
                  ("clearlogo", "Logo", tags.get("Logo")),
                  ("banner", "Banner", tags.get("Banner")))
        return {key: self._url(item_id, image, 0, tag, KIND_OF_ART[key])
                for key, image, tag in wanted if tag}
