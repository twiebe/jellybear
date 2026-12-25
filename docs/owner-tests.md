# Owner tests

What only a real box and a real server can show, per version. Newest first.

## v0.4.2

Empty folder: open an empty playlist, and a Browse folder filtered to nothing. The list is
empty, with no "Hier ist nichts" ("Nothing here") line and no error; Nightcity shows its empty
state. Back goes one step back (the filter first, then the folder).

Playlist: a playlist lists only its titles, with no "Alle abspielen" ("Play all") line. Kodi's
context menu on the first title, "Ab hier abspielen" ("Play from here"), plays the playlist in
order.

## v0.4.0

Filter: in a Browse movie folder, context menu, "Filtern …" ("Filter …"). Pick a genre and a
resolution, then "Ergebnisse zeigen" ("Show results"): the list shrinks to matching titles. In
Nightcity the filter pill above the list does the same. Back undoes the filter, Back again goes
one folder up, also with Kodi's ".." entries hidden.

Add to playlist: open the context menu of a synced movie, "Jellybear …", "Zu Playlist
hinzufügen …" ("Add to playlist …"). Only your video playlists are listed, under "Neue
Playlist …" ("New playlist …"). Tick two, OK: one notification, and both playlists hold the
movie in Jellyfin's web client. Open it again: both show "(schon drin)" ("(already in)").

In a Browse music folder, open the context menu of an album, "Jellybear …", "Zu Playlist
hinzufügen …" ("Add to playlist …"), tick "Neue Playlist …", OK, type a name: a new audio playlist
with the album's songs in track order. Open Jellybear's Playlists folder: the new playlist
is there at once. A season or a series has no such entry. On a library album of a local
source, "Jellybear …" answers "Kein Titel von Jellybear" ("Not a Jellybear title"); Kodi
gives an album no path to tell ours apart.

Delete from server: first in Jellyfin's dashboard, Users, your user, allow "Löschen von
Medien" ("Allow media deletion") for a library with a title you can spare (a copy). In Kodi
its context menu, "Jellybear …", has "Vom Server löschen …" ("Delete from server …"). The
question names the title and says the files go; No is focused. Answer Yes: the title leaves
Kodi within a few seconds, and its file is gone on the server. On a Browse series the
question names the number of episodes, and the list shows it gone right after. Without the
right, or with "Löschen vom Server anbieten" ("Offer deleting from the server") off in the
add-on settings, the entry is not there. If the server cannot remove the files (a read-only
share), a dialog says so and the title stays.

## v0.3.3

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

## v0.3.2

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

## v0.3.1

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

## v0.3.0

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
23. Open Playlists, a playlist, and on its first title Kodi's context menu "Ab hier abspielen"
    ("Play from here"). The playlist plays in order, and Kodi's playlist shows every title.
24. Open Add-ons, Music add-ons (or Video add-ons), Jellybear, your music library set to
    "Durchsuchen", an album, and play a song. It plays as music, Jellyfin's dashboard
    shows it, and after the stop the list shows the new state.
25. On a server with Music and Music Videos, the library dialog cycles "Synchronisieren",
    "Durchsuchen", "Aus" for each. Going from "Synchronisieren" to "Durchsuchen" removes the synced songs or clips from Kodi. Rows that are on
    ("Synchronisieren" or "Durchsuchen") carry Kodi's selected mark, "Aus" rows and "Fertig" do not, and the
    cursor stays on the row you pressed, also when you press it three times quickly.
26. On Kodi 21, play a title while a Browse folder is open. Kodi must not quit.
27. Set the shows library back to "Synchronisieren". The titles come back into Kodi's library.
28. The "Jellybear …" context entry shows on library movies, episodes, music videos, songs
    and albums, and on the same kinds and home videos in a Browse folder. It is the last entry
    unless another add-on adds one. It does not show on a library, a plain folder or an artist.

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
