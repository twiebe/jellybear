"""Puts the library's images into Kodi's texture cache in worker threads, so they come from
local storage while browsing (docs/superpowers/specs/2026-12-19-art-precache-workers-design.md).

The sync adds the art of what it wrote, the service loop adds what a sweep of Kodi's video DB
finds. The workers pause while ``may_run`` says no (a video, the setting off) and go on after.
"""
from __future__ import annotations

import collections
import hashlib
import threading
import time
from dataclasses import dataclass
from typing import Callable, Deque, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

from .. import log
from ..domain.model import ItemKind, MediaItem
from ..ports.image_cache import ImageCache

LOG = log.get("app.art_precache")

PRECACHED_KINDS: FrozenSet[ItemKind] = frozenset({
    ItemKind.MOVIE, ItemKind.BOXSET, ItemKind.SERIES, ItemKind.SEASON, ItemKind.EPISODE,
    ItemKind.MUSIC_VIDEO})
PRECACHED_ART: Tuple[str, ...] = ("poster", "fanart", "thumb", "landscape", "clearlogo", "banner")
# failures in a row, over all workers, that end a run: a server gone away would cost each
# image Kodi's connect timeout
FAILED_IN_A_ROW = 3
SWEEP_RETRY = 600.0         # a run that ended that way: a sweep of the library after this
REPORT_EVERY = 1000         # a long run logs how far it got this often
PAUSE_SECONDS = 1.0         # how often a paused worker asks again
# Kodi is a 32-bit process on some boxes: no 8 MB stacks. Kodi's fetch, TLS and image
# scaling run on this stack too, so not much less than this
STACK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class PrecacheReport:
    images: int
    new: int
    failed: int
    workers: int
    seconds: float
    stopped: bool

    def line(self) -> str:
        rate = self.new / self.seconds if self.seconds > 0 else 0.0
        return "art precache: %d images, %d new, %d failed, %d workers in %.1f s (%.1f new/s)%s" % (
            self.images, self.new, self.failed, self.workers, self.seconds, rate,
            ", stopped" if self.stopped else "")


def art_urls(items: Sequence[MediaItem]) -> List[str]:
    """The http art of ``items`` worth caching, each URL once, in item order."""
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


def _key(url: str) -> bytes:
    """8 bytes per URL instead of the URL: the known set covers all of Kodi's textures."""
    return hashlib.md5(url.encode("utf-8")).digest()[:8]


def _thread(target: Callable[[], None]) -> threading.Thread:
    thread = threading.Thread(target=target, name="jellybear-art", daemon=True)
    thread.start()
    return thread


class ArtPrecacher:
    def __init__(self, cache: ImageCache, may_run: Callable[[], bool], workers: int = 4,
                 monotonic: Callable[[], float] = time.monotonic,
                 sleep: Optional[Callable[[float], object]] = None,
                 spawn: Callable[[Callable[[], None]], object] = _thread,
                 enabled: Callable[[], bool] = lambda: True) -> None:
        """``spawn(target)`` starts one worker (tests pass one that starts none and call
        ``drain``). While ``enabled`` says no, nothing is queued and no sweep is due."""
        self._cache = cache
        self._may_run = may_run
        self._enabled = enabled
        self._workers = max(1, workers)
        self._monotonic = monotonic
        self._halt = threading.Event()
        self._sleep = sleep or self._halt.wait
        self._spawn = spawn
        self._cond = threading.Condition()
        self._threads: List[threading.Thread] = []
        self._started = False
        self._queue: Deque[str] = collections.deque()
        self._queued: Set[str] = set()      # in the queue or in flight
        self._known: Optional[Set[bytes]] = None    # cached; loaded once, then kept
        self._failed_keys: Set[bytes] = set()       # failed in this session: not again
        self._loading = False
        self._list_failed = False   # Kodi's list unread: counts would include cached ones
        self._busy = 0
        self._sweep_at = 0.0                # due at start
        self._run_start: Optional[float] = None
        self._paused_at: Optional[float] = None
        self._paused = 0.0
        self._images = self._new = self._failed = self._in_a_row = 0
        self._stopped = False

    # the service loop

    def add(self, urls: Iterable[str]) -> None:
        if not self._is_enabled():
            return
        with self._cond:
            if self._halt.is_set():
                return
            fresh = False
            for url in urls:
                if url not in self._queued and not self._skipped(url):
                    self._queued.add(url)
                    self._queue.append(url)
                    fresh = True
            if not fresh:
                return
            if self._run_start is None:
                self._run_start = self._monotonic()
            self._cond.notify_all()
        self._start()

    def progress(self) -> Optional[Tuple[int, int]]:
        """(done, total) of the missing images of the running run; None without a run or
        while Kodi's texture list is not loaded yet (the total would count cached ones)."""
        with self._cond:
            if (self._run_start is None or self._known is None or self._loading
                    or self._list_failed):
                return None
            return self._images, self._images + len(self._queue) + self._busy

    def _skipped(self, url: str) -> bool:
        """Known cached or failed in this session (with the lock held)."""
        if self._known is None:
            return False
        key = _key(url)
        return key in self._known or key in self._failed_keys

    def sweep_due(self, now: float) -> bool:
        with self._cond:
            due = now >= self._sweep_at
        return due and self._is_enabled()

    def swept(self, now: float, failed: bool = False) -> None:
        """A sweep was done; ``failed``: it could not read the library, try again later."""
        with self._cond:
            self._sweep_at = now + SWEEP_RETRY if failed else float("inf")

    def _is_enabled(self) -> bool:
        try:
            return bool(self._enabled())
        except Exception as error:
            LOG.debug("art precache cannot read its setting: %s", error)
            return False

    def stop(self, seconds: float) -> None:
        with self._cond:
            self._halt.set()
            self._cond.notify_all()
        deadline = time.monotonic() + seconds
        for thread in self._threads:
            thread.join(max(0.0, deadline - time.monotonic()))

    def drain(self) -> None:
        """The worker's work on the calling thread until the queue is empty or paused."""
        self._work(drain=True)

    # workers

    def _start(self) -> None:
        with self._cond:
            if self._started:
                return
            self._started = True
        try:    # stack_size(n) sets n for new threads and returns the size before
            before: Optional[int] = threading.stack_size(STACK_SIZE)
        except (ValueError, RuntimeError):     # a platform without the option
            before = None
        try:
            for _ in range(self._workers):
                thread = self._spawn(self._work)
                if isinstance(thread, threading.Thread):
                    self._threads.append(thread)
        finally:
            if before is not None:
                threading.stack_size(before)

    def _work(self, drain: bool = False) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._halt.is_set():
                    if drain:
                        return
                    self._cond.wait()
                if self._halt.is_set():
                    return
            if not self._allowed():
                self._pause()
                if drain:
                    return
                self._sleep(PAUSE_SECONDS)
                continue
            taken = self._take()
            if taken is None:
                continue
            try:
                self._do(*taken)
            except Exception:              # a bug must not stop the run nor its count
                LOG.exception("art precache worker broke on %s", taken[0])
                self._done(taken[0], skip=False, new=False, failed=True)

    def _allowed(self) -> bool:
        try:
            return bool(self._may_run())
        except Exception as error:     # Kodi's state not readable now: ask again later
            LOG.debug("art precache cannot read Kodi's state: %s", error)
            return False

    def _pause(self) -> None:
        with self._cond:
            if self._run_start is not None and self._paused_at is None:
                self._paused_at = self._monotonic()

    def _take(self) -> Optional[Tuple[str, bool]]:
        with self._cond:
            if self._paused_at is not None:
                self._paused += self._monotonic() - self._paused_at
                self._paused_at = None
            while self._loading and not self._halt.is_set():
                self._cond.wait()
            if not self._queue or self._halt.is_set():
                return None
            load = self._known is None
            self._loading = load
        if load:
            known: Set[bytes] = set()
            try:
                known = {_key(url) for url in self._cache.cached_urls()}
            except Exception as error:     # each image's own check still finds them
                LOG.debug("art precache cannot list Kodi's textures: %s", error)
                self._list_failed = True
            finally:    # also when Kodi ends the thread: the others must not wait forever
                with self._cond:
                    self._known, self._loading = known, False
                    # the cached ones leave at once: the counts are of missing images
                    kept = [url for url in self._queue if not self._skipped(url)]
                    self._queued.difference_update(set(self._queue) - set(kept))
                    self._queue = collections.deque(kept)
                    if not self._queue and not self._busy:
                        self._end_run()
                    self._cond.notify_all()
        with self._cond:
            if not self._queue or self._halt.is_set():
                return None
            url = self._queue.popleft()
            self._busy += 1
            key = _key(url)
            return url, key in (self._known or ()) or key in self._failed_keys

    def _do(self, url: str, skip: bool) -> None:
        new = failed = False
        if not skip:
            try:
                new = bool(self._cache.cache(url))
            except Exception as error:     # one bad image never stops the others
                failed = True
                LOG.debug("art precache failed for %s: %s", url, error)
        self._done(url, skip, new, failed)

    def _done(self, url: str, skip: bool, new: bool, failed: bool) -> None:
        with self._cond:
            self._busy -= 1
            self._queued.discard(url)
            self._images += 1
            if failed:
                self._failed += 1
                self._in_a_row += 1
                self._failed_keys.add(_key(url))
            else:
                self._new += int(new)
                self._in_a_row = 0
                if self._known is not None and not skip:
                    self._known.add(_key(url))
            if self._in_a_row >= FAILED_IN_A_ROW and not self._stopped:
                self._stopped = True
                self._queued.difference_update(self._queue)
                self._queue.clear()
                self._sweep_at = self._monotonic() + SWEEP_RETRY
            if not self._queue and not self._busy:
                self._end_run()
            elif self._images % REPORT_EVERY == 0:
                LOG.info("art precache: %d images so far, %d new, %d failed in %.1f s",
                         self._images, self._new, self._failed, self._active())

    def _active(self) -> float:
        """Seconds of the run, its pauses left out."""
        now = self._monotonic()
        start = self._run_start if self._run_start is not None else now
        paused = self._paused + (now - self._paused_at if self._paused_at is not None else 0.0)
        return max(0.0, now - start - paused)

    def _end_run(self) -> None:
        report = PrecacheReport(self._images, self._new, self._failed, self._workers,
                                self._active(), self._stopped)
        if report.images:
            LOG.info("%s", report.line())
        self._run_start = self._paused_at = None
        self._paused = 0.0
        self._images = self._new = self._failed = self._in_a_row = 0
        self._stopped = False
