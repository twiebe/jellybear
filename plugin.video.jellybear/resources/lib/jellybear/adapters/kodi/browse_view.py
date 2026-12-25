"""Browse listings as Kodi list items, the song queue, and the drop after a stop. No DB writes."""
from __future__ import annotations

from typing import Callable, Container, Iterable, List, Optional, Tuple

import re
from urllib.parse import urlencode

import xbmc
import xbmcgui
import xbmcplugin

from jellybear import log, strings
from jellybear.adapters.kodi_db.sql_video import PLAY_KINDS
from jellybear.adapters.kodi_db.writer_common import play_url
from jellybear.domain.addon import PLUGIN_URL
from jellybear.domain.browse import BrowseEntry, Listing
from jellybear.domain.browse_filter import Offer, to_query
from jellybear.domain.model import ItemRef
from jellybear.domain import deleting
from jellybear.domain.playlists import VIDEO, media_of
from jellybear.ports.player import PlaybackListener

_LOG = log.get("browse_view")
BASE = PLUGIN_URL
PLAY_SONG_ACTION = "play_song"
FILTER_ACTION = "filter"
PLAYLIST_ACTION = "add_to_playlist"
DELETE_ACTION = "delete"
WATCHED_ACTION, UNWATCHED_ACTION = "mark_watched", "mark_unwatched"
RESET_ACTION = "reset_resume"
SORTS = ("SORT_METHOD_UNSORTED", "SORT_METHOD_LABEL_IGNORE_THE", "SORT_METHOD_VIDEO_YEAR",
         "SORT_METHOD_DATEADDED", "SORT_METHOD_VIDEO_RATING", "SORT_METHOD_VIDEO_RUNTIME",
         "SORT_METHOD_LASTPLAYED", "SORT_METHOD_PLAYCOUNT")
_PAGE_LIST = re.compile(r"\A%s(browse|playlist)/[^/?]+/([^/?]+)\Z" % re.escape(BASE))
FOLDER_URLS = (BASE + "browse/", BASE + "playlist/", BASE + "playlists/")
_MUSIC = ("song", "album", "artist")

def url_of(entry: BrowseEntry, owned: Container[str] = ()) -> str:
    """``owned``: the ids of the listing that have a row of ours in Kodi's library."""
    cid, item = entry.connection_id, entry.item_id
    if entry.kind == "Playlists":
        return "%splaylists/%s" % (BASE, cid)
    if entry.kind == "Playlist":
        return "%splaylist/%s/%s" % (BASE, cid, item)
    if entry.folder:
        return "%sbrowse/%s/%s" % (BASE, cid, item)
    if entry.media in PLAY_KINDS and item in owned:
        # the file of the item's library row: Kodi's bookmark and watched state of it show.
        # Only for an item that has one: the kind folder is a path of the library with a
        # scraper, and Kodi's info page on a file there looks for a row, finds none and
        # starts a refresh a plugin does not allow (the page never opens).
        return play_url(ItemRef(cid, item), entry.media)
    return "%splay/%s/%s" % (BASE, cid, item)


def list_path_of(page_url: str) -> str:
    """The list the songs of a page are on: ``children/<id>`` or ``playlist/<id>``; "" for
    any other page."""
    m = _PAGE_LIST.match(page_url)
    if not m:
        return ""
    return ("children/" if m.group(1) == "browse" else "playlist/") + m.group(2)


def song_url(entry: BrowseEntry, song_list: str = "") -> str:
    """A song's row in a listing: an action, so Kodi runs the plugin on a click in any skin
    (a playable plugin song in a video window goes to the video info page under
    selectaction Info and nothing starts)."""
    url = "%s?action=%s&connection=%s&item=%s" % (BASE, PLAY_SONG_ACTION, entry.connection_id,
                                                 entry.item_id)
    if song_list:
        url += "&list=" + song_list
    return url + "&" + urlencode({"title": entry.title})


def _video_tag(tag, entry: BrowseEntry) -> None:
    info = entry.info
    tag.setTitle(entry.title)
    tag.setMediaType(entry.media)
    for key, setter in (("plot", tag.setPlot), ("year", tag.setYear),
                        ("premiered", tag.setPremiered), ("genres", tag.setGenres),
                        ("studios", tag.setStudios), ("mpaa", tag.setMpaa),
                        ("rating", tag.setRating), ("duration", tag.setDuration),
                        ("tvshowtitle", tag.setTvShowTitle), ("season", tag.setSeason),
                        ("episode", tag.setEpisode), ("playcount", tag.setPlaycount),
                        ("lastplayed", tag.setLastPlayed), ("dateadded", tag.setDateAdded),
                        ("originaltitle", tag.setOriginalTitle), ("tagline", tag.setTagLine),
                        ("tag", tag.setTags), ("country", tag.setCountries),
                        ("votes", tag.setVotes), ("trailer", tag.setTrailer),
                        ("director", tag.setDirectors), ("writer", tag.setWriters)):
        if key in info:
            setter(info[key])
    if info.get("uniqueids"):
        tag.setUniqueIDs(dict(info["uniqueids"]), info.get("uniqueid_default") or "")
    if info.get("cast"):
        tag.setCast([xbmc.Actor(name, role, order, thumb)
                     for order, (name, role, thumb) in enumerate(info["cast"])])
    if info.get("artist"):
        tag.setArtists([info["artist"]])
    if info.get("album"):
        tag.setAlbum(info["album"])
    position, total = entry.resume
    # also at 0: Kodi fills an unset resume point from its own bookmark of the plugin URL
    if position > 0 or (total > 0 and not entry.folder):
        tag.setResumePoint(position, total)
    for s in entry.streams:
        if s.kind == "video":
            tag.addVideoStream(xbmc.VideoStreamDetail(
                width=s.width, height=s.height, aspect=s.aspect, duration=s.duration,
                codec=s.codec, language=s.language, hdrtype=s.hdr))
        elif s.kind == "audio":
            tag.addAudioStream(xbmc.AudioStreamDetail(
                channels=s.channels, codec=s.codec, language=s.language))
        elif s.kind == "subtitle":
            tag.addSubtitleStream(xbmc.SubtitleStreamDetail(language=s.language))


def _music_tag(tag, entry: BrowseEntry) -> None:
    info = entry.info
    tag.setTitle(entry.title)
    tag.setMediaType(entry.media)
    for key, setter in (("artist", tag.setArtist), ("album", tag.setAlbum),
                        ("tracknumber", tag.setTrack), ("year", tag.setYear),
                        ("duration", tag.setDuration), ("genres", tag.setGenres),
                        ("playcount", tag.setPlayCount), ("lastplayed", tag.setLastPlayed)):
        if info.get(key) not in (None, "", []):
            setter(info[key])


def _is_song_row(entry: BrowseEntry) -> bool:
    return entry.media == "song" and not entry.folder


def _row_url(entry: BrowseEntry, song_list: Optional[str], owned: Container[str] = ()) -> str:
    if song_list is not None and _is_song_row(entry):
        return song_url(entry, song_list)
    return url_of(entry, owned)


def list_item(entry: BrowseEntry, song_list: Optional[str] = None,
              owned: Container[str] = ()) -> xbmcgui.ListItem:
    """``song_list`` not None: a song is an action row (the path of its list, "" for none)."""
    action = song_list is not None and _is_song_row(entry)
    item = xbmcgui.ListItem(entry.title, path=_row_url(entry, song_list, owned), offscreen=True)
    if entry.media in _MUSIC:
        _music_tag(item.getMusicInfoTag(), entry)
    elif entry.media:
        _video_tag(item.getVideoInfoTag(), entry)
    if entry.art:
        item.setArt(entry.art)      # Kodi's own texture cache serves repeats
    for key, value in entry.properties.items():
        item.setProperty(key, value)
    if entry.folder:
        item.setIsFolder(True)
    else:
        item.setProperty("IsPlayable", "false" if action else "true")
    return item


def items_of(entries: Iterable[BrowseEntry], song_list: Optional[str] = None,
             owned: Container[str] = ()) -> List[Tuple[str, xbmcgui.ListItem, bool]]:
    """(url, list item, is folder) of each entry; one Kodi refuses is skipped and logged."""
    return [row for _, row in _rows(entries, song_list, owned)]


def _rows(entries: Iterable[BrowseEntry], song_list: Optional[str], owned: Container[str] = ()
          ) -> List[Tuple[BrowseEntry, Tuple[str, xbmcgui.ListItem, bool]]]:
    out = []
    for entry in entries:
        try:
            item = list_item(entry, song_list, owned)
            out.append((entry, (_row_url(entry, song_list, owned), item, entry.folder)))
        except Exception as error:      # one odd entry never costs the folder
            _LOG.warning("skipped browse entry %s: %s", entry.item_id, type(error).__name__)
    return out


def filter_url(offer: Offer) -> str:
    """The plugin call that opens the filter of a folder, with the filter in force."""
    return BASE + "?" + urlencode({"action": FILTER_ACTION, "folder": offer.base,
                                   "query": to_query(offer.chosen)})


def playlist_url(entry: BrowseEntry) -> str:
    """The plugin call that adds a line to playlists; "" for a line that cannot go into one
    (a folder other than an album, a season, a show)."""
    if not entry.item_id or media_of(entry.media) is None:
        return ""
    return BASE + "?" + urlencode({"action": PLAYLIST_ACTION, "connection": entry.connection_id,
                                   "item": entry.item_id, "kind": entry.media})


def delete_url(entry: BrowseEntry) -> str:
    """The plugin call that deletes a line on the server; "" unless the server lets this
    user delete it."""
    if not (entry.item_id and entry.info.get("can_delete") and deleting.offered(entry.media)):
        return ""
    return BASE + "?" + urlencode({"action": DELETE_ACTION, "connection": entry.connection_id,
                                   "item": entry.item_id, "kind": entry.media})


def play_state_urls(entry: BrowseEntry) -> List[Tuple[str, str]]:
    """(action, plugin call) of the play state changes that fit a video title. Kodi's own
    entries write only Kodi's database and announce nothing for a title without a library
    row, so the server never learns of them."""
    if entry.folder or not entry.item_id or media_of(entry.media) != VIDEO:
        return []
    actions = [UNWATCHED_ACTION if entry.info.get("playcount") else WATCHED_ACTION]
    if entry.resume[0] > 0:
        actions.append(RESET_ACTION)
    return [(action, BASE + "?" + urlencode({
        "action": action, "connection": entry.connection_id, "item": entry.item_id,
        "kind": entry.media})) for action in actions]


def show(handle: int, listing: Listing, page_url: str = "",
         text: Callable[[str, dict], str] = strings.browse_text,
         offer: Optional[Offer] = None, offer_delete: bool = False,
         owned: Container[str] = ()) -> None:
    """``offer``: the folder filters itself (docs/browse-filter.md): container properties
    for skins and a context menu entry on every line for the rest. ``offer_delete``: the
    user's setting for "Delete from server …"."""
    xbmcplugin.setContent(handle, listing.content)
    if listing.title:
        xbmcplugin.setPluginCategory(handle, listing.title)
    for name in SORTS:
        xbmcplugin.addSortMethod(handle, getattr(xbmcplugin, name))
    rows = _rows(listing.entries, list_path_of(page_url), owned)
    items = [row for _, row in rows]
    menu = []
    if offer is not None:
        for key, value in offer.properties().items():
            xbmcplugin.setProperty(handle, key, value)
        menu = [(text("filter", {}), "RunPlugin(%s)" % filter_url(offer))]
    for entry, (_, item, _) in rows:
        add = playlist_url(entry)
        lines = menu + [(text(action, {}), "RunPlugin(%s)" % call)
                        for action, call in play_state_urls(entry)]
        if add:
            lines.append((text("add_to_playlist", {}), "RunPlugin(%s)" % add))
        gone = delete_url(entry) if offer_delete else ""
        if gone:
            lines.append((text("delete", {}), "RunPlugin(%s)" % gone))
        if lines:
            item.addContextMenuItems(lines)
    xbmcplugin.addDirectoryItems(handle, items, len(items))
    xbmcplugin.endOfDirectory(handle, True, cacheToDisc=False)


def play_queue(listing: Listing, media_type: str, owned: Container[str] = ()) -> int:
    """Queue every playable entry in server order and start the first; returns the count."""
    music = media_type.lower() in ("audio", "music")
    playlist = xbmc.PlayList(xbmc.PLAYLIST_MUSIC if music else xbmc.PLAYLIST_VIDEO)
    playlist.clear()
    count = 0
    for url, item, _ in items_of((e for e in listing.entries if not e.folder), None, owned):
        playlist.add(url, item)
        count += 1
    if count:
        xbmc.Player().play(playlist)
    return count


def play_song(listing: Optional[Listing], connection_id: str, item_id: str,
              title: str = "") -> int:
    """Play a song and the songs after it in its listing, in the server's order (alone when
    the listing is gone or lacks it); the music playlist. Kodi keeps no resume
    point for a Browse song and Jellybear sets none."""
    if listing is not None:
        rows = [e for e in listing.entries if not e.folder and e.media == "song"]
        for i, e in enumerate(rows):
            if e.item_id == item_id:
                return play_queue(Listing(listing.content, tuple(rows[i:])), "Audio")
    playlist = xbmc.PlayList(xbmc.PLAYLIST_MUSIC)
    playlist.clear()
    url = "%splay/%s/%s" % (BASE, connection_id, item_id)
    one = xbmcgui.ListItem(title, path=url)
    if title:
        one.getMusicInfoTag().setTitle(title)
    playlist.add(url, one)
    xbmc.Player().play(playlist)
    return 1


class BrowseDrop(PlaybackListener):
    """After our own playback stops, drop the connection's browse listings.

    The stop report reached the server before this listener runs, and a listing fetched
    before the drop is never kept, so the next listing shows the new play state. Kodi
    lists the folder again by itself when it leaves the player; a refresh of ours would
    only add a listing that can meet a starting title's busy dialog, and Kodi exits when
    two busy dialogs meet.
    """

    def __init__(self, drop: Callable[[str], None]) -> None:
        self._drop = drop
        self._cid: Optional[str] = None

    def started(self, ref: ItemRef, resolved, runtime: float) -> None:
        self._cid = ref.connection_id

    def position(self, seconds: float) -> None:
        pass

    def stopped(self) -> None:
        if self._cid is not None:
            self._drop(self._cid)
