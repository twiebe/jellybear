"""Kodi's clean asks plugin://plugin.video.jellybear/show/<cid>/<id>/?kodi_action=check_exists
for our series and library top rows (CPluginDirectory::CheckExists, through the add-on's
medialibraryscanpath). A false "gone" deletes the show and its ids, so only a row we can
prove stale gets False."""
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
import xbmcplugin

from jellybear.adapters.kodi import check_exists
from jellybear.adapters.mapping.store import SqliteMappingStore
from jellybear.domain.model import Connection, ItemRef, KodiRef, LibraryChoice, Mode, UserData

SHOW = "plugin://plugin.video.jellybear/show/"
CONN = Connection("c1", "srv", "http://jf:8096", "Jelly", "u1", "ann", True, "dev")
ROOT = Path(__file__).resolve().parents[2]
NO_USER_DATA = UserData(False, 0, 0.0, None, False)


@pytest.fixture
def jb(tmp_path):
    """jellybear.db with connection c1: show s1 mapped in library lib-s, lib-b a library
    chosen without a show yet, movie m1."""
    path = str(tmp_path / "jellybear.db")
    store = SqliteMappingStore(path)
    store.save_connection(CONN)
    store.set_choice(LibraryChoice("srv", "lib-s", "c1", Mode.SYNC))
    store.set_choice(LibraryChoice("srv", "lib-b", "c1", Mode.SYNC))
    store.put_item(ItemRef("c1", "s1"), "lib-s", KodiRef("tvshow", 4, None, 9), "e",
                   NO_USER_DATA, kodi_db="video")
    store.put_item(ItemRef("c1", "m1"), "lib-m", KodiRef("movie", 5, 6, 7), "e",
                   NO_USER_DATA, kodi_db="video")
    store.close()
    return path


@pytest.mark.parametrize("url", [
    SHOW + "c1/s1/",            # a mapped show
    SHOW + "c1/lib-s/",         # the library top of mapped shows
    SHOW + "c1/lib-b/",         # a library of the connection
])
def test_our_rows_exist(jb, url):
    assert check_exists.exists(url, jb)


@pytest.mark.parametrize("url", [
    SHOW + "c9/s1/",            # no such connection (removed)
    SHOW + "c1/s9/",            # not mapped
    SHOW + "c1/m1/",            # mapped, but no show
    SHOW + "c1/lib-m/",         # a library of movies only, not chosen
    SHOW + "c1/",
    SHOW,
    SHOW + "c1/s1/x/",
    SHOW + "c1/s1/../s1/",
    "plugin://plugin.video.jellybear/c1/s1/",               # 0.3.0's form: not under show/
    "plugin://plugin.video.jellybear/play/c1/episode/",
    "plugin://plugin.video.jellybear/play/c1/episode/e1",
    "plugin://plugin.video.jellybear/",
    "plugin://plugin.video.JELLYBEAR/show/c1/s1/",
    "plugin://plugin.video.jellyfin/show/c1/s1/",
    "",
])
def test_anything_else_does_not(jb, url):
    assert not check_exists.exists(url, jb)


def test_an_unreadable_db_keeps_the_row(tmp_path):
    """Missing, damaged, or not ours to read: a false "gone" would delete the show."""
    missing = str(tmp_path / "missing.db")
    assert check_exists.exists(SHOW + "c1/s1/", missing)
    assert not os.path.exists(missing)              # read only: never made
    damaged = tmp_path / "damaged.db"
    damaged.write_bytes(b"not a database" * 100)
    assert check_exists.exists(SHOW + "c1/s1/", str(damaged))
    empty = tmp_path / "empty.db"
    sqlite3.connect(str(empty)).close()             # no tables yet
    assert check_exists.exists(SHOW + "c1/s1/", str(empty))


def test_a_locked_db_keeps_the_row(jb):
    holder = sqlite3.connect(jb, isolation_level=None)
    holder.execute("PRAGMA journal_mode = DELETE")
    holder.execute("BEGIN EXCLUSIVE")
    try:
        assert check_exists.exists(SHOW + "c1/s9/", jb)    # would be False if readable
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert not check_exists.exists(SHOW + "c1/s9/", jb)


def test_a_path_outside_show_is_false_even_unreadable(tmp_path):
    assert not check_exists.exists("plugin://plugin.video.jellybear/play/c1/episode/",
                                   str(tmp_path / "missing.db"))


@pytest.mark.parametrize("query", ["", "?action=rebuild", "?kodi_action=other",
                                   "?kodi_action=check_existsx"])
def test_answer_leaves_other_calls_alone(kodi_profile, query):
    assert not check_exists.answer([SHOW + "c1/s1/", "3", query])
    assert xbmcplugin.RESOLVED == []


def test_answer_resolves_with_the_verdict(kodi_profile, jb):
    data = kodi_profile / "addon_data" / "plugin.video.jellybear"
    data.mkdir(parents=True)
    os.replace(jb, data / "jellybear.db")

    assert check_exists.answer([SHOW + "c1/s1/", "3", "?kodi_action=check_exists"])
    assert check_exists.answer([SHOW + "c1/s9/", "4", "?kodi_action=check_exists"])

    assert [(h, ok) for h, ok, _ in xbmcplugin.RESOLVED] == [(3, True), (4, False)]


def test_answer_without_a_db_keeps_the_row(kodi_profile):
    assert check_exists.answer([SHOW + "c1/s1/", "3", "?kodi_action=check_exists"])
    assert [(h, ok) for h, ok, _ in xbmcplugin.RESOLVED] == [(3, True)]
    assert not (kodi_profile / "addon_data" / "plugin.video.jellybear" / "jellybear.db").exists()


def test_the_db_is_the_one_the_addon_uses():
    from jellybear import composition
    assert (check_exists.ADDON_DATA, check_exists.DB_NAME) == (
        composition.ADDON_DATA, composition.DB_NAME)


_RUN_DEFAULT = """
import json, sys
from pathlib import Path
import xbmcvfs, xbmcplugin
xbmcvfs.PROFILE = Path(sys.argv[1])
sys.argv = [sys.argv[2], "5", "?kodi_action=check_exists"]
entry = Path(%r)        # as Kodi runs it: runpy would put the file path into sys.argv[0]
exec(compile(entry.read_text(encoding="utf-8"), str(entry), "exec"),
     {"__name__": "__main__", "__file__": str(entry)})
print(json.dumps({"resolved": [[h, ok] for h, ok, _ in xbmcplugin.RESOLVED],
                  "heavy": sorted(m for m in sys.modules if m.startswith("jellybear.")
                                  and m not in ("jellybear.adapters", "jellybear.adapters.kodi",
                                                "jellybear.adapters.kodi.check_exists",
                                                "jellybear.domain", "jellybear.domain.addon"))}))
"""


@pytest.mark.parametrize("url, ok", [(SHOW + "c1/s1/", True), (SHOW + "c1/s9/", False)])
def test_default_py_answers_before_the_heavy_imports(tmp_path, jb, url, ok):
    """≈165 ms per call with the router's imports, ≈18 ms without (Kodi 21, x86): Kodi's clean
    makes one call per show."""
    data = tmp_path / "addon_data" / "plugin.video.jellybear"
    data.mkdir(parents=True)
    os.replace(jb, data / "jellybear.db")
    env = dict(os.environ, PYTHONPATH=str(ROOT / "tests" / "stubs"))
    script = _RUN_DEFAULT % str(ROOT / "plugin.video.jellybear" / "default.py")
    out = subprocess.run([sys.executable, "-c", script, str(tmp_path), url], env=env,
                         capture_output=True, text=True, check=True).stdout
    seen = json.loads(out.strip().splitlines()[-1])
    assert seen == {"resolved": [[5, ok]], "heavy": []}


@pytest.mark.parametrize("where", ["exists", "translatePath"])
def test_any_failure_before_the_verdict_keeps_the_row(kodi_profile, monkeypatch, where):
    """An unresolved run is "gone" for Kodi, which then deletes the show and its ids."""
    import xbmcvfs

    def boom(*args):
        raise RuntimeError("unexpected")
    target = check_exists if where == "exists" else xbmcvfs
    monkeypatch.setattr(target, where, boom)

    assert check_exists.answer([SHOW + "c1/s9/", "3", "?kodi_action=check_exists"])

    assert [(h, ok) for h, ok, _ in xbmcplugin.RESOLVED] == [(3, True)]


def test_the_fast_path_imports_little():
    """Kodi starts a fresh interpreter for every call: in Kodi 21 importing re cost ≈30 ms,
    urllib.parse ≈10 ms and typing with the module's regex ≈12 ms of a ≈58 ms call."""
    script = ("import sys; before = set(sys.modules); "
              "import jellybear.adapters.kodi.check_exists; "
              "print(' '.join(sorted(set(sys.modules) - before)))")
    env = dict(os.environ, PYTHONPATH=str(ROOT / "plugin.video.jellybear" / "resources" / "lib"))
    loaded = set(subprocess.run([sys.executable, "-c", script], env=env, capture_output=True,
                                text=True, check=True).stdout.split())
    assert not loaded & {"re", "urllib.parse", "typing", "enum"}, sorted(loaded)


def test_a_db_path_with_uri_characters_is_read(tmp_path, jb):
    odd = tmp_path / "a %20?#b"
    odd.mkdir()
    path = str(odd / "jellybear.db")
    os.replace(jb, path)
    assert check_exists.exists(SHOW + "c1/s1/", path)
    assert not check_exists.exists(SHOW + "c1/s9/", path)        # read, not just unreadable
