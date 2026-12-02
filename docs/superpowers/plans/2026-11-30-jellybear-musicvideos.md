# Jellybear Music Videos Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Sync Jellyfin music video libraries into Kodi's video database (the `musicvideo` tables of MyVideos131 and MyVideos143+), with artists, album, play state in both directions and playback.

**Architecture:**

- A music video is a `MediaItem` of the new kind `MUSIC_VIDEO`. It is written by the existing `KodiVideoStore` next to movies, through the same sync engine, mapping, gate and signal.
- Kodi's own rules apply: a music video's artists are `actor_link` rows, directors `director_link` rows, no video version row.
- The plan adds the music video branch in the DTO, the writer, the play-state signal and the Kodi→server path. The sync engine learns the library type in the integration task.

**Tech Stack:** Python (3.8 language level), Kodi `xbmc*` (stubbed), `requests`, `sqlite3`, `pytest` with `pytest-xdist`, kodi-dev workers `jellybear-1` (Kodi 21) and `jellybear22-1` (Kodi 22).

**Spec:** `docs/design.md` (binding): 2 and 5 (Musikvideos), 7.1, 7.2, 7.4, 7.6 (Resume-Reset), 9 Schritt 2, 10, 12. Kodi's musicvideo rules: xbmc `VideoDatabase.cpp` `SetDetailsForMusicVideo`, `VideoDatabase.h` `VIDEODB_ID_MUSICVIDEO_*` (tags `21.3-Omega`, `22.0rc2-Piers`). Fork rules: `/workspaces/jellyfin-kodi/jellyfin_kodi/objects/musicvideos.py` and `/workspaces/jellyfin-kodi-mv` commit `6d4ab202` (artists join the people). Rulings in force: `/dist/jellybear/.superpowers/sdd/2026-11-30-jellybear-v0.2/global-constraints.md`, the v0.2 ledger next to it, and the v0.2.1 ledger `/dist/jellybear/.superpowers/sdd/2026-11-30-jellybear-v0.2.1-fixes/progress.md`.

## Update for v0.2.1 (binding, overrides the v0.2 text below)

This plan was drafted against v0.2 (27b633e). It runs on v0.2.1 (head 5582ef4). Where the text below disagrees with this section, this section wins.

- Worktree `/dist/jellybear-musicvideos`, branch `v0.3-musicvideos`. Team lead merges into `v0.3`. No push, no merge, no release.
- **Version:** no bump. `addon.xml` and `jellybear/__init__.py` stay at `0.2.1`. Task 5 drops the `0.3.0~mv1` step; Task 6 builds `dist/plugin.video.jellybear-0.2.1.zip` inside this worktree only.
- **Mapping:** `jellybear.db` is at schema 3 (`item_map.kodi_db`, `shared_row.kodi_db`). Music video rows use `kodi_db = 'video'`, like movies. No migration; if one is needed, report BLOCKED.
- **Jellyfin port:** it returns domain items (`ServerItem`, `MediaItem`) and raises `ServerRefused`; the adapter builds every URL (art included, with the verifypeer suffix). The DTO branch stays inside `adapters/jellyfin/`.
- **Removal order:** `domain/model.py` `REMOVE_RANK` is the one order (there is no `_REMOVE_RANK` in `sync_service.py` and no `_ORDER` in `rebuild_service.py`). Task 2 adds `"musicvideo": 3` (same rank as movie). Removal runs in chunks (`rebuild_service.CHUNK`); music videos go through the same chunks, nothing new is needed there except tests.
- **Parent path (the movie.c23 rule) and the clean repair:** a music video's `c14` (`VIDEODB_ID_MUSICVIDEO_PARENTPATHID`) is the `idPath` of its own file's path row, as `movie.c23` is since v0.2.1. Kodi's clean uses `musicvideo.c14` for music videos (`VideoDatabase.cpp` CleanDatabase), so they survive a clean like movies. `c13` (base path) is left as a movie's `c22` is (not written). No backfill: no music video row exists from before.
- **Orphans:** `get_own_file_cids` (own_connection_ids) and `own_rows` must also look at `musicvideo`, or a removed connection's music videos are never swept.
- **Busy store:** writes go through the retrying cursor; `StoreBusy` is handled by the sync engine as for movies. Tests in Task 5 show a busy store on a music video page pauses and resumes, not fails items.
- **Error isolation:** per item, per page and per library with backoff, as in v0.2.1. Music video libraries get the same; Task 5 tests one 5xx page and one bad item.
- **Kodi versions:** only majors 21 and 22 are written (MyVideos131, 143–151). The schema gate (`REQUIRED_VIDEO`) gains `musicvideo`.
- **sync_service.py tables:** v0.2.1 has `_KODI_TYPES`; Task 5 adds `MUSIC_VIDEO: "musicvideo"`. The library-type-table refactor parked by the v0.2 review is not done in this branch (three parallel branches edit these tables; a refactor here would make the merge worse). Music videos add rows to the existing tables.
- **kdev:** this plan's own workers are `jellybear-1` (Kodi 21) and `jellybear22-1` (Kodi 22). Their compose.yaml mounts `/dist/jellybear-musicvideos/plugin.video.jellybear` permanently: no mount swap, no lock. Run the two one after the other, never in parallel. Never touch `jellybear-0`, `jellybear22-0` (the music step's), `pool-0..7`, `mv*` or any other instance.
- Task 1's library tool adds `data/media/musicvideos/` and a "Music Videos" library to the worker's Jellyfin (on `jellybear-1` and `jellybear22-1`).
- Rulings ledger: `.superpowers/sdd/2026-11-30-jellybear-musicvideos/progress.md` (git-ignored).

## Global Constraints

Kept from v0.2 (global-constraints.md), restated where a task needs the value:

- Add-on ID `plugin.video.jellybear`. Package `jellybear` under `plugin.video.jellybear/resources/lib/`.
- Kodi 21 = MyVideos131; Kodi 22 = MyVideos143–151 (22.0rc2 = 150 in kodi-dev, master = 151); newer majors are not written. The `musicvideo` table is the same in 131 and 150. Kodi writes no `videoversion` row for a music video in either version.
- Jellyfin 12.x only. `/Items` always with `parentId`, `includeItemTypes`, `recursive`.
- HTTP playback only. URLs Kodi opens carry `ApiKey=`.
- Python 3.8 language level; dependencies `script.module.requests`, `script.module.websocket` only.
- Play URL: `strFilename = plugin://plugin.video.jellybear/play/{connection_id}/{item_id}`, path rows as for movies.
- Coexistence (design 7.2):
  - Change or delete only rows in Jellybear's mapping, or rows under our prefix.
  - Never reuse a foreign `path` row.
  - Shared lookup rows (`actor`, `genre`, `studio`, `tag`): reuse by name; delete only if `created_by_us` and unlinked; never rename or overwrite a foreign one, art included.
  - IDs via `INSERT` without an ID plus `lastrowid`; explicit column lists; no `INSERT OR REPLACE` on shared tables.
  - `BEGIN IMMEDIATE`, each item in a `SAVEPOINT`.
  - No `DELETE` without own IDs, no `VACUUM`, no journal switch, no `UpdateLibrary` without a path.
- `jellybear.db` stays at `schema_version` 3. No migration; if one is needed, stop and report BLOCKED.
- R9 (mapping writes after the Kodi commit) and R12 (store and mapping work on the service worker) stand.
- One item's error never stops a sync. Usability over options: no new setting. No image-quality settings.
- No new user-facing string is planned. If one turns out to be needed, its id is in 32230–32239 and it is added in the integration task.
- Commits: Conventional Commits, all lowercase, imperative, subject only unless the why is not obvious. No attribution trailers.
- Tests: `.venv/bin/pytest -n auto -q` without Kodi; `-m kdev` against kodi-dev.

### Parallel work

- Worktree `/dist/jellybear-musicvideos`, branch `v0.3-musicvideos`, from v0.2.1 (5582ef4). Own venv: `python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt pytest-xdist==3.6.1`.
- kdev: workers `jellybear-1` and `jellybear22-1`, see the v0.2.1 update section.
- Sibling plans (music, browse) run at the same time. Before the integration task, touch only the files a task lists. The shared files (`app/sync_service.py`, `app/rebuild_service.py`, `addon.xml`) change in Task 5 only. This plan does not touch `app/service_loop.py`, `composition.py`, `strings.py`, `strings.po` or `resources/settings.xml`.
- `ItemKind.MUSIC_VIDEO` goes right after `MOVIE = "Movie"`; the music plan adds its kinds after `BOXSET`. The new `MediaItem` fields go at the end of the class. The music plan does not touch `MediaItem`.
- Test helpers: new ones in new modules (`tests/adapters/kodi_musicvideo_helpers.py`, `tests/kdev/musicvideo_helpers.py`); `tests/fakes.py`, `tests/adapters/foreign_rows.py` and `tests/kdev/kdev_helpers.py` only get additions.
- Names of v0.2 internals used here (the tables in `sync_service.py`, `_DETAILS` in `signal.py` and `userdata_service.py`, `_ART_OWNERS` in `video_writer.py`) are as of 27b633e. Where the review fixes renamed one, follow the new name and keep the intent.

### Check before DONE (every task, reviewer and implementer)

Each class below cost v0.2 a fix round. A task is not DONE until its tests answer each line that applies to its code, or its report says why it does not apply.

1. **Leaving or re-added connections.** Music video rows of a leaving or removed connection go with its other rows (`own_rows`, `own_connection_ids` list them). Nothing is written for a connection after its removal started. A re-added connection keeps its rows.
2. **Sync interrupts and resume.** A music video first sync stopped by Kodi's quit, by IPC work or by playback resumes from its last finished page (`sync_progress` kind `musicvideo`).
3. **Kept and queued play-state reports.** A music video's stop report the server did not take is kept and sent later. A resume reset made in Kodi while the server is down is queued in `queued_user_data` and sent later. A catch-up does not overwrite a music video that has a queued entry.
4. **Writes outside the write lock.** Every Kodi write inside `KodiVideoStore.transaction()`. No mapping write while it is open. No write from the Kodi callback or websocket threads.
5. **One item's server error stopping a run.** A malformed music video raw or a SQL error on one row fails that item only (`fail()` with name and library) and the page goes on.
6. **Rows Jellybear does not own.** A local music video (a scanned source), a PlexKodiConnect music video and an actor named like one of our artists keep every byte. Kodi's `delete_musicvideo` trigger only runs on our rows.
7. **Kodi 21 versus 22.** Every writer test runs on MyVideos131 and MyVideos150. `VideoLibrary.SetMusicVideoDetails` and the context-menu condition are confirmed in kdev on both.

## Review Focus

1. **A music video with people of its own and two artists** (fork commit `6d4ab202`). Expect: both artists are linked as actors after the people, the directors as directors; `c10` shows "A / B". Test: Task 2, `test_artists_join_the_people`; Task 3, `test_artists_and_directors_linked`.
2. **An artist name that a foreign actor already has.** Expect: the foreign actor row is linked, not renamed, its art kept. Test: Task 3, `test_foreign_actor_is_reused_for_an_artist`.
3. **Resume reset on a music video in Kodi, also while the server is down.** Expect: the server gets position 0 at once, or after it is back. Test: Task 4, `test_musicvideo_resume_reset_goes_to_the_server`, `test_musicvideo_reset_queued_while_down`.
4. **The music video library is switched to Off, or the connection removed.** Expect: our music video rows go, a local music video stays. Test: Task 3, `test_remove_keeps_foreign_musicvideo`; Task 5, `test_rebuild_removes_musicvideos`.
5. **The same music video from two connections.** Expect: two rows with their own play state. Test: Task 3, `test_two_connections_two_rows`.

---

## File Structure

```
plugin.video.jellybear/resources/lib/jellybear/
  domain/model.py                   + ItemKind.MUSIC_VIDEO (after MOVIE); MediaItem.album, MediaItem.track; REMOVE_RANK musicvideo
  adapters/jellyfin/dto.py          MusicVideo branch
  adapters/kodi_db/schema.py        REQUIRED_VIDEO["musicvideo"]
  adapters/kodi_db/sql_video.py     musicvideo SQL strings
  adapters/kodi_db/video_writer.py  musicvideo upsert/remove/exists/user data/own rows/art
  adapters/kodi/signal.py           musicvideo in _DETAILS/_CURRENT
  app/userdata_service.py           musicvideo in _DETAILS
  app/sync_service.py               (Task 5) tables
  app/rebuild_service.py            (Task 5) tests only unless a gap shows
  addon.xml                         (Task 5) context menu, description (version stays 0.2.1)
tools/kdev_musicvideos.py, tools/record_musicvideos.py
tests/fixtures/jellyfin/musicvideos_page.json
tests/adapters/kodi_musicvideo_helpers.py
tests/adapters/test_dto.py, test_video_writer_musicvideos.py, test_coexistence.py, test_kodi_signal.py
tests/unit/test_userdata_service.py, test_musicvideo_sync.py
tests/kdev/musicvideo_helpers.py, tests/kdev/test_e2e_musicvideos.py
```

## Shared Types (Task 2, used from Task 3 on)

- `ItemKind.MUSIC_VIDEO = "MusicVideo"`.
- `MediaItem` gains, at its end: `album: str = ""` and `track: Optional[int] = None`. Every other kind keeps the defaults.
- A music video's artists are `Person(name, "", "Artist", thumb)` entries in `MediaItem.people`, after its own people.
- KodiRef: `KodiRef("musicvideo", idMVideo, idFile, idPath)`.

## Rulings that bind tasks

- MV1: columns as Kodi writes them (`VIDEODB_ID_MUSICVIDEO_*`; `/workspaces/xbmc` is at 21.3-Omega):
  - `c00` title, `c04` runtime in seconds, `c05` directors, `c06` studios, `c08` plot, `c09` album, `c10` artists, `c11` genres, `c12` track. Lists are `" / "`-joined.
  - `c13` as a movie's `c22` (not written); `c14` = `str(idPath)` of the file's path row (the movie.c23 rule).
  - `c15` the uniqueid row id; `premiered` the date, else the year.
- MV2: links: artists as `actor_link` (role `""`, `cast_order` after the people); directors as `director_link`; genres, studios, tags as for movies; `uniqueid`, `art`, `streamdetails`, `bookmark`. `rating` only if Kodi's `SetDetailsForMusicVideo` writes one (check the source). No `videoversion` row.
- MV3: art: the primary image is `thumb` (a still, `ArtUrls._STILL_TYPES` already has MusicVideo); `poster` only when Jellyfin has a separate one; `fanart`, `clearlogo`, `banner` as for movies.

---

### Task 1: A music video library in kodi-dev and its recorded answers

**Files:**
- Create: `tools/kdev_musicvideos.py`, `tools/record_musicvideos.py`, `tests/fixtures/jellyfin/musicvideos_page.json`
- Test: `tests/adapters/test_musicvideo_fixture.py`

**Interfaces:**
- Produces:
  - `tools/kdev_musicvideos.py --instance NAME`: idempotent, run while the worker's Jellyfin runs.
    1. It puts three clips into `instances/NAME/data/media/musicvideos/`: hard links or copies of a seeded movie clip, each with a `.nfo` `<musicvideo>`.
       - "Kdev Clip One": artist "Neon Drift", album "Afterglow Avenue", year 2019, genre Synthwave, track 1, director "Kdev Director".
       - "Kdev Clip Two": artists "Neon Drift" and "Kaito Mori", no album.
       - "Kdev Clip Three": artist "Chrome Saints", album "Signal Lost", with an actor "Kdev Actor".
    2. It adds a library "Music Videos" with `collectionType=musicvideos` through the admin API, waits for the scan, and writes its id into the worker's `seed.json` under `libraries` (so `tools/kdev_seed.py --add tester:"Music Videos"` accepts the name).
  - `tools/record_musicvideos.py --instance NAME`: records `/Items?parentId=<Music Videos>&includeItemTypes=MusicVideo&recursive=true` with `SYNC_FIELDS` as `tester`. It reuses the scrubbing helpers of `tools/record_jellyfin.py` without changing that file.

- [ ] **Step 1:** run `kdev_musicvideos.py` on `jellybear-1` and `jellybear22-1`, one after the other.
- [ ] **Step 2: Record** on `jellybear-1`. In the task report, note what Jellyfin returns for each clip: `Artists`, `ArtistItems`, `Album`, `People`, `IndexNumber`, `ProductionYear`, `PremiereDate`. If Jellyfin does not read the `.nfo` artist into `Artists`, change the `.nfo`, not the DTO plan.
- [ ] **Step 3: Write the fixture test:**

```python
def test_recorded_musicvideos(): ...   # three items of Type MusicVideo; Clip Two has two Artists; Clip One has Album and a Director in People
```
- [ ] **Step 4: Run; expect PASS:** `.venv/bin/pytest -n auto -q tests/adapters/test_musicvideo_fixture.py`.
- [ ] **Step 5: Commit:** `git commit -m "test(musicvideos): add a kdev music video library and record its answers"`

### Task 2: Music videos from Jellyfin

**Files:**
- Modify: `jellybear/domain/model.py`, `jellybear/adapters/jellyfin/dto.py`
- Test: `tests/adapters/test_dto.py`

**Interfaces:**
- Consumes: `musicvideos_page.json`.
- Produces:
  - `ItemKind.MUSIC_VIDEO`, `MediaItem.album`, `MediaItem.track` (Shared Types).
  - `dto.to_media_item` for `Type == "MusicVideo"`:
    - `people` = the raw's `People` of the kinds already kept (Actor, Director, Writer), then one `Person(name, "", "Artist", None)` per artist (`ArtistItems[].Name`, else `Artists`), dropping an artist name that equals an earlier artist's;
    - `album = Album or ""`, `track = IndexNumber`;
    - `series_id`, `season_id`, `season_number`, `episode_number` and `set_name` None.

- [ ] **Step 1: Write the failing tests.**

```python
def test_musicvideo_kind_album_track(): ...      # Clip One: kind MUSIC_VIDEO, album "Afterglow Avenue", track 1
def test_artists_join_the_people(): ...          # Clip Three: people == (Actor "Kdev Actor", Artist "Chrome Saints")
def test_two_artists_in_order(): ...             # Clip Two: Artist "Neon Drift", Artist "Kaito Mori"
def test_movie_keeps_empty_album_and_track(): ...
```
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS:** `.venv/bin/pytest -n auto -q`.
- [ ] **Step 5: Commit:** `git commit -m "feat(musicvideos): map jellyfin music videos to media items"`

### Task 3: Writing music videos into MyVideos

**Files:**
- Modify: `jellybear/adapters/kodi_db/sql_video.py`, `jellybear/adapters/kodi_db/video_writer.py`, `jellybear/adapters/kodi_db/schema.py`, `tests/adapters/foreign_rows.py` (additions only)
- Create: `tests/adapters/kodi_musicvideo_helpers.py`
- Test: `tests/adapters/test_video_writer_musicvideos.py`, `tests/adapters/test_coexistence.py`, `tests/adapters/test_schema.py`

**Interfaces:**
- Consumes: Task 2 items.
- Produces (`_Txn` of `KodiVideoStore`):
  - `upsert(item)` for `MUSIC_VIDEO` -> `KodiRef("musicvideo", idMVideo, idFile, idPath)`. It writes columns MV1 and links MV2, art MV3, streams and user data. Files and path are as for a movie. An update keeps the ids and rewrites our links.
  - `remove(KodiRef("musicvideo", …))`: deletes the row (Kodi's `delete_musicvideo` trigger drops its links), its file, bookmark and streamdetails. It releases its shared rows and its path as for a movie. It returns `[]`.
  - `exists`, `set_user_data`, `own_rows(cid)` (music videos of the connection by play URL) and `own_connection_ids` know `musicvideo`.
  - `rewrite_art` handles it too (`_ART_OWNERS` + `"musicvideo"`).
  - `_MEDIA["musicvideo"] = _Media(Q.update_musicvideo_refs, ("genre", "studio"), ("Actor", "Artist", "Director"))`. `Actor` and `Artist` people go to `actor_link`, actors first.
  - `get_own_file_cids` and `own_rows` cover `musicvideo` (orphan sweep of a removed connection).
  - `REQUIRED_VIDEO["musicvideo"]`: every column the new SQL writes (`idMVideo`, `idFile`, `c00`, `c04`, `c05`, `c06`, `c08`, `c09`, `c10`, `c11`, `c12`, `c13`, `c14`, `c15`, `premiered` at least).
  - `foreign_rows.py` adds a local music video (`/music videos/clip.mkv`, artist actor "Neon Drift" with art) and a PKC-style one (`plugin://plugin.video.plexkodiconnect…`).

- [ ] **Step 1: Write the failing tests** (both fixtures).

```python
def test_musicvideo_written_with_kodi_columns(db): ...   # c00, c09 album, c10 "Neon Drift / Kaito Mori", c12 track, premiered, strFilename = play URL
def test_artists_and_directors_linked(db): ...           # actor_link media_type 'musicvideo' for both artists after the actor; director_link for the director
def test_no_videoversion_row(db): ...
def test_foreign_actor_is_reused_for_an_artist(db): ...  # foreign actor "Neon Drift" linked; name and art unchanged
def test_update_keeps_ids(db): ...
def test_play_state_and_resume(db): ...                  # files.playCount, bookmark type 1
def test_remove_keeps_foreign_musicvideo(db): ...
def test_two_connections_two_rows(db): ...               # two 32-hex cids, same item id -> two rows, own play state
def test_parent_path_is_the_file_path(db): ...           # c14 == str(files.idPath), the row Kodi's clean keeps
def test_busy_store_raises_store_busy(db): ...           # a locked MyVideos on a music video write -> StoreBusy, nothing half written
def test_own_rows_and_connection_ids_list_musicvideos(db): ...
def test_art_rewrite_covers_musicvideos(db): ...
# test_coexistence.py: the existing scenarios (first sync, update, remove, rebuild, remove connection, unknown schema) gain a music video item; the foreign hash covers the musicvideo table
```
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.** Port the SQL rules of `objects/kodi/queries.py` (`add_musicvideo`, `update_musicvideo`) without `max(id)`.
- [ ] **Step 4: Run the full suite; expect PASS** (incl. the schema test that checks written columns against `REQUIRED_VIDEO`).
- [ ] **Step 5: Commit:** `git commit -m "feat(kodi-db): write music videos into the video database"`

### Task 4: Play state of music videos in both directions

**Files:**
- Modify: `jellybear/adapters/kodi/signal.py`, `jellybear/app/userdata_service.py`
- Test: `tests/adapters/test_kodi_signal.py`, `tests/unit/test_userdata_service.py`

**Interfaces:**
- Produces:
  - `signal._DETAILS["musicvideo"] = ("VideoLibrary.SetMusicVideoDetails", "musicvideoid")`, `_CURRENT["musicvideo"] = ("VideoLibrary.GetMusicVideoDetails", "musicvideodetails")`.
  - `userdata_service._DETAILS["musicvideo"] = "VideoLibrary.GetMusicVideoDetails"`. A `VideoLibrary.OnUpdate` for one of our music videos is handled like a movie: echo dropped, a reset sent as `PlaybackPositionTicks=0`, queued while the server is down.
  - `KodiSignal.apply_user_data` for a music video passes `total` like a movie.

- [ ] **Step 1: Write the failing tests.**

```python
def test_musicvideo_play_state_through_jsonrpc(monkeypatch): ...  # SetMusicVideoDetails(musicvideoid=…, playcount, resume, lastplayed)
def test_musicvideo_echo_is_dropped(monkeypatch): ...
def test_musicvideo_resume_reset_goes_to_the_server(): ...        # OnUpdate {"item": {"type": "musicvideo", "id": 5}} with resume 0 -> set_user_data(item, 0)
def test_musicvideo_reset_queued_while_down(): ...                # server raises ConnectionLost -> queued_user_data row; flush_queued sends it
def test_foreign_musicvideo_update_ignored(): ...                 # not in mapping -> nothing sent
```
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(musicvideos): carry watched state and resume points both ways"`

### Task 5: Integration: the music video library type

**Shared files this task touches (and no other task):** `jellybear/app/sync_service.py`, `jellybear/app/rebuild_service.py`, `plugin.video.jellybear/addon.xml`, `jellybear/__init__.py`, `tests/unit/test_addon_xml.py`.

**Files:**
- Test: `tests/unit/test_musicvideo_sync.py` (new), `tests/unit/test_rebuild.py`

**Interfaces:**
- Produces:
  - `sync_service.py`:
    - `_PHASES["musicvideos"] = (("musicvideo", ItemKind.MUSIC_VIDEO, True),)`;
    - `_RANK[MUSIC_VIDEO] = 0`;
    - `_ALL_KINDS` and `_TOP_KINDS` + `MUSIC_VIDEO`;
    - `_KODI_TYPES[MUSIC_VIDEO] = "musicvideo"`;
    - `_PLAY_STATE_TYPES` + `"musicvideo"`;
    - `_CATCH_UP_KINDS["musicvideos"] = (MUSIC_VIDEO,)`, `_USER_DATA_KINDS["musicvideos"] = (MUSIC_VIDEO,)`;
    - `_OWN_ANCESTORS` + `"MusicVideo"`.
    - `SYNCED_TYPES` then holds `musicvideos`, so the library dialog offers Synchronisieren for it and defaults it on (design 8, R15).
  - `rebuild_service`: no table to change (REMOVE_RANK is in model.py, Task 2); tests show chunked removal of music videos.
  - `addon.xml`:
    - the context-menu `visible` condition also accepts `String.IsEqual(ListItem.DBTYPE,musicvideo)`;
    - the description (en/de) names music videos;
    - version stays `0.2.1`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_musicvideo_first_sync_writes_and_resumes(): ...   # FakeMediaServer with a musicvideos library: pages written; abort after page 1 -> progress "musicvideo" kept
def test_musicvideo_live_change_and_removal(): ...
def test_one_bad_musicvideo_fails_alone(): ...             # raw without Id / writer ItemError -> fail(name, library); others written
def test_musicvideo_page_5xx_is_isolated(): ...            # ServerRefused/5xx on one page -> that page's items recorded, the rest of the library written
def test_busy_store_pauses_a_musicvideo_sync(): ...        # StoreBusy -> run pauses and resumes, no failed items
def test_removed_connection_sweeps_musicvideos(): ...      # orphan sweep and remove_rows take music videos, chunked
def test_musicvideo_user_data_from_the_socket(): ...       # USERDATA -> signal.apply_user_data(KodiRef("musicvideo", …))
def test_catch_up_skips_a_queued_musicvideo(): ...
def test_rebuild_removes_musicvideos(): ...
def test_musicvideos_library_is_offered_for_sync(): ...    # ConnectionService library dialog: musicvideos library not greyed, default SYNC
```
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS:** `.venv/bin/pytest -n auto -q`.
- [ ] **Step 5: Commit:** `git commit -m "feat(musicvideos): sync music video libraries"`

### Task 6: kodi-dev end to end on Kodi 21 and 22, zip

**Files:**
- Create: `tests/kdev/musicvideo_helpers.py`, `tests/kdev/test_e2e_musicvideos.py`

- [ ] **Step 1: Per worker, one after the other:** remove the Kodi container, run `tools/kdev_musicvideos.py`, seed `.venv/bin/python tools/kdev_seed.py --instance jellybear-1 --add "tester:Movies,Music Videos" --add nopass:Shows`, `./kdev -i jellybear-1 up`, run Step 3. Same for `jellybear22-1`.
- [ ] **Step 2: Write the e2e tests** (`@pytest.mark.kdev`).

```python
def test_musicvideos_synced(worker): ...                 # VideoLibrary.GetMusicVideos: 3 with our file; Clip Two artist ["Neon Drift", "Kaito Mori"]; Clip One album
def test_musicvideo_plays_reports_and_resumes(worker, kdev): ...   # Player.Open musicvideoid; seek 120 s; stop -> server position ~120 s; Kodi resume ~120 s
def test_watched_from_the_server(worker): ...             # POST /UserPlayedItems/{id} -> Kodi playcount 1 within 10 s
def test_resume_reset_from_kodi(worker, kdev): ...        # context menu "Reset resume position" on a music video -> server position 0 within 10 s
def test_context_menu_on_a_musicvideo(worker, kdev): ...  # "Jellybear …" entry visible; favourite reaches the server
def test_library_off_removes_musicvideos(worker, kdev): ...   # restart_kodi(edit=choice Music Videos OFF) -> none of ours left, movies intact
def test_musicvideos_survive_kodi_clean(worker, kdev): ...    # VideoLibrary.Clean showdialogs=false -> our music videos still there (or back within 60 s), and the clean really ran
```
- [ ] **Step 3: Run on both workers; expect PASS:** `KDEV_INSTANCE=jellybear-1 .venv/bin/pytest -m kdev -v tests/kdev/test_e2e_musicvideos.py`, then `KDEV_INSTANCE=jellybear22-1 …`. The v0.1/v0.2/v0.2.1 e2e files must stay green on both workers (run solo, not in parallel).
- [ ] **Step 4: Build:** `.venv/bin/python tools/build_zip.py` -> `dist/plugin.video.jellybear-0.2.1.zip` in this worktree (a test build; the version comes from integration).
- [ ] **Step 5: Commit:** `git commit -m "test(musicvideos): run music video sync end to end on kodi 21 and 22"`
- [ ] **Step 6: Report** the owner-test steps and the known gaps for the merge (README is not changed in this plan).

---

## Settled for this plan

1. A music video is a `MediaItem` in the video DB, written the way Kodi's own scanner writes it (MV1–MV3). The music DB is not touched.
2. Artists are actors of the music video, as in Kodi and in the fork fix `6d4ab202`. They are not linked to music-DB artists.
3. The context menu (favourite, refresh) covers music videos; it needs only the `visible` condition.
4. No new string and no new option.

## Not settled

- How Jellyfin fills `Artists` from a `.nfo` in kdev. Task 1 records it; the DTO follows what 12.x returns.

## Spec coverage (self-review record)

| Design section | Task(s) |
|---|---|
| 2 / 5 Musikvideos funktionieren | 1–6 |
| 7.1 SQL, gate columns, lastrowid | 3 |
| 7.2 Koexistenz (rules 1–6) | 3 (coexistence scenarios), 6 |
| 7.4 Live, Nachholen, Gate | 5 |
| 7.5 Fehler pro Item, fortsetzbar | 5 |
| 7.6 Wiedergabe, Reporting, Resume-Reset sofort | 4, 6 |
| 8 Bibliotheken: Musikvideos ab Schritt 2 Synchronisieren | 5 |
| 10 End to end Kodi 21 and 22 | 6 |
