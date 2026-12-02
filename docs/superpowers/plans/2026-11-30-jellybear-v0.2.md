# Jellybear v0.2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build Jellybear v0.2 on top of v0.1. It adds the "Verbindungen verwalten" dialog for several connections, a context menu (Favorit, Metadaten aktualisieren) and an error line in the add-on root with a retry. It also closes the production gaps v0.1 left in its ledger.

**Architecture:**

- v0.1's layers stay: pure domain and app services against ports, adapters for Jellyfin, the Kodi DB, `jellybear.db`, secrets and Kodi.
- The plugin process runs the dialogs. It writes connections, choices and secrets, as v0.1's setup does. The service still owns every Kodi DB write and every row removal (R12). The plugin hands those over through IPC ops or the `connections.replaced` meta key.
- `jellybear.db` moves from schema 1 to 2 with a real migration.

**Tech Stack:**

- Python, 3.8 language level, run on 3.13/3.14 locally;
- Kodi `xbmc*` modules, stubbed for tests;
- `requests`, `websocket-client`, `sqlite3`, `pytest`;
- kodi-dev (`/workspaces/kodi-dev`), pools `jellybear` (Kodi 21) and `jellybear22` (Kodi 22).

**Spec:** `/dist/jellybear/docs/design.md` (binding). v0.2 covers the first part of section 9 "Schritt 2": the dialog "Verbindungen verwalten" with the rule from 7.3, the Kontextmenü and the Fehlerzeile im Add-on-Menü, plus v0.1 carry-overs. Music and music videos (the rest of Schritt 2) are not in v0.2; they get the next plan. Accumulated APIs and rulings: `/dist/jellybear/.superpowers/sdd/2026-11-29-jellybear-v0.1/global-constraints.md`. v0.1 ledger: `…/progress.md` in the same folder.

## Global Constraints

Kept from v0.1 unless marked **(changed in v0.2)** or **(new in v0.2)**.

- Add-on ID `plugin.video.jellybear` (final). Package `jellybear` under `plugin.video.jellybear/resources/lib/`.
- Kodi 21 (MyVideos131, MyMusic83) and the Kodi 22 family. 22.0a3 = MyVideos143/MyMusic84, 22.0rc2 = 150/84 (kodi-dev default), master = 151/85. **(changed in v0.2)** v0.2 still writes the video DB only.
- Jellyfin 12.x only, against its OpenAPI.
- Auth header: `Authorization: MediaBrowser Client="Jellybear", Device="…", DeviceId="…", Version="…", Token="…"`.
- URLs Kodi opens carry `ApiKey=`. Never `api_key`, `X-Emby-*` or `/emby` routes. **(new in v0.2)** User routes are the 12.x ones without `/Users/{id}/` in the path: `/UserFavoriteItems/{id}`, `/UserItems/{id}/UserData`, `/UserPlayedItems/{id}`, each with `userId` as a query parameter.
- HTTP playback only. No SMB/NFS path mode.
- Python 3.8 language level: `from __future__ import annotations`, `typing.Optional`/`List`. No `match`, no `str.removeprefix`, no `datetime.fromisoformat` for Jellyfin dates.
- Dependencies `script.module.requests` and `script.module.websocket` only. No `dateutil`, no `six`.
- Kodi DB path written for every item: `strFilename = plugin://plugin.video.jellybear/play/{connection_id}/{item_id}`.
- Coexistence (design 7.2):
  - Change or delete only rows in Jellybear's mapping. **(new in v0.2)** The one exception is rows under our own prefix whose connection id no longer exists (Task 7). They are ours by prefix.
  - Never reuse a foreign `path` row.
  - Shared lookup rows: reuse by name; delete only if `created_by_us` and unlinked; never rename or overwrite a foreign one. This includes their art (Task 10).
  - IDs via `INSERT` without an ID plus `cursor.lastrowid`. No `max(id)+1`, no `INSERT OR REPLACE` on shared tables.
  - `BEGIN IMMEDIATE`.
  - No `DELETE` without own IDs, no `VACUUM`, no journal switch, no texture-DB wipe, no `UpdateLibrary` without a path.
- Segment defaults: intro=button, recap=button, outro=button, preview=nothing, commercial=skip.
- **(changed in v0.2)** `settings.xml` keeps exactly the v0.1 ids (`connection.setup` first, the five `segments.*`, `library.rebuild`). `connection.setup` keeps its label "Verbindung einrichten …" (owner ruling) and opens "Verbindungen verwalten". Connections and libraries live only in that dialog (design 8). No other user-facing settings.
- **(changed in v0.2)** Setting up another server or user adds a connection; it no longer replaces the stored one (the v0.1 owner ruling is lifted). The add-on still starts the setup by itself when it is opened without a connection.
- **(new in v0.2)** `jellybear.db` changes only through numbered migrations in `adapters/mapping/store.py`. v0.2 is `schema_version` 2. Every migration step has a test that starts from a database made with the previous version's literal schema.
- **(new in v0.2)** Store and mapping writes stay on the service worker (R12). The plugin and context-menu processes write only `connection`, `library_choice`, `meta` and `secrets.json`, as v0.1's setup does. Kodi rows and item rows change only in the service.
- Every user-facing string goes through `strings.po` (en_gb, de_de). New ids are 32160–32199.
- Commits: Conventional Commits, all lowercase, imperative, subject only unless the why is not obvious. No attribution trailers.
- Plain `pytest` runs without Kodi. Tests marked `kdev` run only against kodi-dev (`pytest -m kdev`).

## Review Focus

1. **A connection is removed, or a library switched off, while video plays or while its long first sync runs.** Expect: the first sync stops at the next page or series. The removal waits until 5 s after the stop, then removes only that connection's rows; other connections and foreign rows are unchanged. Tests: Task 5, `test_removal_waits_for_playback_then_runs`; Task 6, `test_connections_changed_during_first_sync_interrupts_it`.
2. **Two dialogs pick the same library at the same time** (two Kodi profiles are not possible, but the settings dialog and the root's auto-setup can overlap, or a remove is still pending in the service). Expect: `set_choice` raises `ValueError` on save. The dialog keeps the library on Aus and says it is "Schon über ‹Verbindung› gewählt". No traceback, and the other choices are saved. Test: Task 4, `test_library_taken_meanwhile_stays_off_and_says_so`.
3. **The plugin process and the service open a v1 `jellybear.db` at the same moment after the update.** Expect: one of them migrates, the other waits on the lock and then sees version 2. No duplicate columns, no "newer than supported". Test: Task 1, `test_two_openers_migrate_once`.
4. **A resume reset is queued while the server was down, and the title is played on another client before the server comes back.** Expect: the later play wins and the queued reset is dropped, not sent over it. Test: Task 9, `test_queued_reset_dropped_when_played_elsewhere_later`.
5. **The same server and user are added again while their removal is still pending in the service** (service down, or video playing). Expect: the connection stays and its rows stay. It leaves `connections.replaced`, and nothing of it is removed. Test: Task 3, `test_adding_a_leaving_connection_again_keeps_it`.

---

## File Structure

New or changed files only (v0.1's layout otherwise stands):

```
plugin.video.jellybear/
  addon.xml                       version 0.2.0, kodi.context.item
  context.py                      new: context-menu entry, imports adapters.kodi.context_menu
  resources/language/*/strings.po 32160–32199; 32138/32139 removed
  resources/lib/jellybear/
    domain/model.py               + FailedItem, QueuedUserData
    ports/mapping_store.py        + schema-2 methods
    ports/media_server.py         + set_favorite, refresh, ancestor_ids
    ports/library_store.py        + own_connection_ids, rewrite_art, rewrite_actor_art
    ports/secrets.py              + ids
    adapters/mapping/store.py     migrations 1 -> 2
    adapters/jellyfin/api.py      new routes, None-answer guards
    adapters/jellyfin/artwork.py  + widths()
    adapters/jellyfin/websocket.py payload guards
    adapters/kodi_db/sql_video.py + art and prefix queries (SQL strings only)
    adapters/kodi_db/video_writer.py + the three LibraryTxn methods
    adapters/kodi/router.py       setup -> manage, error line, ?action=retry
    adapters/kodi/context_menu.py new: reads sys.listitem, runs ItemActions
    adapters/kodi/signal.py       scan stays pending when the call fails
    adapters/secrets/file_secrets.py corrupt file kept aside
    app/connection_service.py     manage(), add, remove, per-connection menu, libraries
    app/service_loop.py           leaving connections, gated removals, interrupt, timers
    app/sync_service.py           moved items, failures with names, refresh, queued skip
    app/userdata_service.py       queue and flush
    app/rebuild_service.py        remove_orphans, clear failures
    app/artwork_service.py        new: idle rewrite of art widths
    app/item_actions.py           new: favorite and refresh for one item
    composition.py                wiring of the above
tests/  unit/… adapters/… kdev/… fixtures/jellyfin/items_ancestors.json
tools/kdev_seed.py                --add USER[:LIB,…], repeatable
```

## Shared Types (added in Task 1, used from Task 7 on)

`jellybear/domain/model.py`, `@dataclass(frozen=True)`:

```python
FailedItem(ref: ItemRef, name: str, library_id: str, error: str, tries: int)
QueuedUserData(ref: ItemRef, played: Optional[bool], play_count: int, queued_at: datetime)
#   played None: only the resume point was reset; position is always 0 (a reset)
```

## Rulings that bind tasks

- R1 to R14 from v0.1 stand (global-constraints.md).
- V1: the meta key `connections.replaced` keeps its name and format (comma-separated ids). It now means "leaving": replaced in v0.1 data, removed in v0.2. In code the constant is `LEAVING_KEY` in `app/connection_service.py`. `ConnectionService.leaving() -> List[str]` replaces `replaced()`.
- V2: connection ids are 32 lowercase hex characters (`uuid4().hex`, as v0.1 makes them). Any id parser for paths uses `[0-9a-f]{32}`.
- V3: new IPC ops are `retry_failed` and `refresh_item` (`connection_id`, `item_id`). The service answers both at once with `{"ok": True}` and queues `Command("retry_failed")` and `Command("refresh", cid, item_id)`. The worker does the work.
- V4: "keeps failing" means `failed_item.tries >= 2` (`FAILED_SHOWN_TRIES = 2` in `domain/model.py`, next to `FailedItem`, so the plugin process reads it without the sync code).

---

### Task 1: jellybear.db schema 2 and the new mapping methods

**Files:**
- Modify: `jellybear/adapters/mapping/store.py`, `jellybear/ports/mapping_store.py`, `jellybear/domain/model.py`
- Test: `tests/adapters/test_mapping_migration.py` (new), `tests/adapters/test_mapping_store.py`

**Interfaces:**
- Consumes: v0.1 `SqliteMappingStore`.
- Produces:
  - `SCHEMA_VERSION = 2`. `_SCHEMA_V1` stays as it is, as the frozen schema 1. `_MIGRATIONS: Dict[int, str]` maps a target version to its SQL. `_MIGRATIONS[2]`:
    - `ALTER TABLE failed_item ADD COLUMN name TEXT NOT NULL DEFAULT ''`;
    - `ALTER TABLE failed_item ADD COLUMN library_id TEXT NOT NULL DEFAULT ''`;
    - `CREATE TABLE queued_user_data(connection_id TEXT NOT NULL, item_id TEXT NOT NULL, played INTEGER, play_count INTEGER NOT NULL DEFAULT 0, queued_at TEXT NOT NULL, PRIMARY KEY(connection_id, item_id))`;
    - `CREATE INDEX failed_item_library ON failed_item(connection_id, library_id)`.
  - `_migrate()`:
    1. Read the version without a lock.
    2. When it is below `SCHEMA_VERSION`: `BEGIN IMMEDIATE`, read the version again, and run every step above it in order, updating `meta.schema_version` per step, in that one transaction.
    3. A fresh file gets `_SCHEMA_V1` and then the steps, so every install runs the migration code.
    4. A newer version closes the handle before it raises `RuntimeError` (v0.1 minor).
  - New methods, also added to `MappingStore(Protocol)`:
    - `fail(ref, error: str, *, name: str = "", library_id: str = "")`: an empty name or library leaves a stored one unchanged;
    - `failed_items(connection_id: Optional[str] = None, min_tries: int = 1) -> List[FailedItem]`, ordered by rowid;
    - `clear_failures(connection_id: str, library_id: Optional[str] = None)`;
    - `unmapped_failures(connection_id: str, library_id: str) -> int`: failed items of the library with no `item_map` row;
    - `queue_user_data(ref, played: Optional[bool], play_count: int, queued_at: datetime)`: upsert, latest wins;
    - `queued_user_data(connection_id: str) -> List[QueuedUserData]`;
    - `drop_queued_user_data(ref)`;
    - `libraries_of(connection_id: str, item_ids: Sequence[str]) -> Dict[str, str]`: item id to library id, in chunks of 500 ids;
    - `items_after(cursor: Tuple[str, str], limit: int) -> List[Tuple[ItemRef, KodiRef]]`, ordered by `(connection_id, item_id)`. `("", "")` starts at the beginning;
    - `orphan_connection_ids() -> List[str]`: ids in `item_map`, `library_choice`, `watermark`, `sync_progress`, `failed_item` or `queued_user_data` that are not in `connection`.
  - `remove_connection(cid)` also deletes from `queued_user_data`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_v1_db_migrates_to_v2_keeping_rows(tmp_path):
    db = make_v1(tmp_path)  # executes the literal _SCHEMA_V1 and fills one row per table
    store = SqliteMappingStore(str(db))
    assert store.meta_get("schema_version") == "2"
    assert store.connections() == [CONN] and store.choices() == [CHOICE]
    assert store.get_item(REF) == (KREF, "etag1")
    assert store.failed_items() == [FailedItem(REF, "", "", "boom", 1)]
def test_fresh_db_runs_the_migration_path(tmp_path): ...   # columns of failed_item and queued_user_data exist; version "2"
def test_two_openers_migrate_once(tmp_path): ...           # two threads open the same v1 file through a Barrier; both see "2"; PRAGMA table_info(failed_item) lists name once
def test_newer_schema_closes_handle_and_raises(tmp_path): ...  # version 3 -> RuntimeError; the file can be opened for writing at once (no lingering lock)
def test_fail_keeps_name_and_library_and_counts_tries(tmp_path): ...  # fail(ref,"e1",name="Alpha",library_id="L"); fail(ref,"e2") -> FailedItem(ref,"Alpha","L","e2",2)
def test_failed_items_filters_by_min_tries(tmp_path): ...
def test_clear_failures_of_one_library(tmp_path): ...
def test_unmapped_failures_ignores_mapped_items(tmp_path): ...
def test_queued_user_data_latest_wins_and_drops(tmp_path): ...
def test_libraries_of_reads_only_the_given_ids(tmp_path): ... # 1200 ids, 3 mapped -> 3 entries
def test_items_after_pages_in_a_fixed_order(tmp_path): ...
def test_orphan_connection_ids(tmp_path): ...              # item_map rows of "c2" with no connection row -> ["c2"]
def test_remove_connection_also_drops_queued_user_data(tmp_path): ...
```

- [ ] **Step 2: Run them; expect FAIL:** `.venv/bin/pytest tests/adapters/test_mapping_migration.py tests/adapters/test_mapping_store.py -v`.
- [ ] **Step 3: Implement** the migration runner, the methods and the two dataclasses. `queued_at` is stored as UTC text like the watermark.
- [ ] **Step 4: Run the full suite; expect PASS:** `.venv/bin/pytest -q`.
- [ ] **Step 5: Commit:**

```bash
git commit -m "feat(mapping): migrate jellybear.db to schema 2"
```

### Task 2: Jellyfin API: favorite, refresh, ancestors and empty answers

**Files:**
- Modify: `jellybear/ports/media_server.py`, `jellybear/adapters/jellyfin/api.py`, `tools/record_jellyfin.py`, `tests/fakes.py` (`FakeMediaServer`)
- Create: `tests/fixtures/jellyfin/items_ancestors.json`, `user_favorite.json`
- Test: `tests/adapters/test_jellyfin_api.py`

**Interfaces:**
- Produces (on `MediaServer` and `JellyfinApi`):
  - `set_favorite(item_id: str, favorite: bool) -> None`: `POST` or `DELETE /UserFavoriteItems/{id}?userId=…`;
  - `refresh(item_id: str) -> None`: `POST /Items/{id}/Refresh` with params `metadataRefreshMode=FullRefresh`, `imageRefreshMode=FullRefresh`, `replaceAllMetadata=false`, `replaceAllImages=false`. These are the forks' "search for missing metadata". Jellyfin answers 403 for non-admins; that surfaces as `requests.HTTPError`;
  - `ancestor_ids(item_id: str) -> List[str]`: `GET /Items/{id}/Ancestors?userId=…`, the `Id` of each entry;
  - `FakeMediaServer`: `favorites: Set[str]`, `refreshed: List[str]`, `ancestors: Dict[str, List[str]]` (missing key: `[library_id of the item]`), `refuse_refresh: bool`.
- v0.1 minors closed here: every `answer.get(...)` in `api.py` reads from `(answer or {})`. `authenticate` and `quick_connect_finish` raise `ConnectionLost("unexpected answer")` instead of `KeyError` on a malformed body. `check_server` treats a non-dict body as `ServerTooOld("", "")`.

- [ ] **Step 1: Record the fixtures** from the e2e Jellyfin (pool `jellybear`): ancestors of "Kdev Alpha" and of an episode of "Kdev Show", and `/UserItems/{id}/UserData` after a favorite. Extend `tools/record_jellyfin.py` with these captures and scrub tokens as it does today.
- [ ] **Step 2: Write the failing tests.**

```python
def test_set_favorite_uses_the_12x_route(fake_session):
    api.set_favorite("m1", True);  assert fake_session.last == ("POST", "/UserFavoriteItems/m1", {"userId": UID})
    api.set_favorite("m1", False); assert fake_session.last[0:2] == ("DELETE", "/UserFavoriteItems/m1")
def test_refresh_asks_for_missing_metadata_only(fake_session): ...  # the four params above, exactly
def test_ancestors_contain_the_library_view_id(): ...   # fixture: the Movies view id from libraries.json is in ancestor_ids(alpha)
def test_empty_answers_give_empty_results(): ...         # 204 for libraries/items/episodes/seasons/id_etags -> [] / ([], 0) / {}
def test_malformed_auth_answer_is_connection_lost(): ...
def test_check_server_on_a_list_body_is_too_old(): ...
```

`test_ancestors_contain_the_library_view_id` pins the assumption that Task 8 builds on. If the recorded answer does not contain the `/UserViews` id, stop and report BLOCKED, not a workaround.
- [ ] **Step 3: Run; expect FAIL.**
- [ ] **Step 4: Implement.**
- [ ] **Step 5: Run the full suite; expect PASS.**
- [ ] **Step 6: Commit:** `git commit -m "feat(jellyfin): add favorite, refresh and ancestor calls"`

### Task 3: Manage connections: list, add, remove

**Files:**
- Modify: `jellybear/app/connection_service.py`, `jellybear/adapters/kodi/router.py`, `jellybear/strings.py`, both `strings.po`, `jellybear/adapters/jellyfin/discovery.py` (only if the parallel check needs a helper there)
- Test: `tests/unit/test_connection_service.py`, `tests/adapters/test_router.py`, `tests/unit/test_strings.py`

**Interfaces:**
- Consumes: v0.1 `ConnectionService`, `FakeUi`.
- Produces:
  - `LEAVING_KEY = "connections.replaced"` (V1). `REPLACED_KEY` is removed; `service_loop.py` imports `LEAVING_KEY`.
  - `ConnectionService.manage() -> bool`: the dialog "Verbindungen verwalten". It returns True when anything was stored, so the router sends `connections_changed`. Without a connection it runs `setup()` directly.
    - The loop is a `select` with heading MANAGE_HEADING. Options: one per connection not leaving, labelled `CONNECTION_LABEL` (`{server} ({user})`, or the server name alone when the user name is empty), then ADD_CONNECTION. Back ends the dialog.
    - Picking a connection calls `connection_menu(conn) -> bool` (Task 4 fills it). In this task it offers only REMOVE_CONNECTION.
  - `setup() -> Optional[Connection]`: v0.1's flow without `_confirm_replace`. A further connection is added. A connection with the same server and user updates the stored one (same id, as v0.1). If that id is in `leaving()`, it leaves the list (Review Focus 5).
  - `remove(connection_id: str) -> bool`:
    1. yes/no REMOVE_HEADING / REMOVE_TEXT (`{name}`), default no.
    2. On yes, set the connection's non-OFF choices to OFF, so another connection may take them at once.
    3. Append the id to `LEAVING_KEY`. Return True.
    The service removes rows, secrets and the mapping and logs out (Task 5). The plugin removes nothing itself, because Kodi rows belong to the service (R12).
  - `connections() -> List[Connection]`: stored connections minus the leaving ones.
  - Discovery (v0.1 minor): `_found` checks the found servers in parallel, one thread each, joined with a total deadline of 3 s. Servers without an answer by then are listed by name, as unreachable ones are today.
  - Router:
    - `?action=setup` calls `manage()`, then `connections_changed` when it returns True.
    - The root without a connection runs `setup()` (unchanged).
    - The root entry SETUP opens `?action=setup`.
  - Strings (en_gb / de_de):
    - 32160 MANAGE_HEADING "Manage connections" / "Verbindungen verwalten";
    - 32161 ADD_CONNECTION "Add connection" / "Verbindung hinzufügen";
    - 32166 REMOVE_CONNECTION "Remove connection" / "Verbindung entfernen";
    - 32167 REMOVE_TEXT "{name} will be removed. Its titles disappear from Kodi and Jellybear signs out of the server. Continue?" / "{name} wird entfernt. Ihre Titel verschwinden aus Kodi, und Jellybear meldet sich am Server ab. Fortfahren?";
    - REMOVE_HEADING reuses 32166.
    - 32003 SETUP_HELP is new text: "Add Jellyfin servers and users, pick their libraries, or remove a connection." / "Jellyfin-Server und Benutzer hinzufügen, ihre Bibliotheken wählen oder eine Verbindung entfernen."
    - 32138/32139 (replace) are removed from strings.py and both po files.

- [ ] **Step 1: Replace the v0.1 replace tests** (`test_setup_for_another_user_replaces_the_connection`, `test_declining_the_replacement_stores_nothing`, `test_a_connection_set_up_again_leaves_the_pending_replacements`) with:

```python
def test_setup_for_another_user_adds_a_second_connection(tmp_path): ...   # two connections stored, LEAVING_KEY empty, no yes/no asked
def test_adding_a_leaving_connection_again_keeps_it(tmp_path): ...       # c1 in LEAVING_KEY; setup with same server+user -> LEAVING_KEY "", c1 stored, its item_map untouched
def test_manage_without_connection_runs_setup(tmp_path): ...
def test_manage_lists_connections_without_leaving_ones(tmp_path): ...   # options == ["Srv (tester)", "Srv (nopass)", "Verbindung hinzufügen"] minus a leaving one
def test_remove_asks_first_and_marks_leaving(tmp_path): ...             # yes -> LEAVING_KEY "c2", c2 choices OFF, secrets of c2 still there (service removes), returns True
def test_remove_declined_changes_nothing(tmp_path): ...
def test_found_servers_are_checked_in_parallel(tmp_path): ...           # 3 servers whose check blocks 1 s each: setup lists them in under 2 s
def test_setup_action_opens_manage_and_tells_the_service(): ...         # router: manage() True -> request op connections_changed; False -> no request
```

- [ ] **Step 2: Run; expect FAIL:** `.venv/bin/pytest tests/unit/test_connection_service.py tests/adapters/test_router.py -v`.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.** `test_every_string_id_used_exists_in_both_languages` must stay green.
- [ ] **Step 5: Commit:**

```bash
git commit -m "feat(setup): manage several connections instead of replacing one" -m "Lifts the v0.1 ruling that a second setup replaces the stored connection."
```

### Task 4: Per-connection settings and the library dialog

**Files:**
- Modify: `jellybear/app/connection_service.py`, `jellybear/strings.py`, both `strings.po`
- Test: `tests/unit/test_connection_service.py`

**Interfaces:**
- Consumes: Task 3 `manage()`, `connection_menu(conn)`.
- Produces: `connection_menu(conn) -> bool`, a `select` with the heading `CONNECTION_LABEL` of the connection. Options in this order:
  1. `REMEMBER_LABEL` "Passwort merken: {state}" (`STATE_ON` "An" / `STATE_OFF` "Aus").
     - Turning on: yes/no REMEMBER_HEADING / REMEMBER_TEXT (the design 8 help text, 32123), then the hidden password input. Then `authenticate(conn.user_name, pw)` with a bare client.
     - On success with the same `user_id`, store the new token and the password.
     - On `AuthRejected`, show SIGN_IN_FAILED and stay off.
     - With another user id, show OTHER_USER_SIGNED_IN and store nothing.
     - Turning off calls `set_password(cid, None)`.
  2. `VERIFY_LABEL` "HTTPS-Zertifikat prüfen: {state}", only for `https://` addresses.
     - Turning off: yes/no CERT_HEADING / CERT_TEXT.
     - Turning on: `check_server` with `verify_tls=True`. On `CertificateRejected`, show CERT_HEADING / CERT_STILL_REJECTED and stay off. On `ConnectionLost`, show SERVER_UNREACHABLE.
     - A change saves the connection with the new `verify_tls`.
  3. LIBRARIES_ENTRY "Bibliotheken …" opens `libraries(conn) -> bool`.
  4. SIGN_IN_AGAIN "Neu anmelden" runs `_sign_in` against the stored address and `verify_tls`. The same user stores token and password (and `None` for Quick Connect). Another user gets OTHER_USER_SIGNED_IN.
  5. REMOVE_CONNECTION calls Task 3 `remove()`; True ends the menu.
  Each toggle stores at once. The menu returns True when anything was stored.
- `libraries(conn) -> bool` replaces v0.1 `_choose_libraries` for both setup and the menu:
  - The modes offered are Synchronisieren and Aus (see Settled 1). `Mode.BROWSE` rows, which no dialog writes in v0.2, show as LIB_OFF and are written back unchanged unless the user toggles them.
  - A library held by another connection of the same server is greyed out: LIB_HELD "Schon über {connection} gewählt" (unchanged).
  - A library whose `collection_type` is not in `SYNC_TYPES` is greyed out: LIB_UNSUPPORTED "{name}: kommt in einer späteren Version". It is saved OFF.
  - Defaults stay as in v0.1: movies and tvshows on Synchronisieren, Aus for a further connection to the same server (v0.1 ruling 22a).
  - Saving calls `set_choice` per library. A `ValueError` (taken meanwhile) saves that one as OFF, collects its name and shows one ok LIB_TAKEN "{name} wurde inzwischen über {connection} gewählt und bleibt hier aus." The other choices are saved.
- Strings:
  - 32162 REMEMBER_LABEL; 32163 VERIFY_LABEL; 32164 LIBRARIES_ENTRY;
  - 32165 SIGN_IN_AGAIN; 32168 STATE_ON; 32169 STATE_OFF;
  - 32170 OTHER_USER_SIGNED_IN "This is another user. Add it as its own connection with “Add connection”." / "Das ist ein anderer Benutzer. Füge ihn über „Verbindung hinzufügen“ als eigene Verbindung hinzu.";
  - 32171 CERT_STILL_REJECTED "The certificate is still not trusted. Checking stays off." / "Das Zertifikat ist weiterhin nicht vertrauenswürdig. Die Prüfung bleibt aus.";
  - 32172 LIB_UNSUPPORTED "{name}: coming in a later version" / "{name}: kommt in einer späteren Version";
  - 32173 LIB_TAKEN.

- [ ] **Step 1: Write the failing tests.**

```python
def test_remember_password_on_checks_and_stores_it(tmp_path): ...
def test_remember_password_wrong_password_stays_off(tmp_path): ...
def test_remember_password_off_forgets_it(tmp_path): ...
def test_certificate_switch_only_for_https(tmp_path): ...           # http connection: no VERIFY_LABEL option
def test_certificate_on_still_rejected_stays_off(tmp_path): ...
def test_certificate_off_asks_first(tmp_path): ...
def test_sign_in_again_as_the_same_user_stores_the_token(tmp_path): ...
def test_sign_in_again_as_another_user_stores_nothing(tmp_path): ...
def test_libraries_offer_sync_and_off_only(tmp_path): ...            # toggling cycles SYNC <-> OFF; no "Durchsuchen" label anywhere in the options
def test_unsupported_library_is_greyed_and_saved_off(tmp_path): ...  # a "music" library: index in disabled, choice OFF
def test_library_held_by_the_other_user_is_greyed(tmp_path): ...     # label contains "Schon über Srv (tester) gewählt"
def test_further_connection_to_the_same_server_defaults_off(tmp_path): ...
def test_library_taken_meanwhile_stays_off_and_says_so(tmp_path): ...  # GuardedMapping-style store: another connection takes lib-m between dialog and save
def test_browse_choice_is_kept_unless_toggled(tmp_path): ...
```

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(setup): add password, certificate, sign-in and library options per connection"`

### Task 5: Service: leaving connections, gated removals, selective reload

**Files:**
- Modify: `jellybear/app/service_loop.py`, `jellybear/composition.py`
- Test: `tests/unit/test_service_loop.py`

**Interfaces:**
- Consumes: Task 3 `LEAVING_KEY`; `gate.may_write_metadata`; `RebuildService.remove_connection(cid, server)`.
- Produces:
  - `_Runtime.leaving: bool`. A leaving connection gets no socket, no sync start, no buffer tick and no timers. It keeps its server, which `remove_connection` uses to log out.
  - `_remove_leaving() -> None` (renamed from `_remove_replaced`) and `_drop_unsynced(rt)` first check `gate.may_write_metadata(self._state())`. When that is False they set `self._removals_due = True` and return. `_timers` runs both again once the gate opens. The ledger parked this: "ungated deletions of `_drop_unsynced`/`_remove_replaced`".
  - `_reload()` rebuilds the parts of a connection only when its `Connection` changed or `token_of(cid)` differs from `rt.token`. Unchanged connections keep their socket. New ones are added and leaving ones marked.
    - Signature: `Service(..., token_of: Callable[[str], Optional[str]] = lambda cid: None)`;
    - `_Runtime.token: Optional[str]`;
    - composition passes `secrets.token`.
  - Socket identity (v0.1 minor 22b): `_Runtime.generation: int` grows on every `_rebuild_parts`. Socket callbacks send `Command("socket", cid, (generation, up))`. `_socket_state` drops a stale generation.

- [ ] **Step 1: Write the failing tests** (the `rig` fixture of test_service_loop.py; `rig.state` sets `KodiState`).

```python
def test_removal_waits_for_playback_then_runs(rig): ...        # video playing: connections_changed with c2 leaving -> no remove_connection call; stop + 5 s -> one call, LEAVING_KEY ""
def test_library_off_waits_for_playback(rig): ...
def test_leaving_connection_gets_no_sync_or_socket(rig): ...
def test_reload_keeps_unchanged_connections(rig): ...          # c1 unchanged, c2 added -> c1's socket not stopped, make_parts called once (for c2)
def test_reload_rebuilds_a_connection_with_a_new_token(rig): ...
def test_stale_socket_down_after_rebuild_is_ignored(rig): ...  # old generation (0, False) after rebuild -> rt.connected stays True
```

Update the v0.1 tests that use `connections.replaced` to the new names; their behaviour stays.
- [ ] **Step 2: Run; expect FAIL:** `.venv/bin/pytest tests/unit/test_service_loop.py -v`.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:**

```bash
git commit -m "fix(service): remove connections and libraries only when playback allows" -m "Editing one connection restarted every websocket; now only changed ones are rebuilt."
```

### Task 6: Service: a long first sync gives way to IPC work

**Files:**
- Modify: `jellybear/app/service_loop.py`, `jellybear/app/sync_service.py` (log text only)
- Test: `tests/unit/test_service_loop.py`

**Interfaces:**
- Consumes: v0.1 `_SyncClock`, `_pump`, `_drain(defer=True)`.
- Produces:
  - `_SyncClock.interrupt: bool`. `wait()` returns True while it is set, so the SyncService stops at its next abort check, as it does for Kodi's abort. A first sync keeps its page progress (R13 resumes it), and a catch-up stays pending.
  - `_pump` dispatches these Commands at once: `socket`, `restart`, `catch_up`. They only set flags or requests. It defers the others as in v0.1. A deferred `connections_changed`, `rebuild`, `refresh` or `retry_failed` also sets `interrupt`.
  - `cycle()` clears `interrupt` before `_drain()`. `Service.run`'s own abort check uses the real clock, so an interrupt never stops the service.
  - SyncService's `_Aborted` log line reads "catch-up (%s) stopped" (no "Kodi quits").
- Ledger item closed: "a long first sync blocks the loop (OnUpdate, IPC rebuild, second connection wait)". OnUpdate already runs inside `_pump` through the abort checks; this task adds the commands. A second connection still waits for the running first sync. Per-connection interleaving is left out (Settled 11).

- [ ] **Step 1: Write the failing tests.**

```python
def test_connections_changed_during_first_sync_interrupts_it(rig): ...   # first sync of 5 pages; command queued during page 2 -> sync stops after page 2, reload runs in the same cycle, next cycle resumes at page 3
def test_rebuild_during_first_sync_runs_after_the_page(rig): ...
def test_socket_state_during_first_sync_is_handled_at_once(rig): ...
def test_interrupt_does_not_stop_the_service(rig): ...
```

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "perf(service): let ipc commands interrupt a running first sync"`

### Task 7: Drift repair for rows of connections that no longer exist

**Files:**
- Modify: `jellybear/ports/library_store.py`, `jellybear/adapters/kodi_db/sql_video.py`, `jellybear/adapters/kodi_db/video_writer.py`, `jellybear/app/rebuild_service.py`, `jellybear/ports/secrets.py`, `jellybear/adapters/secrets/file_secrets.py`, `jellybear/app/service_loop.py`, `tests/fakes.py`
- Test: `tests/adapters/test_drift_repair.py`, `tests/adapters/test_coexistence.py`, `tests/unit/test_rebuild.py`, `tests/adapters/test_file_secrets.py`

**Interfaces:**
- Consumes: Task 1 `orphan_connection_ids()`, `remove_connection(cid)`; v0.1 `own_rows(cid)`.
- Produces:
  - `LibraryTxn.own_connection_ids() -> List[str]`: distinct connection ids in our play URLs (`files.strFilename LIKE 'plugin://plugin.video.jellybear/play/%'`) and our show paths (`path.strPath LIKE 'plugin://plugin.video.jellybear/%'`). They are parsed in Python with `[0-9a-f]{32}` (V2); the SQL goes in `sql_video.py`.
  - `Secrets.ids() -> List[str]`.
  - `RebuildService.remove_orphans(known: Set[str]) -> int`:
    1. One store transaction. For each id in `own_connection_ids()` that is not in `known`, remove `own_rows(id)` in `_ORDER` (children first), each in `tx.item`. An `ItemError` is logged and skipped.
    2. After the commit (R9), call `mapping.remove_connection(id)` for every id in `orphan_connection_ids()`, and `secrets.forget(id)` for every id in `secrets.ids()` not in `known`.
    3. Signal `batch_written` when rows were removed. Return the number of Kodi rows removed.
  - `Service.start()` calls it after `_remove_leaving()`, with `known` = all stored connection ids. Leaving ids count as known, since their own removal logs out. It shares the playback gate and `_removals_due` with Task 5.
- Ledger: "Ruling: rows of a connection id that no longer exists … v0.2 plan extends repair_drift to orphan connection prefixes".

- [ ] **Step 1: Write the failing tests** (Kodi 131 and 150 fixtures, as test_drift_repair.py does).

```python
def test_rows_of_an_unknown_connection_are_removed(kodi_db): ...  # write movie+show+episode for c1 and c2; remove_orphans({"c1"}) -> c2 rows gone, c1 rows intact
def test_orphan_removal_keeps_foreign_rows(kodi_db): ...          # in test_coexistence.py: hash of foreign rows equal before/after
def test_orphan_mapping_rows_and_secrets_go(tmp_path): ...
def test_own_connection_ids_reads_files_and_paths(kodi_db): ...
def test_start_removes_orphans_before_drift_repair(rig): ...      # order of calls on the fake rebuild: remove_orphans, then repair_drift per connection
```

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "fix(drift): remove the rows of connections that no longer exist"`

### Task 8: Catch-up: moved items, steady failures and lighter lookups

**Files:**
- Modify: `jellybear/app/sync_service.py`
- Test: `tests/unit/test_catch_up.py`, `tests/unit/test_apply_changes.py`

**Interfaces:**
- Consumes: Task 2 `ancestor_ids`; Task 1 `unmapped_failures`, `libraries_of`.
- Produces:
  - `_reconcile`: the confirm step keeps v0.1's fetch by id of the removal candidates. A fetched item counts as removed as well when it is outside the library: `_outside(library_id, raws) -> Set[str]`.
    - It calls `ancestor_ids` once per top item: the item itself, or its `SeriesId` for seasons and episodes. Results are cached for one reconcile.
    - The item is outside when `library_id` is not among the ancestors.
    - A library it moved into that is synced writes it on its own reconcile, in the same run or the next one.
    - Ledger: "an item moved into an unsynced library is no longer removed by catch-up … check ParentId/ancestors".
  - `_reconcile` compares `count(...) == len(local) + mapping.unmapped_failures(cid, library.id)`, so items that keep failing no longer force an id listing on every run (v0.1 minor 16).
  - `_resolve` and `_Libraries` read item libraries through `mapping.libraries_of(cid, ids)` (refs plus their `SeriesId`s), not `items_of` per synced library (v0.1 minor 15: whole-mapping reads per flush).

- [ ] **Step 1: Write the failing tests.**

```python
def test_item_moved_to_an_unsynced_library_is_removed(): ...   # m1 mapped in L1, listing of L1 lacks m1, fetch by id returns m1, ancestors(m1) = ["L9"] -> m1 removed
def test_episode_outside_follows_its_series_ancestors(): ...    # one ancestor call for the series, its 3 mapped episodes removed with it
def test_item_still_in_the_library_is_kept(): ...               # v0.1 behaviour: listing gap only
def test_steady_failures_do_not_force_an_id_listing(): ...      # count == mapped + 1 unmapped failure -> id_etags not called
def test_a_flush_does_not_read_the_whole_mapping(): ...         # GuardedMapping counts items_of calls during apply: 0
```

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "fix(sync): remove items that moved out of a synced library"`

### Task 9: Keep a resume reset made while the server is unreachable

**Files:**
- Modify: `jellybear/app/userdata_service.py`, `jellybear/app/sync_service.py`, `jellybear/app/service_loop.py`
- Test: `tests/unit/test_userdata_service.py`, `tests/unit/test_apply_changes.py`, `tests/unit/test_service_loop.py`

**Interfaces:**
- Consumes: Task 1 `queue_user_data`, `queued_user_data`, `drop_queued_user_data`.
- Produces:
  - `UserDataService._apply`: on `ConnectionLost`, `AuthRejected` or an HTTP status ≥ 500, it queues `(ref, played, play_count, now)` and still writes the local mapping state. A later catch-up then sees no difference, and the queue entry protects the item. 403/404 keep v0.1's fallback. Other errors are logged as before.
  - `UserDataService.flush_queued(connection_id: Optional[str] = None) -> int`: sends each queued entry and returns how many were sent.
    - It first reads `server.user_data(item_id)`. An entry whose server `LastPlayedDate` is later than `queued_at` is dropped and not sent (Review Focus 4).
    - It sends as `_apply` does. Success or a refusal drops the entry.
    - `ConnectionLost` stops the flush for that connection and keeps the rest.
  - `SyncService._apply_user_data` skips refs with a queued entry, so catch-up and websocket user data never bring back the old resume point while a reset waits.
  - Service: `_sync_start` calls `userdata.flush_queued(cid)` before the first sync or catch-up of a connection. `_timers` calls it every `KEPT_RETRY` (2 min) for connected connections, next to `flush_kept`.
- Ledger: "reset lost while server unreachable (next sync may restore old resume point) — known v0.1 limit".

- [ ] **Step 1: Write the failing tests.**

```python
def test_reset_while_server_down_is_queued(): ...
def test_queued_reset_is_sent_on_the_next_sync_start(rig): ...
def test_queued_reset_dropped_when_played_elsewhere_later(): ...
def test_catch_up_does_not_restore_a_queued_reset(): ...         # server user data position 120 for m1 with a queued entry -> no apply_user_data for m1
def test_queued_entries_survive_a_restart(tmp_path): ...          # new UserDataService on the same db file flushes them
def test_refused_queued_reset_uses_the_played_route_and_is_dropped(): ...
```

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "fix(userdata): keep play state changes the server did not get and send them later"`

### Task 10: Rewrite artwork sizes when the GUI resolution changes

**Files:**
- Create: `jellybear/app/artwork_service.py`
- Modify: `jellybear/adapters/jellyfin/artwork.py`, `jellybear/ports/library_store.py`, `jellybear/adapters/kodi_db/sql_video.py`, `jellybear/adapters/kodi_db/video_writer.py`, `jellybear/app/service_loop.py`, `jellybear/composition.py`, `tests/fakes.py`
- Test: `tests/unit/test_artwork_service.py` (new), `tests/adapters/test_video_writer_movies.py`, `tests/adapters/test_coexistence.py`, `tests/adapters/test_artwork.py`

**Interfaces:**
- Consumes: Task 1 `items_after`; meta key `art_key` (v0.1 `composition.ART_KEY`).
- Produces:
  - `ArtUrls.widths() -> Dict[str, int]` (kinds `poster`, `thumb`, `fanart`, `logo`).
  - `KIND_OF_ART = {"poster": "poster", "thumb": "thumb", "fanart": "fanart", "landscape": "thumb", "clearlogo": "logo", "banner": "logo"}` in `artwork.py`. For an actor row, `thumb` is `poster`, as `ArtUrls.person` does.
  - `LibraryTxn.rewrite_art(kref: KodiRef, widths: Dict[str, int]) -> int`: for the art rows of our movie, tvshow, season or episode, and of a set only when `is_ours("sets", …)`. It replaces `maxWidth=\d+` with the width of `KIND_OF_ART[type]` in URLs that contain `/Images/`. Other rows are left alone. It returns the rows changed.
  - `LibraryTxn.rewrite_actor_art(widths) -> int`: the same for `media_type='actor'` art of actors marked ours in `shared_row`. Foreign actors' art is never touched (7.2 rule 3).
  - `ArtworkService(store, mapping, art: ArtUrls, state: Callable[[], KodiState], batch: int = 100)`:
    - `due() -> bool`: True when the stored `art_key` differs from `art.key()`. A missing key is stored at once and is not due.
    - `step() -> bool`: one store transaction over the next `batch` items after `meta art_key.cursor` (`cid/item_id`).
      - When it reaches the end, it runs `rewrite_actor_art`, stores `art_key` and clears the cursor.
      - It returns True when that is done. It returns False and does nothing unless `gate.is_idle(state())`.
  - Service: `Service(..., artwork=None)`. `_timers` calls `artwork.step()` once per cycle while `artwork.due()` and sync is on. composition replaces `_check_art_key` with it.
- Design 7.7: "Ändert sich die GUI-Auflösung, schreibt Jellybear die URLs im Leerlauf um." The ledger parked this in 22b.

- [ ] **Step 1: Write the failing tests.**

```python
def test_rewrite_art_changes_only_the_width(kodi_db): ...         # poster ...maxWidth=400 -> 800 at gui 2160; tag and path unchanged
def test_rewrite_art_leaves_a_foreign_set_alone(kodi_db): ...
def test_rewrite_actor_art_only_for_our_actors(kodi_db): ...      # coexistence hash of foreign actors unchanged
def test_artwork_service_runs_only_while_idle(): ...
def test_artwork_service_resumes_at_its_cursor(): ...             # 250 items, batch 100: three steps, cursor between, art_key set after the third
def test_first_start_stores_the_key_without_work(): ...
def test_widths_follow_the_gui_height(): ...                      # 2160 -> poster 800, thumb 1280, fanart 3840, logo 1600
```

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(artwork): rewrite image sizes in idle time after a resolution change"`

### Task 11: Error line in the add-on root with a retry

**Files:**
- Modify: `jellybear/app/sync_service.py`, `jellybear/app/rebuild_service.py`, `jellybear/app/service_loop.py`, `jellybear/adapters/kodi/router.py`, `jellybear/composition.py`, `jellybear/strings.py`, both `strings.po`
- Test: `tests/unit/test_first_sync.py`, `tests/unit/test_rebuild.py`, `tests/unit/test_service_loop.py`, `tests/adapters/test_router.py`

**Interfaces:**
- Consumes: Task 1 `fail(..., name=, library_id=)`, `failed_items`, `clear_failures`; V3; V4.
- Produces:
  - SyncService records each failure with `name=_display_name(raw)` and `library_id`. `_display_name(raw) -> str` returns `"{SeriesName}: {Name}"` for episodes and seasons, else `Name`, else the id. `item.title` is used when the DTO succeeded and the store write failed.
  - `RebuildService.rebuild(cid, library_id)` calls `mapping.clear_failures(cid, library_id)`, so a rebuilt or switched-off library leaves no error line (v0.1 minor 19).
  - `SyncService.retry_failed() -> Tuple[int, int]`, (written, still failing). It is the v0.1 `_retry_failures({})` with a count and it does not check the gate itself. Service: `Command("retry_failed")` sets `_retry_due`. `_timers` runs `retry_failed` on each synced connection once `gate.may_write_metadata`. Then it notifies RETRY_DONE "{ok} Titel synchronisiert, {left} weiterhin nicht" through `ui.notify`, which is not modal.
  - `handle_ipc` answers `retry_failed` (V3).
  - Router:
    - `_root` lists the error line first when `failures()` (default `composition.read_failures()`, which reads `failed_items(min_tries=FAILED_SHOWN_TRIES)` in the plugin process) is not empty. The label is FAILED_LINE "{count} Titel lassen sich nicht synchronisieren – erneut versuchen", the URL is `ROOT + "?action=retry"` and `isFolder=False`. SETUP stays below it.
    - `?action=retry` shows yes/no FAILED_HEADING / FAILED_TEXT with up to 10 names, one per line, then FAILED_MORE "… und {count} weitere". Yes sends `retry_failed`. A service that is down gives ok SERVICE_DOWN.
  - Strings:
    - 32180 FAILED_LINE;
    - 32181 FAILED_HEADING "Not synced" / "Nicht synchronisiert";
    - 32182 FAILED_TEXT "{names}[CR][CR]Try again now?" / "{names}[CR][CR]Jetzt erneut versuchen?";
    - 32183 FAILED_MORE;
    - 32184 RETRY_DONE.

- [ ] **Step 1: Write the failing tests.**

```python
def test_failure_is_stored_with_name_and_library(): ...         # episode raw that fails DTO -> FailedItem name "Kdev Show: Pilot", library "lib-s"
def test_rebuild_clears_the_failures_of_its_library(): ...
def test_root_shows_the_error_line_first_when_items_keep_failing(): ...   # tries 2 -> line with "?action=retry"; tries 1 -> no line
def test_retry_action_lists_names_and_tells_the_service(): ...  # 12 names -> 10 lines + "… und 2 weitere"; yes -> op retry_failed
def test_retry_waits_for_playback_and_reports_the_result(rig): ...
```

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(menu): show items that keep failing in the add-on root with a retry"`

### Task 12: Context menu: favorite and metadata refresh

**Files:**
- Create: `plugin.video.jellybear/context.py`, `jellybear/adapters/kodi/context_menu.py`, `jellybear/app/item_actions.py`
- Modify: `plugin.video.jellybear/addon.xml`, `jellybear/app/sync_service.py`, `jellybear/app/service_loop.py`, `jellybear/composition.py`, `jellybear/strings.py`, both `strings.po`
- Test: `tests/unit/test_item_actions.py` (new), `tests/unit/test_addon_xml.py`, `tests/unit/test_first_sync.py`, `tests/unit/test_service_loop.py`, `tests/adapters/test_context_menu.py` (new)

**Interfaces:**
- Consumes: Task 2 `set_favorite`, `refresh`, `user_data`; V3; `ipc.request`.
- Produces:
  - `addon.xml`:

```xml
<extension point="kodi.context.item">
  <menu id="kodi.core.main">
    <item library="context.py">
      <label>32190</label>
      <visible>[String.StartsWith(ListItem.FileNameAndPath,plugin://plugin.video.jellybear/) | String.StartsWith(ListItem.Path,plugin://plugin.video.jellybear/)] + [String.IsEqual(ListItem.DBTYPE,movie) | String.IsEqual(ListItem.DBTYPE,tvshow) | String.IsEqual(ListItem.DBTYPE,season) | String.IsEqual(ListItem.DBTYPE,episode)]</visible>
    </item>
  </menu>
</extension>
```

  - `context.py` sets up `sys.path` and calls `jellybear.adapters.kodi.context_menu.run(sys.listitem)`. `context_menu.run(listitem)` reads `getVideoInfoTag().getMediaType()` and `getDbId()` and calls `composition.build_item_actions().menu(kodi_type, kodi_id)`. It never raises to Kodi.
  - `ItemActions(lookup: Callable[[str, int], Optional[ItemRef]], api_for: Callable[[str], MediaServer], ui: UiPort, request=ipc.request)` with `menu(kodi_type: str, kodi_id: int) -> None`:
    1. `lookup` (the mapping's `ref_for_kodi`). None gives notify NOT_OURS and no server call.
    2. `api.user_data(item_id).get("IsFavorite")` chooses FAVORITE_REMOVE or FAVORITE_ADD. The `select` heading is TITLE; the options are that and REFRESH.
    3. Favorite: `set_favorite(item_id, not current)`, then notify FAVORITE_ADDED or FAVORITE_REMOVED. Favorites live on the server only in v0.2 (Settled 5).
    4. Refresh: `api.refresh(item_id)` (a 403 is tolerated), then IPC `refresh_item`.
       - Notify REFRESH_STARTED when the server accepted it.
       - Notify REFRESH_LOCAL_ONLY when the server refused (403) and the service took the rewrite.
       - Show ok SERVICE_DOWN only when both failed.
    5. `ConnectionLost` gives ok SERVER_UNREACHABLE.
  - Service: `Command("refresh", cid, item_id)` goes into `_refresh_due: Set[ItemRef]`. `_timers` runs `SyncService.refresh(ref) -> bool` for each once `gate.may_write_metadata`.
  - `SyncService.refresh(ref) -> bool`:
    - It fetches the item by id and writes it with `force=True`, which skips the etag check. A series is written with its seasons and episodes through `_write_series(..., force=True)`.
    - It signals `batch_written`. It returns False when the item is not mapped.
    - `_write(raws, library_id, then, *, force: bool = False)` and `_write_series(raw, library_id, then, *, force: bool = False)` gain the flag.
    - The server's own refresh arrives later through `LibraryChanged`, as any change does.
  - Strings:
    - 32190 CONTEXT_LABEL "Jellybear …";
    - 32191 FAVORITE_ADD "Add to favourites" / "Zu Favoriten hinzufügen";
    - 32192 FAVORITE_REMOVE "Remove from favourites" / "Aus Favoriten entfernen";
    - 32193 REFRESH "Refresh metadata" / "Metadaten aktualisieren";
    - 32194 FAVORITE_ADDED "Added to favourites" / "Zu Favoriten hinzugefügt";
    - 32195 FAVORITE_REMOVED "Removed from favourites" / "Aus Favoriten entfernt";
    - 32196 REFRESH_STARTED "Metadata is being refreshed" / "Metadaten werden aktualisiert";
    - 32197 REFRESH_LOCAL_ONLY "Reloaded from the server; only an admin can make the server search again" / "Neu vom Server geladen; nur ein Admin kann den Server neu suchen lassen";
    - 32198 NOT_OURS "Not a Jellybear title" / "Kein Titel von Jellybear".

- [ ] **Step 1: Write the failing tests.**

```python
def test_context_on_foreign_item_does_nothing(): ...           # lookup None -> notify NOT_OURS, FakeMediaServer has no calls
def test_favorite_label_follows_the_server_state(): ...
def test_favorite_toggles_on_the_server(): ...
def test_refresh_asks_server_and_service(): ...                # refreshed == ["m1"], request op refresh_item with ids
def test_refresh_refused_by_server_still_rewrites_locally(): ...
def test_refresh_rewrites_an_unchanged_etag(): ...             # SyncService.refresh writes although the etag matches
def test_refresh_of_a_series_writes_its_episodes(): ...
def test_refresh_waits_for_playback(rig): ...
def test_addon_xml_has_the_context_item(): ...                 # point kodi.context.item, library context.py, label 32190
def test_context_menu_reads_type_and_id_from_the_listitem(): ...  # stub ListItem with VideoInfoTag("movie", 7)
```

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.** Add `getVideoInfoTag().getMediaType()`/`getDbId()` to the `xbmcgui.ListItem` stub if missing.
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(context): add favorite and metadata refresh to the context menu"`

### Task 13: Hardening: secrets file, websocket payloads, refresh signal

**Files:**
- Modify: `jellybear/adapters/secrets/file_secrets.py`, `jellybear/adapters/jellyfin/websocket.py`, `jellybear/adapters/kodi/signal.py`
- Test: `tests/adapters/test_file_secrets.py`, `tests/adapters/test_websocket.py`, `tests/adapters/test_kodi_signal.py`

**Interfaces:**
- Produces (v0.1 deferred minors that matter once several connections write secrets and run sockets):
  - `FileSecrets`: an unreadable or badly shaped `secrets.json` is renamed to `secrets.json.bad` (replacing an older `.bad`) before the next write. The tokens stay recoverable by hand and the add-on goes on with an empty set, as v0.1 does (v0.1 minor 4). `set_password(unknown, None)` writes nothing.
  - `ServerSocket._on_message` and the two handlers ignore a non-dict `Data`, a non-list `ItemsAdded`/`ItemsUpdated`/`ItemsRemoved`/`UserDataList` and non-dict entries. They log at debug level and never raise into websocket-client (v0.1 minor 17).
  - `KodiJsonRpcSignal._scan` sets `_pending = False` only after `VideoLibrary.Scan` returned. A `RuntimeError` keeps it pending for the next `tick()` (v0.1 minor 13).

- [ ] **Step 1: Write the failing tests.**

```python
def test_corrupt_secrets_file_is_kept_aside_before_writing(tmp_path): ...
def test_forgetting_an_unknown_password_writes_nothing(tmp_path): ...
def test_odd_websocket_payloads_are_ignored(): ...   # Data=[...], ItemsAdded="x", UserDataList=[1, None] -> no exception, no change
def test_failed_scan_stays_pending(monkeypatch): ...
```

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "fix: keep a corrupt secrets file, ignore odd websocket payloads, retry a failed refresh signal"`

### Task 14: kodi-dev end to end on Kodi 21 and 22, zip 0.2.0, README

**Files:**
- Modify: `plugin.video.jellybear/addon.xml` (version 0.2.0, description), `resources/lib/jellybear/__init__.py` (`__version__ = "0.2.0"`), `tools/kdev_seed.py`, `tests/kdev/kdev_helpers.py`, `tests/kdev/test_e2e.py`, `tests/unit/test_addon_xml.py`, `README.md`
- Create: `tests/kdev/test_e2e_v02.py`

**Interfaces:**
- Consumes: everything.
- Produces:
  - `tools/kdev_seed.py --instance NAME [--add USER[:LIB,LIB…]]…`:
    - `--add` can be repeated. With none it seeds `tester:Movies,Shows` as before.
    - Each `--add` is one connection on the worker's Jellyfin. Libraries not listed are Aus.
    - It fails with a message on a non-2xx answer (v0.1 minor 23: no raise_for_status).
  - `kdev_helpers.pick_in_dialog(worker, label: str, timeout: float = 10)`: reads the focused select dialog's items through `XBMC.GetInfoLabels` (`Container(3).ListItem(n).Label`), moves with `Input.Down` to the first label that contains `label` and presses `Input.Select`. `kdev_helpers.confirm_yes(worker)`.
  - addon.xml description (en/de): it syncs movies and shows of one or more Jellyfin servers and users.

- [ ] **Step 1: Re-seed both pools** (Kodi removed, not only stopped, as the README says): `.venv/bin/python tools/kdev_seed.py --instance jellybear-0 --add tester:Movies --add nopass:Shows`, then `./kdev -i jellybear-0 up`. Do the same for `jellybear22-0`. The v0.1 tests that need Shows from `tester` read the episode owner from the seed; adjust `test_e2e.py` where it assumes one connection. Its 8 tests must stay green.
- [ ] **Step 2: Write the e2e tests** (`@pytest.mark.kdev`).

```python
def test_two_connections_sync_side_by_side(worker): ...        # movies' files carry the tester connection id, episodes' files the nopass id; no title twice
def test_v1_profile_is_migrated(worker, kdev): ...              # restart_kodi(edit=drop queued_user_data, the index and the two failed_item columns, schema_version 1) -> schema_version 2 after start, items intact
def test_remove_connection_from_the_manage_dialog(worker, kdev): ...  # RunPlugin ?action=setup; pick "nopass"; pick "Verbindung entfernen"; yes -> episodes gone within 30 s, movies intact, connection and secrets entry gone
def test_orphan_connection_rows_removed_at_start(worker, kdev): ...   # seed nopass:Shows again; restart_kodi(edit=delete its connection row) -> its episodes gone after start
def test_context_menu_favorite_reaches_server(worker, kdev): ...      # ContextMenu on Kdev Alpha, "Jellybear …", "Zu Favoriten hinzufügen" -> UserData IsFavorite true within 5 s; then back to false
def test_context_menu_refresh_rewrites_the_title(worker, kdev): ...   # SetMovieDetails title "Local"; context "Metadaten aktualisieren" -> title "Kdev Alpha" within 15 s
def test_error_line_and_retry(worker, kdev): ...                # restart_kodi(edit=insert failed_item for Kdev Beta, tries 3, after dropping its item_map row); Files.GetDirectory root has the line; RunPlugin ?action=retry, yes -> failed_item empty within 20 s, Kdev Beta present
def test_reset_while_server_down_is_sent_later(worker, kdev): ...     # fault: Jellyfin unreachable; reset resume from menu; fault cleared -> server position 0 within 150 s
def test_artwork_widths_rewritten_in_idle(worker, kdev): ...    # restart_kodi(edit=art_key "p1-t1-f1-l1", art urls maxWidth=1); ActivateScreensaver -> urls back to the GUI widths within 60 s
```

  The context-menu tests also confirm the `visible` condition on Kodi 21 and 22 for a movie and an episode. If it fails for a type, record that in README "Known gaps" and fix the condition before the release.
- [ ] **Step 3: Run on both workers; expect PASS:** `KDEV_INSTANCE=jellybear-0 .venv/bin/pytest -m kdev -v`, then `KDEV_INSTANCE=jellybear22-0 …`. Also `.venv/bin/pytest -q` (unit).
- [ ] **Step 4: Bump the version** to 0.2.0 in `addon.xml` and `jellybear.__version__`; update `test_addon_id_version_and_imports`. Build: `.venv/bin/python tools/build_zip.py`. Expect `dist/plugin.video.jellybear-0.2.0.zip`, with `context.py` inside and no `__pycache__`.
- [ ] **Step 5: Update `README.md`:**
  - The intro names several connections.
  - Replace the "Owner test of v0.1" section with "Owner test of v0.2". Update from the 0.1 zip and check the library stays and the connection is kept (migration). Add a second user of the same server and give it a library. Use the context menu on a movie. Remove the second connection.
  - Known gaps:
    - Remove "Setting up another server or user replaces the connection …", "Resetting a resume point … while the server is unreachable is not kept" and "Artwork URLs keep the size …".
    - Add "Going back to 0.1 needs `jellybear.db` deleted (0.1 cannot read schema 2)".
    - Add "Favourites are kept on the server only; Kodi shows no favourite mark yet".
    - Add "Durchsuchen (browse) comes with the next steps".
    - Add "Music and music videos come with the next version".
  - The kdev seed command is the new one.
- [ ] **Step 6: Commit:**

```bash
git add -A && git commit -m "test: run jellybear 0.2 end to end in kodi-dev and document the owner test"
```

---

## Settled for this plan

1. Settled for this plan: "Durchsuchen" is stored but not offered. The model, store and the rule from 7.3 keep `Mode.BROWSE` (it holds a library like Sync). The dialog cycles only Synchronisieren and Aus, and a stored browse row is kept unless toggled. Why: an option that behaves as Aus breaks "Was geht, wirkt sofort" and "Jede Option ist für normale Nutzer verständlich". Step 3 only has to add the label to the cycle.
2. Settled for this plan: libraries of types v0.2 does not sync (music, music videos, mixed, others) are listed greyed out with "kommt in einer späteren Version" and saved Aus. v0.1 let them be set to Synchronisieren, and then nothing happened.
3. Settled for this plan: the per-connection menu has "Neu anmelden" in addition to the elements in design 8. Why: after "‹Verbindung›: bitte neu anmelden" (7.8), a Quick Connect connection otherwise has no way back except adding it again.
4. Settled for this plan: "Verbindung entfernen" runs in two halves. The dialog asks, sets the connection's choices to Aus and marks it leaving in `connections.replaced` (V1). The service then removes the Kodi rows, mapping and secrets and calls `POST /Sessions/Logout`, gated by playback. With the service down, it happens at the next start. Adding the same server and user again before that keeps the connection.
5. Settled for this plan: the context menu is one entry, "Jellybear …", which opens a list: Zu Favoriten hinzufügen / Aus Favoriten entfernen, then Metadaten aktualisieren. The entry is visible for movie, tvshow, season and episode under our plugin path. The favorite lives on the server only; Kodi's library has no favourite field, and writing a "Favorites" tag (as jellyfin-kodi does) is left for later.
6. Settled for this plan: "Metadaten aktualisieren" asks the server for a refresh (FullRefresh without replacing, like both forks) and rewrites the Kodi rows from the server at once, ignoring the etag. A 403 for non-admins still gives the local rewrite.
7. Settled for this plan: the error line shows items with `tries >= 2` (V4) as one line at the top of the add-on root. Selecting it lists up to 10 titles in a yes/no and retries all of them through the service. The result comes as a notification.
8. Settled for this plan: schema 2 adds `failed_item.name`, `failed_item.library_id` and the table `queued_user_data`. A fresh database is made as schema 1 and then migrated, so the migration runs on every install. Downgrading to 0.1 needs the file deleted (README).
9. Settled for this plan: play-state changes the server did not get (unreachable, 401, 5xx) are queued in `jellybear.db`, so they survive a restart. They are sent before each sync start and every 2 min. A queued entry is dropped when the server shows a later `LastPlayedDate`. Catch-up does not overwrite an item with a queued entry.
10. Settled for this plan: an item counts as moved out of a library when `/Items/{id}/Ancestors` lacks the library id, checked only for removal candidates the server still returns. Seasons and episodes follow their series. The library it moved into syncs it on its own reconcile.
11. Settled for this plan: a running first sync stops at its next page or series when `connections_changed`, `rebuild`, `refresh` or `retry_failed` arrives, and resumes afterwards (R13). Socket state and catch-up requests are handled during the sync. Interleaving two connections' first syncs is left out: it costs a scheduler for a one-time wait.
12. Settled for this plan: artwork sizes are rewritten in place in SQL (`maxWidth` per art type) for our rows and our actors only. This happens only while Kodi is idle, 100 items per loop cycle, with a cursor in `meta`. There is no refetch from the server.
13. Settled for this plan: rows under our prefix whose connection id is not stored are removed at service start, with their leftover mapping rows and secrets. Leaving connections count as known.
14. Settled for this plan: e2e covers multiple connections with a seeded second user (`nopass` on Shows) and drives only select and yes/no dialogs through the GUI (remove, retry, context menu). The add flow with text input stays in unit tests with `FakeUi`.
15. Settled for this plan: the deferred v0.1 minors taken in are:
    - API None answers and malformed auth answers (Task 2);
    - parallel server checks in discovery (Task 3);
    - stale socket events after a rebuild (Task 5);
    - steady failures forcing id listings, and whole-mapping reads per flush (Task 8);
    - stale failures after a rebuild (Task 11);
    - corrupt secrets overwritten, odd websocket payloads, a lost refresh signal (Task 13);
    - newer-schema handle left open (Task 1);
    - kdev_seed without raise_for_status (Task 14).

    Left out as cosmetic or as accepted limits:
    - log and layering nits;
    - tautological or weak tests;
    - QC cancel latency;
    - IPC connection cap;
    - echo pruning;
    - rating coercion and YouTube trailer hosts;
    - implicit seasons outside the mapping;
    - same-named sets on one server;
    - kept stop reports in memory, as in the fork.

## Not settled

- The Jellyfin answer of `/Items/{id}/Ancestors` is assumed to contain the `/UserViews` id of the library. Task 2 records it and pins it with `test_ancestors_contain_the_library_view_id`; if it does not hold, Task 8 is blocked and needs a new rule.
- The context-menu `visible` condition (`ListItem.FileNameAndPath` / `ListItem.Path` under our prefix) is unconfirmed in real Kodi for seasons and tvshows. Task 14 checks movie and episode on Kodi 21 and 22 and records any gap.

## Spec coverage (self-review record)

| Design section | Task(s) |
|---|---|
| 5 Verbindungen: several, server plus user | 3, 4, 5 |
| 5 / 7.3 a library once per server, greyed "Schon über ‹Verbindung› gewählt" | 4 (dialog), v0.1 store rule |
| 5 Zugangsdaten: Passwort merken per connection, default on | 4 (toggle), v0.1 setup default |
| 5 / 7.8 Zertifikat-Schalter per connection | 4 |
| 7.8 Entfernen: secrets, mapping, own Kodi rows, logout | 3 (dialog), 5 (service) |
| 8 Verbindungen verwalten, Bibliotheken dialog, defaults, further connection Aus | 3, 4 |
| 8 `connection.setup` first, opens the dialog; auto-setup without connection | 3 |
| 8 Durchsuchen (step 3) | Settled 1 |
| 7.4 Anzeige: item errors as a line in the add-on menu from step 2 | 11 |
| 7.4 Gate: no deletions while video plays | 5 |
| 7.2 rule 8 drift check, own rows only | 7 |
| 7.6 Resume-Reset sofort, also after an outage | 9 |
| 7.7 artwork rewrite after a GUI resolution change | 10 |
| 9 Schritt 2 Kontextmenü: Favorit, Metadaten aktualisieren | 12 |
| 9 Schritt 2 Musik, Musikvideos | next plan (not v0.2) |
| 10 Koexistenz tests: Verbindung entfernen, orphan removal, art rewrite | 7, 10; v0.1 suite for remove |
| 10 Mapping migrations | 1 |
| 10 End to end on Kodi 21 and 22 | 14 |
