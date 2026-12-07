#!/usr/bin/env python3
"""Write a signed-in Jellybear profile into a kodi-dev worker.

    .venv/bin/python tools/kdev_seed.py --instance jellybear-0 --add tester:Movies --add nopass:Shows

Kodi must be stopped; Jellyfin must run (the tokens come from it):

    docker stop kodi-dev-NAME-kodi-1 && docker rm kodi-dev-NAME-kodi-1
    .venv/bin/python tools/kdev_seed.py --instance NAME --add tester:Movies --add nopass:Shows
    /workspaces/kodi-dev/kdev -i NAME up

Each ``--add USER[:LIB,LIB…]`` is one connection to ``http://jellyfin:8096`` as that seeded
user, with its own device id and the libraries named on SYNC (``LIB=browse`` on BROWSE); the
others stay off.
Without ``--add`` it writes ``tester:Movies,Shows``. ``jellybear.db`` and ``secrets.json``
in the instance's addon_data are replaced, and Kodi's video and music databases are set back
to the pool's template, so no row of a connection from an earlier seed is left.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sqlite3
import subprocess
import sys
import uuid
from typing import Dict, List, Optional, Sequence, Tuple

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "plugin.video.jellybear", "resources", "lib"))

from jellybear import __version__  # noqa: E402
from jellybear.adapters.mapping.store import SqliteMappingStore  # noqa: E402
from jellybear.domain.model import Connection, LibraryChoice, Mode  # noqa: E402

KDEV = "/workspaces/kodi-dev"
ADDON_ID = "plugin.video.jellybear"
SERVER_URL = "http://jellyfin:8096"
DEFAULT = "tester:Movies,Shows"

Add = Tuple[str, Tuple[str, ...]]       # user name, libraries on SYNC ("NAME=browse": BROWSE)
BROWSE_SUFFIX = "=browse"


def library_mode(lib: str) -> Tuple[str, Mode]:
    """The library name of an ``--add`` entry and the mode it is stored on."""
    if lib.endswith(BROWSE_SUFFIX):
        return lib[:-len(BROWSE_SUFFIX)], Mode.BROWSE
    return lib, Mode.SYNC


def parse_add(text: str) -> Add:
    user, _, libs = text.partition(":")
    if not user:
        raise argparse.ArgumentTypeError("USER[:LIB,LIB…] expected, got %r" % text)
    return user, tuple(lib for lib in libs.split(",") if lib)


def _ports(instance_dir: str) -> dict:
    ports = {}
    with open(os.path.join(instance_dir, "ports.env"), encoding="utf-8") as f:
        for line in f:
            key, _, value = line.strip().partition("=")
            if key:
                ports[key] = value
    return ports


def _auth(device_id: str, token: str = "") -> str:
    header = ('MediaBrowser Client="Jellybear", Device="kodi-dev", DeviceId="%s", '
              'Version="%s"' % (device_id, __version__))
    return header + (', Token="%s"' % token if token else "")


def _ok(answer: requests.Response, what: str) -> requests.Response:
    if not 200 <= answer.status_code < 300:
        raise SystemExit("%s: HTTP %d %s" % (what, answer.status_code, answer.text[:200]))
    return answer


LIBRARY_UPDATE_SECONDS = 2


def _short_library_updates(base: str, api_key: str) -> None:
    """Jellyfin holds back LibraryChanged for LibraryUpdateDuration (30 s by default): the
    metadata tests waited for it again and again. The worker's Jellyfin announces after 2 s."""
    headers = {"Authorization": _auth("kdev-seed", api_key)}   # Jellyfin 12 refuses X-Emby-Token
    config = _ok(requests.get(base + "/System/Configuration", headers=headers, timeout=30),
                 "server configuration").json()
    if config.get("LibraryUpdateDuration") != LIBRARY_UPDATE_SECONDS:
        config["LibraryUpdateDuration"] = LIBRARY_UPDATE_SECONDS
        _ok(requests.post(base + "/System/Configuration", json=config, headers=headers,
                          timeout=30), "server configuration")


def _kodi_running(instance: str) -> bool:
    out = subprocess.run(["docker", "ps", "-q", "--filter",
                          "name=^kodi-dev-%s-kodi-1$" % instance],
                         stdout=subprocess.PIPE, text=True, check=True).stdout
    return bool(out.strip())


def addon_data(instance: str) -> str:
    return os.path.join(KDEV, "instances", instance, "data", "kodi", "userdata", "addon_data",
                        ADDON_ID)


def _fresh_dbs(template: str, target: str, prefix: str) -> None:
    """Copy the template's ``prefix*.db`` over the worker's."""
    found = glob.glob(os.path.join(template, prefix + "*.db"))
    # a newer one Kodi made from the template (Kodi 22): it migrates the template's again
    names = {os.path.basename(p) for p in found}
    for path in glob.glob(os.path.join(target, prefix + "*.db*")):
        if os.path.basename(path).split(".db")[0] + ".db" not in names:
            os.unlink(path)
    for path in found:
        dest = os.path.join(target, os.path.basename(path))
        for name in (dest, dest + "-wal", dest + "-shm"):
            try:
                os.unlink(name)
            except FileNotFoundError:
                pass
        # the template is in WAL mode: a backup reads its -wal too, a file copy would not
        src, dst = sqlite3.connect("file:%s?mode=ro" % path, uri=True), sqlite3.connect(dest)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()


def fresh_video_db(instance_dir: str) -> None:
    """Copy the pool template's video and music databases over the worker's. A replacing
    seed drops jellybear.db, and Jellybear leaves Kodi rows of a connection it never knew
    alone."""
    pool = os.path.basename(instance_dir.rstrip("/")).rsplit("-", 1)[0]
    template = os.path.join(os.path.dirname(instance_dir.rstrip("/")), pool, "data",
                            "kodi-template", "userdata", "Database")
    target = os.path.join(instance_dir, "data", "kodi", "userdata", "Database")
    if not glob.glob(os.path.join(template, "MyVideos*.db")):
        raise SystemExit("no video database in %s" % template)
    _fresh_dbs(template, target, "MyVideos")
    _fresh_dbs(template, target, "MyMusic")


def seed(instance: str, adds: Sequence[Add], replace: bool = True,
         users: Optional[Dict[str, dict]] = None) -> List[str]:
    """Sign each user in and store its connection; the connection ids in order.

    ``replace=False`` keeps the stored connections and secrets and adds these (tests).
    ``users``: {name: {"id", "password"}} of users a test made, next to seed.json's.
    """
    if instance.startswith("pool-"):
        raise SystemExit("%s belongs to the shared pools: seed a jellybear worker" % instance)
    if _kodi_running(instance):
        raise SystemExit("Kodi of %s runs: stop it first, it writes jellybear.db" % instance)
    instance_dir = os.path.join(KDEV, "instances", instance)
    with open(os.path.join(instance_dir, "data", "seed.json"), encoding="utf-8") as f:
        seed_data = json.load(f)
    known = dict(seed_data["users"], **(users or {}))
    base = "http://127.0.0.1:%s" % _ports(instance_dir)["JELLYFIN_PORT"]
    for user, libs in adds:
        if user not in known:
            raise SystemExit("no seeded user %r" % user)
        unknown = {library_mode(lib)[0] for lib in libs} - set(seed_data["libraries"])
        if unknown:
            raise SystemExit("no seeded library %s" % ", ".join(sorted(unknown)))
    info = _ok(requests.get(base + "/System/Info/Public", timeout=30), "server info").json()

    # every sign-in first: a failed one leaves the worker as it was
    signed = []
    for user, libs in adds:
        # its own device id: Jellyfin ends the sessions of a device id at each sign-in (R27)
        device_id = uuid.uuid4().hex
        password = known[user]["password"]
        answer = _ok(requests.post(base + "/Users/AuthenticateByName",
                                   json={"Username": user, "Pw": password},
                                   headers={"Authorization": _auth(device_id)}, timeout=30),
                     "sign-in of %s" % user).json()
        if answer["User"]["Id"] != known[user]["id"]:
            raise SystemExit("user id %s differs from seed.json" % answer["User"]["Id"])
        signed.append((user, libs, device_id, password, answer))
    _short_library_updates(base, seed_data["admin"]["api_key"])

    folder = addon_data(instance)
    os.makedirs(folder, exist_ok=True)
    secrets_path = os.path.join(folder, "secrets.json")
    secrets = {}
    if replace:
        fresh_video_db(instance_dir)
        for name in ("jellybear.db", "jellybear.db-wal", "jellybear.db-shm", "secrets.json"):
            try:
                os.unlink(os.path.join(folder, name))
            except FileNotFoundError:
                pass
    elif os.path.exists(secrets_path):
        with open(secrets_path, encoding="utf-8") as f:
            secrets = json.load(f)

    ids = []
    mapping = SqliteMappingStore(os.path.join(folder, "jellybear.db"))
    try:
        for user, libs, device_id, password, answer in signed:
            server_id, user_id = answer["ServerId"], answer["User"]["Id"]
            if not mapping.meta_get("device_id"):
                mapping.meta_set("device_id", device_id)
            # the worker's template carries Jellyfin for Kodi: answered once already, so the
            # removal's offer does not stop the first root listing of a test with a dialog
            mapping.meta_set("jellyfin_kodi.offered", "1")     # app/jellyfin_kodi_move.py OFFERED_KEY
            conn = Connection(uuid.uuid4().hex, server_id, SERVER_URL,
                              info.get("ServerName", ""), user_id, user, True, device_id)
            mapping.save_connection(conn)
            # one choice row per library and server: a library not stored is OFF
            for name, mode in map(library_mode, libs):
                mapping.set_choice(LibraryChoice(server_id, seed_data["libraries"][name],
                                                 conn.id, mode))
            secrets[conn.id] = {"token": answer["AccessToken"], "password": password}
            ids.append(conn.id)
    finally:
        mapping.close()

    fd = os.open(secrets_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(secrets, f)
    return ids


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--instance", required=True, help="kodi-dev instance, e.g. jellybear-0")
    parser.add_argument("--add", action="append", type=parse_add, metavar="USER[:LIB,LIB…]",
                        help="one connection as a seeded user, the libraries on sync, "
                             "LIB=browse on browse (repeatable; default %s)" % DEFAULT)
    args = parser.parse_args()
    adds = args.add or [parse_add(DEFAULT)]
    for (user, libs), cid in zip(adds, seed(args.instance, adds)):
        print("jellybear: %s signed in as %s (%s), connection %s"
              % (args.instance, user, ", ".join(libs) or "no library", cid))


if __name__ == "__main__":
    main()
