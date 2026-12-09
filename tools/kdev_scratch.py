#!/usr/bin/env python3
"""Give a kodi-dev worker's Jellyfin two empty libraries whose files Jellyfin may delete.

    .venv/bin/python tools/kdev_scratch.py --instance jellybear-0

kodi-dev mounts the seed media read-only, so Jellyfin cannot delete them (it answers 500).
"Scratch Movies" and "Scratch Shows" live under the worker's Jellyfin config folder instead,
which it may write: ``data/jellyfin/config/kdev-scratch/{movies,shows}``, seen by Jellyfin
as ``/config/kdev-scratch/...``. The tests put disposable copies there and delete them.
Idempotent; the library ids go into ``data/seed.json`` under ``libraries``, so
``tools/kdev_seed.py --add "tester:Scratch Movies"`` accepts the names. ``kdev seed``
rewrites ``libraries`` without them; run this tool again afterwards.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse

import requests

KDEV = "/workspaces/kodi-dev"
LIBRARIES = (("Scratch Movies", "movies", "Movie"), ("Scratch Shows", "tvshows", "Series"))
FOLDER = "kdev-scratch"
AUTH = 'MediaBrowser Client="kdev", Device="kdev_scratch", DeviceId="kdev-scratch", Version="0"'


def host_folder(instance: str, collection: str) -> str:
    """Where the tests put files for the library of ``collection`` (movies, tvshows)."""
    return os.path.join(KDEV, "instances", instance, "data", "jellyfin", "config", FOLDER,
                        "movies" if collection == "movies" else "shows")


def _call(base: str, token: str, method: str, path: str, body=None):
    answer = requests.request(method, base + path, json=body, timeout=60,
                              headers={"Authorization": AUTH + ', Token="%s"' % token})
    if answer.status_code >= 300:
        raise SystemExit("Jellyfin %s %s -> HTTP %d %s"
                         % (method, path, answer.status_code, answer.text[:200]))
    return answer.json() if answer.content else None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--instance", required=True, help="kodi-dev worker, e.g. jellybear-0")
    args = parser.parse_args(argv)
    root = os.path.join(KDEV, "instances", args.instance)
    seed_path = os.path.join(root, "data", "seed.json")
    with open(seed_path, encoding="utf-8") as f:
        seed = json.load(f)
    ports = {}
    with open(os.path.join(root, "ports.env"), encoding="utf-8") as f:
        for line in f:
            key, _, value = line.strip().partition("=")
            ports[key] = value
    base = "http://127.0.0.1:%s" % ports["JELLYFIN_PORT"]
    token = seed["admin"]["token"]
    have = {f["Name"]: f["ItemId"] for f in _call(base, token, "GET", "/Library/VirtualFolders")}
    for name, collection, kind in LIBRARIES:
        os.makedirs(host_folder(args.instance, collection), exist_ok=True)
        if name not in have:
            print("kdev_scratch: adding library %s" % name)
            query = urllib.parse.urlencode({
                "name": name, "collectionType": collection, "refreshLibrary": "true",
                "paths": "/config/%s/%s" % (FOLDER, "movies" if collection == "movies"
                                            else "shows")})
            options = {"LibraryOptions": {"EnableRealtimeMonitor": False, "TypeOptions": [
                {"Type": kind, "MetadataFetchers": [], "ImageFetchers": []}]}}
            _call(base, token, "POST", "/Library/VirtualFolders?" + query, options)
    have = {f["Name"]: f["ItemId"] for f in _call(base, token, "GET", "/Library/VirtualFolders")}
    seed.setdefault("libraries", {}).update({n: have[n] for n, _, _ in LIBRARIES})
    with open(seed_path, "w", encoding="utf-8") as f:
        json.dump(seed, f, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
