"""Puts the images of items a sync wrote into Kodi's texture cache, one at a time, so they
come from local storage while browsing (docs/superpowers/specs/2026-12-19-art-precache-design.md)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, FrozenSet, Sequence, Set, Tuple

from .. import log
from ..domain.model import ItemKind, MediaItem
from ..ports.image_cache import ImageCache

LOG = log.get("app.art_precache")

PRECACHED_KINDS: FrozenSet[ItemKind] = frozenset({
    ItemKind.MOVIE, ItemKind.BOXSET, ItemKind.SERIES, ItemKind.SEASON, ItemKind.EPISODE,
    ItemKind.MUSIC_VIDEO})
PRECACHED_ART: Tuple[str, ...] = ("poster", "fanart", "thumb", "landscape", "clearlogo", "banner")
# failures in a row that end the page: a server gone away would cost each image Kodi's
# connect timeout while the worker loop waits
FAILED_IN_A_ROW = 3


@dataclass(frozen=True)
class PrecacheReport:
    images: int
    new: int
    failed: int
    seconds: float
    stopped: bool

    def line(self) -> str:
        return "art precache: %d images, %d new, %d failed in %.1f s%s" % (
            self.images, self.new, self.failed, self.seconds, ", stopped" if self.stopped else "")


def _urls(items: Sequence[MediaItem]) -> list:
    seen: Set[str] = set()
    urls = []
    for item in items:
        if item.kind not in PRECACHED_KINDS:
            continue
        for key in PRECACHED_ART:
            url = item.artwork.get(key) or ""
            if url.startswith(("http://", "https://")) and url not in seen:
                seen.add(url)
                urls.append(url)
    return urls


def precache(items: Sequence[MediaItem], cache: ImageCache, stop: Callable[[], bool],
             monotonic: Callable[[], float]) -> PrecacheReport:
    """Cache the art of ``items``; ``stop`` is asked before each image."""
    images = new = failed = in_a_row = 0
    stopped = False
    start = monotonic()
    for url in _urls(items):
        if stop():
            stopped = True
            break
        images += 1
        try:
            if cache.cache(url):
                new += 1
            in_a_row = 0
        except Exception as error:      # one bad image never fails the sync
            failed += 1
            in_a_row += 1
            LOG.debug("art precache failed for %s: %s", url, error)
            if in_a_row >= FAILED_IN_A_ROW:
                stopped = True
                break
    return PrecacheReport(images, new, failed, monotonic() - start, stopped)
