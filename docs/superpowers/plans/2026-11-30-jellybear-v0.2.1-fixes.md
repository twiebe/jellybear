# Jellybear v0.2.1 Fix Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task by task.

**Goal:** Fix the findings of the Fable review of v0.2 (`.superpowers/reviews/fable-v0.2.md`) on branch `v0.2.1` (from `v0.2`, head 27b633e). End with kodi-dev e2e on Kodi 21 and 22 and the zip 0.2.1.

**Inputs every implementer reads for its task:**

- The review: `/dist/jellybear/.superpowers/reviews/fable-v0.2.md`. Each task names its findings (C1, I1–I6, A1, A2, M1–M13).
- The verification of every finding against the code, with fix touch points and traps: `/dist/jellybear/.superpowers/sdd/2026-11-30-jellybear-v0.2.1-fixes/finding-verification.md`. Read the sections of your findings before you start.
- The binding v0.2 constraints and rulings: `/dist/jellybear/.superpowers/sdd/2026-11-30-jellybear-v0.2/global-constraints.md`.
- The spec: `/dist/jellybear/docs/design.md`.

Paths below are relative to `plugin.video.jellybear/resources/lib/jellybear/` unless they start with `tests/`, `docs/`, `tools/` or `README.md`.

## Global Constraints

- Everything in the v0.2 global-constraints file stands, except where a task below changes it. In particular: coexistence (design 7.2), R9 (no MappingStore write while a Kodi store transaction is open; jellybear.db is ATTACHed), R12 (store and mapping work on the service worker), Python 3.8 language level, strings through `strings.po` (en_gb and de_de, same `{fields}`), new string ids from 32200 up (32160–32199 are used).
- Owner rule, binding: **one item's error never stops a sync.** A server error on one item, one page, one series or one library is recorded and the run goes on with the rest.
- `jellybear.db` changes only through numbered migrations in `adapters/mapping/store.py`, each with a test that starts from the previous version's literal schema.
- Tests: `.venv/bin/pytest -n auto` for the unit suite (pytest-xdist from Task 1 on). Tests marked `kdev` run only against kodi-dev.
- Commits: Conventional Commits, all lowercase, imperative, subject only unless the why is not obvious. No attribution trailers. Branch `v0.2.1`. No push, no merge.
- Do not touch kodi-dev pools `pool-0` … `pool-7`. The pools for this plan are `jellybear` (Kodi 21, worker `jellybear-0`) and `jellybear22` (Kodi 22, worker `jellybear22-0`).

### Check before DONE (every task)

Every implementer goes through this list against its own diff and writes one line per item into the report (`ok: why` or what was done):

1. Races with a connection that is leaving, or one added again while its removal is pending.
2. Sync interrupts (`interrupt`, `yielding`) and resume: a first sync or catch-up stopped in the middle resumes, and no progress or watermark moves past work not done.
3. Kept and queued play-state reports (`flush_kept`, `flush_queued`) are not lost or sent twice.
4. No write outside the write lock: Kodi rows only inside `store.transaction()`; MappingStore writes only after the Kodi commit (R9).
5. One item's error never stops a run (owner rule).
6. No row Jellybear does not own is changed or deleted (mapping, our play URL, our path prefix).
7. Kodi 21 (MyVideos131) versus Kodi 22 (MyVideos 143–150) schema differences.

---

### Task 1: Test speed and the rejected saved password (C1)

**Findings:** C1. Setup item: pytest-xdist.

**Do:**

1. Add `pytest-xdist==3.6.1` to `requirements-dev.txt`, install it into `.venv` (`.venv/bin/pip install pytest-xdist==3.6.1`), and run the suite with `.venv/bin/pytest -n auto`. If tests fail only under xdist (shared temp paths, ports, globals), fix the tests, not the code. Default options in `pyproject.toml` stay as they are unless `-n auto` needs one; kdev tests stay deselected by default.
2. C1, in `app/connection_service.py` `renew`: when signing in with the saved password ends in `AuthRejected`, the password is never sent again. Re-read the secrets entry; if the stored password is still the one that was rejected, delete it (`set_password(cid, None)` or the existing equivalent). Then announce "bitte neu anmelden" once and stop trying. The existing "no password" path covers every later call (it announces once per outage; no second announce for the same outage). The user's way back is "Neu anmelden" in the connection menu, as today.
3. The backoff 1/5/15/60 min stays only for answers that say nothing about the password: unreachable, timeouts, 5xx, any status other than 401 at sign-in.
4. A `secrets.json` that cannot be written (`OSError` from the locked/corrupt path) must not raise out of `renew`; log it once and treat the connection as needing a new sign-in.
5. Rewrite `test_renew_once_then_backoff_1_5_15_60` (`tests/unit/test_connection_service.py`): one test that a rejected password is sent once and then never again (also after a new `ConnectionService`, i.e. a restart); one that a 5xx keeps the 1/5/15/60 backoff with the password kept.
6. `docs/design.md` 7.8: change the backoff text to say the saved password is sent once after a rejected token; a rejection deletes it and waits for "Neu anmelden"; the backoff applies only to answers that say nothing about the password. Reason: Jellyfin disables an account after a number of failed logins (no time lock).

**Commits:** `chore(test): run the suite in parallel with pytest-xdist` and `fix(auth): never send a rejected saved password again`.

**Check before DONE:** the seven items of the Global Constraints checklist, one line each in the report.

---

### Task 2: Small fixes: reader lock-out, TLS off in Kodi, removal with sync off, reporting logger (I4 part 1, I5, I6, M3, M4)

**Findings:** I4 (only the `cache_size` line), I5, I6, M3, M4.

**Do:**

1. I4: in `adapters/kodi_db/video_writer.py`, after `PRAGMA busy_timeout`, set `PRAGMA cache_size=-32768` (32 MB) on the writer connection, so a page's transaction does not spill to the database and take EXCLUSIVE before commit. Ruling: 32 MB, not 64 MB, for the ARM box; the review measured that a large cache removes the spill. Add a test that the writer connection reports the cache size.
2. I5: for a connection with `verify_tls` off, every URL Kodi opens gets Kodi's protocol option `|verifypeer=false`: stream URL, subtitle URLs (`app/playback_service.py`), and art URLs (`adapters/jellyfin/artwork.py`). Kodi protocol options follow a single `|`; if a URL already has options, join with `&`. The art rewrite (`maxWidth` pattern, `art_key`) must still match URLs with the suffix. Connections with `verify_tls` on get no suffix (no change to their stored art). Changing `verify_tls` for an existing connection is not offered by the UI; no art migration needed. Tests for stream, subtitle, art and the rewrite.
3. I6: removing a connection signs it out and forgets its secrets at the moment the user confirms, in the plugin process: `ConnectionService.remove()` calls the server logout (best effort, short timeout, errors logged and ignored) and then forgets token and password in `secrets.json`. The service keeps only the rows and the mapping (`_remove_leaving`). Also make the service's mapping and secrets part of `_remove_leaving` run when sync is off (`rebuild` is None): the connection row, its choices, failures and queue go; the Kodi rows wait for a supported database (they are found later by the prefix orphan removal). Watch R17 (re-add while leaving): a connection added again after `remove()` gets fresh secrets from its setup, so forgetting at remove time is safe; the service must not forget secrets of an id that is no longer leaving.
4. M3: `domain/reporting.py` gets its logger through the project's logging helper (`log.get` or the same handler setup as the other modules), so its lines carry the prefix and the mask and its info lines reach `kodi.log`. Test that a secret in a reporting log line is masked.
5. M4: README "Known gaps": Kodi writes each played URL (with `ApiKey=`) into `kodi.log`; after sharing a log, use "Neu anmelden" (which ends the old token). One plain sentence each.

**Commits:** one per finding or a few grouped, e.g. `fix(kodi-db): keep kodi readers out of jellybear's page cache spill`, `fix(playback): let kodi skip the certificate check where the connection does`, `fix(connections): sign out and forget secrets when a connection is removed`, `fix(log): route the reporting logger through jellybear's handler`, `docs(readme): note that kodi logs the playback url with its token`.

**Check before DONE:** the seven items of the Global Constraints checklist, one line each in the report.

---

### Task 3: Kodi's library clean (I1)

**Findings:** I1 (all four points) and the challenged ruling on design 7.4.

**Rulings for this task:**

- `movie.c23` gets the `idPath` of the movie's own file path row (the path row of `plugin://plugin.video.jellybear/play/{cid}/`, or whatever path row the movie's `files.idPath` already points to). It is ours, it already exists, and `get_path_in_use` already counts it through the file, so no dangling `c23` can arise. Store it the way Kodi does (text in the TEXT column). Music videos (later) use `c14`; not in this task.
- Fix option 3 (`medialibraryscanpath` + `check_exists`) is not done: Kodi would start the add-on once per file during a clean, and it needs a scraper on our file path.
- On Kodi 21 only, when `special://userdata/advancedsettings.xml` has `<videolibrary><cleanonupdate>true</cleanonupdate>`, the scan signal is not sent. Instead the signal refreshes the open container (`Container.Refresh` builtin) and logs once that widgets refresh later. Read the file once per service start (a missing or broken file means off). Kodi 22 needs no guard (upstream skips the clean for a subtree scan with an empty set).
- Kodi's `VACUUM` every 22nd scan (`Compress`) is Kodi's own maintenance after its own scan; design 7.2 rule 4 binds Jellybear's statements, not Kodi's. No change; M1 (Task 8) keeps the busy database from looking like an outage.

**Do:**

1. Write `c23` on movie insert and update (`adapters/kodi_db/sql_video.py`, `adapters/kodi_db/video_writer.py`), both Kodi 21 and 22 schemas.
2. Backfill: our movies with `c23` NULL get it set, once per service start as part of the drift repair, in the same write transaction as its other writes (ownership by our play URL).
3. `adapters/kodi/monitor.py` listens to `VideoLibrary.OnCleanFinished` and queues it; the service runs `repair_drift` for every active connection when Kodi lets it write (same gate as other due work). Drift repair writes back removed movies and episodes.
4. Kodi 21 `cleanonupdate` guard in `adapters/kodi/signal.py` as ruled above; the Kodi major is already known to the composition.
5. `docs/design.md` 7.4: add the Kodi 21 exception and the `OnCleanFinished` repair.
6. Tests: a movie written on Kodi 21 and 22 fixtures has `c23` = its file's path id; backfill sets it for an old row and leaves foreign movies alone; `OnCleanFinished` leads to a drift repair; the signal skips the scan on Kodi 21 with cleanonupdate on and scans on 22 or with it off.

**Commits:** e.g. `fix(kodi-db): give jellybear movies a parent path so a clean keeps them`, `fix(service): repair drift after kodi cleaned the library`, `fix(signal): skip the scan signal on kodi 21 with cleanonupdate`.

**Check before DONE:** the seven items of the Global Constraints checklist, one line each in the report.

---

### Task 4: Collections after the first sync and server errors inside listed pages (I2, I3, M10)

**Findings:** I2, I3, M10, the challenged v0.2 ruling "page-level isolation deferred", and the "missing episodes" item of the review's not-verified list.

**Rulings for this task:**

- Collections (BoxSet) are always queried in a call of their own with BoxSet as the only type: in `count`, `id_etags` and the delta. Movies and collections are counted and reconciled apart (`expected` per kind), so a mapped collection no longer forces a full listing at each catch-up. Verify on the kdev Jellyfin (worker `jellybear-0`) what a BoxSet-only query with `parentId=<movies library>` returns (only that library's collections, or all the user's collections) and record the answer as a fixture. If it returns all, a collection belongs to the first synced movie library of that connection that maps it; other libraries of the same connection skip collections already mapped. Record what you found in the report.
- `FakeMediaServer` (`tests/fakes.py`) follows the server rule: mixed type lists under a `parentId` return no collection. Existing tests that relied on the old fake change with it.
- Page-level isolation (I3), one helper for listed pages: when fetching a page of a listing fails with a server error (any HTTP error that is not 401; `ConnectionLost` and `AuthRejected` keep their present handling), list the ids of that window with `fields=Etag` (the id listing), fetch them through the existing `_fetch_readable`, write what reads, and record the rest as failed items (`fail()` with library id). If the id listing fails too, record nothing for the page and skip the window; the next catch-up's reconcile finds the ids. The page counts as done for progress.
- `_write_series`: an HTTP error fetching seasons or episodes of one series records that series as failed and goes on with the next series. Progress may advance past a failed series.
- `_sync_libraries` (service loop): a failed first sync of one library does not stop the other libraries' first syncs nor the catch-up of finished libraries. The R19 "gave way" return stays.
- `_catch_up_once`: a guard per library. A library that fails keeps its watermark and is retried; the others finish and move theirs.
- A failed catch-up retries with a growing interval (1, 2, 5, 15 min, then 15) instead of every 60 s; any success resets it. A failed first sync with the socket up is retried on the same schedule (not only by the 15-min idle timer).
- M10: a failed item is retried at a catch-up only when its retry time is due: interval grows with `tries` (tries 1: next catch-up; 2: 15 min; 3: 1 h; from 4: 6 h). "Erneut versuchen" in the root retries all at once, as now. Conversion of one item (`to_media_item` and the writer call for that item) catches any `Exception`, records the item as failed, and goes on.
- Missing and virtual episodes: pass `isMissing=false` on the episode and item queries where Jellyfin accepts it (check the API of 10.10/12.x in the recorded fixtures or by a kdev call). If the parameter is not accepted, skip this point and say so.

**Do:** the rulings above, in `app/sync_service.py`, `adapters/jellyfin/api.py`, `app/service_loop.py`, `domain/model.py` and `adapters/mapping/store.py`. The retry due time is derived from `failed_item.tries` and the existing `failed_item.last_try` column: no schema change in this task (Task 6 owns schema 3). Tests for each ruling, including: a 5xx on one page of a first sync writes the rest of the library and records that page's unreadable items; a 5xx on one series' episodes records the series and finishes the library; one library failing in catch-up lets the next library catch up; a collection created after the first sync arrives at the next catch-up and by a live event; a catch-up with mapped collections and unchanged counts makes no full id listing. Add a kdev e2e case (`tests/kdev/test_e2e_v02.py` or a new `tests/kdev/test_e2e_v021.py`): create a collection on the server after the first sync and see it in Kodi within the catch-up. Remove the README "Known gaps" item about a server error inside a listed page if nothing of it remains; state any rest exactly.

**Commits:** several, e.g. `fix(sync): query collections on their own`, `fix(sync): keep going past a page or series the server fails`, `fix(service): isolate libraries in first sync and catch-up`, `fix(sync): back off retries of failing items`.

**Check before DONE:** the seven items of the Global Constraints checklist, one line each in the report.

---

### Task 5: The port speaks domain types (A1)

**Findings:** A1 (corrected by the verification: sqlite errors are not `OSError`, the real problem is that the app catches `OSError` broadly where it means "the server refused").

**Rulings for this task:**

- The Jellyfin adapter raises a domain error for an HTTP answer it does not turn into something else: `ServerRefused(status: int)` in `ports/media_server.py` (or `domain/errors` if such a module exists). 401 stays `AuthRejected`; network failure stays `ConnectionLost`. The app catches `ServerRefused` where it now catches `OSError`/`requests.HTTPError` meaning "the server refused this item". Local `OSError` (disk, secrets file) is no longer booked as an item failure; it propagates to the existing guards.
- `domain/reporting.py` reads the status from `ServerRefused`, not from `error.response.status_code`.
- No `requests` import in `app/` or `domain/`.
- The `MediaServer` port returns domain values for the sync path: the item conversion (`dto.to_media_item`) moves behind the port, so `SyncService` gets `MediaItem` objects plus the few ids it needs (type, series id, season id, user data, name for failure lists). Introduce a small domain record if needed (e.g. `ServerItem(item: MediaItem, kind, series_id, season_id, user_data, name, etag)`). `SyncService` no longer reads Jellyfin keys (`Type`, `SeriesId`, `SeasonId`, `UserData`, `Name`, `Etag`).
- URL building for playback (stream, subtitles, `ApiKey`) moves into the Jellyfin adapter behind a port method; `PlaybackService` asks the port for URLs. Task 2's `|verifypeer=false` moves with it.
- The import direction of design 6.1 for the files this task touches: `app/` imports no adapter. Other import violations listed in the review's architecture notes are not in scope.
- Pure refactor apart from the `OSError` behaviour: all existing behaviour tests stay green; change tests only where they reach into the wire format through the app.

**Do:** the rulings; keep `sync_service.py` from growing. If the full move of the conversion behind the port turns out larger than one task (more than about 600 changed lines in `app/`), do the error type, the reporting change and the playback URLs first, commit, and report DONE_WITH_CONCERNS naming what is left.

**Commits:** e.g. `refactor(jellyfin): raise ServerRefused instead of requests errors`, `refactor(sync): read domain items from the media server port`, `refactor(playback): build stream urls in the jellyfin adapter`.

**Check before DONE:** the seven items of the Global Constraints checklist, one line each in the report.

---

### Task 6: jellybear.db schema 3 with the Kodi database in the keys (A2)

**Findings:** A2.

**Rulings for this task:**

- Schema 3 adds `kodi_db TEXT NOT NULL DEFAULT 'video'` to `item_map` and `shared_row`. `shared_row`'s primary key becomes `(kodi_db, kodi_table, row_id)`; the `item_map_kodi` index (Kodi-side lookup) becomes `(kodi_db, kodi_table, kodi_id)` or the current columns with `kodi_db` first. Changing a primary key needs a table rebuild in SQLite: create the new table, copy, drop, rename, inside the one migration transaction.
- The video writer's attached-database statements (`jb.shared_row` etc. in `adapters/kodi_db/`) bind `kodi_db = 'video'`. Mapping store methods that look up by Kodi id (`ref_for_kodi` and others) take the Kodi database, default `'video'`.
- Attaching: `jellybear.db` is attached to each Kodi store connection under alias `jb`; a music store later opens its own connection to MyMusic and attaches `jellybear.db` the same way; R9 holds per connection. Record this in `docs/design.md` 6.5 (the schema there already names `kodi_db`; make the text match the real keys).
- Migration test from schema 2's literal schema (as the v0.2 migration test did from schema 1), including a shared row and an item row that survive with `kodi_db='video'`, and two openers migrating once.
- README "Known gaps": going back to 0.2 needs `jellybear.db` deleted (0.2 cannot read schema 3); replace the 0.1 line.

**Commit:** `feat(mapping): key mapped rows by kodi database (schema 3)`.

**Check before DONE:** the seven items of the Global Constraints checklist, one line each in the report.

---

### Task 7: Short write transactions for removal and drift repair, cheaper per-item work (I4 rest, M7)

**Findings:** I4 (chunked removal, drift repair), M7.

**Rulings for this task:**

- `RebuildService.rebuild` (used by "Bibliothek neu aufbauen", connection removal, library off) and `remove_orphans` remove in chunks of 200 items per Kodi transaction. Per chunk: Kodi commit, then the mapping writes of that chunk (R9). Between chunks check the abort and the playback gate; on abort, stop. What is left is found again: the leaving key / due flag stays until the last chunk is done, and watermark and progress are cleared only after the last chunk. Children before parents across chunks (a show's episodes and seasons before the show).
- `repair_drift`: the read-only part (`own_rows`, the `exists` checks) runs outside a write transaction; the write transaction only writes, and re-checks the few rows it changes.
- M7: `shared_rows.py` looks up a person by exact name through Kodi's index first and falls back to the folded scan only on a miss; removing one collection uses one query for our movies in that set instead of passing every mapped movie as a child; `_our_path` updates a path row only when a value differs; a removal flush reads only the mapping rows it needs if the port allows it cheaply (else park with a ledger note in the report).

**Commits:** e.g. `fix(rebuild): remove rows in short transactions`, `fix(sync): read drift outside the write transaction`, `perf(kodi-db): look people up by name before scanning`.

**Check before DONE:** the seven items of the Global Constraints checklist, one line each in the report.

---

### Task 8: Service robustness (M1, M2, M8, M9, M11)

**Findings:** M1, M2 (first step only), M8, M9, M11, the challenged rulings R12 and "Kodi 22 family from 143 with column gate".

**Rulings for this task:**

- M1: a Kodi database that stays locked raises a store error of its own (`StoreBusy`, in the store port), not `ConnectionLost`. The service retries the work quietly at the next cycle; no outage toast, no `rt.outage`, live buffer kept.
- M2: playback calls (reports, position tick, segment fetch) use short timeouts (connect 3 s, read 5 s). A separate playback thread is parked (R12 stands for the databases; a thread of its own for playback calls is a v0.3 topic). Ledger entry, not code.
- M8: `run` guards `cycle`: an unexpected exception is logged with traceback and the loop goes on after a pause that grows while it keeps failing (1, 5, 30, 60 s, then 60); a good cycle resets it.
- M9: write only for the Kodi majors tested: 21 (MyVideos131) and 22 (MyVideos 143 up to the newest tested, 150 for 22.0rc2, 151 for master). A later major or a database version above the bound gets "Diese Kodi-Version kennt Jellybear noch nicht" (new string, en and de) and no sync. Rewrite the test that pins major 23 as accepted.
- M11: a `jellybear.db` that is newer than supported or unreadable: the service shows one notification naming the cause (new strings: newer → "jellybear.db ist von einer neueren Version. Bitte die Datei löschen oder Jellybear aktualisieren." ; unreadable → "jellybear.db ist beschädigt. Bitte die Datei löschen."; English equivalents) and ends as now; the plugin root shows the same text in its error line instead of refusing to open.

**Commits:** one per finding.

**Check before DONE:** the seven items of the Global Constraints checklist, one line each in the report.

---

### Task 9: Secrets, profiles sharing a database, sign-in address (M5, M6, M12)

**Findings:** M5, M6, M12 (part), the challenged rulings R28 and "rows under our prefix of an unknown connection are ours".

**Rulings for this task:**

- M5: `secrets.json` writes take a lock file `secrets.json.lock` created with `O_CREAT|O_EXCL`, held for read-modify-write, stale after 10 s (removed and retaken), waited for up to 5 s, then the write fails as today. R28 is replaced. `.secrets-*.tmp` leftovers and `secrets.json.bad` are removed at service start and in `forget` when no connection id they hold is still configured (for `.bad`: remove it once the current file is readable; it holds removed or old secrets). The log mask masks only secrets of 6 characters or more; shorter passwords are not masked by value (they can only appear where the code logs them, which it never does).
- M6: orphan removal by prefix only removes connection ids this `jellybear.db` once knew: store every connection id ever added in `meta` (key `connections.known`, comma-separated, appended at setup, kept after removal). Ids under our prefix that this file never knew are left alone (another profile sharing the video database). Existing installs: on the first start with this version, seed `connections.known` from the current connections plus the leaving key, so earlier removed connections' rows found later are left (logged once). That is accepted: their rows were removed at earlier starts.
- M12: an address without a scheme tries `https://` first and falls back to `http://` only when the HTTPS attempt cannot connect (not on a certificate error, which keeps today's dialog). Fingerprint pinning is parked (owner decision on the switch; needs a requests adapter and does not help Kodi's own playback URLs).

**Commits:** e.g. `fix(secrets): lock secrets.json across processes and drop leftovers`, `fix(rebuild): remove orphan rows only of connections this profile knew`, `fix(setup): try https first for an address without a scheme`.

**Check before DONE:** the seven items of the Global Constraints checklist, one line each in the report.

---

### Task 10: Dead code and doubles (M13)

**Findings:** M13.

**Do:** remove `_Txn.set_user_data` if unused; move tests off `MappingStore.mark_shared/is_ours/unmark_shared` and remove them if nothing else uses them; drop the stale single-flight lock and comment of `catch_up` if R12 makes it dead (keep it if any second thread can still call it; say which); remove `MediaItem.set_name`, `Mode.BROWSE` and the public `write_items` only if they have no caller and design does not name them for the next step (`Mode.BROWSE`: keep it if browse in the next step uses it; say so); stop queueing `Player.*` notifications nobody reads; one removal order used by the three places; one connection label function; one lookup of connection, device id and token in `composition.py`. Pure refactor, tests green.

**Commit:** `refactor: drop dead code and keep one removal order`.

**Check before DONE:** the seven items of the Global Constraints checklist, one line each in the report.

---

### Task 11: kodi-dev end to end on Kodi 21 and 22, zip 0.2.1

**Do:**

1. Bump to 0.2.1 in `addon.xml` (news line) and `jellybear.__version__`; update `tests/unit/test_addon_xml.py`.
2. README: "Known gaps" matches this branch (remove fixed items, keep or add what is parked: M2 thread, M12 pinning, any Task 4/5/7 rest); "Owner test" names the checks the owner must do on the box (see the review's not-verified list and the box items of this plan's ledger).
3. Run unit: `.venv/bin/pytest -n auto`. Re-seed and run e2e on both workers as in the v0.2 Task 14 report (`.superpowers/sdd/2026-11-30-jellybear-v0.2/task-14-report.md`): `KDEV_INSTANCE=jellybear-0 .venv/bin/pytest -m kdev -v`, then `KDEV_INSTANCE=jellybear22-0 …`. Add e2e cases where earlier tasks named them and they are missing: collection after first sync (Task 4); after `CleanLibrary` via JSON-RPC (`VideoLibrary.Clean`, `showdialogs=false`) Jellybear's movies are still there or come back within 60 s (Task 3); a server 5xx injected by the fault proxy on one series' episodes does not stop the first sync (Task 4).
4. Build `.venv/bin/python tools/build_zip.py`: expect `dist/plugin.video.jellybear-0.2.1.zip`.

**Commit:** `test: run jellybear 0.2.1 end to end in kodi-dev` and `chore: release 0.2.1` (or one commit).

**Check before DONE:** the seven items of the Global Constraints checklist, one line each in the report.
