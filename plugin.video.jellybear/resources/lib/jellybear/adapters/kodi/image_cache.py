"""Kodi's texture cache: opening ``image://<url>/`` makes Kodi fetch, scale and cache the
image in the calling thread (CImageFile::Open -> CTextureCache::CacheImage), no web server."""
from __future__ import annotations

import urllib.parse
from typing import Set

import xbmcvfs

from . import jsonrpc


class KodiImageCache:
    def cache(self, url: str) -> bool:
        found = jsonrpc.call("Textures.GetTextures",
                             filter={"field": "url", "operator": "is", "value": url},
                             properties=["url"])
        if (found or {}).get("textures"):
            return False
        image = xbmcvfs.File("image://" + urllib.parse.quote(url, safe="") + "/")
        try:
            data = image.readBytes()
        finally:
            image.close()
        if not data:
            raise OSError("Kodi could not cache %s" % url)
        return True

    def cached_urls(self) -> Set[str]:
        # Kodi's own skin images are no library art
        found = jsonrpc.call("Textures.GetTextures",
                             filter={"field": "url", "operator": "startswith", "value": "http"},
                             properties=["url"])
        return {_bare(t.get("url", "")) for t in (found or {}).get("textures") or []}


def _bare(url: str) -> str:
    """Kodi lists the urls wrapped (``image://<escaped url>/``), the art table has them bare."""
    if url.startswith("image://") and url.endswith("/"):
        return urllib.parse.unquote(url[len("image://"):-1])
    return url
