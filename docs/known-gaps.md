# Known gaps

What Jellybear does not do yet, or does differently from what you might expect.

- An album with no songs on the server does not show in Kodi.
- Metadata edits (titles, plots, artwork) reach Kodi only after Jellyfin announces them,
  which it holds back for its `LibraryUpdateDuration` (30 s by default, restarted by each
  further change). Watched state and resume points arrive at once.
- Kodi 22's Dolby Vision profile (`strHdrDetail`) stays empty: Jellybear writes the HDR type only.
- A library switched to Off or to Browse is removed from Kodi (its titles, watermark and
  progress); switched back to Sync it syncs from scratch.
- If `userdata/Database` holds a leftover `MyVideos` file newer than the one Kodi uses (e.g.
  a 151 on a Kodi that runs 150), Jellybear can pick the leftover one.
- A film split into several files (`-cd1`, `-cd2`) plays its first file only. Kodi 22 can play
  them as one, but only if the library entry itself lists all files; Kodi 21 cannot open such
  an entry.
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
- Kodi writes the URL of each title it plays into `kodi.log`. For a transcoded title it holds
  the connection's token in `ApiKey=` (Jellyfin refuses a transcode without it). After sharing
  such a log, use "Neu anmelden" for that connection: it ends the old token.
- Music: playing a song by its id from Kore or Yatse does not work on Kodi 21 or 22. Playing it
  from the music window does.
- Music: there is no gapless playback between songs.
- Music: a play state set in Kodi reaches the server only through the stop report of a
  playback.
- Music: a new song with no album, added while Kodi runs, shows at the next catch-up (a Kodi
  start, a reconnect, or 15 minutes idle).
- Playlists: a series or a season cannot be added. Jellyfin copies a folder into a playlist
  as its episodes of that moment, so the playlist would not grow with new ones. The
  "Jellybear …" entry shows on every album of Kodi's music library, also on local ones,
  since Kodi gives an album no path that tells ours apart; there it answers "Not a
  Jellybear title".
- Music: two music libraries that share an artist make the second one slower at each
  catch-up on a big library.
- Music: no discography, moods or styles yet. Jellybear writes music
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
- Playlists: Jellyfin itself drops the entries of a playlist whose media went missing at a
  library scan, so a playlist can come back empty. Jellybear does not change playlists on
  its own.
- Browse: Kodi's own "Mark as watched", "Mark as unwatched" and "Reset resume position" do not
  reach the server for a Browse title, so the list shows the old state again. Kodi changes
  only its own database for a title outside its library and tells no add-on. Use the ones
  behind "Jellybear …"; Kodi's cannot be hidden. They are there for videos only, not for
  seasons, shows or songs, and a change made while the server is unreachable is not kept for
  later.
- Browse: a user the server does not let change play states cannot mark a title watched or
  reset the resume point of a watched one from the list; a dialog says so.
- Browse: artists and collections have no "Jellybear …" entry, and no title there has "Refresh
  metadata".
- Browse: Kodi keeps its own bookmark rows for the plugin URLs it plays, and does not clean
  them.
- Browse: on a box without a music database the library dialog still offers Sync for music.
- Browse: a Home Videos and Photos library opens in Browse only, with its folders and videos. Its photos are left out: Jellybear is a video add-on.
- Browse: on Windows the Browse entries are missing from the add-on root. The target is
  CoreELEC.
- Kodi 22 is written up to `MyVideos151`. A newer Kodi waits for a release.
- Bookmarks on the server follow a title by its TMDb or IMDb id (an episode by its show's
  ids and its season and episode number). A title without such ids is followed by its
  Jellyfin id, so when Jellyfin re-creates it (e.g. after the file moved) its bookmarks stay
  with the old id and do not come back.
- Bookmarks are synced when playback stops and before a title plays; Kodi's bookmark
  thumbnails stay on the box that made them, other boxes show the chapter image or the
  backdrop instead. Two boxes that save within the same moment (between one box's read and
  write of the server's bookmark list, a few milliseconds) can lose the other's change;
  later changes are caught when Jellybear reads the list back after writing.
- Several Jellyfin users on the same server address in one Kodi profile share Kodi's
  bookmarks: Kodi files them under the stream address, which carries no user. Each user's
  server list then gets the bookmarks set while any of them watched.
- If the server's bookmark list is deleted, reset or restored from a backup, each box writes
  its bookmarks back: a list a box has not synced with before only adds, never deletes.
- A bookmark deleted in Kodi counts only when Jellybear saw the play: deleted while Kodi
  played something else of ours, or in a play whose stop Jellybear missed (Kodi killed),
  it comes back with the next sync.
- If another add-on empties Kodi's files table during a play and Kodi re-creates the
  playing file's row under its old id, Jellybear cannot tell, and the bookmarks the title
  had at play start count as deleted.
- An episode whose series the server does not return (e.g. hidden by a parental rating)
  is left out of the bookmark sync until it does.
