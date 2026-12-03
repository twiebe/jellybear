import argparse
import importlib.util
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[2] / "tools" / "kdev_seed.py"


@pytest.fixture(scope="module")
def kdev_seed():
    spec = importlib.util.spec_from_file_location("kdev_seed", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_an_add_names_the_user_and_its_libraries(kdev_seed):
    assert kdev_seed.parse_add("tester:Movies,Shows") == ("tester", ("Movies", "Shows"))
    assert kdev_seed.parse_add("nopass") == ("nopass", ())
    with pytest.raises(argparse.ArgumentTypeError):
        kdev_seed.parse_add(":Movies")


class _Answer:
    def __init__(self, status_code, text=""):
        self.status_code, self.text = status_code, text


def test_a_non_2xx_answer_stops_with_a_message(kdev_seed):
    answer = _Answer(204)
    assert kdev_seed._ok(answer, "sign-in") is answer
    with pytest.raises(SystemExit, match="sign-in of nopass: HTTP 401 denied"):
        kdev_seed._ok(_Answer(401, "denied"), "sign-in of nopass")


def test_the_auth_header_carries_the_addon_version(kdev_seed):
    from jellybear import __version__
    assert 'Version="%s"' % __version__ in kdev_seed._auth("d1", "t1")
    assert kdev_seed._auth("d1", "t1").endswith(', Token="t1"')


def _video_db(path, title):
    import sqlite3
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE IF NOT EXISTS movie(c00 TEXT)")
    con.execute("INSERT INTO movie VALUES(?)", (title,))
    con.commit()
    con.close()


def test_a_replacing_seed_starts_from_the_pool_s_video_database(kdev_seed, tmp_path):
    """jellybear.db goes on a replacing seed, so Kodi's rows of the old connections would
    stay as rows this profile never knew: the worker gets the pool template's database."""
    import sqlite3
    instances = tmp_path / "instances"
    template = instances / "jellybear" / "data" / "kodi-template" / "userdata" / "Database"
    worker = instances / "jellybear-0" / "data" / "kodi" / "userdata" / "Database"
    template.mkdir(parents=True)
    worker.mkdir(parents=True)
    _video_db(template / "MyVideos131.db", "foreign")
    _video_db(worker / "MyVideos131.db", "old jellybear row")
    (worker / "MyVideos131.db-wal").write_bytes(b"stale")
    (worker / "MyVideos131.db-shm").write_bytes(b"stale")
    # Kodi 22 made its own from the template's 131; without it Kodi migrates 131 again
    _video_db(worker / "MyVideos150.db", "old jellybear row")
    (worker / "MyVideos150.db-wal").write_bytes(b"stale")

    kdev_seed.fresh_video_db(str(instances / "jellybear-0"))

    con = sqlite3.connect(str(worker / "MyVideos131.db"))
    assert con.execute("SELECT c00 FROM movie").fetchall() == [("foreign",)]
    con.close()
    assert not (worker / "MyVideos131.db-shm").exists()
    assert sorted(p.name for p in worker.iterdir()) == ["MyVideos131.db"]


def _music_db(path, title):
    import sqlite3
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE IF NOT EXISTS song(strTitle TEXT)")
    con.execute("INSERT INTO song VALUES(?)", (title,))
    con.commit()
    con.close()


def test_fresh_db_resets_the_music_db_too(kdev_seed, tmp_path):
    """A re-seed leaves no music row of an earlier run: the template's MyMusic83 replaces
    the worker's, and a MyMusic84 Kodi 22 migrated from an older one goes."""
    import sqlite3
    instances = tmp_path / "instances"
    template = instances / "jellybear22" / "data" / "kodi-template" / "userdata" / "Database"
    worker = instances / "jellybear22-0" / "data" / "kodi" / "userdata" / "Database"
    template.mkdir(parents=True)
    worker.mkdir(parents=True)
    _video_db(template / "MyVideos131.db", "foreign")
    _music_db(template / "MyMusic83.db", "foreign song")
    _video_db(worker / "MyVideos131.db", "foreign")
    _music_db(worker / "MyMusic83.db", "foreign song")
    _music_db(worker / "MyMusic83.db", "old jellybear song")
    (worker / "MyMusic83.db-wal").write_bytes(b"stale")
    _music_db(worker / "MyMusic84.db", "old jellybear song")
    (worker / "MyMusic84.db-shm").write_bytes(b"stale")

    kdev_seed.fresh_video_db(str(instances / "jellybear22-0"))

    con = sqlite3.connect(str(worker / "MyMusic83.db"))
    assert con.execute("SELECT strTitle FROM song").fetchall() == [("foreign song",)]
    con.close()
    assert sorted(p.name for p in worker.iterdir()) == ["MyMusic83.db", "MyVideos131.db"]


def test_the_shared_pools_are_refused(kdev_seed):
    with pytest.raises(SystemExit, match="pool-3 belongs to the shared pools"):
        kdev_seed.seed("pool-3", [("tester", ("Movies",))])


def test_a_failed_sign_in_leaves_the_worker_as_it_was(kdev_seed, tmp_path, monkeypatch):
    """The video database and jellybear.db are replaced only once every user signed in."""
    import json
    worker = tmp_path / "instances" / "jellybear-0"
    data = worker / "data"
    (data / "kodi" / "userdata" / "Database").mkdir(parents=True)
    (data / "seed.json").write_text(json.dumps({
        "users": {"tester": {"id": "u1", "password": "p"}}, "libraries": {"Movies": "l1"}}))
    (worker / "ports.env").write_text("JELLYFIN_PORT=1\n")
    reset = []
    monkeypatch.setattr(kdev_seed, "KDEV", str(tmp_path))
    monkeypatch.setattr(kdev_seed, "_kodi_running", lambda instance: False)
    monkeypatch.setattr(kdev_seed, "fresh_video_db", lambda d: reset.append(d))
    monkeypatch.setattr(kdev_seed.requests, "get",
                        lambda *a, **k: _Json(200, {"ServerName": "kdev"}))
    monkeypatch.setattr(kdev_seed.requests, "post", lambda *a, **k: _Json(401, {}))
    with pytest.raises(SystemExit, match="sign-in of tester: HTTP 401"):
        kdev_seed.seed("jellybear-0", [("tester", ("Movies",))])
    assert reset == []
    assert not (data / "kodi" / "userdata" / "addon_data").exists()


class _Json(_Answer):
    def __init__(self, status_code, body):
        super().__init__(status_code, "")
        self._body = body

    def json(self):
        return self._body


def test_seed_stores_browse_mode(kdev_seed, tmp_path, monkeypatch):
    """A library name ending in ``=browse`` is stored on BROWSE, the others on SYNC."""
    import json
    import sqlite3
    worker = tmp_path / "instances" / "jellybear-0"
    data = worker / "data"
    (data / "kodi" / "userdata" / "Database").mkdir(parents=True)
    (data / "seed.json").write_text(json.dumps({
        "users": {"tester": {"id": "u1", "password": "p"}}, "admin": {"api_key": "k"},
        "libraries": {"Movies": "l1", "Shows": "l2"}}))
    (worker / "ports.env").write_text("JELLYFIN_PORT=1\n")
    monkeypatch.setattr(kdev_seed, "KDEV", str(tmp_path))
    monkeypatch.setattr(kdev_seed, "_kodi_running", lambda instance: False)
    monkeypatch.setattr(kdev_seed, "fresh_video_db", lambda d: None)
    monkeypatch.setattr(kdev_seed, "_short_library_updates", lambda base, key: None)
    monkeypatch.setattr(kdev_seed.requests, "get",
                        lambda *a, **k: _Json(200, {"ServerName": "kdev"}))
    monkeypatch.setattr(kdev_seed.requests, "post", lambda *a, **k: _Json(200, {
        "ServerId": "s1", "User": {"Id": "u1"}, "AccessToken": "t1"}))

    kdev_seed.seed("jellybear-0", [kdev_seed.parse_add("tester:Movies,Shows=browse")])

    db = data / "kodi" / "userdata" / "addon_data" / kdev_seed.ADDON_ID / "jellybear.db"
    con = sqlite3.connect(str(db))
    try:
        rows = sorted(con.execute("SELECT library_id, mode FROM library_choice"))
    finally:
        con.close()
    assert rows == [("l1", "sync"), ("l2", "browse")]


def test_the_worker_jellyfin_announces_library_changes_after_2_s(kdev_seed, monkeypatch):
    """The seed posts the server configuration back with LibraryUpdateDuration 2, once."""
    posted = []
    config = {"LibraryUpdateDuration": 30, "ServerName": "kdev"}
    monkeypatch.setattr(kdev_seed.requests, "get", lambda *a, **k: _Json(200, dict(config)))
    monkeypatch.setattr(kdev_seed.requests, "post",
                        lambda url, json, headers, timeout: posted.append(
                            (url, json, headers)) or _Json(204, {}))

    kdev_seed._short_library_updates("http://jf", "key")
    assert posted == [("http://jf/System/Configuration",
                       {"LibraryUpdateDuration": 2, "ServerName": "kdev"},
                       {"Authorization": kdev_seed._auth("kdev-seed", "key")})]

    config["LibraryUpdateDuration"] = 2
    kdev_seed._short_library_updates("http://jf", "key")
    assert len(posted) == 1
