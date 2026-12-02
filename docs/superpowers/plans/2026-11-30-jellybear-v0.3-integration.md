# Jellybear v0.3 integration (0.3.0 release candidate)

Branch v0.3 in /dist/jellybear-v0.3, base 76b2180 (music, music videos, browse merged).
Owner decisions: /dist/jellybear/.superpowers/v0.3/integration-notes.md.
Common rules: /dist/jellybear/.superpowers/v0.3/common-brief.md (no push, no merge,
lowercase Conventional Commits without trailers, check-before-DONE list, Opus reviews only).

## Global Constraints

- One item's, page's or series' server error never stops a sync.
- Jellybear never touches rows it does not own (PlexKodiConnect, local sources, Jellyfin for
  Kodi share the Kodi DBs).
- Kodi 21 (MyVideos131/MyMusic83) and Kodi 22 (MyVideos150+/MyMusic84+) both supported.
- Writes only under the write lock; StoreBusy handled.
- Unit tests: `.venv/bin/pytest -n auto` in /dist/jellybear-v0.3, all green before commit.
- Commit messages: `type(scope): subject`, all lowercase, imperative, no trailers.
- Code comments and docs: English in code, German in docs/design.md (as the file is).

## Task 1: the library signal: drop NotifyAll, keep Library.HasContent right on Kodi 21

Facts proven in kdev (2026-11-30, controller probe, empty Kodi DBs, HasContent queried
before the first sync so Kodi caches false):

- Kodi caches `Library.HasContent(...)` in CLibraryGUIInfo. Only `ResetLibraryBools()`
  (end of a video scan or a music scan, profile load) or Kodi's own DB transactions
  recompute it. Jellybear writes straight into the DB, so only its refresh scan resets it.
- Kodi 21 with `<videolibrary><cleanonupdate>true`: Jellybear sends no video scan
  (`KodiJsonRpcSignal._refresh_only`, only `Container.Refresh`). Result: after a first sync
  of Movies only, or of Music Videos only, HasContent(movies)/(musicvideos) stays false for
  good (until Kodi restarts). With Music in the same sync it turned true, because the music
  signal's `AudioLibrary.Scan` of the missing dir ran.
- `AudioLibrary.Scan` of a missing dir on Kodi 21 logs "does not exist - skipping scan",
  runs no clean, and calls `ResetLibraryBools()`, which resets every library flag (movies,
  tvshows, musicvideos, music). Sent by hand on the worker, HasContent(musicvideos) went
  false -> true within 3 s.
- Kodi's `updatelibrary(music, ...)` builtin (what AudioLibrary.Scan calls) STOPS a running
  music scan instead of starting one. So no second AudioLibrary.Scan may go out while one
  runs or has just been sent; KodiMusicSignal already guards this (`_busy`: grace +
  `Library.IsScanningMusic`).
- `NotifyAll(plugin.video.jellybear, library)` has no consumer; the owner removes it.

Requirements:

1. Remove `first_content` everywhere: `ports/kodi_signal.py`, `adapters/kodi/signal.py`,
   `adapters/kodi/music_signal.py` (RoutedSignal), `tests/fakes.py`, the `sync_service`
   call in `first_sync` (and whatever only existed to feed it, e.g. `run.fresh`, if nothing
   else uses it), and the tests asserting it (`tests/adapters/test_kodi_signal.py`,
   `tests/adapters/test_music_signal.py`, any sync_service test).
2. Kodi 21 refresh-only mode: whenever the video signal refreshes (the place where it now
   sends `Container.Refresh` instead of a scan), Kodi's library flags must also be reset by
   one `AudioLibrary.Scan` of the add-on's missing dir
   (`<addon profile>/no-such-dir/`, showdialogs false), so `Library.HasContent` follows the
   first content (and the last removal) without a restart.
   - Exactly one music scan per signal round: when `RoutedSignal` has a music signal, route
     the flag reset through that `KodiMusicSignal` (its `batch_written`/`tick` guards), so a
     batch that wrote video and music sends one scan, not two.
   - When there is no music signal (music DB missing or broken, `RoutedSignal(video, None,
     ...)`), the flag reset still happens through a `KodiMusicSignal` instance used only
     for scans (no play-state routing to it). It is ticked like the music signal, so a scan
     held back by a busy music scanner goes out later.
   - Not on Kodi 22 and not on Kodi 21 without cleanonupdate: there the video scan of the
     missing dir resets the flags itself; no extra music scan.
   - The reset does not wait for the end of video playback (only Container.Refresh does,
     design 7.4): route it at batch time.
   - Expose what RoutedSignal needs from KodiJsonRpcSignal as a small read-only property
     (e.g. `refresh_only`), not by reaching into private fields.
3. Update the module docstring of `music_signal.py` and comments so they state the new rule.
4. `docs/design.md`: delete the line "Erste Inhalte einer Art: zusätzlich
   `NotifyAll(plugin.video.jellybear, library)`." and extend the Kodi 21 cleanonupdate
   bullet (line ~341): there also one `AudioLibrary.Scan` of the missing dir goes out,
   because Kodi 21 caches `Library.HasContent` and only a scan resets it; a music scan of
   a missing dir runs no clean. In German, matching the file's style.
5. Tests first (TDD): unit tests for RoutedSignal routing (video written + refresh_only ->
   one music scan; video+music written -> one music scan; refresh_only false -> none;
   music None -> the scan-only instance scans and is ticked), and a KodiJsonRpcSignal test
   for the property. Use the existing fakes/stubs in tests/adapters/test_music_signal.py
   and test_kodi_signal.py.
6. Composition (`composition.py` ~line 439): build the scan-only KodiMusicSignal when the
   music store is None and pass it to RoutedSignal. Keep the change small.
7. No kdev work: the controller writes and runs the kdev proof. Do not touch kdev workers.

## Task 2: README and docs for 0.3.0

Inputs: the step ledger digest
`/tmp/claude-1000/-workspaces-kodi-repo/310c2939-6b2c-4bd7-b8ad-7431651b169a/scratchpad/v03-ledger-digest.md`
(sections 1-5), the integration ledger
`/dist/jellybear-v0.3/.superpowers/sdd/2026-11-30-jellybear-v0.3-integration/progress.md`
(rulings, parked items), and the current README.md.

Requirements (README.md, English, the file's own plain style: short sentences, no
marketing, no bold, no emoji):

1. Intro: say it syncs movies, shows, music videos and music into Kodi's own video and
   music libraries, and that libraries set to Browse ("Durchsuchen") and the server's
   playlists open as folders under the add-on without writing to Kodi's library.
2. Tests section: the e2e files and the seed each needs (copy from each test file's
   docstring): test_e2e.py / test_e2e_v02.py / test_e2e_v021.py with
   `--add tester:Movies --add nopass:Shows`; test_e2e_music.py with
   `--add tester:Movies,Music --add nopass:Shows` right after the seed;
   test_e2e_musicvideos.py with `--add "tester:Movies,Music Videos" --add nopass:Shows`
   after `tools/kdev_musicvideos.py --instance NAME`; test_e2e_browse.py with
   `--add "tester:Movies,Shows=browse,Music=browse"`. Re-seed before each file. Kodi 21 and
   22 workers one after the other, not at once.
3. Replace "## Owner test of v0.2.1" with "## Owner test of v0.3.0": first a short paragraph
   on the upgrade (install the 0.3.0 zip over 0.2.1: library stays, no new setup, no
   resync; a music video library stored as Off in 0.2.1 stays Off until switched on in the
   library dialog; jellybear.db stays schema 3). Then numbered box checks, grouped under
   plain sub-headings (Music, Music videos, Browse and playlists, Next to PlexKodiConnect
   and local sources, Kodi 21 library flags), built from digest section 3 (A, B, C) and
   these additions:
   - Kodi 21 with `<videolibrary><cleanonupdate>true</cleanonupdate>`: on a Kodi with an
     empty video library, add a connection with only Movies (no music): after the first
     sync the skin's Movies entry on Home appears without a Kodi restart
     (Library.HasContent(movies)); same for a library with only music videos.
   - Kodi 21 with cleanonupdate: while a Jellybear browse folder is open, a change on the
     server does not re-list the folder; the open list refreshes once you leave it.
   - The "Jellybear …" context entry shows on library movies, episodes and music videos,
     and does not show on browse entries.
   - Coexistence: on a box with PlexKodiConnect (movies/shows and music) and a local music
     source and a local music-video source: after Jellybear's first sync, a removal of a
     Jellybear library and a "Clean library", PKC's and the local titles are all still
     there with their watched state; PKC's own sync still runs. Compare the counts in
     Kodi's library before and after.
   Keep the music step's item 9 out (it named the removed NotifyAll). Keep the v0.2.1 items
   still worth a check only if the digest says they stay open (e.g. the certificate check
   and the password check can go; the ARM removal timing stays, now also for a music
   library).
4. Known gaps: drop "Durchsuchen comes with the next steps" and "Music and music videos come
   in a later version". Add the user-visible open gaps from digest section 2 (music, music
   videos, browse), one line each, plain wording a Kodi user understands, plus from the
   integration ledger: with no usable music database, a song's play state from the server
   waits until the music library is back; a locked or damaged MyMusic shows "This Kodi
   version is not known"; on Kodi 21 with cleanonupdate Jellybear sends one empty music
   scan per change so Home's library entries follow (no music source is scanned). Update
   the existing Kodi 21 cleanonupdate gap accordingly. Do not list internal hygiene items.
5. docs/design.md is German and already updated for the signal; only check it says nothing
   about NotifyAll library any more.

No code changes. One commit: `docs(readme): describe 0.3.0 and its owner test`.

## Task 3: the websocket drops every two minutes

Found in the integration e2e (all kdev workers, every Kodi log: "websocket error: ping/pong
timed out" exactly 120 s after each "websocket open", then a reconnect and a catch-up).
Controller probe (websocket-client 1.6.4, the version Kodi's Omega repo ships as
script.module.websocket, against the worker's Jellyfin; ping_interval 25, 30 and 45, ping
timeout 10, KeepAlive every ForceKeepAlive/2 = 30 s): every run ends at 120.0 s with an
on_pong the client never asked for, then "ping/pong timed out". ASP.NET Core (Jellyfin's
Kestrel) sends an unsolicited Pong frame as its keep-alive every 2 minutes
(WebSocketOptions.KeepAliveInterval). websocket-client's check
(`_app.py` `check()`: `has_pong_arrived_too_late = last_pong_tm - last_ping_tm > ping_timeout`)
reads that unsolicited pong as a late answer to the last ping and raises. Jellyfin answers
each client KeepAlive message with a KeepAlive message (seen in the probe).

Requirements (adapters/jellyfin/websocket.py, tests in the existing websocket tests):

1. Do not pass `ping_timeout` to `run_forever` any more (keep `ping_interval=30`, which
   keeps NAT and proxies awake). The library then never raises the false timeout.
2. Keep detecting a dead connection ourselves: record the monotonic time of every message
   received (`_on_msg`, and `_on_open`). The keepalive loop (it already runs every
   ForceKeepAlive/2 seconds) closes the app when nothing arrived for longer than
   `2 * interval + 10` seconds, with one info log line ("websocket silent for N s,
   reconnecting"); `run_forever` then returns and the existing reconnect loop with backoff
   takes over. No watchdog without ForceKeepAlive (as now: no keepalive thread).
3. Use the injected clock (`self._clock.monotonic()` / `wait`) so it is unit-testable;
   no real sleeps in tests.
4. A comment at the run_forever call says why there is no ping_timeout (one or two lines,
   naming the unsolicited pong).
5. TDD; the full suite green. Commit: `fix(websocket): stop dropping the connection every
   two minutes` with a one-line body giving the why (Kestrel's unsolicited pong).

## Task 4: fix wave after merging the migration

Merge f9f3a43 (v0.3-migration into v0.3). Opus seam review:
`/dist/jellybear-v0.3/.superpowers/sdd/2026-11-30-jellybear-v0.3-integration/merge-review.md`.
Fix, each with a failing test first:

1. Review I1: offer the removal at the end of a setup (`should_offer`) only when at least one
   library of the connections is on Sync. A connection with every library on Browse or Off
   gets no offer; the root entry (neutral text) stays.
2. Review I2: a missing `jellyfin.db` (jellyfin-kodi installed, never synced) means nothing to
   remove: no root entry, no offer, the jellyfin-kodi hint shows as before the migration
   step. A file that exists but is locked or malformed stays "pending" (as now).
3. Review M1: after a move run with nothing left pending, refresh the open list once
   (Container.Refresh), as `_retry` already does, so the root entry goes.
4. Review M2: when music rows of jellyfin-kodi are kept only because MyMusic is unusable, the
   end message must not say "try again later"; reuse the existing strings if one fits,
   else add one string in the migration range 32289 (en_gb + de_de, test_strings).
5. Review M4: a router test with the move entry and browse entries on the same root, checking
   the order error line, move entry, browse libraries, playlists, setup.
6. Browse open point: on a box without a usable MyMusic (music store None), the library
   dialog offers only Durchsuchen and Aus for a music library, not Synchronisieren. A music
   library stored on Sync there stays stored (no rewrite); the dialog shows it as it is.
7. Browse open point: `browse_sources` in the service loop drops the browse client of a
   connection once that connection is removed (no growth until restart).
8. Browse open point: composition must not call the private `Servers._rejected`; add a public
   method on Servers and use it.

Do not change anything else. Full suite green. One commit per item, lowercase Conventional
Commits, no trailers.

## Task 5: README for the jellyfin-kodi removal

Inputs: README.md (0.3.0 sections exist), the migration ledger and reports in
`/dist/jellybear-migration/.superpowers/sdd/2026-11-30-jellybear-migration/` (progress.md,
task-6-report.md, final-fix-report.md), the migration plan
`docs/superpowers/plans/2026-11-30-jellybear-migration.md` (R-M1..R-M10 rules), the merge
review and Task 4 review in the integration ledger folder. Same plain style as the README.

1. Intro: it still changes only the rows it wrote itself, with one exception the user
   starts: removing the rows Jellyfin for Kodi (plugin.video.jellyfin) wrote, so its titles
   do not show twice. Say what it removes (Jellyfin for Kodi's movies, shows, episodes,
   music videos and songs as recorded in its own `jellyfin.db`, plus their artwork/links and
   path rows nothing else uses) and what it never touches (Jellybear's, local, PKC and other
   add-ons' rows, and a row whose ids no longer match Jellyfin for Kodi's record).
2. Tests section: add `test_e2e_migration.py`: only on jellybear-1 and jellybear22-1 (the
   workers with Jellyfin for Kodi signed in); it prepares the worker itself; run its tests in
   file order.
3. Owner test: a new sub-heading "Removing Jellyfin for Kodi's entries" with numbered steps
   continuing the numbering (renumber later steps if you insert before them; keep step
   references consistent). Cover:
   - Before: note counts (movies, shows, episodes, music videos, songs) in Kodi and which
     playback mode Jellyfin for Kodi uses (its settings: add-on paths or native/direct
     paths, `useDirectPaths` in its settings.xml). The direct-path question: on a box with
     direct paths, a local source that points at the same share must keep all its titles
     after the removal, and the share's path rows stay.
   - At the end of setting up a connection with at least one library on Synchronisieren, the
     offer appears (German label "Einträge von Jellyfin für Kodi entfernen" with English in
     brackets, from strings.po 32280/32282); with every library on Durchsuchen or Aus there
     is no offer. The root entry stays while something is left.
   - Yes: a progress notice, then the result notice with the count; Jellybear's titles, PKC's
     and local titles keep their watched state and resume points; counts match "before" minus
     Jellyfin for Kodi's titles.
   - The advice to disable or uninstall Jellyfin for Kodi afterwards; disable it in Kodi's
     add-on settings, not by re-enabling and disabling while Kodi runs (re-enabling it in a
     running Kodi 21 crashed Kodi in kdev).
   - Interrupt: quit Kodi during a large removal; at the next start it continues by itself
     and finishes with a notice; the root entry goes once nothing is left.
   - Second run: the root entry is gone, or says nothing is left.
   - A box with Jellyfin for Kodi installed but never synced (no jellyfin.db): no entry, no
     offer.
4. Known gaps: rows whose ids Jellyfin for Kodi's mapping no longer matches (stale mapping)
   stay and may show twice until removed by hand; with no usable music database its songs
   stay (the notice says so); music videos are removed by the same rules but kdev had none of
   Jellyfin for Kodi's music videos to test; the root reads jellyfin.db at each open (slower
   root with a large library); with no music database and music as the only library on Sync,
   the offer still appears and a Yes removes only Jellyfin for Kodi's video titles; an
   unmapped leftover file row of Jellyfin for Kodi stays (orphan). Check each against the
   ledgers before writing; drop one the code contradicts.
5. Do not touch addon.xml or design.md. One commit: `docs(readme): describe removing jellyfin
   for kodi's entries`.
