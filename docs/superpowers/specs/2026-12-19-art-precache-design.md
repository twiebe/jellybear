# Art precache during sync

## Why

On the owner's box (AM6B+, CoreELEC p3i T5) library images often hang while browsing: Kodi
fetches each one from Jellyfin the first time it is drawn. Images already in Kodi's texture
cache come from local storage. Jellybear can put them there itself, without Kodi's web server:
opening `image://<url-encoded url>/` with `xbmcvfs.File` makes Kodi cache the image at once in
the calling thread (`CImageFile::Open` -> `CTextureCache::CacheImage`, Kodi 21.3 and master;
checked on kdev Kodi 21: entry in Textures13.db under the plain URL, file in Thumbnails/).

## Goals

- Every item a sync writes gets its images cached right after its page commits.
- Measure what it costs: per page the number of images, how many were new, and the seconds.
  The owner measures the first sync and later ones on the box.

## Non-goals

- Browse libraries, cast photos, music, TMDb Helper's live images.
- Removing old images from Kodi's cache when a URL changes (Kodi 21 never cleans its disk
  cache; a later step if the measurement says it matters).
- URLs rewritten by ArtworkService after a GUI resolution change: cached when drawn, as today.

## Anti-goals

- A sync that breaks or stalls on a bad image: a failing image is logged and skipped.
- Caching while a video plays: it competes with the stream on the box's network and CPU.

## Approaches

- Idle worker like ArtworkService (paged, cursor in `meta`, only when idle): more code, decoupled.
- Part of the sync (picked by the owner): simplest; the first sync gets slower, later syncs
  write few items. Measure first, change course if the impact is too high.
- texturecache.py from a PC: needs the web server, knows nothing of changes.

## Design

- Hook: `SyncService._write` keeps the items it wrote; `_flush_signal` caches their art right
  after Kodi heard of them (the page shows first). Every sync path ends its pages there (first
  sync, catch-up, websocket changes, retries, repair, the loop's tick).
- Three failed images in a row end the run: a server gone away would cost each image Kodi's
  connect timeout while the worker loop waits.
- Kinds: movie, box set, series, season, episode, music video. Art types: poster, fanart, thumb,
  landscape, clearlogo, banner, as `MediaItem.artwork` holds them (only http URLs).
- A port `ImageCache` with `cache(url) -> bool` (True: newly cached); Kodi adapter opens the
  `image://` URL and reads it. Whether it was new comes from `Textures.GetTextures` by URL before
  the open (one JSON-RPC call per image), so the log can tell new from already cached.
- One image at a time on the service's one worker loop (app/service_loop.py), which also
  serves IPC, playback reporting and user data. Before each image the sync's own abort and
  playback checks run (through `sync_clock`), and any IPC work waiting stops it in every path, so other work waits at most for the image in
  flight; a video start or an abort stops the rest of the page, which is cached when drawn.
  Parallel downloads only if the measured first sync is too slow.
- Setting "Preload images" under Advanced, on by default: off skips the hook.
- Log, info level, per page: `art precache: N images, M new, F failed in S s`.

## Left to the builder

- Exact place of the hook relative to `then` and the progress dialog.
- Whether the "new" check is worth its JSON-RPC call once measured.
