# Bookmarks on the server (research)

Question: can Jellybear keep Kodi's user bookmarks (`bookmark.type = 0`) on the Jellyfin
server, without a server plugin, through the user's DisplayPreferences? Researched on
2026-12-10 against Kodi 21.3 (`Omega` f8815ee40f), Kodi master (9c3d30538c), the
`22.0rc2-Piers` tag kodi-dev builds Kodi 22 from, and Jellyfin `v12.3` (06de749d43). The
live tests ran on the kodi-dev workers `bm-0` (Kodi 21.2) and `bm22-0` (Kodi 22.0rc2), both
with Jellyfin 12.3.0. Screenshots and the probe output are in
`/tmp/claude-1000/-workspaces-kodi-repo/9ad107c9-4fcd-4439-a9d9-a369ae2e5921/scratchpad/bookmarks/`
(not kept in the repository).

## Recommendation

Yes, it works, but the reason to do it is a different one than expected. A Jellybear rebuild
does **not** lose bookmarks: Kodi files them under the stream URL, a files row Jellybear
never owns (see 2), and neither does Kodi's "Clean library" (tested). They get lost when
the Kodi database goes (new box, new profile, a reinstall) or is emptied: Jellyfin for Kodi's
"Perform local database reset" deletes every row of every video table, bookmarks included,
the likely cause of the owner's loss (see "Loss cases"). They never travel to a second box. They also hide when the URL Kodi plays
changes: another server address, or a transcode instead of a direct play.

So the feature is "bookmarks follow you across boxes and reinstalls", and its shape is:

- **Store:** one DisplayPreferences document per user, id `jellybear-bookmarks`, client
  `jellybear`, `CustomPrefs` = item id → `"106,331"` (whole seconds, ascending).
- **Write to the server** after playback stops: read the item's local bookmarks, merge
  three-way against what was last synced (kept in `jellybear.db`), POST the full document.
- **Write to Kodi** when an item is resolved for playback, before `setResolvedUrl`: the
  service knows the exact URL Kodi is about to play, so it fills the bookmarks into that
  URL's files row. This covers direct play, transcode, a new server address and a new box
  with one rule, and no bulk restore is needed.
- **Thumbs:** keep Kodi's own file when it is still on disk, otherwise leave the thumb
  empty or use an image URL from the server (see 3).

The prototype on this branch does the data path by hand (read, back up, wipe, restore); the
playback hooks are the next step.

## 1. DisplayPreferences

**Round trip per user, client and id: yes.** `GET/POST /DisplayPreferences/{id}?userId&client`
([controller](https://github.com/jellyfin/jellyfin/blob/v12.3/Jellyfin.Api/Controllers/DisplayPreferencesController.cs)).
A string id that is no GUID becomes `MD5(id)` as the item id (lines 58-61, 135-138). Custom
prefs are rows `(UserId, ItemId, Client, Key, Value)`, unique on all four but the value
([entity](https://github.com/jellyfin/jellyfin/blob/v12.3/src/Jellyfin.Database/Jellyfin.Database.Implementations/Entities/CustomItemDisplayPreferences.cs),
[index](https://github.com/jellyfin/jellyfin/blob/v12.3/src/Jellyfin.Database/Jellyfin.Database.Implementations/ModelConfiguration/CustomItemDisplayPreferencesConfiguration.cs)).
`userId` is checked against the token (`RequestHelpers.GetUserId`, lines 56, 121): another
non-admin user gets 403.

Tested (`/tmp/.../scratchpad/bookmarks/dp_probe.txt`):

| Test | Result |
|---|---|
| POST one key, GET it back | equal |
| other user, same id and client | empty; reading tester's userId as nopass: 403 |
| same user, client `emby` or another id | empty |
| 501 keys, 167 KB, one value of 64 KB | 204, equal, POST 0.02 s, GET 0.01 s |
| 5000 keys, 805 KB | 204, equal, POST 0.16 s, GET 0.03 s |
| one value of 2 MB | 204, read back whole |

**Limits:** none that matter. `Client` is `MaxLength(32)`; `Key` and `Value` are `TEXT`
without a length (model snapshot). No validation of custom keys except these, which the
controller takes out of the set: `chromecastVersion`, `skipForwardLength`, `skipBackLength`,
`enableNextVideoInfoOverlay`, `dashboardTheme`, `tvhome`, `homesection*`, and `landing-*`
with a value that is no view type (lines 146-208). The GET mixes the server's own keys back
in (lines 81-91), so a reader keeps only 32-hex keys (`domain/bookmarks.from_prefs`).

**Who could overwrite it:**

- A POST **replaces the whole set** for (user, id, client): delete, then insert
  ([manager](https://github.com/jellyfin/jellyfin/blob/v12.3/Jellyfin.Server.Implementations/Users/DisplayPreferencesManager.cs)
  lines 100-131). No ETag, no merge. Two boxes that POST at the same time: last one wins.
  Jellybear must GET, merge and POST in one go, and send the full document.
- The web client and other clients use their own client name (`emby` for jellyfin-web) and
  their own ids; nothing writes client `jellybear`.
- Pruning: the server deletes custom prefs whose `ItemId` is a removed library item
  ([ItemPersistenceService](https://github.com/jellyfin/jellyfin/blob/v12.3/Jellyfin.Server.Implementations/Item/ItemPersistenceService.cs)
  line 142), and the 12.x migration `ConsolidateLocalizedUserViews` moves or drops those of
  user views. `MD5("jellybear-bookmarks")` is neither, so the document stays. Deleting the
  user leaves the custom rows behind (no relation to `User`, only `DisplayPreferences` and
  `ItemDisplayPreferences` cascade in `UserConfiguration`): harmless orphans.
- A GET of an unknown id creates empty `DisplayPreferences` and `ItemDisplayPreferences`
  rows for it (manager lines 30-77): one id is better than one per item.

## 2. Where Kodi keeps a bookmark of ours

Kodi files every user bookmark under the **dynamic path**, the URL it actually plays
(Omega `GUIDialogVideoBookmarks.cpp` lines 219, 232, 384, 457; same in 22.0rc2 and master).
For a plugin item that is the resolved URL: `CPluginDirectory::GetPluginResult` sets it
(`PluginDirectory.cpp` line 148). `CVideoDatabase::AddBookMarkToFile` (line 3471) then
calls `AddFile`, which splits it with `SplitPath` (line 11367) and `URIUtils::Split`, which
drops the query of a URL (`URIUtils.cpp` line 235).

Seen in `MyVideos131.db` after two bookmarks on Kdev Alpha (synced movie):

    path.strPath   http://jellyfin:8096/Videos/334c6e0a50df245973358fed7db54cb8/
    files.strFilename  stream

Kodi 22.0rc2 (`MyVideos150.db`) files them under the same row.

(a)–(b) **Synced and Browse titles behave the same**: both play
`plugin://plugin.video.jellybear/play/{cid}/{kind}/{id}`, both resolve to
`/Videos/{id}/stream?static=true&mediaSourceId=…&playSessionId=…&ApiKey=…`. The query with
the session and token is dropped, so the key is stable across plays (tested: a Browse
episode bookmarked, stopped, played again, the dialog shows it,
`k21-browse-second-play.png`). Kodi allows adding bookmarks there.

Consequences:

- **A Jellybear rebuild keeps bookmarks.** Tested: "Rebuild library" gave Kdev Alpha a new
  `idMovie`/`idFile`; bookmarks 5 and 6 stayed on the stream's files row and show in the
  dialog with their thumbs (`k21-after-jellybear-rebuild.png`). Kodi's clean library keeps
  the row too, see "Loss cases".
- **The key holds the server address.** A changed server URL, a `|verifypeer=false` from an
  unchecked certificate, or a transcode (`TranscodingUrl`, e.g. `/videos/{id}/master.m3u8`)
  is another key: the bookmarks are still in the database, but the dialog does not show them.
- Resume points (type 1) are a different matter: Kodi stores those under the plugin path,
  and Jellybear takes them from the server anyway.

### Loss cases

What removes or hides the stream rows' bookmarks, and what does not:

| Action | Bookmarks | Evidence |
|---|---|---|
| Kodi "Clean library" | **kept** | test below; code below |
| Jellybear "Rebuild library" | **kept** | tested, `k21-after-jellybear-rebuild.png` |
| Jellybear library set to Off, connection removed | **kept** | code below |
| Jellyfin for Kodi (add-on mode) → Jellybear | **carried over** | tested, `k21-jfk-bookmark-in-jellybear.png` |
| Jellyfin for Kodi "Perform local database reset" | **all deleted** | code below |
| Jellyfin for Kodi with direct paths (native mode) → Jellybear | hidden; deleted once the move is on | code below |
| Deleted or new Kodi database, new box, new profile | gone | no copy outside `MyVideos*.db` |
| Other server address, transcode instead of direct play | hidden | key differs (section 2) |

**Kodi "Clean library"** (`CleanDatabase`; Omega `VideoDatabase.cpp` from line 9950, master
from 11294). It lists every files row (Omega line 9993). A row outside every video source,
like our `http://…/Videos/{id}/stream`, becomes only a *candidate*. Kodi deletes files of the
movies, episodes, music videos and versions it decided to remove (`CleanMediaType`, Omega
line 10120). Besides those it deletes only files without a path row (Omega line 10097,
master 11487). A stream row has a path and no media, so it stays. Master adds one delete,
for the extra version files of a removed movie (line 11717), which is not ours either.
Tested on `bm-0` with `VideoLibrary.Clean`: before, 4 user bookmarks, 6 stream files rows,
1006 movies. After: 4, 6, and 3 movies. Clean took Jellyfin for Kodi's 1003 test movies (its
plugin no longer lists them on this worker), not Jellybear's 3, and not a single bookmark.

**Jellybear's own removals** touch only what its mapping names. Library Off
(`service_loop.py` line 1109) and removing a connection (`remove_rows`, line 1005) both run
`RebuildService.rebuild`, which removes mapped items with `tx.remove(kref)`. That deletes the
item's own files row (`video_writer.py` lines 601, 740, 946: the `plugin://` row; Kodi's
`delete_file` trigger takes that row's resume point) and only paths under
`plugin://plugin.video.jellybear/` (`sql_video.delete_path`). The orphan removal goes by the
same prefixes. Stream rows are never named.

**Coming from Jellyfin for Kodi:**

- In add-on mode it plays `<server>/Videos/{id}/stream?static=true&MediaSourceId=…&ApiKey=…`
  (jellyfin-kodi `helper/playutils.py` `direct_url`), the same key as Jellybear's. Tested: a
  bookmark set while playing Kdev Beta through Jellyfin for Kodi shows in the dialog when the
  same movie plays through Jellybear. That holds while both use the same server address.
- With direct paths, or when it direct-plays a reachable file (`direct_play`, the native
  path), the bookmark sits on Jellyfin for Kodi's own files row of that path. Jellybear plays
  the stream instead, so those bookmarks don't show. With the move switched on, the move
  deletes that files row (`jfk_video.py` line 256), and Kodi's `delete_file` trigger
  (Omega `VideoDatabase.cpp` line 361) deletes its bookmarks with it. `MOVE_ENABLED` is off
  today.
- **Its "Perform local database reset"** (menu entry and settings action, `mode=reset`,
  asks "Are you sure you want to reset your local Kodi database?") runs `reset_kodi()`,
  which runs `DELETE FROM` on **every table of the video database** except `version` and
  `videoversiontype` (jellyfin-kodi `database/__init__.py` lines 266-276; upstream
  jellyfin/jellyfin-kodi the same, lines 254-264). That deletes every bookmark in Kodi, from
  any add-on or file. This is the most likely cause of a "deleted and rebuilt library" that
  lost bookmarks.

## 3. Thumbnails

**Kodi does not regenerate a bookmark thumb.** `thumbNailImage` is set once, when the
bookmark is added, by a render capture (Omega `AddBookmark`, lines 392-447), and the dialog only shows the
stored string as art (`OnRefreshList`, line 258). Nothing else reads the column.

The chapter-thumb extraction (`myvideos.extractchapterthumbs`, Omega `chapter://` line 288,
master `image://video@…?chapter=N`) is for chapters only, has no position option, and
refuses HTTP streams in either version: `CDVDFileInfo::CanExtract` returns false for
`IsInternetStream()` (Omega `DVDFileInfo.cpp` line 261, master line 447).

What does work (screenshots, Kodi 21):

- **Kodi's own file**: the name is deterministic in Kodi 21,
  `Thumbnails/Video/Bookmarks/<crc>_<seconds>.jpg` with `crc = Crc32::ComputeFromLowerCase`
  of the **plugin path** (`g_application.CurrentFile()`, line 429; `domain/bookmarks.kodi_crc`
  matches `80d1bb09` of the test). A restore on the same box finds it again
  (`k21-3-restored-kept-thumb.png`). Kodi 22 names it from the dynamic path *with* query
  (22.0rc2 line 492), which changes on each play (seen: `736db999_108.jpg`, while the plugin
path gives `b43b5fb2`): keep the stored name in `jellybear.db` instead.
- **Any image URL**: the string goes through the texture cache like other art, so an HTTP
  URL shows (`k21-4-restored-url-thumb.png`, Jellyfin's icon as a stand-in).
- **Empty**: the dialog shows an empty tile with the time (`k21-2-restored-no-thumb.png`).

Server images for a position: Jellyfin has chapter images (`/Items/{id}/Images/Chapter/{n}`,
only at chapter starts) and trickplay sheets (`/Videos/{id}/Trickplay/{width}/{n}.jpg`, a
grid of tiles; Kodi cannot crop one tile, and Kodi's Python has no image library by default).
Suggestion: own file if present, else the chapter image at or before the position if the item
has one, else the item's backdrop, else empty.

## 4. Noticing changes

Kodi announces nothing for user bookmarks: `AddBookMarkToFile` and `ClearBookMarkOfFile`
send no announcement (the only one near them is `OnUpdate` when a resume point is deleted),
JSON-RPC has no bookmark method (master schema: resume only), and the Python API has no
callback. A bookmark comes from the dialog or from the `createbookmark` action
(`Application.cpp` line 962), which works without the dialog. Both happen only during
playback.

When Jellybear reads:

- **After playback stops** (the player monitor already reports the stop): read the item's
  rows (all its stream keys), merge, POST if changed. This catches both ways of adding and
  every delete.
- **At service start**, once: catch up a stop that was missed (Kodi killed mid-play).
- Optional: on the bookmark dialog closing (`Window.IsActive(videobookmarks)` going false),
  for a box that loses power while playing.

Reconciliation, per item, with `base` = the seconds both sides held after the last sync
(new table in `jellybear.db`, key `(connection_id, item_id)`):

    merged = (base ∩ local ∩ server) ∪ (local − base) ∪ (server − base)

An addition on either side stays, a removal on either side goes (`domain/bookmarks.merge`,
unit-tested). Two boxes: box A deletes 30 and adds 40, box B adds 50 meanwhile; the second to
sync GETs A's state and ends with A's delete and both additions. Writes to Kodi happen at
resolve time for the item being played, and also bring in deletes from other boxes. Seconds
are whole: Kodi itself matches a bookmark within ±0.5 s (`AddBookMarkToFile`).

## 5. Prototype

On branch `research/bookmarks`:

- `domain/bookmarks.py`: encode/decode, `from_prefs`, `merge`, stream key parsing, Kodi's CRC.
- `adapters/kodi_db/bookmarks.py`: read every user bookmark of one server by item id, replace
  the bookmarks of one stream key (makes the path/files rows like Kodi's `AddFile`), wipe.
- `adapters/jellyfin/api.py`: `custom_prefs`, `set_custom_prefs`.
- `tools/bookmarks_proto.py --instance W --item ID show|backup|wipe|restore [--thumbs keep|none|url:URL]`.
- `tests/unit/test_bookmarks.py`.

Run for Kdev Alpha on `bm-0` (Kodi 21): backup → server `{"334c…": "106,331"}`, wipe →
dialog empty (`k21-1-wiped.png`), restore → both bookmarks back (`k21-2…`, `k21-3…`,
`k21-4…`). The same on `bm22-0` (Kodi 22): `k22-1-wiped.png`, `k22-2-restored-no-thumb.png`,
`k22-4-restored-url-thumb.png`; Kodi's own thumb is not found there by name, as expected.

## Open risks

- Last writer wins on the document; the window is one GET+POST, but two boxes stopping the
  same second can lose one side's change.
- Item ids change when Jellyfin re-creates an item (file moved, library re-added): its
  bookmarks stay under the old id. Could be matched by provider ids, not worth it now.
- Episode bookmarks (type 2, multi-episode files) and DVD/Blu-ray `playerState` are not
  covered; Jellybear only writes `playerState = ''`.
- Writing Kodi's `path`/`files` rows for a stream before Kodi plays it: these are Kodi's rows,
  shaped like `AddFile` makes them; a later Kodi could add columns with other defaults.
- Kodi master (not 22.0rc2) loads the OSD bookmark markers when the stream opens
  (`VideoPlayer.cpp` line 4889): a write after `setResolvedUrl` would miss them until the
  dialog opens. Writing before `setResolvedUrl` avoids it.
- Jumping to a restored bookmark was not driven in the test; the dialog seeks to the stored
  `timeInSeconds` and sets the stored `playerState` (Omega `GotoBookmark`, line 358), the same values
  Kodi's own rows hold apart from an empty `playerState`.
