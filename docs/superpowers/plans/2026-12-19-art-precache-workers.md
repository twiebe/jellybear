# Art Precache Workers Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move the image preload off the worker loop into paused/resumable worker threads fed by the sync and by a DB sweep.

**Architecture:** `ArtPrecacher` holds a URL deque and N daemon threads; the sync adds what it wrote, the service loop sweeps the video DB's art URLs at start and after a failed run. Workers pause while a video plays.

**Tech Stack:** Python 3 (Kodi 21/22), threading, sqlite, Kodi JSON-RPC; pytest.

**Spec:** docs/superpowers/specs/2026-12-19-art-precache-workers-design.md

## Global Constraints

- Workers: setting `library.preload_workers`, default 4, range 1-8; thread stack 256 KiB (`threading.stack_size(256 * 1024)`, restored after).
- Pause: `may_run()` = setting "Preload images" on and `gate.may_write_metadata(state)`; paused workers sleep 1 s.
- `FAILED_IN_A_ROW = 3` across workers ends a run: queue dropped, report `stopped`, sweep due after `SWEEP_RETRY = 600` s.
- Report line: `art precache: N images, M new, F failed, W workers in S s (X new/s)[, stopped]`, S without paused time, `%.1f` for S and X.
- Kinds: movie, set, tvshow, season, episode, musicvideo; types poster, fanart, thumb, landscape, clearlogo, banner; only http(s).
- Conventional Commits, lowercase, no trailers.

## Review Focus

- Kodi quits while workers are inside `cache()`: `stop(seconds)` returns within its budget.
- Playback starts mid-run: no new image starts; the queue is kept and continues 5 s after the stop.
- The same URL added by sync and sweep at once: cached once.
- Sweep while the store is busy (StoreBusy): no crash, sweep stays due.
- Preload switched off: workers idle, nothing cached; switched on again: continue.

---

### Task 1: ArtPrecacher

**Files:** Modify `app/art_precache.py` (replace `precache()`), `ports/image_cache.py`; Test `tests/unit/test_art_precache.py` (rewrite).

**Interfaces:**
- Produces: `art_urls(items: Sequence[MediaItem]) -> List[str]`; `ImageCache.cached_urls() -> Set[str]`;
  `ArtPrecacher(cache, may_run: Callable[[], bool], workers: int = 4, monotonic=time.monotonic, sleep=time.sleep, spawn=None)`
  with `add(urls: Iterable[str]) -> None`, `sweep_due(now: float) -> bool`, `swept(now: float) -> None`, `stop(seconds: float) -> None`, `drain() -> None` (test hook: runs the worker body on the calling thread until the queue is empty or `may_run` says no).

- [ ] Step 1: tests (spawn = no-op, then `drain()`): `test_known_urls_cost_no_call`, `test_new_urls_are_cached_once_even_when_added_twice`, `test_paused_keeps_the_queue_and_goes_on`, `test_three_failures_in_a_row_drop_the_run_and_make_a_sweep_due`, `test_report_line_counts_new_per_second_without_paused_time`, `test_art_urls_keeps_order_kinds_and_http`, `test_real_threads_cache_everything_and_stop_in_time` (workers=3, real spawn, `stop(1.0)` < 1.5 s with a cache that sleeps 0.05 s).
- [ ] Step 2: run, FAIL (import).
- [ ] Step 3: implement; one `threading.Condition` guards deque, queued set, known set, counters; known set loaded via `cached_urls()` at run start (failure there -> empty set), dropped at run end.
- [ ] Step 4: run, PASS. Step 5: commit `feat(precache): cache images in paused worker threads`.

### Task 2: Kodi adapter and settings

**Files:** `adapters/kodi/image_cache.py`, `adapters/kodi/settings.py`, `resources/settings.xml`, strings en/de; tests `tests/adapters/test_kodi_image_cache.py`, `test_kodi_settings.py`, `test_settings_xml.py`.

**Interfaces:** Produces `KodiImageCache.cached_urls() -> Set[str]` (`Textures.GetTextures` with `properties=["url"]`, no filter); `KodiSettings.preload_workers() -> int` (clamped 1-8, default 4).

- [ ] Tests `test_cached_urls_lists_all_texture_urls`, `test_preload_workers_default_and_clamp`, settings.xml lists `library.preload_workers` (integer slider, level 2, default 4, after `library.preload_images`, dependency on it).
- [ ] RED, implement, GREEN, commit `feat(settings): how many images load at once`.

### Task 3: Sync hands over art, store sweep query

**Files:** `app/sync_service.py`, `ports/library_store.py`, `adapters/kodi_db/sql_video.py`, `video_writer.py`, `routed_store.py`, `music_writer.py`, `tests/fakes.py`; tests `tests/unit/test_first_sync.py`, `tests/adapters/test_routed_store.py` / video store tests.

**Interfaces:** `LibraryReader.art_urls(prefix: str) -> List[str]` (video DB, newest `art_id` first, distinct); `SyncService(..., art: Optional[Callable[[List[str]], None]] = None)` replaces `images`/`preload`; `SyncService.art_urls() -> List[str]` (prefix = server URL with one trailing `/`).

- [ ] Tests: `test_written_items_hand_their_art_over` (art called with the page's URLs right in `_write`, also during playback), `test_no_art_callback_writes_as_before`, `test_art_urls_reads_our_server_urls_newest_first` (real sqlite video DB fixture: other server's URL, actor art and `icon` excluded).
- [ ] RED, implement (drop `_art_pending`, `_precache`, `_precache_stops`), GREEN, commit `refactor(sync): hand written art to the precacher`.

### Task 4: Service loop and composition

**Files:** `app/service_loop.py`, `composition.py`; tests `tests/unit/test_service_loop.py`, `test_composition.py`.

**Interfaces:** `Service(..., precacher=None)`; cycle step `_sweep_art()`: when `precacher.sweep_due(now)`, sync enabled and store not busy, add `rt.parts.sync.art_urls()` of each active connection, then `swept(now)`; StoreBusy -> `_busy`, stays due. Composition builds one `ArtPrecacher(KodiImageCache(), may_run, KodiSettings().preload_workers())`, passes `art=precacher.add` to each SyncService, `precacher.stop` into `stoppers`.

- [ ] Tests: `test_art_sweep_runs_once_after_start`, `test_art_sweep_waits_for_a_busy_store`, `test_art_sweep_again_when_due`, composition test that stoppers include the precacher.
- [ ] RED, implement, GREEN, full suite, kdev e2e K21, commit `feat(precache): sweep our library's art at start`.
