# Jellybear onboarding and jellyfin-kodi check Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A welcome dialog and a jellyfin-kodi check at the start of setup replace the active offer to remove jellyfin-kodi's rows, which goes dormant behind one flag.

**Architecture:** A new `app/onboarding.py` (`Onboarding.start(first)`) runs before the server step of `ConnectionService.setup()`. It talks to the user through a new `UiPort.ask` (yes / no / back) and reads jellyfin-kodi through the existing `JfkSource` (`enabled()`, `rows()`). Opening jellyfin-kodi and disabling it are callables composition injects (Kodi builtin, JSON-RPC). The removal code stays, gated by `MOVE_ENABLED = False` in `app/jellyfin_kodi_move.py`.

**Tech Stack:** Python 3 (Kodi 21/22), pytest with xbmc stubs, kdev e2e.

**Spec:** team-lead's brief of 2026-12-01 (owner decision), copied into the ledger `.superpowers/sdd/2026-12-01-jellybear-onboarding/spec.md`.

## Global Constraints

- Branch v0.3-onboarding in /dist/jellybear-onboarding. No version bump (0.3.0 news only), no zip, no push, no merge.
- Conventional Commits, lowercase, no attribution trailers.
- Kodi dialogs only (`xbmcgui.Dialog`), no custom window XML.
- Never write to jellyfin-kodi's `jellyfin.db` or settings; the only action on jellyfin-kodi is `RunPlugin(plugin://plugin.video.jellyfin/?mode=removelibs)` and `Addons.SetAddonEnabled` with `enabled: false` (never true).
- JellyCon (`plugin.video.jellycon`) is not checked.
- Setup stores nothing before its end; the onboarding's own meta keys are the only writes before it, and a failing write never stops the setup.
- Strings German and English, ids 32300-32319.

## Rulings (controller)

- R1 Welcome: `ask` (Kodi `yesnocustom`, custom button hidden) with "Einrichten" (yes) and "Abbrechen" (no). `Dialog().ok` cannot name its button, so the yes/no dialog is the one-dialog way to get "Einrichten". No or back ends setup, nothing stored. Shown at every setup while no connection is stored.
- R2 Trigger: `jfk.enabled()` (System.AddonIsEnabled, which is false for an add-on not installed) and `jfk.rows()` non-empty. `JfkMissing` (no jellyfin.db): no check, no disable offer. `JfkUnreadable`: no check, logged; a check must never block setup.
- R3 Remember "Trotzdem weiter": meta key `jellyfin_kodi.continued` = "1". It is deleted whenever a check sees jellyfin-kodi without rows (disabled, uninstalled, no jellyfin.db, empty mapping). So the question returns only after jellyfin-kodi was empty or off and then holds rows again; new titles it syncs meanwhile do not re-ask (a fingerprint would ask after every new episode).
- R4 Empty mapping, enabled: yes/no "Jellyfin für Kodi ist leer – jetzt deaktivieren?", asked once; meta key `jellyfin_kodi.disable_offered` = "1", deleted with R3's key when jellyfin-kodi holds rows again. Either answer continues to the server step.
- R5 Back on the check dialog ends setup like "öffnen" without running anything and without remembering.
- R6 Foreign hint: drop jellyfin-kodi from it (only PlexKodiConnect remains). The check covers the duplicates; a jellyfin-kodi that is off or empty does not reset. `FOREIGN_TEXT_BOTH` (32135) goes; `FOREIGN_JELLYFIN` (32134, "Jellyfin für Kodi") stays as the disable offer's heading. `move_pending` and `_offer_replaces_hint` go from ConnectionService; `_plugin_move_pending` from composition.
- R7 Dormant move: `MOVE_ENABLED = False` gates the router's setup-end offer, root offer, root entry and `?action=move`, and composition passes `move=None` to the service (no resume of a leftover `due` key, IPC answers "sync off"). Read as `jellyfin_kodi_move.MOVE_ENABLED` at call time so tests can flip it.
- R8 jellyfin-kodi's label is "Bibliotheken entfernen" / "Remove libraries" (its own strings 33184), not the brief's "Bibliothek aus Kodi entfernen".

## Review Focus

1. jellybear.db busy while the onboarding writes its keys: setup goes on (test in Task 2).
2. jellyfin-kodi enabled but jellyfin.db locked or of an unknown schema: setup goes on with no dialog (Task 2).
3. "Verbindung hinzufügen" with a connection stored: no welcome, check still runs (Task 2).
4. The JSON-RPC disable failing (Kodi refuses): logged, setup continues (Task 3).
5. A leftover `jellyfin_kodi.move = due` key with the flag off: the service does not run the removal (Task 1).

---

### Task 1: Dormant jellyfin-kodi removal

**Files:**
- Modify: `plugin.video.jellybear/resources/lib/jellybear/app/jellyfin_kodi_move.py` (add `MOVE_ENABLED = False` with a one-line why: owner 2026-12-01, jellyfin-kodi's DB format will change)
- Modify: `plugin.video.jellybear/resources/lib/jellybear/adapters/kodi/router.py` (`_offer_move`, `_move_pending`, `_move`: return early / False when off; `_move` while off does nothing visible)
- Modify: `plugin.video.jellybear/resources/lib/jellybear/composition.py:582` (`move=... if sync_enabled and jellyfin_kodi_move.MOVE_ENABLED else None`)
- Test: `tests/adapters/test_router.py`, `tests/unit/test_composition.py`, `tests/kdev/test_e2e_migration.py`

**Interfaces:**
- Produces: `jellybear.app.jellyfin_kodi_move.MOVE_ENABLED: bool`.

- [ ] Step 1: existing move tests in test_router.py and test_composition.py get a fixture that monkeypatches `MOVE_ENABLED` to True (they keep testing the code). New tests with the flag off: `test_root_has_no_move_entry_or_offer_while_dormant` (Move(pending=True, offer=True): no "?action=move" label, no yesno, `move.offered == 0`), `test_setup_end_offers_nothing_while_dormant`, `test_move_action_does_nothing_while_dormant` (no request sent, no dialog), `test_service_gets_no_move_while_dormant` (composition: `service._move is None` with sync on).
- [ ] Step 2: run, see the new tests fail.
- [ ] Step 3: implement.
- [ ] Step 4: `test_e2e_migration.py` pytestmark gets `pytest.mark.skipif(not MOVE_ENABLED, reason="jellyfin_kodi_move.MOVE_ENABLED is off")` (import via the add-on path the kdev conftest already sets up, or read the module).
- [ ] Step 5: `.venv/bin/pytest -n auto` green; commit `feat(move): make the jellyfin-kodi removal dormant behind MOVE_ENABLED`.

### Task 2: Onboarding flow

**Files:**
- Create: `plugin.video.jellybear/resources/lib/jellybear/app/onboarding.py`
- Modify: `ports/ui.py` (add `ask`), `ports/jellyfin_kodi.py` (fix `enabled()` doc: installed and enabled), `app/connection_service.py` (hook, R6), `strings.py`, both `strings.po`, `tests/fakes.py` (`FakeUi.ask`, `FakeUi.asks` queue)
- Test: `tests/unit/test_onboarding.py`, `tests/unit/test_connection_service.py`

**Interfaces:**
- Produces:
  - `UiPort.ask(heading: str, text: str, no_label: str, yes_label: str, default_yes: bool = False) -> Optional[bool]` (True yes, False no, None back).
  - `class Onboarding(ui: UiPort, mapping: MappingStore, jfk: Optional[JfkSource], open_jellyfin_kodi: Callable[[], None], disable_jellyfin_kodi: Callable[[], None], text: Callable[[int], str] = strings.get)` with `start(first: bool) -> bool` (True: go on to the server step). Never raises: an unexpected error is logged and returns True.
  - `ConnectionService(..., onboarding: Optional[Onboarding] = None)`; `setup()` calls `onboarding.start(first=not self.has_connection())` before `_pick_server`, returns None on False. `move_pending` parameter removed.
  - Meta keys `CONTINUED_KEY = "jellyfin_kodi.continued"`, `DISABLE_OFFERED_KEY = "jellyfin_kodi.disable_offered"` in onboarding.py.
  - Strings: `WELCOME_HEADING 32300`, `WELCOME_TEXT 32301`, `WELCOME_GO 32302`, `CANCEL 32303`, `JFK_FOUND_HEADING 32304`, `JFK_FOUND_TEXT 32305`, `JFK_OPEN 32306`, `JFK_CONTINUE 32307`, `JFK_EMPTY_TEXT 32308`. `FOREIGN_TEXT_BOTH` 32135 removed.
- Copy (de / en):
  - 32300 "Willkommen bei Jellybear" / "Welcome to Jellybear"
  - 32301 "Jellybear bringt deinen Jellyfin-Server in Kodi. Für jede Bibliothek wählst du gleich einen von zwei Wegen:[CR]Synchronisieren legt die Titel in Kodis eigene Bibliothek. Dann zeigen sie sich im Home, in Widgets und in jedem Skin.[CR]Durchsuchen öffnet die Bibliothek live vom Server als Ordner unter Jellybear. In Kodi wird dabei nichts gespeichert." / "Jellybear brings your Jellyfin server into Kodi. For each library you pick one of two ways in a moment:[CR]Sync puts the titles into Kodi's own library, so they show on Home, in widgets and in every skin.[CR]Browse opens the library live from the server as folders under Jellybear. Nothing is stored in Kodi."
  - 32302 "Einrichten" / "Set up"; 32303 "Abbrechen" / "Cancel"
  - 32304 "Jellyfin für Kodi erkannt" / "Jellyfin for Kodi found"
  - 32305 "Jellyfin für Kodi und Jellybear schreiben in dieselbe Kodi-Bibliothek. Deine Titel stünden dann doppelt da.[CR]Wir raten dringend zu zwei Schritten: Entferne zuerst in Jellyfin für Kodi dessen Titel mit „Bibliotheken entfernen“. Deaktiviere danach das Add-on. Dann richte Jellybear ein." / "Jellyfin for Kodi and Jellybear write into the same Kodi library, so your titles would show twice.[CR]We strongly advise two steps: first remove its titles in Jellyfin for Kodi with \"Remove libraries\". Then disable that add-on. Then set up Jellybear."
  - 32306 "Jellyfin für Kodi öffnen" / "Open Jellyfin for Kodi"; 32307 "Trotzdem weiter" / "Continue anyway"
  - 32308 "Jellyfin für Kodi ist leer – jetzt deaktivieren?" / "Jellyfin for Kodi is empty. Disable it now?" (heading: `FOREIGN_JELLYFIN` 32134)

- [ ] Step 1: tests in `tests/unit/test_onboarding.py` (fake jfk = `FakeJfkSource` plus an `on` flag for `enabled()`; FakeMapping or the sqlite mapping in tmp_path; recorders for open/disable):
  - `test_welcome_first_then_server_step` (first=True: one ask with WELCOME heading, yes → True)
  - `test_welcome_cancel_or_back_ends_setup` (no → False, None → False, no jfk read)
  - `test_no_welcome_when_a_connection_exists` (first=False)
  - `test_check_shown_when_enabled_with_rows` (ask with 32304, no_label 32307, yes_label 32306, default_yes True)
  - `test_open_runs_removelibs_and_ends_setup` (yes → open called once, returns False, no meta written)
  - `test_continue_goes_on_and_is_remembered` (no → True, CONTINUED_KEY set; second start: no ask)
  - `test_back_on_check_ends_setup_without_remembering`
  - `test_check_skipped_when_disabled_or_uninstalled` (enabled False: no ask, CONTINUED_KEY and DISABLE_OFFERED_KEY deleted)
  - `test_remembered_answer_returns_after_jellyfin_kodi_was_empty` (continued; then empty → key gone; then rows → asked again)
  - `test_empty_mapping_offers_disable_once` (yes → disable called, True; next start: no ask)
  - `test_empty_mapping_declined_goes_on_and_is_not_asked_again`
  - `test_no_jellyfin_db_skips_silently` (missing: no ask, no disable)
  - `test_unreadable_mapping_skips_silently` (logs, True)
  - `test_busy_jellybear_db_does_not_stop_setup` (meta_set raises sqlite3.OperationalError → still True)
  - `test_without_jfk_source_only_the_welcome`
  - test_connection_service: `test_setup_runs_onboarding_before_the_server_step`, `test_setup_stops_when_onboarding_says_no` (nothing stored, no server dialog), `test_add_connection_runs_the_check_without_welcome` (manage → add: start called with first=False); replace the three jellyfin-hint tests (1879-1927) with `test_foreign_hint_no_longer_names_jellyfin_kodi`.
- [ ] Step 2: run, see them fail.
- [ ] Step 3: implement. Order in `start`: welcome (if first) → check. Check reads `enabled()`, then `rows()`.
- [ ] Step 4: `.venv/bin/pytest -n auto` green (test_strings covers both po files).
- [ ] Step 5: commit `feat(setup): welcome and jellyfin-kodi check before the server step`.

### Task 3: Kodi wiring

**Files:**
- Modify: `adapters/kodi/ui.py` (`KodiUi.ask` via `xbmcgui.Dialog().yesnocustom(heading, text, "", no_label, yes_label, defaultbutton=...)`: -1 → None, 1 → True, else False; `open_jellyfin_kodi()` runs `xbmc.executebuiltin("RunPlugin(plugin://plugin.video.jellyfin/?mode=removelibs)")`; `disable_addon(addon_id)` sends `Addons.SetAddonEnabled` `{"addonid": id, "enabled": false}` via `xbmc.executeJSONRPC`, logs an error answer and does not raise)
- Modify: `composition.py` (`build_connection_service` builds `Onboarding` with the plugin's mapping, `jellyfin_kodi_source(where)`, `open_jellyfin_kodi`, `lambda: disable_addon("plugin.video.jellyfin")`; drop `move_pending`, `_plugin_move_pending`)
- Modify: `tests/stubs/xbmcgui.py` (`yesnocustom` records and answers from the stub's queue), stub `xbmc.executeJSONRPC` if missing
- Test: `tests/adapters/test_ui.py` (or the existing ui test file), `tests/unit/test_composition.py`

**Interfaces:**
- Consumes: Task 2's `Onboarding`, `UiPort.ask`.
- Produces: `adapters.kodi.ui.open_jellyfin_kodi() -> None`, `adapters.kodi.ui.disable_addon(addon_id: str) -> bool`.

- [ ] Step 1: tests `test_ask_maps_yes_no_back`, `test_ask_hides_the_custom_button` (customlabel ""), `test_open_jellyfin_kodi_runs_removelibs`, `test_disable_addon_sends_set_enabled_false`, `test_disable_addon_error_is_logged_not_raised`, `test_connection_service_gets_the_onboarding` (composition).
- [ ] Step 2: fail; Step 3: implement; Step 4: full suite green.
- [ ] Step 5: commit `feat(setup): wire the onboarding into kodi`.

### Task 4: kdev e2e on Kodi 21, then Kodi 22

**Files:**
- Create: `tests/kdev/test_e2e_onboarding.py`, helpers in `tests/kdev/onboarding_helpers.py` if needed
- Modify: README e2e seed list (the new file's seed)

Workers jellybear-2 (Kodi 21) and jellybear22-2 (Kodi 22), compose files pointed at /dist/jellybear-onboarding/plugin.video.jellybear by the controller. `nc.onboard=done` before Kodi starts. jellyfin-kodi state from the template, as `migration_helpers.prepare` seeds it (`fresh_jellyfin_db`, `enable_jellyfin_kodi`).

- [ ] Tests, in file order, one worker at a time:
  - `test_fresh_profile_shows_welcome` (no jellybear.db connection, jellyfin-kodi disabled: open the root, yesnodialog with 32300's text; screenshot PNG)
  - `test_check_shown_when_jellyfin_kodi_holds_rows` (enabled + rows: after "Einrichten" the dialog headed 32304; screenshot PNG)
  - `test_continue_leads_into_setup` (no button → the server select dialog opens)
  - `test_open_runs_removelibs` (yes → jellyfin-kodi's select dialog with its library names opens; Jellybear stored nothing)
  - `test_empty_mapping_offers_disable` (jellyfin.db emptied while Kodi is stopped: dialog with 32308; yes → `Addons.GetAddonDetails` shows enabled false; Kodi still alive 10 s later)
- [ ] Fallback if removelibs does not open on a Kodi version: `ActivateWindow(Videos,plugin://plugin.video.jellyfin/,return)`, recorded in the ledger.
- [ ] Commit `test(kdev): onboarding and jellyfin-kodi check end to end`.

### Task 5: Docs

**Files:** `README.md` (owner test 41-47 replaced by the new flow; known gaps: the removal entries reworded as dormant, one gap per new limit; intro paragraph: the removal is no longer offered), `docs/design.md` (Schritt 4), `plugin.video.jellybear/addon.xml` news line "Jellybear menu: …" replaced.

- [ ] News (sell the why): "Setup: No titles twice: when Jellyfin for Kodi still has titles in your library, Jellybear says so before you sign in and opens Jellyfin for Kodi's own Remove libraries, so it cleans up its own titles. Then switch it off."
- [ ] Commit `docs: describe the welcome and the jellyfin-kodi check`.
