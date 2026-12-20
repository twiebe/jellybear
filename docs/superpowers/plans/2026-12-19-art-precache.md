# Art Precache Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every item a sync writes gets its images put into Kodi's texture cache right after its page commits, with one log line per page to measure the cost.

**Architecture:** A small app module `app/art_precache.py` picks the URLs of written items and feeds them one by one to an `ImageCache` port, checking a stop callable before each image. `SyncService._write` calls it after its mapping batch. The Kodi adapter opens `image://<quoted url>/` through `xbmcvfs.File`, which makes Kodi cache the image in the calling thread.

**Tech Stack:** Python 3 (Kodi 21 add-on), pytest, Kodi stubs in `tests/stubs/`.

**Spec:** `docs/superpowers/specs/2026-12-19-art-precache-design.md`

Paths below are relative to `plugin.video.jellybear/resources/lib/jellybear/` for source and to the repo root for tests. Run tests with `.venv/bin/pytest`.

## Global Constraints

- Kinds: movie, box set, series, season, episode, music video (`ItemKind.MOVIE, BOXSET, SERIES, SEASON, EPISODE, MUSIC_VIDEO`). Music is out.
- Art types: `poster, fanart, thumb, landscape, clearlogo, banner`; only URLs starting with `http://` or `https://`.
- One image at a time on the calling thread; the stop check runs before every image.
- No caching while a video plays (`gate.may_write_metadata` false) or after an abort (`SyncService._aborted()`).
- A failing image is logged and counted, never raised out of the sync.
- Setting `library.preload_images`, boolean, default `true`, under Advanced; label "Preload images".
- Log at info level, per page with at least one image: `art precache: N images, M new, F failed in S s` (S with one decimal), plus `, stopped` when the stop check ended it early.
- Commits: Conventional Commits, all lowercase subject, no attribution trailers.

## Review Focus

- A URL with the certificate option (`...?tag=x&maxWidth=400|verifypeer=false`) must be quoted whole into `image://` and looked up whole in `Textures.GetTextures`. Test in Task 3.
- An item with no art or only non-http art (`image://DefaultVideo.png/`, a local path) costs no call. Test in Task 1.
- The same URL on several items of one page (a series' fanart on its seasons and episodes) is cached once per page. Test in Task 1.
- A video starting in the middle of a page stops before the next image; the page's items stay written and mapped. Test in Task 2.
- The cache raising (404, timeout, Kodi returning nothing) counts as failed and leaves the sync's report unchanged. Tests in Tasks 1 and 2.

---

### Task 1: Precache logic and port

**Files:**
- Create: `ports/image_cache.py`
- Create: `app/art_precache.py`
- Test: `tests/unit/test_art_precache.py`

**Interfaces:**
- Produces: `class ImageCache(Protocol): def cache(self, url: str) -> bool` (True: newly cached, False: was cached already; raises on failure).
- Produces: `@dataclass(frozen=True) class PrecacheReport: images: int; new: int; failed: int; seconds: float; stopped: bool` with `def line(self) -> str` giving the log text from Global Constraints.
- Produces: `def precache(items: Sequence[MediaItem], cache: ImageCache, stop: Callable[[], bool], monotonic: Callable[[], float]) -> PrecacheReport`.
- Produces: constants `PRECACHED_KINDS: FrozenSet[ItemKind]`, `PRECACHED_ART: Tuple[str, ...]` (the order above).

- [ ] **Step 1: Write the failing tests** with a `FakeCache` (records urls, returns from a set of known urls, raises `OSError` for urls in a `broken` set) and a `FakeTime` whose `monotonic` steps 0.5 s per call:
  - `test_caches_the_listed_art_of_video_items_in_order`: a movie with poster, fanart, clearlogo and an `icon` key -> calls are poster, fanart, clearlogo; `images == 3`.
  - `test_skips_music_and_non_http_art`: an `AUDIO` item and a movie whose poster is `image://DefaultVideo.png/` -> no calls, `images == 0`.
  - `test_a_url_shared_by_several_items_is_cached_once`: a season and an episode with the same fanart -> one call.
  - `test_counts_new_and_failed`: one known, one new, one broken -> `(images, new, failed) == (3, 1, 1)`.
  - `test_stop_is_checked_before_each_image`: stop returns True from the second check -> one call, `stopped is True`.
  - `test_line`: `PrecacheReport(12, 9, 1, 3.25, False).line() == "art precache: 12 images, 9 new, 1 failed in 3.2 s"` and with `stopped=True` it ends in `", stopped"`.
  Build items with `movie(item_id, artwork=..., kind=...)` from `tests/adapters/kodi_video_helpers.py` (it takes field changes as keywords).

- [ ] **Step 2: Run** `.venv/bin/pytest tests/unit/test_art_precache.py -v`. Expected: FAIL, module not found.

- [ ] **Step 3: Implement** `ports/image_cache.py` and `app/art_precache.py`. `precache` keeps a `seen` set per call, catches `Exception` per image (log at debug with the url) and measures with `monotonic` around the loop.

- [ ] **Step 4: Run** the same command. Expected: PASS.

- [ ] **Step 5: Commit** `feat(sync): pick and cache the art of written items`

### Task 2: Hook into the sync

**Files:**
- Modify: `app/sync_service.py` (constructor at `SyncService.__init__`, end of `_write` after the `with self._mapping.batch():` block)
- Test: `tests/unit/test_first_sync.py` (extend `Rig` with `images=None, preload=None` passed through)

**Interfaces:**
- Consumes: `precache`, `PrecacheReport`, `ImageCache` from Task 1.
- Produces: `SyncService.__init__(..., images: Optional[ImageCache] = None, preload: Callable[[], bool] = lambda: True)`.

- [ ] **Step 1: Write the failing tests:**
  Give the raws art with `raw_item(..., ImageTags={"Primary": "p1"})` (the fake server turns them into `http://jf:8096/Items/<id>/Images/Primary/0?tag=p1&maxWidth=400` through `ArtUrls`).
  - `test_written_items_get_their_art_cached_after_the_commit`: two movies with a poster each -> the fake cache saw both urls, and at the time of each call the item is already in `rig.mapped()`.
  - `test_unchanged_items_are_not_cached_again`: second sync with the same etags -> no new calls.
  - `test_no_caching_while_a_video_plays`: state flips to `video_playing=True` after the first `cache` call -> exactly one call for the page; both movies mapped.
  - `test_preload_off_caches_nothing`: `preload=lambda: False` -> no calls.
  - `test_a_failing_image_leaves_the_sync_report_alone`: every url broken -> same `SyncReport` counts as without images; nothing recorded as failed in the mapping.
  - `test_logs_one_line_per_page` (caplog, logger `jellybear.app.sync_service`): one `art precache:` line per page with images.

- [ ] **Step 2: Run** `.venv/bin/pytest tests/unit/test_first_sync.py -v -k "art or preload or caching or cached or image"`. Expected: the new tests FAIL.

- [ ] **Step 3: Implement.** After the mapping batch in `_write`, when `self._images` is set, `self._preload()` is true and `written` is not empty: `report = precache([item for item, _ in written], self._images, stop, self._clock.monotonic)` with `stop = lambda: self._aborted() or not gate.may_write_metadata(self._state())`; log `report.line()` at info when `report.images`. Return value of `_write` unchanged.

- [ ] **Step 4: Run** `.venv/bin/pytest tests/unit -q`. Expected: all pass.

- [ ] **Step 5: Commit** `feat(sync): preload the images of each written page`

### Task 3: Kodi adapter

**Files:**
- Create: `adapters/kodi/image_cache.py`
- Modify: `tests/stubs/xbmcvfs.py` (a `File` class: `File(path)`, `readBytes()`, `close()`, context manager; records opened paths in `OPENED`, returns bytes from `CONTENT.get(path, b"")`)
- Test: `tests/adapters/test_kodi_image_cache.py`

**Interfaces:**
- Consumes: `ImageCache` from Task 1; `jsonrpc.call` from `adapters/kodi/jsonrpc.py`.
- Produces: `class KodiImageCache: def cache(self, url: str) -> bool`.

- [ ] **Step 1: Write the failing tests** (JSON-RPC through `xbmc.JSONRPC_REPLY` of the stub):
  - `test_a_cached_url_is_not_opened`: `Textures.GetTextures` answers one texture -> returns False, nothing opened; the request filters `{"field": "url", "operator": "is", "value": url}`.
  - `test_a_new_url_is_opened_wrapped`: no texture -> opens `"image://" + urllib.parse.quote(url, safe="") + "/"`, returns True.
  - `test_the_certificate_option_stays_in_the_url`: url ending in `|verifypeer=false` -> the filter value and the quoted path both contain it (`%7Cverifypeer%3Dfalse` in the path).
  - `test_nothing_read_raises`: no texture and empty content -> raises `OSError`.

- [ ] **Step 2: Run** `.venv/bin/pytest tests/adapters/test_kodi_image_cache.py -v`. Expected: FAIL.

- [ ] **Step 3: Implement** with `jsonrpc.call("Textures.GetTextures", filter=..., properties=["url"])` and `xbmcvfs.File(...).readBytes()`; read the whole image (Kodi caches on open; reading proves it worked).

- [ ] **Step 4: Run** the same command. Expected: PASS.

- [ ] **Step 5: Commit** `feat(kodi): cache an image through its image:// url`

### Task 4: Setting and wiring

**Files:**
- Modify: `plugin.video.jellybear/resources/settings.xml` (category `advanced`, group `1`, after `library.rebuild`)
- Modify: `plugin.video.jellybear/resources/language/resource.language.en_gb/strings.po`, `.../resource.language.de_de/strings.po` (ids `32335` label, `32336` help)
- Modify: `adapters/kodi/settings.py`, `composition.py:703-705`
- Test: `tests/adapters/test_kodi_settings.py`

**Interfaces:**
- Consumes: `KodiImageCache` (Task 3), `SyncService(..., images=, preload=)` (Task 2).
- Produces: `KodiSettings.preload_images(self) -> bool` (`library.preload_images` != `"false"`).

- [ ] **Step 1: Write the failing test** `test_preload_images_on_unless_set_off` (unset -> True, `"false"` -> False, `"true"` -> True).

- [ ] **Step 2: Run** `.venv/bin/pytest tests/adapters/test_kodi_settings.py -v`. Expected: FAIL.

- [ ] **Step 3: Implement** the method; the setting (`type="boolean"`, `<level>0</level>`, `<default>true</default>`, toggle); the strings:
  - en: `32335` "Preload images", `32336` "After a sync, puts the posters, fanart and logos of new and changed titles into Kodi's image cache, so they show at once while browsing. The first sync takes longer."
  - de: `32335` "Bilder vorladen", `32336` "Legt nach einem Sync Poster, Fanart und Logos neuer und geänderter Titel in Kodis Bild-Cache, damit sie beim Blättern sofort da sind. Der erste Sync dauert dadurch länger."
  In `composition.py` pass `images=KodiImageCache(), preload=KodiSettings().preload_images` to `SyncService`.

- [ ] **Step 4: Run** `.venv/bin/pytest -q` (whole unit and adapter suite, kdev excluded by default). Expected: all pass, including the string and settings checks in `tests/po.py`.

- [ ] **Step 5: Check on kdev Kodi 21** that a real sync still runs with the hook in place: `tools/kdev_run.sh jellybear-0 test_e2e.py`. Expected: the file passes. (The kdev media carries no server art, so no `art precache` line is expected; the box run is the measurement.)

- [ ] **Step 6: Commit** `feat(settings): switch the image preload off`
