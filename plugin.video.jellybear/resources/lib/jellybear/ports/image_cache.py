"""Kodi's texture cache as the sync fills it."""
from __future__ import annotations

from typing import Protocol, Set


class ImageCache(Protocol):
    def cache(self, url: str) -> bool:
        """Put the image at ``url`` into Kodi's cache: True when it was not there yet,
        False when it was. Raises when it cannot be fetched."""

    def cached_urls(self) -> Set[str]:
        """Every URL Kodi's texture cache holds now."""
