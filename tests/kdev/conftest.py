"""Fixtures for the end-to-end tests against a running kodi-dev worker.

    KDEV_INSTANCE=jellybear-0 .venv/bin/pytest -m kdev -v

The worker must carry the Jellybear profile from
``tools/kdev_seed.py --add tester:Movies --add nopass:Shows``.
"""
import json
import os
import subprocess
from types import SimpleNamespace

import pytest

from kdev_helpers import (ADDON_ID, newest_db, restart_kodi, seed_tool, server_url,
                          set_server_url, stop)

KDEV_ROOT = "/workspaces/kodi-dev"
KDEV_BIN = os.path.join(KDEV_ROOT, "kdev")
INSTANCE = os.environ.get("KDEV_INSTANCE", "jellybear-0")
JELLYFIN = "http://jellyfin:8096"
FAULTPROXY = "http://faultproxy:8096"


@pytest.fixture(scope="session")
def kdev():
    """``kdev(cmd, *args) -> str``: one kdev command on the worker, its output."""
    def call(cmd: str, *args: str) -> str:
        result = subprocess.run([KDEV_BIN, "-i", INSTANCE, cmd] + list(args), cwd=KDEV_ROOT,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                timeout=300)
        if result.returncode != 0:
            raise AssertionError("kdev %s %s failed:\n%s%s" % (
                cmd, " ".join(args), result.stdout, result.stderr))
        return result.stdout
    return call


@pytest.fixture(scope="session")
def worker(kdev):
    """Paths, seed data and JSON helpers of the worker under test."""
    data = os.path.join(KDEV_ROOT, "instances", INSTANCE, "data")
    with open(os.path.join(data, "seed.json"), encoding="utf-8") as f:
        seed = json.load(f)
    userdata = os.path.join(data, "kodi", "userdata")
    pool = INSTANCE.rsplit("-", 1)[0]

    def rpc(method: str, params: dict = None):
        return json.loads(kdev("rpc", method, json.dumps(params or {})))

    def jf(method: str, path: str, body: dict = None):
        out = kdev("jf", method, path, *([json.dumps(body)] if body is not None else []))
        return json.loads(out) if out.strip() else {}

    def userdata_of(name: str) -> dict:
        return json.loads(kdev("userdata", "tester", name))

    ports = seed_tool()._ports(os.path.join(KDEV_ROOT, "instances", INSTANCE))

    return SimpleNamespace(
        name=INSTANCE, seed=seed, rpc=rpc, jf=jf, userdata=userdata_of,
        jellyfin="http://127.0.0.1:%s" % ports["JELLYFIN_PORT"],     # from the host
        user_id=seed["users"]["tester"]["id"],
        addon_data=os.path.join(userdata, "addon_data", ADDON_ID),
        video_db=newest_db(os.path.join(userdata, "Database", "MyVideos*.db")),
        template_db=newest_db(os.path.join(KDEV_ROOT, "instances", pool, "data",
                                           "kodi-template", "userdata", "Database",
                                           "MyVideos*.db")),
        log=os.path.join(data, "kodi", "temp", "kodi.log"))


@pytest.fixture
def stopped(worker):
    """Nothing plays at the start and at the end of the test."""
    stop(worker)
    yield
    stop(worker)


@pytest.fixture
def via_faultproxy(worker, kdev):
    """Every connection goes through the fault proxy for the test."""
    if server_url(worker) != FAULTPROXY:
        restart_kodi(worker, kdev, lambda: set_server_url(worker, FAULTPROXY))
    yield
    kdev("fault", "clear")
    stop(worker)
    restart_kodi(worker, kdev, lambda: set_server_url(worker, JELLYFIN))
