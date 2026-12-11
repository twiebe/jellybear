# Browse filter

A Browse folder can filter itself. It tells the skin so through container properties, and
the skin builds the filtered URL from them. The contract names no add-on: any plugin can
implement it, and any skin can read it. Nightcity is the first skin that does. In every other
skin, Jellybear's own *Filter …* entry in the context menu does the same.

This page is binding for Jellybear and for the skins that read it. The keys and values are a
public contract. Favourites and widgets keep them, so they are never renamed.

## URL

The folder URL plus query parameters. Each value is its own parameter: repeat the key for
several. Values are URL-encoded.

    plugin://plugin.video.jellybear/browse/<cid>/<id>?watched=unwatched&genre=Drama&genre=Crime&res=2160

The values of one group are OR, the groups are AND, as in Nightcity's library filter.

| key | values |
|---|---|
| watched | `unwatched`, `inprogress`, `watched`. Unwatched is play count 0, so a started title is both unwatched and in progress. A show is in progress when some but not all of its episodes are watched. |
| genre | a genre name as listed in `filter.genre` (matched without case) |
| studio | a studio name as listed in `filter.studio` (matched without case) |
| res | `2160`, `1080`, `720`, `480`, by the main video stream's size class as Kodi's VideoResolution has it. SD (Kodi's 480, 540 and 576) is `480`, 4K and above is `2160`. |
| hdr | `sdr`, `hdr` (any HDR), `hdr10`, `hdr10plus`, `dolbyvision`, `hlg` |
| audio | `truehd`, `dtshd`, `dts`, `eac3`, `ac3`, `aac`, `flac`, `opus`, `mp3`, `pcm`, matched on any audio stream of the title. A family covers its variants, e.g. `truehd` also `truehd_atmos`, `aac` also `he_aac`. |
| channels | `8`, `6`, `2`, matched on any audio stream |

Unknown keys and values are ignored. A folder without a parameter is unfiltered. A group
that does not fit the folder's content (say `res` on a music folder) is ignored too.

## Container properties

Set with `xbmcplugin.setProperty`, read as `Container.Property(...)`. They are set only on a
folder that can filter itself.

| property | value |
|---|---|
| filter.groups | the groups of this folder, comma-separated, in this order: `watched,genre,res,hdr,audio,channels,studio` |
| filter.genre | the genres of the unfiltered folder, `\|`-separated, sorted without case |
| filter.studio | the studios of the unfiltered folder, `\|`-separated, sorted without case |
| filter.base | the folder's URL without filter parameters |
| filter.active | the filter in force as a query string (`watched=unwatched&res=2160`), empty when none |

The groups by content:

| content | groups |
|---|---|
| movies | watched, genre, res, hdr, audio, channels, studio |
| tvshows | watched, genre, studio |
| episodes | watched |
| musicvideos | watched, genre, res, hdr, audio, channels |
| albums, artists, songs | genre |

Mixed folders (plain folders, seasons, playlists, the library list) get no `filter.groups`
and no other filter property. `filter.genre` and `filter.studio` are set only when their group
is in `filter.groups`.

## Changing the filter

Open the filtered folder as a new step: `Container.Update(<base>?<query>)`, without
`replace`. Clearing the filter is `Container.Update(<base>)`. Back then steps back through
the filters tried to the unfiltered folder and on up the way the user came.

Never `replace`: with it Kodi throws the history away and builds a new one from the URL's
path (`browse/<cid>/<id>/`, `browse/<cid>/`, `browse/`). Those are no folders, so Back from
a filtered folder failed and left the window, and with Kodi's parent folder item hidden there
was no way up at all.

## How Jellybear does it

- The router reads the parameters of a `browse/` URL. The service lists the whole folder
  once and keeps it in its cache; the filter is a pure function over that listing
  (`domain/browse_filter.py`). A new filter costs no server call.
- `filter.genre` and `filter.studio` come from the whole folder, so the choice stays the same
  however the folder is filtered.
- *Filter …* in the context menu of every line of a filterable folder opens a list of the groups, watched first, with a line on
  top that shows how many titles the filter leaves. A group opens a multiselect of its
  values. *Clear filter* is the last line while a filter is set. The folder then follows
  with `Container.Update(...)`.
- A folder filtered to nothing is an empty list: no line of ours, the skin shows its empty
  state (`Container.NumItems` is 0, the `filter.*` properties stay set). Back leaves the
  filter. With no line there is no context menu either, so *Filter …* is out of reach until
  Back; a skin that wants more can offer it from its own empty state.

## Cast and crew

People (cast, directors, writers) are read only for a folder that fits in one page of 200
(a season, a small collection). Measured in kdev on 2026-12-09, against a folder of 1000
titles with five people each:

| fields | bytes | time (5 pages) |
|---|---|---|
| without People | 6.6 MB | 0.45 s |
| with People | 7.4 MB | 1.35–1.7 s |

People tripled the read with five people a title. A real title has 20 to 50, so a big library
would take several seconds more each time its folder is read. For a bigger folder People is
asked on the first page only and dropped when more pages follow, so either all titles of a
folder carry cast or none does. Synced libraries keep their full cast in Kodi's database.
