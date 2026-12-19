# Art precache in worker threads

Follows `2026-12-19-art-precache-design.md` (images cached on the worker loop, page by page).

## Why

The owner's first test (notebook, Kodi 21) logged per page: ~5 ms for an image already
cached, ~270 ms for a new one, one at a time (`596 images, 151 new in 43.1 s`). The sync waited
20-40 s per page for its images, about four times its own time. On the box it is slower.
Goal of the feature stays: the whole interface feels snappier on a slow box because library
images come from local storage instead of Jellyfin + Kodi's scaler.

## Goals

- Images load in parallel worker threads, off the service's worker loop: the sync runs as fast
  as without the feature.
- Playback pauses the work, it goes on afterwards: art written during playback is not skipped.
- A restart, a dead server, a library from before the feature: the work is found again, not
  remembered. A sweep reads the art URLs of our rows from Kodi's video DB and queues what Kodi's
  texture cache lacks.
- Measure: one log line per run with images, new, failed, workers, active seconds and images/s.

## Non-goals

- Browse libraries, cast photos, music, TMDb Helper's images (as before).
- Cleaning old textures.

## Anti-goals

- Loading while a video plays (stream competes on network and CPU).
- More address space on the 32-bit box than needed: worker threads get a 1 MiB stack
  (Kodi's fetch, TLS and image scaling run on it too; the default is 8 MiB).
- A shutdown held up by the workers longer than the service's other stoppers.

## Approaches

- In-memory queue fed by the sync: loses work at restart and after a failed run.
- Derived queue (picked): the sync pushes what it wrote; a sweep from the DB fills in the rest
  at start and after a failed run. A persisted queue file was dropped: the DB already is one.

## Design

- `ArtPrecacher` (app/art_precache.py) owns a deque of URLs and N daemon threads (setting,
  default 4, 1-8). `add(urls)` queues the ones not queued yet; workers start on the first add.
- Before each image a worker asks `may_run()`: setting on and `gate.may_write_metadata`
  (no video, 5 s after a stop). While it says no, the worker sleeps 1 s and asks again.
- Known-cached set: loaded once per Kodi session with one `Textures.GetTextures` call (http
  urls), kept as 8-byte hashes, grown by every image a worker caches. A URL in it costs
  nothing. URLs that failed are skipped for the rest of the session, so the same broken
  images cannot end every sweep.
- While "Preload images" is off nothing is queued and no sweep is due.
  Otherwise `ImageCache.cache(url)` as today (per-URL check + `image://` open).
- Three failures in a row (across workers) end the run: the queue is dropped, the report says
  `stopped`, and a sweep is due after 10 min.
- Run report at info level when the queue drains or the run stops:
  `art precache: N images, M new, F failed, 4 workers in S s (X new/s)[, stopped]`;
  S counts only time not paused.
- Sweep: `SyncService.art_urls()` reads, outside a transaction, the art URLs of the video DB
  rows whose URL starts with the connection's server URL, kinds movie/set/tvshow/season/
  episode/musicvideo, types poster/fanart/thumb/landscape/clearlogo/banner, newest rows first.
  The service loop sweeps all active connections once after start (when the store is not busy)
  and whenever `ArtPrecacher.sweep_due()` says so.
- The sync hands the art of each written page to `add` right in `_write` (no flush wait, no
  pending list): the queue pauses itself.
- `stop(seconds)` is one of the service's stoppers; workers finish their image in flight.

## Left to the builder

- Thread factory and wait hooks for tests; locking details.

## Visual feedback (owner's pick: one bar + skin properties)

- One background bar for both. While the sync shows its bar, its text gets
  ` · Images: {done} of {total}`; without a sync bar the precacher shows its own
  (`Jellybear`, `Images: {done} of {total}`). Only for runs with at least 100 missing images,
  hidden like the sync's bar while a video plays (`gate.may_show_progress`; over dialogs and info pages it shows), at most once a second.
- Counts are of missing images only: once Kodi's texture list is loaded, URLs it already holds
  leave the queue at once; before that no count is shown.
- Home window properties for skins, any run size, updated at most once a second:
  `jellybear.precache.active` (`true` or empty), `.done`, `.total`, `.percent`.
- Driven from the service loop (cycle and the sync's pump), never from a worker thread.
