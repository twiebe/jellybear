# Jellybear 0.3.1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the three findings of the owner's box test of 0.3.0: no pre-fill from jellyfin-kodi, first-sync progress per item, and Kodi's info dialog for our movies, episodes, shows and music videos opened by a bare `ListItem(path, dbid)`.

**Architecture:** Play URLs of video items get a kind folder, `plugin://plugin.video.jellybear/play/<cid>/<kind>/<id>`, and each `play/<cid>/<kind>/` folder gets a Kodi `path` row with strContent and `metadata.local`, so Kodi's string-path scraper lookup (`GetScraperForPath`) finds the content type. Files stay on the root path `plugin://plugin.video.jellybear/` (Kodi's `SplitPath` puts plugin URLs there). Rows written by 0.3.0 are rewritten in place (same idFile, same Kodi ids) by an idempotent step at the start of every drift repair.

**Tech Stack:** Python 3 Kodi add-on, SQLite (Kodi MyVideos131/150+, MyMusic83/84+), pytest, kodi-dev e2e workers.

**Spec:** /dist/jellybear-v0.3/.superpowers/boxtest-0.3.0.md (diagnosis, file:line refs, fix A), team-lead brief of 2026-12-01 (scope), README.md, docs/design.md, /dist/jellybear/.superpowers/v0.3/common-brief.md.

## Global Constraints

- Never build on other add-ons' data. Keep: UDP server discovery, the onboarding check of jellyfin-kodi's rows (owner-approved), the dormant removal code behind `MOVE_ENABLED`.
- Touch only our own Kodi rows: coexist with PlexKodiConnect, jellyfin-kodi and local sources in the same DBs. The ownership check (I4) compares a row's file with our play URL byte for byte.
- Play routing keeps accepting the old form `plugin://plugin.video.jellybear/play/<cid>/<id>`.
- Kind segment = the Kodi type: `movie`, `episode`, `musicvideo`. Songs keep `play/<cid>/<id>` (the music DB has no scraper lookup; their path row `play/<cid>/` stays as it is).
- Folder rows: `movie` -> strContent `movies`, `episode` -> `tvshows` with useFolderNames=1, `musicvideo` -> `musicvideos`; all strScraper `metadata.local`, noUpdate 1.
- No mapping schema bump. Bookmarks, resume, watched state, idFile and Kodi ids stay.
- Kodi 21 (MyVideos131) and Kodi 22 (MyVideos150+) both.
- Progress: at most about one `DialogProgressBG.update` per second, clock injected (`self._clock.monotonic()`), always at phase start and end; counter monotonic and correct across pages; `gate.may_show_progress` stays.
- Unit tests: `.venv/bin/pytest -n auto` (baseline 2104). Work test first.
- Commits: lowercase Conventional Commits, no AI trailers. Do not commit `.superpowers/`.
- Check before DONE (common brief): races with leaving/re-added connections, sync interrupt and resume, kept play-state reports, writes outside the write lock and StoreBusy, one item's error never stops a run, foreign rows untouched, K21 vs K22 schema.

## Review Focus

1. A 0.3.0 install where Kodi copied MyVideos131 into a new MyVideos DB (Kodi upgrade) or restored a backup: old URLs come back. Expect: the next service start rewrites them again (idempotent, every start). Test in Task 4.
2. A foreign row whose file merely starts like ours with other case (`PLUGIN://Plugin.Video.Jellybear/play/...`, SQLite LIKE ignores ASCII case) or a PKC/jellyfin-kodi row. Expect: never rewritten. Test in Task 4.
3. The new URL already exists as a files row (Kodi added it on playback of a favourite holding the new form, or a half-done earlier run). Expect: no UNIQUE error stopping the repair; that row is skipped with one warning, the rest moves. Test in Task 4.
4. A play started from a favourite or widget still holding the old URL. Expect: it plays (router) and its play state reaches the server. Test in Task 3 (router) and Task 5 (e2e).
5. A series page cut by playback after 2 of 3 series, then resumed. Expect: progress never goes backwards on resume and ends at total. Test in Task 2.

---

### Task 1: setup reads nothing of jellyfin-kodi's settings

**Files:**
- Modify: `plugin.video.jellybear/resources/lib/jellybear/app/connection_service.py` (`_choose_address` ~589, `_user` ~660, `_jfk_setting` ~808-816 and its constructor wiring)
- Modify: `plugin.video.jellybear/resources/lib/jellybear/adapters/jellyfin_kodi/source.py` (`server()` :74-75, `user_name()` :77-78, `_setting` :98ff if only they use it), its port if one declares them, `composition.py` wiring
- Test: `tests/unit/test_connection_service.py` (:1843), `tests/adapters/test_jfk_source.py`

- [ ] **Step 1:** Replace `test_setup_prefills_jellyfin_kodi_server_and_user` with `test_setup_never_reads_jellyfin_kodi_settings`: a fake jellyfin-kodi source with server `http://jfk:8096` and user `bob`, no UDP answer; assert the address input's default is `""`, the user select's preselect is `-1`, and the source's settings were never read (fake records calls; or the source has no `server`/`user_name` at all). Drop the jfk_source tests of `server()`/`user_name()`.
- [ ] **Step 2:** Run it, expect FAIL.
- [ ] **Step 3:** Remove `_jfk_setting`, both callers (`self._ui.input(heading, "")`; no `known` preselect), and the readers only they use (`server`, `user_name`, `_setting` and the settings-file path if nothing else uses them; grep first). Keep `found`, `enabled`, `rows` and everything the dormant move uses.
- [ ] **Step 4:** Unit suite passes. `grep -rn "settings.xml\|_jfk_setting\|user_name()" plugin.video.jellybear` shows no reader of jellyfin-kodi's settings left.
- [ ] **Step 5:** Commit `fix(setup): never pre-fill the server or user from jellyfin-kodi`.

### Task 2: first-sync progress per item, throttled

**Files:**
- Modify: `plugin.video.jellybear/resources/lib/jellybear/app/sync_service.py` (`_pages` 193-243, `_write` 1069ff, `_show` 353-362)
- Test: `tests/unit/test_first_sync.py` (and `test_music_sync.py` for music)

**Interfaces:**
- `_show(library, done, total, *, force: bool = False)`: shows when `force` or at least `PROGRESS_INTERVAL = 1.0` s (by `self._clock.monotonic()`) since the last shown update; `done` below the last shown value of the same phase is never shown.
- `_write(..., tick: Optional[Callable[[], None]] = None)`: `tick()` once per item attempted in the transaction loop (written or failed), after the item.

- [ ] **Step 1: tests** (fake clock advanced by the fake store or the fake server per write):
  - `test_series_page_shows_progress_after_each_series`: one page of 3 series, clock +2 s per series -> progress `done` values 0, 1, 2, 3 of 3.
  - `test_progress_updates_within_a_second_are_merged`: 3 series, clock +0.1 s each -> shown 0 and 3 only (start and phase end forced).
  - `test_movie_progress_per_written_movie`: page of 3 movies, clock +2 s per upsert -> 0, 1, 2, 3.
  - `test_progress_monotonic_across_pages_and_resume`: PAGE_SIZE patched to 2, 5 movies, playback hold after page 1 then resume -> every shown `done` >= the previous one within a run, last == 5.
  - same per-item test for music songs if music runs through `_write` (it does: `_PHASES["music"]`), including the artists-first split in `_write`.
- [ ] **Step 2:** Run, expect FAIL.
- [ ] **Step 3:** Implement. `_pages` builds the tick: `n += 1; self._show(library, min(start + n, done_at), total)`; series loop calls `_show(library, start + index + 1, total)` after each series; page end and phase start call `_show(..., force=True)`. Keep the gate and `_close_progress`. The tick runs inside the Kodi transaction: UI call only, no I/O to the DBs.
- [ ] **Step 4:** Unit suite passes.
- [ ] **Step 5:** Commit `fix(sync): show first-sync progress per item, at most once a second`.

### Task 3: kind folders for play URLs and their path rows (opus)

**Files:**
- Modify: `adapters/kodi_db/writer_common.py:81` (`play_url`), `adapters/kodi_db/video_writer.py` (`_play_url`, `_url_of`, `existing`, `remove`, `exists`, upserts, `_our_path`), `adapters/kodi_db/sql_video.py` (folder-row SQL), `adapters/kodi_db/music_writer.py` (call sites, song form unchanged), `adapters/kodi/signal.py` (`RowCheck.details/owner`), `adapters/kodi/router.py:26` (`_PLAY`), every other builder of play URLs (grep `play_url(`, `PLAY_URL`, `PLAY_PREFIX`, `"play/"`: browse view, playback, context menu, composition)
- Test: `tests/adapters/test_video_writer_movies.py`, `..._shows.py`, `..._musicvideos.py`, `test_kodi_signal.py`, `test_router.py`, `test_coexistence.py`, schema tests for K21 and K22 fixtures

**Interfaces:**
- Produces: `play_url(ref: ItemRef, kodi_type: str) -> str` — `PLAY_PREFIX + "<cid>/<kodi_type>/<id>"` for movie/episode/musicvideo, `PLAY_PREFIX + "<cid>/<id>"` for song. `PLAY_KINDS = {"movie": ("movies", 0), "episode": ("tvshows", 1), "musicvideo": ("musicvideos", 0)}` (strContent, useFolderNames) in `sql_video.py`. `KodiVideoStore._play_folder(connection_id: str, kodi_type: str) -> int` writes/keeps the folder row and returns its idPath.
- `router.parse(url)` returns `(cid, item_id)` for both forms.

- [ ] **Step 1: tests:**
  - `test_movie_file_is_in_its_kind_folder`: upsert a movie -> `files.strFilename == "plugin://plugin.video.jellybear/play/<cid>/movie/<id>"`, `files.idPath` is the root path row, and a path row `play/<cid>/movie/` with `("movies", "metadata.local", useFolderNames 0)` exists; same for episode (`tvshows`, useFolderNames 1) and music video (`musicvideos`).
  - `test_folder_row_written_once`: two movies -> one folder row, no update statement on the second (as `_our_path` does).
  - `test_movie_and_episode_never_share_a_folder`: the folder of a movie file and of an episode file differ, and each one's row has its own strContent.
  - `test_kodi_clean_keeps_play_folders`: run Kodi's path clean query from the fixture (paths without files and with empty strContent) -> folder rows stay.
  - `test_removing_a_connection_drops_its_play_folders`: whatever removes all rows of a connection (find it: `own_rows` callers / remove-server path) also deletes its `play/<cid>/<kind>/` rows and never another cid's.
  - `exists`/`existing`/`remove` with `of`: true only for the kind URL; a row holding the old form is not ours by URL (Task 4 moves it first).
  - signal: `details("movie", id, ref)` accepts JSON-RPC file `…/play/<cid>/movie/<id>`, rejects the old form; `owner` likewise; song unchanged.
  - router: `parse` of `play/<cid>/movie/<id>`, `play/<cid>/episode/<id>`, `play/<cid>/musicvideo/<id>` and old `play/<cid>/<id>` -> `(cid, id)`; `play/<cid>/song/<id>`, `play/<cid>/other/<id>`, extra segments -> None.
  - K21 and K22 fixtures both (the existing schema parametrisation).
- [ ] **Step 2:** Run, expect FAIL.
- [ ] **Step 3:** Implement. `_play_folder` is called on every add/update of a movie, episode, music video (cheap compare like `_our_path`; needs an `update_path` variant that sets useFolderNames). The files row stays on `Q.FILE_PATH`. Folder rows have no `idParentPath` need; `own_connection_ids` must still ignore them (head `play/...` is no CID). `_link_ours` already excludes `PLAY_PREFIX`.
- [ ] **Step 4:** Unit suite passes; `grep -rn "play_url(" plugin.video.jellybear` — every call passes a kodi type.
- [ ] **Step 5:** Commit `fix(library): give each video kind its own play folder with a content row`. Body: Kodi's info dialog finds the scraper by walking the file's directory string; without content there it opens nothing.

### Task 4: move 0.3.0 rows to the kind folders in place (opus)

**Files:**
- Modify: `adapters/kodi_db/video_writer.py` (new `move_play_urls`), `adapters/kodi_db/sql_video.py`, `adapters/kodi_db/routed_store.py`, `ports/library_store.py`, `app/sync_service.py` (`repair_drift` 985ff), fakes in `tests/fakes.py`
- Test: `tests/adapters/test_drift_repair.py` (or a new `test_play_url_move.py`), `tests/unit/` drift tests, K21 and K22 fixtures

**Interfaces:**
- Consumes: `play_url`, `PLAY_KINDS`, `_play_folder` from Task 3.
- Produces: `LibraryStore.move_play_urls(connection_id: str) -> int` (rows moved). Called first in `repair_drift`, every run, in its own write transaction before the `own_rows` read and the `existing` check; logs `drift: %d files of ours moved to their kind folder` when > 0.

- [ ] **Step 1: tests:**
  - `test_old_movie_url_moves_in_place`: a 0.3.0-written movie (file `play/<cid>/<id>`), with a bookmark, playCount 1 and a streamdetails row -> after `move_play_urls`: same idFile, idMovie, file on the root path, filename `play/<cid>/movie/<id>`, bookmark/playCount/streamdetails unchanged, folder row present. Same for episode and music video.
  - `test_move_is_idempotent`: second call returns 0 and writes nothing.
  - `test_move_skips_foreign_rows`: PKC/jellyfin-kodi rows, a row of another cid of ours (moved only for its own cid), a row with case-different prefix, a files row under our prefix not referenced by movie/episode/musicvideo -> untouched.
  - `test_move_skips_a_taken_new_url`: a files row with the new URL already exists on the root path -> no exception, that row is not moved, one warning, others moved.
  - `test_repair_drift_keeps_old_rows_mapped`: sync service with a mapping of 0.3.0 rows -> `repair_drift` returns no changes, drops no mapping row, refetches nothing, removes no stray.
  - `test_move_after_kodi_db_copy`: rows moved, then reset to old form (simulating a Kodi upgrade copy) -> next repair moves them again.
  - StoreBusy during the move: the repair raises as today and the next start retries.
- [ ] **Step 2:** Run, expect FAIL.
- [ ] **Step 3:** Implement: per kind, select `(idFile, strFilename)` of files joined with that kind's table where `strFilename` starts with the exact `PLAY_PREFIX + cid + "/"` (LIKE plus an exact `substr` compare) and the rest holds no `/`; for each, `UPDATE files SET strFilename = new WHERE idFile = ?` unless a files row with that name exists on the same idPath. Write the folder row of each kind that had a row. No mapping change needed (file_id and path_id stay).
- [ ] **Step 4:** Unit suite passes.
- [ ] **Step 5:** Commit `fix(library): move 0.3.0 play urls into their kind folder in place`. Body: runs at every start, so a Kodi DB copied on upgrade or restored is moved again; ids, bookmarks and watched state stay.

### Task 5: e2e — info dialog on a bare ListItem, migration, old URL

**Files:**
- Create: `tests/kdev/test_e2e_info.py`
- Modify: `tests/kdev/kdev_helpers.py` (a probe like `probe_playing_item`: writes `jb_info.py` into addon_data and runs it with `RunScript`)
- Modify: README `### End to end in kodi-dev` if the run list names files

- [ ] **Step 1:** Tests, against a worker seeded with movies, shows and music videos:
  - `test_info_opens_movie_from_bare_item`: script builds `xbmcgui.ListItem(label, path=file)`, `getVideoInfoTag().setDbId(id)` and `setMediaType("movie")`, calls `xbmcgui.Dialog().info(item)`; wait `Window.IsActive(movieinformation)`; `ListItem.DBID`/`ListItem.DBType`/`ListItem.Title` in the dialog equal the movie's.
  - `test_info_opens_episode_from_bare_item` (DBType episode, the episode's title, not a movie of the same dbid), `test_info_opens_show_from_bare_item` (path = the show's `file` from `VideoLibrary.GetTVShowDetails`), `test_info_opens_musicvideo_from_bare_item`.
  - `test_movie_dbid_never_opens_as_episode`: pick a movie dbid that also exists as an episode id (seed has both ranges overlapping, else skip with reason), open the movie's bare item -> DBType movie.
  - `test_0_3_0_rows_move_on_start`: stop Kodi (`restart_kodi(..., edit=)`), rewrite a synced movie's and episode's file to the old form, add a bookmark and playcount, start -> same idFile and Kodi ids, new URL, bookmark and playcount kept, info opens, no new rows.
  - `test_old_url_still_plays`: `Player.Open` with `file: plugin://plugin.video.jellybear/play/<cid>/<id>` of a movie -> plays; stop.
- [ ] **Step 2:** Run on jellybear-0 (K21) and jellybear22-0 (K22) one after the other: pass. Show test fails? Investigate before calling it a flake (Kodi source, `GUIWindowVideoBase::OnItemInfo`).
- [ ] **Step 3:** Commit `test(e2e): open the info dialog from a bare item and move 0.3.0 rows`.

### Task 6: docs and release prep for 0.3.1

**Files:**
- Modify: `README.md` (owner test section for 0.3.1: steps for the three fixes and the migration on the box; known gaps), `docs/design.md` (play URL form and kind folders in 7.1/7.6; setup reads no other add-on's data in 7.8), `plugin.video.jellybear/addon.xml` (version 0.3.1, news)
- Test: `tests/unit/test_addon_xml.py` stays green

- [ ] **Step 1:** README and design updates.
- [ ] **Step 2:** `version="0.3.1"`; news replaced by a 0.3.1 block: each line starts with a place label and a colon, leads with the user's gain, mentions the new gummy bear icon; whole `<news>` text < 1500 chars (count it).
- [ ] **Step 3:** Unit suite passes; commit `chore(release): 0.3.1`.

---

## Addendum 2026-12-02: bare show info for every skin

Owner decision: a bare `ListItem(path=show file, dbid, tvshow)` must open the show's info page; `medialibraryscanpath` plus `check_exists` are allowed, scoped to our folders, listing nothing for a scan, answering only for our own rows; measure the cost per clean. Evidence: `.superpowers/sdd/2026-12-01-jellybear-v0.3.1/task-7-investigation.md` (AF3 opens shows through full videodb items, which already work; only the bare item needs a scraper on the series row; content on the series row survives a full clean but a partial clean on Kodi 21 deletes the row, its link and the show unless CheckExists answers; check_exists through `default.py` costs ≈165 ms per call, a bare stub ≈9 ms).

Global constraints added:
- Series paths move under a fixed prefix: `plugin://plugin.video.jellybear/show/<cid>/<series>/`, library tops `.../show/<cid>/<lib>/`. Series rows carry `tvshows`, `metadata.local`, `useFolderNames=1`, noUpdate 1 (useFolderNames 1 is required, or Kodi's "root tvshow folder" early return blocks even full library items).
- addon.xml: exactly one `<medialibraryscanpath content="tvshows">show/</medialibraryscanpath>`. No scan path for `play/` (a call per file per clean: ≈14 min for 5000 files through default.py). No `reuselanguageinvoker`.
- `check_exists` fast path in `default.py` before the heavy imports: answer `setResolvedUrl(handle, True, ListItem())` only for `show/<cid>/<id>/` where `<cid>` is a connection in jellybear.db and `<id>` is that connection's mapped tvshow item or a library of it; `False` for any other path. If jellybear.db cannot be read (missing, locked, damaged) answer True: a false "gone" makes Kodi delete the show and its ids; a kept stray is removed by our drift repair.
- A directory listing of anything under `show/` (Kodi scanning a source someone added) returns an empty directory, success, no items.
- Rows of 0.3.0 / 0.3.1~beta1 (`<cid>/<series>/`, `<cid>/<lib>/`) move in place to `show/...` (same idPath, so tvshowlinkpath, episode c19 and idParentPath stay) in the same first step of every drift repair as the play URL move, only for rows linked to our mapped shows and their tops.

### Task 7: series rows under show/ with content, check_exists, scan lists nothing (opus)

**Files:** `plugin.video.jellybear/addon.xml`, `default.py`, a small module for the fast path (e.g. `resources/lib/jellybear/adapters/kodi/check_exists.py`, stdlib + xbmcplugin/xbmcgui only), `adapters/kodi/router.py` (empty listing under `show/`), `domain/addon.py` (SHOW prefix), `adapters/kodi_db/video_writer.py`, `sql_video.py` (series/top paths, ownership `_link_ours`, `own_connection_ids`/`get_own_path_cids`, restore, move), `app/sync_service.py` (`_fix_paths` order), tests in `tests/adapters` and `tests/unit`.
- [ ] Tests first (K21 and K22 fixtures): series row and top written under `show/` with the values above; ownership and `own_connection_ids` see `show/<cid>/`; a 0.3.0/beta1 DB (series and top at `<cid>/...`) moves in place at repair with the same idPath, show id, links and c19, idempotent, foreign rows and lookalike case untouched; Kodi 21's path-step DELETE (copied from VideoDatabase.cpp:10180ff) with CheckExists true for our rows keeps them; check_exists answers True for a mapped show and a library of a live connection, False for an unknown cid, an unmapped id, a path outside `show/`, and True when jellybear.db is missing or locked; the fast path imports no `jellybear.composition`; a listing under `show/` ends the directory with no items; addon.xml has exactly the one scan path.
- [ ] Implement; full unit suite green.
- [ ] Commit `fix(library): let kodi find our shows' content and keep it through a clean`. Body: why the prefix and check_exists (partial clean deletes content rows of plugin paths unless the add-on vouches for them).

### Task 8: e2e must-pass for the bare show, AF3's routes and the clean; news (opus)

**Files:** `tests/kdev/test_e2e_info.py`, `tests/kdev/kdev_helpers.py`, `plugin.video.jellybear/addon.xml` (news), README owner test/known gaps.
- [ ] `test_info_opens_show_from_bare_item` becomes a plain must-pass (no xfail).
- [ ] AF3 emulation (investigation 1.5): widget click `GUI.ActivateWindow videos videodb://tvshows/titles/<id>/` lists the episodes; library `Action(Info)` on our show in Videos opens DBType tvshow with our id.
- [ ] Clean: silent full `VideoLibrary.Clean {"showdialogs": false}` and partial `VideoLibrary.Clean {"directory": <a local dir>}` on K21 and K22 keep our show ids, links, episodes, the series rows' content; the bare show info opens after each; measure Kodi's "Operation took" for both and log calls of check_exists.
- [ ] Move: a beta1/0.3.0-shaped DB (series at `<cid>/<series>/`) moves to `show/` on start with the same ids; bare show opens.
- [ ] News: the info-page line names shows ("movies, shows, episodes and music videos, from any skin"), under 1500 chars; README: remove the bare-show known gap, add the clean cost line if measurable.
- [ ] Run test_e2e_info.py on K21 then K22; commit `test(e2e): open a bare show and keep it through kodi's clean` and `docs: ...` for news/README (or fold the news into `chore(release): 0.3.1` is not needed).
