# Jellybear migration from jellyfin-kodi Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An explicit, confirmed action "Einträge von Jellyfin für Kodi entfernen" that removes jellyfin-kodi's rows from MyVideos and MyMusic through jellyfin-kodi's own mapping, chunked, resumable and idempotent, leaving every other row byte-identical.

**Architecture:** A read-only source adapter reads jellyfin-kodi's `jellyfin.db` (gated on tables and columns). The Kodi video and music stores get two transaction methods each: remove one jellyfin-kodi media row after an identity check, and sweep the shared rows that row left unlinked. An app service walks the rows in removal order, in chunks of 200 per Kodi transaction, each row in its own savepoint, and records "done" with a fingerprint of `jellyfin.db`. The service loop runs it as due work (like a rebuild); the plugin offers it once and lists it in the root menu.

**Tech Stack:** Python 3.8 language level, sqlite3, pytest (+xdist), kodi-dev (Kodi 21 / 22 + Jellyfin 12) for e2e.

**Spec:** `docs/design.md` step 4 ("Schritt 4 – Umstieg von jellyfin-kodi"), 7.1, 7.2; team-lead's step brief (2026-11-30); common brief `/dist/jellybear/.superpowers/v0.3/common-brief.md`. jellyfin-kodi source: `/workspaces/jellyfin-kodi`, branch `release` (`jellyfin_kodi/database/__init__.py` `jellyfin_tables`, `database/queries.py`, `objects/*.py remove`).

## Facts found before planning (binding)

- `jellyfin.db` lives in **`special://database/jellyfin.db`** (Kodi's Database folder, next to MyVideos), not in addon_data. `addon_data/plugin.video.jellyfin/` holds `data.json` (servers, tokens) and `settings.xml` (`server`, `username`, `useDirectPaths`).
- Table `jellyfin(jellyfin_id TEXT UNIQUE, media_folder, jellyfin_type, media_type, kodi_id, kodi_fileid, kodi_pathid, parent_id, checksum, jellyfin_parent_id, sync_checksum)`; `jellyfin_parent_id` and `sync_checksum` were added later (`ALTER TABLE`). `media_type` ∈ movie, set, tvshow, season, episode, musicvideo, artist, album, song. `parent_id` is the Kodi parent id: season → idShow, episode → idSeason, song → idAlbum, movie → idSet. A tvshow row can be listed under several jellyfin ids (pooled series): dedupe by (media_type, kodi_id).
- Add-on mode forms: video file `plugin://plugin.video.jellyfin/<lib>/<series?>/?filename=…&id=<jellyfin_id>&dbid=…&mode=play`; video paths under `plugin://plugin.video.jellyfin/` (root path row `plugin://plugin.video.jellyfin/` with `strContent='tvshows'`); song path `<server>/Audio/<jellyfin_id>/`, file `stream.<ext>?static=true`. Direct-path mode (`useDirectPaths` = `1`) writes real file system paths, shared with local sources.
- Kodi triggers do the per-media cleanup: `delete_movie/episode/musicvideo/tvshow/season/set` (links, art, uniqueid, rating, videoversion, tvshowlinkpath, seasons), `delete_file` (bookmark, settings, stacktimes, streamdetails, videoversion), `delete_tag` (unlinked tags), `delete_person` (actor art); music `tgrDeleteSong` (song_artist, song_genre, art), **`tgrDeleteAlbum` deletes every song of the album**, `tgrDeleteArtist` (album_artist, song_artist, discography, art); `tgrDeleteSongArtist/AlbumArtist` write `removed_link` (Kodi's own behaviour, left as is).
- kdev workers `jellybear-1` / `jellybear22-1` carry a real jellyfin-kodi state: `jellyfin.db` lists 1003 movies, 807 episodes, 82 seasons, 42 shows, 30 songs, 7 albums, 4 artists; the Kodi DB has the 807 episodes but **none of the 1003 movies** (the video DB was reset to the template, `jellyfin.db` was not). Stale mapping entries are therefore a real case, not a corner case.

## Rulings (controller, recorded in the ledger)

- R-M1 **Identity before delete.** A media row (movie, episode, musicvideo, song) is removed only if its ids match the mapping (`idMovie`+`idFile`, `idEpisode`+`idFile`, `idMVideo`+`idFile`, `idSong`+`idPath`) **and** its file matches jellyfin-kodi: add-on mode: `strFilename` starts with `plugin://plugin.video.jellyfin/` and its query `id` equals the `jellyfin_id` (song: path ends `/Audio/<jellyfin_id>/`); direct-path mode (setting `useDirectPaths` = `1`): `strFilename` not starting with `plugin://`, and the ids match. A tvshow needs a `tvshowlinkpath` row `(kodi_id, kodi_pathid)` whose path is jellyfin-kodi's form (add-on: prefix; direct: not `plugin://`). A season needs `seasons(idSeason=kodi_id, idShow=parent_id)` and that show passing the tvshow check. Kodi ids are reused (no AUTOINCREMENT), so the ids alone never suffice. Cost: a direct-path row whose ids were reused by a local scan of the same kind with a reused idFile is the one case left; accepted (needs a stale `jellyfin.db` plus a direct-path setup).
- R-M2 **Jellybear's rows are never candidates:** a row listed in `jb.item_map` (same kodi_db, kodi_type, kodi_id), a file or path under `plugin://plugin.video.jellybear/`, and a shared row listed in `jb.shared_row` are skipped. Cost: none.
- R-M3 **Shared rows** (actor incl. director/writer, genre, studio, country, tag, set; music artist, album, genre; paths) go only when nothing links them any more, after the chunk's media rows are gone. Mapped `set`, `album`, `artist` rows are shared rows too: deleted only when unlinked (`movie.idSet`; `song.idAlbum`; `song_artist`/`album_artist`). The artist `[Missing Tag]` (Kodi's id of the missing-tag artist, looked up by name as `music_writer._missing_tag` does) is never deleted. Cost: none.
- R-M4 **Paths:** a path row is deleted only when unlinked (no `files.idPath`, no `tvshowlinkpath.idPath`, no child `idParentPath`; music: no `song.idPath`) **and** it is jellyfin-kodi's own form (video: starts with `plugin://plugin.video.jellyfin/`; music: matches `^https?://.+/Audio/[0-9a-f]{32}/$`). Unlinked parents are walked up the same way. Direct-path rows stay (they may be a user's source root; Kodi's clean handles leftovers). Cost: leftover empty direct paths.
- R-M5 **`jellyfin.db` is read-only** (`file:…?mode=ro` URI, timeout 2 s, never `immutable`, so its WAL is read). Jellybear writes nothing in jellyfin-kodi's files, settings or add-on folder.
- R-M6 **Progress without a work list.** Each run reads the live mapping and skips rows that are gone or fail the identity check, so a resumed or repeated run is cheap and idempotent. The mapping meta key `jellyfin_kodi.move` holds `due` while a run is wanted or unfinished, and `done:<fingerprint>` after a complete run (fingerprint = sha1 over the key columns of every mapping row, ordered by jellyfin_id, rowid; see the ledger ruling of Task 1). While done with the same fingerprint, the action says "nothing left" and the root entry hides. Cost: a run walks the whole mapping (PK lookups, ~2 000 rows on the test bed).
- R-M7 **Offer once, in the plugin.** At the end of a setup, or at the next root open for an install that already has a connection, the plugin asks once (meta key `jellyfin_kodi.offered`) when jellyfin-kodi is detected (add-on installed **or** `jellyfin.db` exists) and the move is not done. No service-side offer after the first sync: an existing install would never see it, and a dialog from the service blocks its loop. The root lists "Einträge von Jellyfin für Kodi entfernen" while detected and not done. For jellyfin-kodi, the setup's foreign hint (7.2 rule 7) is replaced by the offer; the PKC hint stays.
- R-M8 **Take-over:** the setup pre-fills the address input with `settings.xml` `server` and the user name input with `username` when jellyfin-kodi is detected. Never the token (`data.json` is not read at all). Cost: one small XML read.
- R-M9 **Play state:** not carried over. jellyfin-kodi reported its state to the server; Jellybear's sync writes the server's state into its own rows. Cost: an unreported local change of jellyfin-kodi is lost (same as uninstalling it).
- R-M10 **After the run:** the service shows one OK dialog with the counts and the advice to disable or uninstall "Jellyfin für Kodi" if the add-on is still enabled (`System.HasAddon`), else a notification with the counts. It never disables the add-on itself.
- R-M11 **String ids 32280–32299** (music 32210–32229, music videos 32230–32239, browse 32240–32279).
- R-M12 Version stays 0.2.1 (common brief). No `jellybear.db` schema change (meta keys only).

## Global Constraints

- Worktree `/dist/jellybear-migration`, branch `v0.3-migration` (from v0.3 c84bf05). No push, no merge, no release, no version bump.
- Python 3.8 language level; no new dependency.
- Coexistence (design 7.2): change or delete only rows that pass R-M1/R-M2/R-M3/R-M4; explicit column lists; no `DELETE` without ids; no `VACUUM`; no journal switch; no `UpdateLibrary` without a path; never touch Textures.
- Kodi writes inside `store.transaction()` (`BEGIN IMMEDIATE`, retrying cursor), each row in `tx.item(name)` (savepoint, `ItemError` isolates); `StoreBusy` propagates and the run stays due. Mapping writes only after the Kodi commit (R9), on the service worker (R12).
- Kodi 21 (MyVideos131, MyMusic83) and Kodi 22 (MyVideos143–151, MyMusic84+): every store test runs on both fixture versions. Gate on `PRAGMA table_info`, not version numbers.
- One row's failure never stops the removal; the removal stops only before a chunk (Kodi quits, playback starts) and resumes.
- Commits: Conventional Commits, lowercase, imperative, subject only unless the why is not obvious, no attribution trailers.
- Tests: `.venv/bin/pytest -n auto -q` (baseline 1554 passed); kdev with `-m kdev`, Kodi 21 worker then Kodi 22 worker, never in parallel.

## Review Focus

1. **Stale mapping pointing at someone else's row** (the kdev state: 1003 mapped movies, none in Kodi; ids reused by Jellybear, local or PKC rows) → nothing of theirs changes. Test in Task 2 (`test_stale_ids_on_foreign_rows_are_kept`) and Task 3 (music).
2. **An album that local songs share** with jellyfin-kodi songs → the album and the local songs stay (`tgrDeleteAlbum` would delete them). Task 3 `test_album_with_local_song_is_kept`.
3. **jellyfin.db locked or mid-write by a still-running jellyfin-kodi** → the run reports it could not read the mapping, nothing is removed, the key stays `due`, no crash. Task 1 `test_locked_db_raises_unreadable`, Task 4 `test_unreadable_source_keeps_due`.
4. **Kodi quits or playback starts mid-run** → stops before the next chunk, resumes at the next start, ends with the same result as an uninterrupted run. Task 4 `test_stop_and_resume_equals_one_run`, Task 6 e2e step 5.
5. **jellyfin-kodi still enabled after the run** → the advice dialog says so; a second run after jellyfin-kodi changed `jellyfin.db` runs again under the identity checks. Task 4 `test_changed_fingerprint_runs_again`, Task 5 `test_advice_dialog_when_still_enabled`.

---

## File Structure

```
plugin.video.jellybear/resources/lib/jellybear/
  domain/jellyfin_kodi.py            (T1) JfkRow, JfkUnreadable, VIDEO_TYPES/MUSIC_TYPES, order
  ports/jellyfin_kodi.py             (T1) JfkSource protocol
  adapters/jellyfin_kodi/__init__.py (T1)
  adapters/jellyfin_kodi/source.py   (T1) read-only jellyfin.db + settings.xml reader
  adapters/kodi_db/jfk_video.py      (T2) identity checks, delete, sweep SQL for MyVideos
  adapters/kodi_db/video_writer.py   (T2) _Txn.remove_jellyfin_kodi / sweep_jellyfin_kodi
  adapters/kodi_db/jfk_music.py      (T3) same for MyMusic
  adapters/kodi_db/music_writer.py   (T3) _MusicTxn methods
  adapters/kodi_db/routed_store.py   (T3) routing of both methods
  ports/library_store.py             (T2) LibraryTxn gains the two methods
  app/jellyfin_kodi_move.py          (T4) MoveService
  app/service_loop.py, composition.py, adapters/kodi/router.py,
  app/connection_service.py, strings.py, resources/language/*/strings.po   (T5)
tests/
  adapters/jfk_helpers.py            (T1) build a jellyfin.db, add jellyfin-kodi rows to Kodi fixtures
  adapters/test_jfk_source.py        (T1)
  adapters/test_jfk_video.py         (T2)
  adapters/test_jfk_music.py         (T3)
  unit/test_jellyfin_kodi_move.py    (T4)
  unit/test_service_loop_move.py, adapters/test_router.py, unit tests of connection_service (T5)
  kdev/test_e2e_migration.py, kdev/migration_helpers.py   (T6)
```

---

### Task 1: Read jellyfin-kodi's mapping

**Files:**
- Create: `domain/jellyfin_kodi.py`, `ports/jellyfin_kodi.py`, `adapters/jellyfin_kodi/__init__.py`, `adapters/jellyfin_kodi/source.py`, `tests/adapters/jfk_helpers.py`, `tests/adapters/test_jfk_source.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class JfkRow: jellyfin_id: str; media_type: str; kodi_id: int; file_id: Optional[int]; path_id: Optional[int]; parent_id: Optional[int]` and property `kodi_db -> "video" | "music"`.
  - `VIDEO_TYPES = ("episode", "season", "tvshow", "movie", "musicvideo", "set")`, `MUSIC_TYPES = ("song", "album", "artist")`; `def removal_order(rows: Iterable[JfkRow]) -> List[JfkRow]` — sorted by `domain.model.removal_rank(media_type)`, then kodi_id; deduped on (media_type, kodi_id) (first jellyfin_id wins); unknown media types dropped.
  - `class JfkUnreadable(JellybearError)`.
  - `class JfkSource(Protocol)`: `found() -> bool`; `rows() -> List[JfkRow]` (ordered, raises `JfkUnreadable`); `fingerprint() -> str` (raises `JfkUnreadable`); `direct_paths() -> bool`; `server() -> str`; `user_name() -> str`; `enabled() -> bool`.
  - `class JellyfinKodiSource` in `adapters/jellyfin_kodi/source.py`: `__init__(self, database_dir: str, addon_data_dir: str, has_addon: Callable[[str], bool])`. `found()` = `has_addon("plugin.video.jellyfin")` or `<database_dir>/jellyfin.db` exists. `enabled()` = `has_addon(...)`. `server()`, `user_name()`, `direct_paths()` read `<addon_data_dir>/settings.xml` (Kodi's `<settings version="2"><setting id="…">value</setting>`), `""`/False on any error.
  - Test helpers (`jfk_helpers.py`): `make_jellyfin_db(path, rows, *, legacy=False)` with the release DDL (`legacy=True` omits `jellyfin_parent_id` and `sync_checksum`), WAL mode; `write_settings(addon_data_dir, server=..., username=..., direct="0")`.

- [ ] **Step 1: Write failing tests** in `test_jfk_source.py`:
  - `test_rows_in_removal_order` — rows of all nine types come back episode, season, tvshow, movie/musicvideo, set, song, album, artist; NULL `kodi_fileid` → `file_id is None`.
  - `test_pooled_show_listed_once` — two jellyfin ids for one tvshow kodi_id → one row.
  - `test_legacy_columns_are_optional` — `legacy=True` reads fine.
  - `test_missing_column_raises_unreadable` — a `jellyfin` table without `kodi_fileid` → `JfkUnreadable`; no `jellyfin` table → `JfkUnreadable`.
  - `test_locked_db_raises_unreadable` — another connection holds `BEGIN EXCLUSIVE` → `JfkUnreadable` within ~2 s.
  - `test_read_only` — after `rows()` and `fingerprint()` the file's bytes and mtime are unchanged and no `-journal` is created; WAL content written by another connection (not checkpointed) is seen.
  - `test_fingerprint_changes_with_rows` — adding a row changes it; reading twice gives the same value.
  - `test_found_by_db_or_addon`, `test_settings_values` (server, username, direct_paths true for `1`), `test_missing_settings_are_empty`.
- [ ] **Step 2:** `.venv/bin/pytest tests/adapters/test_jfk_source.py -q` → FAIL (module missing).
- [ ] **Step 3:** Implement. Open with `sqlite3.connect("file:%s?mode=ro" % quote(path), uri=True, timeout=2)`; gate with `PRAGMA table_info(jellyfin)` on the required columns `jellyfin_id, media_type, kodi_id, kodi_fileid, kodi_pathid, parent_id`; any `sqlite3.Error` → `JfkUnreadable`. Close the connection in every path.
- [ ] **Step 4:** Focused tests PASS; full suite PASS.
- [ ] **Step 5:** `git commit -m "feat(migration): read jellyfin-kodi's mapping read-only"`

### Task 2: Remove jellyfin-kodi's video rows

**Files:**
- Create: `adapters/kodi_db/jfk_video.py`, `tests/adapters/test_jfk_video.py`
- Modify: `adapters/kodi_db/video_writer.py` (`_Txn`), `ports/library_store.py` (`LibraryTxn`), `tests/adapters/jfk_helpers.py` (add `populate_jellyfin_kodi_video(conn, direct=False) -> List[JfkRow]`: two movies in a set with actor/genre/studio/country/tag links, one show with 2 seasons and 3 episodes under `plugin://plugin.video.jellyfin/<lib>/<series>/` plus the root path, one music video; bookmarks and streamdetails on the files; with `direct=True` the same with `/nas/…` paths)

**Interfaces:**
- Consumes: `JfkRow`, `removal_order` (T1).
- Produces on `LibraryTxn` (video `_Txn` now, music and routed in T3):
  - `remove_jellyfin_kodi(self, row: JfkRow, direct_paths: bool) -> bool` — True: the row was jellyfin-kodi's and is gone; False: not there or failed the identity check (R-M1, R-M2), nothing changed. For `set` rows it only records the set as a candidate and returns False unless it was deleted by a sweep later (sets count via the sweep).
  - `sweep_jellyfin_kodi(self) -> int` — deletes the recorded candidates that are now unlinked (R-M3, R-M4), each in its own savepoint; returns how many shared rows went; clears the candidate list. Candidates recorded inside an item savepoint that rolled back may stay recorded: the sweep's link check makes that harmless.

- [ ] **Step 1: Failing tests** (parametrized over `MyVideos131` and `MyVideos150` like `test_video_writer_movies.py`; `foreign_rows.populate` plus one Jellybear movie and one Jellybear episode written through the store; `fingerprint(conn)` from `foreign_rows` covers foreign + Jellybear rows):
  - `test_removes_all_jellyfin_kodi_rows` — after removing every row of `populate_jellyfin_kodi_video` in `removal_order` and one sweep: no `files` row under `plugin://plugin.video.jellyfin/`, no `path` row with that prefix, no movie/episode/season/tvshow/musicvideo of theirs, their bookmarks/streamdetails/art/uniqueid gone; the foreign+Jellybear fingerprint is unchanged.
  - `test_shared_rows_linked_elsewhere_stay` — genre "Drama" and actor "Kdev Actor" linked by the local movie, and the foreign set, stay; an actor linked only by jellyfin-kodi goes, with its art; their set goes once its movies are gone; a tag linked only by them goes.
  - `test_stale_ids_on_foreign_rows_are_kept` — JfkRows whose kodi ids point at the local movie, the PKC movie, the Jellybear movie and the Jellybear episode (with matching file ids) → all return False, fingerprint unchanged.
  - `test_jellybear_shared_rows_are_kept` — a genre in `jb.shared_row` left unlinked by the removal stays.
  - `test_direct_paths` — with `direct=True` and `direct_paths=True` the media rows go and the `/nas/…` path rows stay; with `direct_paths=False` nothing goes.
  - `test_season_of_a_foreign_show_is_kept` — a season row id mapped with `parent_id` of the local/Jellybear show stays.
  - `test_second_run_changes_nothing` — a second pass returns False for every row and leaves the DB byte-identical (`iterdump` equal).
  - `test_one_bad_row_does_not_stop_the_rest` — a row whose delete raises (monkeypatch one SQL to fail for one id) inside `tx.item` raises `ItemError`, the others in the same transaction still go.
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement `jfk_video.py` as functions on the retrying cursor (identity per R-M1, candidate collection before the delete: `actor_link`, `director_link`, `writer_link` → actor; `genre_link`, `studio_link`, `country_link`, `tag_link`; `movie.idSet`; file's `idPath`; tvshow's `tvshowlinkpath` paths; sweep order sets, actors, genres, studios, countries, tags, then paths child-first walking `idParentPath`). Media delete: the media row, then its `files` row (triggers do the rest). Jellybear exclusions query `jb.item_map` / `jb.shared_row` (`kodi_db='video'`). `_Txn` holds the candidate set and delegates.
- [ ] **Step 4:** focused PASS, full suite PASS.
- [ ] **Step 5:** `git commit -m "feat(migration): remove jellyfin-kodi's video rows through its mapping"`

### Task 3: Remove jellyfin-kodi's music rows and route both

**Files:**
- Create: `adapters/kodi_db/jfk_music.py`, `tests/adapters/test_jfk_music.py`
- Modify: `adapters/kodi_db/music_writer.py` (`_MusicTxn`), `adapters/kodi_db/routed_store.py` (`_RoutedTxn`), `tests/adapters/jfk_helpers.py` (add `populate_jellyfin_kodi_music(conn) -> List[JfkRow]`: artists "Chrome Saints" and "Neon Drift", 2 albums, 4 songs with paths `http://jellyfin:8096/Audio/<id>/` and files `stream.flac?static=true`, song genres, art)

**Interfaces:**
- Consumes: T1 types; T2 method signatures.
- Produces: the same two methods on `_MusicTxn`; `_RoutedTxn.remove_jellyfin_kodi(row, direct_paths)` routes by `row.kodi_db`, `_RoutedTxn.sweep_jellyfin_kodi()` sweeps every store opened in this transaction (sweep before the routed txn commits a DB when switching to the other one). Music DB missing: rows with `kodi_db == "music"` return False.

- [ ] **Step 1: Failing tests** (MyMusic83 and MyMusic84; `foreign_music_rows` plus Jellybear music written through the store; a music fingerprint of foreign + Jellybear rows, reusing `foreign_music_rows` helpers):
  - `test_removes_all_jellyfin_kodi_music` — songs, their paths, albums, artists, genres, art of theirs gone; fingerprint unchanged.
  - `test_album_with_local_song_is_kept` — a local song (path `/music/…`) on their album → album and local song stay, their songs go.
  - `test_artist_shared_with_local_music_stays` — "Neon Drift" (`FOREIGN_ARTIST`) linked by a local song stays with its biography and art.
  - `test_missing_tag_artist_is_kept`.
  - `test_stale_song_ids_are_kept` — a mapped song id pointing at a local or Jellybear song (matching idPath) → False, unchanged.
  - `test_second_run_changes_nothing`.
  - `test_routed_txn_routes_by_db` in `test_routed_store.py`: one transaction with a video and a music row sweeps both DBs; without a music store the music row returns False.
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement. Song delete: `DELETE FROM song` (trigger) after collecting `song_artist` artists, `song_genre` genres, `idAlbum`, `idPath`. Sweep order albums (no `song.idAlbum`; collect their `album_artist` artists before the delete), artists (no `song_artist`, no `album_artist`, not missing tag), genres (no `song_genre`), paths (R-M4 music form). Exclusions via `jb.item_map`/`jb.shared_row` with `kodi_db='music'` and Jellybear's album/artist marks as `music_writer` reads them.
- [ ] **Step 4:** focused PASS, full suite PASS.
- [ ] **Step 5:** `git commit -m "feat(migration): remove jellyfin-kodi's music rows through its mapping"`

### Task 4: The move service

**Files:**
- Create: `app/jellyfin_kodi_move.py`, `tests/unit/test_jellyfin_kodi_move.py`
- Modify: `tests/fakes.py` (additions only: `FakeJfkSource`; fake store txn methods `remove_jellyfin_kodi`/`sweep_jellyfin_kodi` recording calls)

**Interfaces:**
- Consumes: `JfkSource` (T1), `LibraryStore` with the T2/T3 methods, `MappingStore.meta_get/meta_set/batch`, `KodiSignal.batch_written`.
- Produces:
  - `MOVE_KEY = "jellyfin_kodi.move"`, `OFFERED_KEY = "jellyfin_kodi.offered"`, `CHUNK = 200`.
  - `class Moved(NamedTuple): removed: int; shared: int; kept: int; done: bool; unreadable: bool`.
  - `class MoveService.__init__(self, store, source: JfkSource, mapping, signal, go_on: Callable[[], bool] = lambda: True, chunk: int = CHUNK)`.
  - `pending(self) -> bool` — `source.found()` and not (`MOVE_KEY` == `"done:" + fingerprint`); unreadable fingerprint → True while found.
  - `request(self) -> None` — sets `MOVE_KEY = "due"`.
  - `due(self) -> bool` — `MOVE_KEY == "due"`.
  - `should_offer(self) -> bool` — `pending()` and `OFFERED_KEY` unset; `mark_offered(self) -> None`.
  - `run(self) -> Moved` — reads `source.rows()` (`JfkUnreadable` → `Moved(0,0,0,False,True)`, key stays `due`); fingerprint read **before** the rows; per chunk: stop check (`go_on()` False → `done=False`), one `store.transaction()`, each row in `tx.item("jellyfin-kodi %s %d")` (`ItemError` → counted `kept`, logged, goes on), `sweep_jellyfin_kodi()` at chunk end; `signal.batch_written()` after any commit (also when an exception ends the run, as `rebuild_service._signal_quietly`); `StoreBusy` propagates with the key still `due`; at the end `MOVE_KEY = "done:<fingerprint>"`.

- [ ] **Step 1: Failing tests:**
  - `test_runs_in_order_in_chunks` — 450 rows, chunk 200 → 3 transactions, rows in order, one sweep per chunk.
  - `test_stop_and_resume_equals_one_run` — `go_on` False after chunk 1 → `done False`, key `due`; a second run (go_on True) removes the rest; totals equal a single run's against the same fake store.
  - `test_one_failing_row_is_kept_and_counted`.
  - `test_unreadable_source_keeps_due`.
  - `test_store_busy_propagates_and_keeps_due`.
  - `test_done_hides_and_changed_fingerprint_runs_again` — after done, `pending()` False; fingerprint changed → True.
  - `test_offer_once` — `should_offer` True once, False after `mark_offered`; False when not found or done.
  - `test_signal_after_commit` (also on an exception mid-run).
- [ ] **Step 2:** run → FAIL. **Step 3:** implement. **Step 4:** PASS + full suite.
- [ ] **Step 5:** `git commit -m "feat(migration): run the jellyfin-kodi removal in resumable chunks"`

### Task 5: Wire it into the service, the plugin and the setup

**Files:**
- Modify: `strings.py`, `resources/language/resource.language.en_gb/strings.po`, `resource.language.de_de/strings.po`, `composition.py`, `app/service_loop.py`, `adapters/kodi/router.py`, `app/connection_service.py`
- Test: `tests/unit/test_service_loop_move.py` (new), `tests/adapters/test_router.py`, the existing connection-service test module, `test_strings`

**Interfaces:**
- Consumes: `MoveService`, `Moved`, `JellyfinKodiSource`.
- Produces: IPC op `"move_jellyfin_kodi"`; router action `move`; strings:
  - 32280 `MOVE_ENTRY` "Remove Jellyfin for Kodi's entries" / "Einträge von Jellyfin für Kodi entfernen"
  - 32281 `MOVE_TEXT` "Jellybear removes the titles that Jellyfin for Kodi put into the Kodi library. Jellybear's own titles, local titles and other add-ons' titles stay. Then disable or uninstall Jellyfin for Kodi. Remove them now?" / "Jellybear entfernt die Titel, die Jellyfin für Kodi in die Kodi-Bibliothek geschrieben hat. Eigene, lokale und fremde Titel bleiben. Danach Jellyfin für Kodi deaktivieren oder deinstallieren. Jetzt entfernen?"
  - 32282 `MOVE_OFFER` "Jellyfin for Kodi is installed. Its titles would show twice next to Jellybear's. Remove its entries from the Kodi library now?" / "Jellyfin für Kodi ist installiert. Seine Titel stünden doppelt neben denen von Jellybear. Seine Einträge jetzt aus der Kodi-Bibliothek entfernen?"
  - 32283 `MOVE_STARTED` "Removing Jellyfin for Kodi's entries…" / "Einträge von Jellyfin für Kodi werden entfernt …"
  - 32284 `MOVE_DONE` "{count} entries of Jellyfin for Kodi removed." / "{count} Einträge von Jellyfin für Kodi entfernt."
  - 32285 `MOVE_ADVICE` "{count} entries removed. Jellyfin for Kodi is still enabled: disable or uninstall it now, or it writes its titles again." / "{count} Einträge entfernt. Jellyfin für Kodi ist noch aktiv: jetzt deaktivieren oder deinstallieren, sonst schreibt es seine Titel wieder."
  - 32286 `MOVE_NOTHING` "Nothing of Jellyfin for Kodi left to remove." / "Von Jellyfin für Kodi ist nichts mehr zu entfernen."
  - 32287 `MOVE_UNREADABLE` "Jellyfin for Kodi's database cannot be read right now. Nothing was removed." / "Die Datenbank von Jellyfin für Kodi ist gerade nicht lesbar. Nichts wurde entfernt."
  `count` = removed + shared.

- [ ] **Step 1: Failing tests:**
  - service loop: `test_ipc_move_sets_due_and_runs` (op answered at once; run in `_run_due` behind the playback gate and the busy check, as `_rebuild_due`); `test_due_move_resumes_at_start`; `test_stopped_move_stays_due` (runs again next cycle); `test_busy_move_waits_for_the_pause`; `test_advice_dialog_when_still_enabled` (`ui.ok` with `MOVE_ADVICE`) and `test_notice_when_disabled` (`notify` with `MOVE_DONE`); `test_unreadable_notice`; `test_sync_off_refuses_move` (`{"ok": False, "error": "sync off"}`). `go_on` is the rebuild's `removal_goes_on`.
  - router: `test_root_lists_move_while_pending`, `test_root_hides_move_when_done`; `test_move_action_confirms_then_tells_service` (`yesno` False → no IPC); `test_move_action_nothing_left` (`MOVE_NOTHING`); `test_root_offers_once` (connection exists, `should_offer` True → `yesno(MOVE_OFFER)`, `mark_offered` either way, yes → IPC); service down → `SERVICE_DOWN` (existing string).
  - connection service: `test_setup_prefills_jellyfin_kodi_server_and_user`; `test_setup_offer_replaces_jellyfin_hint` (PKC hint still shown); `test_no_token_taken` (no read of `data.json`: the source has no such method; assert the stored connection's token is the one from sign-in).
  - `test_strings` covers the new ids in both languages.
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement. Composition builds `JellyfinKodiSource(translate("special://database/"), translate("special://profile/addon_data/plugin.video.jellyfin/"), ui.has_addon)` and the `MoveService` for the service; the plugin side builds its own `MoveService` with a read-only use (`pending`, `should_offer`, `mark_offered`) over `SqliteMappingStore(timeout=2)`. Setup offer: after `_save_choices`, `ConnectionService` gets an injected `offer_move: Callable[[], None]` (default no-op) that the router supplies; the router's root offer runs before listing entries. Keep router/service_loop diffs small: browse is merged into v0.3 later and touches the same files.
- [ ] **Step 4:** PASS + full suite.
- [ ] **Step 5:** `git commit -m "feat(migration): offer and run the jellyfin-kodi removal from the add-on"`

### Task 6: kdev end to end on Kodi 21 and 22

**Files:**
- Create: `tests/kdev/test_e2e_migration.py`, `tests/kdev/migration_helpers.py`

**Interfaces:**
- Consumes: the add-on as built; `tools/kdev_seed.py`; `tests/kdev/kdev_helpers.py` (additions only).

- [ ] **Step 1: Prepare** each worker (`jellybear-1`, then `jellybear22-1`): jellyfin-kodi synced (its episodes, shows and music are in the template; make it sync Movies too, or accept the stale movie mapping as the stale case, and note which in the report), then `kdev_seed.py --instance <w> --add tester:Movies,Shows,Music` (music library name as the music plan's e2e uses), Kodi up, Jellybear's first sync done. Add one local movie and one PKC-style movie row (as `foreign_rows`) before the run.
- [ ] **Step 2: Write the e2e tests** (`-m kdev`, worker from env as the other kdev tests):
  - `test_duplicates_before` — jellyfin-kodi and Jellybear rows of the same titles both present.
  - `test_move_removes_only_jellyfin_kodi` — run via `RunPlugin(plugin://plugin.video.jellybear/?action=move)` confirming the dialog with kdev actions (or IPC op `move_jellyfin_kodi`); wait for the key `done:`; assert no `plugin://plugin.video.jellyfin/` file/path and no jellyfin-kodi song path in either DB; a hash of every other row (Jellybear's, local, PKC, foreign music) equal to before; JSON-RPC `VideoLibrary.GetMovies`/`GetTVShows` show only Jellybear's and the local titles.
  - `test_second_run_is_idempotent` — DB dumps equal, `MOVE_NOTHING` path taken.
  - `test_interrupted_run_resumes` — with a fresh copy of the pre-run DBs: start the run, restart Kodi after the first chunk committed (watch the jellyfin-kodi file count drop), assert key `due` after start and `done` later, end state equal to the uninterrupted run's.
- [ ] **Step 3:** Run on `jellybear-1`, then on `jellybear22-1` (not in parallel): all PASS. Record counts in the report.
- [ ] **Step 4:** `git commit -m "test(migration): run the jellyfin-kodi removal end to end on kodi 21 and 22"`
