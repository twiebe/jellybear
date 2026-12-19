"""Building and wiring: the service, the plugin's fallback resolver, the connection setup.

No behaviour of its own; that lives in app/service_loop.py and the services it drives.
Modules that pull in requests or websocket are imported inside the builders, so the plugin
process pays for them only when it needs them.
"""
from __future__ import annotations

import os
import queue
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Set, Tuple

import xbmc
import xbmcgui
import xbmcvfs

from . import log, strings
from .adapters.kodi.clock import KodiClock
from .adapters.secrets.file_secrets import FileSecrets
from .domain import gate
from .domain.gate import KodiState
from .domain.events import ChangeKind

_LOG = log.get("composition")

ADDON_DATA = "special://profile/addon_data/plugin.video.jellybear/"
DATABASE = "special://database/"
JFK_DATA = "special://profile/addon_data/plugin.video.jellyfin/"
DB_NAME = "jellybear.db"
BOOKMARKS_DB_NAME = "bookmarks.db"
SECRETS_NAME = "secrets.json"
PLAYLIST_TYPES_NAME = "playlist_types.json"


@dataclass(frozen=True)
class Paths:
    addon_data: str
    db: str
    secrets: str
    database_dir: str


def paths() -> Paths:
    data = xbmcvfs.translatePath(ADDON_DATA)
    os.makedirs(data, exist_ok=True)
    return Paths(data, os.path.join(data, DB_NAME), os.path.join(data, SECRETS_NAME),
                 xbmcvfs.translatePath(DATABASE))


# logging


def install_log_mask(secrets: Optional[FileSecrets] = None,
                     where: Optional[Paths] = None) -> FileSecrets:
    """Every line of the jellybear loggers goes out without tokens and passwords."""
    where = where or paths()
    secrets = secrets or FileSecrets(where.secrets)
    log.install_mask(_cached_values(where.secrets, secrets.all_values))
    return secrets


def _cached_values(path: str, read: Callable[[], List[str]]) -> Callable[[], Iterable[str]]:
    """secrets.all_values, read again only when secrets.json changed (a stat per line)."""
    cache: dict = {}

    def values() -> Iterable[str]:
        try:
            st = os.stat(path)
            key: Tuple = (st.st_mtime_ns, st.st_ino, st.st_size)
        except OSError:
            key = ()
        if cache.get("key") != key or "values" not in cache:
            cache["values"] = read()
            cache["key"] = key
        return cache["values"]
    return values


# Jellyfin


def _make_client(url: str, verify_tls: bool, device_id: str, token: Optional[str] = None):
    from .adapters.jellyfin.client import JellyfinClient
    from .adapters.kodi.ui import device_name
    return JellyfinClient(url, verify_tls, device_id, device_name(), token)


def _make_api(client, user_id: Optional[str], connection_id: str = "", art=None):
    from .adapters.jellyfin.api import JellyfinApi
    return JellyfinApi(client, user_id, connection_id, art)


def _check_server(client):
    from .adapters.jellyfin.client import check_server
    return check_server(client)


def _discover():
    from .adapters.jellyfin import discovery
    return discovery.find()


def _make_socket(conn, token, callbacks, clock):
    from .adapters.jellyfin.websocket import ServerSocket
    return ServerSocket(conn.server_url, token, conn.device_id, conn.verify_tls, conn.id,
                        callbacks.on_change, callbacks.on_state, callbacks.on_restart, clock,
                        user_id=conn.user_id, on_rejected=callbacks.on_rejected)


# plugin process


def jellyfin_kodi_source(where: Paths):
    """jellyfin-kodi's jellyfin.db and settings.xml, read only (R-M5)."""
    from .adapters.jellyfin_kodi.source import JellyfinKodiSource
    from .adapters.kodi.ui import addon_enabled, has_addon
    return JellyfinKodiSource(where.database_dir, xbmcvfs.translatePath(JFK_DATA), has_addon,
                              addon_enabled)


def build_connection_service(ui=None, make_client=None,
                             offer_move: Callable[[], None] = lambda: None):
    """The setup flow and token renewal; the router's default factory. ``offer_move``: the
    router's offer of the jellyfin-kodi removal at the end of a setup."""
    from .adapters.kodi.ui import (KodiUi, disable_addon, has_addon, music_off,
                                   open_jellyfin_kodi)
    from .adapters.mapping.store import SqliteMappingStore
    from .app.connection_service import ConnectionService
    from .app.onboarding import Onboarding
    where = paths()
    secrets = install_log_mask(where=where)
    ui = ui or KodiUi()
    mapping = SqliteMappingStore(where.db)
    jfk = jellyfin_kodi_source(where)
    onboarding = Onboarding(ui, mapping, jfk, open_jellyfin_kodi,
                            lambda: disable_addon("plugin.video.jellyfin"))
    return ConnectionService(mapping, secrets, ui,
                             make_client or _make_client, _make_api,
                             KodiClock(xbmc.Monitor()), check=_check_server,
                             discover=_discover, has_addon=has_addon,
                             offer_move=offer_move,
                             music_on=lambda: not music_off(), onboarding=onboarding)


@contextmanager
def plugin_move() -> Iterator:
    """The jellyfin-kodi removal as the plugin sees it. Read-only use: pending,
    should_offer and mark_offered (one meta key). run() is not available here: it has no
    Kodi store and no signal (None); only the service runs it. A busy jellybear.db waits
    briefly."""
    from .adapters.kodi.ui import sync_off
    from .adapters.mapping.store import SqliteMappingStore
    from .app.jellyfin_kodi_move import MoveService
    where = paths()
    mapping = SqliteMappingStore(where.db, timeout=2)
    try:
        yield MoveService(None, jellyfin_kodi_source(where),  # type: ignore[arg-type]
                          mapping, None, sync_on=lambda: not sync_off(),
                          syncing=lambda: _library_syncs(mapping))
    finally:
        mapping.close()


def _library_syncs(mapping) -> bool:
    """A library of a connection that stays is on Sync."""
    from .app.connection_service import LEAVING_KEY
    from .domain.model import Mode
    leaving = (mapping.meta_get(LEAVING_KEY) or "").split(",")
    stored = {c.id for c in mapping.connections()}
    return any(c.mode is Mode.SYNC and c.connection_id in stored
               and c.connection_id not in leaving for c in mapping.choices())


def read_failures():
    """Items that keep failing, for the root's error line (plugin process, read only)."""
    from .adapters.mapping.store import SqliteMappingStore
    from .domain.model import FAILED_SHOWN_TRIES
    mapping = SqliteMappingStore(paths().db, timeout=2)     # busy: no line this time
    try:
        return mapping.failed_items(min_tries=FAILED_SHOWN_TRIES)
    finally:
        mapping.close()


def _stored_connection(where, cid, timeout):
    """(the stored connection or None, the device id of this Kodi), read from the mapping."""
    from .adapters.mapping.store import SqliteMappingStore
    from .app.connection_service import DEVICE_ID_KEY
    mapping = SqliteMappingStore(where.db, timeout=timeout)
    try:
        conn = next((c for c in mapping.connections() if c.id == cid), None)
        return conn, mapping.meta_get(DEVICE_ID_KEY) or ""
    finally:
        mapping.close()


def _api_of(conn, this_kodi, token, make_client, *art):
    """The API of ``conn`` under ``token``; the device id the token was issued for, this
    Kodi's for a connection stored without one."""
    return _make_api(make_client(conn.server_url, conn.verify_tls,
                                 conn.device_id or this_kodi, token), conn.user_id, *art)


def _connection_api(where, secrets, make_client, cid, timeout):
    """The API of a stored connection under its own login (plugin process)."""
    from .domain.errors import ItemError
    conn, this_kodi = _stored_connection(where, cid, timeout)
    if conn is None:
        raise ItemError("unknown connection")
    return _api_of(conn, this_kodi, secrets.token(cid) or "", make_client)


def build_plugin_fallback(make_client=None):
    """Resolving in the plugin process while the service does not answer."""
    from .adapters.kodi.settings import KodiSettings
    from .app.playback_service import PlaybackService
    where = paths()
    secrets = install_log_mask(where=where)
    make_client = make_client or _make_client

    def lookup(cid: str):
        return _connection_api(where, secrets, make_client, cid, 30)
    return PlaybackService(lookup, KodiClock(xbmc.Monitor()), KodiSettings().max_bitrate)


def _read_only(where: Paths):
    """jellybear.db for reading: ``mode=ro``, no migration, at most 2 s on a busy file.
    A missing file raises instead of being made."""
    import sqlite3
    from urllib.parse import quote
    return sqlite3.connect("file:%s?mode=ro" % quote(where.db), uri=True, timeout=2)


def _read_connections(where: Paths):
    """(the stored connections not leaving, this Kodi's device id, each one's libraries on
    browse), read only."""
    from .app.connection_service import DEVICE_ID_KEY, LEAVING_KEY
    from .domain.model import Connection
    db = _read_only(where)
    try:
        meta = dict(db.execute("SELECT key, value FROM meta WHERE key IN (?, ?)",
                               (LEAVING_KEY, DEVICE_ID_KEY)).fetchall())
        leaving = set((meta.get(LEAVING_KEY) or "").split(","))
        # the service may not have added the name column yet (0.3.1 file): "" then
        has_name = db.execute("SELECT 1 FROM pragma_table_info('connection') WHERE name='name'"
                              ).fetchone() is not None
        conns = [Connection(r[0], r[1], r[2], r[3], r[4], r[5], bool(r[6]), r[7], r[8])
                 for r in db.execute(
                     "SELECT id, server_id, server_url, server_name, user_id, user_name,"
                     " verify_tls, device_id, %s FROM connection ORDER BY rowid"
                     % ("name" if has_name else "''"))
                 if r[0] not in leaving]
        browse: Dict[str, Set[str]] = {c.id: set() for c in conns}
        for cid, library_id in db.execute(
                "SELECT connection_id, library_id FROM library_choice WHERE mode = 'browse'"):
            if cid in browse:
                browse[cid].add(library_id)
        return conns, meta.get(DEVICE_ID_KEY) or "", browse
    finally:
        db.close()


def read_browse_choices() -> Dict[str, Set[str]]:
    """Each connection not leaving and its libraries on browse (plugin process, read only).
    A missing or busy jellybear.db raises; the router then leaves browse out."""
    return _read_connections(paths())[2]


def read_used_libraries() -> Dict[str, Set[str]]:
    """Each connection's libraries on browse or sync (plugin process, read only): the ones
    a playlist may fit. A missing or busy jellybear.db raises."""
    where = paths()
    conns = _read_connections(where)[0]
    used: Dict[str, Set[str]] = {c.id: set() for c in conns}
    db = _read_only(where)
    try:
        for cid, library_id in db.execute(
                "SELECT connection_id, library_id FROM library_choice WHERE mode != 'off'"):
            if cid in used:
                used[cid].add(library_id)
    finally:
        db.close()
    return used


def read_strangers() -> Dict[str, int]:
    """Rows per connection id this profile never knew, as the service last counted them
    (plugin process, read only, 2 s on a busy file): the meta key alone, no Kodi DB."""
    from .app.rebuild_service import STRANGERS_KEY, strangers_of
    db = _read_only(paths())
    try:
        row = db.execute("SELECT value FROM meta WHERE key = ?", (STRANGERS_KEY,)).fetchone()
    finally:
        db.close()
    return strangers_of(row[0] if row else None)


def read_mapped(connection_id: str, item_id: str) -> bool:
    """Whether the title has a row of ours in Kodi's library (plugin process, read only, 2 s
    on a busy file)."""
    db = _read_only(paths())
    try:
        return db.execute("SELECT 1 FROM item_map WHERE connection_id = ? AND item_id = ?"
                          " LIMIT 1", (connection_id, item_id)).fetchone() is not None
    finally:
        db.close()


def read_owned(connection_id: str, item_ids) -> frozenset:
    """Of these titles, the ones that have a row of ours in Kodi's library (plugin process,
    read only, 2 s on a busy file)."""
    ids = list(item_ids)
    found = set()
    db = _read_only(paths())
    try:
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            found.update(r[0] for r in db.execute(
                "SELECT item_id FROM item_map WHERE connection_id = ? AND item_id IN (%s)"
                % ",".join("?" * len(chunk)), [connection_id] + chunk))
    finally:
        db.close()
    return frozenset(found)


def read_connections():
    """The stored connections not leaving (plugin process, read only, 2 s on a busy file)."""
    return _read_connections(paths())[0]


def _browse_source(conn, token, make_client, height: int):
    """A connection's browse reads, on a client (an HTTP session) of their own."""
    from .adapters.jellyfin.artwork import ArtUrls
    from .adapters.jellyfin.browse_api import JellyfinBrowse, JellyfinBrowseSource
    client = make_client(conn.server_url, conn.verify_tls, conn.device_id, token)
    return JellyfinBrowseSource(JellyfinBrowse(client, conn.user_id), conn.id,
                                ArtUrls(conn.server_url, height, conn.verify_tls))


class _AuthWatched:
    """A service-side browse source whose 401 asks for the re-login a 401 on the playback
    side asks for; the exception still reaches the caller."""

    def __init__(self, source, rejected: Callable[[], None]) -> None:
        self._source = source
        self._rejected = rejected

    def __getattr__(self, name: str):
        attr = getattr(self._source, name)

        def call(*args, **kwargs):
            from .domain.errors import AuthRejected
            try:
                return attr(*args, **kwargs)
            except AuthRejected:
                self._rejected()
                raise
        return call


def build_browse_fallback(make_client=None):
    """Browse listings in the plugin process while the service does not answer. No write:
    the connection is read with ``mode=ro``."""
    from .app.browse_service import BrowseService
    where = paths()
    secrets = install_log_mask(where=where)
    make_client = make_client or _make_client

    def sources(cid: str):
        conns, this_kodi, _ = _read_connections(where)
        conn = next((c for c in conns if c.id == cid), None)
        if conn is None:
            raise KeyError(cid)
        own = replace(conn, device_id=conn.device_id or this_kodi)
        return _browse_source(own, secrets.token(cid) or "", make_client, _gui_height())
    return BrowseService(sources, KodiClock(xbmc.Monitor()))


def build_item_actions(make_client=None, ui=None):
    """The context menu of a title (plugin process): the mapping finds the item, the
    connection's own login talks to its server."""
    from .adapters.kodi.ui import KodiUi
    from .adapters.mapping.store import SqliteMappingStore
    from .app.connection_service import connection_label
    from .app.item_actions import ItemActions
    where = paths()
    secrets = install_log_mask(where=where)
    make_client = make_client or _make_client

    def lookup(kodi_type: str, kodi_id: int):
        mapping = SqliteMappingStore(where.db, timeout=2)
        try:
            return mapping.ref_for_kodi(kodi_type, kodi_id)
        finally:
            mapping.close()

    def api_for(cid: str):
        return _connection_api(where, secrets, make_client, cid, 2)

    def label_of(cid: str) -> str:
        conn, _ = _stored_connection(where, cid, 2)
        return cid if conn is None else connection_label(conn, strings.text)
    from .adapters.kodi.settings import KodiSettings
    return ItemActions(lookup, api_for, ui or KodiUi(), label_of=label_of,
                       offer_delete=KodiSettings().offer_delete)


# service process


def kodi_state(playback_state, player) -> KodiState:
    """The gate's view of Kodi. Video counts as playing as soon as Kodi plays it, before
    the worker drained the start event."""
    return KodiState(
        video_playing=playback_state.video_playing or player.is_playing_video(),
        playing=playback_state.playing,
        modal_dialog=bool(xbmc.getCondVisibility("System.HasModalDialog")),
        idle_seconds=int(xbmc.getGlobalIdleTime()),
        screensaver=bool(xbmc.getCondVisibility("System.ScreenSaverActive")),
        seconds_since_stop=playback_state.seconds_since_stop())


def _gui_height() -> int:
    try:
        return int(xbmcgui.getScreenHeight()) or 1080
    except Exception:
        return 1080


PROBE_TIMEOUT = 0.2     # a locked Kodi DB: the gate's probe gives up, the loop tries again


def _closed_on_failure(conn, make):
    """``make()``, the store on ``conn``; a failure (StoreBusy on its ATTACH) closes it."""
    try:
        return make()
    except BaseException:
        conn.close()
        raise


def _open_store(where: Paths, clock, major: Optional[int]):
    """The Kodi video DB, gated. None (sync off) and whether to tell the user. A locked
    DB raises StoreBusy: busy is not unknown (I3)."""
    from .adapters.kodi_db import locate, schema
    from .adapters.kodi_db.video_writer import KodiVideoStore
    from .domain.errors import SchemaMismatch
    try:
        conn, profile = schema.open_checked(locate.video_db_path(where.database_dir, major),
                                            timeout=PROBE_TIMEOUT)
    except SchemaMismatch as exc:
        _LOG.warning("video database not supported, sync off: %s", exc)
        return None, None, True
    except (FileNotFoundError, OSError) as exc:
        _LOG.warning("no video database, sync off: %s", exc)
        return None, None, False
    _LOG.info("video database %s (%s)", profile.version, profile.family)
    return _closed_on_failure(
        conn, lambda: KodiVideoStore(conn, profile, where.db, wait=clock.wait)), conn, False


def _open_music_store(where: Paths, clock, major: Optional[int]):
    """The Kodi music DB, gated like the video DB: (store or None, its connection or None,
    whether to tell the user). Without it music is off; video goes on, even when sqlite
    cannot read the file. Locked: StoreBusy, as for the video DB."""
    import sqlite3
    from .adapters.kodi_db import locate, schema_music
    from .adapters.kodi_db.music_writer import KodiMusicStore
    from .domain.errors import SchemaMismatch
    try:
        conn, profile = schema_music.open_music_checked(
            locate.music_db_path(where.database_dir, major), timeout=PROBE_TIMEOUT)
    except SchemaMismatch as exc:
        _LOG.warning("music database not supported, music off: %s", exc)
        return None, None, True
    except (FileNotFoundError, OSError) as exc:
        _LOG.warning("no music database, music off: %s", exc)
        return None, None, False
    except sqlite3.Error as exc:     # unreadable or damaged
        _LOG.warning("music database unusable, music off: %s", exc)
        return None, None, True
    _LOG.info("music database %s", profile.version)
    return _closed_on_failure(
        conn, lambda: KodiMusicStore(conn, profile, where.db, wait=clock.wait)), conn, False


@dataclass(frozen=True)
class _OpenDbs:
    video: Optional[object]         # KodiVideoStore; None: sync off
    music: Optional[object]         # KodiMusicStore; None: music off
    conns: List                     # their sqlite connections, to close at the end
    unknown_kodi: bool              # tell the user: this Kodi's video DB is not supported
    unknown_music: bool
    notice: int = strings.KODI_UNKNOWN      # the text of either notice


def _open_dbs(where: Paths, clock, major: Optional[int]) -> _OpenDbs:
    """The one place Kodi's DBs are opened: the video DB, then (only with it) the music DB.
    StoreBusy while either is locked; nothing stays open then (nor on any other error),
    the next try opens both."""
    from .adapters.kodi.advanced_settings import ADVANCED_SETTINGS, external_databases
    external = external_databases(xbmcvfs.translatePath(ADVANCED_SETTINGS))
    if external.video:      # final, not busy: the local file is stale, music rides on video
        _LOG.info("Kodi's video library is on MySQL/MariaDB: sync off")
        return _OpenDbs(None, None, [], True, False, strings.MYSQL_VIDEO)
    video, conn, unknown_kodi = _open_store(where, clock, major)
    if video is None:
        return _OpenDbs(None, None, [], unknown_kodi, False)
    if external.music:
        _LOG.info("Kodi's music library is on MySQL/MariaDB: music off")
        return _OpenDbs(video, None, [conn], False, True, strings.MYSQL_MUSIC)
    try:
        music, music_conn, unknown_music = _open_music_store(where, clock, major)
    except BaseException:
        conn.close()
        raise
    return _OpenDbs(video, music, [c for c in (music_conn, conn) if c is not None],
                    False, unknown_music)


def unusable_text(exc: Exception) -> str:
    """What the user reads about a jellybear.db Jellybear cannot use (M11)."""
    from .ports.mapping_store import MappingTooNew
    return strings.get(strings.MAPPING_NEWER if isinstance(exc, MappingTooNew)
                       else strings.MAPPING_DAMAGED)


def run_service(**kw) -> None:
    """service.py: build the service and run it on this thread. A jellybear.db that is
    newer or damaged ends it with one notice naming the cause; the user acts on the file."""
    from .ports.mapping_store import MappingUnusable
    try:
        service = build_service(**kw)
    except MappingUnusable as exc:
        _LOG.error("service not started: %s", exc)
        ui = kw.get("ui")
        if ui is None:
            from .adapters.kodi.ui import KodiUi
            ui = KodiUi()
        ui.notify(unusable_text(exc))
        return
    service.run()


def build_service(*, monitor=None, ui=None, make_client=None, make_socket=None):
    """Everything the service runs, opened on the calling thread, which then calls
    ``run()`` (R12: it owns both sqlite connections)."""
    from .adapters.jellyfin.artwork import ArtUrls
    from .adapters.kodi import ipc, jsonrpc
    from .adapters.kodi.browse_view import BrowseDrop
    from .adapters.kodi.music_signal import KodiMusicSignal, RoutedSignal
    from .adapters.kodi.monitor import KodiMonitor
    from .adapters.kodi.player import KodiPlayer
    from .adapters.kodi.image_cache import KodiImageCache
    from .app.art_precache import ArtPrecacher
    from .app.art_progress import ArtProgress
    from .adapters.kodi.settings import KodiSettings
    from .adapters.kodi.signal import KodiJsonRpcSignal
    from .adapters.kodi.skin_contract import SkinContract
    from .adapters.kodi.ui import KodiUi, has_addon, mark_music_off, mark_sync_off
    from .adapters.kodi_db import locate
    from .adapters.kodi_db.bookmarks import KodiBookmarks
    from .adapters.kodi_db.routed_store import RoutedLibraryStore
    from .adapters.mapping.store import SqliteMappingStore
    from .app.artwork_service import ArtworkService
    from .adapters.playlist_types import FilePlaylistTypes
    from .app.browse_service import BrowseService, ipc_handler
    from .app.connection_service import ConnectionService
    from .app.db_opener import KodiDbOpener
    from .app import jellyfin_kodi_move
    from .app.playback_reporter import PlaybackState, PlaybackWorker
    from .app.playback_service import PlaybackService
    from .app.rebuild_service import RebuildService
    from .app.segment_service import SegmentService
    from .app.service_loop import KodiDbs, Parts, Servers, Service
    from .app.sync_service import SYNCED_TYPES, SyncService
    from .app.userdata_service import UserDataService

    where = paths()
    secrets = install_log_mask(where=where)
    commands: "queue.Queue" = queue.Queue()
    monitor = monitor if monitor is not None else KodiMonitor(commands)
    clock = KodiClock(monitor)
    ui = ui or KodiUi()
    make_client = make_client or _make_client
    make_socket = make_socket or _make_socket
    player = KodiPlayer(commands)

    mapping = SqliteMappingStore(where.db)
    closers = [mapping.close]
    major = locate.kodi_major(xbmc.getInfoLabel("System.BuildVersion"))
    pstate = PlaybackState(clock)

    def state() -> KodiState:
        return kodi_state(pstate, player)

    def may_precache() -> bool:
        """The art precacher's workers ask before each image and each second while paused
        (any thread): no video, as gate.may_write_metadata, without the GUI's conditions."""
        if pstate.video_playing or player.is_playing_video():
            return False
        return (pstate.seconds_since_stop() >= gate.STOP_GRACE_SECONDS
                and KodiSettings().preload_images())

    precacher = ArtPrecacher(KodiImageCache(), may_precache, KodiSettings().preload_workers(),
                             enabled=KodiSettings().preload_images)
    art_progress = ArtProgress(
        precacher, ui, xbmcgui.Window(10000), state,
        lambda done, total: strings.text(strings.ART_PROGRESS, done=done, total=total),
        strings.get(strings.TITLE), clock.monotonic)

    def removal_goes_on() -> bool:
        """Between two chunks of a removal: not when Kodi quits or playback started."""
        return not clock.wait(0) and gate.may_write_metadata(state())

    height = _gui_height()
    # what needs Kodi's DBs: set by open_dbs, at once or (DB locked) late from the loop
    store = None
    sync_enabled = False
    types = tuple(t for t in SYNCED_TYPES if t != "music")
    late_signal = _LateSignal(KodiJsonRpcSignal(ADDON_DATA, clock, kodi_major=major))
    bookmarks = _bookmark_service(where)

    def open_dbs() -> KodiDbs:
        nonlocal store, sync_enabled, types
        dbs = _open_dbs(where, clock, major)
        mark_sync_off(dbs.video is None)    # the plugin hides the jellyfin-kodi removal
        mark_music_off(dbs.music is None)   # the plugin's library dialog
        if dbs.video is None:
            return KodiDbs(False, sync_off_notice=dbs.unknown_kodi, notice=dbs.notice)
        # all in locals first: a failure here closes the DBs and changes nothing (I-1)
        try:
            routed = RoutedLibraryStore(dbs.video, dbs.music)
            scanner = KodiMusicSignal(ADDON_DATA, clock)    # the music DB's, or flag resets
            routed_signal = RoutedSignal(
                late_signal.target, scanner if dbs.music is not None else None,
                routed.take_written, scan_only=None if dbs.music is not None else scanner)
            artwork = ArtworkService(routed, mapping, ArtUrls("", height), state)
            artwork.due()       # a first start stores the key at once
            rebuild = RebuildService(routed, mapping, secrets, routed_signal,
                                     go_on=removal_goes_on)
        except BaseException:
            for conn in dbs.conns:
                conn.close()
            raise
        store, sync_enabled, late_signal.target = routed, True, routed_signal
        bookmarks.kodi = KodiBookmarks(locate.video_db_path(where.database_dir, major))
        if dbs.music is not None:
            types = SYNCED_TYPES
        return KodiDbs(True, rebuild, artwork, types, [c.close for c in dbs.conns],
                       music_off_notice=dbs.unknown_music, notice=dbs.notice)

    opener = KodiDbOpener(open_dbs, clock)
    first = opener.try_open()
    if first is None:                   # Kodi's DB is locked: not yet, not off
        mark_sync_off(True)
        mark_music_off(False)           # the dialog keeps music while the DB is locked
        first = KodiDbs(False)
    closers[:0] = first.closers
    signal = late_signal if opener.pending else late_signal.target

    jfk = jellyfin_kodi_source(where)
    connections = ConnectionService(mapping, secrets, ui, make_client, _make_api, clock,
                                    check=_check_server, discover=_discover,
                                    has_addon=has_addon)
    servers = Servers()
    bookmarks.bind(servers.server, servers.connection)

    segments = SegmentService(servers.server, SkinContract(xbmcgui.Window(10000)), player,
                              modes=KodiSettings().segment_modes)
    browse_sources: Dict[str, object] = {}      # by connection id, built on the loop thread

    def sources(cid: str):
        """The IPC thread's lookup: memory only, no sqlite."""
        if servers.connection(cid) is None:     # removed
            raise KeyError(cid)
        return browse_sources[cid]
    browse = BrowseService(sources, clock, playlist_types=FilePlaylistTypes(
        os.path.join(where.addon_data, PLAYLIST_TYPES_NAME)))

    def forget_source(cid: str) -> None:
        """A removed connection keeps no browse client."""
        browse_sources.pop(cid, None)
    servers.watch_drop(forget_source)
    browse_drop = BrowseDrop(browse.drop)
    playback = PlaybackWorker(servers.server, mapping, signal, player, clock, pstate,
                              listeners=[segments, browse_drop, bookmarks])
    userdata = UserDataService(mapping, servers.server, signal, jsonrpc.call, clock=clock,
                               played_lately=pstate.played_lately)

    def _dropping(cid: str, then: Callable, *, userdata: bool = True) -> Callable:
        """A socket callback that first drops the connection's browse listings. Play state
        (userdata=False) drops only the listings holding that item; our own stop drops
        all of them through BrowseDrop."""
        def call(value) -> None:
            if userdata or getattr(value, "kind", None) is not ChangeKind.USERDATA:
                browse.drop(cid)
            else:
                browse.drop_item(cid, value.ref.item_id)
            then(value)
        return call

    def make_parts(conn, callbacks) -> Parts:
        # the device id the token was issued for; this Kodi's for one stored without
        token = secrets.token(conn.id)
        own = replace(conn, device_id=conn.device_id or connections.device_id())
        server = _api_of(own, "", token, make_client,
                         conn.id, ArtUrls(conn.server_url, height, conn.verify_tls))
        # Servers.watch_auth's path: the loop renews once, and ignores it for a replaced server
        browse_sources[conn.id] = _AuthWatched(_browse_source(own, token, make_client, height),
                                               lambda: servers.auth_rejected(conn.id, server))
        browse.drop(conn.id)
        bookmarks.catch_up_once(conn.id)
        callbacks = replace(callbacks, on_change=_dropping(conn.id, callbacks.on_change, userdata=False),
                            on_state=_dropping(conn.id, callbacks.on_state))
        if not sync_enabled:
            return Parts(server)
        sync = SyncService(conn, server, store, mapping, signal, ui, state,
                           callbacks.sync_clock, text=strings.sync_text,
                           title=strings.get(strings.TITLE), types=types, art=precacher.add,
                           art_note=art_progress.note)
        return Parts(server, sync, make_socket(own, token or "", callbacks, clock))

    browse_answer = ipc_handler(browse)

    def handle(msg: dict) -> dict:
        op = msg.get("op")
        if op == "browse":              # here on the IPC thread; never waits for the loop
            return browse_answer(msg)
        if op in ("browse_drop", "item_deleted"):    # changed from the context menu
            cid = msg.get("connection_id")
            if not isinstance(cid, str):
                return {"ok": False, "error": "bad request"}
            browse.drop(cid)
            if op == "browse_drop":
                return {"ok": True}
        if op == "connections_changed":
            browse.clear()
        return service.handle_ipc(msg)

    service = Service(
        commands=commands, clock=clock, mapping=mapping, make_parts=make_parts,
        servers=servers, renew=connections.renew, playback=playback, userdata=userdata,
        signal=signal, state=state, notify=ui.notify, text=strings.get,
        sync_enabled=sync_enabled, rebuild=first.rebuild,
        opener=opener if opener.pending else None,
        ipc=ipc.IpcServer(handle),
        resolve=ipc.resolve_handler(PlaybackService(servers.server, clock,
                                                     KodiSettings().max_bitrate),
                                    before_play=bookmarks.before_play),
        closers=closers, sync_off_notice=first.sync_off_notice, keep=(monitor, player),
        artwork=first.artwork, token_of=secrets.token, forget=secrets.forget,
        drop_leftovers=secrets.drop_leftovers, synced_types=types,
        music_off_notice=first.music_off_notice, off_text=first.notice,
        move=jellyfin_kodi_move.MoveService(store, jfk, mapping, signal, go_on=removal_goes_on)
        if sync_enabled and jellyfin_kodi_move.MOVE_ENABLED else None,
        ok=ui.ok, move_enabled=jfk.enabled, stoppers=[bookmarks.stop, precacher.stop],
        precacher=precacher, art_progress=art_progress)
    return service


def _bookmark_service(where: Paths):
    """Bookmarks kept on the server (app/bookmark_service.py); Kodi's DB comes with
    open_dbs, the servers once they exist."""
    from .adapters.jellyfin.kodi_url import for_kodi
    from .adapters.kodi.settings import KodiSettings
    from .adapters.mapping.bookmarks import BookmarkBase
    from .app.bookmark_service import BookmarkService
    base = BookmarkBase(os.path.join(where.addon_data, BOOKMARKS_DB_NAME))
    return BookmarkService(None, None, base, KodiSettings().backup_bookmarks, xbmcvfs.exists,
                           time.monotonic, for_kodi)


class _LateSignal:
    """The KodiSignal of a service whose Kodi DBs open late: playback and the play state
    call it from the start, ``target`` becomes the RoutedSignal once the DBs are open."""

    def __init__(self, target) -> None:
        self.target = target

    def __getattr__(self, name: str):
        return getattr(self.target, name)
