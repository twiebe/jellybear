"""The assembled service against fixture DBs in a stub Kodi profile, with a fake HTTP client."""
import inspect
import json as jsonlib
import os
import shutil
import sqlite3
from dataclasses import replace
import threading
import time
from types import SimpleNamespace

import pytest
import xbmc
import xbmcgui

from fakes import FakeClock, FakeUi, raw_item
from jellybear import composition, log, strings
from jellybear.adapters.kodi import ipc
from jellybear.adapters.mapping.store import SqliteMappingStore
from jellybear.adapters.secrets.file_secrets import FileSecrets
from jellybear.app.playback_service import Resolved
from jellybear.domain.model import Connection, ItemRef, LibraryChoice, Mode
from jellybear.ports.player import EventKind, PlayerEvent

HERE = os.path.dirname(os.path.abspath(__file__))
KODI_DB = os.path.join(HERE, "..", "fixtures", "kodi_db", "MyVideos131.db")
PLAYBACK_INFO = os.path.join(HERE, "..", "fixtures", "jellyfin", "playback_info.json")
# a closed port: the real websocket fails at once and backs off
CONN = Connection("c1", "srv", "http://127.0.0.1:9", "Jelly", "u1", "ann", True, "dev")
TOKEN = "tok-SECRET-1"
PASSWORD = "pw-SECRET-2"


class FakeClient:
    made = []
    movies = 0                  # served in pages from /Items of lib-m
    reject_browse = False       # browse reads (the ones with browse's timeout) answer 401
    after_page = None           # called once a page of movies went out

    def __init__(self, url, verify_tls, device_id, token=None):
        self.url, self.token, self.device_id = url, token, device_id
        self.base_url, self.verify_tls = url, verify_tls
        self.calls = []
        self.timeouts = []
        FakeClient.made.append(self)

    def get(self, path, params=None, timeout=None):
        self.calls.append(("GET", path))
        self.timeouts.append(timeout)
        if FakeClient.reject_browse and timeout == (5, 15):
            from jellybear.domain.errors import AuthRejected
            raise AuthRejected("401")
        if path == "/UserViews":
            return {"Items": [{"Id": "lib-m", "Name": "Movies", "CollectionType": "movies"}]}
        if path == "/Items" and params and params.get("includeItemTypes") == "Movie" \
                and params.get("parentId") == "lib-m" and FakeClient.movies:
            start, limit = params["startIndex"], params["limit"]
            page = [raw_item("m%d" % i) for i in range(start, min(start + limit,
                                                                  FakeClient.movies))]
            if FakeClient.after_page:
                FakeClient.after_page()
            return {"Items": page, "TotalRecordCount": FakeClient.movies}
        return {"Items": [], "TotalRecordCount": 0}

    def post(self, path, json=None, params=None, timeout=None):
        self.calls.append(("POST", path))
        if path.endswith("/PlaybackInfo"):
            with open(PLAYBACK_INFO, encoding="utf-8") as f:
                return jsonlib.load(f)
        return None

    def delete(self, path, params=None):
        self.calls.append(("DELETE", path))

    def server_date(self):
        return None


class RecordingSocket:
    def __init__(self, conn, token, callbacks, clock):
        self.conn, self.token, self.callbacks = conn, token, callbacks
        self.started = self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


class EventMonitor:
    """xbmc.Monitor with a real abort: waitForAbort blocks until abort or timeout."""

    def __init__(self):
        self.event = threading.Event()

    def abortRequested(self):
        return self.event.is_set()

    def waitForAbort(self, timeout=-1):
        return self.event.wait(None if timeout < 0 else timeout)


@pytest.fixture(autouse=True)
def _fresh():
    FakeClient.made.clear()
    FakeClient.movies, FakeClient.after_page = 0, None
    FakeClient.reject_browse = False
    yield
    log.install_mask(None)


@pytest.fixture
def profile(kodi_profile):
    xbmc.INFO_LABELS["System.BuildVersion"] = "21.2 (21.2.0) Git:20250105-00000000"
    database = kodi_profile / "Database"
    database.mkdir()
    shutil.copyfile(KODI_DB, str(database / "MyVideos131.db"))
    data = kodi_profile / "addon_data" / "plugin.video.jellybear"
    data.mkdir(parents=True)
    mapping = SqliteMappingStore(str(data / "jellybear.db"))
    mapping.save_connection(CONN)
    mapping.set_choice(LibraryChoice("srv", "lib-m", CONN.id, Mode.SYNC))
    mapping.close()
    secrets = FileSecrets(str(data / "secrets.json"))
    secrets.set_token(CONN.id, TOKEN)
    secrets.set_password(CONN.id, PASSWORD)
    return SimpleNamespace(data=data, video_db=str(database / "MyVideos131.db"))


def build(**kw):
    kw.setdefault("monitor", EventMonitor())
    kw.setdefault("ui", FakeUi())
    kw.setdefault("make_client", FakeClient)
    sockets = []

    def make_socket(conn, token, callbacks, clock):
        sockets.append(RecordingSocket(conn, token, callbacks, clock))
        return sockets[-1]
    kw.setdefault("make_socket", make_socket)
    service = composition.build_service(**kw)
    service.sockets = sockets
    service.ui = kw["ui"]
    return service


def posted(path):
    return [c for client in FakeClient.made for c in client.calls if c == ("POST", path)]


def _store(profile, connections=(), meta=()):
    mapping = SqliteMappingStore(str(profile.data / "jellybear.db"))
    for conn in connections:
        mapping.save_connection(conn)
    for key, value in meta:
        mapping.meta_set(key, value)
    mapping.close()


def test_a_connection_without_its_own_device_id_uses_this_kodis(profile):
    from dataclasses import replace
    _store(profile, [replace(CONN, device_id="")], [("device_id", "kodi-dev")])
    service = build()
    service.start()
    try:
        assert {c.device_id for c in FakeClient.made} == {"kodi-dev"}
        assert [s.conn.device_id for s in service.sockets] == ["kodi-dev"]
    finally:
        service.stop()
    FakeClient.made.clear()
    fallback = composition.build_plugin_fallback(make_client=FakeClient)
    fallback.resolve(CONN.id, "i1")
    assert {c.device_id for c in FakeClient.made} == {"kodi-dev"}


def test_a_removed_connection_logs_out_with_its_device_and_token(profile):
    from jellybear.app.connection_service import LEAVING_KEY
    _store(profile, meta=[(LEAVING_KEY, CONN.id)])
    service = build()
    service.start()
    try:
        logouts = [(c.device_id, c.token) for c in FakeClient.made
                   if ("POST", "/Sessions/Logout") in c.calls]
        assert logouts == [(CONN.device_id, TOKEN)]
        assert [s.started for s in service.sockets] == [False]   # leaving: never started
        assert FileSecrets(str(profile.data / "secrets.json")).token(CONN.id) is None
        mapping = SqliteMappingStore(str(profile.data / "jellybear.db"))
        assert mapping.connections() == [] and not mapping.meta_get(LEAVING_KEY)
        mapping.close()
    finally:
        service.stop()


def test_the_service_reloads_a_connection_signed_in_again(profile):
    service = build()
    service.start()
    try:
        FileSecrets(str(profile.data / "secrets.json")).set_token(CONN.id, "tok-NEW")
        service.handle_ipc({"op": "connections_changed"})
        service.cycle()
        assert [(s.token, s.started, s.stopped) for s in service.sockets] == [
            (TOKEN, True, True), ("tok-NEW", True, False)]
    finally:
        service.stop()


def test_service_syncs_with_a_known_database(profile):
    service = build()
    service.start()
    try:
        assert [(s.conn.user_id, s.token, s.started) for s in service.sockets] == \
            [(CONN.user_id, TOKEN, True)]
        mapping = SqliteMappingStore(str(profile.data / "jellybear.db"))
        assert mapping.watermark(CONN.id, "lib-m") is not None   # first sync ran (R13)
        assert mapping.meta_get("art_key")
        mapping.close()
        assert service.ui.of("notify") == []
    finally:
        service.stop()


def test_schema_mismatch_disables_sync_not_playback(profile):
    db = sqlite3.connect(profile.video_db)
    db.execute("UPDATE version SET idVersion = 100")
    db.commit()
    db.close()
    service = build()
    service.start()
    try:
        assert service.ui.of("notify") == [("notify", str(strings.KODI_UNKNOWN))]
        assert service.sockets == []                          # no sync
        assert ipc.request({"op": "rebuild"})["ok"] is False
        # playback still resolves through the service ...
        answer = ipc.request({"op": "resolve", "connection_id": CONN.id, "item_id": "i1"})
        resolved = Resolved.from_json(answer["resolved"])
        assert "/stream?static=true" in resolved.url and TOKEN not in resolved.url
        # ... and reports
        service.commands.put(PlayerEvent(EventKind.STARTED, file="f", session=answer["resolved"],
                                         ref=ItemRef(CONN.id, "i1"), video=True))
        service.cycle()
        assert posted("/Sessions/Playing")
        mapping = SqliteMappingStore(str(profile.data / "jellybear.db"))
        assert mapping.watermark(CONN.id, "lib-m") is None
        mapping.close()
    finally:
        service.stop()


def test_service_opens_the_db_of_the_running_kodi_version(profile):
    newer = os.path.join(os.path.dirname(profile.video_db), "MyVideos150.db")
    shutil.copyfile(os.path.join(HERE, "..", "fixtures", "kodi_db", "MyVideos150.db"), newer)
    service = build()
    service.start()
    try:
        assert service.ui.of("notify") == []
        assert [s.started for s in service.sockets] == [True]
        mapping = SqliteMappingStore(str(profile.data / "jellybear.db"))
        assert mapping.watermark(CONN.id, "lib-m") is not None
        mapping.close()
        db = sqlite3.connect(newer)
        assert db.execute("SELECT count(*) FROM path WHERE strPath LIKE 'plugin://%'"
                          ).fetchone()[0] == 0
        db.close()
    finally:
        service.stop()


def test_unknown_kodi_version_disables_sync(profile):
    xbmc.INFO_LABELS["System.BuildVersion"] = "20.5 (20.5.0) Git:x"
    service = build()
    service.start()
    try:
        assert service.ui.of("notify") == [("notify", str(strings.KODI_UNKNOWN))]
        assert service.sockets == []
    finally:
        service.stop()


def test_service_stops_within_2s_on_abort(profile):
    monitor = EventMonitor()
    done = threading.Event()
    built, closed = [], []

    def main():                         # like service.py: build and run on one thread
        built.append(build(monitor=monitor, make_socket=composition._make_socket))
        built[0].run()
        owners = [close.__self__ for close in built[0]._closers]
        for db in [getattr(o, "_db", o) for o in owners]:      # Kodi's, then jellybear.db
            try:
                db.execute("SELECT 1")
            except sqlite3.ProgrammingError as exc:
                closed.append("closed" in str(exc))
        done.set()
    thread = threading.Thread(target=main, daemon=True)
    thread.start()
    win = xbmcgui.Window(10000)
    deadline = time.monotonic() + 5
    while not win.getProperty(ipc.PORT_PROP) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert win.getProperty(ipc.PORT_PROP)
    time.sleep(1.2)                       # in the loop; the websocket is backing off
    began = time.monotonic()
    monitor.event.set()
    thread.join(5)
    took = time.monotonic() - began
    assert done.is_set() and took < 2.0, took
    assert win.getProperty(ipc.PORT_PROP) == ""
    assert not [t for t in threading.enumerate() if t.name.startswith("jellybear-ws")]
    assert closed == [True, True]           # both sqlite connections


def test_secrets_never_reach_the_log(profile):
    service = build()
    try:
        logger = log.get("test")
        logger.info("token %s password %s", TOKEN, PASSWORD)
        try:
            raise RuntimeError("http://jf/Videos/x?ApiKey=" + TOKEN)
        except RuntimeError:
            logger.exception("failed")
        # a token stored later (renewal) is hidden from the next line on
        FileSecrets(str(profile.data / "secrets.json")).set_token(CONN.id, "tok-SECRET-3")
        logger.warning("new %s", "tok-SECRET-3")
        text = "\n".join(line for line, _ in xbmc.LOGGED)
        assert "SECRET" not in text
        assert text.count("***") >= 4
    finally:
        service.stop()


def test_plugin_process_masks_and_resolves(profile):
    fallback = composition.build_plugin_fallback(make_client=FakeClient)
    log.get("router").error("x %s", TOKEN)
    assert TOKEN not in xbmc.LOGGED[-1][0]
    resolved = fallback.resolve(CONN.id, "i1")
    assert "/stream?static=true" in resolved.url and TOKEN not in resolved.url


def test_connection_service_for_the_router(profile):
    service = composition.build_connection_service(ui=FakeUi(), make_client=FakeClient)
    assert service.has_connection()
    log.get("router").error("y %s", PASSWORD)
    assert PASSWORD not in xbmc.LOGGED[-1][0]


def test_connection_service_gets_the_onboarding(profile):
    from jellybear.adapters.kodi import ui as kodi_ui
    from jellybear.app.onboarding import Onboarding
    ui = FakeUi()
    service = composition.build_connection_service(ui=ui, make_client=FakeClient)
    onboarding = service._onboarding
    assert isinstance(onboarding, Onboarding)
    assert onboarding._ui is ui
    assert onboarding._open is kodi_ui.open_jellyfin_kodi
    onboarding._disable()
    assert "plugin.video.jellyfin" in xbmc.JSONRPC[-1]


def test_abort_stops_a_first_sync_after_the_page_in_hand(profile):
    """5,000 movies and Kodi quits during page 1: nothing more is fetched or written."""
    from jellybear.domain.sync_plan import PAGE_SIZE
    monitor = EventMonitor()
    FakeClient.movies = 5000
    FakeClient.after_page = monitor.event.set
    service = build(monitor=monitor)
    began = time.monotonic()
    service.start()
    took = time.monotonic() - began
    service.stop()
    pages = [c for client in FakeClient.made for c in client.calls if c == ("GET", "/Items")]
    assert took < 2.0 and len(pages) == 1
    mapping = SqliteMappingStore(str(profile.data / "jellybear.db"))
    assert mapping.watermark(CONN.id, "lib-m") is None
    assert mapping.progress(CONN.id, "lib-m", "movie") == PAGE_SIZE
    assert len(mapping.items_of(CONN.id, "lib-m")) == PAGE_SIZE
    mapping.close()


@pytest.mark.parametrize("build_version,scans", [
    ("21.2 (21.2.0) Git:20250105-00000000", 0), ("22.0-RC2 (21.90.900) Git:x", 1)])
def test_kodi21_cleanonupdate_turns_the_scan_signal_off(profile, kodi_profile,
                                                       build_version, scans):
    (kodi_profile / "advancedsettings.xml").write_text(
        "<advancedsettings><videolibrary><cleanonupdate>true</cleanonupdate>"
        "</videolibrary></advancedsettings>", encoding="utf-8")
    xbmc.INFO_LABELS["System.BuildVersion"] = build_version
    service = build()
    service._signal.batch_written()
    sent = [r for r in xbmc.JSONRPC if '"VideoLibrary.Scan"' in r]
    assert len(sent) == scans
    assert ("Container.Refresh" in xbmc.BUILTINS) == (scans == 0)


def _mysql(kodi_profile, *tags):
    (kodi_profile / "advancedsettings.xml").write_text(
        "<advancedsettings>%s</advancedsettings>"
        % "".join("<%s><type>mysql</type><host>nas</host></%s>" % (t, t) for t in tags),
        encoding="utf-8")


def _opened_files(monkeypatch):
    opened = []
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect",
                        lambda path, *a, **kw: opened.append(str(path)) or real(path, *a, **kw))
    return opened


@pytest.mark.parametrize("tags", [("videodatabase",), ("videodatabase", "musicdatabase")])
def test_a_mysql_video_database_turns_sync_off_with_its_own_notice(
        profile, kodi_profile, monkeypatch, tags):
    from jellybear.adapters.kodi.ui import music_off, sync_off
    _mysql(kodi_profile, *tags)
    _with_music(profile, 21)
    opened = _opened_files(monkeypatch)
    service = build()
    service.start()
    try:
        assert service.ui.of("notify") == [("notify", str(strings.MYSQL_VIDEO))]
        assert service.sockets == []
        assert sync_off() and music_off()
        assert not [p for p in opened if p.endswith((".db",)) and "Database" in p]
    finally:
        service.stop()


def test_a_mysql_music_database_turns_only_music_off(profile, kodi_profile, monkeypatch):
    from jellybear.adapters.kodi.ui import music_off, sync_off
    _mysql(kodi_profile, "musicdatabase")
    _with_music(profile, 21)
    opened = _opened_files(monkeypatch)
    service = build()
    service.start()
    try:
        assert service.ui.of("notify") == [("notify", str(strings.MYSQL_MUSIC))]
        assert set(service._rebuild._store._stores) == {"video"}
        assert "music" not in service._synced_types and "movies" in service._synced_types
        assert [s.started for s in service.sockets] == [True]
        assert not sync_off() and music_off()
        assert not [p for p in opened if "MyMusic" in p]
    finally:
        service.stop()


def test_a_later_kodi_major_disables_sync(profile):
    newer = os.path.join(os.path.dirname(profile.video_db), "MyVideos150.db")
    shutil.copyfile(os.path.join(HERE, "..", "fixtures", "kodi_db", "MyVideos150.db"), newer)
    xbmc.INFO_LABELS["System.BuildVersion"] = "23.0-ALPHA1 (22.90.101) Git:x"
    service = build()
    service.start()
    try:
        assert service.ui.of("notify") == [("notify", str(strings.KODI_UNKNOWN))]
        assert service.sockets == []
    finally:
        service.stop()


@pytest.mark.parametrize("problem, text", [("newer", strings.MAPPING_NEWER),
                                           ("damaged", strings.MAPPING_DAMAGED)])
def test_an_unusable_jellybear_db_is_named_once_and_the_service_ends(profile, problem, text):
    db = str(profile.data / "jellybear.db")
    if problem == "newer":
        mapping = SqliteMappingStore(db)
        mapping.meta_set("schema_version", "99")
        mapping.close()
    else:
        with open(db, "wb") as f:
            f.write(b"not a database at all" * 300)
    ui = FakeUi()
    composition.run_service(monitor=EventMonitor(), ui=ui, make_client=FakeClient)
    assert ui.of("notify") == [("notify", str(text))]
    assert xbmcgui.Window(10000).getProperty(ipc.PORT_PROP) == ""   # no IPC server left


# v0.3: music

MUSIC_DBS = {21: ("21.2 (21.2.0) Git:20250105-00000000", "MyVideos131.db", "MyMusic83.db"),
             22: ("22.0-RC2 (21.90.900) Git:x", "MyVideos150.db", "MyMusic84.db")}


def _with_music(profile, major):
    build_version, video, music = MUSIC_DBS[major]
    xbmc.INFO_LABELS["System.BuildVersion"] = build_version
    database = os.path.dirname(profile.video_db)
    if video != "MyVideos131.db":
        shutil.copyfile(os.path.join(HERE, "..", "fixtures", "kodi_db", video),
                        os.path.join(database, video))
    path = os.path.join(database, music)
    shutil.copyfile(os.path.join(HERE, "..", "fixtures", "kodi_db", music), path)
    return path


@pytest.mark.parametrize("major", [21, 22])
def test_build_service_routes_music(profile, major):
    from jellybear.adapters.kodi.music_signal import KodiMusicSignal, RoutedSignal
    from jellybear.adapters.kodi_db.routed_store import RoutedLibraryStore
    from jellybear.app.sync_service import SYNCED_TYPES
    music_db = _with_music(profile, major)
    service = build()
    store = service._rebuild._store
    assert isinstance(store, RoutedLibraryStore)
    assert set(store._stores) == {"video", "music"}
    assert isinstance(service._signal, RoutedSignal)
    assert isinstance(service._signal._music, KodiMusicSignal)
    assert service._signal._scanner is service._signal._music
    assert service._artwork._store is store
    assert service._playback._signal is service._signal
    from jellybear.adapters.kodi.browse_view import BrowseDrop
    from jellybear.app.segment_service import SegmentService
    from jellybear.app.bookmark_service import BookmarkService
    listeners = service._playback._listeners
    assert [type(l) for l in listeners] == [SegmentService, BrowseDrop, BookmarkService]
    # bookmarks write into the video DB the store opened
    assert listeners[2].kodi._path == store._stores["video"]._conn.execute(
        "PRAGMA database_list").fetchone()[2]
    assert "music" in service._synced_types == set(SYNCED_TYPES)
    music_conn = store._stores["music"]._conn
    assert music_conn.execute("SELECT count(*) FROM song").fetchone() is not None
    assert os.path.basename(music_db) in [os.path.basename(r[2]) for r in
                                          music_conn.execute("PRAGMA database_list")]
    service.start()
    try:
        assert service.ui.of("notify") == []
    finally:
        service.stop()
    with pytest.raises(sqlite3.ProgrammingError):   # the music connection was closed
        music_conn.execute("SELECT 1")


def test_unknown_music_db_turns_music_off_with_one_notice(profile):
    music_db = _with_music(profile, 21)
    db = sqlite3.connect(music_db)
    db.execute("UPDATE version SET idVersion = 100")
    db.commit()
    db.close()
    service = build()
    service.start()
    try:
        assert service.ui.of("notify") == [("notify", str(strings.KODI_UNKNOWN))]
        assert set(service._rebuild._store._stores) == {"video"}
        assert service._signal._music is None
        from jellybear.adapters.kodi.music_signal import KodiMusicSignal
        assert isinstance(service._signal._scanner, KodiMusicSignal)
        assert "music" not in service._synced_types and "movies" in service._synced_types
        assert [s.started for s in service.sockets] == [True]    # video goes on
    finally:
        service.stop()


@pytest.mark.parametrize("problem", ["not a database", "unreadable"])
def test_a_broken_music_db_turns_music_off_with_one_notice(profile, problem):
    """A MyMusic file sqlite cannot read must not take video sync down with it."""
    music_db = _with_music(profile, 21)
    if problem == "not a database":
        with open(music_db, "wb") as f:
            f.write(b"not a database at all" * 300)
    else:
        os.chmod(music_db, 0)       # sqlite3.OperationalError: unable to open database file
    try:
        service = build()
    finally:
        os.chmod(music_db, 0o644)
    service.start()
    try:
        assert service.ui.of("notify") == [("notify", str(strings.KODI_UNKNOWN))]
        assert set(service._rebuild._store._stores) == {"video"}
        assert "music" not in service._synced_types and "movies" in service._synced_types
        assert [s.started for s in service.sockets] == [True]    # video goes on
    finally:
        service.stop()


def test_no_music_db_turns_music_off_quietly(profile):
    service = build()
    service.start()
    try:
        assert service.ui.of("notify") == []
        assert "music" not in service._synced_types
    finally:
        service.stop()


def test_music_alone_does_not_turn_sync_on(profile):
    _with_music(profile, 21)
    db = sqlite3.connect(profile.video_db)
    db.execute("UPDATE version SET idVersion = 100")
    db.commit()
    db.close()
    service = build()
    service.start()
    try:
        assert service.ui.of("notify") == [("notify", str(strings.KODI_UNKNOWN))]   # once
        assert service.sockets == [] and service._rebuild is None
    finally:
        service.stop()


# browse


def browse(cid=CONN.id, path="views"):
    return ipc.request({"op": "browse", "connection_id": cid, "path": path, "start": 0},
                       timeout=5, max_answer=ipc.MAX_BROWSE_ANSWER)


def titles(answer):
    from jellybear.domain.browse import listing_from_json
    assert answer["ok"], answer
    return [e.title for e in listing_from_json(answer["listing"]).entries]


def views_calls():
    return sum(c.calls.count(("GET", "/UserViews")) for c in FakeClient.made)


def snapshot(profile):
    db = str(profile.data / "jellybear.db")
    with open(db, "rb") as f:
        return os.stat(db).st_mtime_ns, f.read(), sorted(os.listdir(str(profile.data)))


def test_browse_op_answers_on_the_ipc_thread(profile):
    """A first sync holds the loop; a browse listing still comes, and the sync goes on."""
    FakeClient.movies = 500
    in_sync, release = threading.Event(), threading.Event()

    def hold():
        in_sync.set()
        release.wait(5)
    FakeClient.after_page = hold
    done = []

    def main():             # like service.py: the loop thread owns both sqlite connections
        service = build()
        service.start()
        service.stop()
        done.append(True)
    thread = threading.Thread(target=main, daemon=True)
    thread.start()
    try:
        assert in_sync.wait(5)
        began = time.monotonic()
        assert titles(browse()) == ["Movies"]
        assert time.monotonic() - began < 2.0
    finally:
        release.set()
        thread.join(10)
    assert done == [True]
    mapping = SqliteMappingStore(str(profile.data / "jellybear.db"))
    assert mapping.watermark(CONN.id, "lib-m") is not None      # not interrupted
    assert len(mapping.items_of(CONN.id, "lib-m")) == 500
    mapping.close()


def test_browse_works_with_sync_off(profile):
    db = sqlite3.connect(profile.video_db)
    db.execute("UPDATE version SET idVersion = 100")
    db.commit()
    db.close()
    service = build()
    service.start()
    try:
        assert service.sockets == []
        assert titles(browse()) == ["Movies"]
    finally:
        service.stop()


def test_removed_connection_is_unknown_to_browse(profile):
    service = build()
    service.start()
    try:
        assert titles(browse()) == ["Movies"]
        assert browse(cid="nope") == {"ok": False, "error": "unknown connection"}
        browse_service = inspect.getclosurevars(service._ipc._handler).nonlocals["browse"]
        held = inspect.getclosurevars(browse_service._sources).nonlocals["browse_sources"]
        assert list(held) == [CONN.id]
        mapping = SqliteMappingStore(str(profile.data / "jellybear.db"))
        mapping.remove_connection(CONN.id)
        mapping.close()
        service.handle_ipc({"op": "connections_changed"})
        service.cycle()
        assert browse() == {"ok": False, "error": "unknown connection"}
        assert held == {}       # the source goes with its connection
    finally:
        service.stop()


def test_composition_uses_only_the_public_servers_api():
    source = inspect.getsource(composition)
    assert "servers._" not in source


def test_socket_change_drops_the_cache(profile):
    from jellybear.domain.events import Change, ChangeKind
    service = build()
    service.start()
    try:
        browse()
        seen = views_calls()
        browse()
        assert views_calls() == seen                    # cached
        service.sockets[-1].callbacks.on_change(Change(ItemRef(CONN.id, "m1"),
                                                       ChangeKind.UPDATED))
        browse()
        assert views_calls() == seen + 1
        service.sockets[-1].callbacks.on_change(Change(ItemRef(CONN.id, "m1"),
                                                       ChangeKind.REMOVED))
        browse()
        assert views_calls() == seen + 2
        service.sockets[-1].callbacks.on_state(True)
        browse()
        assert views_calls() == seen + 3
    finally:
        service.stop()


def test_userdata_changes_drop_only_listings_holding_the_item(profile):
    """Play state from any client arrives every few seconds: it must not empty the listings."""
    from jellybear.domain.events import Change, ChangeKind
    service = build()
    service.start()
    try:
        browse()
        seen = views_calls()
        service.sockets[-1].callbacks.on_change(Change(ItemRef(CONN.id, "m1"),
                                                       ChangeKind.USERDATA))
        browse()
        assert views_calls() == seen            # the root lists no item "m1"
        service.sockets[-1].callbacks.on_change(Change(ItemRef(CONN.id, "lib-m"),
                                                       ChangeKind.USERDATA))
        browse()
        assert views_calls() == seen + 1        # the root lists "lib-m": dropped
    finally:
        service.stop()


def test_new_parts_drop_the_cache(profile):
    """A renewed token builds new parts: a new browse source, the old listings gone."""
    service = build()
    service.start()
    try:
        browse()
        seen = views_calls()
        FileSecrets(str(profile.data / "secrets.json")).set_token(CONN.id, "tok-NEW")
        service._rebuild_parts(service._rts[CONN.id])       # what a renewal does
        browse()
        assert views_calls() == seen + 1
        asked = [c for c in FakeClient.made if ("GET", "/UserViews") in c.calls]
        assert asked[-1].token == "tok-NEW"
    finally:
        service.stop()


def _queued(service):
    out = []
    while not service.commands.empty():
        out.append(service.commands.get_nowait())
    return out


def test_a_401_from_browse_queues_the_relogin(profile):
    """Like a 401 on the playback side (Servers.watch_auth): one auth command for the loop."""
    service = build()
    service.start()
    try:
        _queued(service)
        FakeClient.reject_browse = True
        assert browse() == {"ok": False, "error": "unreachable"}
        auth = [c for c in _queued(service) if getattr(c, "op", None) == "auth"]
        assert [(c.connection_id, c.value) for c in auth] == [
            (CONN.id, service._rts[CONN.id].parts.server)]
    finally:
        service.stop()


def test_the_browse_reads_wait_15_s_at_most(profile):
    service = build()
    service.start()
    try:
        browse()
        browse(path="children/lib-m")
        asked = [c for c in FakeClient.made if ("GET", "/UserViews") in c.calls]
        assert asked[-1].timeouts == [(5, 15), (5, 15)]
    finally:
        service.stop()


def test_a_401_in_the_plugin_fallback_is_only_unreachable(profile):
    from jellybear.domain.errors import AuthRejected
    FakeClient.reject_browse = True
    fallback = composition.build_browse_fallback(make_client=FakeClient)
    with pytest.raises(AuthRejected):
        fallback.listing(CONN.id, "views")


def test_connections_changed_clears_the_cache(profile):
    service = build()
    service.start()
    try:
        browse()
        seen = views_calls()
        assert ipc.request({"op": "connections_changed"}) == {"ok": True}
        browse()                                    # before the loop reloaded anything
        assert views_calls() == seen + 1
    finally:
        service.stop()


def test_browse_drop_forgets_the_listings_of_one_connection(profile):
    """After the context menu added a title to a playlist, its next listing is fresh."""
    service = build()
    service.start()
    try:
        browse()
        browse()
        seen = views_calls()
        assert ipc.request({"op": "browse_drop", "connection_id": CONN.id}) == {"ok": True}
        browse()
        assert views_calls() == seen + 1
        assert ipc.request({"op": "browse_drop"}) == {"ok": False, "error": "bad request"}
        seen = views_calls()
        assert ipc.request({"op": "item_deleted", "connection_id": CONN.id,
                            "item_ids": ["m1"]}) == {"ok": True}
        browse()
        assert views_calls() == seen + 1
    finally:
        service.stop()


def test_browse_source_has_its_own_client(profile):
    service = build()
    service.start()
    try:
        made = len(FakeClient.made)
        browse()
        browse(path="children/lib-m")
        assert len(FakeClient.made) == made                 # built with the parts
        asked = [c for c in FakeClient.made if ("GET", "/UserViews") in c.calls]
        assert len(asked) >= 2 and asked[-1] is not asked[0]
    finally:
        service.stop()


def _browse_rows(profile, leaving):
    from jellybear.app.connection_service import LEAVING_KEY
    other = Connection("c2", "srv2", "http://127.0.0.1:9", "Other", "u2", "bob", True, "d2")
    mapping = SqliteMappingStore(str(profile.data / "jellybear.db"))
    mapping.save_connection(other)
    mapping.set_choice(LibraryChoice("srv", "lib-b", CONN.id, Mode.BROWSE))
    mapping.set_choice(LibraryChoice("srv", "lib-o", CONN.id, Mode.OFF))
    mapping.set_choice(LibraryChoice("srv2", "lib-x", "c2", Mode.BROWSE))
    if leaving:
        mapping.meta_set(LEAVING_KEY, "c2")
    mapping.close()


def test_read_browse_choices_is_read_only(profile):
    _browse_rows(profile, leaving=True)
    before = snapshot(profile)
    assert composition.read_browse_choices() == {CONN.id: {"lib-b"}}
    assert snapshot(profile) == before


def test_read_used_libraries_holds_synced_ones_too(profile):
    _browse_rows(profile, leaving=True)
    mapping = SqliteMappingStore(str(profile.data / "jellybear.db"))
    mapping.set_choice(LibraryChoice("srv", "lib-s", CONN.id, Mode.SYNC))
    mapping.close()
    before = snapshot(profile)
    used = composition.read_used_libraries()
    assert set(used) == {CONN.id}       # c2 is leaving
    assert {"lib-b", "lib-s"} <= used[CONN.id] and "lib-o" not in used[CONN.id]
    assert snapshot(profile) == before


def test_read_connections_is_read_only(profile):
    _browse_rows(profile, leaving=True)
    before = snapshot(profile)
    assert [c.id for c in composition.read_connections()] == [CONN.id]
    assert snapshot(profile) == before


def test_read_connections_gives_the_name(profile):
    mapping = SqliteMappingStore(str(profile.data / "jellybear.db"))
    mapping.save_connection(replace(CONN, name="Büro"))
    mapping.close()
    assert [c.name for c in composition.read_connections()] == ["Büro"]


def test_read_connections_copes_with_a_file_without_the_name_column(profile):
    db = sqlite3.connect(str(profile.data / "jellybear.db"))
    db.execute("ALTER TABLE connection DROP COLUMN name")    # the service has not migrated yet
    db.commit()
    db.close()
    assert [(c.id, c.name) for c in composition.read_connections()] == [(CONN.id, "")]


def test_read_connections_gives_up_on_a_busy_file(profile):
    lock = sqlite3.connect(str(profile.data / "jellybear.db"))
    lock.execute("BEGIN EXCLUSIVE")
    try:
        began = time.monotonic()
        with pytest.raises(sqlite3.OperationalError):
            composition.read_connections()
        assert time.monotonic() - began < 3.0
    finally:
        lock.rollback()
        lock.close()


def test_read_browse_choices_leaves_a_schema_2_file_alone(profile):
    _browse_rows(profile, leaving=False)
    mapping = SqliteMappingStore(str(profile.data / "jellybear.db"))
    mapping.meta_set("schema_version", "2")
    mapping.close()
    before = snapshot(profile)
    assert composition.read_browse_choices() == {CONN.id: {"lib-b"}, "c2": {"lib-x"}}
    assert snapshot(profile) == before


def test_read_browse_choices_raises_without_a_file(kodi_profile):
    with pytest.raises(sqlite3.Error):
        composition.read_browse_choices()
    data = kodi_profile / "addon_data" / "plugin.video.jellybear"
    assert not (data / "jellybear.db").exists()


def test_read_browse_choices_gives_up_on_a_busy_file(profile):
    lock = sqlite3.connect(str(profile.data / "jellybear.db"))
    lock.execute("BEGIN EXCLUSIVE")
    try:
        began = time.monotonic()
        with pytest.raises(sqlite3.OperationalError):
            composition.read_browse_choices()
        assert time.monotonic() - began < 3.0
    finally:
        lock.rollback()
        lock.close()


def test_browse_fallback_reads_read_only(profile):
    from dataclasses import replace
    _store(profile, [replace(CONN, device_id="")], [("device_id", "kodi-dev")])
    before = snapshot(profile)
    fallback = composition.build_browse_fallback(make_client=FakeClient)
    assert [e.title for e in fallback.listing(CONN.id, "views").entries] == ["Movies"]
    asked = [c for c in FakeClient.made if ("GET", "/UserViews") in c.calls]
    assert [(c.token, c.device_id) for c in asked] == [(TOKEN, "kodi-dev")]
    with pytest.raises(KeyError):
        fallback.listing("nope", "views")
    assert snapshot(profile) == before


def test_the_service_moves_jellyfin_kodis_rows_through_the_rebuilds_store(
        profile, kodi_profile, monkeypatch):
    from jellybear.app import jellyfin_kodi_move
    monkeypatch.setattr(jellyfin_kodi_move, "MOVE_ENABLED", True)
    from jellybear.app.jellyfin_kodi_move import MoveService
    service = build()
    move = service._move
    assert isinstance(move, MoveService)
    assert move._store is service._rebuild._store       # music routed too, when present
    assert move._go_on is service._rebuild._go_on       # removal_goes_on
    assert move._mapping is service._mapping and move._signal is service._signal
    source = move._source
    assert source._db_path == os.path.join(str(kodi_profile / "Database"), "jellyfin.db")
    assert source._settings_path == os.path.join(
        str(kodi_profile / "addon_data" / "plugin.video.jellyfin"), "settings.xml")
    assert service._move_enabled == source.enabled
    assert service._ok == service.ui.ok
    assert service.handle_ipc({"op": "move_jellyfin_kodi"}) == {"ok": True}


def test_service_gets_no_move_while_dormant(profile):
    service = build()
    assert service._sync_enabled and service._move is None
    assert service.handle_ipc({"op": "move_jellyfin_kodi"})["ok"] is False


def test_a_leftover_due_key_stays_inert_while_dormant(profile, monkeypatch, caplog):
    from jellybear.app import jellyfin_kodi_move
    from jellybear.app.jellyfin_kodi_move import MOVE_KEY, MoveService

    def boom(self):
        raise AssertionError("the removal must not run while dormant")
    monkeypatch.setattr(MoveService, "run", boom)
    _store(profile, [CONN], [(MOVE_KEY, "due")])
    assert jellyfin_kodi_move.MOVE_ENABLED is False
    service = build()
    service.start()
    try:
        assert service._move is None and service._move_due is False
        assert service.handle_ipc({"op": "move_jellyfin_kodi"})["ok"] is False
    finally:
        service.stop()
    assert "jellyfin-kodi move" not in caplog.text
    mapping = SqliteMappingStore(str(profile.data / "jellybear.db"))
    assert mapping.meta_get(MOVE_KEY) == "due"          # left as it was
    mapping.close()


def test_no_move_without_sync(profile):
    xbmc.INFO_LABELS["System.BuildVersion"] = "99.0 (99.0.0) Git:20990101-00000000"
    service = build()
    assert service._move is None
    assert service.handle_ipc({"op": "move_jellyfin_kodi"})["ok"] is False


def test_the_plugin_hides_the_move_while_the_service_runs_without_sync(profile,
                                                                       kodi_profile):
    db = kodi_profile / "Database"
    db.mkdir(exist_ok=True)
    conn = sqlite3.connect(str(db / "jellyfin.db"))
    conn.execute("CREATE TABLE jellyfin(jellyfin_id TEXT UNIQUE, media_folder TEXT,"
                 " jellyfin_type TEXT, media_type TEXT, kodi_id INTEGER, kodi_fileid INTEGER,"
                 " kodi_pathid INTEGER, parent_id INTEGER, checksum INTEGER)")
    conn.commit()
    conn.close()
    with composition.plugin_move() as move:
        assert move.pending()
    xbmc.INFO_LABELS["System.BuildVersion"] = "99.0 (99.0.0) Git:20990101-00000000"
    build()
    with composition.plugin_move() as move:
        assert not move.pending() and not move.should_offer()
    xbmc.INFO_LABELS["System.BuildVersion"] = "21.2 (21.2.0) Git:20250105-00000000"
    build()
    with composition.plugin_move() as move:
        assert move.pending()


def test_the_plugin_learns_from_the_service_whether_music_is_usable(profile, kodi_profile):
    from jellybear.adapters.kodi.ui import music_off
    build()     # the profile has no MyMusic
    assert music_off()
    service = composition.build_connection_service(ui=FakeUi(), make_client=FakeClient)
    assert service._music_on() is False
    xbmcgui.Window(10000).clearProperty("jellybear.music_off")
    assert composition.build_connection_service(ui=FakeUi(),
                                                make_client=FakeClient)._music_on() is True


def test_the_setup_is_wired_with_the_offer(profile, kodi_profile):
    offers = []
    service = composition.build_connection_service(ui=FakeUi(), make_client=FakeClient,
                                                   offer_move=lambda: offers.append(1))
    service._offer_move()
    assert offers == [1]


def _choice(cid, library, mode):
    from jellybear.domain.model import LibraryChoice
    return LibraryChoice("srv", library, cid, mode)


def test_the_plugin_offers_only_while_a_library_syncs(profile, kodi_profile):
    from jellybear.adapters.mapping.store import SqliteMappingStore
    from jellybear.app.connection_service import LEAVING_KEY
    from jellybear.domain.model import Mode
    db = kodi_profile / "Database"
    db.mkdir(exist_ok=True)
    conn = sqlite3.connect(str(db / "jellyfin.db"))
    conn.execute("CREATE TABLE jellyfin(jellyfin_id TEXT UNIQUE, media_folder TEXT,"
                 " jellyfin_type TEXT, media_type TEXT, kodi_id INTEGER, kodi_fileid INTEGER,"
                 " kodi_pathid INTEGER, parent_id INTEGER, checksum INTEGER)")
    conn.commit()
    conn.close()
    store = SqliteMappingStore(composition.paths().db)
    store.set_choice(_choice("c1", "lib-m", Mode.BROWSE))      # the profile's own library
    store.set_choice(_choice("c1", "L1", Mode.BROWSE))
    store.set_choice(_choice("c1", "L2", Mode.OFF))
    with composition.plugin_move() as move:
        assert move.pending() and not move.should_offer()
    store.set_choice(_choice("c1", "L2", Mode.SYNC))
    with composition.plugin_move() as move:
        assert move.should_offer()
    store.meta_set(LEAVING_KEY, "c1")           # the only syncing connection leaves
    with composition.plugin_move() as move:
        assert not move.should_offer()
    store.close()


# I3: Kodi's DB locked at start


@pytest.fixture
def quick_open(monkeypatch):
    """No real waits: the probe gives up at once and the loop may try again at once."""
    from jellybear.app import db_opener
    monkeypatch.setattr(composition, "PROBE_TIMEOUT", 0)
    monkeypatch.setattr(db_opener, "START_STEP", 0)


def _lock(path):
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN EXCLUSIVE")
    return holder


def test_a_locked_video_db_at_start_waits_instead_of_turning_sync_off(profile, quick_open):
    from jellybear.adapters.kodi.ui import music_off, sync_off
    holder = _lock(profile.video_db)
    try:
        service = build()               # does not raise, does not wait
        service.start()
        service.cycle()
        assert service.ui.of("notify") == []         # not "Kodi version unknown"
        assert service.sockets == []
        assert sync_off() and not music_off()       # "not yet": the dialog keeps music
        # resolve answers while the DB stays locked
        answer = ipc.request({"op": "resolve", "connection_id": CONN.id, "item_id": "i1"})
        assert "/stream?static=true" in Resolved.from_json(answer["resolved"]).url
    finally:
        holder.close()
    try:
        service.cycle()                 # free now: opened, the start's sync work runs
        assert [s.started for s in service.sockets] == [True]
        assert not sync_off()
        mapping = SqliteMappingStore(str(profile.data / "jellybear.db"))
        assert mapping.watermark(CONN.id, "lib-m") is not None
        mapping.close()
        assert service.ui.of("notify") == []
        assert service._rebuild is not None and service.handle_ipc({"op": "rebuild"})["ok"]
    finally:
        service.stop()


def test_a_locked_music_db_waits_and_video_with_it(profile, quick_open):
    from jellybear.adapters.kodi.ui import music_off
    music_db = _with_music(profile, 21)
    holder = _lock(music_db)
    try:
        service = build()
        service.start()
        service.cycle()
        assert service.ui.of("notify") == [] and service.sockets == []
    finally:
        holder.close()
    try:
        service.cycle()
        assert "music" in service._synced_types and not music_off()
        assert set(service._rebuild._store._stores) == {"video", "music"}
        assert [s.started for s in service.sockets] == [True]
    finally:
        service.stop()


def test_a_mismatch_found_after_the_lock_tells_the_user(profile, quick_open):
    from jellybear.adapters.kodi.ui import sync_off
    db = sqlite3.connect(profile.video_db)
    db.execute("UPDATE version SET idVersion = 100")
    db.commit()
    db.close()
    holder = _lock(profile.video_db)
    try:
        service = build()
        service.start()
        assert service.ui.of("notify") == []
    finally:
        holder.close()
    try:
        service.cycle()
        service.cycle()
        assert service.ui.of("notify") == [("notify", str(strings.KODI_UNKNOWN))]
        assert service.sockets == [] and sync_off()
    finally:
        service.stop()


def test_a_late_open_that_fails_once_recovers_cleanly(profile, quick_open, monkeypatch):
    """I-1: an error after the DBs opened closes them, wraps the signal once and never
    reaches the loop; the next try opens."""
    from jellybear.adapters.kodi.signal import KodiJsonRpcSignal
    from jellybear.app import artwork_service, db_opener
    monkeypatch.setattr(db_opener, "BUSY_PAUSE", 0)
    opened = []
    real_open = composition._open_dbs

    def recording(*args):
        opened.append(real_open(*args))
        return opened[-1]
    monkeypatch.setattr(composition, "_open_dbs", recording)
    real_due = artwork_service.ArtworkService.due
    fails = [RuntimeError("jellybear.db stayed locked")]

    def due(self):
        if fails:
            raise fails.pop()
        return real_due(self)
    monkeypatch.setattr(artwork_service.ArtworkService, "due", due)
    holder = _lock(profile.video_db)
    try:
        service = build()
        service.start()
    finally:
        holder.close()
    try:
        service.cycle()                 # opens, then artwork.due() fails
        assert service._opener is not None and service.sockets == []
        for conn in opened[0].conns:    # the first try's connections are closed
            with pytest.raises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")
        service.cycle()                 # the next try opens
        assert service._opener is None
        assert [s.started for s in service.sockets] == [True]
        assert isinstance(service._signal.target._video, KodiJsonRpcSignal)    # one wrap
        service._signal.batch_written()
    finally:
        service.stop()


def test_a_busy_probe_holds_the_loop_thread_briefly(profile):
    """M-1: segment skip and progress run on the thread that probes."""
    from jellybear.ports.library_store import StoreBusy
    holder = _lock(profile.video_db)
    try:
        started = time.monotonic()
        with pytest.raises(StoreBusy):
            composition._open_dbs(composition.paths(), None, 21)
        assert time.monotonic() - started < 0.5
    finally:
        holder.close()


def test_make_socket_hands_on_the_rejected_callback():
    asked = []
    callbacks = SimpleNamespace(on_change=None, on_state=None, on_restart=None,
                                on_rejected=lambda: asked.append(1))
    conn = SimpleNamespace(server_url="http://h:8096", device_id="d", verify_tls=True,
                           id="c1", user_id="u")
    sock = composition._make_socket(conn, "TOKEN", callbacks, FakeClock())
    sock._on_rejected()
    assert asked == [1]


def test_read_mapped_knows_a_synced_title_read_only(profile):
    from jellybear.domain.model import ItemRef, KodiRef, UserData
    _browse_rows(profile, leaving=False)
    mapping = SqliteMappingStore(str(profile.data / "jellybear.db"))
    mapping.put_item(ItemRef(CONN.id, "m1"), "lib-s", KodiRef("movie", 1, 1, 1), "e",
                     UserData(False, 0, 0.0, None, False), kodi_db="video")
    mapping.close()
    before = snapshot(profile)
    assert composition.read_mapped(CONN.id, "m1")
    assert not composition.read_mapped(CONN.id, "b1")
    assert not composition.read_mapped("c2", "m1")
    assert composition.read_owned(CONN.id, ["m1", "b1"]) == {"m1"}
    assert composition.read_owned("c2", ["m1"]) == frozenset()
    assert snapshot(profile) == before


def test_build_service_preloads_art_in_workers_it_stops(profile):
    import xbmcaddon
    from jellybear.app.art_precache import ArtPrecacher
    xbmcaddon.Addon.SETTINGS["library.preload_workers"] = "2"
    service = build()
    precacher = service._precacher
    assert isinstance(precacher, ArtPrecacher) and precacher._workers == 2
    assert precacher.stop in service._stoppers
    from jellybear.app.art_progress import ArtProgress
    assert isinstance(service._art_progress, ArtProgress)
    assert service._art_progress._precacher is precacher
