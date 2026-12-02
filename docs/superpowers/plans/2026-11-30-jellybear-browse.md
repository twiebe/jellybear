# Jellybear Browse Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Libraries set to "Durchsuchen" appear in the add-on as a folder tree. Their titles start from there. Each connection's Jellyfin playlists can be browsed and played, with "Alle abspielen". Nothing is written to any database.

**Architecture:**

- A `BrowseService` in the service process answers listings over IPC from a cache in memory. A folder listing is one server page of 200 entries; a last "More …" entry opens the next page. Websocket events and the end of a playback drop a connection's cached listings.
- The plugin builds Kodi list items from those listings. When the service is not reachable, it runs the same `BrowseService` in its own process.
- Titles play through the existing play path, resolver and reporting. Browse has its own port and Jellyfin adapter, so the sync side stays untouched. As in v0.2.1, the port speaks domain types; the adapter reads the wire format and builds the URLs.

**Tech Stack:** Python (3.8 language level), Kodi `xbmc*` (stubbed; Kodi 21 and 22 `ListItem.getVideoInfoTag`/`getMusicInfoTag` API), `requests`, `pytest` with `pytest-xdist`, the kodi-dev workers `jellybear-2` (Kodi 21) and `jellybear22-2` (Kodi 22) of this step.

**Spec:** `docs/design.md` (binding): 2 (Durchsuchen als Alternative; keine Suche, kein Live-TV, keine Browse-Widgets), 5 (Durchsuchen: freigegebene Bibliotheken und Titel starten, Jellyfin-Playlists), 6.1 (BrowseService), 7.3 (eine Bibliothek je Server nur einmal), 8 (Bibliotheken-Dialog: Synchronisieren / Durchsuchen / Aus), 9 Schritt 3 (Ordnerbaum, Listen mit Bibliotheks-Properties wie JellyCon `53425ef`, Playlists mit „Alle abspielen“, Browse-Cache im Service-Speicher, per Websocket invalidiert). v0.2 Settled 1: `Mode.BROWSE` is stored and holds a library; this plan adds it to the dialog. Rulings in force: `/dist/jellybear/.superpowers/sdd/2026-11-30-jellybear-v0.2/global-constraints.md` and the v0.2 ledger next to it, the v0.2.1 ledger (`/dist/jellybear/.superpowers/sdd/2026-11-30-jellybear-v0.2.1-fixes/progress.md`), the v0.3 common brief (`/dist/jellybear/.superpowers/v0.3/common-brief.md`), and the browse rulings P1–P6 (`.superpowers/sdd/2026-11-30-jellybear-browse/progress.md`).

## Changes for v0.2.1

Updated from the v0.2 draft (27b633e) against v0.2.1 (5582ef4) and rulings P1–P6:

- P1 paging: one folder view is one server page of `PAGE_SIZE = 200`; a last "More …" entry (`?start=N` on the same browse URL) opens the next. Cache key (connection, path, start). Changes B2, Review Focus 1, Tasks 1, 3, 4, 5, 6 (string `BROWSE_MORE`), 7.
- P1 playlists stay unpaged: the adapter reads every page of a playlist, so "Alle abspielen" queues all items. That listing can pass 1 MiB, so the larger IPC answer (Task 4) stays.
- Port in domain types (v0.2.1 Task 5): `BrowseSource` returns `Library` and `BrowseEntry`, not raw dicts. The adapter converts and skips a bad raw. `BrowseService` loses its `art` argument. The port moves from Task 1 to Task 2. `view_entry`/`playlists_entry` move to `domain/browse.py`. `test_bad_entry_is_skipped` moves to Task 2 as `test_source_skips_a_bad_raw`.
- Errors as v0.2.1 raises them: `JellyfinClient` raises `AuthRejected` (401), `ServerRefused(status)` (other 4xx/5xx), `ConnectionLost` (also `CertificateRejected`, timeouts, non-JSON). `ServerRefused` gets its own answer, `"refused"`.
- verifypeer: `ArtUrls(server_url, gui_height, verify_tls)` adds `|verifypeer=false` through `kodi_url.for_kodi` when the connection does not check certificates. Browse art uses the connection's `verify_tls` (P2: plain server URLs, no token).
- IPC thread has no sqlite (v0.2.1 `handle_ipc`): the service-side browse sources are built in `make_parts` (loop thread), not on demand. They are built before its sync-off early return. A removed connection is unknown through `servers.connection(cid)`.
- Leaving connections keep their server in `Servers`. The plugin therefore checks the connection against `read_browse_choices()` (non-leaving connections only) before asking.
- Read-only reads: `SqliteMappingStore` has no read-only mode, and its open may migrate (a write). `read_browse_choices` and the fallback's connection read use sqlite `mode=ro` directly, with a 2 s timeout like `read_failures`.
- Root (v0.2.1 M11): an unusable jellybear.db still opens the root with its one cause line, before anything of B4.
- `_library_dialog(conn, api, ignore)` is the v0.2.1 signature. `_drop_unsynced` removes through `RebuildService.rebuild` (chunked).
- `PlaybackListener` has `started(ref, resolved, runtime)`, `position(seconds)` and `stopped()`. `BrowseRefresh` keeps the connection from `started`.
- P3 holds without change: `PlaybackWorker._write_user_data` returns when `mapping.get_item(ref)` is None (pinned by `tests/adapters/test_player.py::test_unmapped_items_get_no_kodi_write`). Reports still go out.
- P4 (revised): own workers `jellybear-2` (Kodi 21) and `jellybear22-2` (Kodi 22), which mount this worktree's add-on for good. No lock, no `pool up`, no mount swap. Each is recreated once with `./kdev -i <worker> up` and seeded with `tools/kdev_seed.py`, one after the other. The e2e fixture makes "Kdev Mix" and deletes it again, so a re-seed starts clean.
- P5: no version bump. addon.xml and `__version__` stay 0.2.1, the zip is `plugin.video.jellybear-0.2.1.zip`, and `__init__.py` leaves Task 6.
- P6: string ids 32240–32279, now with fixed ids per string (Task 6).

## Global Constraints

Kept from v0.2 (global-constraints.md), restated where a task needs the value:

- Add-on ID `plugin.video.jellybear`. Package `jellybear` under `plugin.video.jellybear/resources/lib/`.
- Kodi 21 and the Kodi 22 family. List items use the InfoTag API only (`getVideoInfoTag()`, `getMusicInfoTag()`, `xbmc.VideoStreamDetail(..., hdrtype=…)`), never `ListItem.setInfo` or `addStreamInfo`, which Kodi 21 deprecates.
- Jellyfin 12.x only. User routes without `/Users/{id}/` (`userId` as query parameter). Folder listings use `/Items?parentId=…&recursive=false&userId=…` (any child type). Playlists use `/Items?parentId=<playlists view>&includeItemTypes=Playlist&recursive=true` and `/Playlists/{id}/Items?userId=…`.
- HTTP playback only. Browse items play through `plugin://plugin.video.jellybear/play/{connection_id}/{item_id}`, the same resolver and reporting as synced items.
- Python 3.8 language level; dependencies `script.module.requests`, `script.module.websocket` only.
- **No DB writes.** Browse writes neither the Kodi DBs nor `jellybear.db`. The plugin process reads `jellybear.db` read-only (`mode=ro`). Kodi's own file state for plugin URLs is Kodi's.
- Design non-goals stand: no search, no live TV, no browse widgets, no photos, books or home videos.
- Usability over options: no new setting. No image-quality settings (art widths follow `ArtUrls`).
- Every user-facing string goes through `strings.po` (en_gb, de_de); this plan's ids are 32240–32279, added only in the integration task. Until then, new code takes an injected `text(key, values)` with English defaults in its module, the pattern of `sync_service.text`.
- Commits: Conventional Commits, all lowercase, imperative, subject only unless the why is not obvious. No attribution trailers.
- Tests: `.venv/bin/pytest -n auto -q` without Kodi; `-m kdev` against kodi-dev.

### Parallel work

- Worktree `/dist/jellybear-browse`, branch `v0.3-browse`, from v0.2.1 (5582ef4). Own venv: `python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt` (it pins `pytest-xdist==3.6.1`).
- kdev (P4 revised): this step's own workers `jellybear-2` (Kodi 21) and `jellybear22-2` (Kodi 22). Both mount `/dist/jellybear-browse/plugin.video.jellybear` permanently, so there is no lock and no mount swap. Recreate each once (`cd /workspaces/kodi-dev && ./kdev -i <worker> up`), then seed it with `tools/kdev_seed.py`. Work on the two workers one after the other, never both at once (parallel runs missed 10 s waits on Kodi 22 in v0.2.1). Touch no other worker, and never `pool-0..7`. Re-seed before a run. Keep e2e runs short.
- Sibling plans (music, music videos) run at the same time. Before the integration task, touch only the files a task lists. The shared files (`app/connection_service.py`, `composition.py`, `strings.py`, both `strings.po`, `addon.xml`) change in Task 6 only. This plan does not touch `app/sync_service.py`, `app/service_loop.py` or `resources/settings.xml`. No version bump: `addon.xml` and `jellybear/__init__.py` stay 0.2.1; the integration branch gets 0.3.0.
- `addon.xml` `<provides>video audio</provides>` comes from the music plan. Until the merge, music libraries browse under video add-ons only, and a song started from browse resolves through the music plan's audio branch after the merge.
- Test helpers: new ones in new modules (`tests/browse_fakes.py`, `tests/kdev/browse_helpers.py`); `tests/fakes.py` and `tests/kdev/kdev_helpers.py` only get additions.
- Names of internals used here are as of v0.2.1 (5582ef4): `router.run`/`handle_action`/`_root(handle, request, connections, failures)`, `composition.build_service` with its inner `handle` and `make_parts(conn, callbacks)`, `service_loop.Callbacks`/`Servers`, `ports.player.PlaybackListener`, `ConnectionService._library_dialog(conn, api, ignore)`.

### Check before DONE (every task, reviewer and implementer)

Each class below cost v0.2 a fix round. A task is not DONE until its tests answer each line that applies to its code, or its report says why it does not apply.

1. **Leaving or re-added connections.** The root lists only connections that are not leaving (R10). A browse request for an unknown or leaving connection gets `{"ok": False, "error": "unknown connection"}` from the service, or is stopped before it by the plugin's `read_browse_choices` check. The plugin shows an empty list with its one `empty` line, with no traceback. `connections_changed` and a re-added connection clear the cache.
2. **Sync interrupts and resume.** Browse answers on the IPC thread and never waits for the service loop. A running first sync neither blocks a listing nor is interrupted by one.
3. **Kept and queued play-state reports.** A title started from a browse list reports start, progress and stop like a synced one. A stop report the server did not take is kept and sent later. Its user data is not written to Kodi (the item is not mapped: `_write_user_data` returns on `get_item` None); the list shows the server's state after the refresh.
4. **Writes outside the write lock, and StoreBusy.** Browse has no write. No sqlite connection is opened for writing in the plugin process or on the IPC thread (`mode=ro`, not `SqliteMappingStore`). A busy `jellybear.db` costs the plugin's read 2 s at most, then the root shows no browse entries and logs it, like `read_failures`. The cache has its own lock; no server call happens under it.
5. **One item's server error stopping a run.** A malformed entry is skipped (logged) and the rest of the listing shows. A failing connection in the root costs only its own entries. A failing listing shows a notice (`unreachable`) or, for a `ServerRefused`, the `empty` line and a log line with the status; never an error dialog.
6. **Rows Jellybear does not own.** Browse touches no row in any Kodi DB. Kodi's own file-state rows for our plugin URLs stay Kodi's.
7. **Kodi 21 versus 22.** InfoTag setters, `VideoStreamDetail(hdrtype=…)`, `xbmc.PlayList`, `SpecialSort` and `Container.Refresh` are confirmed in kdev on both versions.

## Review Focus

1. **A library of several thousand titles.** Expect (P1): a folder view shows one server page of 200 entries and a last "More …" entry; "More …" opens the next page at `?start=200`. Each page is cached by (connection, path, start); a repeat open comes from the cache. Kodi's sort methods sort within the page. Test: Task 3, `test_children_come_one_page_at_a_time` (renamed from `test_children_are_fetched_in_pages`: the service no longer joins pages); Task 4, `test_more_entry_opens_the_next_page`; Task 5, `test_browse_route_passes_start`.
2. **The service is not running** (Kodi just started, or it crashed). Expect: the plugin lists in its own process with the same entries. Test: Task 5, `test_browse_falls_back_without_service`.
3. **A connection is removed while its list is open or cached.** Expect: an empty list with its one `empty` line, nothing from the cache. Test: Task 3, `test_unknown_connection_answers_error`; Task 5, `test_unknown_connection_shows_empty_list`.
4. **A title played from a browse list, then stopped.** Expect: back in the list, its resume point and watched state are the server's. The cache of that connection is dropped; the list refreshes once, and only when it is ours. Test: Task 4, `test_refresh_after_stop_only_on_our_list`.
5. **A library switched from Synchronisieren to Durchsuchen.** Expect: its rows leave Kodi's library (v0.2.1 `_drop_unsynced`, chunked through `RebuildService.rebuild`), and it appears in the add-on root. Test: Task 6, `test_library_cycles_sync_browse_off`; Task 7, `test_sync_to_browse_moves_the_library`.

---

## File Structure

```
plugin.video.jellybear/resources/lib/jellybear/
  domain/browse.py                  new: BrowseEntry, Listing, PAGE_SIZE, BROWSE_TYPES, content_of, view_entry, playlists_entry, (de)serialising
  ports/browse_source.py            new (Task 2): BrowseSource
  adapters/jellyfin/browse_api.py   new: JellyfinBrowse (wire: views, children, playlists, playlist items); JellyfinBrowseSource (Task 2)
  adapters/jellyfin/browse_dto.py   new: raw -> BrowseEntry
  app/browse_service.py             new: BrowseService (cache), ipc_handler
  adapters/kodi/browse_view.py      new: list items, directory, "More …", play all, BrowseRefresh
  adapters/kodi/ipc.py              answers larger than one 1 MiB line
  adapters/kodi/router.py           browse routes, root entries
  app/connection_service.py         (Task 6) Durchsuchen in the library dialog
  composition.py                    (Task 6) service, IPC op, fallback, cache drops
  strings.py, strings.po            (Task 6) 32240–32246
  addon.xml                         (Task 6) description only; version stays 0.2.1
tools/record_browse.py, tools/kdev_seed.py (MODE suffix)
tests/fixtures/jellyfin/browse_*.json
tests/browse_fakes.py
tests/adapters/test_browse_api.py, test_browse_dto.py, test_browse_view.py, test_ipc.py, test_router.py
tests/unit/test_browse_domain.py, test_browse_service.py, test_connection_service.py, test_composition.py, test_addon_xml.py
tests/kdev/browse_helpers.py, tests/kdev/test_e2e_browse.py
```

## Shared Types (Task 2, used from Task 3 on)

`jellybear/domain/browse.py`, `@dataclass(frozen=True)`:

```python
BrowseEntry(
    connection_id: str, item_id: str,
    kind: str,                 # Jellyfin Type, or "Playlists" for the playlists folder of a connection
    title: str, folder: bool,
    media: str,                # Kodi mediatype: movie tvshow season episode set musicvideo song album artist video ""
    info: Dict[str, object],   # plot year premiered genres studios mpaa rating votes duration tvshowtitle
                               # season episode artist album tracknumber playcount lastplayed dateadded
    resume: Tuple[float, float],          # position, total seconds
    art: Dict[str, str],
    streams: Tuple[Stream, ...],          # domain.model.Stream
    properties: Dict[str, str])           # episode counts of a folder
Listing(content: str, entries: Tuple[BrowseEntry, ...], next_start: Optional[int] = None)
                                          # next_start: where the next page starts; None on the last page
PAGE_SIZE = 200
BROWSE_TYPES = ("movies", "tvshows", "music", "musicvideos", "")   # "" = mixed content
HIDDEN_TYPES = ("playlists",)
```

- `content_of(entries) -> str`: the Kodi container content of the listing: `movies`, `tvshows`, `seasons`, `episodes`, `musicvideos`, `songs`, `albums`, `artists`, else `videos`. It is taken from the most common `media`; folders of plain type give `files`.
- `view_entry(library: Library, connection_id: str) -> BrowseEntry` and `playlists_entry(connection_id: str, count: int) -> BrowseEntry` (kind `Playlists`). They live in the domain because `BrowseService` builds the views listing.
- `listing_to_json(listing) -> str`, `listing_from_json(text) -> Listing`.

Paths (IPC and fallback): `"views"`, `"children/{item_id}"` (paged by `start`), `"playlists"`, `"playlist/{item_id}"` (whole). Plugin URLs:

- `plugin://plugin.video.jellybear/browse/{cid}/{item_id}`, next pages `…/browse/{cid}/{item_id}?start={N}`
- `…/playlists/{cid}`
- `…/playlist/{cid}/{item_id}`
- `…/?action=play_all&connection={cid}&playlist={item_id}`

Ids match `[0-9a-zA-Z-]+` (`playback_service.ID_PATTERN`). `start` is a decimal integer ≥ 0.

## Rulings that bind tasks

- B1: the cache holds up to 100 listings (one per connection, path and start), least recently used first out, each for at most 600 s. A connection's listings are dropped on:
  - any websocket change or socket state change of that connection (only while sync is on: without a Kodi DB `make_parts` builds no socket, and TTL and stops still apply);
  - the stop of a playback of that connection;
  - new parts for that connection (token renewal, a changed connection such as the certificate toggle);
  - `connections_changed`.
- B2 (P1): children are sorted by the server with `sortBy=ParentIndexNumber,IndexNumber,SortName`: index order for seasons, episodes and tracks, name order for the rest. One listing is one server page of `PAGE_SIZE` (200) at `start`; `next_start = start + PAGE_SIZE` while that is below the server's `TotalRecordCount`. No cap on the number of pages. Playlists and the items of one playlist are not paged: a playlist is small, and "Alle abspielen" needs all of it. The adapter reads a playlist's items in pages of `PAGE_SIZE` until the total and returns them whole.
- B3: list details follow JellyCon `53425ef`:
  - HDR type `dolbyvision` / `hdr10` / `hlg` / `""` from `VideoRangeType`;
  - audio codec `dtshd_ma` / `dtshd_hra` from the DTS profile;
  - folders (series, season, boxset) carry `TotalSeasons`, `TotalEpisodes`, `NumEpisodes`, `WatchedEpisodes`, `UnWatchedEpisodes`; a playable item carries none of them.
- B4: the root shows, in this order:
  1. v0.2's error line (and before everything, alone, v0.2.1's M11 line when jellybear.db is unusable);
  2. each connection's browse libraries, labelled "‹Name›", or "‹Name› (‹Verbindung›)" with more than one connection;
  3. one "Playlists" folder per connection whose playlists view has at least one playlist;
  4. "Verbindung einrichten …".
- B5: "Alle abspielen" is the first entry of a playlist. It fills Kodi's video or music playlist (by the playlist's `MediaType`) with the play URLs of all its playable entries, in server order, and starts the first.
- B6: the refresh after a stop: 2 s after the stop of our own playback, `Container.Refresh` runs once. It runs only when `Container.FolderPath` starts with our `browse/`, `playlist/` or `playlists/` URL and no video plays.

---

### Task 1: Jellyfin browse reads and recorded answers

**Files:**
- Create: `jellybear/adapters/jellyfin/browse_api.py`, `tools/record_browse.py`, `tests/fixtures/jellyfin/browse_views.json`, `browse_movies.json`, `browse_series.json`, `browse_seasons.json`, `browse_episodes.json`, `browse_playlists.json`, `browse_playlist_items.json`
- Test: `tests/adapters/test_browse_api.py`

**Interfaces:**
- Consumes: `JellyfinClient` (v0.2.1: `get(path, params, timeout)`; raises `AuthRejected`, `ServerRefused`, `ConnectionLost`; `None` for a 204 or an empty body).
- Produces:
  - `JellyfinBrowse(client: JellyfinClient, user_id: str)`, the wire layer of the browse adapter (Task 2 puts the port on top):
    - `views() -> List[Library]` (from `/UserViews`, like `JellyfinApi.libraries`), keeping the playlists view (its `collection_type` is `playlists`);
    - `children(parent_id: str, start: int, limit: int) -> Tuple[List[dict], int]` (raws and `TotalRecordCount`);
    - `playlists(view_id: str) -> List[dict]`;
    - `playlist_items(playlist_id: str) -> List[dict]`: every page of `PAGE_SIZE` until the total, in server order.
    - `BROWSE_FIELDS = "Overview,Genres,Studios,ProviderIds,DateCreated,PremiereDate,ProductionYear,OfficialRating,CommunityRating,MediaStreams,MediaSources,ChildCount,RecursiveItemCount,SeriesName"`. `enableUserData=true`, `enableImageTypes` default.
    - A 204 or `None` body gives an empty result. Errors pass through as the client raises them.
  - `tools/record_browse.py --instance NAME` (base URL from the instance's `ports.env` `JELLYFIN_PORT`, like `kdev_seed._ports`): as `tester`, it creates the playlist "Kdev Mix" (Kdev Alpha and Kdev Show S01E01) through the API when missing. Then it records the seven answers and deletes "Kdev Mix" again unless `--keep` is given (the e2e fixture makes its own). It reuses `scrub`/`fill`/`login` of `tools/record_jellyfin.py` without changing that file.

- [ ] **Step 1: Record** on `jellybear-2` (recreate it once first: `cd /workspaces/kodi-dev && ./kdev -i jellybear-2 up`): `.venv/bin/python tools/record_browse.py --instance jellybear-2`.
- [ ] **Step 2: Write the failing tests** (FakeClient of `test_jellyfin_api.py`'s kind, reading the fixtures).

```python
def test_children_query(fake): ...       # GET /Items {"parentId": "P", "recursive": "false", "userId": UID, "sortBy": "ParentIndexNumber,IndexNumber,SortName", "startIndex": 200, "limit": 200, "fields": BROWSE_FIELDS, "enableUserData": "true", "enableTotalRecordCount": "true"}
def test_views_include_the_playlists_view(fake): ...
def test_playlists_of_the_view(fake): ...       # includeItemTypes=Playlist, recursive=true
def test_playlist_items_in_order(fake): ...     # /Playlists/{id}/Items?userId=… -> Kdev Alpha, then the episode
def test_playlist_items_read_every_page(fake): ...   # 250 items -> startIndex 0 and 200, 250 raws in order
def test_empty_answers(fake): ...
def test_server_errors_pass_through(fake): ...  # ServerRefused(500), ConnectionLost raised by the client reach the caller
```
- [ ] **Step 3: Run; expect FAIL.**
- [ ] **Step 4: Implement.**
- [ ] **Step 5: Run the full suite; expect PASS:** `.venv/bin/pytest -n auto -q`.
- [ ] **Step 6: Commit:** `git commit -m "feat(browse): read folders and playlists from jellyfin"`

### Task 2: Browse entries, listings and the browse port

**Files:**
- Create: `jellybear/domain/browse.py`, `jellybear/ports/browse_source.py`, `jellybear/adapters/jellyfin/browse_dto.py`
- Modify: `jellybear/adapters/jellyfin/browse_api.py` (adds `JellyfinBrowseSource`)
- Test: `tests/unit/test_browse_domain.py`, `tests/adapters/test_browse_dto.py`, `tests/adapters/test_browse_api.py`

**Interfaces:**
- Consumes: Task 1; `dto.to_user_data`, and the private `dto._hdr`/`dto._aspect` read-only (`dto.py` stays unchanged); `dates.parse`/`dates.to_kodi`; `ArtUrls(server_url, gui_height, verify_tls)` and `ArtUrls.for_item` (v0.2.1: URLs carry `|verifypeer=false` through `kodi_url.for_kodi` when `verify_tls` is off); `domain.model.Stream`, `Library`.
- Produces:
  - The Shared Types.
  - `BrowseSource(Protocol)`, in domain types. The adapter raises `AuthRejected`, `ServerRefused` or `ConnectionLost`:
    - `views() -> List[Library]`;
    - `children(parent_id: str, start: int, limit: int) -> Tuple[List[BrowseEntry], int]` (entries and the server's total);
    - `playlists(view_id: str) -> List[BrowseEntry]`;
    - `playlist_items(playlist_id: str) -> List[BrowseEntry]` (whole).
  - `JellyfinBrowseSource(api: JellyfinBrowse, connection_id: str, art: ArtUrls)` implements it. A raw that `to_entry` refuses (any exception of one raw) is skipped with one log line; the rest of the page stays.
  - `browse_dto.to_entry(raw: dict, connection_id: str, art: ArtUrls) -> BrowseEntry`:
    - `ItemError` without `Id`;
    - `folder = IsFolder`; `media` from `Type`;
    - `info` keys as in Shared Types;
    - `resume` from `UserData.PlaybackPositionTicks` and `RunTimeTicks`;
    - streams with B3. The DTS profile is read here: `dto._streams` does not know it, and it stays the sync's;
    - folder counts with B3: `TotalSeasons = ChildCount` for a series, `TotalEpisodes = NumEpisodes = RecursiveItemCount`, `UnWatchedEpisodes = UserData.UnplayedItemCount`, `WatchedEpisodes` the difference.

- [ ] **Step 1: Write the failing tests.**

```python
def test_movie_entry_is_playable_with_streams(): ...      # media "movie", folder False, hdrtype from VideoRangeType, resume (pos, total)
def test_dts_hd_ma_codec_from_the_profile(): ...          # Codec "dts", Profile "DTS-HD MA" -> "dtshd_ma"
def test_series_entry_carries_episode_counts(): ...       # {"TotalSeasons": "1", "TotalEpisodes": "3", "NumEpisodes": "3", "WatchedEpisodes": "0", "UnWatchedEpisodes": "3"}
def test_movie_has_no_episode_counts(): ...
def test_episode_info(): ...                              # tvshowtitle, season, episode
def test_entry_without_id_is_an_item_error(): ...
def test_art_follows_verify_tls(): ...                    # ArtUrls(..., verify_tls=False) -> "|verifypeer=false"; no token in any art URL
def test_content_of_episodes_and_of_a_mix(): ...
def test_listing_round_trips_through_json(): ...          # next_start kept
def test_source_skips_a_bad_raw(): ...                    # moved from Task 3 test_bad_entry_is_skipped: one raw without Id, the others listed
def test_source_returns_entries_and_total(): ...
```
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(browse): turn jellyfin items into browse entries"`

### Task 3: Browse service and cache

**Files:**
- Create: `jellybear/app/browse_service.py`, `tests/browse_fakes.py`
- Test: `tests/unit/test_browse_service.py`

**Interfaces:**
- Consumes: Tasks 1–2 (only the port and the domain; no adapter import in `app/`); `Clock` (`monotonic()`).
- Produces:
  - `BrowseService(sources: Callable[[str], BrowseSource], clock: Clock, *, ttl: float = 600.0, size: int = 100)`. `sources` raises `KeyError` for an unknown connection.
    - `listing(connection_id: str, path: str, start: int = 0) -> Listing`:
      - `"views"`: the views of `BROWSE_TYPES` (`view_entry`), plus `playlists_entry` when the playlists view lists at least one playlist;
      - `"children/{id}"`: one page of `PAGE_SIZE` at `start` (B2), with `next_start`;
      - `"playlists"`: the playlists;
      - `"playlist/{id}"`: all its items.
      - `start` other than 0 on a path that is not `children/` is a `ValueError`, as is a bad path. `KeyError` for an unknown connection.
      - `ConnectionLost`/`AuthRejected`/`ServerRefused` pass through, and nothing is cached.
    - `drop(connection_id: str) -> None`; `clear() -> None`. B1 limits; cache key (connection, path, start).
    - Thread-safe: a lock around the cache only.
  - `ipc_handler(service: BrowseService) -> Callable[[dict], dict]` for `{"op": "browse", "connection_id", "path", "start"}` (`start` optional, an `int` ≥ 0, not a bool). It answers one of:
    - `{"ok": True, "listing": listing_to_json(...)}`;
    - `{"ok": False, "error": "bad request" | "unknown connection" | "unreachable" | "refused"}`: `unreachable` for `ConnectionLost` and `AuthRejected`, `refused` for `ServerRefused` (its status logged).

- [ ] **Step 1: Write the failing tests.**

```python
def test_children_come_one_page_at_a_time(): ...     # renamed from test_children_are_fetched_in_pages (P1): 1203 children -> start 0: 200 entries, next_start 200; start 1200: 3 entries, next_start None; one server call per page
def test_pages_are_cached_by_start(): ...            # start 0 and 200 cached apart; a repeat of either is no server call
def test_playlist_listing_is_whole(): ...            # 250 items -> one listing of 250, next_start None
def test_second_listing_comes_from_the_cache(): ...
def test_cache_expires_after_ttl(): ...
def test_cache_keeps_the_newest_100(): ...
def test_drop_forgets_the_connection(): ...          # other connection's listings stay
def test_views_hide_unsupported_types_and_add_playlists(): ...   # books and homevideos left out; Playlists entry only with >= 1 playlist
def test_unknown_connection_answers_error(): ...
def test_server_down_answers_unreachable_and_caches_nothing(): ...
def test_refused_listing_answers_refused(): ...      # ServerRefused(404) -> "refused", nothing cached
def test_bad_path_is_a_bad_request(): ...            # "children/../x", "nope", start -1, start "5", start on "views"
def test_listing_does_not_hold_the_lock_while_fetching(): ...   # second thread's cached read returns while a fetch blocks
```
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(browse): answer browse listings from a cache in the service"`

### Task 4: Kodi list items, play all, refresh after a stop, IPC size

**Files:**
- Create: `jellybear/adapters/kodi/browse_view.py`
- Modify: `jellybear/adapters/kodi/ipc.py`, `tests/stubs/xbmc.py`, `tests/stubs/xbmcgui.py`, `tests/stubs/xbmcplugin.py` (additions only, for the InfoTag, PlayList and sort calls used)
- Test: `tests/adapters/test_browse_view.py`, `tests/adapters/test_ipc.py`

**Interfaces:**
- Consumes: Shared Types; `PlaybackListener` (`ports/player.py`: `started(ref, resolved, runtime)`, `position(seconds)`, `stopped()`).
- Produces:
  - `browse_view.TEXT`: English defaults keyed `playlists`, `play_all`, `empty`, `unreachable` (`{name}`), `with_connection` (`{name} ({connection})`), `more` ("More …"). Every function takes `text: Callable[[str, dict], str]` defaulting to them.
  - `url_of(entry: BrowseEntry) -> str`: folder -> `browse/`, kind `Playlist` -> `playlist/`, kind `Playlists` -> `playlists/`, else the play URL.
  - `list_item(entry: BrowseEntry) -> xbmcgui.ListItem`:
    - the InfoTag of its media (video or music), art, resume point (`setResumePoint`, P3);
    - streams via `VideoStreamDetail`/`AudioStreamDetail`/`SubtitleStreamDetail`;
    - `properties`; `IsPlayable` `"true"` for playable entries.
  - `show(handle: int, listing: Listing, page_url: str = "", text=…) -> None`: `setContent(content)`, items, sort methods `UNSORTED`, `LABEL_IGNORE_THE`, `VIDEO_YEAR`, `DATEADDED`, then `endOfDirectory(handle, True, cacheToDisc=False)`. An empty listing gets one non-playable `empty` line. With `listing.next_start` set, a last non-playable folder `more` goes to `page_url + "?start=N"`, with property `SpecialSort` `"bottom"` so a sort keeps it last.
  - `play_all(listing: Listing, media_type: str) -> int`: B5; returns the number queued (all playable entries of the whole playlist listing).
  - `BrowseRefresh(drop: Callable[[str], None], delay: float = 2.0)` implements `PlaybackListener`: `started` keeps `ref.connection_id`, `position` does nothing, `stopped` calls `drop(cid)` and arms one `threading.Timer` for B6.
  - `ipc.request(msg: dict, timeout: float = 5.0, max_answer: int = _MAX_LINE) -> dict`. `MAX_BROWSE_ANSWER = 64 << 20`. The server writes answers of any size; requests stay capped at `_MAX_LINE` (1 MiB). Paging keeps folder pages small, but a whole playlist and a page of titles with many streams can pass 1 MiB.

- [ ] **Step 1: Write the failing tests.**

```python
def test_movie_item_has_tag_streams_and_resume(): ...       # stub records setTitle, setYear, addVideoStream(hdrtype "hdr10"), setResumePoint(…)
def test_series_item_is_a_folder_with_counts(): ...
def test_song_item_uses_the_music_tag(): ...
def test_urls_of_folders_playlists_and_titles(): ...
def test_show_sets_content_and_sorts(): ...
def test_empty_listing_shows_one_line(): ...
def test_more_entry_opens_the_next_page(): ...              # next_start 200 -> last item "More …", folder, not playable, page_url + "?start=200", SpecialSort bottom; none when next_start is None
def test_play_all_fills_the_video_playlist_in_order(): ...
def test_play_all_queues_every_item_of_a_long_playlist(): ...   # 250 playable entries -> 250 queued
def test_refresh_after_stop_only_on_our_list(): ...         # FolderPath ours -> Container.Refresh once; foreign path -> none; video playing -> none
def test_large_answer_passes_ipc(): ...                     # handler returns 5 MiB JSON; request(max_answer=MAX_BROWSE_ANSWER) gets it whole
def test_requests_stay_capped(): ...
```
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(browse): show browse listings as kodi list items"`

### Task 5: Router: browse routes and root entries

**Files:**
- Modify: `jellybear/adapters/kodi/router.py`
- Test: `tests/adapters/test_router.py`

**Interfaces:**
- Consumes: Tasks 3–4; `ConnectionService.connections()` (non-leaving, R10); `connection_service.connection_label(conn, strings.text)` (R12: `"{server} ({user})"`, the server name alone without a user name).
- Produces:
  - `router.run(argv, handle, request=ipc.request, fallback=None, connections=None, ui=None, failures=None, browse=None, browse_choices=None)`. The two new parameters default lazily to `composition.build_browse_fallback` and `composition.read_browse_choices`; both arrive in Task 6, and tests inject fakes. `handle_action` takes the same two (for `play_all`). Browse URLs are routed before the play-URL `parse`. A bad one ends the directory with `endOfDirectory(handle, False)`, not with `_fail`'s `setResolvedUrl`.
    - `browse() -> BrowseService` (in-process fallback).
    - `browse_choices() -> Dict[str, Set[str]]`: non-leaving connection id to the library ids on BROWSE (an empty set for a connection without one).
  - `_listing(cid, path, start, request, browse, browse_choices) -> Optional[Listing]`:
    0. `cid` not in `browse_choices()` (unknown or leaving) -> None, one log line.
    1. IPC `{"op": "browse", "connection_id": cid, "path": path, "start": start}` with `timeout=30`, `max_answer=MAX_BROWSE_ANSWER`.
    2. On `IpcError` or an `"unknown op"` answer (a service without browse), the fallback in process.
    3. `"unknown connection"` or `"refused"` -> None and one log line; `"unreachable"` -> None and a notification. None shows the `empty` line.
  - Routes:
    - `browse/{cid}/{id}[?start=N]` -> `children/{id}` at N (default 0), shown with `page_url` = the URL without its query;
    - `playlists/{cid}` -> `playlists`;
    - `playlist/{cid}/{id}` -> `"Alle abspielen"` entry + `playlist/{id}`;
    - `?action=play_all&connection=…&playlist=…` -> `play_all` on the whole `playlist/{id}` listing.
  - `_root` follows B4. It keeps v0.2.1's behaviour: the M11 unusable line alone, setup on no connection, the error line read with `failures()` (a failing read leaves no line). A failing `browse_choices()` leaves out only the browse entries.

- [ ] **Step 1: Write the failing tests.**

```python
def test_root_lists_browse_libraries_playlists_then_setup(): ...   # error line first when failing; labels with connection when two connections
def test_root_survives_one_failing_connection(): ...
def test_root_keeps_the_unusable_line_alone(): ...                 # MappingUnusable -> only the M11 line, no browse request
def test_browse_route_lists_children(): ...
def test_browse_route_passes_start(): ...                          # "browse/c1/p?start=200" -> IPC start 200; "More …" points at ?start=400
def test_browse_falls_back_without_service(): ...                  # request raises IpcError -> fallback listing shown
def test_unknown_connection_shows_empty_list(): ...                # not in browse_choices (leaving) -> no IPC call; "unknown connection" answer -> same
def test_playlist_route_starts_with_play_all(): ...
def test_play_all_action_plays_the_playlist(): ...
def test_bad_browse_url_fails_quietly(): ...                       # "browse/x/../y", "?start=-1", "?start=x" -> endOfDirectory(False), no exception
def test_play_route_unchanged(): ...                               # v0.2.1 resolve path still works
```
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(browse): add browse folders and playlists to the add-on"`

### Task 6: Integration: dialog, strings, composition

**Shared files this task touches (and no other task):** `jellybear/app/connection_service.py`, `jellybear/composition.py`, `jellybear/strings.py`, `resources/language/resource.language.en_gb/strings.po`, `resources/language/resource.language.de_de/strings.po`, `plugin.video.jellybear/addon.xml` (description only), `tests/unit/test_addon_xml.py`.

**Files:**
- Test: `tests/unit/test_connection_service.py`, `tests/unit/test_composition.py`, `tests/unit/test_strings.py`, `tests/unit/test_addon_xml.py`

**Interfaces:**
- Produces:
  - `ConnectionService._library_dialog(conn, api, ignore)`:
    - a library of a synced type cycles Synchronisieren -> Durchsuchen -> Aus;
    - a library of `BROWSE_TYPES` that sync does not handle (mixed, and whatever `SYNCED_TYPES` lacks at merge time) cycles Durchsuchen <-> Aus, default Aus;
    - libraries of `HIDDEN_TYPES` are not listed;
    - the rest stay greyed as in v0.2.1 (`LIB_UNSUPPORTED`).
    - A library held by another connection stays greyed whatever its mode (7.3). `_save_choices` already counts BROWSE as taken (mode not OFF).
  - Strings (en/de, test_strings checks both):
    - 32240 `LIB_BROWSE` "Browse" / "Durchsuchen";
    - 32241 `BROWSE_PLAYLISTS` "Playlists" / "Playlists";
    - 32242 `BROWSE_PLAY_ALL` "Play all" / "Alle abspielen";
    - 32243 `BROWSE_EMPTY` "Nothing here" / "Hier ist nichts";
    - 32244 `BROWSE_UNREACHABLE` "{name}: server not reachable" / "{name}: Server nicht erreichbar";
    - 32245 `BROWSE_WITH_CONNECTION` "{name} ({connection})" / "{name} ({connection})";
    - 32246 `BROWSE_MORE` "More …" / "Mehr …".
    - `strings.browse_text(key: str, values: dict) -> str` maps `browse_view.TEXT` keys to them.
  - `composition`:
    - `build_service` makes one `BrowseService(sources, clock)`.
      - Its sources are built in `make_parts`, on the loop thread, before the sync-off early return: `JellyfinBrowseSource(JellyfinBrowse(make_client(own.server_url, own.verify_tls, own.device_id, token), own.user_id), conn.id, ArtUrls(conn.server_url, height, conn.verify_tls))`, with its own client (its own HTTP session) and stored by connection id. New parts replace the source and call `browse.drop(cid)`.
      - `sources(cid)` raises `KeyError` when `servers.connection(cid)` is None (removed) or no source was built. It reads no sqlite (IPC thread).
    - `handle(msg)` answers `op == "browse"` through `ipc_handler`, and clears the cache on `connections_changed` before passing that op on to `service.handle_ipc`.
    - `make_parts` hands the socket wrapped callbacks: `dataclasses.replace(callbacks, on_change=…, on_state=…)`. Each wrapper drops the connection's listings, then calls the original.
    - `PlaybackWorker(servers.server, mapping, signal, player, clock, pstate, listeners=[segments, BrowseRefresh(browse.drop)])`.
    - New: `build_browse_fallback(make_client=None) -> BrowseService` (plugin process): the stored connection read with the read-only helper, its token from `secrets.token(cid)`, the device id as `_api_of` picks it, and `ArtUrls(conn.server_url, _gui_height(), conn.verify_tls)`. `KeyError` for a connection not stored.
    - New: `read_browse_choices() -> Dict[str, Set[str]]`: `jellybear.db` through sqlite `file:…?mode=ro` (URI), `timeout=2`. Not `SqliteMappingStore`: its open migrates, which is a write. It covers connections not in meta `connections.replaced` (`LEAVING_KEY`), each with its `library_choice` rows of mode `browse`. A missing or busy file raises, and the router leaves the browse entries out.
  - `addon.xml`: the description (en/de) names browsing and playlists. The version and news stay 0.2.1 (P5).

- [ ] **Step 1: Write the failing tests.**

```python
def test_library_cycles_sync_browse_off(): ...           # FakeUi picks the movies library three times: SYNC -> BROWSE -> OFF
def test_mixed_library_offers_browse_only(): ...
def test_playlists_view_is_not_listed(): ...
def test_browse_choice_holds_the_library(): ...          # second connection to the same server sees it greyed "Schon über …"
def test_browse_op_answers_on_the_ipc_thread(monkeypatch): ...   # build_service with fakes: handle({"op": "browse", …}) returns a listing while the loop is busy
def test_browse_works_with_sync_off(monkeypatch): ...    # no Kodi video DB: make_parts still builds the browse source
def test_removed_connection_is_unknown_to_browse(monkeypatch): ...
def test_socket_change_drops_the_cache(monkeypatch): ...
def test_new_parts_drop_the_cache(monkeypatch): ...      # token renewed / certificate toggled -> new source, old listings gone
def test_connections_changed_clears_the_cache(monkeypatch): ...
def test_read_browse_choices_is_read_only(tmp_path): ...  # db file mtime and bytes unchanged, also for a schema-2 file; leaving connection left out
def test_browse_strings_in_both_languages(): ...
def test_description_names_browsing_and_playlists(): ... # replaces test_description_claims_no_browse_mode (behaviour changed)
```
- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS:** `.venv/bin/pytest -n auto -q`.
- [ ] **Step 5: Commit:** `git commit -m "feat(browse): offer durchsuchen for libraries and wire the browse service"`

### Task 7: kodi-dev end to end on Kodi 21 and 22, zip

**Files:**
- Modify: `tools/kdev_seed.py` (a library name may end in `=browse`, in `--add USER:LIB=browse,…` and in `seed()`'s tuples, so `seed_connection` takes it too; others stay SYNC)
- Create: `tests/kdev/browse_helpers.py`, `tests/kdev/test_e2e_browse.py`
- Test: `tests/unit/test_kdev_seed.py`

- [ ] **Step 1: Write the seed test and change the tool:**

```python
def test_seed_stores_browse_mode(tmp_path): ...   # --add "tester:Movies,Shows=browse" -> Movies SYNC, Shows BROWSE
```
- [ ] **Step 2: Write the e2e tests** (`@pytest.mark.kdev`). A session fixture in `browse_helpers.py` creates "Kdev Mix" (Kdev Alpha, Kdev Show S01E01) through `worker.jf` and deletes it at the end, so a re-seeded worker starts clean.

```python
def test_root_shows_browse_libraries_and_playlists(worker): ...   # Files.GetDirectory root: "Shows", "Music", "Playlists", setup last
def test_show_tree_down_to_episodes(worker): ...                  # browse/<cid>/<series> -> season; season -> 3 episodes in order with properties; no "More …" (under 200)
def test_series_properties_reach_kodi(worker): ...                # ListItem.Property(TotalEpisodes) == "3" in the GUI list
def test_episode_plays_and_reports(worker, kdev): ...             # Player.Open file=play URL from the listing; /Sessions shows it; seek 120; stop -> server position ~120; no row of ours in MyVideos for it
def test_list_refreshes_after_stop(worker, kdev): ...             # GUI on the season list; after stop the episode shows its resume point within 5 s
def test_play_all_from_a_playlist(worker, kdev): ...              # RunPlugin play_all -> Playlist.GetItems(1) has 2 entries, Kdev Alpha playing
def test_sync_to_browse_moves_the_library(worker, kdev): ...      # restart_kodi(edit=Movies SYNC -> BROWSE) -> no movie of ours in MyVideos; "Movies" in root
def test_no_database_written_while_browsing(worker): ...          # jellybear.db and MyVideos*.db bytes equal before and after a browse walk (no playback)
```
- [ ] **Step 3: Run on Kodi 21; expect PASS.** Seed with Kodi removed, start it, test:

```bash
docker rm -f kodi-dev-jellybear-2-kodi-1
.venv/bin/python tools/kdev_seed.py --instance jellybear-2 --add "tester:Movies,Shows=browse,Music=browse"
(cd /workspaces/kodi-dev && ./kdev -i jellybear-2 up)
KDEV_INSTANCE=jellybear-2 .venv/bin/pytest -m kdev -v tests/kdev/test_e2e_browse.py
```
- [ ] **Step 4: Run on Kodi 22; expect PASS:** the same on `jellybear22-2` (`KDEV_INSTANCE=jellybear22-2`), after Step 3 is done, never at the same time.
- [ ] **Step 5: Older e2e on both workers stay green:** one worker after the other, re-seed with `--add tester:Movies --add nopass:Shows` (Kodi container removed first) and run `tests/kdev/test_e2e.py tests/kdev/test_e2e_v02.py tests/kdev/test_e2e_v021.py`.
- [ ] **Step 6: Build:** `.venv/bin/python tools/build_zip.py` -> `dist/plugin.video.jellybear-0.2.1.zip` (P5: no version bump in this step).
- [ ] **Step 7: Commit:** `git commit -m "test(browse): run browse and playlists end to end on kodi 21 and 22"`
- [ ] **Step 8: Report** the owner-test steps and the known gaps for the merge (README is not changed in this plan). Paging past 200 is covered by unit tests only: the kdev libraries are smaller than one page.

---

## Settled for this plan

1. Browse listings come from the service's cache over IPC, one server page of 200 per folder view (P1), with the same code in the plugin process as fallback. Websocket events and stops drop a connection's entries; nothing is pre-fetched.
2. The tree is the server's folder tree (`parentId`, not recursive), in index-then-name order. No views of our own (genres, years, recently added): those are search and widget features, design non-goals.
3. Playlists are per connection, independent of the library modes: a user with only synced libraries also gets "Playlists". A playlist is listed whole, not paged.
4. After a stop, the browse list refreshes once (B6). That is the "wirkt sofort" for browse; a synced title gets its state through the library as before.
5. "Höchste Bitrate" and chapters in the skin contract (design 9 Schritt 3) are not in this plan.
6. Art is the server's image URL from `ArtUrls` (tag and width, no token); Kodi's texture cache keeps it (P2).

## Not settled

- Whether Kodi keeps its own resume state for a played plugin URL and shows it over ours in the list (P3). Task 7 checks it on both versions. If Kodi's state hides the server's, the list items set the resume point explicitly (they already do), and the report names any difference.

## Spec coverage (self-review record)

| Design section | Task(s) |
|---|---|
| 2 / 5 Durchsuchen: Bibliotheken durchgehen, Titel starten | 1–5, 7 |
| 5 / 9 Jellyfin-Playlists (Video, Musik) mit „Alle abspielen“ | 1, 3, 4, 5, 7 |
| 6.1 BrowseService | 3 |
| 7.3 eine Bibliothek je Server nur einmal, auch als Durchsuchen | 6 |
| 8 Bibliotheken-Dialog Synchronisieren / Durchsuchen / Aus | 6 |
| 9 Schritt 3 Listen mit Bibliotheks-Properties (JellyCon `53425ef`) | 2, 4, 7 |
| 9 Schritt 3 Browse-Cache im Service-Speicher, per Websocket invalidiert | 3, 6 |
| 2 Nicht-Ziele: keine Suche, kein Live-TV, keine Widgets | Global Constraints |
| 10 End to end Kodi 21 and 22 | 7 |

## Changed in execution

- B6 replaced: Jellybear sends no `Container.Refresh` after a stop. Kodi re-lists the plugin folder itself when it leaves the player and when a playlist moves on; `BrowseDrop` drops the connection's listings at our stop (after the stop report), so that re-list is fresh. Measured on Kodi 21 and 22 (Task 7). Our refresh was the only part of a "two concurrent busydialogs" crash window we owned.
- P3: playable entries with a runtime always set a resume point (0 when the server has none), else Kodi's own bookmark for the plugin URL shows.
