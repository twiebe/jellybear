# Jellybear v0.3 Fix Plan (Fable review of v0.3)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task by task.

**Goal:** Fix the open findings of the Fable review of v0.3 (`/dist/jellybear/.superpowers/reviews/fable-v0.3.md`) on branch `v0.3` (head 0c2a739), owner priority first: daily use beside PlexKodiConnect on a CoreELEC box. The jellyfin-kodi removal goes dormant on branch v0.3-onboarding (`MOVE_ENABLED = False`); its findings become documented preconditions here, not code.

**Inputs every implementer reads for its task:**

- The review: `/dist/jellybear/.superpowers/reviews/fable-v0.3.md`. Each task names its findings. Read those sections, the "Rulings challenged" lines that name them, and the "Order suggested" section.
- The spec: `docs/design.md` (German).
- The v0.2.1 ledger for earlier rulings: `/dist/jellybear/.superpowers/sdd/2026-11-30-jellybear-v0.2.1-fixes/progress.md`.

Paths below are relative to `plugin.video.jellybear/resources/lib/jellybear/` unless they start with `tests/`, `docs/`, `tools/` or `README.md`.

## Global Constraints

- Coexistence (design 7.2): Jellybear changes or deletes only rows it owns (mapping, its play URL, its path prefix `plugin://plugin.video.jellybear/`). PlexKodiConnect, local sources and other profiles share the same Kodi DBs.
- R9: no MappingStore write while a Kodi store transaction is open (jellybear.db is ATTACHed); the mapping is written only after the Kodi commit. R12: store and mapping work runs on the service worker. No sqlite connection crosses a thread.
- Owner rule, binding: **one item's error never stops a sync.**
- Python 3.8 language level. Strings through `strings.py` and both `strings.po` (en_gb, de_de, same `{fields}`). New string ids for this plan: **32320–32339** (32300–32319 belong to the onboarding branch).
- `jellybear.db` changes only through numbered migrations in `adapters/mapping/store.py`, each with a test that starts from the previous version's literal schema.
- No modal dialog from the service (design 7.4). Notifications only.
- Merge friendliness: v0.3-onboarding changes `app/connection_service.py` (`setup`, `move_pending`, `_offer_replaces_hint`), `adapters/kodi/router.py` (setup-end offer, root offer, root move entry, `?action=move`), `app/jellyfin_kodi_move.py`, `composition.py` around `move=`, `ports/ui.py`, `tests/fakes.py` (`FakeUi.ask`), strings 32300–32319. Do not edit those parts. Where a task must touch router or composition, add a separate function and a one-line call site.
- Do not edit the dormant removal code: `app/jellyfin_kodi_move.py`, `adapters/kodi_db/jfk_*`, `adapters/jellyfin_kodi/*`.
- No version bump (stays 0.3.0), no zip, no push, no merge. Commits: Conventional Commits, lowercase, imperative, subject only unless the why is not obvious; no attribution trailers.
- Tests: `.venv/bin/pytest -n auto`. Every fix test-first (RED shown in the report, then GREEN). Tests marked `kdev` run only against kodi-dev and are not run by implementers.

### Check before DONE (every task)

One line per item in the report (`ok: why` or what was done):

1. Races with a connection that is leaving, or re-added.
2. Sync interrupts and resume.
3. Kept and queued play-state reports.
4. Writes outside the write lock, and StoreBusy.
5. One item's, page's or series' error stopping a run.
6. Touching rows Jellybear does not own.
7. Kodi 21 (MyVideos131/MyMusic83) versus Kodi 22 (MyVideos150+/MyMusic84+).

---

### Task 1: Preconditions for the dormant removal (docs, I1 I2 M1 M4 M7 M10) and the add-on summary (M7 bullet 3)

**Findings:** I1, I2, M1, M4, M7, M10 (docs); M7 third bullet (code).

**Do:**

1. `docs/design.md`, section "Schritt 4 – Umstieg von jellyfin-kodi": add a subsection `#### Vorbedingungen, um das Entfernen wieder einzuschalten` (German, like the rest of the file). Start with one sentence: the removal is dormant behind `MOVE_ENABLED = False` since 2026-12-01 (owner), and these points are fixed before it is switched on again. Then one bullet per finding, each with the finding id, the problem in one sentence and the review's fix direction:
   - I1: run only while `plugin.video.jellyfin` is disabled or gone; offer and root entry say "erst Jellyfin für Kodi deaktivieren" and come back once it is off; the service refuses a run while `enabled()` is true (reverses R-M10); README and result text say the add-on must stay off and needs its own reset before it is enabled again.
   - I2: in direct-path mode leave rows alone until a stronger proof exists (server `Path` per mapped item; or refuse a stale-looking mapping; at least mapped path id plus `strScraper = 'metadata.local'`, `noUpdate = 1`).
   - M1: result as a notification, not a modal dialog on the worker; the advice as a root line while the add-on is enabled; the notice says the removal follows a running first sync.
   - M4: remember size and mtime of `jellyfin.db` and its `-wal` beside the fingerprint, hash only when they changed; an unreadable file must not keep the root entry for good.
   - M7: a chunk with video and music rows must count and signal the committed video part when the music DB stays locked; the README names jellyfin-kodi's leftover nodes and playlists under `userdata/library` and `userdata/playlists`.
   - M10: mark the offer through the service (one IPC op) after the answer, or list the entry when the state could not be read.
   - Also: with the flag on again, check no path reaches the code unasked (IPC op `move_jellyfin_kodi`, root entry, `jellyfin_kodi.move` key at service start, `pending()` on the root).
2. `plugin.video.jellybear/addon.xml`: the summary must not be "Jellyfin for Kodi" / "Jellyfin für Kodi" (the name of another add-on). Use en_GB "Jellyfin libraries in Kodi's library and as folders", de_DE "Jellyfin-Bibliotheken in Kodis Bibliothek und als Ordner". Leave description, version and everything else unchanged.
3. Do not touch README removal steps; the onboarding branch owns them.

**Commits:** `docs(design): list the preconditions to re-enable the jellyfin-kodi removal` and `fix(addon): stop calling jellybear "jellyfin for kodi"`.

---

### Task 2: A busy Kodi DB at start is not an unknown one (I3)

**Findings:** I3.

**Do (test-first):**

1. `adapters/kodi_db/schema.py` and `schema_music.py`: a "database is locked"/"busy" `sqlite3.OperationalError` during the probe (version read, `_columns`, connect) is not `SchemaMismatch`. Raise a distinct error (e.g. `KodiDbBusy` in `domain/errors.py`, or reuse `StoreBusy` if its meaning fits — decide and say why in the report). A real schema mismatch stays `SchemaMismatch`.
2. `composition.py` `_open_store` / `_open_music_store`: on busy, retry through the clock (abortable via `clock.wait`) for up to 60 s. If still busy, the service starts without that store and opens it later from the loop. Playback reporting, IPC (resolve, browse) and the websocket must not wait for the DB. While the DB has not been opened: no "Diese Kodi-Version kennt Jellybear noch nicht" notice, `mark_sync_off` / `mark_music_off` reflect "not yet", and a log line says the DB is busy. When the late open succeeds, the service behaves as after a normal start (drift repair, catch-up, sockets' sync work). When it later finds a real mismatch, the existing notice and sync-off path apply.
3. A lock between the version read and `_columns` must not raise out of `build_service`.
4. Keep the change to `build_service` and `Service` as small as the late open allows; prefer a small opener object that the loop asks on its existing timer/busy-pause path over new due flags. Do not touch the `move=` wiring.
5. Tests: a second sqlite connection holding the write lock (real file) for the probe → busy, not mismatch; the retry gives up after the bound and the service starts without the store; the loop opens the store once the lock is gone and runs the start work; a real mismatch still sets "tell the user".

**Commit:** `fix(kodi-db): retry a busy kodi db at start instead of turning sync off`.

---

### Task 3: Play state only on rows that are still ours (I4)

**Findings:** I4 (all three bullets of its fix direction).

**Do (test-first):**

1. Before a JSON-RPC play-state write (`adapters/kodi/signal.py` `apply_user_data`, `adapters/kodi/music_signal.py`), read the row's `file` (the `Get…Details` call in `_announces` already exists; ask for `file` too) and compare with the item's own play URL (as the SQL upserts build it). A mismatch or a missing row: no write; the mapping row is dropped and the item is fetched again (treat as drift, through the existing drift/repair path, on the worker, R9).
2. `VideoLibrary.OnUpdate` from Kodi (`app/sync_service.py`, `app/userdata_service.py`, `app/playback_reporter.py` where it resolves by `ref_for_kodi`): before sending anything to the server, check the row's file against the mapped item's play URL. Mismatch: send nothing, drop the mapping row as drift.
3. Listen to `VideoLibrary.OnRemove` and `AudioLibrary.OnRemove` (`adapters/kodi/monitor.py`): for a mapped id, treat it as drift (drop the mapping row; the item comes back on the next repair or catch-up only if it should). Ignore unmapped ids. Our own removals must not loop (their OnRemove finds no mapping row, or is recognised as our own).
4. `_own_file` with no URL (`adapters/kodi_db/video_writer.py`, used by `exists` and removals) accepts any Jellybear play URL at that id: pass the item's URL as the upserts do, wherever the caller has it.
5. If two mapping rows name one Kodi id, `ref_for_kodi` must not pick either silently: the file check decides which one owns it; the other is drift.
6. Tests for each path: write skipped on a foreign file; OnUpdate on a reused id sends nothing; OnRemove of a mapped id drops the mapping row; OnRemove of an unmapped id does nothing.

**Commit(s):** `fix(playstate): check the row's file before writing or reporting play state` and `feat(sync): treat kodi's onremove of a mapped row as drift`.

---

### Task 4: An older Jellybear refuses a 0.3.0 jellybear.db (M3)

**Findings:** M3; challenges ruling R-M12.

**Do (test-first):** `adapters/mapping/store.py`: schema 4 with an empty migration (or a no-op DDL if the migration helper needs one). A test that starts from the literal schema 3 and migrates. A test that a store with schema 5 raises `MappingTooNew` (existing path) — and state in the report what 0.2.1 does with a schema 4 file (read its code at tag/branch v0.2.1: it must show "jellybear.db ist von einer neueren Version").

**Commit:** `fix(mapping): bump the schema so 0.2.1 refuses a 0.3.0 jellybear.db` with a body naming the downgrade reason.

---

### Task 5: Rows of a lost install, removed on request (I5)

**Findings:** I5; challenges the v0.2.1 M6 ruling ("only ids this profile once knew").

**Ruling (controller):** keep the silent rule; add an asked removal. A Yes records the ids as known and removes their rows through the existing orphan path.

**Do (test-first):**

1. Service side (`app/rebuild_service.py`): when `remove_orphans` finds rows under our prefix whose connection id is neither stored nor once known ("strangers"), count them per id (video and music) and store the result in a meta key (e.g. `orphans.strangers` = `id:count,…`), written after the Kodi read, never inside a Kodi transaction (R9). Clear it when no strangers remain.
2. Root (`adapters/kodi/router.py`): one entry "N Einträge einer früheren Jellybear-Installation (oder eines anderen Profils) entfernen" while the key names rows. The root reads only the meta key (cheap, read-only; no Kodi DB scan on the root). Add it through a separate function and a one-line call in the root listing; do not touch the move entry, the offer or the setup-end code.
3. Selecting it asks yes/no (Kodi `yesno` in the plugin process is fine; it is not the service) with the count and the hint that another Kodi profile sharing this database would lose its Jellybear titles. Yes sends one IPC op; the service adds the ids to `connections.known` and runs `remove_orphans` for them (chunked, interruptible, signalled as today), then clears the key. No: nothing changes; the entry stays.
4. Strings in 32320–32339.
5. Tests: strangers counted and stored; root lists the entry only while the key has rows; Yes → IPC op → ids known → rows removed → key cleared; music rows are included; stored connections are never touched.

**Commit:** `feat(root): offer to remove rows of a former jellybear install`.

---

### Task 6: Kodi on MySQL/MariaDB (M2)

**Findings:** M2.

**Do (test-first):** parse `advancedsettings.xml` (already read for `cleanonupdate`, `adapters/kodi/signal.py:38-49`; share the reading, not a second parser) for `<videodatabase>` and `<musicdatabase>`. With `<videodatabase>` present: video sync off (and music, which rides on video). With only `<musicdatabase>`: music off. A notification of its own (new string): "Kodi nutzt eine MySQL/MariaDB-Datenbank; Jellybear synchronisiert dann nicht. Durchsuchen geht." (adjust for music-only). No local DB file is opened in that case. Browse and playback keep working. Tests with fixture advancedsettings files: video tag, music tag, both, none, a broken XML (treat as none, log).

**Commit:** `fix(sync): turn sync off when kodi uses a mysql database`.

---

### Task 7: No music DB: skip music rows quietly (M8)

**Findings:** M8.

**Do (test-first):** test once per run whether the music store is there. `rebuild`, `_drop_unsynced`, the removal passes skip mapped music rows quietly (one info line per run, not one warning per row) and keep their mapping. The artwork rewrite (`app/artwork_service.py`) leaves its art key open while music rows were skipped, so music art is redone when the DB is back. Tests: no warning per row; mapping kept; art key not stored with skipped music rows.

**Commit:** `fix(music): skip music rows quietly while the music db is unavailable`.

---

### Task 8: Browse cache bounds (M5)

**Findings:** M5.

**Do (test-first):** `app/browse_service.py`: bound by total entries (not listings), e.g. 5000 entries; purge expired listings on insert. Drop a connection's listings on `LibraryChanged` (and on a stop of our own playback, if the browse view shows play state), not on every `UserDataChanged` from other clients. Tests for each.

**Commit:** `fix(browse): bound the cache by entries and keep it across play-state messages`.

---

### Task 9: Library-size costs (M6, cheap parts)

**Findings:** M6 bullets 1–3. Bullets 4 and 5 become known gaps in the README (Task 11), unless bullet 4 turns out to be a few lines.

**Do (test-first where behaviour is testable; a query-count test is fine):**

1. Music artist lookup by exact name (as persons in the video DB since v0.2.1), so a link does not read the whole `artist` table.
2. Album marks: look up the mark directly instead of scanning all marks per album written.
3. Drift repair at start: one query per type against the attached `jb.item_map` instead of one `exists` per mapped item. Same results as today (test with a mixed set: present, gone, foreign).

**Commit(s):** one per bullet, `perf(...)`.

---

### Task 10: Duplicate and dead code (M9)

**Findings:** M9, without the `jfk_*` bullet (dormant code, untouched).

**Do:** `music_signal.py` reuses `KodiJsonRpcSignal`'s scan/pause/retry; `music_writer.py` shares `_Txn.item`, `_undo`, `_resize` without importing private names (move shared parts to a small common module); one `_unique`/`_joined` each, rename `routed_store._joined` to what it does; one `PAGE_SIZE` where both users can import it without a layering break (domain); one constant for the prefix `plugin://plugin.video.jellybear/` used by router, browse_view, sql_video, signal (SQL literals bind it or build from it); `browse_view.py` texts through `strings.py` (ids 32320–32339, after Task 5's); remove `sql_video.get_art`. `composition.py:231-253` raw SQL: replace by a read-only store constructor only if it stays small; otherwise leave and say so. No behaviour change: the full suite passes unchanged except tests of removed code.

**Commits:** `refactor(...)` per concern.

---

### Task 11: README known gaps and owner test

**Do:** README: known gaps updated (remove fixed ones: busy DB at start, MySQL undetected, play state on reused ids, lost-install rows; add what stays: M6 bullets left, M4 and the removal preconditions only as a pointer to design.md). Owner test on the box: steps for I3 (start Kodi while PKC syncs: Jellybear still syncs later), I4 (remove a Jellybear movie in Kodi, play it on another client: no foreign row touched), I5 (root entry after deleting addon_data), M2 (only if the owner uses MySQL: skip otherwise). Leave the README removal steps to the onboarding branch.

**Commit:** `docs(readme): update known gaps and owner test for the v0.3 fixes`.
