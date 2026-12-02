# Jellybear Music Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

> **Updated for v0.2.1** (base 5582ef4; the draft was written against v0.2, 27b633e):
> - New Task 1: the mapping store learns `kodi_db` (explicit `put_item(..., kodi_db=)`, optional `kodi_db` filters, the DB derived from `kodi_type` through `domain/music.kodi_db_of`). jellybear.db stays at schema 3, no migration. The other tasks moved down by one.
> - The Jellyfin port returns domain items (`ServerItem`) and raises `ServerRefused`. Music DTO conversion, `ServerItem.album_id`, the "Album: Song" failure name, art URLs and the audio stream URL now live in the adapter (`adapters/jellyfin/`). Nothing of the wire format reaches `app/`. `playback_service.py` stays unchanged.
> - Music marks go into `jb.shared_row` with `kodi_db = 'music'` (tables `artist`, `genre`, `album`, `single`). Every music statement binds `kodi_db`.
> - v0.2.1 behaviour the music path must follow: StoreBusy, per-page/per-library isolation with retry backoff, the verifypeer suffix with art rewrite on toggle, chunked removal (`domain/model.REMOVE_RANK`), the `connections.known` orphan sweep, `reading()` outside the write lock, and Kodi's clean repair. Music gets `AudioLibrary.OnCleanFinished` and has no `c23` analogue.
> - The music gate writes only for Kodi 21 (MyMusic83) and Kodi 22 (MyMusic84–85), like the video ruling. The empty `AudioLibrary.Scan` gets the Kodi 21 `cleanonupdate` exception if the spike shows the same danger.
> - kdev: only `jellybear-0` (21) and `jellybear22-0` (22). Both mount this worktree's add-on permanently: no lock, no mount swap, no `pool up`, no own pools. Recreated once before the first kdev use, re-seeded before each run, 21 and 22 one after the other. `tools/kdev_seed.py` now also resets the music DB.
> - Integration: no version bump (addon.xml and `__version__` stay 0.2.1), no zip, no requirements-dev change. String ids 32210–32229 are free and stay reserved.

**Goal:** Sync Jellyfin music libraries (artists, albums, songs, play counts) into Kodi's own music database (MyMusic83 on Kodi 21, MyMusic84 or 85 on Kodi 22) and play songs over HTTP with reporting.

**Architecture:**

- The music DB gets its own adapter (`KodiMusicStore`, its own schema gate and locator). It implements the existing `LibraryStore`/`LibraryTxn`/`LibraryReader` port.
- A `RoutedLibraryStore` puts the video and the music store behind the one `LibraryStore` that `SyncService`, `RebuildService` and `ArtworkService` already use. It holds at most one Kodi transaction open at a time. A routed signal does the same for `KodiSignal`.
- Music items are `MusicItem` (new, `domain/music.py`). The Jellyfin adapter makes them (`adapters/jellyfin/music_dto.py`) and hands them out inside the existing `ServerItem`, so the port does not change shape. `SyncService` keeps its engine. Only its per-type tables learn the music kinds, in the integration task.
- The mapping store keeps one `item_map` for both DBs. A row's `kodi_db` is written explicitly. Where only a `KodiRef` is at hand, `kodi_db_of(kodi_type)` names the DB: one table, in the domain.

**Tech Stack:** Python (3.8 language level), Kodi `xbmc*` (stubbed in tests), `requests`, `sqlite3`, `pytest` with `pytest-xdist` (already in `requirements-dev.txt`). kodi-dev workers `jellybear-0` (Kodi 21) and `jellybear22-0` (Kodi 22), this step's own.

**Spec:** `docs/design.md` (binding): 2 (Musik), 3 (MyMusic83/84, `/Items?includeItemTypes=MusicArtist`), 6.5 (`kodi_db`, attach), 7.1 (Schema-Adapter: Musik 83 / 84–85), 7.2 (rule 3: Musik `artist`, `genre`), 7.4 (Leer-Scan für Musik bestätigen, cleanonupdate exception, Bereinigen), 7.6, 9 Schritt 2, 10 (Koexistenz: Musik-Künstler gleichen Namens), 11, 12 (`queries_music.py`, `objects/kodi/music.py`, `objects/music.py`). Rulings in force: `/dist/jellybear/.superpowers/sdd/2026-11-30-jellybear-v0.2/global-constraints.md`, the v0.2 ledger next to it, and the v0.2.1 ledger `/dist/jellybear/.superpowers/sdd/2026-11-30-jellybear-v0.2.1-fixes/progress.md`. The v0.3 common brief `/dist/jellybear/.superpowers/v0.3/common-brief.md` binds as well.

## Global Constraints

Kept from v0.2 (global-constraints.md) and v0.2.1, restated where a task needs the value:

- Add-on ID `plugin.video.jellybear`. Package `jellybear` under `plugin.video.jellybear/resources/lib/`.
- Kodi 21 = MyVideos131 + MyMusic83. Kodi 22 = MyVideos143–151 + MyMusic84–85: 22.0rc2 is 150/84 in kodi-dev, master is 151/85. The music tables of 83 and 84 are identical; 85 only adds `AUTOINCREMENT` (xbmc `MusicDatabase.cpp`, tags `21.3-Omega`, `22.0rc2-Piers`, `master`).
- v0.2.1 ruling "write only for majors 21 and 22": the music locator takes MyMusic83 on Kodi 21 and the highest of MyMusic84–85 on Kodi 22. Any other major, or a version outside these, is refused (music off, video goes on).
- Jellyfin 12.x only. Music artists come from `/Items?parentId=…&includeItemTypes=MusicArtist&recursive=true`, never `/Artists`.
- HTTP playback only. URLs Kodi opens carry `ApiKey=`. URLs of a connection without certificate check carry Kodi's `|verifypeer=false` (`adapters/jellyfin/kodi_url.for_kodi`). That covers stream URLs and art URLs alike.
- The Jellyfin port (`ports/media_server.MediaServer`) speaks domain types only. It raises `AuthRejected` (401), `ServerRefused` (other error status) or `ConnectionLost`. Raw JSON, URL building and DTO code stay in `adapters/jellyfin/`. No new app->adapter import.
- Python 3.8 language level: `from __future__ import annotations`, `typing.Optional`/`List`; no `match`, no `str.removeprefix`, no `datetime.fromisoformat` for Jellyfin dates.
- Dependencies `script.module.requests`, `script.module.websocket` only.
- Every synced item's play URL is `plugin://plugin.video.jellybear/play/{connection_id}/{item_id}`. For a song: `path.strPath = plugin://plugin.video.jellybear/play/{connection_id}/`, `song.strFileName = {item_id}`.
- Coexistence (design 7.2):
  - Change or delete only rows in Jellybear's mapping, or rows under our prefix.
  - Never reuse a foreign `path` row.
  - Shared lookup rows: reuse by name; delete only if `created_by_us` and unlinked. Never rename or overwrite a foreign one, including its art and biography. In the music DB that is `artist` and `genre`.
  - IDs via `INSERT` without an ID plus `cursor.lastrowid`. No `max(id)+1`, no `INSERT OR REPLACE` on shared tables. Explicit column lists in every `INSERT`.
  - `BEGIN IMMEDIATE`, one transaction per page or batch, each item in a `SAVEPOINT`.
  - No `DELETE` without own IDs, no `VACUUM`, no journal switch, no texture-DB wipe, no `UpdateLibrary`/`AudioLibrary.Scan` of a real path, never `AudioLibrary.Clean`.
- jellybear.db stays at **schema 3** (`item_map.kodi_db` and `shared_row.kodi_db` exist already). No migration in this plan. If a task needs one, stop and report BLOCKED: the sibling plans run in parallel, and a second migration 4 would collide.
- Every SQL statement of the music store on `jb.item_map` or `jb.shared_row` binds `kodi_db` as a parameter (`'music'`), never relying on a column default. Video statements keep their `'video'` literal.
- R9: Kodi rows first; mapping writes after the Kodi commit, never while a Kodi transaction is open. R12: all store and mapping work on the service worker thread.
- StoreBusy (`ports/library_store.StoreBusy`): a Kodi DB lock that outlasts the retry policy, or an abort while waiting, raises StoreBusy. It is never an item failure: `item()` passes it through, and the service pauses store work (`Service._store_busy`).
- One item's error never stops a sync. A refused page goes item by item (`SyncService._listed_page`), and a refused library fails alone in a catch-up. A failed item waits for its retry by `FailedItem.retry_due` (backoff 0/15 min/1 h/6 h). Usability over options: no new setting. No image-quality settings.
- Every user-facing string goes through `strings.po` (en_gb, de_de). This plan's ids are 32210–32229 (free at 5582ef4; the last id used is 32202; music videos claims 32230–32239, browse 32240–32279). None is planned; one that turns out to be needed is added only in the integration task.
- Commits: Conventional Commits, all lowercase, imperative, subject only unless the why is not obvious. No attribution trailers.
- Tests: `.venv/bin/pytest -n auto -q` runs without Kodi; `-m kdev` runs against kodi-dev.

### Parallel work

- Worktree `/dist/jellybear-music`, branch `v0.3-music`, from v0.2.1 (5582ef4). Own venv: `python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt`.
- kdev (common brief, team-lead ruling in the step ledger):
  - Only the workers `jellybear-0` (Kodi 21) and `jellybear22-0` (Kodi 22). No own pools, no `pool up`, no lock. Never `pool-0..7`, never the sibling workers (`-1`, `-2`) or other instances.
  - Both workers mount `/dist/jellybear-music/plugin.video.jellybear` permanently (their `compose.yaml`). No mount swap. A code change reaches Kodi with `./kdev -i <worker> restart` or with the seed cycle below.
  - Recreate both once before this plan's first kdev use (Task 2): `docker rm -f kodi-dev-<worker>-kodi-1`, then `cd /workspaces/kodi-dev && ./kdev -i <worker> up`. Later runs do not repeat it.
  - Run the two workers one after the other, never both at once: Kodi 22 misses its 10 s waits under load.
  - Re-seed before each run. `tools/kdev_seed.py` needs Kodi stopped and Jellyfin running, and replaces `jellybear.db`, `secrets.json` and (from Task 2) the music DB. The seed cycle is: `docker rm -f kodi-dev-<worker>-kodi-1`, `.venv/bin/python tools/kdev_seed.py --instance <worker> --add …`, `cd /workspaces/kodi-dev && ./kdev -i <worker> up`. Keep runs short.
  - The pool templates (`instances/jellybear/data/kodi-template` and `instances/jellybear22/data/kodi-template`) both hold MyMusic83 (in WAL mode, with `-wal`/`-shm`) with Jellyfin-for-Kodi rows of the same Music library: 5 artists incl. `[Missing Tag]`, 7 albums, 30 songs under `http://jellyfin:8096/Audio/…`. Kodi 22 migrates that to MyMusic84 on start (`jellybear22-0` has both files).
  - `seed.json` names the library `Music`.
- Sibling plans (music videos, browse) run at the same time. Before the integration task, touch only the files a task lists. Shared files change in Task 9 only: `app/sync_service.py`, `app/service_loop.py`, `app/rebuild_service.py`, `app/artwork_service.py`, `composition.py`, `strings.py`, `strings.po`, `resources/settings.xml`, `addon.xml`, `jellybear/__init__.py`, `domain/model.py` `REMOVE_RANK`. Exception: Task 1 changes the one `put_item` call in `sync_service._write` (one line; the signature change needs it).
- Test helpers: new ones go into new modules (`tests/music_fakes.py`, `tests/adapters/kodi_music_helpers.py`, `tests/adapters/foreign_music_rows.py`, `tests/kdev/music_helpers.py`). Existing `tests/fakes.py`, `tests/adapters/shared_marks.py` and `tests/kdev/kdev_helpers.py` only get additions, never reshaped. Exception: Task 1 adds `kodi_db="video"` to the existing `put_item` calls in tests (mechanical).
- `ItemKind` additions go after `BOXSET = "BoxSet"`; the music-video plan adds `MUSIC_VIDEO` after `MOVIE` and fields to `MediaItem`. `ServerItem` gets one field at its end (Task 3). These merge without a conflict.
- `tools/kdev_seed.py`: this plan changes `fresh_video_db` only (music DB too, Task 2). The browse plan changes the `--add` parsing. Different functions.
- v0.2.1 architecture ruling (controller): no refactor of the library-type tables in `sync_service.py` or the due flags of `Service`. Sibling branches edit the same lines. Music entries go into the existing tables in Task 9 only.

### Check before DONE (every task, reviewer and implementer)

Each class below cost v0.2 or v0.2.1 a fix round. A task is not DONE until its tests answer each line that applies to its code, or its report says why the line does not apply.

1. **Leaving or re-added connections.** A connection marked leaving, removed, or re-added under the same id while music work runs:
   - no music row is written for it after its removal started;
   - its music rows go with its video rows (`own_rows`, `own_connection_ids` of the routed store, chunked);
   - the orphan sweep takes only ids in `meta connections.known` (`RebuildService._orphans`), for music rows as for video rows.
2. **Sync interrupts and resume.** A music first sync stopped by Kodi's quit, by IPC work or by playback resumes from the last finished page of its phase (`sync_progress` kinds `artist`, `album`, `song`). It never skips a page, and never writes one twice in a way that duplicates rows. A rebuild stopped between chunks resumes (`rebuild.due`).
3. **Kept and queued play-state reports.** A song's stop report that the server did not take is kept and sent later (`flush_kept`), like a video's. The song's play count in Kodi then follows the server.
4. **Writes outside the write lock, and StoreBusy.**
   - Every music-DB write happens inside `KodiMusicStore.transaction()` (`BEGIN IMMEDIATE`). Reads outside it go through `reading()` and are checked again in the write transaction.
   - No mapping write while a Kodi transaction (video or music) is open.
   - The routed store never holds two Kodi transactions at once; both lock the attached `jellybear.db`.
   - A locked music DB raises StoreBusy, never an ItemError.
5. **One item's, page's or library's server error stopping a run.** Each of these fails that item only (`fail()` with name and library), and the page goes on:
   - a malformed music raw;
   - a song whose album failed;
   - a SQL error on one row.

   A refused page goes item by item, and a refused library fails alone. No new page-level abort.
6. **Rows Jellybear does not own.** Foreign artists, genres, albums, songs and paths keep every byte: a local music source, Jellyfin for Kodi (the kdev template has its rows), PlexKodiConnect. This includes Kodi's own delete triggers (`tgrDeleteAlbum` removes all songs of an album) and the unique MusicBrainz indexes (`idxArtist1`, `idxAlbum_2`, `idxSong7`).
7. **Kodi 21 versus 22.** Every writer and gate test runs on MyMusic83 and MyMusic84. The locator picks 83 on Kodi 21 and the highest of 84–85 on Kodi 22, and nothing on another major. Every JSON-RPC call is confirmed in kdev on both.

## Review Focus

1. **A song with no album in Jellyfin** (`AlbumId` missing), or whose album failed to write. Expect: the song goes in with an album of its own ("single", as jellyfin-kodi does) and plays. Removing the song removes that single album. Test: Task 5, `test_song_without_album_gets_a_single`; Task 6, `test_removing_a_single_song_removes_its_album`.
2. **A local or Jellyfin-for-Kodi artist of the same name, possibly with the same MusicBrainz id.** Expect: our albums link to that row. Its biography and art stay. Our artist item maps to it without writing. A MusicBrainz id another row holds is left out of our row instead of failing the item. Test: Task 5, `test_foreign_artist_is_linked_not_written`, `test_taken_musicbrainz_id_is_left_out`.
3. **Kodi's own scan puts a local song into one of our albums** (same name and artist), then the album is removed. Expect: our songs go, the local song and the album stay. Test: Task 6, `test_album_with_a_foreign_song_is_kept`.
4. **The music DB is missing or has an unknown schema while the video DB is fine.** Expect: movies and shows sync, music libraries are left alone, the music DB is byte-equal, one notice. Test: Task 4, `test_unknown_music_schema_is_refused`; Task 9, `test_music_off_keeps_video_sync`.
5. **One live flush removes a movie and a song.** Expect: both rows go (two transactions, one after the other), both mappings are dropped, and both the video and the audio refresh signal are sent. Test: Task 7, `test_mixed_removal_switches_store`; Task 9, `test_mixed_flush_removes_movie_and_song`.
6. **A mapping row's DB.** Expect: a song mapping is `kodi_db = 'music'`. `ref_for_kodi("album", 5)` never returns a video row, and video song id 7 never answers a music lookup. Test: Task 1, `test_kodi_db_is_written_and_filtered`.

---

## File Structure

```
plugin.video.jellybear/resources/lib/jellybear/
  domain/music.py                     new: kodi_db_of, KODI_DBS, MUSIC_KODI_TYPES (Task 1); MusicItem, MUSIC_KINDS (Task 3)
  domain/model.py                     + ItemKind MUSIC_ARTIST, MUSIC_ALBUM, AUDIO (after BOXSET); ServerItem.album_id (Task 3);
                                      REMOVE_RANK music entries (Task 9)
  ports/mapping_store.py              put_item kodi_db, kodi_db filters, ref_for_kodi derives (Task 1)
  ports/library_store.py              upsert takes MediaItem or MusicItem (Task 3, annotation only)
  adapters/mapping/store.py           (Task 1)
  adapters/jellyfin/music_dto.py      new: raw -> MusicItem / ServerItem
  adapters/jellyfin/dto.py            to_server_item hands music raws to music_dto
  adapters/jellyfin/artwork.py        + ArtUrls.music(raw)
  adapters/jellyfin/play_urls.py      audio stream URL
  adapters/kodi_db/locate.py          + music_db_path
  adapters/kodi_db/schema_music.py    new: KODI21_MUSIC, KODI22_MUSIC, REQUIRED_MUSIC, MusicSchemaProfile, open_music_checked
  adapters/kodi_db/sql_music.py       new: SQL strings only
  adapters/kodi_db/music_writer.py    new: KodiMusicStore, _MusicTxn, _MusicReader
  adapters/kodi_db/shared_rows.py     SharedRows(cursor, tables=..., marks=...)
  adapters/kodi_db/video_writer.py    _RetryingCursor names its DB in StoreBusy (keyword, default video)
  adapters/kodi_db/routed_store.py    new: RoutedLibraryStore
  adapters/kodi/music_signal.py       new: KodiMusicSignal, RoutedSignal
  adapters/kodi/signal.py             cleans_on_update(path, section)
  adapters/kodi/monitor.py            + AudioLibrary.OnCleanFinished
  app/sync_service.py                 (Task 1) one put_item line; (Task 9) music tables, parents, types
  app/service_loop.py                 (Task 9) synced_types, music notice, music clean repair
  app/artwork_service.py              (Task 9) one page rewritten DB by DB
  composition.py                      (Task 9) music store, routed store and signal
  addon.xml                           (Task 9) provides video audio, description; version stays 0.2.1
tools/record_music.py, tools/make_kodi_fixture.py (--music), tools/kdev_seed.py (music DB reset)
tests/fixtures/jellyfin/music_*.json, playback_info_audio.json
tests/fixtures/kodi_db/MyMusic83.db, MyMusic84.db
tests/music_fakes.py, tests/adapters/kodi_music_helpers.py, tests/adapters/foreign_music_rows.py
tests/adapters/test_mapping_store.py (Task 1 additions), test_music_fixtures.py, test_music_dto.py,
  test_schema_music.py, test_music_writer.py, test_music_writer_remove.py, test_music_coexistence.py,
  test_routed_store.py, test_music_signal.py, test_play_source.py (additions)
tests/unit/test_playback_audio.py, test_music_sync.py, test_kdev_seed.py (additions)
tests/kdev/music_helpers.py, tests/kdev/test_e2e_music.py
```

## Shared Types

`jellybear/domain/music.py` (Task 1 part):

```python
KODI_DBS = ("video", "music")
MUSIC_KODI_TYPES = frozenset(("artist", "album", "song"))

def kodi_db_of(kodi_type: str) -> str:
    """The Kodi database a row of ``kodi_type`` lives in: "music" for artist, album and
    song, "video" for every other type (movie, tvshow, season, episode, set, musicvideo)."""
```

`jellybear/domain/music.py` (Task 3 part):

```python
MUSIC_KINDS = frozenset((ItemKind.MUSIC_ARTIST, ItemKind.MUSIC_ALBUM, ItemKind.AUDIO))

@dataclass(frozen=True)
class MusicItem:
    ref: ItemRef
    kind: ItemKind                 # one of MUSIC_KINDS
    library_id: str
    etag: str
    title: str
    sort_title: str
    plot: str                      # artist biography, album review, song comment
    year: Optional[int]
    release_date: Optional[str]    # "YYYY-MM-DD", else "YYYY", else None
    runtime_seconds: int
    rating: Optional[float]
    genres: Tuple[str, ...]
    artists: Tuple[str, ...]       # song: its artists; album: its album artists; artist: (title,)
    album_artists: Tuple[str, ...] # song: its album's artists; else ()
    album_id: Optional[str]        # song: Jellyfin AlbumId
    album_title: str               # song: album name; else ""
    track: Optional[int]
    disc: Optional[int]
    musicbrainz: Dict[str, str]    # keys "artist", "album", "releasegroup", "track"
    artwork: Dict[str, str]        # Kodi art type -> URL, ready for Kodi (verifypeer suffix included)
    user_data: UserData
    date_added: str                # Kodi date text
    bitrate: int                   # bit/s
    sample_rate: int
    channels: int
```

`ServerItem` (domain/model.py) gets `album_id: Optional[str] = None` as its last field (after `error`). `parent_ids` then also yields `album_id`, so `_write_with_parents` and `_Plan.missing_parents` fetch a new song's album unchanged. `ServerItem.item` is annotated `Optional[Union[MediaItem, MusicItem]]` (MusicItem under `TYPE_CHECKING`, no import cycle).

`SyncService` reads `ref`, `kind`, `library_id`, `etag`, `title`, `user_data`, `runtime_seconds` from every written item and uses `dataclasses.replace` on it. A `MusicItem` has all of them, so the engine handles it without a type check.

KodiRefs: artist `KodiRef("artist", idArtist, None, None)`, album `KodiRef("album", idAlbum, None, None)`, song `KodiRef("song", idSong, None, idPath)`. KodiRef stays without `kodi_db`; `kodi_db_of(kref.kodi_type)` names it.

## Rulings that bind tasks

- M1: ownership marks in `jb.shared_row` under `kodi_db = 'music'`:
  - `kodi_table` `artist` and `genre`: SharedRows, by name.
  - `kodi_table` `album` and `single`: album rows we made, `name = "{connection_id}/{strAlbum}"`.

  A mark counts only while the album row still carries that title (Kodi reuses freed ids before 85). Schema 3's `kodi_db` key keeps music marks apart from the video `genre`, so the draft's `music.` table prefix is gone.
- M2: an artist row is held while any link points at it, or any `jb.item_map` row with `kodi_db = 'music'`, `kodi_type = 'artist'` and that `kodi_id`. Releasing deletes the row only when it is ours (M1) and neither holds it.
- M3: a song without `AlbumId` gets a single album: ours, `strReleaseType = 'single'`, title = song title, marked `single`. It is not in `item_map`; it goes with its last song.
- M4: a MusicBrainz id is written only when no other row holds it under the unique index. Otherwise the column stays NULL and the log says so once per item.
- M5: Kodi→server play state for music does not exist in this plan (design 7.6: der Server entscheidet). Kodi's own `iTimesPlayed` bump at a song's end is overwritten by the server's count after the stop report.
- M6: the routed store opens a Kodi transaction lazily on the first call that needs one. A call for the other DB commits the open one first. Each commit of a DB that saw a write is recorded for `take_written()`.
- M7 (v0.2.1): the DB of a mapping row is `kodi_db_of(kodi_type)`. `put_item` takes it explicitly and refuses a mismatch (`ValueError`, a caller bug).
- M8 (v0.2.1): music removal order is `REMOVE_RANK` `song` 5, `album` 6, `artist` 7, after every video type. A chunk that holds both kinds then switches the routed store once, video first. `removal_rank` keeps its default 3 for unknown types.
- M9 (v0.2.1): Kodi's music clean has no `c23` analogue. Whether it deletes our `plugin://` songs is confirmed in Task 2. Either way, `AudioLibrary.OnCleanFinished` sets the same drift flag as `VideoLibrary.OnCleanFinished`, and `repair_drift` (store-agnostic through the routed reader) writes lost songs back.

---

### Task 1: The mapping store learns kodi_db

**Files:**
- Create: `jellybear/domain/music.py` (the Task 1 part of Shared Types only)
- Modify: `jellybear/ports/mapping_store.py`, `jellybear/adapters/mapping/store.py`, `jellybear/app/sync_service.py` (the `put_item` call in `_write`, one line), the existing `put_item` calls in tests (add `kodi_db="video"`)
- Test: `tests/adapters/test_mapping_store.py`

**Interfaces:**
- Consumes: schema 3 (`item_map.kodi_db`, index `item_map_kodi(kodi_db, kodi_type, kodi_id)`).
- Produces (port and `SqliteMappingStore`):
  - `put_item(ref, library_id, kref, etag, user_data, *, kodi_db: str, runtime_seconds: float = 0.0) -> None`.
    - `kodi_db` is required, keyword-only, and written to `item_map.kodi_db` on insert and on conflict.
    - `ValueError` when `kodi_db` is not in `KODI_DBS` or differs from `kodi_db_of(kref.kodi_type)`.
    - `sync_service._write` passes `kodi_db=kodi_db_of(kref.kodi_type)`, so the integration task need not touch it again.
  - Optional filter `kodi_db: Optional[str] = None`, keyword-only, on the five readers below. `None` reads every DB (today's behaviour, used by rebuild, drift repair, artwork and the sync engine); a value reads only rows of that DB:
    - `get_item(ref, *, kodi_db=None) -> Optional[Tuple[KodiRef, str]]` (a row of another DB is `None`);
    - `items_of(connection_id, library_id=None, *, kodi_db=None)`;
    - `items_after(cursor, limit, *, kodi_db=None)`;
    - `libraries_of(connection_id, item_ids, *, kodi_db=None)`;
    - `drop_item(ref, *, kodi_db=None)` (deletes nothing for a row of another DB).
  - `ref_for_kodi(kodi_type, kodi_id, *, kodi_db: Optional[str] = None)`: `None` now means `kodi_db_of(kodi_type)`. It is no longer a fixed "video". Callers that pass a `KodiRef`'s type (`sync_service._remove` extras, `rebuild_service._remove_mapped`) then find music rows without a change. Video results stay the same.
- No migration. `SCHEMA_VERSION` stays 3.

- [ ] **Step 1: Write the failing tests** (public store API only, no `store._db`; the existing `test_kodi_lookups_are_per_kodi_db` is rewritten with `put_item(..., kodi_db="music")`).

```python
def test_kodi_db_is_written_and_filtered(store): ...        # movie (video) and song (music) mapped; items_of(kodi_db="music") == {song}; get_item(song, kodi_db="video") is None
def test_put_item_refuses_a_db_that_does_not_fit(store): ... # KodiRef("song",…) with kodi_db="video" -> ValueError; unknown "pictures" -> ValueError
def test_ref_for_kodi_derives_the_db(store): ...           # video movie 7 and music song 7: ref_for_kodi("song", 7) -> the song; ("movie", 7) -> the movie
def test_items_after_and_libraries_of_filter(store): ...
def test_drop_item_of_another_db_keeps_the_row(store): ...
def test_kodi_db_survives_an_update(store): ...             # put_item twice (new etag) keeps kodi_db music
def test_schema_stays_3(tmp_path): ...
```
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.** Add `kodi_db="video"` to the existing test calls (mechanical, `grep -rn "put_item(" tests`). `GuardedMapping` passes `*a, **kw` and needs no change.
- [ ] **Step 4: Run the full suite; expect PASS:** `.venv/bin/pytest -n auto -q`.
- [ ] **Step 5: Commit:** `git commit -m "feat(mapping): name the kodi database of every mapped row"`

### Task 2: kdev spike, recorded music answers and MyMusic fixtures

**Files:**
- Create: `tools/record_music.py`, `tests/fixtures/jellyfin/music_artists.json`, `music_albums.json`, `music_songs.json`, `playback_info_audio.json`, `tests/fixtures/kodi_db/MyMusic83.db`, `MyMusic84.db`
- Modify: `tools/make_kodi_fixture.py` (`--music`), `tools/kdev_seed.py` (`fresh_video_db` also copies the template's `MyMusic*.db`, and drops a newer one Kodi 22 made from it, as it does for MyVideos)
- Test: `tests/adapters/test_music_fixtures.py`, `tests/unit/test_kdev_seed.py` (additions)

**Interfaces:**
- Produces:
  - `tools/record_music.py --base URL --out DIR`: records from a worker's Jellyfin as `tester` (Music library of kdev: 4 artists, 7 albums, 30 tracks). It imports the scrubbing helpers of `tools/record_jellyfin.py` and does not change that file. Captures:
    - `/Items?parentId=<Music>&includeItemTypes=MusicArtist&recursive=true` with `api.SYNC_FIELDS`;
    - the same for `MusicAlbum` and `Audio`;
    - `POST /Items/{id}/PlaybackInfo` of one track, with `device_profile.build(None)`.
  - `make_kodi_fixture.py --music SRC OUT`: the schema, plus the rows of `version`, `role` and `versiontagscan` and the `artist` row `idArtist = 1` (`[Missing Tag]`).
  - MyMusic83.db from the pool template `instances/jellybear/data/kodi-template/userdata/Database/MyMusic83.db`. MyMusic84.db from `instances/jellybear22-0/data/kodi/userdata/Database/MyMusic84.db` (Kodi 22.0rc2's migration), read while that worker's Kodi is stopped. Both are read through `sqlite3` backup from a `mode=ro` connection, as `fresh_video_db` does (the template is in WAL mode; a plain file copy loses rows), never opened for writing.
  - `kdev_seed.fresh_video_db` resets the music DB as well. A re-seed then leaves no music row of an earlier run.

- [ ] **Step 1: Confirm on both workers by hand and write each answer into the task report.** First `jellybear-0`, then `jellybear22-0`, never both at once. This is the one recreate of each worker (Parallel work), with a fresh seed:

```bash
W=jellybear-0   # then W=jellybear22-0
docker rm -f kodi-dev-$W-kodi-1
.venv/bin/python tools/kdev_seed.py --instance $W --add tester:Movies
(cd /workspaces/kodi-dev && ./kdev -i $W up)
# the checks below with (cd /workspaces/kodi-dev && ./kdev -i $W rpc|jf|log|restart …)
```
  Checks:
  1. The MusicArtist listing above, with `isMissing=false` as `JellyfinApi` sends it, returns the 4 artists, each with the `Id`, `Name`, `Overview` and `ProviderIds` fields present. If it returns none, stop: BLOCKED (design 3 names this route).
  2. `AudioLibrary.Scan {"directory": "special://profile/addon_data/plugin.video.jellybear/no-such-dir/", "showdialogs": false}` makes Kodi send `AudioLibrary.OnScanFinished` and scans no source. Check: `Library.IsScanningMusic` goes back to false within 5 s, and the music DB's `song` count is unchanged. If Kodi scans a source or never finishes, stop: BLOCKED with what it did.
  3. The Kodi 21 clean danger (v0.2.1 ruling for video), for music:
     - Put `<advancedsettings><musiclibrary><cleanonupdate>true</cleanonupdate></musiclibrary></advancedsettings>` into the worker's `userdata/advancedsettings.xml` and restart Kodi (`./kdev -i $W restart`).
     - Repeat check 2.
     - Record whether Kodi then runs a music clean (log `CMusicDatabase::Cleanup` / `AudioLibrary.OnCleanFinished`, and whether the 30 Jellyfin-for-Kodi songs survive). Do this on 21 and 22.
     - Remove the file afterwards.

     Task 7 follows the answer.
  4. Kodi's music clean on a `plugin://` song:
     - Insert one song by hand with sqlite while Kodi is stopped: a path row `plugin://plugin.video.jellybear/play/<cid>/`, an album, and a song with `strFileName = <an Audio id>`.
     - Start Kodi and run `AudioLibrary.Clean {"showdialogs": false}`. A test may do that; Jellybear never does.
     - Record whether the song survives and whether `AudioLibrary.OnCleanFinished` arrives (M9).
  5. With that song: `Player.Open {"item": {"songid": N}}` plays it through our plugin (it resolves through the v0.2.1 `/Videos/…/stream` URL; record whether that plays audio). Record whether Kodi calls the plugin with `<provides>video</provides>` only, and whether `Player.OnAVStart` / `onAVStarted` fires for audio.
  6. `AudioLibrary.SetSongDetails {"songid": N, "playcount": 2, "lastplayed": "2026-11-30 10:00:00"}` on an existing song changes `iTimesPlayed` and `lastplayed`.
  7. The Audio listing with `api.SYNC_FIELDS` and `isMissing=false` returns all 30 songs, and each Audio raw has `AlbumId`, `Album`, `AlbumArtists`, `ArtistItems`, `IndexNumber`, `ParentIndexNumber`, `RunTimeTicks`, `MediaSources[0].Container` and `Bitrate`.
  8. The worker's music DB version: `jellybear-0` 83, `jellybear22-0` 84. A different number goes into the report, and Task 4's bounds follow it.

  At the end of each worker's block, with Kodi stopped (`docker rm -f`): restore the worker's MyMusic from the template by hand (the seed's music reset does not exist yet; on `jellybear22-0` delete `MyMusic84.db*` so Kodi migrates the template again), re-seed the default (`kdev_seed.py --instance $W`), then `./kdev -i $W up`.
- [ ] **Step 2: Record and build the fixtures,** then write the tests:

```python
def test_recorded_music_has_four_artists_seven_albums_thirty_songs(): ...
def test_every_song_names_its_album_and_artists(): ...         # AlbumId, ArtistItems non-empty
def test_mymusic_fixtures_are_83_and_84_and_empty(): ...       # version row; song, album empty; artist only id 1
# test_kdev_seed.py
def test_fresh_db_resets_the_music_db_too(tmp_path): ...       # template MyMusic83 copied over a worker's MyMusic83 with extra rows; a MyMusic84 not in the template is removed
```
- [ ] **Step 3: Run; expect PASS:** `.venv/bin/pytest -n auto -q tests/adapters/test_music_fixtures.py tests/unit/test_kdev_seed.py`.
- [ ] **Step 4: Commit:** `git commit -m "test(music): record jellyfin music answers and add mymusic fixtures"`

### Task 3: Music items from Jellyfin

**Files:**
- Create: `jellybear/adapters/jellyfin/music_dto.py`
- Modify: `jellybear/domain/music.py` (Task 3 part), `jellybear/domain/model.py` (`ItemKind` after `BOXSET`; `ServerItem.album_id`, its `parent_ids`, the `item` annotation), `jellybear/ports/library_store.py` (`upsert` annotation `Union[MediaItem, MusicItem]`), `jellybear/adapters/jellyfin/dto.py`, `jellybear/adapters/jellyfin/artwork.py`
- Test: `tests/adapters/test_music_dto.py`, `tests/adapters/test_artwork.py`, `tests/adapters/test_dto.py` (additions)

**Interfaces:**
- Consumes: Task 2 fixtures; `dto.to_user_data`, `dates`, `ArtUrls` (its `_url` adds the verifypeer suffix).
- Produces:
  - `ItemKind.MUSIC_ARTIST = "MusicArtist"`, `ItemKind.MUSIC_ALBUM = "MusicAlbum"`, `ItemKind.AUDIO = "Audio"`.
  - `MusicItem`, `MUSIC_KINDS` (Shared Types); `ServerItem.album_id`.
  - `music_dto.MUSIC_TYPES = ("MusicArtist", "MusicAlbum", "Audio")`.
  - `music_dto.to_music_item(raw: dict, connection_id: str, library_id: str, art: ArtUrls) -> MusicItem`. It raises `ItemError` for a raw without `Id` or of another type. Mapping:
    - artists: `ArtistItems[].Name`, else `Artists`;
    - album artists: `AlbumArtists[].Name`, else `AlbumArtist`;
    - an album's `artists` are its album artists;
    - `track = IndexNumber`, `disc = ParentIndexNumber`;
    - `musicbrainz` from `ProviderIds`: `MusicBrainzArtist` -> "artist", `MusicBrainzAlbum` -> "album", `MusicBrainzReleaseGroup` -> "releasegroup", `MusicBrainzTrack` -> "track";
    - bitrate from `MediaSources[0].Bitrate`; sample rate and channels from its first audio stream.
  - `music_dto.to_server_item(raw, connection_id, library_id, art) -> ServerItem`: nothing of one item raises, like `dto.to_server_item`.
    - `name`: `"{Album}: {Name}"` for a song with an album, else the name.
    - `album_id`: a song's `AlbumId`, else `None`.
    - `item`: the `MusicItem`, or `None` with `error`.
  - `dto.to_server_item` hands a raw whose `Type` is in `MUSIC_TYPES` to `music_dto.to_server_item`. `dto.to_media_item` refuses music kinds with `ItemError`. So `JellyfinApi.items`, `page_ids`, `count` and `id_etags` serve music unchanged. Their `isMissing=false` filter does not touch audio.
  - `ArtUrls.music(raw: dict) -> Dict[str, str]`: Primary -> `thumb`, Backdrop 0 -> `fanart`, Logo -> `clearlogo`, Banner -> `banner`. A song gets `{}` (Kodi shows the album's). Widths follow `KIND_OF_ART`, and every URL goes through `for_kodi` (verifypeer).

- [ ] **Step 1: Write the failing tests.**

```python
def test_song_from_recorded_raw(): ...        # "Afterglow Avenue" track 1: kind AUDIO, album_id set, artists ("Neon Drift",), track 1, disc 1, runtime 40
def test_album_artists_are_the_album_artists(): ...
def test_artist_biography_and_art(): ...      # plot from Overview, artwork thumb/fanart with tag and maxWidth
def test_musicbrainz_ids_by_key(): ...
def test_song_without_album_id(): ...         # album_id None, album_title ""
def test_raw_without_id_is_an_item_error(): ...
def test_song_has_no_art_of_its_own(): ...
def test_song_server_item_names_its_album(): ...       # ServerItem.name "Album: Song", album_id, parent_ids == (album_id,)
def test_broken_music_raw_is_a_failed_server_item(): ...   # e.g. ArtistItems not a list -> item None, error set, id and name kept
def test_music_art_carries_verifypeer_without_check(): ... # ArtUrls(verify_tls=False).music(raw) urls end "|verifypeer=false"
# test_dto.py
def test_video_converter_hands_music_to_music_dto(): ...
def test_media_item_refuses_a_music_kind(): ...
```
- [ ] **Step 2: Run; expect FAIL** (`ImportError: music_dto`).
- [ ] **Step 3: Implement** the enum lines, `ServerItem.album_id`, `domain/music.py`, `music_dto.py`, the `dto` dispatch and `ArtUrls.music`.
- [ ] **Step 4: Run the full suite; expect PASS:** `.venv/bin/pytest -n auto -q`.
- [ ] **Step 5: Commit:** `git commit -m "feat(music): map jellyfin artists, albums and songs to music items"`

### Task 4: Music DB locator and schema gate

**Files:**
- Create: `jellybear/adapters/kodi_db/schema_music.py`
- Modify: `jellybear/adapters/kodi_db/locate.py`
- Test: `tests/adapters/test_schema_music.py`

**Interfaces:**
- Produces:
  - `schema_music.KODI21_MUSIC = 83`, `KODI22_MUSIC = (84, 85)`. They are tested bounds, like `schema.KODI22_VERSIONS`. A later version is refused until a release raises the bound. Change only if Task 2 check 8 found another number.
  - `locate.music_db_path(database_dir: str, major: Optional[int]) -> str`, the same shape as `video_db_path`:
    - Kodi 21 -> `MyMusic83.db` only;
    - Kodi 22 -> the highest `MyMusic<N>.db` with 84 <= N <= 85;
    - any other major (also None) -> `SchemaMismatch(["MyMusic for Kodi …"])`;
    - `FileNotFoundError` with no `MyMusic*.db` at all. `-wal`/`-shm` never match.
  - `REQUIRED_MUSIC: Dict[str, Tuple[str, ...]]`: every table and column `sql_music.py` names (Task 5 adds to it). At least:
    - `version.idVersion`;
    - `path(idPath, strPath, strHash)`;
    - `artist(idArtist, strArtist, strSortName, strMusicBrainzArtistID, strBiography, strGenres, dateAdded)`;
    - `album(idAlbum, strAlbum, strArtistDisp, strArtistSort, strGenres, strReleaseDate, strOrigReleaseDate, bCompilation, strReview, strReleaseType, strMusicBrainzAlbumID, strReleaseGroupMBID, fRating, iVotes, dateAdded)`;
    - `album_artist(idArtist, idAlbum, iOrder, strArtist)`;
    - `song(idSong, idAlbum, idPath, strArtistDisp, strGenres, strTitle, iTrack, iDuration, strReleaseDate, strFileName, strMusicBrainzTrackID, iTimesPlayed, lastplayed, rating, votes, comment, iBitRate, iSampleRate, iChannels, dateAdded)`;
    - `song_artist(idArtist, idSong, idRole, iOrder, strArtist)`;
    - `song_genre(idGenre, idSong, iOrder)`;
    - `genre(idGenre, strGenre)`;
    - `role(idRole, strRole)`;
    - `art(art_id, media_id, media_type, type, url)`.
  - `@dataclass(frozen=True) MusicSchemaProfile(version: int, columns: Dict[str, FrozenSet[str]])`.
  - `open_music_checked(path: str) -> Tuple[sqlite3.Connection, MusicSchemaProfile]`: probe read-only (`mode=ro`), like `schema.open_checked`. Accept version 83 or 84–85 when every required column is there; else `SchemaMismatch(missing)`. The file is never modified.

- [ ] **Step 1: Write the failing tests.**

```python
def test_kodi21_takes_mymusic83_only(tmp_path): ...       # 83 and 84 present, major 21 -> 83
def test_kodi22_takes_the_highest_of_84_and_85(tmp_path): ...   # 84, 85 -> 85; 84, 86 -> 84
def test_other_majors_are_refused(tmp_path): ...          # major 23 or None with 85 present -> SchemaMismatch
def test_no_music_db_is_file_not_found(tmp_path): ...
def test_both_fixtures_pass_the_gate(): ...
def test_version_86_is_refused(tmp_path): ...             # fixture 84 with idVersion set to 86 -> SchemaMismatch
def test_unknown_music_schema_is_refused(tmp_path): ...   # copy without song.comment (ALTER TABLE DROP COLUMN) -> SchemaMismatch(["song.comment"]); file bytes equal before and after
def test_every_written_column_is_required(): ...          # parse INSERT/UPDATE column names of sql_music.py (empty module until Task 5 passes trivially)
```
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(kodi-db): locate and gate the music database"`

### Task 5: Music writer: artists, albums and songs

**Files:**
- Create: `jellybear/adapters/kodi_db/sql_music.py`, `jellybear/adapters/kodi_db/music_writer.py`, `tests/adapters/kodi_music_helpers.py`
- Modify: `jellybear/adapters/kodi_db/shared_rows.py`, `jellybear/adapters/kodi_db/video_writer.py` (`_RetryingCursor` keyword `db: str = "video"` for the StoreBusy text only), `jellybear/adapters/kodi_db/schema_music.py` (`REQUIRED_MUSIC` additions)
- Test: `tests/adapters/test_music_writer.py`

**Interfaces:**
- Consumes:
  - `MusicItem` (Task 3) and `open_music_checked` (Task 4);
  - `RetryPolicy`, `_RetryingCursor`, `_sleep_wait`, `_like_prefix`, `CACHE_KIB` from `video_writer.py` (imported);
  - `kodi_url.for_kodi`, `artwork.KIND_OF_ART`;
  - the existing `sql_video` mark statements (the video marks keep their `'video'` literal).
- Produces:
  - `SharedRows(cursor, tables: Dict[str, _Table] = _TABLES, marks: _Marks = VIDEO_MARKS)`.
    - `_Marks(mark, get, unmark, in_use, args)` holds the four mark statements and the leading parameters they bind.
    - `VIDEO_MARKS` is today's `sql_video` statements with `args = ()`. Video behaviour is byte-equal.
    - `sql_music.MUSIC_MARKS` binds `kodi_db = ?` with `args = ("music",)`.
    - `sql_music.MUSIC_TABLES` holds `artist` (artist/strArtist; links `album_artist.idArtist`, `song_artist.idArtist`) and `genre` (genre/strGenre; link `song_genre.idGenre`).
    - M2's item hold for artists is one more `in_use` query on `jb.item_map` with `kodi_db = ?`, `kodi_type = 'artist'`.
  - `sql_music.MUSIC_DB = "music"`. Every statement on `jb.*` takes it as a bound parameter.
  - `KodiMusicStore(conn, profile: MusicSchemaProfile, jellybear_db: str, retry: RetryPolicy = RetryPolicy(20, 0.5), wait: Callable[[float], bool] = _sleep_wait)`.
    - Like `KodiVideoStore`: `isolation_level = None`, `PRAGMA busy_timeout = 0`, `cache_size = -CACHE_KIB`. It attaches `jellybear.db` as `jb` unless it is attached already.
    - Its cursor is `_RetryingCursor(conn, retry, wait, db="music")`, so a lock raises `StoreBusy("Kodi music DB stays locked: …")`.
    - `transaction() -> ContextManager[_MusicTxn]` (`BEGIN IMMEDIATE`, commit, rollback on any error).
    - `reading() -> ContextManager[_MusicReader]`: autocommit, no write lock; `exists`, `own_rows`, `own_connection_ids`.
  - `_MusicTxn.item(name)` behaves as the video one: a savepoint; ItemError on failure; ConnectionLost and StoreBusy pass through; the shared-name caches are dropped on rollback.
  - `_MusicTxn.upsert(item: MusicItem, existing: Optional[KodiRef], parent: Optional[KodiRef] = None, *, members=()) -> KodiRef`:
    - MUSIC_ARTIST: `id_for("artist", title)`. Only when that row is ours (M1), it writes sort name, biography, genres, MusicBrainz id (M4) and art. Returns `KodiRef("artist", id, None, None)`.
    - MUSIC_ALBUM: our own album row (insert, or update `existing` when it is still ours).
      - `strArtistDisp = " / ".join(artists)` and `strReleaseType = 'album'`.
      - `album_artist` rows by `id_for("artist", name)`, in order.
      - Art, and the mark `album`.
    - AUDIO:
      - album from `parent` (the song's mapped album);
      - with `parent` None and `album_id` None -> a single (M3);
      - with `parent` None but `album_id` set -> `ItemError("album not synced")`;
      - a path row per connection: inserted once, ours by exact `strPath`;
      - `iTrack = (disc or 0) * 65536 + (track or 0)`; `iDuration = runtime_seconds`; `iTimesPlayed = play_count` and `lastplayed` from user data;
      - `song_artist` (`idRole = 1`) and `song_genre` rows. An update rewrites our song's links.
  - The other `LibraryTxn` methods: `set_movie_parents` -> 0, `own_set_members` -> `[]`, `rewrite_actor_art` -> `(0, None)`. Task 6 fills `remove`, `exists`, `own_rows`, `own_connection_ids`, `rewrite_art`, `set_user_data`.

- [ ] **Step 1: Write the failing tests** (each runs on MyMusic83 and MyMusic84 through a `music_db` fixture in `kodi_music_helpers.py`; marks are read through the writer's attached `jb.shared_row` with `kodi_db = 'music'`).

```python
def test_album_and_songs_are_written(music_db): ...      # 1 album, 2 songs; GET via sql: strFileName == item id, path == PLAY_PREFIX + cid + "/"
def test_song_track_holds_the_disc(music_db): ...        # disc 2 track 3 -> iTrack 131075
def test_artists_linked_in_order(music_db): ...          # album_artist and song_artist iOrder 0,1; strArtistDisp "A / B"
def test_update_keeps_ids_and_relinks(music_db): ...
def test_song_without_album_gets_a_single(music_db): ... # strReleaseType 'single', marked (music, single)
def test_song_of_an_unsynced_album_is_an_item_error(music_db): ...
def test_foreign_artist_is_linked_not_written(music_db): ...  # foreign "Neon Drift" with bio "local": album links it; artist item upsert returns its id; bio, art unchanged
def test_taken_musicbrainz_id_is_left_out(music_db): ...      # foreign artist holds MBID X; our "Other" with MBID X -> NULL, no error
def test_play_count_and_last_played_written(music_db): ...
def test_one_bad_song_rolls_back_alone(music_db): ...         # item() savepoint: second song raises, first stays
def test_music_marks_are_apart_from_video_marks(music_db): ... # video mark (video, genre, 5) and music genre id 5: releasing the music one leaves the video mark
def test_locked_music_db_is_store_busy(music_db): ...         # second connection holds BEGIN IMMEDIATE -> StoreBusy, not ItemError; abort wait -> StoreBusy at once
def test_video_shared_rows_unchanged(): ...                   # SharedRows default args: the video statements and args as before
```
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement** the SQL (port the rules of `objects/kodi/queries_music.py` and `objects/kodi/music.py`; no `max(id)`, explicit columns, `kodi_db` bound) and the writer. Add every written column to `REQUIRED_MUSIC`.
- [ ] **Step 4: Run the full suite; expect PASS** (incl. `test_every_written_column_is_required`).
- [ ] **Step 5: Commit:** `git commit -m "feat(kodi-db): write artists, albums and songs into the music database"`

### Task 6: Music writer: removal, play state, own rows, coexistence

**Files:**
- Modify: `jellybear/adapters/kodi_db/music_writer.py`, `jellybear/adapters/kodi_db/sql_music.py`
- Create: `tests/adapters/foreign_music_rows.py`
- Test: `tests/adapters/test_music_writer_remove.py`, `tests/adapters/test_music_coexistence.py`

**Interfaces:**
- Produces (`_MusicTxn`; `_MusicReader` exposes the read-only three):
  - `remove(kref, *, children=()) -> List[KodiRef]`:
    - song:
      - delete it (Kodi's trigger drops its links and art);
      - release its artists and genres (M2);
      - delete its single album when that is ours and empty;
      - drop the connection's path row when no song is left on it.
    - album:
      - when every song on it is ours, delete the album (the trigger takes the songs) and return those songs as extras;
      - when a foreign song is on it, delete only our songs, keep the album, log once, and return our songs;
      - release the album artists.

      The caller maps the extras back with `ref_for_kodi("song", id)`, which derives `music` (Task 1).
    - artist: release only (M2).
    - A row that is not ours, or gone: nothing, `[]` (the rebuild checks `exists` first).
  - `set_user_data(kref, ud)`: song only (`iTimesPlayed`, `lastplayed`). Artist and album: no-op.
  - `exists(kref) -> bool`: our song (path under our prefix), our album (M1 mark valid), artist row present.
  - `own_rows(connection_id) -> List[KodiRef]`: songs on the connection's path row, then albums and singles marked for it. Artists are shared rows and never listed.
  - `own_connection_ids() -> List[str]`: from our path rows (exact prefix `plugin://plugin.video.jellybear/play/`, as `video_writer` reads it) and album marks. Ids that do not match `[0-9a-f]{32}` are ignored. The app filters them by `connections.known` (`RebuildService._orphans`), so no filter is needed here.
  - `rewrite_art(kref, widths, verify_of=None) -> int`: art of our albums and of artists that are ours, with the video writer's `_resize` rules:
    - `maxWidth` by `KIND_OF_ART`;
    - `verify_of(url)` adds or drops `|verifypeer=false`.

    Songs have no art of their own.
- Coexistence fixture (`foreign_music_rows.py`, applied to both fixtures):
  - a local source path with an album "Afterglow Avenue" by "Neon Drift" and 2 songs;
  - the artist "Neon Drift" with biography and art, MusicBrainz id set;
  - a genre "Synthwave";
  - a Jellyfin-for-Kodi style song under `http://…/Audio/…` on its own album (as in the kdev template);
  - a video-DB-style mark `(video, genre, <same id as the foreign music genre>)` in `jb.shared_row`, to prove the music writer never reads video marks.
  - `foreign_hash(conn) -> str` over every foreign row and its links, like `foreign_rows.py`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_removing_a_song_releases_unlinked_artists(music_db): ...
def test_removing_a_single_song_removes_its_album(music_db): ...
def test_album_removal_returns_its_songs(music_db): ...
def test_album_with_a_foreign_song_is_kept(music_db): ...      # foreign song with idAlbum = ours: album and foreign song stay
def test_artist_held_by_an_artist_item_stays(music_db): ...    # M2: album removed, artist mapped as item (kodi_db music) -> row stays
def test_artist_hold_ignores_a_video_mapping(music_db): ...    # item_map row (video, artist?) never holds: only kodi_db 'music' counts
def test_own_rows_lists_only_this_connection(music_db): ...    # two 32-hex cids
def test_reused_album_id_is_not_ours(music_db): ...           # mark name no longer matches strAlbum -> exists False, not in own_rows
def test_set_user_data_on_a_foreign_song_changes_nothing(music_db): ...
def test_art_rewrite_skips_foreign_artists(music_db): ...
def test_art_rewrite_adds_and_drops_verifypeer(music_db): ...  # verify_of False -> "|verifypeer=false" added; True -> dropped
def test_reader_reads_without_the_write_lock(music_db): ...    # another connection holds BEGIN IMMEDIATE: reading().own_rows works
# test_music_coexistence.py, each with foreign_hash before == after:
def test_first_sync_update_remove_keep_foreign_rows(music_db): ...
def test_rebuild_of_a_connection_keeps_foreign_rows(music_db): ...   # remove every own_rows entry in chunks of 2 (song, album, artist order)
def test_unknown_schema_leaves_the_file_byte_equal(tmp_path): ...
```
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(kodi-db): remove music rows of our own and keep foreign ones"`

### Task 7: Routed store, routed signal, music clean

**Files:**
- Create: `jellybear/adapters/kodi_db/routed_store.py`, `jellybear/adapters/kodi/music_signal.py`
- Modify: `jellybear/adapters/kodi/signal.py` (`cleans_on_update(path, section="videolibrary")`), `jellybear/adapters/kodi/monitor.py` (`_METHODS` + `"AudioLibrary.OnCleanFinished"`)
- Test: `tests/adapters/test_routed_store.py`, `tests/adapters/test_music_signal.py`, `tests/adapters/test_kodi_signal.py` (additions)

**Interfaces:**
- Consumes: `KodiVideoStore` (unchanged), `KodiMusicStore`, `KodiJsonRpcSignal` (unchanged but for the `cleans_on_update` section), `MUSIC_KINDS`, `kodi_db_of`, Task 2's answers to checks 2–4.
- Produces:
  - `RoutedLibraryStore(video: LibraryStore, music: Optional[LibraryStore])` implements `LibraryStore`.
    - Routing: an item whose `kind` is in `MUSIC_KINDS`, or a kref with `kodi_db_of(kodi_type) == "music"`, goes to music; everything else goes to video. Transaction behaviour is M6.
    - `item(name)` opens the savepoint lazily on the first routed call inside it, in that call's DB. Its failure handling is the underlying one: ItemError raised, ConnectionLost and StoreBusy passed through.
    - A second DB inside one `item()` raises `ValueError` (a caller bug).
    - On an error leaving `transaction()` (StoreBusy included), only the open transaction rolls back. Commits made earlier in it stay (drift repair covers them, R9).
    - `reading()` yields a routed reader: `exists` by kref; `own_rows` and `own_connection_ids` are video's plus music's. No transaction on either DB.
    - `own_rows(cid)` and `own_connection_ids()` in a transaction are video's plus music's, read in the open DB first.
    - `rewrite_actor_art`, `set_movie_parents` and `own_set_members` go to video.
    - With `music` None:
      - `exists` -> False;
      - `own_rows`/`own_connection_ids` read video only;
      - a music `upsert`/`remove`/`set_user_data`/`rewrite_art` -> `ItemError("music library not available")`.
    - `take_written() -> FrozenSet[str]`: subset of `{"video", "music"}` committed with a write since the last call.
  - `KodiMusicSignal(addon_profile_dir: str, clock: Clock, *, kodi_major: Optional[int] = None, advanced_settings: str = ADVANCED_SETTINGS)`:
    - `apply_user_data(kref, ud, *, total=None)`: for songs, `AudioLibrary.SetSongDetails(songid, playcount=ud.play_count, lastplayed=…)`; nothing for albums and artists.
    - `batch_written()` / `tick()`: the empty `AudioLibrary.Scan` of Task 2, with the pending, grace and 60 s retry rules of `KodiJsonRpcSignal`, busy while `Library.IsScanningMusic`.
    - Kodi 21 clean exception, following Task 2 check 3:
      - if the empty scan runs a music clean with `<musiclibrary><cleanonupdate>` on, the signal skips the scan on that major and does `Container.Refresh` instead, as `KodiJsonRpcSignal._refresh_only` does. The file is read once per start. One log line.
      - If 22 cleans too, the exception covers 22.
      - If neither cleans, no exception, and the report says so.
  - `RoutedSignal(video: KodiJsonRpcSignal, music: Optional[KodiMusicSignal], written: Callable[[], FrozenSet[str]])` implements `KodiSignal`:
    - `apply_user_data` goes by `kodi_db_of(kref.kodi_type)`.
    - `batch_written` signals each DB in `written()`; with an empty set, video only (v0.2 behaviour).
    - `tick` ticks both; `first_content` and `is_echo` go to video.
  - `KodiMonitor` queues `AudioLibrary.OnCleanFinished` (the service acts on it in Task 9, M9).

- [ ] **Step 1: Write the failing tests** (fake stores record calls and open transactions).

```python
def test_one_db_per_transaction_at_a_time(): ...         # video upsert, then song upsert: video committed before music begins
def test_mixed_removal_switches_store(): ...              # movie and song krefs in one transaction -> both removed, two commits
def test_savepoint_goes_to_the_db_of_its_item(): ...
def test_item_spanning_two_dbs_is_a_value_error(): ...
def test_error_rolls_back_only_the_open_transaction(): ...
def test_store_busy_in_music_keeps_the_video_commit(): ... # music BEGIN raises StoreBusy -> passes out; the video work committed before stays
def test_reading_routes_without_a_transaction(): ...
def test_without_music_store(): ...                       # exists False; song upsert ItemError; own_rows video only
def test_take_written_reports_and_resets(): ...
def test_song_play_count_goes_to_audio_library(monkeypatch): ...   # jsonrpc.call("AudioLibrary.SetSongDetails", songid=7, playcount=3, lastplayed=…)
def test_music_scan_waits_while_kodi_scans_music(monkeypatch): ...
def test_music_scan_failure_retries_after_60_s(monkeypatch): ...
def test_kodi21_music_cleanonupdate_refreshes_instead(tmp_path, monkeypatch): ...  # only if Task 2 check 3 found the clean; else a test that the scan is sent
def test_routed_signal_scans_what_was_written(): ...      # {"music"} -> music scan only; {} -> video scan
# test_kodi_signal.py
def test_cleans_on_update_reads_the_music_section(tmp_path): ...
```
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(kodi-db): route library writes and signals to the video or music database"`

### Task 8: Song playback

**Files:**
- Modify: `jellybear/adapters/jellyfin/play_urls.py`; `jellybear/adapters/kodi/player.py` only if Task 2 check 5 showed that audio is dropped
- Create: `tests/music_fakes.py`
- Test: `tests/adapters/test_play_source.py` (additions), `tests/unit/test_playback_audio.py`

**Interfaces:**
- Consumes: Task 2 `playback_info_audio.json`; `PlaybackService`, `PlaybackWorker`, `Reporter` (unchanged); `device_profile.build` (unchanged: it already has `{"Type": "Audio"}` in `DirectPlayProfiles`).
- Produces:
  - `play_urls.play_source(info, item_id, base_url, token, verify_tls)`: a media source whose streams hold no `Video` stream is audio.
    - Its direct URL is `/Audio/{id}/stream?static=true&mediaSourceId=…&playSessionId=…&ApiKey=…`.
    - A transcode keeps the server's `TranscodingUrl` unchanged.
    - No subtitles. The verifypeer suffix follows `verify_tls`, as for video.
    - The URL is built in the adapter only; `app/playback_service.py` does not change.
  - `KodiPlayer` reports start and stop of our audio items as it does for video. `onAVStarted` sets `video=False`, so the gate does not hold sync for a song.
  - `tests/music_fakes.py`: `FakeMusicServer` (a `FakeMediaServer` subclass serving the recorded music `ServerItem`s through `music_dto.to_server_item`), plus `music_item(...)` builders.

- [ ] **Step 1: Write the failing tests.**

```python
def test_audio_source_resolves_to_the_audio_stream(): ...   # url startswith base + "/Audio/<id>/stream?static=true" and has ApiKey
def test_audio_stream_carries_verifypeer_without_check(): ...
def test_audio_transcode_keeps_the_server_url(): ...
def test_profile_allows_direct_audio(): ...                 # guards the existing entry
def test_song_stop_report_and_play_count_follow(): ...      # PlaybackWorker with FakePlayer: start/stop of a mapped song -> report_start/stop; signal.apply_user_data(KodiRef("song",…))
def test_song_stop_kept_while_server_down(): ...            # report_stop raises ConnectionLost -> kept; flush_kept sends it
def test_song_does_not_hold_sync(): ...                     # STARTED with video=False -> gate.may_write_metadata stays True
```
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(playback): play and report songs over http"`

### Task 9: Integration: wire music into sync, service and composition

**Shared files this task touches (and no other task, except Task 1's one line):** `jellybear/app/sync_service.py`, `jellybear/app/service_loop.py`, `jellybear/app/rebuild_service.py` (tests only, see below), `jellybear/app/artwork_service.py`, `jellybear/domain/model.py` (`REMOVE_RANK`), `jellybear/composition.py`, `plugin.video.jellybear/addon.xml`, `tests/unit/test_addon_xml.py`. Not touched: `jellybear/__init__.py` (version), `requirements-dev.txt`, `strings.py`/`strings.po` (no new string; KODI_UNKNOWN 32141 is reused).

**Files:**
- Test: `tests/unit/test_music_sync.py` (new), `tests/unit/test_service_loop.py`, `tests/unit/test_composition.py`, `tests/unit/test_rebuild.py`, `tests/unit/test_artwork_service.py`, `tests/unit/test_addon_xml.py`

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `domain/model.REMOVE_RANK` + `"song": 5, "album": 6, "artist": 7` (M8). Without them `RebuildService.rebuild` would only drop the music mappings (its `rest`) and leave the rows in Kodi.
  - `sync_service.py` (music entries in the existing tables only, no refactor):
    - `_PHASES["music"] = (("artist", MUSIC_ARTIST, True), ("album", MUSIC_ALBUM, True), ("song", AUDIO, True))`.
    - `_RANK`: artist 0, album 1, audio 2.
    - `_ALL_KINDS` + the three kinds; `_TOP_KINDS` + `MUSIC_ARTIST`, `MUSIC_ALBUM`.
    - `_KODI_TYPES`: artist, album, song.
    - `_PLAY_STATE_TYPES` + `"song"`.
    - `_CATCH_UP_KINDS["music"] = ((MUSIC_ARTIST, MUSIC_ALBUM, AUDIO),)`; `_USER_DATA_KINDS["music"] = (AUDIO,)`.
    - `_OWN_ANCESTORS` + `MUSIC_ALBUM`. A song follows its album: `_outside` takes `item.album_id` as its top, like a season or episode takes its series. Artists are not checked, like boxsets (R21).
    - `_Libraries.of`: an Audio without a mapping goes by its `album_id` (mapped album, then hint, then the `_TOP_KINDS` listing), like an episode by its series.
    - `_parent`: AUDIO -> `self._kref(item.album_id, local)`.
    - There is no converter in `app/` any more (the adapter makes the items, Task 3) and no `_display_name` (the adapter names "Album: Song").
    - `SyncService(..., types: Optional[Collection[str]] = None)`: the library types this instance syncs, default `SYNCED_TYPES`. `first_sync`, `_catch_up_once` and `_Libraries` skip the others.
    - Error isolation is the v0.2.1 engine, unchanged:
      - a refused artist, album or song page goes item by item (`_listed_page`);
      - a refused window is skipped and the watermark stays;
      - a refused music library fails alone in a catch-up;
      - failed songs wait for `retry_due`.

      Songs are listed per library, not per album, so no per-album loop is added. A song whose album is not mapped is one ItemError.
  - `service_loop.Service(..., synced_types: Collection[str] = SYNCED_TYPES, music_off_notice: bool = False)`. `_supported` uses `synced_types`. At start, with sync on and `music_off_notice`, it notifies `KODI_UNKNOWN` once. `AudioLibrary.OnCleanFinished` sets `_drift_due` like `VideoLibrary.OnCleanFinished` (M9). No due flag is added or reshaped.
  - `artwork_service.ArtworkService.step`: the rewrite loop goes over the page sorted by `kodi_db_of(kref.kodi_type)` (video first). So the routed store switches DB at most once per page. The cursor stays the last item of the page in mapping order.
  - `composition.build_service`:
    - `_open_music_store(where, clock, major) -> (store or None, conn or None, unknown: bool)`, like `_open_store`. It uses `locate.music_db_path` and `schema_music.open_music_checked`, and logs the version.
    - `store = RoutedLibraryStore(video, music)` and `signal = RoutedSignal(KodiJsonRpcSignal(...), KodiMusicSignal(ADDON_DATA, clock, kodi_major=major) or None, store.take_written)` replace the plain ones for SyncService, RebuildService, ArtworkService, PlaybackWorker, UserDataService and Service.
    - `types = SYNCED_TYPES` without `"music"` when the music store is None. `music_off_notice = unknown_music and not unknown_kodi` (one notice at most).
    - The music connection joins `closers`.
    - Without a video store (sync off) nothing changes: music alone does not turn sync on.
  - `addon.xml`: `<provides>video audio</provides>`; the description (en/de) names music. Version stays `0.2.1`; the news line stays as it is (the integration branch writes 0.3.0's).
  - `rebuild_service.py`: no code change. Removal is chunked (`CHUNK`) and ordered by `REMOVE_RANK`, and the `ref_for_kodi` extras derive the DB (Task 1). The tests below show it for music.

- [ ] **Step 1: Write the failing tests.**

```python
def test_music_first_sync_writes_artists_albums_songs_in_order(): ...  # FakeMusicServer; RoutedLibraryStore over two fake stores; mappings carry kodi_db music
def test_music_first_sync_resumes_at_its_phase(): ...                  # abort after the album phase's first page -> progress "album" kept; rerun writes no artist again
def test_refused_song_page_goes_item_by_item(): ...                    # ServerRefused on the page -> page_ids, one refused song failed, the rest written
def test_failed_song_waits_for_its_retry(): ...                        # retry_due backoff applies to songs
def test_store_busy_in_music_pauses_without_failures(): ...            # music store raises StoreBusy -> progress kept, no fail() rows
def test_new_song_with_new_album_in_one_flush(): ...                   # missing parent fetched (ServerItem.album_id); album written before song in the same transaction
def test_a_failed_album_fails_only_its_songs(): ...                    # songs of that album -> fail() with "Album: Song"; other songs written
def test_mixed_flush_removes_movie_and_song(): ...
def test_song_user_data_from_the_socket(): ...                         # USERDATA change -> signal.apply_user_data(song kref)
def test_music_off_keeps_video_sync(): ...                             # types without music: music library skipped, movies written
def test_rebuild_removes_songs_before_albums_and_artists(): ...        # chunk=2; video rows first, then song, album, artist; album extras mapped back
def test_rebuild_of_music_stopped_between_chunks_resumes(): ...
def test_orphan_music_rows_of_a_known_connection_go(): ...             # own_connection_ids from music; known -> removed; never known -> kept
def test_music_clean_sets_drift(): ...                                 # AudioLibrary.OnCleanFinished -> repair_drift; a lost song is fetched again
def test_art_page_rewrites_video_then_music(): ...                     # one switch per page; cursor = last in mapping order
def test_verify_toggle_rewrites_music_art(): ...                       # connection verify off -> album art gets |verifypeer=false
def test_music_db_unknown_notifies_once(): ...                         # Service(music_off_notice=True) -> one KODI_UNKNOWN notice
def test_build_service_routes_music(monkeypatch): ...                  # composition with both DB fixtures in a temp database dir, major 21 and 22
def test_addon_provides_video_and_audio(): ...                         # version still 0.2.1
```
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS:** `.venv/bin/pytest -n auto -q`.
- [ ] **Step 5: Commit:** `git commit -m "feat(music): sync music libraries into kodi's music database"`

### Task 10: kodi-dev end to end on Kodi 21 and 22

**Files:**
- Create: `tests/kdev/music_helpers.py`, `tests/kdev/test_e2e_music.py`
- Modify: none of the shared files.

**Interfaces:**
- Produces:
  - `music_helpers.music_db(worker) -> str`: the newest `MyMusic*.db`.
  - `music_helpers.foreign_music_hash(worker) -> str`: rows not under our prefix and not marked ours, with their links.

- [ ] **Step 1: Write the e2e tests** (`@pytest.mark.kdev`).

```python
def test_music_library_synced(worker): ...           # AudioLibrary.GetSongs: 30 songs with our file; GetAlbums 7 of ours; GetArtists has the 4 seeded names
def test_foreign_music_rows_untouched(worker, kdev): ...  # template has Jellyfin-for-Kodi music rows: hash before the first sync == after
def test_song_plays_and_reports(worker, kdev): ...   # Player.Open songid; Jellyfin /Sessions shows it; stop; server PlayCount +1; Kodi playcount follows within 15 s
def test_play_count_from_the_server(worker): ...     # POST /UserPlayedItems/{song} -> Kodi playcount 1 within 10 s
def test_album_rename_arrives(worker): ...           # POST /Items/{album} with a new Name -> Kodi album title within 60 s
def test_music_library_off_removes_its_rows(worker, kdev): ...  # restart_kodi(edit=choice Music OFF) -> no song of ours, movies intact, foreign hash equal
def test_unknown_music_schema_keeps_video_sync(worker, kdev): ...  # restart_kodi(edit=drop song.comment with ALTER TABLE DROP COLUMN) -> music DB bytes unchanged after start, movies still synced
def test_empty_music_scan_refreshes_widgets(worker, kdev): ...     # after a sync batch the log has AudioLibrary.OnScanFinished and no music source scan
def test_music_clean_keeps_or_restores_our_songs(worker, kdev): ...  # AudioLibrary.Clean (test only) -> after OnCleanFinished our 30 songs are there again within 60 s
```
- [ ] **Step 2: Run on each worker, one after the other, never both at once.** The workers already mount this worktree and were recreated in Task 2; re-seed before each run:

```bash
W=jellybear-0   # then W=jellybear22-0, after the first block is done
K=/workspaces/kodi-dev
seed() { docker rm -f kodi-dev-$W-kodi-1; .venv/bin/python tools/kdev_seed.py --instance $W "$@"; (cd $K && ./kdev -i $W up); }
seed --add tester:Movies,Music --add nopass:Shows
KDEV_INSTANCE=$W .venv/bin/pytest -m kdev -v tests/kdev/test_e2e_music.py
seed --add tester:Movies --add nopass:Shows        # the profile the older e2e files expect
KDEV_INSTANCE=$W .venv/bin/pytest -m kdev -v tests/kdev/test_e2e.py tests/kdev/test_e2e_v02.py tests/kdev/test_e2e_v021.py
seed                                               # leave the worker on the default profile
```
  Expect PASS on both. The v0.1/v0.2/v0.2.1 e2e files must stay green. If one of them needs a re-seed between files, re-seed with the same profile before it. Keep the run short: no repeats beyond a failing test's own re-run.
- [ ] **Step 3: No zip.** This step does not bump the version (it stays 0.2.1) and builds no zip: `dist/plugin.video.jellybear-0.2.1.zip` is the real 0.2.1 release, and the integration branch builds 0.3.0. kdev runs the mounted worktree.
- [ ] **Step 4: Commit:** `git commit -m "test(music): run music sync and playback end to end on kodi 21 and 22"`
- [ ] **Step 5: Report** the owner-test steps and the known gaps for the merge (README is not changed in this plan).

---

## Settled for this plan

1. Music is written straight into MyMusic by SQL, like video. Artists and genres are shared rows by name (design 7.2 rule 3); albums and songs are our own rows.
2. Artists are synced as items (design 3 route) for their biography and art. A foreign artist of the same name is linked and never written (M2).
3. Songs play through the plugin path (one resolve per song). That gives reporting and the `ApiKey` in the URL, at the cost of gapless playback across songs (known gap).
4. Kodi→server play state for music is left out (M5).
5. Music art is rewritten through the routed store, on a GUI resolution change and on a certificate-check toggle (albums and our artists). Songs have no art of their own.
6. The music DB is optional. Without it, with an unknown schema, or on a Kodi major other than 21/22, video sync runs and music libraries are skipped with one notice.
7. One `item_map` for both DBs, schema 3. The DB of a row follows its `kodi_type` (M7); no migration.

## Not in this plan

- Context-menu entries for music (favourite, refresh).
- Music in browse mode (browse plan) and music playlists (browse plan).
- Kodi's `discography`, `album_source`, moods, styles, `iDiscTotal`, `iAlbumDuration`.
- The version bump, news and zip (integration branch, 0.3.0).

## Not settled

- The empty `AudioLibrary.Scan` as the refresh signal. Task 2 confirms it on both Kodi versions. If it fails, the task is BLOCKED and needs another event-raising call (never a real scan or a clean).
- Whether the empty scan triggers a music clean with `<musiclibrary><cleanonupdate>` (Task 2 check 3). Task 7 takes the video exception for the versions where it does.
- Whether Kodi's music clean deletes our `plugin://` songs (Task 2 check 4). If it does, the drift repair writes them back after `AudioLibrary.OnCleanFinished` (M9); a manual clean then costs one refetch.
- Whether Kodi's music library needs `<provides>audio</provides>` to play a `plugin://` song. Task 2 records the answer; Task 9 adds `audio` either way (design 6.2).
- An artist in two synced music libraries of one connection is mapped in the first only. The second library's count then differs at every catch-up, which costs one id listing per run (like collections before `shared_sets`). Measured in Task 9's tests. Fixed only if it shows.

## Spec coverage (self-review record)

| Design section | Task(s) |
|---|---|
| 2 / 5 Musik funktioniert | 3–10 |
| 3 MyMusic83 / 84+, MusicArtist route | 2, 4 |
| 6.5 `kodi_db` in `item_map` and `shared_row`, attach | 1, 5, 6 |
| 7.1 SQL, gate (83; 84–85), `BEGIN IMMEDIATE`, lastrowid, explicit columns | 4, 5, 6 |
| 7.2 rules 1–6, 8; rule 3 for music `artist`, `genre` | 5, 6 (coexistence suite), 10 |
| 7.4 Leer-Scan für Musik, cleanonupdate, Bereinigen, Kodi Bescheid geben | 2, 7, 9 |
| 7.5 Fehler pro Item/Seite/Bibliothek, fortsetzbarer erster Sync, Backoff | 5, 9 |
| 7.6 Wiedergabe nur HTTP, Reporting, Gesehen vom Server, verifypeer | 8, 9 |
| 7.7 Artwork ohne Optionen, Umschreiben bei Auflösung und Zertifikat | 3, 6, 9 |
| 10 Koexistenz: Musik-Künstler gleichen Namens | 6, 10 |
| 10 End to end Kodi 21 and 22 | 10 |
