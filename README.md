# Jellybear

Jellyfin add-on for Kodi 21 and 22, written from scratch. Add-on ID `plugin.video.jellybear`.

It syncs movies, shows, music videos and music into Kodi's own video and music libraries,
so every skin and widget shows them. A library set to Browse ("Durchsuchen") and the
server's playlists open as folders under the add-on instead; they write nothing to Kodi's
library. A connection is one server and one user; there can be several, to one or more
servers, each with its own libraries; you can give each connection a name. It keeps them
in step with the server through its websocket, plays over HTTP and reports playback,
resume points and watched state back to Jellyfin. When idle, its service stops within about
a second, so Kodi quits at once; during a sync or a repair at start it can take longer. It
changes only the rows it wrote itself, so it can run next to Jellyfin for Kodi, JellyCon or
PlexKodiConnect. If Jellyfin for Kodi (`plugin.video.jellyfin`) still has titles in the library, setup says
so and opens Jellyfin for Kodi's own "Remove libraries" ("Bibliotheken entfernen"), then
advises disabling it, so its titles do not show twice.

Design: `docs/design.md` (German).

## Install

    python tools/build_zip.py        # dist/plugin.video.jellybear-<version>.zip

In Kodi: Add-ons → Install from zip file. It needs `script.module.requests` and
`script.module.websocket`, which Kodi installs from its repository.

## Tests

    python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
    .venv/bin/pytest            # runs without Kodi
    .venv/bin/pytest -m kdev    # needs a running kodi-dev worker, see below

### End to end in kodi-dev

The `kdev` tests run against a worker of kodi-dev (`/workspaces/kodi-dev`) with this checkout
mounted as the add-on, one pool per Kodi version:

    cd /workspaces/kodi-dev
    KDEV_POOL=jellybear ./kdev pool up 1 --addon /dist/jellybear/plugin.video.jellybear
    KDEV_POOL=jellybear22 KDEV_KODI=22 ./kdev pool up 1 --addon /dist/jellybear/plugin.video.jellybear

Sign each worker in with two connections: `tester` with Movies and `nopass` with Shows
(each `--add USER[:LIB,LIB…]` is one connection with its own device id; without `--add` it
is `tester:Movies,Shows`). The seed sets the worker Jellyfin's `LibraryUpdateDuration` to 2 s,
so metadata edits reach Kodi without the 30 s wait. It also sets Kodi's video and music databases back to the pool's
template: Jellybear leaves alone the rows of a connection the new `jellybear.db` never
knew. It refuses the shared `pool-*` workers. Kodi must be stopped while the profile is
written; remove its container rather than only stopping it, since a restarted container
comes up without sound and every playback then waits 10 s. `kdev down` would stop Jellyfin
too, which the seed needs:

    docker stop kodi-dev-jellybear-0-kodi-1 && docker rm kodi-dev-jellybear-0-kodi-1
    .venv/bin/python tools/kdev_seed.py --instance jellybear-0 --add tester:Movies --add nopass:Shows
    /workspaces/kodi-dev/kdev -i jellybear-0 up

Each e2e file needs its own seed. Seed again before each file. The `--add` values below
replace the ones in the command above:

- `test_e2e.py`, `test_e2e_v02.py` and `test_e2e_v021.py`:
  `--add tester:Movies --add nopass:Shows`.
- `test_e2e_music.py`: `--add tester:Movies,Music --add nopass:Shows`. Run it right after
  the seed: it compares against the pool's music database, which the seed copies in.
- `test_e2e_musicvideos.py`: first `tools/kdev_musicvideos.py --instance NAME`, then the seed
  with `--add "tester:Movies,Music Videos" --add nopass:Shows`.
- `test_e2e_info.py`: as `test_e2e_musicvideos.py`.
- `test_e2e_browse.py` and `test_e2e_picker.py`:
  `--add "tester:Movies,Shows=browse,Music=browse"`.
- `test_e2e_migration.py`: only on `jellybear-1` and `jellybear22-1`, the workers with
  Jellyfin for Kodi signed in. It prepares the worker itself. Run its tests in file order. It is skipped while
  `jellyfin_kodi_move.MOVE_ENABLED` is off.
- `test_e2e_onboarding.py`: no seed; only on `jellybear-2` and `jellybear22-2`, with Jellyfin
  for Kodi signed in. It seeds Jellybear with no connection itself and puts the worker back
  at the end. Run its tests in file order. `KDEV_SCREENSHOTS=DIR` keeps the screenshots of
  the welcome and the check there.

Then, from this checkout, one file at a time:

    KDEV_INSTANCE=jellybear-0 .venv/bin/pytest -m kdev -v tests/kdev/test_e2e_music.py
    KDEV_INSTANCE=jellybear22-0 .venv/bin/pytest -m kdev -v tests/kdev/test_e2e_music.py

Run the Kodi 21 and the Kodi 22 worker one after the other, not at the same time.

`tools/kdev_run.sh WORKER FILE [-k EXPR]` does all of this for one file: it starts the worker
so the seed reaches Jellyfin, removes Kodi, seeds as listed above, stops when the seed fails,
marks Nightcity's tour done, starts Kodi and runs the file. Output and kodi.log go to
`kdev-out/`.

`tools/kdev_full.sh [PYTEST ARGS]` runs every file: it starts both Kodis first, then a Kodi 21
and a Kodi 22 lane side by side (workers -0, onboarding on -2), about 20 min; a summary lands in
`kdev-out/full-DATE/summary.txt`.

The workers run Nightcity from its live checkout. When that skin shows its tour at start,
the tour covers every window the tests open and they time out. Mark it done in the worker's
`addon_data/skin.nightcity/settings.xml` (`nc.onboard` set to `done`) while Kodi is stopped.

The service loads its code at Kodi's start: after a change, remove the Kodi container and
`kdev up` again, as above (Kodi 22 kept the old code over a plain `kdev restart`). Tests
that remove the `nopass` connection add it back where a later test needs it.

## Owner test of v0.3.3

Install the 0.3.3 zip over 0.3.2. Quit Kodi, watch an episode to the end on another
device (or mark it watched in Jellyfin's web page), then start Kodi: within a few seconds of
the start the episode shows as watched, without Refresh. A resume point set elsewhere shows
too.

Open a Browse library with more than 200 titles: it is one list, without "Mehr …", and the
skin's jump reaches every letter.

Disable your user in Jellyfin's dashboard while Kodi runs, open Jellybear (the library is
gone, "not reachable"), enable the user again and open Jellybear once more: within about
10 s the library is back, no new sign-in needed (`kodi.log`: "re-login of ... succeeded").

Play an episode with DTS-HD MA (or any file above 8 Mbit/s): the player info shows DTS, not
AAC, and `kodi.log` says "plays as DirectStream". Set Settings → Playback → Maximum bitrate to
4 Mbit/s and play it again: "plays as Transcode (…ContainerBitrateExceedsLimit)", and the DTS
track stays DTS.

## Owner test of v0.3.2

What only the box and a real server can show. Install the 0.3.2 zip over 0.3.1.

1. Albums that never opened (an old database with lost artist links): after the first start,
   open them in Kodi's music library. They open and list their songs; a second start changes
   nothing. `kodi.log` shows no repeated rewrite.
2. Revoke the token of the second connection in Jellyfin's dashboard while Kodi runs. With
   "remember password" on, it signs in again by itself (`kodi.log`: "re-login of ...
   succeeded") and live updates come back. Without it, Jellybear asks you once to sign in
   again.
3. Name a connection when adding it, rename it in "Manage connections …"; the new name shows
   in the list and the root at once, and the connection stays up.
4. Click a song in a Browse album, in Nightcity and in Estuary: it plays and the rest of the
   album follows in the music playlist. A song's context-menu Play also plays it.
5. In the library list, the marks show which libraries are on, and the cursor stays on the
   row you clicked.
6. Run Kodi's "Clean library" and note its time ("Operation took ... ms" in `kodi.log`).

## Owner test of v0.3.1

What only the box and a real server can show. Install the 0.3.1 zip over 0.3.0. Jellybear
moves its library rows in place at the next start; no connection syncs from scratch.

1. On a box with Jellyfin for Kodi set up, open Jellybear's settings, then "Verbindungen
   verwalten …" ("Manage connections …"), then add a connection. The address field is empty: Jellybear
   no longer copies the address or user from Jellyfin for Kodi. A server list shows only when
   the LAN search finds servers.
2. Add a connection with a big library set to Sync. The first sync's progress counts up about
   once a second while titles are written, not a whole page at a time.
3. After the update from 0.3.0, open a few movies and episodes you had watched or half
   watched. Watched marks and resume points are there, and no title shows twice.
4. In Nightcity, click a show in a Jellybear library: the episode info page opens. Open a
   movie from the related items of another movie: its info page opens.
5. In Arctic Fuse 3, open a Jellybear show from a home widget and from the library, and press
   Info on it: the show's episodes list and its info page open.
6. Run Kodi's "Clean library". After a few seconds the info page of a Jellybear title still
   opens, and a show keeps its place in widgets and favourites. Note the clean's time
   ("Operation took ... ms" in kodi.log) so the box figure can go into the cost line.
7. The Jellybear icon is the new gummy bear.

## Owner test of v0.3.0

What only the box and a real server can show. Install the 0.3.0 zip over 0.2.1. After
Kodi's restart the library is still there, no connection asks for setup and nothing is
synced again from scratch. `jellybear.db` moves to schema 4: 0.2.1 refuses a 0.3.0 file, so
going back means deleting `jellybear.db` and syncing again. 0.2.1 shows "jellybear.db ist von
einer neueren Version. Bitte die Datei löschen oder Jellybear aktualisieren." A Music or Music Videos
library that 0.2.1 stored as Off stays Off until you switch it on in the library dialog
(steps 1 and 9).

### Music

1. On Kodi 21 and on Kodi 22, open Jellybear's settings, then "Verbindungen verwalten …" ("Manage
   connections …"), your connection, then "Bibliotheken …" ("Libraries …"). After the
   upgrade your music library shows "Aus" ("Off"): press it once so it says "Synchronisieren"
   ("Sync"), then press "Fertig" ("Done"). Artists, albums and songs appear in Kodi's Music
   section. A local music source or Jellyfin for Kodi next to it keeps its entries.
2. Open an album and pick a song: it plays. Jellyfin's dashboard shows it playing under
   Jellybear. After you stop it, the song counts as played in Kodi and on the server.
3. Mark a song played or unplayed in Jellyfin's web client. Kodi follows within seconds.
4. Rename an album in Jellyfin. Kodi shows the new title within about a minute. Home widgets
   refresh, and no music source is scanned.
5. Run Kodi's "Clean library" for music. Jellybear's songs stay.
6. Switch the music library to "Aus" ("Off") in Jellybear. Its songs and albums leave Kodi; movies and
   shows stay.
7. A song with no artist tag, and a song with no album: both show in Kodi (the first under
   "[Missing Tag]"). A brand-new song with no album can take until the next catch-up.
8. From Kore or Yatse, playing a song by its id does not work. Playing it from the Kodi
   music window does. This is a known gap.

### Music videos

9. In Jellyfin, have a Music Videos library with a few clips (with `.nfo` files that name
   artist and album). Open "Bibliotheken …" as in step 1. After the upgrade the dialog shows
   Music Videos as "Aus" ("Off"). Press it until it says "Synchronisieren" ("Sync"), then
   "Fertig" ("Done").
10. In Videos, Music videos: the titles show, with artists (a clip with two artists shows
    both), album, year and genre. The primary image is the thumb. Check the look in the skin.
11. Play a clip and stop halfway. Jellyfin shows the position and Kodi offers to resume. Mark
    it played in Jellyfin's web client. Kodi shows it watched within about 10 s.
12. In Kodi, use "Reset resume position" on a clip. Jellyfin's position goes to 0.
13. Open the context menu on a clip. The "Jellybear …" entry is there. "Zu Favoriten
    hinzufügen" ("Add to favourites"): the clip shows as favourite in Jellyfin. "Metadaten
    aktualisieren" ("Refresh metadata"): Kodi shows "Metadaten werden aktualisiert".
14. Run "Clean library" in Settings, Media, Library. Kodi asks once per Jellybear connection
    path whether to remove it: answer No. The clips stay, or are back within a minute. Local
    music videos and other add-ons' rows are untouched.
15. Switch the Music Videos library to "Aus" ("Off"). The clips go; movies and shows stay. Switch it
    on again and they come back.
16. A clip whose artist or genre name contains " / ", and a clip with IMDb or other provider
    ids, next to a local and a PlexKodiConnect music video: the local and PlexKodiConnect
    clips do not change.

### Browse and playlists

17. Open "Bibliotheken …" as in step 1 and set your shows library (e.g. "Serien") to
    "Durchsuchen" ("Browse"): press it until it says so, then "Fertig" ("Done"). The Shows titles leave Kodi's library.
18. Open Add-ons, Video add-ons, Jellybear. The root lists your shows library, "Playlists" if you
    have Jellyfin playlists, and "Verbindungen verwalten …" ("Manage connections …") last.
19. Open the shows library, a series, a season. The episodes are in order, with art, length and watched
    marks as on the server.
20. Start an episode with the context menu entry "Abspielen" ("Play") or the Play key, not with OK (with
    OK the Nightcity info dialog opens and its play button may start another add-on's copy).
    In Jellyfin's web client, Dashboard, Active devices: the session must show the app
    "Jellybear", not "Kodi" and not "JellyCon". Watch a bit, stop. Within a few seconds the
    list shows the resume bar at that point, and the dashboard shows the same position.
21. In Jellyfin's web client, mark that episode watched. Open the season again: it shows
    watched, with no resume bar. Start it again from the context menu: Kodi does not ask to resume and it starts
    at 0:00.
22. Open a library with more than 200 titles set to Browse. Every title is in the one list, with no
    "Mehr …" ("More …") line; the skin's jump and a sort by name, descending, cover all of them.
23. Open Playlists, a playlist, then "Alle abspielen" ("Play all"). The playlist plays in order, and Kodi's
    playlist shows every title. On a playlist with only songs, the music playlist is used.
24. Open Add-ons, Music add-ons (or Video add-ons), Jellybear, your music library set to
    "Durchsuchen", an album, and play a song. It plays as music, Jellyfin's dashboard
    shows it, and after the stop the list shows the new state.
25. On a server with Music and Music Videos, the library dialog cycles "Synchronisieren",
    "Durchsuchen", "Aus" for each. Going from "Synchronisieren" to "Durchsuchen" removes the synced songs or clips from Kodi. Rows that are on
    ("Synchronisieren" or "Durchsuchen") carry Kodi's selected mark, "Aus" rows and "Fertig" do not, and the
    cursor stays on the row you pressed, also when you press it three times quickly.
26. On Kodi 21, play a title while a Browse folder is open. Kodi must not quit.
27. Set the shows library back to "Synchronisieren". The titles come back into Kodi's library.
28. The "Jellybear …" context entry shows on library movies, episodes and music videos. It
    does not show on entries in a Browse folder.

### Next to PlexKodiConnect and local sources

29. On a box with PlexKodiConnect (movies, shows and music), a local music source and a local
    music video source: write down the counts in Kodi's library first. Then let Jellybear do
    its first sync, remove one Jellybear library, and run "Clean library" (Kodi asks once per Jellybear
    connection path whether to remove it: answer No). The PlexKodiConnect
    and local titles are all still there, with their watched state, and the counts match the
    ones you wrote down. PlexKodiConnect's own sync still runs.

### Kodi 21 library flags

These need `<videolibrary><cleanonupdate>true</cleanonupdate></videolibrary>` in
`advancedsettings.xml` on Kodi 21.

30. Use a fresh Kodi profile with its own library (Settings, Profiles, add a profile with
    separate media info) or a test box, with no other library add-on. Add a connection with
    only Movies on. After the first sync the Movies entry on Home appears without a Kodi
    restart. Remove the connection, restart Kodi, check the Movies entry is gone, then add a
    connection with only Music Videos on: the Music videos entry appears the same way.
31. Open a Jellybear Browse folder, then change something on the server. The open list does
    not re-list while you are in it. It refreshes once you leave it.
32. A change in Jellyfin reaches Kodi without Kodi cleaning the library afterwards. An open
    library list outside Jellybear refreshes at once; widgets on their next refresh.

### Still open from 0.2.1

33. On the ARM box, time the removal of a large connection, and of a library switched to Off,
    now also a music library. It runs in short steps; playback and the menus stay usable
    meanwhile. Watch the memory with the 32 MB cache Jellybear asks of SQLite while a first
    sync runs.
34. A show with missing episodes in Jellyfin (the metadata knows them, no file): they do not
    appear in Kodi, and a catch-up after a Kodi restart stays quick.
35. "Refresh" in Kodi's information dialog on a Jellybear show and on an episode: the item
    stays in the library, or is back after the next catch-up, and keeps its watched state.
36. The number of shows, seasons and episodes in Kodi matches Jellyfin's (`Series,Season,Episode`
    under the library) once the first sync is done.
37. Make a collection in Jellyfin after the first sync. It shows in Kodi's movie sets after the
    next catch-up, or at once through the websocket.
38. On a box whose `userdata/Database` holds older or leftover `MyVideos*.db` files: `kodi.log`
    names the video database Jellybear opened ("video database 131 (kodi21)" or the Kodi 22
    number). It must be the one Kodi uses (Kodi logs "Running database version MyVideos..."). Check
    the same for music: "music database 83" on Kodi 21, or the Kodi 22 number, equal to
    Kodi's "Running database version MyMusic...". New titles show in Kodi's library.
39. Measure as for 0.2: first sync time, OK to picture, a change in Jellyfin's web client
    showing in Kodi (target under 10 s for watched state and resume points), no stutter
    while a sync runs.

### Live connection

40. Leave Kodi running for ten minutes with Jellybear signed in. `kodi.log` shows one
    "websocket of <connection id> open" per connection and no "ping/pong timed out" (0.2.1 dropped the
    connection every two minutes and caught up again). A watched mark set in Jellyfin's web
    client at the end still reaches Kodi within seconds.

### Welcome and Jellyfin for Kodi check

Steps 41 to 46 need a box where Jellyfin for Kodi is installed and has synced (it has a
`jellyfin.db`), in a profile of its own. Steps 41 to 45 run with no connection stored (step 42 expects the
welcome); step 46 needs one stored.

41. Fresh profile, no connection stored: open Jellybear. The welcome "Willkommen bei
    Jellybear" shows with "Einrichten" and "Abbrechen". Choose "Abbrechen" (or press Back):
    setup ends and nothing is stored. Open Jellybear again and choose "Einrichten". In
    Nightcity the first OK on the remote only focuses "Einrichten"; the second press goes on
    (Estuary needs one). Both are known (see Known gaps).
42. Profile where Jellyfin für Kodi has synced and is enabled: after the welcome, the dialog
    "Jellyfin für Kodi erkannt" comes before the server step, with "Jellyfin für Kodi
    öffnen", "Trotzdem weiter" and "Abbrechen". Choose "Abbrechen" (or press Back): setup
    ends and nothing is remembered.
43. Start again and choose "Jellyfin für Kodi öffnen". Jellyfin für Kodi's own "Bibliotheken
    entfernen" selection opens and Jellybear's setup ends. Jellybear stored no connection.
44. Remove its libraries there, then open Jellybear again (no connection is stored yet). The welcome comes, then
    "Jellyfin für Kodi ist leer – jetzt deaktivieren?". Answer "Ja": Kodi disables it
    (Einstellungen, Add-ons, Meine Add-ons: it shows as disabled). Setup goes on to the
    server step.
45. Get rows back first: enable Jellyfin für Kodi again, restart Kodi, let it sync. Do not
    enable it again while Kodi runs: that crashed Kodi 21 in kdev. Start setup and choose
    "Trotzdem weiter". Setup goes on. Leave and start setup again: the check is not asked
    again. It asks again only after a setup saw Jellyfin für Kodi off or empty, and it then
    holds rows again.
46. With a connection stored, choose "Verbindung hinzufügen" in "Verbindungen verwalten …":
    no welcome. While Jellyfin für Kodi holds rows, the check still comes. Without
    Jellyfin für Kodi installed or synced (no `jellyfin.db`) there is no dialog.

### Robustness next to PlexKodiConnect

47. Start Kodi while PlexKodiConnect writes a large batch (or right after one of its full syncs
    starts). Kodi shows no "Diese Kodi-Version kennt Jellybear noch nicht" ("This Kodi version is not
    known to Jellybear yet") notice. Jellybear starts syncing within 2 s after Kodi's database
    is free, or within 10 s once it stayed busy for more than a minute; `kodi.log` says
    "Kodi's database opened after N s busy". Playback reports work meanwhile.
48. In Kodi, use "Remove from library" on a Jellybear movie. It comes back within seconds
    (after playback ends, if a video plays), as Jellybear repairs the drift. If it comes back
    only after Kodi restarts, Kodi did not announce the removal: note it. A single title cannot
    be hidden; switch its whole library to "Aus" ("Off") or "Durchsuchen" ("Browse") instead.
    Play the title that came back on another client: that title shows watched in Kodi, and no
    PlexKodiConnect or local title changes. A PlexKodiConnect title taking the freed id before
    the repair is covered by unit tests only.
49. Stop Kodi, delete `addon_data/plugin.video.jellybear`, start Kodi, set Jellybear up again (the welcome comes first) and open its root. The
    entry "{count} Einträge einer früheren Jellybear-Installation (oder eines anderen
    Profils) entfernen" ("Remove {count} entries of a former Jellybear install (or another
    profile)") is there. Open it: the question warns that another profile sharing the
    database would lose its Jellybear titles. Answer Yes: the entries go. Albums and artists
    of the former install's music may stay as empty entries; Kodi's music "Clean library"
    removes them. While Jellybear runs without sync (Kodi's database locked, unknown or elsewhere), the entry
    is not shown.
50. Only if Kodi uses MySQL/MariaDB, or a sqlite database in another folder (`<host>`) or under another
    name (`<name>`) in `advancedsettings.xml`: a notice "Kodi nutzt eine andere Datenbank
    (z. B. MySQL/MariaDB). Jellybear synchronisiert dann nicht. Durchsuchen geht." ("Kodi uses
    another database (e.g. MySQL/MariaDB). Jellybear does not sync then. Browsing works.")
    shows, and Browse still works. With only the music database elsewhere the notice reads
    "Kodi hält die Musik in einer anderen Datenbank (z. B. MySQL/MariaDB). Jellybear
    synchronisiert dann keine Musik. Durchsuchen geht." ("Kodi keeps music in another database
    (e.g. MySQL/MariaDB). Jellybear does not sync music then. Browsing works.").
    Otherwise skip this step.

## Known gaps

- An album with no songs on the server does not show in Kodi.
- Metadata edits (titles, plots, artwork) reach Kodi only after Jellyfin announces them,
  which it holds back for its `LibraryUpdateDuration` (30 s by default, restarted by each
  further change). Watched state and resume points arrive at once.
- Kodi 22's Dolby Vision profile (`strHdrDetail`) stays empty: Jellybear writes the HDR type only.
- A library switched to Off or to Browse is removed from Kodi (its titles, watermark and
  progress); switched back to Sync it syncs from scratch.
- If `userdata/Database` holds a leftover `MyVideos` file newer than the one Kodi uses (e.g.
  a 151 on a Kodi that runs 150), Jellybear can pick the leftover one.
- A favourite that holds a 0.3.0 play URL still plays, but Kodi keeps its resume point and
  watched mark apart from the library title.
- Going back to 0.3.0 after 0.3.1 is not supported: 0.3.0 does not know the new play URLs
  and would write the titles again. Shows can appear twice; "Rebuild library" under 0.3.0
  clears it.
- Going back to 0.2 needs `jellybear.db` deleted (0.2 cannot read schema 4).
- Two large music libraries that share artists: each catch-up (reconnect, wake, idle beat) asks the server for all ids of the second
  library, about 100 requests for 100 000 songs.
- Kodi's `removed_link` table grows on a Jellybear-only music library until a local music scan runs.
- `advancedsettings.xml` is read from the master profile only (`special://userdata`); a profile's own
  file is not read.
- With Kodi's music database elsewhere, the artwork pass repeats at each start.
- A permanent error opening Kodi's database (not a busy one, e.g. a read-only file system)
  leaves sync off until it clears (tried every 10 s), with only one line in `kodi.log`.
- Favourites are kept on the server only; Kodi shows no favourite mark yet.
- A change of Kodi's GUI resolution (which sets the artwork sizes) is applied after Kodi
  restarts.
- When Jellyfin refuses a page of a listing and also the ids of that page, the page is
  skipped; its titles come with a later catch-up.
- A changed password on the server: Jellybear sends a refused saved password only once and
  then deletes it; use "Neu anmelden" with the new one.
- With "HTTPS-Zertifikat prüfen" off the certificate is not pinned: any certificate is
  accepted for that connection while the check stays off.
- Playback reports and media segments wait at most 3 s to connect and 5 s to read; a skip
  can lag behind a slow sync call on the server by up to that long. A playback thread with
  its own connection comes in a later version.
- Kodi 21 with `cleanonupdate` on gets no video scan from Jellybear (Kodi would clean after
  each one): open lists refresh at once, widgets on their own next refresh. Inside a
  Jellybear Browse folder the list stays as it is until you leave it. Jellybear also sends
  one empty music scan per change, of a folder that does not exist, so Home's library
  entries follow. No music source is scanned and nothing is cleaned.
- On Kodi 21, keep Jellybear enabled when Kodi cleans the library (also "clean on update"
  after a local scan). Otherwise its shows get new ids after re-enabling: widgets and
  favourites of those shows break (the server's state comes back).
- Kodi's "Clean library" asks once per Jellybear connection path whether to remove it
  (Kodi cannot look into a plugin path); after a clean Jellybear writes back what it took.
  Shows and show libraries Kodi checks with Jellybear itself, so shows keep their ids.
- That check starts Jellybear once per show and show library at each Kodi clean (Kodi 22:
  once per show library): about 25 ms each on a PC, more on a box.
- "Refresh" on Kodi's info page of a Jellybear show shows Kodi's "Unable to connect" error
  and changes nothing; refresh it through Jellybear's own context menu entry instead.
- A removal of a connection or library that Kodi stops in the middle (e.g. a quit) leaves
  the rest for the next start, which then syncs that library from scratch.
- "Show button" ("Knopf zeigen") for media segments acts like "Nothing" unless the skin
  shows the segment buttons itself (the contract is in Nightcity's docs/segments.md); there
  is no add-on button.
- Jellybear's own removal of Jellyfin for Kodi's rows is off in this version
  (`MOVE_ENABLED = False`): Jellyfin for Kodi removes its rows itself, through its
  "Remove libraries". What must be fixed before it is switched on again is listed in
  `docs/design.md`, "Vorbedingungen, um das Entfernen wieder einzuschalten".
- Nightcity: on the welcome, the first OK on the remote only focuses "Einrichten"; a
  second press goes on. Estuary needs one press.
- The Jellyfin for Kodi check runs only at setup. A Jellyfin for Kodi installed, enabled or
  synced after the setup is never mentioned.
- With Kodi's video library in another database (MySQL/MariaDB), the Jellyfin for Kodi check
  still says titles would show twice, although Jellybear only browses there.
- When Jellyfin for Kodi is enabled but its `jellyfin.db` cannot be read (a schema change, a
  locked file), the check shows as if it held rows; "Trotzdem weiter" is remembered.
- If Kodi refuses to disable the empty Jellyfin for Kodi, this is logged and not offered
  again.
- Other Jellyfin add-ons (Jellyfin for Kodi, JellyCon) installed next to Jellybear may react
  to its titles in the library, e.g. a reset or a sync there can touch them.
- Kodi writes the URL of each title it plays into `kodi.log`, with the connection's token in
  `ApiKey=`. After sharing a log, use "Neu anmelden" for that connection: it ends the old token.
- Music: playing a song by its id from Kore or Yatse does not work on Kodi 21 or 22. Playing it
  from the music window does.
- Music: there is no gapless playback between songs.
- Music: a play state set in Kodi reaches the server only through the stop report of a
  playback.
- Music: a new song with no album, added while Kodi runs, shows at the next catch-up (a Kodi
  start, a reconnect, or 15 minutes idle).
- Music: two music libraries that share an artist make the second one slower at each
  catch-up on a big library.
- Music: no context menu entries, discography, moods or styles yet. Jellybear writes music
  only for Kodi 21 and Kodi 22.
- Music: with no usable music database, a song's play state from the server waits until the
  music library is back.
- Music: a locked or damaged `MyMusic` database shows "This Kodi version is not known". Music
  stays off for that run; video sync goes on.
- Music videos: Kodi rewrites a clip's whole row when a play state from the server reaches it
  (empty fields become "" or -1). Artist or genre names that contain " / " can leave extra
  genre or studio rows made by Kodi.
- Music videos: a new clip added while Kodi runs can show up late, because Jellybear asks the
  server for its library first. While that call fails, it waits for the next catch-up.
- Browse: the info dialog (the Nightcity default for OK) on a Browse episode can open and play
  another add-on's copy of the same episode. Use the context menu or the Play key.
- Browse: a song starts on click and queues the rest of its album or playlist from that song on,
  in the server's order (not the view's sort), up to the end of the page it was clicked on.
  Kodi keeps no resume point for it and Jellybear sets none; its play count comes from the server.
- Browse: a title with no runtime on the server gets no resume point from Jellybear, so Kodi's
  own bookmark can show.
- Browse: a folder that stays open while the server changes shows the old state until you
  leave it and open it again. After a stop, the resume bar can also show the old point until
  then.
- Browse: if two busy dialogs open at once, Kodi quits (a known Kodi problem). It was seen once
  on Kodi 21 when a title was played while a Browse folder was being listed.
- Browse: a server that needs more than 15 s for a page shows as "server not reachable". With
  several servers down, only one notice shows per open of the root; the others go to the log.
- Browse: a playlist with songs and videos plays as a video playlist.
- Browse: Kodi keeps its own bookmark rows for the plugin URLs it plays, and does not clean
  them.
- Browse: on a box without a music database the library dialog still offers Sync for music.
- Browse: on Windows the Browse entries are missing from the add-on root. The target is
  CoreELEC.
- Kodi 22 is written up to `MyVideos151`. A newer Kodi waits for a release.
