# Jellybear 0.3.2 plan

Source: owner's box test of 0.3.1 (team-lead brief 2026-12-02). Branch v0.3.2 from v0.3.1 8cf68ea.

## Task 1: a name for each connection

Goal: the user names a connection when creating it and renames it later from the
connection's menu. The name is what every place shows for the connection
(`connection_label`: manage list, menu heading, "held by" in the library list, relogin
and removal texts, the browse root in the plugin, item actions).

- `Connection` gets `name: str = ""` (last field, default ""). "" means the automatic
  name, today's `{server} ({user})` or the server name. `connection_label` returns
  `conn.name` when set, else the automatic name.
- jellybear.db: column `connection.name TEXT NOT NULL DEFAULT ''`, added by an additive
  step in `_migrate` when `PRAGMA table_info(connection)` lacks it, with no schema number
  bump. Existing rows get "" and keep their automatic name. 0.3.1 after a downgrade
  ignores the column, and its upsert leaves it alone. `connections()`, `save_connection`
  and the plugin's read-only reader in composition.py (~l.245) read and write it. The
  reader copes with a file whose column is not there yet: the service may not have
  migrated it.
- Setup: after the library dialog and before anything is stored, an input "Name of the
  connection" is pre-filled with the automatic name. Unchanged or empty input stores "".
  Back cannot be told from empty (ui.input), so back keeps the automatic name and does
  not cancel the setup.
- Connection menu: a new entry "Name: {name}" before Libraries. Its input is pre-filled
  with the current label. Empty input keeps the old name. Text equal to the automatic
  name stores "", so the name follows a server rename. Any other text stores it
  stripped. Returns True only when the stored name changed.
- Strings: en_gb and de_de, next free ids in strings.py; tests/unit/test_strings.py
  and po.py checks stay green.
- Tests first: store round trip plus the migration of a schema-4 file without the
  column (existing fixtures); the reader on an old file; label rules; setup (default,
  typed, empty); menu rename (typed, empty, back, equal to auto); "held by" shows the
  custom name.

## Task 2: library picker marker (waits for the owner's pick)

Research: .superpowers/picker-marker.md, shots in /dist/jellybear-v0.3.2-shots/.
The chosen variant goes into `UiPort.select(..., marked=None)` and `_library_dialog`.
It will be detailed when the owner has picked.

## Task 3: kdev runner with a seed check

`tools/kdev_run.sh WORKER FILE [-k EXPR]` is the routine of the last full run: remove the
Kodi container, `kdev up` (Jellyfin must be up for the seed), remove Kodi again, seed per
file, and stop with an error when the seed fails. Then check nc.onboard, `kdev up`,
pytest, and copy kodi.log. The README "End to end in kodi-dev" points to it.

## Task 4: release

Version 0.3.2, a news line in the owner's style, the final review, the full e2e on K21
and K22, and the zip to /dist/jellybear/dist and /dist.

## Addendum (owner, after the 0.3.1 local test)

Order: Task 5, Task 6, Task 7, Task 8, Task 2.

### Task 5: a token the server revoked stops the websocket and starts the re-login

Diagnosis: .superpowers/sdd/2026-12-02-jellybear-v0.3.2/ws403-diagnosis.md.
- A 401 or 403 at the websocket handshake reports a rejected token (`on_rejected`) once,
  and that socket stops retrying.
- The service loop handles it like an HTTP 401 (`_auth_rejected`): renew with the stored
  password and rebuild the parts with a new socket, else show the one-time notice. It acts
  only for the current generation.
- Other handshake statuses keep the backoff.
- Websocket and catch-up log lines carry the connection id. A handshake failure logs its
  status and the next delay.
- The first socket up after a start that already ran the start catch-up does not run a
  "reconnect" catch-up.

### Task 6: never leave a music album that Kodi cannot open

Diagnosis: .superpowers/sdd/2026-12-02-jellybear-v0.3.2/music-diagnosis.md, Bug 1. Kodi's
album info waits forever when GetAlbum fails, which happens for an album with no song or no
artist link.
- A: a first sync of music writes each album in the same transaction as its first songs,
  as episodes do with their series. There is no album-only phase, so no album is committed
  or announced without a song. An album with no songs in Jellyfin is not written.
- B: drift repair treats our album without an album_artist row, or our song without a
  song_artist row, as drifted, and writes it again.
- Unit tests on a real temp MyMusic; the e2e uses a faultproxy delay on Audio and checks
  that every album opens its info page.

### Task 7: a click on a Browse song plays it (waits for the owner's pick: skin or add-on)

### Task 8: "Setup connection" becomes "Manage connections" everywhere

Settings action, menu entries, headings, en_gb and de_de ("Verbindungen verwalten"),
README, design, news.

### Task 7 (owner picked b): a Browse song plays on click in every skin

- In Browse, a song row is an action item (`IsPlayable` false, a plugin action URL). A
  click starts the song, and the rest of the album, from that song on, goes into Kodi's
  music playlist after it (as `browse_view.play_all` does with "Audio"). This works for
  every skin and every `myvideos.selectaction`.
- Browse songs get no resume point and no watched state. The README says so.
- The unit tests come first. The e2e runs on K21 and K22, in Nightcity and in Estuary:
  `selectaction` set to Info (3) and to Play, Input.Select on a track, then PAPlayer plays
  that track, the playlist holds the rest of the album, and a movie in Browse still behaves
  as before.
