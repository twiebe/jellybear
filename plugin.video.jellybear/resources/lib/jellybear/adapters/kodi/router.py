"""Plugin entry logic: resolve plugin://plugin.video.jellybear/play/{connection}/{item},
run the manage and rebuild actions, and the plugin root."""
from __future__ import annotations

import re
import threading
from dataclasses import replace
from typing import Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qs

import xbmc
import xbmcgui
import xbmcplugin

from jellybear import log, strings
from jellybear.adapters.kodi import browse_view, check_exists, filter_dialog, ipc
from jellybear.adapters.kodi.settings import KodiSettings
from jellybear.adapters.kodi_db.sql_video import PLAY_KINDS
from jellybear.app import jellyfin_kodi_move
from jellybear.app.connection_service import connection_label
from jellybear.app.playback_service import ID_PATTERN, Resolved
from jellybear.domain.addon import PLAY_URL, PLUGIN_URL, SHOW_URL
from jellybear.domain import browse_filter
from jellybear.domain.browse import (
    Listing, chosen_kinds, fitting_items, fitting_playlists, listing_from_json,
)
from jellybear.domain.errors import AuthRejected, ConnectionLost, ServerRefused
from jellybear.domain.model import ItemRef
from jellybear.ports.mapping_store import MappingUnusable

_LOG = log.get("router")
ROOT = PLUGIN_URL
_ID = ID_PATTERN.pattern[2:-2]
# play/<cid>/<kind>/<id> of a movie, episode or music video, and the old play/<cid>/<id>
# (songs, favourites and widgets made before 0.3.1)
_PLAY = re.compile(r"\A%s(%s)/(?:(?:%s)/)?(%s)\Z" % (
    re.escape(PLAY_URL), _ID, "|".join(sorted(PLAY_KINDS)), _ID))
_BROWSE = re.compile(r"\A%sbrowse/(%s)/(%s)\Z" % (re.escape(ROOT), _ID, _ID))
_PLAYLISTS = re.compile(r"\A%splaylists/(%s)\Z" % (re.escape(ROOT), _ID))
_PLAYLIST = re.compile(r"\A%splaylist/(%s)/(%s)\Z" % (re.escape(ROOT), _ID, _ID))
BROWSE_TIMEOUT = 30
SESSION_PROP = "jellybear.session"
PATH_PROP = "jellybear.path"  # Kodi may report the resolved URL as the playing file


def parse(url: str) -> Optional[Tuple[str, str]]:
    m = _PLAY.match(url or "")
    return (m.group(1), m.group(2)) if m else None


def _fail(handle: int, why: str) -> None:
    _LOG.warning("not resolved: %s", why)
    xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())


def _default_fallback():
    from jellybear import composition
    return composition.build_plugin_fallback()


def _resolve(connection_id: str, item_id: str, request, fallback) -> Resolved:
    try:
        answer = request({"op": "resolve", "connection_id": connection_id, "item_id": item_id})
        if answer.get("ok"):
            return Resolved.from_json(answer["resolved"])
        _LOG.warning("service refused: %s", answer.get("error"))
    except (ipc.IpcError, KeyError, ValueError, TypeError) as exc:
        _LOG.info("service unreachable (%s), resolving in-process", exc)
    service = (fallback or _default_fallback)()
    return service.resolve(connection_id, item_id)


def _default_connections(offer_move: Callable[[], None] = lambda: None):
    from jellybear import composition
    return composition.build_connection_service(offer_move=offer_move)


def _default_ui():
    from jellybear.adapters.kodi.ui import KodiUi
    return KodiUi()


def _tell_service(request, op: str) -> bool:
    """Send one op to the service; False when it isn't running or refused."""
    try:
        answer = request({"op": op})
    except ipc.IpcError as exc:
        _LOG.info("service not reached for %s: %s", op, exc)
        return False
    if not answer.get("ok"):
        _LOG.warning("service refused %s: %s", op, answer.get("error"))
        return False
    return True


def _setup(request, connections) -> None:
    if connections().setup() is not None:
        _tell_service(request, "connections_changed")  # else the service reads it at start


def _manage(request, connections) -> None:
    """"Verbindungen verwalten …" opens the manage dialog (it runs setup without a connection)."""
    if connections().manage():
        _tell_service(request, "connections_changed")


def _rebuild(request, ui) -> None:
    if not ui.yesno(strings.get(strings.REBUILD_HEADING), strings.get(strings.REBUILD_TEXT)):
        return
    if not _tell_service(request, "rebuild"):
        ui.ok(strings.get(strings.REBUILD_HEADING), strings.get(strings.SERVICE_DOWN))


def _default_move():
    from jellybear import composition
    return composition.plugin_move()


def _tell_move(request, ui) -> None:
    if _tell_service(request, "move_jellyfin_kodi"):
        ui.notify(strings.get(strings.MOVE_STARTED))
    else:
        ui.ok(strings.get(strings.MOVE_ENTRY), strings.get(strings.SERVICE_DOWN))


def _move(request, ui, move) -> None:
    """The root entry: removes jellyfin-kodi's rows once the user agrees (R-M7)."""
    if not jellyfin_kodi_move.MOVE_ENABLED:
        return
    try:
        with move() as moving:
            pending = moving.pending()
    except Exception:       # e.g. a busy jellybear.db: the entry stays, try again
        _LOG.warning("jellyfin-kodi's state not read", exc_info=True)
        return
    if not pending:
        ui.notify(strings.get(strings.MOVE_NOTHING))
        xbmc.executebuiltin("Container.Refresh")     # the root no longer lists the entry
        return
    if ui.yesno(strings.get(strings.MOVE_ENTRY), strings.get(strings.MOVE_TEXT)):
        _tell_move(request, ui)


def _offer_move(request, ui, move) -> None:
    """Asked once (R-M7): at the end of a setup, or at the root of an older install."""
    if not jellyfin_kodi_move.MOVE_ENABLED:
        return
    with move() as moving:
        if not moving.should_offer():
            return
        moving.mark_offered()
    if ui.yesno(strings.get(strings.MOVE_ENTRY), strings.get(strings.MOVE_OFFER)):
        _tell_move(request, ui)


def _offer_quietly(request, ui, move) -> None:
    """The offer at the end of a setup: its failure must not undo the setup's end."""
    try:
        _offer_move(request, ui, move)
    except Exception:
        _LOG.warning("jellyfin-kodi removal not offered", exc_info=True)


def _move_pending(request, ui, move) -> bool:
    """The offer, then whether the root lists the move. A state that cannot be read (a
    busy jellybear.db) leaves both out this time."""
    if not jellyfin_kodi_move.MOVE_ENABLED:
        return False
    try:
        _offer_move(request, ui, move)
        with move() as moving:
            return moving.pending()
    except Exception:
        _LOG.warning("jellyfin-kodi's state not read", exc_info=True)
        return False


def _default_failures():
    from jellybear import composition
    return composition.read_failures()


MAX_NAMES = 10


def _retry(request, ui, failures) -> None:
    found = failures()
    if not found:
        return
    names = [f.name or f.ref.item_id for f in found[:MAX_NAMES]]
    if len(found) > MAX_NAMES:
        names.append(strings.text(strings.FAILED_MORE, count=len(found) - MAX_NAMES))
    if not ui.yesno(strings.get(strings.FAILED_HEADING),
                    strings.text(strings.FAILED_TEXT, names="\n".join(names))):
        return
    if not _tell_service(request, "retry_failed"):
        ui.ok(strings.get(strings.FAILED_HEADING), strings.get(strings.SERVICE_DOWN))
        return
    xbmc.executebuiltin("Container.Refresh")     # the error line reads the failures again


def _default_strangers() -> Dict[str, int]:
    from jellybear import composition
    return composition.read_strangers()


STRANGERS = "strangers"


def _read_strangers() -> Dict[str, int]:
    """Rows of connection ids this profile never knew, per id (I5); {} when unread."""
    try:
        return _default_strangers()
    except Exception:       # a busy or missing jellybear.db: no entry this time
        _LOG.warning("rows of a former install not read", exc_info=True)
        return {}


def _strangers_entry(handle: int) -> None:
    """The root entry while the service found rows of a former install (or another
    profile): only jellybear.db's meta key is read, no Kodi DB. Hidden while the service
    runs without sync (also while Kodi's DB is still locked): it would refuse the Yes."""
    from jellybear.adapters.kodi.ui import sync_off
    if sync_off():
        return
    count = sum(_read_strangers().values())
    if count:
        line = xbmcgui.ListItem(label=strings.text(strings.STRANGERS_ENTRY, count=count))
        xbmcplugin.addDirectoryItem(handle, ROOT + "?action=" + STRANGERS, line, isFolder=False)


def _remove_strangers(request, ui) -> None:
    """Asked, then the service takes the ids and removes their rows; No changes nothing."""
    found = _read_strangers()
    if not found:
        xbmc.executebuiltin("Container.Refresh")     # the root no longer lists the entry
        return
    heading = strings.get(strings.STRANGERS_HEADING)
    if not ui.yesno(heading, strings.text(strings.STRANGERS_TEXT, count=sum(found.values()))):
        return
    try:
        answer = request({"op": "remove_strangers", "ids": sorted(found)})
    except ipc.IpcError as exc:
        _LOG.info("service not reached for remove_strangers: %s", exc)
        answer = {}
    if not answer.get("ok"):
        _LOG.warning("service refused remove_strangers: %s", answer.get("error"))
        ui.ok(heading, strings.get(strings.SERVICE_DOWN))
        return
    ui.notify(strings.get(strings.STRANGERS_STARTED))
    xbmc.executebuiltin("Container.Refresh")     # the service dropped the key


UNUSABLE = "unusable"


def _unusable(handle: int, exc: MappingUnusable) -> None:
    """M11: the root opens with the cause as its only line."""
    from jellybear import composition
    _LOG.error("jellybear.db not usable: %s", exc)
    line = xbmcgui.ListItem(label=composition.unusable_text(exc))
    xbmcplugin.addDirectoryItem(handle, ROOT + "?action=" + UNUSABLE, line, isFolder=False)
    xbmcplugin.endOfDirectory(handle, True)


def _default_browse():
    from jellybear import composition
    return composition.build_browse_fallback()


def _once(make):
    """``make`` is called at most once per plugin run (the in-process fallback is costly),
    also when the root's threads ask for it at the same time."""
    box: list = []
    lock = threading.Lock()

    def get():
        with lock:
            if not box:
                box.append(make())
            return box[0]
    return get


def _default_browse_choices():
    from jellybear import composition
    return composition.read_browse_choices()


def _default_used_libraries():
    from jellybear import composition
    return composition.read_used_libraries()


def _default_browse_connections():
    from jellybear import composition
    return composition.read_connections()


def _fetch(cid: str, path: str, request, browse, browse_choices) -> Tuple[Optional[Listing], str]:
    """One browse listing and, when there is none, why: ``unreachable`` or ``""``."""
    try:
        known = cid in browse_choices()
    except Exception:       # a busy jellybear.db shows an empty folder
        _LOG.warning("browse choices not read", exc_info=True)
        return None, ""
    if not known:
        _LOG.info("browse of %s: connection unknown or leaving", cid)
        return None, ""
    message = {"op": "browse", "connection_id": cid, "path": path}
    try:
        answer = request(message, timeout=BROWSE_TIMEOUT, max_answer=ipc.MAX_BROWSE_ANSWER)
    except ipc.IpcServiceDown as exc:
        _LOG.info("service not running for browse (%s), listing in-process", exc)
        return _fallback_listing(cid, path, browse)
    except ipc.IpcTimeout as exc:   # the service still fetches: a second fetch here doubles it
        _LOG.info("browse of %s: %s", path, exc)
        return None, "unreachable"
    except ipc.IpcError as exc:
        _LOG.warning("browse of %s: %s", path, exc)
        return None, ""
    if answer.get("ok"):
        try:
            return listing_from_json(answer["listing"]), ""
        except (KeyError, ValueError, TypeError):
            _LOG.warning("browse answer unreadable for %s", path)
            return None, ""
    error = answer.get("error")
    # a service without browse, or one that has not added this connection yet (just set up,
    # or starting): browse_choices above knows it
    if error in ("unknown op", "unknown connection"):
        _LOG.info("browse of %s: service answered %s, listing in-process", path, error)
        return _fallback_listing(cid, path, browse)
    if error == "unreachable":
        return None, "unreachable"
    _LOG.warning("browse of %s: service answered %s", path, error)
    return None, ""


def _fallback_listing(cid: str, path: str, browse) -> Tuple[Optional[Listing], str]:
    from jellybear.app.browse_service import BadBrowsePath, UnknownConnection
    try:
        return (browse or _default_browse)().listing(cid, path), ""
    except (ConnectionLost, AuthRejected):
        return None, "unreachable"
    except (BadBrowsePath, UnknownConnection, ServerRefused) as exc:
        _LOG.warning("browse of %s: %s", path, type(exc).__name__)
    except Exception:
        _LOG.warning("browse of %s failed", path, exc_info=True)
    return None, ""


def _name_of(cid: str, connections) -> str:
    """``connections`` reads them read-only: naming a notice opens no store."""
    try:
        for conn in connections():
            if conn.id == cid:
                return connection_label(conn, strings.text)
    except Exception:       # the cid still names it
        _LOG.warning("connection name not read", exc_info=True)
    return cid


def _notify_unreachable(ui, name: str, text) -> None:
    ui.notify(text("unreachable", {"name": name}))


def _listing(cid, path, request, browse, browse_choices, ui=None, connections=None,
             text=strings.browse_text) -> Optional[Listing]:
    """The listing, or None (shown as an empty folder); an unreachable server is notified."""
    listing, why = _fetch(cid, path, request, browse, browse_choices)
    if why == "unreachable":
        name = _name_of(cid, connections) if connections else cid
        _notify_unreachable(ui or _default_ui(), name, text)
    return listing


def _browse_entries(handle, service, request, browse, browse_choices, ui, text,
                    used_libraries=None) -> None:
    """B4 items 2 and 3: every connection's browse libraries, then its playlists folders."""
    try:
        choices = browse_choices()
    except Exception:       # only the browse entries go
        _LOG.warning("browse choices not read", exc_info=True)
        return
    used = _used(used_libraries, choices)
    conns = service.connections()
    many = len(conns) > 1
    libraries: List[tuple] = []
    playlists: List[tuple] = []
    unreachable: Optional[str] = None
    for conn, fetched in zip(conns, _views_of_all(conns, request, browse, choices)):
        if fetched is None:
            continue
        listing, why = fetched
        name = connection_label(conn, strings.text)
        if why == "unreachable" and unreachable is None:
            unreachable = name
        for entry in listing.entries if listing else ():
            if entry.kind == "Playlists":
                kept = fitting_playlists(
                    entry, chosen_kinds(listing.entries, used.get(conn.id, set())))
                if kept is not None:
                    playlists.append((kept, _with(text("playlists", {}), name, many, text)))
            elif entry.item_id in choices.get(conn.id, set()):
                libraries.append((entry, _with(entry.title, name, many, text)))
    items = browse_view.items_of(replace(e, title=label) for e, label in libraries + playlists)
    if items:
        xbmcplugin.addDirectoryItems(handle, items, len(items))
    if unreachable is not None:
        _notify_unreachable(ui, unreachable, text)


def _views_of_all(conns, request, browse, choices) -> list:
    """Every connection's views, asked at the same time (a down server costs its wait once,
    not once per connection); in ``conns`` order, None for one that failed."""
    out: list = [None] * len(conns)

    def fetch(i: int, cid: str) -> None:
        try:
            out[i] = _fetch(cid, "views", request, browse, lambda: choices)
        except Exception:
            _LOG.warning("browse of %s failed", cid, exc_info=True)
    threads = [threading.Thread(target=fetch, args=(i, c.id), name="jellybear-root-%d" % i,
                                daemon=True) for i, c in enumerate(conns)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return out


def _with(label: str, connection: str, many: bool, text) -> str:
    return text("with_connection", {"name": label, "connection": connection}) if many else label


def _root(handle: int, request, connections, failures, browse=None, browse_choices=None, ui=None,
          text=strings.browse_text,
          move_pending: Callable[[], bool] = lambda: False, used_libraries=None) -> None:
    """The error line, the move from Jellyfin for Kodi while it is due, each connection's
    browse libraries and playlists, then the setup entry (the setup starts by itself when
    there is no connection)."""
    try:
        service = connections()
    except MappingUnusable as exc:
        _unusable(handle, exc)
        return
    if not service.has_connection():
        _setup(request, lambda: service)    # the setup (with MOVE_ENABLED) offers the move at its end
    stored = service.has_connection()
    pending = stored and move_pending()
    try:
        failing = failures()
    except Exception:       # a busy or missing database must not empty the root
        _LOG.warning("failures not read", exc_info=True)
        failing = []
    if failing:
        line = xbmcgui.ListItem(label=strings.text(strings.FAILED_LINE, count=len(failing)))
        xbmcplugin.addDirectoryItem(handle, ROOT + "?action=retry", line, isFolder=False)
    if pending:
        line = xbmcgui.ListItem(label=strings.get(strings.MOVE_ENTRY))
        xbmcplugin.addDirectoryItem(handle, ROOT + "?action=move", line, isFolder=False)
    _browse_entries(handle, service, request, browse, browse_choices or _default_browse_choices,
                    ui or _default_ui(), text, used_libraries)
    _strangers_entry(handle)
    item = xbmcgui.ListItem(label=strings.get(strings.SETUP))
    xbmcplugin.addDirectoryItem(handle, ROOT + "?action=setup", item, isFolder=False)
    # without a connection Kodi must run the root (and its setup) again on the next open
    xbmcplugin.endOfDirectory(handle, True, cacheToDisc=stored)


def _owned(listing, read=None) -> frozenset:
    """The ids of the listing's movies, episodes and music videos that have a row of ours in
    Kodi's library; none when it cannot be read (their plain URL plays all the same)."""
    ids = [e.item_id for e in (listing.entries if listing else ())
           if e.media in PLAY_KINDS and not e.folder]
    if not ids:
        return frozenset()
    try:
        return (read or _default_owned)(listing.entries[0].connection_id, ids)
    except Exception:
        _LOG.warning("rows of the listing not read", exc_info=True)
        return frozenset()


def _default_owned(cid: str, ids) -> frozenset:
    from jellybear import composition
    return composition.read_owned(cid, ids)


def _show(handle, listing, page_url, text, offer=None) -> None:
    browse_view.show(handle, listing or Listing("files", ()), page_url, text, offer,
                     offer_delete=KodiSettings().offer_delete(), owned=_owned(listing))


def _used(used_libraries, choices: dict) -> dict:
    """The libraries playlists fit: every one in use, synced ones too; those on browse when
    that cannot be read."""
    try:
        return (used_libraries or _default_used_libraries)()
    except Exception:
        _LOG.warning("libraries in use not read", exc_info=True)
        return choices


def _fitting(listing: Listing, cid: str, request, browse, browse_choices,
             used_libraries) -> Listing:
    """The playlists that fit the libraries in use (browse or sync); all when that cannot
    be told."""
    try:
        chosen = _used(used_libraries, browse_choices()).get(cid, set())
        views, _ = _fetch(cid, "views", request, browse, browse_choices)
        kinds = chosen_kinds(views.entries, chosen) if views else None
    except Exception:
        _LOG.warning("playlists not filtered", exc_info=True)
        return listing
    return replace(listing, entries=tuple(fitting_items(listing.entries, kinds)))


def _browse_route(argv, handle, request, ui, connections, browse, browse_choices, text,
                  used_libraries=None) -> bool:
    """Browse, playlists and playlist URLs; False when the URL is none of them."""
    url, _, inline = (argv[0] if argv else "").partition("?")
    if not url.startswith(browse_view.FOLDER_URLS):
        return False
    query = inline or (argv[2] if len(argv) > 2 else "")
    choices = browse_choices or _default_browse_choices
    ui = ui or _default_ui()
    connections = connections or _default_browse_connections
    chosen: browse_filter.Filter = {}
    if m := _BROWSE.match(url):      # a ?start= of a 0.3.2 "More" page opens the whole folder
        cid, path = m.group(1), "children/" + m.group(2)
        chosen = browse_filter.parse(query)
    elif (m := _PLAYLISTS.match(url)) and not query.strip("?"):
        cid, path = m.group(1), "playlists"
    elif (m := _PLAYLIST.match(url)) and not query.strip("?"):
        cid, path = m.group(1), "playlist/" + m.group(2)
    else:
        _LOG.warning("bad browse url")
        xbmcplugin.endOfDirectory(handle, False)
        return True
    listing = _listing(cid, path, request, browse, choices, ui, connections, text)
    if listing is not None and path == "playlists":
        listing = _fitting(listing, cid, request, browse, choices, used_libraries)
    offer = None
    if listing is not None and _BROWSE.match(url):
        offer = browse_filter.offer(listing, url, chosen)
        if offer is not None:
            listing = browse_filter.apply(listing, offer.chosen)
    _show(handle, listing, url, text, offer)
    return True


def _filter(query: str, request, ui, connections, browse, browse_choices, text,
            dialog=None) -> None:
    """The context menu's filter: the dialogs over the folder's whole listing (from the
    cache), then the folder with the new filter in place of the old one."""
    values = parse_qs(query.lstrip("?"))
    base = values.get("folder", [""])[0]
    m = _BROWSE.match(base)
    if not m:
        _LOG.warning("filter with a bad folder")
        return
    whole = _listing(m.group(1), "children/" + m.group(2), request, browse,
                     browse_choices or _default_browse_choices, ui or _default_ui(),
                     connections or _default_browse_connections, text)
    if whole is None:
        return
    offer = browse_filter.offer(whole, base,
                                browse_filter.parse(values.get("query", [""])[0]))
    if offer is None:
        return
    chosen = filter_dialog.choose(offer, whole, dialog or xbmcgui.Dialog())
    if chosen is not None:
        # no replace: Kodi would rebuild the history from the URL's path, whose parents are
        # no folders of ours, and Back would leave the add-on (docs/browse-filter.md)
        xbmc.executebuiltin("Container.Update(%s)" % browse_filter.url(base, chosen))


_LIST = re.compile(r"\A(?:children|playlist)/%s\Z" % _ID)


def _song_query(query: str):
    """(connection, item, list path, title) of a play_song query; None when it is bad. A
    ``start`` of a 0.3.2 row is left out: the list is whole now."""
    values = parse_qs(query.lstrip("?"))
    cid, item = values.get("connection", [""])[0], values.get("item", [""])[0]
    path, title = values.get("list", [""])[0], values.get("title", [""])[0]
    if not (re.fullmatch(_ID, cid) and re.fullmatch(_ID, item)) or (path and not _LIST.match(path)):
        return None
    return cid, item, path, title


def _play_song(query: str, request, ui, connections, browse, browse_choices, text) -> None:
    """A click (handle -1): the album queue from this song on."""
    parsed = _song_query(query)
    if parsed is None:
        _LOG.warning("play_song with bad ids")
        return
    cid, item, path, title = parsed
    listing = None
    if path:
        listing = _listing(cid, path, request, browse,
                           browse_choices or _default_browse_choices, ui or _default_ui(),
                           connections or _default_browse_connections, text)
    browse_view.play_song(listing, cid, item, title)


def _default_item_actions():
    from jellybear import composition
    return composition.build_item_actions()


def _line_of(query: str):
    """(ref, Kodi media type) of a Browse line's own menu call; None when malformed."""
    values = parse_qs(query.lstrip("?"))
    cid, item, kind = (values.get(k, [""])[0] for k in ("connection", "item", "kind"))
    return (ItemRef(cid, item), kind) if cid and item and kind else None


def _add_to_playlist(query: str, item_actions) -> None:
    """A Browse line's "Add to playlist …": its ids and Kodi media type ride in the URL."""
    line = _line_of(query)
    if line is None:
        _LOG.warning("add_to_playlist with bad ids")
        return
    item_actions().add_to_playlist(*line)


def _delete(query: str, item_actions) -> None:
    """A Browse line's "Delete from server …"."""
    line = _line_of(query)
    if line is None:
        _LOG.warning("delete with bad ids")
        return
    item_actions().delete(*line)


def _play_state(action: str, query: str, item_actions) -> None:
    """A Browse line's "Mark as (un)watched on server" and "Reset resume position on
    server"."""
    line = _line_of(query)
    if line is None:
        _LOG.warning("%s with bad ids", action)
        return
    if action == browse_view.RESET_ACTION:
        item_actions().reset_resume(line[0])
    else:
        item_actions().mark(line[0], action == browse_view.WATCHED_ACTION)


def handle_action(argv: List[str], handle: int, request=ipc.request, connections=None,
                  ui=None, failures=None, browse=None, browse_choices=None, text=None,
                  browse_connections=None, move=None, item_actions=None,
                  used_libraries=None) -> bool:
    """`?action=...` calls and the plugin root. Return True when handled."""
    url = argv[0] if argv else ""
    query = argv[2] if len(argv) > 2 else ""
    action = parse_qs(query.lstrip("?")).get("action", [""])[0]
    move = move or _default_move
    connections = connections or (lambda: _default_connections(
        lambda: _offer_quietly(request, ui or _default_ui(), move)))
    failures = failures or _default_failures
    text = text or strings.browse_text
    if action == "setup":
        _manage(request, connections)
    elif action == "rebuild":
        _rebuild(request, ui or _default_ui())
    elif action == "retry":
        _retry(request, ui or _default_ui(), failures)
    elif action == STRANGERS:
        _remove_strangers(request, ui or _default_ui())
    elif action == browse_view.PLAY_SONG_ACTION:
        _play_song(query, request, ui, browse_connections, browse, browse_choices, text)
    elif action == browse_view.FILTER_ACTION:
        _filter(query, request, ui, browse_connections, browse, browse_choices, text)
    elif action == browse_view.PLAYLIST_ACTION:
        _add_to_playlist(query, item_actions or _default_item_actions)
    elif action == browse_view.DELETE_ACTION:
        _delete(query, item_actions or _default_item_actions)
    elif action in (browse_view.WATCHED_ACTION, browse_view.UNWATCHED_ACTION,
                    browse_view.RESET_ACTION):
        _play_state(action, query, item_actions or _default_item_actions)
    elif action == "move":
        _move(request, ui or _default_ui(), move)
    elif action == UNUSABLE:
        pass                    # the line only tells; the user acts on the file
    elif not action and url == ROOT and "action=" not in query:
        _root(handle, request, connections, failures, browse, browse_choices, ui, text,
              lambda: _move_pending(request, ui or _default_ui(), move), used_libraries)
    else:
        return False
    return True


def _is_song_action(query: str) -> bool:
    return parse_qs(query.lstrip("?")).get("action", [""])[0] == browse_view.PLAY_SONG_ACTION


def _resolve_to_kodi(handle: int, path: str, parsed, request, fallback,
                     entry_of: Optional[Callable[[str, str], Optional[object]]] = None) -> None:
    """The stream for Kodi. A title of Browse comes with its line's title, art and info:
    Kodi started by its URL alone (a widget, a favourite, a skin's play, the resume of a path)
    has no list item and no library row for it, and would show the id the URL ends in."""
    found: list = []
    reader = None
    if entry_of is not None:
        reader = threading.Thread(target=lambda: found.append(entry_of(parsed[0], parsed[1])),
                                  name="jellybear-play-entry", daemon=True)
        reader.start()
    resolved = _resolve(parsed[0], parsed[1], request, fallback)
    if reader is not None:
        reader.join(ENTRY_WAIT)
    item = _played_item(found[0] if found else None)
    item.setPath(resolved.url)
    if resolved.subtitles:
        item.setSubtitles(resolved.subtitles)
    item.setProperty(SESSION_PROP, resolved.to_json())
    item.setProperty(PATH_PROP, path)
    xbmcplugin.setResolvedUrl(handle, True, item)


def _played_item(entry) -> "xbmcgui.ListItem":
    if entry is not None:
        try:
            return browse_view.list_item(entry)
        except Exception:       # an odd entry costs its info, not the playback
            _LOG.warning("line of %s not built", entry.item_id, exc_info=True)
    return xbmcgui.ListItem()


ENTRY_WAIT = 5.0     # s the stream waits for its title's line; without it Kodi shows the bare id


def _browse_entry_of(request, browse, browse_choices, mapped=None):
    """(connection, item) -> the title's Browse line, or None for one Kodi's library has (its
    row carries the info; a resolved item's art would replace the library's) and on any
    failure."""
    def entry_of(cid: str, item_id: str):
        try:
            if (mapped or _default_mapped)(cid, item_id):
                return None
            listing, _ = _fetch(cid, "item/" + item_id, request, browse,
                                browse_choices or _default_browse_choices)
        except Exception:       # the bare stream still plays
            _LOG.warning("line of %s not read", item_id, exc_info=True)
            return None
        entries = [e for e in (listing.entries if listing else ()) if e.item_id == item_id]
        return entries[0] if entries else None
    return entry_of


def _default_mapped(cid: str, item_id: str) -> bool:
    from jellybear import composition
    return composition.read_mapped(cid, item_id)


def run(argv: List[str], handle: int, request=ipc.request, fallback=None, connections=None,
        ui=None, failures=None, browse=None, browse_choices=None, text=None,
        browse_connections=None, move=None, used_libraries=None) -> None:
    browse = _once(browse or _default_browse)
    text = text or strings.browse_text
    if argv and argv[0].startswith(SHOW_URL):
        # our series and library top rows: Kodi's clean asks check_exists (in production
        # default.py answers it before importing this module), and a scan of a source
        # someone added here finds nothing to add
        if not check_exists.answer(argv):
            xbmcplugin.endOfDirectory(handle, True)
        return
    try:
        query = argv[2] if len(argv) > 2 else ""
        if "action=" not in query:
            try:
                if _browse_route(argv, handle, request, ui, browse_connections, browse,
                                 browse_choices, text, used_libraries):
                    return
            except Exception:  # never an exception to Kodi
                _LOG.error("browse failed", exc_info=True)
                xbmcplugin.endOfDirectory(handle, False)
                return
        if handle >= 0 and _is_song_action(query):
            # Kodi resolves the row (context menu Play, Queue, a favourite, a widget, the
            # info dialog's Play): answer as the play route does, with no playlist change
            song = _song_query(query)
            if song is None:
                _fail(handle, "invalid url")
                return
            _resolve_to_kodi(handle, "%splay/%s/%s" % (ROOT, song[0], song[1]),
                             (song[0], song[1]), request, fallback,
                             _browse_entry_of(request, browse, browse_choices))
            return
        if "action=" in query or (argv and argv[0] == ROOT):
            try:
                handled = handle_action(argv, handle, request, connections, ui, failures,
                                        browse, browse_choices, text, browse_connections,
                                        move, used_libraries=used_libraries)
            except Exception:  # never an exception to Kodi
                _LOG.error("action failed", exc_info=True)
                if "action=" not in query:
                    xbmcplugin.endOfDirectory(handle, False)
                return
            if not handled:
                _fail(handle, "unknown action")
            return
        parsed = parse(argv[0] if argv else "")
        if parsed is None:
            _fail(handle, "invalid url")
            return
        _resolve_to_kodi(handle, argv[0], parsed, request, fallback,
                         _browse_entry_of(request, browse, browse_choices))
    except Exception as exc:  # never an exception to Kodi
        _fail(handle, type(exc).__name__)  # message may carry an ApiKey
