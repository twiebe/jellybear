<p align="center"><img src="docs/logo/jellybear-a-jelly-backdrop.svg" width="160" alt="Jellybear"></p>

# Jellybear

Your Jellyfin server in Kodi, the way you want it: synced into Kodi's library, browsed live
from the server, or both, chosen library by library.

Jellybear is a Jellyfin add-on for Kodi 21 and 22, written from scratch. Jellyfin for Kodi
syncs your libraries into Kodi, JellyCon lets you browse them. Jellybear does both in one
add-on, and you set it up in a minute.

<p align="center"><a href="https://github.com/sponsors/twiebe"><img src="https://img.shields.io/badge/Sponsor-GitHub-ea4aaa?logo=githubsponsors&logoColor=white" alt="Sponsor on GitHub"></a> <a href="https://ko-fi.com/thomaswiebe"><img src="https://img.shields.io/badge/Support-Ko--fi-ff5e5b?logo=kofi&logoColor=white" alt="Support on Ko-fi"></a></p>

## Why Jellybear

- Written from scratch for today's Kodi and Jellyfin. It takes what the established
  add-ons learned the hard way and starts with a clean code base.
- Set up in a minute. Jellybear finds the Jellyfin servers on your network, you sign in with
  Quick Connect or a password and pick your libraries. You need no server plugin and no
  path mapping.
- Fast. After the first sync Jellybear writes only what changed on the server. Watched marks
  and resume points from your phone or TV reach Kodi within seconds over the server's live
  connection. A long sync runs in small steps, so menus and playback stay smooth.
- Lightweight. It needs two small helper add-ons from Kodi's own repository and nothing
  else. When there is nothing to do it sleeps, and Kodi quits at once. It is made for small
  boxes such as CoreELEC devices.
- Sync and Browse. You decide per library how it comes into Kodi, as the next section
  explains.

## Sync or Browse?

Kodi can show media from an add-on in two ways. Most Jellyfin add-ons choose one of them
for you. In Jellybear you choose per library.

### Sync: your titles become part of Kodi

With Sync, Jellybear copies what it knows about your titles into Kodi's own library: names,
plots, cast, links to the artwork, watched state and resume points. The videos and songs
stay on the server and stream when you play them.

Kodi then handles these titles like its own. They show on Home, in widgets and in the
Movies, TV shows and Music sections of every skin. Kodi's search, filters, smart playlists
and "recently added" include them, and info pages, movie sets and everything else a skin
builds on the library work as usual.

The price is the first sync. Jellybear writes the whole library once, which takes a while
for a big collection. After that it only follows changes.

Sync suits the libraries you watch from the couch every day: movies, shows, music.

### Browse: open the server like a folder

With Browse, nothing goes into Kodi's library. You open Jellybear under Add-ons and walk
through the library as the server has it right now, from series to season to episode, or
from artist to album. Artwork, watched marks and resume points are there, and whatever you
play is reported back to the server.

A new title shows up the moment the server has it, since there is nothing to sync, and
Kodi's database stays as small as it was. In return, these titles stay out of Home, widgets,
Kodi's library sections and its search.

Browse suits the libraries you dip into now and then: a huge archive, home videos, a
collection you would rather keep out of your widgets. Your Jellyfin playlists always open
this way. Home Videos and Photos libraries and mixed libraries open only this way, with their
videos (no photos); the library dialog marks them as Browse only.

### Off

Off leaves a library out of Kodi altogether.

You can change your mind at any time under *Manage connections → Libraries*. A library you
move from Sync to Browse or Off leaves Kodi's library cleanly, and if you switch it back to
Sync it syncs again.

## What it does

- Movies, shows, music videos and music, with artwork, collections, watched state and resume
  points kept in step in both directions.
- Several servers and users. Each connection is one server and one user, with its own
  libraries and a name you choose.
- Files play as they are, so a Blu-ray rip keeps its DTS or Dolby sound. For a slow
  connection you can set a maximum bitrate.
- Browse folders can be filtered by watched state, genre, studio, resolution, HDR, audio and
  channels, from the context menu or from your skin's own filter if it offers one.
- Bookmarks you set while watching are kept on your Jellyfin server too, so they come back
  after a new Kodi database and show up on your other Kodi boxes.
- Intros, recaps, credits, previews and commercials from Jellyfin's media segments can be
  skipped automatically, with a button in skins that show one, or not at all, set per kind.
- "Jellybear …" at the end of Kodi's context menu, on library titles and in Browse folders:
  add a title to your favourites on the server, put it into your Jellyfin playlists or take
  it out (those that hold it are ticked), or delete it on the server with its files, if your Jellyfin user may (after a
  question, and only while the setting for it is on). A library title can also have its
  metadata refreshed there.
- In Browse folders that menu also marks a video as watched or unwatched and resets its
  resume position. Use it instead of Kodi's own entries, which do not reach the server there.
- Jellybear changes only what it wrote itself, so local sources, PlexKodiConnect and other
  add-ons keep their titles. If Jellyfin for Kodi is installed, setup notices and helps you
  remove its titles, so nothing shows twice.

## Requirements

- Kodi 21 (Omega) or Kodi 22.
- A Jellyfin server, version 12 or newer.
- `script.module.requests` and `script.module.websocket`, which Kodi installs from its own
  repository.

## Install

Jellybear is published in the twiebe Kodi repository:

1. In Kodi, go to *Settings → File manager → Add source* and add
   `https://twiebe.github.io/kodi-repo/`.
2. *Add-ons → Install from zip file* → that source → `repository.twiebe-<version>.zip`
3. *Add-ons → Install from repository → twiebe Repository → Video add-ons → Jellybear →
   Install*

Open Jellybear once and its welcome walks you through the setup. Updates come from the
repository.

## Good to know

- If you come from Jellyfin for Kodi, remove its libraries with its own *Remove libraries*
  and disable it before you set up Jellybear. Setup offers both steps.
- Edits to names, plots or artwork reach Kodi once Jellyfin announces them, which can take
  about 30 seconds. Watched state and resume points arrive at once.
- A Kodi library on a shared MySQL/MariaDB database is not synced. Browse works there.

The full list is in [docs/known-gaps.md](docs/known-gaps.md).

## More

- [docs/development.md](docs/development.md): build, tests, end-to-end tests in kodi-dev
- [docs/owner-tests.md](docs/owner-tests.md): manual tests per version on a real box
- [docs/design.md](docs/design.md): the design (in German)

## Support Jellybear

Jellybear is free, and it will stay that way. If it makes your evenings with Kodi a little
better, you can say thanks on [GitHub Sponsors](https://github.com/sponsors/twiebe) or with a
coffee on [Ko-fi](https://ko-fi.com/thomaswiebe). Every bit helps keep it going.

## License

GPL-3.0-or-later
