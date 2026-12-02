# Jellybear v0.1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build Jellybear v0.1. It syncs the movies and TV shows of one Jellyfin 12.x connection into the Kodi 21/22 library and plays them over HTTP. It reports playback and keeps watched/resume state in sync in both directions right away. It publishes media segments to the skin and never touches rows it did not create.

**Architecture:**

- **Domain and application services:** pure Python, written against ports (Protocols).
- **Adapters:** they implement the ports for the Jellyfin HTTP/websocket API, the Kodi SQLite databases, Jellybear's own SQLite DB, a secrets file and the Kodi player/monitor/JSON-RPC/UI.
- **Processes:** a long-running service does all the work. A thin plugin entry point resolves playback through the service over a local socket.

**Tech Stack:**

- Python, 3.8 language level, run on 3.13/3.14 locally;
- Kodi `xbmc*` modules, stubbed for tests;
- `requests`, `websocket-client`, `sqlite3`, `pytest`;
- kodi-dev (`/workspaces/kodi-dev`) for integration.

**Spec:** `/dist/jellybear/docs/design.md`. Background and code references: `/dist/jellybear/docs/evaluation.md`.

## Global Constraints

- Add-on ID `plugin.video.jellybear` (final). Package `jellybear` under `plugin.video.jellybear/resources/lib/`.
- Kodi 21 (MyVideos131, MyMusic83) and the Kodi 22 family. 22.0a3 = MyVideos143/MyMusic84, 22.0rc2 = 150/84 (kodi-dev default), master = 151/85. v0.1 writes the video DB only.
- Jellyfin 12.x only, against its OpenAPI.
- Auth header: `Authorization: MediaBrowser Client="Jellybear", Device="…", DeviceId="…", Version="…", Token="…"`.
- URLs Kodi opens carry `ApiKey=`. Never `api_key`, `X-Emby-*` or `/emby` routes.
- HTTP playback only. No SMB/NFS path mode.
- Python 3.8 language level: `from __future__ import annotations`, `typing.Optional`/`List`. No `match`, no `str.removeprefix`, no `datetime.fromisoformat` for Jellyfin dates.
- Dependencies `script.module.requests` and `script.module.websocket` only. No `dateutil`, no `six`.
- Kodi DB path written for every item: `strFilename = plugin://plugin.video.jellybear/play/{connection_id}/{item_id}`. This is the full URL in the filename, as jellyfin-kodi does.
- Coexistence (design 7.2):
  - Change or delete only rows in Jellybear's mapping.
  - Never reuse a foreign `path` row.
  - Shared lookup rows: reuse by name; delete only if `created_by_us` and unlinked; never rename or overwrite a foreign one.
  - IDs via `INSERT` without an ID plus `cursor.lastrowid`. No `max(id)+1`, no `INSERT OR REPLACE` on shared tables.
  - `BEGIN IMMEDIATE`.
  - No `DELETE` without own IDs, no `VACUUM`, no journal switch, no texture-DB wipe, no `UpdateLibrary` without a path.
- Segment defaults: intro=button, recap=button, outro=button, preview=nothing, commercial=skip.
- Option set exactly as design 8 for v0.1. No other user-facing settings.
- Every user-facing string goes through `strings.po` (en_gb, de_de).
- Commits: Conventional Commits, all lowercase, imperative, subject only unless the why is not obvious. No attribution trailers.
- Plain `pytest` runs without Kodi. Tests marked `kdev` run only against kodi-dev (`pytest -m kdev`).

## Review Focus

1. **Kodi holds the DB lock while Jellybear writes** (Kodi saving a bookmark, a scan). Expect: the write waits and retries. Items are not marked failed and the batch is not lost. Test: Task 9, `test_busy_database_is_retried_not_failed`.
2. **Server drops or Kodi quits in the middle of a first sync.** Expect: nothing already written is removed. The watermark does not advance. The next start resumes at the last finished page. Test: Task 14, `test_interrupted_first_sync_resumes_and_keeps_written_items`.
3. **Items with sparse or odd metadata:** no year, no images, no overview, `PremiereDate` with 7 fraction digits and `Z`, no `RunTimeTicks`. Expect: the item is written with empty fields. Test: Task 7, `test_sparse_item_maps_without_errors`.
4. **Non-ASCII and quotes in titles, people and sets** (`Amélie`, `L'Arnacoeur`, `"Weird" Al`, emoji). Expect: stored and shown unchanged; the play path still parses. Tests: Task 9, `test_unicode_and_quotes_round_trip`; Task 18, `test_router_parses_ids_only`.
5. **The websocket flaps or the server restarts several times in a row.** Expect: catch-ups don't run in parallel. Requests during a running catch-up fold into one follow-up run. Test: Task 16, `test_catch_up_is_single_flight`.

---

## File Structure

```
/dist/jellybear/
  .gitignore  pyproject.toml  requirements-dev.txt  README.md
  docs/ (exists)
  tools/
    make_kodi_fixture.py      schema-only copy of a Kodi DB
    record_jellyfin.py        record API answers from kodi-dev's Jellyfin
    build_zip.py              installable zip
    kdev_seed.py              write a signed-in Jellybear profile into a kodi-dev worker
  plugin.video.jellybear/
    addon.xml  default.py  service.py  icon.png
    resources/settings.xml
    resources/language/resource.language.en_gb/strings.po
    resources/language/resource.language.de_de/strings.po
    resources/lib/jellybear/
      __init__.py  log.py  composition.py
      domain/   model.py  choice.py  dates.py  events.py  gate.py  sync_plan.py
                reporting.py  segments.py  errors.py
      ports/    media_server.py  library_store.py  mapping_store.py  kodi_signal.py
                player.py  ui.py  settings.py  secrets.py  clock.py
      app/      connection_service.py  sync_service.py  event_buffer.py
                playback_service.py  segment_service.py  userdata_service.py
                rebuild_service.py
      adapters/
        jellyfin/  client.py  auth.py  api.py  dto.py  artwork.py  websocket.py
                   discovery.py  device_profile.py
        kodi_db/   locate.py  schema.py  sql_video.py  video_writer.py  shared_rows.py
        mapping/   store.py
        secrets/   file_secrets.py
        kodi/      jsonrpc.py  signal.py  player.py  monitor.py  settings.py  ui.py
                   skin_contract.py  router.py  ipc.py
  tests/
    conftest.py
    stubs/ xbmc.py xbmcgui.py xbmcaddon.py xbmcvfs.py xbmcplugin.py
    fixtures/kodi_db/  MyVideos131.db  MyVideos150.db
    fixtures/jellyfin/ *.json
    unit/ …  adapters/ …  kdev/ …
```

Responsibilities follow design 6.2. One rule beyond it: `adapters/kodi_db/sql_video.py` holds only SQL strings ported from jellyfin-kodi `objects/kodi/queries.py`. `video_writer.py` holds the logic.

## Shared Types (defined in Task 2, used everywhere)

`jellybear/domain/model.py`, all `@dataclass(frozen=True)`:

```python
class Mode(Enum): SYNC = "sync"; BROWSE = "browse"; OFF = "off"
class ItemKind(Enum): MOVIE = "Movie"; SERIES = "Series"; SEASON = "Season"; EPISODE = "Episode"; BOXSET = "BoxSet"
class SegmentKind(Enum): INTRO = "intro"; RECAP = "recap"; OUTRO = "outro"; PREVIEW = "preview"; COMMERCIAL = "commercial"
class SegmentMode(Enum): BUTTON = "button"; SKIP = "skip"; NOTHING = "nothing"

Connection(id: str, server_id: str, server_url: str, server_name: str, user_id: str,
           user_name: str, verify_tls: bool, device_id: str)
Library(id: str, name: str, collection_type: str)            # "movies" | "tvshows" | …
LibraryChoice(server_id: str, library_id: str, connection_id: str, mode: Mode)
ItemRef(connection_id: str, item_id: str)
UserData(played: bool, play_count: int, position_seconds: float,
         last_played: Optional[datetime], favorite: bool)
Person(name: str, role: str, kind: str, thumb: Optional[str])   # kind: Actor|Director|Writer
Stream(kind: str, codec: str, width: int, height: int, aspect: float, duration: int,
       channels: int, language: str, hdr: str)                  # kind: video|audio|subtitle
MediaItem(ref: ItemRef, kind: ItemKind, library_id: str, etag: str, title: str,
          sort_title: str, original_title: str, plot: str, tagline: str, year: Optional[int],
          premiered: Optional[str], runtime_seconds: int, rating: Optional[float],
          votes: int, mpaa: str, genres: Tuple[str, ...], studios: Tuple[str, ...],
          countries: Tuple[str, ...], people: Tuple[Person, ...], unique_ids: Dict[str, str],
          artwork: Dict[str, str], trailer: str, user_data: UserData,
          series_id: Optional[str], season_id: Optional[str], season_number: Optional[int],
          episode_number: Optional[int], set_name: Optional[str], date_added: str,
          streams: Tuple[Stream, ...])
KodiRef(kodi_type: str, kodi_id: int, file_id: Optional[int], path_id: Optional[int])
Segment(kind: SegmentKind, start: float, end: float)
```

`jellybear/domain/errors.py`:

- `class JellybearError(Exception)`;
- `ItemError(JellybearError)`: one item failed; isolate it;
- `ConnectionLost(JellybearError)`: network; pause the connection;
- `AuthRejected(JellybearError)`: 401;
- `ServerTooOld(JellybearError)` with attributes `server_name: str`, `version: str`;
- `SchemaMismatch(JellybearError)` with `missing: List[str]`.

---

### Task 1: Repository, add-on skeleton and test harness

**Files:**
- Create: `/dist/jellybear/.gitignore`, `pyproject.toml`, `requirements-dev.txt`, `README.md`
- Create: `plugin.video.jellybear/addon.xml`, `default.py`, `service.py`, `resources/lib/jellybear/__init__.py`, `resources/lib/jellybear/log.py`
- Create: `tests/conftest.py`, `tests/stubs/xbmc.py`, `xbmcgui.py`, `xbmcaddon.py`, `xbmcvfs.py`, `xbmcplugin.py`
- Test: `tests/unit/test_addon_xml.py`, `tests/unit/test_log.py`

**Interfaces:**
- Produces:
  - `jellybear.__version__ = "0.1.0"`;
  - `jellybear.log.get(name: str) -> logging.Logger`, logging through `xbmc.log` with prefix `[jellybear]`;
  - `jellybear.log.mask(text: str, secrets: Iterable[str]) -> str`, which replaces each secret with `***`.
  - Stubs: `xbmc.log(msg, level)` records into `xbmc.LOGGED: List[Tuple[str, int]]`, `xbmc.Monitor`, `xbmc.Player`, `xbmc.executeJSONRPC`, `xbmc.executebuiltin`, `xbmc.getInfoLabel`, `xbmc.getCondVisibility`, `xbmc.getSkinDir`. `xbmcgui.Window(10000).getProperty/setProperty/clearProperty` backed by a dict. `xbmcvfs.translatePath` maps `special://profile/` into `tests`' `tmp_path` via the `kodi_profile` fixture.

- [ ] **Step 1: Initialise the repository.** Check that `/dist/jellybear` has no `.git`, then `git init -b main` in it. Docs already exist; they get committed with this task.
- [ ] **Step 2: Write `pyproject.toml`.** It sets `[tool.pytest.ini_options]` with `pythonpath = ["plugin.video.jellybear/resources/lib", "tests/stubs"]`, `testpaths = ["tests"]`, `markers = ["kdev: needs a running kodi-dev worker"]` and `addopts = "-m 'not kdev'"`.
- [ ] **Step 3: Write `requirements-dev.txt`:** `pytest==8.3.3`, `requests==2.31.0`, `websocket-client==1.6.4`. These match `script.module.requests` and `script.module.websocket` in the Omega repo. Check the versions kodi-dev installs (`./kdev log -g script.module`) and adjust if they differ. Create `.venv`: `python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt`.
- [ ] **Step 4: Write the failing tests.**

```python
# tests/unit/test_addon_xml.py
def test_addon_id_version_and_imports():
    root = ET.parse(ADDON / "addon.xml").getroot()
    assert root.get("id") == "plugin.video.jellybear"
    assert root.get("version") == "0.1.0"
    imports = {i.get("addon") for i in root.iter("import")}
    assert imports == {"xbmc.python", "script.module.requests", "script.module.websocket"}
    assert [e.get("point") for e in root.iter("extension")][:2] == ["xbmc.python.pluginsource", "xbmc.service"]
    assert root.find(".//extension[@point='xbmc.python.pluginsource']/provides").text == "video"

# tests/unit/test_log.py
def test_mask_hides_every_secret():
    assert mask("t=abc&p=pw1", ["abc", "pw1", ""]) == "t=***&p=***"
def test_log_goes_to_kodi_with_prefix():
    get("x").info("hello"); assert xbmc.LOGGED[-1][0].startswith("[jellybear] ")
```

- [ ] **Step 5: Run the tests; expect FAIL** (files missing): `.venv/bin/pytest tests/unit -v`.
- [ ] **Step 6: Implement** `addon.xml` (`xbmc.python` 3.0.1, `<extension point="xbmc.service" library="service.py" start="login"/>`, `pluginsource` library `default.py` providing `video`, metadata with summary and description in en/de), `log.py`, the stubs and `conftest.py` (fixture `kodi_profile(tmp_path)`; reset of stub state per test). `default.py` and `service.py` hold only a docstring and the `sys.path` setup for `resources/lib`; Task 18 and Task 22 wire them to `composition`.
- [ ] **Step 7: Run the tests; expect PASS.**
- [ ] **Step 8: Commit.**

```bash
git add -A && git commit -m "chore: set up jellybear repository, add-on skeleton and test harness"
```

### Task 2: Domain model, library choice rule and Jellyfin dates

**Files:**
- Create: `jellybear/domain/model.py`, `errors.py`, `choice.py`, `dates.py`
- Test: `tests/unit/test_choice.py`, `tests/unit/test_dates.py`

**Interfaces:**
- Produces:
  - the Shared Types above;
  - `choice.can_choose(existing: Iterable[LibraryChoice], server_id: str, library_id: str, connection_id: str) -> bool`;
  - `choice.blocked_by(existing, server_id, library_id, connection_id) -> Optional[str]`, which returns the connection_id that holds the library;
  - `dates.parse(value: Optional[str]) -> Optional[datetime]`, UTC-aware, accepting `2026-11-29T18:05:01.1234567Z`, `…+00:00` and a date only; `None` or garbage gives `None`;
  - `dates.to_kodi(dt: Optional[datetime]) -> Optional[str]`, giving `YYYY-MM-DD HH:MM:SS`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_a_library_is_chosen_once_per_server():
    held = [LibraryChoice("s1", "lib", "c1", Mode.SYNC)]
    assert not can_choose(held, "s1", "lib", "c2")
    assert blocked_by(held, "s1", "lib", "c2") == "c1"
def test_off_does_not_hold_a_library():
    assert can_choose([LibraryChoice("s1", "lib", "c1", Mode.OFF)], "s1", "lib", "c2")
def test_other_server_same_library_id_is_free():
    assert can_choose([LibraryChoice("s1", "lib", "c1", Mode.SYNC)], "s2", "lib", "c3")
def test_own_choice_can_be_changed():
    assert can_choose([LibraryChoice("s1", "lib", "c1", Mode.SYNC)], "s1", "lib", "c1")
def test_parse_seven_fraction_digits_and_z():
    assert parse("2026-11-29T18:05:01.1234567Z") == datetime(2026, 11, 29, 18, 5, 1, 123456, tzinfo=timezone.utc)
def test_parse_garbage_is_none():
    assert parse("0001-01-01T00:00:00.0000000Z") is None and parse("nope") is None and parse(None) is None
def test_to_kodi_format():
    assert to_kodi(datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)) == "2026-01-02 03:04:05"
```

Jellyfin uses `0001-01-01…` for "no date"; that maps to `None`.

- [ ] **Step 2: Run the tests; expect FAIL:** `.venv/bin/pytest tests/unit/test_choice.py tests/unit/test_dates.py -v`.
- [ ] **Step 3: Implement.** `dates.parse`: a regex for date, time and up to 7 fraction digits (truncated to 6) plus an optional zone.
- [ ] **Step 4: Run the tests; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(domain): add model, library choice rule and jellyfin dates"`

### Task 3: Mapping store (`jellybear.db`)

**Files:**
- Create: `jellybear/ports/mapping_store.py`, `jellybear/adapters/mapping/store.py`
- Test: `tests/adapters/test_mapping_store.py`

**Interfaces:**
- Consumes: Shared Types.
- Produces: `class MappingStore(Protocol)` and `SqliteMappingStore(path: str)`.
  - Tables, created by migration `meta.schema_version = 1`:
    - `connection`;
    - `library_choice` with UNIQUE(server_id, library_id);
    - `item_map(connection_id, item_id, library_id, kodi_type, kodi_id, file_id, path_id, etag, played, play_count, position, PRIMARY KEY(connection_id, item_id))`;
    - `shared_row(kodi_table, row_id, PRIMARY KEY(kodi_table, row_id))`, which lists rows Jellybear created;
    - `watermark(connection_id, library_id, server_time TEXT)`;
    - `sync_progress(connection_id, library_id, kind, start_index)`;
    - `failed_item(connection_id, item_id, error, tries, last_try)`;
    - `meta(key, value)`.
  - Methods:
    - `connections() -> List[Connection]`, `save_connection(c: Connection)`, `remove_connection(cid: str)`;
    - `choices() -> List[LibraryChoice]`, `set_choice(c: LibraryChoice)`, which raises `ValueError` when `choice.can_choose` is false;
    - `get_item(ref: ItemRef) -> Optional[Tuple[KodiRef, str]]` (the KodiRef and the etag), `put_item(ref, library_id: str, kref: KodiRef, etag: str, user_data: UserData)`, `set_user_data(ref, user_data: UserData)`, `drop_item(ref)`;
    - `items_of(connection_id, library_id=None) -> Dict[str, Tuple[KodiRef, str]]`;
    - `ref_for_kodi(kodi_type: str, kodi_id: int) -> Optional[ItemRef]`, `user_data_of(ref) -> Optional[UserData]`;
    - `mark_shared(table, row_id)`, `is_ours(table, row_id) -> bool`, `unmark_shared(table, row_id)`;
    - `watermark(cid, lib) -> Optional[datetime]`, `set_watermark(cid, lib, dt)`;
    - `progress(cid, lib, kind) -> int`, `set_progress(cid, lib, kind, start_index)`, `clear_progress(cid, lib)`;
    - `fail(ref, error: str)`, `failures(cid) -> List[Tuple[ItemRef, int]]`, `clear_failure(ref)`;
    - `meta_get(key) -> Optional[str]`, `meta_set(key, value)`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_choice_unique_per_server_library(store):
    store.set_choice(LibraryChoice("s1", "L", "c1", Mode.SYNC))
    with pytest.raises(ValueError): store.set_choice(LibraryChoice("s1", "L", "c2", Mode.SYNC))
def test_item_round_trip_and_reverse_lookup(store):
    store.put_item(REF, "L", KodiRef("movie", 7, 11, 3), "etag1", UD)
    assert store.get_item(REF) == (KodiRef("movie", 7, 11, 3), "etag1")
    assert store.ref_for_kodi("movie", 7) == REF and store.user_data_of(REF) == UD
def test_shared_rows_only_ours(store):
    store.mark_shared("genre", 5); assert store.is_ours("genre", 5) and not store.is_ours("genre", 6)
def test_remove_connection_drops_its_rows(store): ...   # items, choices, watermarks, failures gone
def test_failures_count_tries(store):
    store.fail(REF, "x"); store.fail(REF, "y"); assert store.failures("c1") == [(REF, 2)]
def test_reopen_keeps_schema_version(tmp_path): ...     # meta schema_version == "1" after reopen
```

`store` is a fixture that opens `tmp_path / "jellybear.db"`. `UD` is a `UserData`; `REF = ItemRef("c1", "i1")`. `user_data_of` returns the played flag, play count and position kept in `item_map`; `favorite` and `last_played` are not stored and come back `False`/`None`.

- [ ] **Step 2: Run the tests; expect FAIL:** `.venv/bin/pytest tests/adapters/test_mapping_store.py -v`.
- [ ] **Step 3: Implement** `SqliteMappingStore` with `sqlite3.connect(path, timeout=30)` and the migration in `meta`. `is_ours`/`mark_shared`/`unmark_shared` read and write `shared_row`; Task 9 writes the same table through its own attached connection.
- [ ] **Step 4: Run the tests; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(mapping): add jellybear.db mapping store"`

### Task 4: Secrets file

**Files:**
- Create: `jellybear/ports/secrets.py`, `jellybear/adapters/secrets/file_secrets.py`
- Test: `tests/adapters/test_file_secrets.py`

**Interfaces:**
- Produces: `class Secrets(Protocol)` and `FileSecrets(path: str)`.
  - `token(cid) -> Optional[str]`, `set_token(cid, token)`;
  - `password(cid) -> Optional[str]`, `set_password(cid, pw: Optional[str])` (`None` deletes it);
  - `forget(cid)`, `all_values() -> List[str]` (for `log.mask`).
  - File `secrets.json`: `{"<cid>": {"token": "...", "password": "..."}}`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_file_mode_is_600_after_every_write(tmp_path):
    s = FileSecrets(str(tmp_path / "secrets.json")); s.set_token("c1", "t")
    assert stat.S_IMODE(os.stat(tmp_path / "secrets.json").st_mode) == 0o600
def test_password_optional_and_removable(tmp_path): ...  # set_password("c1", None) removes the key
def test_forget_drops_connection(tmp_path): ...
def test_write_is_atomic(tmp_path): ...                  # a crash mid-write (patched os.replace) leaves the old file intact
```

- [ ] **Step 2: Run the tests; expect FAIL.**
- [ ] **Step 3: Implement.** Write a temp file in the same folder, `os.chmod(tmp, 0o600)`, then `os.replace`.
- [ ] **Step 4: Run the tests; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(secrets): store token and optional password in a 600 file"`

### Task 5: Jellyfin HTTP client, auth header and version gate

**Files:**
- Create: `jellybear/adapters/jellyfin/client.py`, `auth.py`
- Create: `tools/record_jellyfin.py`, `tests/fixtures/jellyfin/system_info_public.json`, `system_info_public_10_11.json`
- Test: `tests/adapters/test_jellyfin_client.py`

**Interfaces:**
- Consumes: `errors.*`, `log.mask`.
- Produces:
  - `auth.header(device_id: str, device_name: str, version: str, token: Optional[str]) -> str`. The result is exactly `MediaBrowser Client="Jellybear", Device="<name>", DeviceId="<id>", Version="<ver>"` plus `, Token="<t>"` when a token is given. Values have `"` stripped.
  - `JellyfinClient(base_url: str, verify_tls: bool, device_id: str, device_name: str, token: Optional[str] = None, session: Optional[requests.Session] = None)`, with:
    - `get(path, params=None) -> Any`, `post(path, json=None, params=None) -> Any`, `delete(path, params=None) -> Any`. JSON or `None` for 204. Timeouts (5, 30).
    - `server_date() -> Optional[datetime]`, from the last response's `Date` header.
  - Error mapping: 401 → `AuthRejected`; connection errors and timeouts → `ConnectionLost`; 404 and other 4xx/5xx → `requests.HTTPError`, unchanged. An `SSLError` whose message has `CERTIFICATE_VERIFY_FAILED` → `CertificateRejected(ConnectionLost)`, defined in `errors.py`.
  - `check_server(client) -> Tuple[str, str, str]` returns `(server_id, server_name, version)` from `GET /System/Info/Public`. It raises `ServerTooOld(server_name, version)` when `ProductName != "Jellyfin Server"` or the major version is below 12.
- Recording tool: `tools/record_jellyfin.py --base http://127.0.0.1:<port> --user tester --password tester --out tests/fixtures/jellyfin`. It saves the answers that Tasks 5, 6 and 7 name, with IDs as they come. It runs against the kodi-dev worker from Task 23's setup step; run that setup step now if no worker exists. 12.3 is kodi-dev's Jellyfin.

- [ ] **Step 1: Record the fixtures.** Start a worker: `cd /workspaces/kodi-dev && KDEV_POOL=jellybear ./kdev pool up 1`. Take the Jellyfin port from `./kdev -i jellybear-0 instances` (8096+10k) and run the recorder. Write `system_info_public_10_11.json` by hand: a copy with `"Version": "10.11.11"`.
- [ ] **Step 2: Write the failing tests** (with `requests_mock`-free fakes: a `FakeSession` with `.request()` returning canned responses).

```python
def test_header_without_and_with_token():
    assert header("d1", "Box", "0.1.0", None) == 'MediaBrowser Client="Jellybear", Device="Box", DeviceId="d1", Version="0.1.0"'
    assert header("d1", 'B"ox', "0.1.0", "t").endswith(', Token="t"')
def test_401_raises_auth_rejected(): ...
def test_timeout_raises_connection_lost(): ...
def test_certificate_failure_is_its_own_error(): ...
def test_server_date_from_header(): ...                    # 'Sun, 29 Nov 2026 18:05:00 GMT'
def test_check_server_accepts_12(): assert check_server(client_for("system_info_public.json"))[2].startswith("12.")
def test_check_server_rejects_10_11():
    with pytest.raises(ServerTooOld) as e: check_server(client_for("system_info_public_10_11.json"))
    assert e.value.version == "10.11.11"
def test_check_server_rejects_other_products(): ...         # ProductName "Emby Server"
def test_no_legacy_auth_anywhere(): assert "X-Emby" not in inspect.getsource(client) and "api_key" not in inspect.getsource(client)
```

- [ ] **Step 3: Run the tests; expect FAIL:** `.venv/bin/pytest tests/adapters/test_jellyfin_client.py -v`.
- [ ] **Step 4: Implement** `client.py` and `auth.py`.
- [ ] **Step 5: Run the tests; expect PASS.**
- [ ] **Step 6: Commit:** `git commit -m "feat(jellyfin): add http client, auth header and server version check"`

### Task 6: Jellyfin API: login, libraries, items, user data, segments

**Files:**
- Create: `jellybear/ports/media_server.py`, `jellybear/adapters/jellyfin/api.py`
- Create fixtures with the recorder (extend `tools/record_jellyfin.py`):
  - `users_public.json`, `auth_by_name.json`, `quickconnect_*.json`;
  - `views.json`, `movies_page.json`, `movies_ids_etags.json`, `shows_page.json`, `show_episodes.json`;
  - `user_data.json`, `media_segments.json`, `playback_info.json`.
- Test: `tests/adapters/test_jellyfin_api.py`

**Interfaces:**
- Consumes: `JellyfinClient`.
- Produces: `class MediaServer(Protocol)` and `JellyfinApi(client: JellyfinClient, user_id: Optional[str])`.
  - **Login:**
    - `public_users() -> List[str]`;
    - `authenticate(user: str, password: str) -> Tuple[str, str]` returns `(user_id, token)` from `POST /Users/AuthenticateByName`;
    - `quick_connect_enabled() -> bool` from `GET /QuickConnect/Enabled`;
    - `quick_connect_start() -> Tuple[str, str]` returns `(secret, code)` from `POST /QuickConnect/Initiate`;
    - `quick_connect_state(secret) -> bool`, the `Authenticated` field of `GET /QuickConnect/Connect?secret=`;
    - `quick_connect_finish(secret) -> Tuple[str, str]` from `POST /Users/AuthenticateWithQuickConnect` with `{"Secret": secret}`;
    - `logout()` via `POST /Sessions/Logout`.
  - **Libraries and items:**
    - `libraries() -> List[Library]` from `GET /UserViews?userId=`;
    - `items(library_id, kinds: Sequence[ItemKind], start: int, limit: int, since: Optional[datetime] = None, since_user: Optional[datetime] = None, ids: Optional[Sequence[str]] = None) -> Tuple[List[dict], int]` returns `(raw items, total)`. It calls `GET /Items` with `userId`, `parentId`, `includeItemTypes`, `recursive=true`, `fields=SYNC_FIELDS`, `enableUserData=true`, `enableTotalRecordCount=true`, `sortBy=DateCreated,SortName`, `sortOrder=Descending`, plus `minDateLastSaved`/`minDateLastSavedForUser` as ISO strings when given. With `ids`, it calls `ids=` and drops `parentId`.
    - `episodes(series_id) -> List[dict]` from `GET /Shows/{id}/Episodes?userId&fields=SYNC_FIELDS&enableUserData=true`;
    - `seasons(series_id) -> List[dict]` from `GET /Shows/{id}/Seasons?userId&fields=SYNC_FIELDS`;
    - `count(library_id, kinds) -> int` uses `limit=0`;
    - `id_etags(library_id, kinds) -> Dict[str, str]` uses `fields=Etag`, `enableImages=false`, `enableUserData=false`, paged by 1000.
  - **User data:**
    - `user_data(item_id) -> dict` from `GET /UserItems/{id}/UserData?userId=`;
    - `set_user_data(item_id, position_ticks: int, played: Optional[bool] = None)` via `POST /UserItems/{id}/UserData`;
    - `unmark_played(item_id)` via `DELETE /UserPlayedItems/{id}?userId=`.
  - **Playback:**
    - `segments(item_id) -> List[dict]` from `GET /MediaSegments/{id}`;
    - `playback_info(item_id, profile: dict, max_bitrate: Optional[int]) -> dict` via `POST /Items/{id}/PlaybackInfo?userId=` with `{"DeviceProfile": profile, "EnableDirectPlay": true, "EnableDirectStream": true, "EnableTranscoding": true, "AutoOpenLiveStream": false}`;
    - `report_start(body)`, `report_progress(body)`, `report_stop(body)` via `/Sessions/Playing`, `/Sessions/Playing/Progress` and `/Sessions/Playing/Stopped`;
    - `capabilities()` via `POST /Sessions/Capabilities/Full` with `{"PlayableMediaTypes": ["Video", "Audio"], "SupportsMediaControl": false, "SupportedCommands": []}`.
  - `SYNC_FIELDS`: `"Etag,Overview,Taglines,Genres,Studios,ProductionLocations,People,ProviderIds,DateCreated,PremiereDate,ProductionYear,OriginalTitle,SortName,OfficialRating,CommunityRating,RemoteTrailers,MediaStreams,MediaSources,ParentId,SeriesId,SeasonId,Chapters,Path"`. The builder may trim it once Task 7 shows what is unused.

- [ ] **Step 1: Write the failing tests** against a fake client that records the calls and returns fixture JSON.

```python
def test_items_always_sends_parent_types_recursive(api, fake):
    api.items("L", [ItemKind.MOVIE], 0, 100)
    p = fake.calls[-1].params
    assert p["parentId"] == "L" and p["includeItemTypes"] == "Movie" and p["recursive"] == "true"
    assert p["sortBy"] == "DateCreated,SortName" and p["sortOrder"] == "Descending"
def test_items_since_uses_min_date_last_saved(api, fake): ...       # "2026-11-29T18:00:00Z"
def test_items_by_ids_drops_parent(api, fake): ...
def test_quick_connect_uses_post_initiate(api, fake): assert fake.calls[0][:2] == ("POST", "/QuickConnect/Initiate")
def test_count_uses_limit_zero(api, fake): ...
def test_id_etags_pages_by_1000(api, fake): ...                     # fake total 2300 -> 3 calls
def test_unmark_played_is_delete_user_played_items(api, fake): ...
def test_capabilities_posted_full(api, fake): ...
```

- [ ] **Step 2: Run the tests; expect FAIL:** `.venv/bin/pytest tests/adapters/test_jellyfin_api.py -v`.
- [ ] **Step 3: Implement** `api.py` and the `MediaServer` Protocol. The Protocol has the same method names as `JellyfinApi`.
- [ ] **Step 4: Run the tests; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(jellyfin): add api calls for login, items, user data and segments"`

### Task 7: DTO mapping and artwork URLs

**Files:**
- Create: `jellybear/adapters/jellyfin/dto.py`, `artwork.py`
- Test: `tests/adapters/test_dto.py`, `tests/adapters/test_artwork.py`

**Interfaces:**
- Consumes: Shared Types, `dates.parse`.
- Produces:
  - `dto.to_media_item(raw: dict, connection_id: str, library_id: str, art: ArtUrls) -> MediaItem`, `dto.to_user_data(raw_user_data: dict) -> UserData`, `dto.to_segments(raw: List[dict]) -> List[Segment]`.
  - `artwork.ArtUrls(server_url: str, gui_height: int)` with `.for_item(raw: dict) -> Dict[str, str]` (Kodi art keys `poster`, `fanart`, `thumb`, `clearlogo`, `banner`, `landscape`) and `.person(raw_person: dict) -> Optional[str]`. URL form: `{server}/Items/{id}/Images/{Type}/{Index}?tag={Tag}&maxWidth={w}`.
  - Widths: `ART_AUTO_1080` from jellyfin-kodi `jellyfin_kodi/helper/api.py`, scaled by `gui_height/1080`. Fanart is capped at the screen width, as `_art_width` there does.
  - `ArtUrls.key() -> str` changes whenever the widths change. Task 15 stores it in `meta.art_key`.
- Field mapping: port `jellyfin_kodi/objects/obj_map.json` for `Movie`, `Series`, `Season`, `Episode`, `BoxSet` into Python in `dto.py`. Rules beyond the map:
  - Ticks/10_000_000 = seconds.
  - `ProviderIds` → `unique_ids` with lower-case keys (`imdb`, `tmdb`, `tvdb`).
  - `RemoteTrailers[0].Url` → `trailer`, with a YouTube URL rewritten to `plugin://plugin.video.youtube/play/?video_id=` as jellyfin-kodi does.
  - `People` → `Person`; the thumb comes from `art.person`.
  - `MediaStreams` → `Stream`. For video, `hdr` is one of `dolbyvision`, `hdr10`, `hlg` or empty, from `VideoRangeType`.
  - `to_segments`: types `Intro`, `Recap`, `Outro`, `Preview`, `Commercial`; `Unknown` is dropped; ticks to seconds.

- [ ] **Step 1: Write the failing tests** with the Task 6 fixtures.

```python
def test_movie_from_fixture_maps_core_fields(): ...   # title, year, runtime, genres, unique_ids["imdb"], artwork["poster"] has "tag=" and "maxWidth="
def test_episode_carries_series_season_numbers(): ...
def test_sparse_item_maps_without_errors():           # Review Focus 3
    raw = {"Id": "x", "Name": "Amélie", "Type": "Movie", "Etag": "e",
           "PremiereDate": "2001-04-25T00:00:00.0000000Z", "UserData": {}}
    m = to_media_item(raw, "c1", "L", ART)
    assert m.year is None and m.runtime_seconds == 0 and m.artwork == {} and m.premiered == "2001-04-25"
def test_user_data_ticks_to_seconds(): assert to_user_data({"PlaybackPositionTicks": 6_000_000_000, "Played": False, "PlayCount": 0}).position_seconds == 600.0
def test_segments_drop_unknown_and_convert_ticks(): ...   # port test_convert_media_segments_* from jellyfin-kodi tests/test_media_segments.py
def test_art_width_scales_with_gui_height(): ...           # 720 -> 2/3 of the 1080 widths
def test_art_key_changes_with_height(): ...
```

- [ ] **Step 2: Run the tests; expect FAIL.**
- [ ] **Step 3: Implement** `dto.py` and `artwork.py`.
- [ ] **Step 4: Run the tests; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(jellyfin): map api items to media items and build artwork urls"`

### Task 8: Kodi DB fixtures and schema gate

**Files:**
- Create: `tools/make_kodi_fixture.py`, `tests/fixtures/kodi_db/MyVideos131.db`, `MyVideos150.db`
- Create: `jellybear/adapters/kodi_db/locate.py`, `schema.py`
- Test: `tests/adapters/test_schema.py`

**Interfaces:**
- Produces:
  - `make_kodi_fixture.py SRC.db OUT.db` copies the DDL of every table, index, trigger and view, plus the rows of `version` and `videoversiontype` only.
  - `locate.video_db_path(database_dir: str) -> str`: the `MyVideos<N>.db` with the highest N among files without `-wal`/`-shm`/`-journal`. Called with `xbmcvfs.translatePath("special://database/")`. It does not trigger `UpdateLibrary`.
  - `schema.SchemaProfile(family: str, version: int, itemtype_version: int, itemtype_extra: int, columns: Dict[str, FrozenSet[str]])`, where `family` is `"kodi21"` or `"kodi22"`.
  - `schema.detect(conn: sqlite3.Connection) -> SchemaProfile`: reads `version.idVersion`; 131 gives `kodi21` with itemType (0, 1); 143 or higher gives `kodi22` with (1, 2). Anything else raises `SchemaMismatch([f"version {v}"])`.
  - `schema.check(conn, profile) -> List[str]`: required `table.column` names that are missing, from `REQUIRED_VIDEO` (the columns `sql_video.py` writes, listed per table).
  - `schema.open_checked(path) -> Tuple[sqlite3.Connection, SchemaProfile]`: raises `SchemaMismatch` when `check` is non-empty. Read only until then; the DB is not modified.

- [ ] **Step 1: Make the fixtures.**
  - Kodi 21: `tools/make_kodi_fixture.py /workspaces/kodi-dev/instances/pool/data/kodi-template/userdata/Database/MyVideos131.db tests/fixtures/kodi_db/MyVideos131.db`.
  - Kodi 22: `cd /workspaces/kodi-dev && KDEV_POOL=jellybear22 KDEV_KODI=22 ./kdev pool up 1`, wait until Kodi started once, then `./kdev -i jellybear22-0 down`. Run the tool on `instances/jellybear22-0/data/kodi/userdata/Database/MyVideos150.db`.
  - Assert in a shell: `sqlite3 tests/fixtures/kodi_db/MyVideos150.db 'select idVersion from version'` prints `150`.
- [ ] **Step 2: Write the failing tests.**

```python
@pytest.mark.parametrize("name,family,itype", [("MyVideos131.db", "kodi21", (0, 1)), ("MyVideos150.db", "kodi22", (1, 2))])
def test_detect_families(fixture_db, name, family, itype): ...
def test_fixtures_hold_no_media(fixture_db): ...            # movie, tvshow, episode, files, path all empty
def test_missing_column_is_reported_and_nothing_written(tmp_path):
    db = copy_fixture("MyVideos150.db", tmp_path); drop_column(db, "movie", "premiered")
    before = sha256(db)
    with pytest.raises(SchemaMismatch) as e: open_checked(db)
    assert "movie.premiered" in e.value.missing and sha256(db) == before
def test_unknown_version_is_a_mismatch(tmp_path): ...       # version 200 still passes when the columns match: kodi22; version 120 raises
def test_locate_picks_highest_and_ignores_wal(tmp_path): ...
```

Settled for this plan: any version from 143 up counts as the Kodi 22 family, and the columns decide. That makes a final 22.0 with another number work.

- [ ] **Step 3: Run the tests; expect FAIL:** `.venv/bin/pytest tests/adapters/test_schema.py -v`.
- [ ] **Step 4: Implement** `locate.py`, `schema.py` and the tool.
- [ ] **Step 5: Run the tests; expect PASS.**
- [ ] **Step 6: Commit:** `git add tools tests/fixtures/kodi_db … && git commit -m "feat(kodi-db): add schema gate for kodi 21 and the kodi 22 family"`

### Task 9: Video writer, movies and shared rows

**Files:**
- Create: `jellybear/ports/library_store.py`, `jellybear/adapters/kodi_db/sql_video.py`, `shared_rows.py`, `video_writer.py`
- Test: `tests/adapters/test_video_writer_movies.py`

**Interfaces:**
- Consumes: `SchemaProfile`, the `shared_row` table of Task 3 (through `ATTACH`), Shared Types.
- Produces:
  - `class LibraryStore(Protocol)` with:
    - `transaction() -> ContextManager[LibraryTxn]`, which runs `BEGIN IMMEDIATE` and does commit or rollback;
    - `LibraryTxn.item(name: str) -> ContextManager[None]`, which is `SAVEPOINT name`, with `ROLLBACK TO` and `RELEASE` on error, re-raising the error as `ItemError`;
    - `LibraryTxn.upsert(item: MediaItem, existing: Optional[KodiRef], parent: Optional[KodiRef] = None) -> KodiRef`;
    - `LibraryTxn.remove(kref: KodiRef)`;
    - `LibraryTxn.set_user_data(kref: KodiRef, ud: UserData)`;
    - `LibraryTxn.exists(kref: KodiRef) -> bool`;
    - `LibraryTxn.own_rows(connection_id: str) -> List[KodiRef]`: every movie, tvshow, season and episode whose file or path starts with `plugin://plugin.video.jellybear/…/{connection_id}/` (for Task 16).
  - `KodiVideoStore(conn: sqlite3.Connection, profile: SchemaProfile, jellybear_db: str, retry: RetryPolicy = RetryPolicy(attempts=20, wait_s=0.5))` implements it. It runs `ATTACH DATABASE jellybear_db AS jb` on `conn`. `SQLITE_BUSY`/`database is locked` is retried at `BEGIN IMMEDIATE` and at statements. After the attempts are used up it raises `ConnectionLost`, never `ItemError`.
  - `shared_rows.SharedRows(cursor)` with:
    - `id_for(table: str, name: str) -> int`, which looks up by name or inserts and marks the row as ours in `jb.shared_row`;
    - `release(table: str, row_id: int)`, which deletes only if `jb.shared_row` lists it and no link table references the row; it then drops the mark. Link tables: genre→`genre_link`, studio→`studio_link`, country→`country_link`, actor→`actor_link`+`director_link`+`writer_link`, tag→`tag_link`, sets→`movie.idSet`.
- SQL: port these from jellyfin-kodi `jellyfin_kodi/objects/kodi/queries.py`, rewritten without explicit IDs: `add_path`, `update_path` (movie: `strContent='movies'`, `strScraper='metadata.local'`, `noUpdate=1`), `add_file`, `update_file`, `add_movie`, `update_movie`, `add_unique_id`, `add_ratings`, `add_genre`, `add_studio`, `add_country`, `add_person`, `add_actor_link`, `add_link`, `add_art`, `add_streams`, `add_bookmark`, `add_video_version`, `delete_*`.
  - Column lists stay as in jellyfin-kodi (for example `movie(c00…c21, premiered)`), minus `idMovie`.
  - `videoversion.itemType` = `profile.itemtype_version`; `idType` = 40400.
  - Optional Kodi 22 columns are written when `profile.columns` has them: `movie.originalLanguage` (empty in v0.1) and `streamdetails.strHdrDetail` from `Stream.hdr`.
- Paths:
  - movies: path row `plugin://plugin.video.jellybear/{connection_id}/{library_id}/`;
  - file `strFilename = plugin://plugin.video.jellybear/play/{connection_id}/{item_id}`, `dateAdded` = `item.date_added`.
  - A path row is created by Jellybear and recorded as `path_id`; it is never looked up among foreign rows. The lookup is limited to `strPath LIKE 'plugin://plugin.video.jellybear/%'`.
- User data: `files.playCount` (NULL when 0), `files.lastPlayed`, and a resume bookmark (`type=1`, `timeInSeconds`, `totalTimeInSeconds`) replaced, or deleted when the position is 0.
- The mapping table is written by the caller (Task 14), not here. `KodiVideoStore` never touches `item_map`. `shared_row` marks go through the attached `jb` schema so the Kodi rows and the marks commit together. Settled for this plan: one connection per writer thread, with `jellybear.db` attached. Startup drift repair (Task 16) covers the WAL case where the two files do not commit atomically.

- [ ] **Step 1: Write the failing tests** (fixture copy, both families parametrised).

```python
def test_new_movie_writes_rows_and_returns_ref(db, store): ...  # movie, files (full plugin url), path (ours), uniqueid, rating, art, genre_link, videoversion itemType per family
def test_update_keeps_ids_and_changes_fields(db, store): ...
def test_existing_foreign_genre_is_reused_not_marked(db, store): ...   # pre-insert genre 'Drama'; after upsert genre_link points to it; not is_ours
def test_remove_releases_only_our_unlinked_rows(db, store): ...        # our 'Kdev Genre' gone, foreign 'Drama' kept even when unlinked
def test_user_data_sets_playcount_lastplayed_and_bookmark(db, store): ...
def test_zero_position_deletes_bookmark(db, store): ...
def test_failed_item_rolls_back_only_itself(db, store):
    with store.transaction() as tx:
        tx.upsert(GOOD, None)
        with pytest.raises(ItemError):
            with tx.item("bad"): tx.upsert(BROKEN, None)      # BROKEN raises inside after the first insert
    assert count(db, "movie") == 1
def test_busy_database_is_retried_not_failed(db, store): ...           # Review Focus 1: a second connection holds BEGIN IMMEDIATE for 1 s; upsert succeeds afterwards
def test_unicode_and_quotes_round_trip(db, store): ...                 # Review Focus 4: "L'Arnacoeur", "\"Weird\" Al", "Amélie 🎬"
def test_no_max_id_and_no_or_replace_in_sql(): assert "max(" not in SQL_TEXT.lower() and "or replace" not in SQL_TEXT.lower()
```

- [ ] **Step 2: Run the tests; expect FAIL:** `.venv/bin/pytest tests/adapters/test_video_writer_movies.py -v`.
- [ ] **Step 3: Implement** `sql_video.py`, `shared_rows.py`, `video_writer.py` (movies) and the Protocol.
- [ ] **Step 4: Run the tests; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(kodi-db): write movies with shared-row ownership and retries"`

### Task 10: Video writer, shows, seasons, episodes and sets

**Files:**
- Modify: `jellybear/adapters/kodi_db/sql_video.py`, `video_writer.py`
- Test: `tests/adapters/test_video_writer_shows.py`, `tests/adapters/test_video_writer_sets.py`

**Interfaces:**
- Consumes: Task 9.
- Produces: `upsert` handles the remaining kinds.
  - **SERIES:** `tvshow` plus path row `plugin://plugin.video.jellybear/{connection_id}/{series_id}/` and `tvshowlinkpath`. The top path of the library is a row `plugin://plugin.video.jellybear/{connection_id}/{library_id}/` with `strContent='tvshows'`, `strScraper='metadata.local'`. Port `update_path_toptvshow_obj` and `update_path_tvshow_obj`.
  - **SEASON:** `seasons` row; `parent` is the series KodiRef.
  - **EPISODE:** `episode` with `idShow`, `idSeason` and a file in the series path; `parent` is the season KodiRef.
  - **BOXSET:** `sets` via `SharedRows.id_for("sets", name)`. Membership is `movie.idSet` for the member movies; `upsert` of a BOXSET receives the member KodiRefs in `parent=None` plus `members: Sequence[KodiRef]`, a keyword-only argument.
  - `remove` of a SERIES removes its seasons and episodes that are in the mapping (the caller passes them; see Task 15). It releases the set or shared rows.

- [ ] **Step 1: Write the failing tests.**

```python
def test_show_season_episode_chain(db, store): ...           # episode.idShow/idSeason correct, tvshowlinkpath row, episode file under series path
def test_episode_without_season_number_goes_to_specials(db, store): ...  # season_number None -> season 0
def test_set_shared_by_name_with_foreign_set(db, store): ...  # foreign set 'Alien' exists -> reused, not ours, never deleted
def test_our_empty_set_is_deleted_on_last_member_removal(db, store): ...
def test_series_remove_cascades_own_children_only(db, store): ...
```

Kodi's convention for specials: season 0. The Task 7 DTO maps a missing `ParentIndexNumber` to `None`; the writer stores it as 0.

- [ ] **Step 2: Run the tests; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(kodi-db): write shows, seasons, episodes and sets"`

### Task 11: Coexistence test suite

**Files:**
- Create: `tests/adapters/foreign_rows.py` (builder), `tests/adapters/test_coexistence.py`

**Interfaces:**
- Consumes: Tasks 8–10, and Task 19 `RebuildService` (this task adds the rebuild scenario as `xfail(strict=True)` until Task 19 lands, then Task 19 removes the marker).
- Produces:
  - `foreign_rows.populate(conn, profile)` inserts:
    - a local movie at `/media/movies/Local.mkv` without a videoversion;
    - a PKC-style movie with file `plugin://plugin.video.plexkodiconnect.movies/…`;
    - a jellyfin-kodi-style movie with file `plugin://plugin.video.jellyfin/…`;
    - a set `Kdev Collection`;
    - actor `Kdev Actor`, genre `Drama`, studio `Kdev Studio`, linked to the local movie;
    - a tag `Favorite movies`.
  - `foreign_rows.fingerprint(conn) -> str`: a sha256 over every row of every table whose row is not in `item_map`/`shared_row`, plus every link row whose media is foreign.

- [ ] **Step 1: Write the failing tests** (parametrised over both fixtures).

```python
SCENARIOS = ["first_sync", "update", "remove", "remove_connection", "rebuild"]
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_foreign_rows_unchanged(kodi_db, scenario): fp = fingerprint(kodi_db); run(scenario); assert fingerprint(kodi_db) == fp
def test_schema_mismatch_leaves_db_byte_identical(tmp_path): ...
def test_foreign_movie_without_videoversion_stays_without(kodi_db): ...
def test_same_named_set_and_people_are_shared_not_owned(kodi_db): ...
```

`run(scenario)` drives `KodiVideoStore` with the movie, show and set fixtures from Task 7. `remove_connection` and `rebuild` call `RebuildService` (Task 19).

- [ ] **Step 2: Run the tests.** Expect the store scenarios to PASS if Tasks 9–10 are right, and `rebuild`/`remove_connection` to XFAIL. A failing store scenario is a bug in Task 9 or 10; fix it there.
- [ ] **Step 3: Commit:** `git commit -m "test(kodi-db): pin coexistence with foreign rows"`

### Task 12: Events, coalescing, gate and sync plan

**Files:**
- Create: `jellybear/domain/events.py`, `gate.py`, `sync_plan.py`
- Test: `tests/unit/test_events.py`, `test_gate.py`, `test_sync_plan.py`

**Interfaces:**
- Produces:
  - **`events.py`:**
    - `ChangeKind(Enum)`: `REMOVED = 3`, `UPDATED = 2`, `USERDATA = 1`;
    - `Change(ref: ItemRef, kind: ChangeKind, user_data: Optional[UserData] = None)`;
    - `coalesce(changes: Iterable[Change]) -> Dict[ItemRef, Change]`: the higher kind wins; between equal kinds the later wins; `USERDATA` keeps the latest `user_data`.
  - **`gate.py`:**
    - `KodiState(video_playing: bool, playing: Optional[ItemRef], modal_dialog: bool, idle_seconds: int, screensaver: bool, seconds_since_stop: float)`;
    - `may_write_metadata(s) -> bool`: false while video plays or within 5 s after a stop;
    - `may_apply_user_data(s, ref) -> bool`: false only for the item that is playing;
    - `may_signal(s) -> bool`: false while video plays or a modal dialog is open;
    - `may_show_progress(s) -> bool`, which equals `may_signal`;
    - `is_idle(s) -> bool`: no video and (`idle_seconds >= 120` or `screensaver`).
  - **`sync_plan.py`:**
    - `SAFETY = timedelta(minutes=5)`;
    - `since(watermark: Optional[datetime]) -> Optional[datetime]`: the watermark minus SAFETY, or `None`;
    - `diff(server: Mapping[str, str], local: Mapping[str, str]) -> SyncDiff(added: Set[str], changed: Set[str], removed: Set[str])` over item_id → etag;
    - `batches(ids: Sequence[str], size: int = 100) -> Iterator[List[str]]`;
    - `PAGE_SIZE = 150`; `BURST = 200`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_removed_beats_updated_beats_userdata(): ...
def test_latest_user_data_wins(): ...
def test_no_metadata_writes_during_video_and_5s_after(): ...
def test_user_data_of_the_playing_item_is_held(): ...
def test_idle_needs_no_video_and_120s_or_screensaver(): ...
def test_since_subtracts_five_minutes(): ...
def test_diff_added_changed_removed(): ...
def test_batches_of_100(): assert [len(b) for b in batches([str(i) for i in range(250)])] == [100, 100, 50]
```

- [ ] **Step 2: Run the tests; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(domain): add change coalescing, playback gate and sync plan"`

### Task 13: Kodi JSON-RPC and the library signal

**Files:**
- Create: `jellybear/ports/kodi_signal.py`, `jellybear/adapters/kodi/jsonrpc.py`, `signal.py`
- Test: `tests/adapters/test_kodi_signal.py`

**Interfaces:**
- Produces:
  - `jsonrpc.call(method: str, **params) -> Any`, through `xbmc.executeJSONRPC`; it raises `RuntimeError` on `error`.
  - `class KodiSignal(Protocol)` and `KodiJsonRpcSignal(addon_profile_dir: str, clock)` with:
    - `apply_user_data(kref: KodiRef, ud: UserData) -> None`: `VideoLibrary.SetMovieDetails`/`SetEpisodeDetails` with `playcount`, `lastplayed` (`dates.to_kodi`) and `resume: {"position": s, "total": runtime}`; it records an expected echo `(kodi_type, kodi_id)` for 10 s.
    - `batch_written() -> None`: `VideoLibrary.Scan` with `directory = <addon_profile_dir>/no-such-dir/` and `showdialogs: false`. It is single-flight: one pending call while a scan runs.
    - `first_content(kind: str) -> None`: `NotifyAll(plugin.video.jellybear, library)` via `JSONRPC.NotifyAll` with `sender`/`message`.
    - `is_echo(kodi_type: str, kodi_id: int) -> bool`: consumes the expectation.
  - For the player and monitor (Task 20): Kodi's "is scanning" check is `xbmc.getCondVisibility("Library.IsScanningVideo")`.

- [ ] **Step 1: Write the failing tests** (stub `executeJSONRPC` records requests).

```python
def test_user_data_goes_through_set_details_and_is_an_echo(): ...
def test_echo_expires_after_10s(): ...
def test_batch_signal_scans_a_missing_dir_without_dialogs(): ...   # params == {"directory": ".../no-such-dir/", "showdialogs": False}
def test_batch_signal_is_single_flight_while_scanning(): ...
def test_never_calls_update_library_without_path(): ...            # no executebuiltin("UpdateLibrary(video)")
```

- [ ] **Step 2: Run the tests; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(kodi): signal library changes without a source scan"`

### Task 14: Sync service, first sync and per-item isolation

**Files:**
- Create: `jellybear/app/sync_service.py`, `tests/fakes.py` (`FakeMediaServer`, `FakeLibraryStore`, `FakeSignal`, `FakeUi`, `FakeClock`, all in memory)
- Test: `tests/unit/test_first_sync.py`

**Interfaces:**
- Consumes: `MediaServer`, `LibraryStore`, `MappingStore`, `KodiSignal`, `UiPort` (`progress(title, percent, text)`, `progress_close()`), `dto`, `sync_plan`, `gate`.
- Produces: `SyncService(conn: Connection, server: MediaServer, store: LibraryStore, mapping: MappingStore, signal: KodiSignal, ui: UiPort, art: ArtUrls, state: Callable[[], KodiState], clock: Clock)` with:
  - `first_sync(library: Library) -> SyncReport`, where `SyncReport(written: int, failed: int, removed: int)`;
  - `write_items(raws: List[dict], library_id: str) -> SyncReport`, shared with Tasks 15 and 16.
- Rules:
  - Movies: pages of `PAGE_SIZE`, newest first. Shows: series pages, then for each series its seasons and episodes, written in one transaction per series.
  - Each item runs in `tx.item(item_id)`. An `ItemError` calls `mapping.fail(ref, str(e))` and the sync goes on.
  - `ConnectionLost`/`AuthRejected` stop the run with the progress saved (`mapping.set_progress`) and re-raise.
  - After each page: `mapping.set_progress`, then `signal.batch_written()` when `gate.may_signal`.
  - At the end: `set_watermark(server.server_date())` taken at start, `clear_progress`, and `first_content` when the library had no items before.
  - Progress uses `ui.progress` only when `gate.may_show_progress`, and only for the first sync and the burst page mode of Task 15. Text from `strings.po`: en `{library}: {done} of {total}`, de `{library}: {done} von {total}`.
  - Each written item: `mapping.put_item(ref, library_id, kref, etag, user_data)` after its savepoint is released.
  - Unchanged items (same etag in the mapping) are skipped.
  - During video playback the run pauses between pages until `gate.may_write_metadata` is true again (poll every 1 s via `clock.wait`).

- [ ] **Step 1: Write the failing tests.**

```python
def test_writes_all_pages_newest_first_and_sets_watermark(): ...
def test_one_broken_item_is_recorded_and_the_rest_written(): ...      # FakeLibraryStore raises ItemError for id "bad"
def test_interrupted_first_sync_resumes_and_keeps_written_items(): ... # Review Focus 2: ConnectionLost on page 2; rerun starts at page 2; watermark unset until done; page-1 items kept
def test_auth_rejected_pauses_without_failing_items(): ...
def test_waits_between_pages_while_video_plays(): ...
def test_unchanged_etags_are_not_rewritten(): ...
def test_progress_only_when_allowed(): ...
```

- [ ] **Step 2: Run the tests; expect FAIL:** `.venv/bin/pytest tests/unit/test_first_sync.py -v`.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(sync): first sync with resumable pages and per-item isolation"`

### Task 15: Event buffer and live changes

**Files:**
- Create: `jellybear/app/event_buffer.py`
- Modify: `jellybear/app/sync_service.py` (add `apply(changes: Dict[ItemRef, Change])`)
- Test: `tests/unit/test_event_buffer.py`, `tests/unit/test_apply_changes.py`

**Interfaces:**
- Consumes: `events.coalesce`, `gate`, `SyncService.write_items`, `KodiSignal.apply_user_data`.
- Produces:
  - `EventBuffer(flush: Callable[[Dict[ItemRef, Change]], None], clock: Clock, quiet_s: float = 2.0, max_s: float = 10.0)` with `add(change: Change)` and `tick()`. `tick` is called every 0.5 s by the service loop; it flushes after `quiet_s` without input or `max_s` after the first input.
  - `SyncService.apply(changes)`:
    - **USERDATA:** if `gate.may_apply_user_data`, then `signal.apply_user_data` for mapped items and `mapping.set_user_data`. Unmapped refs are ignored.
    - **UPDATED:** `server.items(ids=…)` in `batches`; missing parents (series/season not in the mapping) are fetched in the same batch; then `write_items`. Held while `not gate.may_write_metadata`; the buffer re-queues them.
    - **REMOVED:** `tx.remove` plus `mapping.drop_item`, held like UPDATED.
    - More than `BURST` UPDATED items switch to page mode: `first_sync`-style paging of the affected libraries.
    - One `signal.batch_written()` per flush that wrote metadata.

- [ ] **Step 1: Write the failing tests.**

```python
def test_flushes_after_2s_quiet(): ...
def test_flushes_at_10s_under_constant_input(): ...
def test_user_data_applied_at_once_metadata_held_during_video(): ...
def test_playing_items_user_data_is_skipped(): ...
def test_new_episode_fetches_missing_series_and_season(): ...
def test_burst_switches_to_paging(): ...
def test_one_signal_per_flush(): ...
```

- [ ] **Step 2: Run the tests; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(sync): debounce, coalesce and apply live changes"`

### Task 16: Catch-up, drift check and single flight

**Files:**
- Modify: `jellybear/app/sync_service.py` (add `catch_up(reason: str)` and `repair_drift()`)
- Test: `tests/unit/test_catch_up.py`, `tests/adapters/test_drift_repair.py`

**Interfaces:**
- Produces:
  - `SyncService.catch_up(reason)`. For each synced library:
    1. `items(since=sync_plan.since(wm))` → `write_items`;
    2. `items(since_user=…)` → user data via `apply`;
    3. `count` versus mapped count. On mismatch, `id_etags` → `diff` → remove the removed ones, write the added and changed ones.
    4. Advance the watermark to the server date taken at start, only when steps 1–3 raised nothing but `ItemError`.
  - Single flight: a call while running sets a flag. When the run ends, exactly one more run starts.
  - Failed items (`mapping.failures`) are retried at the end.
  - `SyncService.repair_drift()`, at service start, inside a transaction:
    - mapped refs whose Kodi row is gone are dropped from the mapping and fetched again;
    - Kodi rows with a file under `plugin://plugin.video.jellybear/play/{connection_id}/` that are not mapped are removed with `tx.remove`. The prefix proves ownership.
  - Triggers (wired in Task 22): service start, websocket reconnect, `System.OnWake`, every 15 min while `gate.is_idle`, every 2 min while the websocket is down.

- [ ] **Step 1: Write the failing tests.**

```python
def test_delta_uses_watermark_minus_5_min(): ...
def test_count_mismatch_triggers_id_etag_diff_and_removes(): ...
def test_watermark_not_advanced_on_connection_lost(): ...
def test_catch_up_is_single_flight(): ...          # Review Focus 5: 5 calls during a run -> exactly 2 runs total
def test_failed_items_are_retried(): ...
def test_drift_repair_restores_rows_kodi_cleaned(kodi_db): ...  # delete our movie row in Kodi -> repaired
def test_drift_repair_removes_our_unmapped_rows_only(kodi_db): ... # with foreign_rows.populate(): fingerprint unchanged
```

- [ ] **Step 2: Run the tests; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(sync): catch up by date and count, repair drift of own rows"`

### Task 17: Websocket adapter

**Files:**
- Create: `jellybear/adapters/jellyfin/websocket.py`
- Test: `tests/adapters/test_websocket.py`

**Interfaces:**
- Consumes: `websocket` (websocket-client), `dto.to_user_data`, `events.Change`.
- Produces: `ServerSocket(base_url: str, token: str, device_id: str, verify_tls: bool, connection_id: str, on_change: Callable[[Change], None], on_state: Callable[[bool], None], on_restart: Callable[[], None], clock: Clock)`.
  - `start()`, `stop()`. The URL is `ws(s)://…/socket?ApiKey={token}&deviceId={device_id}`.
  - Messages:
    - `ForceKeepAlive` (Data = seconds): send `{"MessageType":"KeepAlive"}` every Data/2.
    - `LibraryChanged`: `ItemsAdded`/`ItemsUpdated` → `Change(UPDATED)`; `ItemsRemoved` → `Change(REMOVED)`.
    - `UserDataChanged`: for the own `UserId`, each `UserDataList` entry → `Change(USERDATA, user_data=to_user_data(entry))` with `ItemId`.
    - `ServerRestarting`/`ServerShuttingDown` → `on_restart`.
  - Reconnect backoff 1, 2, 5, 10, 30, then 60 s. `on_state(True)` after open; the caller then posts capabilities and runs `catch_up`.
  - `stop()` ends within 1 s (use `keep_running = False`, as the JellyCon fork `b8b4a8d` does).

- [ ] **Step 1: Write the failing tests** (feed raw JSON strings to `ServerSocket._on_message`; patch the `WebSocketApp`).

```python
def test_url_uses_apikey_not_api_key(): ...
def test_library_changed_to_changes(): ...
def test_user_data_changed_carries_full_user_data(): ...
def test_other_users_user_data_is_ignored(): ...
def test_keepalive_at_half_the_interval(): ...
def test_backoff_sequence(): assert [next(b) for _ in range(7)] == [1, 2, 5, 10, 30, 60, 60]
def test_stop_returns_within_one_second(): ...
```

- [ ] **Step 2: Run the tests; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(jellyfin): websocket with keepalive, reconnect and change events"`

### Task 18: Playback resolution, router and IPC

**Files:**
- Create: `jellybear/adapters/jellyfin/device_profile.py`, `jellybear/app/playback_service.py`, `jellybear/adapters/kodi/router.py`, `ipc.py`
- Modify: `plugin.video.jellybear/default.py`
- Test: `tests/unit/test_playback_resolve.py`, `tests/adapters/test_router.py`, `tests/adapters/test_ipc.py`

**Interfaces:**
- Produces:
  - `device_profile.build(max_bitrate: Optional[int]) -> dict`:
    - `DirectPlayProfiles` `[{"Type": "Video"}, {"Type": "Audio"}]` (all containers);
    - `TranscodingProfiles` `[{"Type": "Video", "Container": "ts", "VideoCodec": "h264,hevc", "AudioCodec": "aac,ac3,eac3", "Protocol": "hls", "Context": "Streaming"}]`;
    - `SubtitleProfiles` `[{"Format": f, "Method": "External"} for f in ("srt", "ass", "ssa", "vtt")] + [{"Format": f, "Method": "Embed"} for f in ("srt", "ass", "ssa", "pgssub", "dvdsub")]`;
    - `MaxStreamingBitrate` only when given.
  - `PlaybackService(connections: Callable[[str], Tuple[Connection, MediaServer, str]], clock)` with `resolve(connection_id: str, item_id: str) -> Resolved`, where `Resolved(url: str, subtitles: List[str], play_session_id: str, method: str, media_source_id: str)` and `method` is `DirectStream` or `Transcode`.
    - Direct stream: `{server}/Videos/{id}/stream?static=true&mediaSourceId={ms}&playSessionId={ps}&ApiKey={token}`.
    - Transcode: `{server}{TranscodingUrl}`, as given.
    - External subtitles: `{server}/Videos/{id}/{ms}/Subtitles/{index}/0/Stream.{codec}?ApiKey={token}`.
  - `router.parse(url: str) -> Optional[Tuple[str, str]]` for `plugin://plugin.video.jellybear/play/{connection_id}/{item_id}`. IDs must match `[0-9a-zA-Z-]+`; anything else gives `None`.
  - `ipc.IpcServer(handler: Callable[[dict], dict])` binds `127.0.0.1:0`. It writes the port and a random token to Home properties `jellybear.ipc.port`/`jellybear.ipc.token`. The protocol is one JSON line per request and per answer; requests carry the token.
  - `ipc.request(msg: dict, timeout: float = 5.0) -> dict` (client).
  - `default.py`: parse the URL, `ipc.request({"op": "resolve", ...})`. On IPC failure, resolve in-process via `composition.build_plugin_fallback()`. Then `setResolvedUrl` with a `ListItem` (path, subtitles, property `jellybear.session`).

- [ ] **Step 1: Write the failing tests.**

```python
def test_direct_stream_url_has_apikey_and_session(): ...
def test_transcode_url_taken_as_given(): ...
def test_external_subtitles_listed(): ...
def test_router_parses_ids_only(): ...            # Review Focus 4: '../', quotes, unicode -> None
def test_ipc_round_trip_and_rejects_bad_token(): ...
def test_plugin_falls_back_without_service(): ... # IPC port property empty -> fallback used
```

- [ ] **Step 2: Run the tests; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(playback): resolve plugin paths through the service with a direct fallback"`

### Task 19: Rebuild and remove connection

**Files:**
- Create: `jellybear/app/rebuild_service.py`
- Modify: `tests/adapters/test_coexistence.py` (drop the `xfail` markers)
- Test: `tests/unit/test_rebuild.py`

**Interfaces:**
- Produces: `RebuildService(store: LibraryStore, mapping: MappingStore, secrets: Secrets, signal: KodiSignal)` with:
  - `rebuild(connection_id: str, library_id: Optional[str] = None) -> int`: removes the mapped rows (episodes, seasons, series, movies, sets, in that order) in one transaction, clears the watermark and progress, and returns the count. The caller then runs `first_sync`.
  - `remove_connection(connection_id: str, server: Optional[MediaServer]) -> None`: rebuild without re-sync, `mapping.remove_connection`, `secrets.forget`, and `server.logout()` best effort.

- [ ] **Step 1: Write the failing tests.**

```python
def test_rebuild_removes_only_mapped_rows_and_resets_watermark(): ...
def test_remove_connection_forgets_secrets_and_logs_out_best_effort(): ...
```

- [ ] **Step 2: Run the tests and the coexistence suite; expect FAIL:** `.venv/bin/pytest tests/unit/test_rebuild.py tests/adapters/test_coexistence.py -v`.
- [ ] **Step 3: Implement** and remove the `xfail` markers from Task 11.
- [ ] **Step 4: Run both; expect PASS**, including `rebuild` and `remove_connection` coexistence scenarios.
- [ ] **Step 5: Commit:** `git commit -m "feat(sync): rebuild and remove a connection touching own rows only"`

### Task 20: Playback reporting, player and monitor

**Files:**
- Create: `jellybear/domain/reporting.py`, `jellybear/adapters/kodi/player.py`, `monitor.py`, `jellybear/ports/player.py`
- Test: `tests/unit/test_reporting.py`, `tests/adapters/test_player.py`

**Interfaces:**
- Consumes: `MediaServer.report_*`, `PlaybackService` (`Resolved` via the `jellybear.session` property), `MappingStore.ref_for_kodi`, `KodiSignal.apply_user_data`.
- Produces:
  - `reporting.Reporter(server: MediaServer, clock)`, a state machine with:
    - `started(ref: ItemRef, resolved: Resolved, position: float, runtime: float)`;
    - `tick(position: float, paused: bool)`: progress every 10 s;
    - `paused(position)`, `resumed(position)`, `seeked(position)`;
    - `stopped(position: float)`, `ended()`.
  - Body fields: `ItemId`, `MediaSourceId`, `PlaySessionId`, `PositionTicks` (int, seconds × 10_000_000, never negative), `IsPaused`, `PlayMethod`.
  - The rules are the jellyfin-kodi fork behaviour; port these tests from `/workspaces/jellyfin-kodi/tests/` to the new API:
    - `test_playback_reporting.py`: `test_stop_reports_the_last_tracked_position`, `test_stop_never_reports_a_negative_position`, `test_a_refused_stop_report_is_not_repeated`, `test_a_stop_report_that_failed_otherwise_is_kept`;
    - `test_playback_callbacks.py`: `test_started_returns_at_once_for_playback_of_other_addons`, `test_stop_while_waiting_for_the_item_aborts_started`, `test_next_started_while_waiting_aborts_the_previous_started`;
    - `test_monitor_stop.py`: `test_stop_does_not_block_the_callback`.
  - `KodiPlayer(xbmc.Player)` hands callbacks to the service's queue at once and never blocks. It knows its own playback by the `jellybear.session` ListItem property or by `router.parse(getPlayingFile())` of the library item.
  - After `stopped`/`ended`: `server.user_data(item)` → `to_user_data` → `signal.apply_user_data` and `mapping.set_user_data`.
  - `KodiMonitor(xbmc.Monitor)`: `onNotification` passes `VideoLibrary.OnUpdate`, `System.OnWake`, `Player.*` and its own `NotifyAll` to the service queue; `abortRequested` is used for shutdown.

- [ ] **Step 1: Write the failing tests:** the ported fork tests above, plus:

```python
def test_progress_every_10s_and_on_pause_and_seek(): ...
def test_user_data_written_to_kodi_after_stop(): ...
def test_foreign_playback_is_ignored(): ...       # a PKC file plays -> no reports, no segment work
```

- [ ] **Step 2: Run the tests; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(playback): report start, progress and stop with the fork's edge cases"`

### Task 21: Resume reset and watched from Kodi, and segments

**Files:**
- Create: `jellybear/app/userdata_service.py`, `jellybear/domain/segments.py`, `jellybear/app/segment_service.py`, `jellybear/adapters/kodi/skin_contract.py`
- Test: `tests/unit/test_userdata_service.py`, `tests/unit/test_segments.py`, `tests/adapters/test_skin_contract.py`

**Interfaces:**
- Produces:
  - `UserDataService(mapping, servers: Callable[[str], MediaServer], signal: KodiSignal, rpc)` with `on_kodi_update(data: dict)` for a `VideoLibrary.OnUpdate` payload:
    - ignores echoes (`signal.is_echo`), unmapped IDs, transactions (`data.get("transaction")`), and the item that is playing;
    - reads `resume`/`playcount` via `VideoLibrary.GetMovieDetails`/`GetEpisodeDetails`;
    - compares with `mapping.user_data_of`;
    - on a change: position 0 → `set_user_data(id, 0)`; playcount changed → `set_user_data(id, 0, played=bool(pc))`. A 403/404 on the user-data route falls back to `unmark_played` (a reset of a watched item) or does nothing (an unwatched one).
    - Runs on a worker queue, never in the callback. Season resets are handled after Kodi's transaction by the `transaction` check.
  - Port these jellyfin-kodi `tests/test_resume_reset.py` cases:
    - `test_a_reset_resume_point_goes_to_the_server`
    - `test_the_monitor_callback_does_not_wait_for_the_server`
    - `test_kodi_is_asked_after_its_transaction`
    - `test_a_resume_point_kodi_still_has_is_not_sent`
    - `test_our_own_playback_is_left_to_the_playback_report`
    - `test_items_of_other_sources_and_other_types_are_left_alone`
    - `test_a_play_count_still_sets_the_watched_state`
    - `test_a_refused_reset_is_logged_not_raised`
    - `test_a_refused_user_data_route_marks_it_played_again` (here: falls back to `unmark_played`)
    - `test_the_worker_survives_anything`
  - `segments.decide(segs: List[Segment], modes: Dict[SegmentKind, SegmentMode], skin_handles: bool) -> Tuple[List[Segment], List[Segment]]` returns `(for_skin, auto_skip)`. Kinds on BUTTON go to the skin only when `skin_handles`; kinds on SKIP go to auto-skip; NOTHING goes nowhere. Defaults come from Global Constraints.
  - `segments.skip_target(seg: Segment, runtime: float) -> float` returns `seg.end`. When `seg.end >= runtime - 1`, it returns `runtime`, and the caller plays the next item (fork `fb66cd0b`, `d52d075c`).
  - `SkinContract(window)` with:
    - `handles() -> bool`: `segments.skin == xbmc.getSkinDir()`;
    - `publish(item_id: str, for_skin: List[Segment])`: clears all `segments.*` except `segments.skin`; sets `segments.provider=plugin.video.jellybear`, `segments.item`, `segments.<kind>.start/end` with dot decimals; then `NotifyAll(plugin.video.jellybear, segments)`, also when empty;
    - `clear_if_ours()`: only when `segments.provider` is ours.
  - `SegmentService` loads `server.segments` at `started`, applies `decide`, publishes, and runs auto-skip from the service's 1 s position tick. Each segment is skipped at most once.
  - Port these jellyfin-kodi `tests/test_skin_segments.py` cases:
    - `test_only_kinds_with_a_button_go_to_the_skin`
    - `test_every_kind_off_tells_the_skin_of_none`
    - `test_a_failed_fetch_still_tells_the_skin`
    - `test_the_next_item_drops_the_properties_before_its_fetch`
    - `test_stop_drops_the_properties`
    - `test_stop_leaves_another_add_on_s_properties`
    - `test_skin_handles_segments_only_while_it_is_active`
  - Port these jellyfin-kodi `tests/test_skip_to_end.py` cases:
    - `test_skip_to_the_end_lets_the_file_end`
    - `test_skip_before_the_end_seeks`

- [ ] **Step 1: Write the failing tests:** the ported ones plus `test_defaults_match_design` (intro/recap/outro BUTTON, preview NOTHING, commercial SKIP).
- [ ] **Step 2: Run the tests; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests; expect PASS.**
- [ ] **Step 5: Commit:** `git commit -m "feat(playback): send kodi resume resets to the server and publish segments"`

### Task 22: Connection setup, settings, strings and composition

**Files:**
- Create: `jellybear/app/connection_service.py`, `jellybear/adapters/jellyfin/discovery.py`, `jellybear/adapters/kodi/ui.py`, `settings.py`, `jellybear/ports/ui.py`, `settings.py`, `clock.py`, `jellybear/composition.py`
- Create: `resources/settings.xml`, `strings.po` (en_gb, de_de)
- Modify: `service.py`
- Test: `tests/unit/test_connection_service.py`, `tests/adapters/test_discovery.py`, `tests/unit/test_settings_xml.py`, `tests/unit/test_composition.py`

**Interfaces:**
- Produces:
  - `discovery.find(timeout: float = 2.0) -> List[Tuple[str, str, str]]` returns `(id, name, address)`. It broadcasts `who is JellyfinServer?` on UDP 7359, as JellyCon's `server_detect.py` does.
  - `ConnectionService(mapping, secrets, ui, make_client, make_api, clock)` with:
    - `setup() -> Optional[Connection]`, the interactive flow:
      1. List the found servers with the version from `check_server`; a server below 12 is shown greyed out (label suffix `– zu alt`) and cannot be chosen. Or the user enters an address.
      2. `check_server`. On `ServerTooOld`, an OK dialog: heading "Jellyfin 12 nötig", text "{name} läuft mit Jellyfin {version}. Jellybear braucht Jellyfin 12 oder neuer. Bitte aktualisiere den Server und verbinde dich dann erneut."
      3. On `CertificateRejected`, a yes/no: "Das Zertifikat des Servers ist nicht vertrauenswürdig (selbst signiert?). Trotzdem verbinden?" Yes sets `verify_tls=False` for this connection only.
      4. Sign-in method choice: Quick Connect first if enabled. Quick Connect shows the code in a progress dialog, polls every 2 s for up to 300 s, and can be cancelled.
      5. Username/password: public users to pick, or input.
      6. "Passwort merken" yes/no, default yes; skipped for Quick Connect and for users without a password.
      7. Store the connection, token and password.
      8. Library dialog: movies and tvshows libraries default to Synchronisieren, others Aus. The choices are "Synchronisieren" / "Aus".
      9. If `System.HasAddon(plugin.video.plexkodiconnect)` or `System.HasAddon(plugin.video.jellyfin)`: a one-time OK hint with design 7.2 rule 7 text. `meta` key `hint.foreign_shown`.
    - `api_for(connection_id) -> MediaServer`: an authenticated API.
    - `renew(connection_id) -> bool`: on `AuthRejected`, if a password is saved, re-authenticate once. Further attempts follow backoff 1, 5, 15, 60 min. Without a password, one notification "{name}: bitte neu anmelden". Settled for this plan: this replaces the fork's once-a-minute retry (`test_disabled_user_is_announced_once_and_retried_once_a_minute`), because the design's backoff protects against Jellyfin's login lockout.
  - `settings.xml` (format version 1), categories in this order (owner ruling: connection setup is the first thing every user does):
    1. Category "Verbindung" (level 0, first category, first setting) with the action `connection.setup` ("Verbindung einrichten …"), `RunPlugin(plugin://plugin.video.jellybear/?action=setup)`.
    2. Category "Wiedergabe", group "Überspringen" with the five integer list settings `segments.intro` … `segments.commercial`. Values 0 = Knopf zeigen, 1 = Automatisch überspringen, 2 = Nichts; defaults 0, 0, 0, 2, 1.
    3. Category "Erweitert" (level 3) with the action `library.rebuild` ("Bibliothek neu aufbauen …"), `RunPlugin(plugin://plugin.video.jellybear/?action=rebuild)`.
    Every visible setting has a help string.
  - `router.py` also handles `?action=setup` (runs `ConnectionService.setup()`, then IPC `{"op": "connections_changed"}`) and `?action=rebuild` (a confirm dialog, then IPC `{"op": "rebuild"}`).
  - Opening the add-on (plugin root, no action) without a stored connection starts `setup()` by itself. With a connection, the root shows nothing beyond an entry "Verbindung einrichten …" (v0.1 has no browse mode).
  - `composition.build_service() -> Service` wires everything:
    - per connection: client, API, websocket, `SyncService`, event buffer;
    - one `KodiVideoStore` writer thread with its own `sqlite3` connection and `jellybear.db` attached;
    - player, monitor, IPC server.
  - `Service.run()` loop, every 0.5 s:
    - `buffer.tick()`, catch-up timers, segment position tick;
    - `abortRequested` → stop the websockets, IPC and writer within 2 s.
  - Start: `schema.open_checked`. On `SchemaMismatch`, a notification "Diese Kodi-Version kennt Jellybear noch nicht" and no sync; playback and reporting still run.
  - `composition.build_plugin_fallback()`: a minimal `PlaybackService` from the stored connection.
  - "Server nicht erreichbar": one notification per outage, cleared on reconnect.
  - Debug logging follows Kodi's debug log (`xbmc.LOGDEBUG` passthrough). All output goes through `log.mask(…, secrets.all_values())`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_old_server_shows_message_and_no_login(): ...      # FakeUi records ok("Jellyfin 12 nötig", text containing "10.11.11")
def test_certificate_prompt_sets_verify_off_for_this_connection_only(): ...
def test_quick_connect_polls_until_authenticated_or_cancel(): ...
def test_password_saved_by_default_yes(): ...
def test_no_password_question_for_quick_connect(): ...
def test_renew_once_then_backoff_1_5_15_60(): ...
def test_foreign_addon_hint_once(): ...
def test_settings_xml_has_exactly_the_v01_options(): ...   # ids == {segments.intro..commercial, library.rebuild, connection.setup}; defaults 0,0,0,2,1
def test_connection_setup_is_the_first_setting(): ...     # first category's first setting is connection.setup, level 0
def test_root_without_connection_starts_setup(): ...     # plugin root with no stored connection runs setup(); with one it does not
def test_every_string_id_used_exists_in_both_languages(): ...
def test_schema_mismatch_disables_sync_not_playback(): ...
def test_service_stops_within_2s_on_abort(): ...
def test_secrets_never_reach_the_log(): ...
```

- [ ] **Step 2: Run the tests; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the full suite; expect PASS:** `.venv/bin/pytest -v`.
- [ ] **Step 5: Commit:** `git commit -m "feat: add connection setup, settings and service composition"`

### Task 23: kodi-dev integration, build and owner install

**Files:**
- Create: `tools/build_zip.py`, `tools/kdev_seed.py`, `tests/kdev/conftest.py`, `tests/kdev/test_e2e.py`
- Modify: `README.md` (install and test section)

**Interfaces:**
- Consumes: everything.
- Produces:
  - `tools/build_zip.py` → `dist/plugin.video.jellybear-0.1.0.zip`. It contains the `plugin.video.jellybear/` folder and excludes `__pycache__`.
  - `tools/kdev_seed.py --instance NAME`: with Kodi stopped, it writes `jellybear.db` (connection to `http://jellyfin:8096` as `tester`, Movies and Shows on SYNC) and `secrets.json` into `/workspaces/kodi-dev/instances/NAME/data/kodi/userdata/addon_data/plugin.video.jellybear/`. Server and user IDs come from that instance's `seed.json` and `/Users/AuthenticateByName`.
  - `tests/kdev/conftest.py`: fixture `kdev(cmd: str, *args) -> str` runs `/workspaces/kodi-dev/kdev -i $KDEV_INSTANCE …`. `KDEV_INSTANCE` is set by the caller; the default is `jellybear-0`.

- [ ] **Step 1: Set up the pools.** `cd /workspaces/kodi-dev && KDEV_POOL=jellybear ./kdev pool up 1 --addon /dist/jellybear/plugin.video.jellybear` gives Kodi 21 in worker `jellybear-0`. `KDEV_POOL=jellybear22 KDEV_KODI=22 ./kdev pool up 1 --addon /dist/jellybear/plugin.video.jellybear` gives Kodi 22 (rc2) in worker `jellybear22-0`. Then `./kdev -i jellybear-0 down`, `python tools/kdev_seed.py --instance jellybear-0`, `./kdev -i jellybear-0 up`, and the same for `jellybear22-0`.
- [ ] **Step 2: Write the e2e tests** (`@pytest.mark.kdev`).

```python
def test_movies_and_episodes_synced(kdev): ...            # rpc VideoLibrary.GetMovies has "Kdev Alpha","Kdev Beta"; GetEpisodes of "Kdev Show" has 3
def test_foreign_rows_of_other_addons_intact(kdev): ...    # jellyfin-kodi/jellycon rows from the template still present, counts unchanged
def test_play_starts_and_reports(kdev): ...                # Player.Open movie file; within 10 s jf GET /Sessions shows NowPlayingItem
def test_stop_writes_resume_to_server(kdev): ...           # seek 120 s, stop; ./kdev userdata tester 'Kdev Alpha' shows ~120 s
def test_server_change_visible_within_10s(kdev): ...       # jf POST /UserPlayedItems/{id}; poll GetMovieDetails playcount
def test_resume_reset_in_kodi_reaches_server(kdev): ...    # rpc SetMovieDetails resume 0 (as Kodi's menu does); userdata position 0 within 5 s
def test_segments_published(kdev): ...                     # fault add '/MediaSegments/' --body with an Intro; play; Window(10000) segments.intro.start set (rpc XBMC.GetInfoLabels)
def test_widgets_refresh_without_source_scan(kdev): ...    # log shows OnScanFinished after a change and no "VideoInfoScanner: Starting scan" for a real source
```

- [ ] **Step 3: Run the tests on both workers:** `KDEV_INSTANCE=jellybear-0 .venv/bin/pytest -m kdev -v`, then `KDEV_INSTANCE=jellybear22-0 …`. Expect PASS on both. If `test_widgets_refresh_without_source_scan` fails on Kodi 22, record that in `README.md` under "Known gaps". The builder then picks another event-firing call as design 11 allows; never a full scan.
- [ ] **Step 4: Build the zip:** `python tools/build_zip.py`. Expect `dist/plugin.video.jellybear-0.1.0.zip` to exist.
- [ ] **Step 5: Write the README section "Owner test of v0.1":**
  - Create a Kodi profile "Jellybear" on the box (Settings → Profiles, separate media info).
  - Install the zip from file; open the add-on (Add-ons → Video-Add-ons → Jellybear). Without a connection the setup starts by itself; later it is the first entry of the add-on settings, "Verbindung einrichten …".
  - Measure: first sync duration, OK-to-picture time, time until a change in Jellyfin web shows in Kodi (target under 10 s), no stutter while syncing during playback.
  - Second run: the main profile next to PlexKodiConnect, to check coexistence.
- [ ] **Step 6: Commit:** `git commit -m "test: run jellybear end to end in kodi-dev and document the owner test"`

---

## Spec coverage (self-review record)

| Design section | Task(s) |
|---|---|
| 3 constraints (Kodi 21/22, Jellyfin 12, HTTP, Python, deps) | Global Constraints, 1, 5, 8 |
| 5 multi-source rule | 2, 3 (v0.1 UI shows one connection; the rule is enforced in the store) |
| 5 / 7.2 coexistence | 9, 10, 11, 16, 19 |
| 5 login, token, password, 600 file | 4, 6, 22 |
| 5 certificate switch | 5, 22 |
| 5 no image options / 7.7 artwork | 7 |
| 5 browse = libraries + playlists | step 3, not v0.1 |
| 5 / 7.4 smart sync | 12–17 |
| 5 immediate resume reset | 21 |
| 5 per-item isolation / 7.5 | 9, 14 |
| 5 usability, auto-detection | 22 (old server, certificate, foreign hint, token renewal) |
| 6 architecture, ports, modules | File Structure, all tasks |
| 7.1 DB writing, schema gate | 8, 9 |
| 7.6 playback, reporting, segments, chapters | 18, 20, 21; container chapters need no code (checked in 23 by playback) |
| 7.8 connection and credentials | 5, 22 |
| 8 options | 22 |
| 9 v0.1 scope | Tasks 1–23 |
| 10 test strategy | 11, 23, ported fork tests in 7, 20, 21 |
