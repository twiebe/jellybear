#!/usr/bin/env python3
"""Give a kodi-dev worker's Jellyfin a "Music Videos" library of three clips.

    .venv/bin/python tools/kdev_musicvideos.py --instance jellybear-1

Jellyfin must run. Idempotent: the clips (hard links of a seeded movie, else copies) and
their ``.nfo`` files go to ``data/media/musicvideos/``, the library is added once, and its
id is written into ``data/seed.json`` under ``libraries``, so
``tools/kdev_seed.py --add tester:"Music Videos"`` accepts the name. ``kdev seed`` rewrites
``libraries`` without it; run this tool again afterwards.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
import urllib.parse
from typing import Dict, List

import requests

KDEV = "/workspaces/kodi-dev"
LIBRARY = "Music Videos"
FOLDER = "musicvideos"                 # below data/media; Jellyfin sees it as /media/musicvideos
SOURCE = os.path.join("movies", "Kdev Alpha (2001)", "Kdev Alpha (2001).mkv")
AUTH = 'MediaBrowser Client="kdev", Device="kdev_musicvideos", DeviceId="kdev-musicvideos", Version="0"'

CLIPS = (
    {"title": "Kdev Clip One", "artists": ("Neon Drift",), "album": "Afterglow Avenue",
     # <track> in the nfo is ignored by Jellyfin 12.x (no IndexNumber)
     "year": 2019, "genre": "Synthwave", "track": 1, "director": "Kdev Director"},
    {"title": "Kdev Clip Two", "artists": ("Neon Drift", "Kaito Mori")},
    {"title": "Kdev Clip Three", "artists": ("Chrome Saints",), "album": "Signal Lost",
     "actor": "Kdev Actor"},
)


def _esc(text) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def nfo(clip: Dict) -> str:
    """The clip's ``<musicvideo>`` nfo."""
    lines = ["<title>%s</title>" % _esc(clip["title"])]
    lines += ["<artist>%s</artist>" % _esc(a) for a in clip["artists"]]
    for tag in ("album", "year", "genre", "track", "director"):
        if tag in clip:
            lines.append("<%s>%s</%s>" % (tag, _esc(clip[tag]), tag))
    if "actor" in clip:
        lines.append("<actor><name>%s</name><role>Self</role></actor>" % _esc(clip["actor"]))
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<musicvideo>\n  '
            + "\n  ".join(lines) + "\n</musicvideo>\n")


def write_media(media: str) -> bool:
    """Put the clips and their nfo files in place; True if anything changed."""
    changed = False
    source = os.path.join(media, SOURCE)
    for clip in CLIPS:
        folder = os.path.join(media, FOLDER, clip["title"])
        os.makedirs(folder, exist_ok=True)
        video = os.path.join(folder, clip["title"] + ".mkv")
        if not os.path.exists(video):
            try:
                os.link(source, video)
            except OSError:
                shutil.copyfile(source, video)
            changed = True
        text = nfo(clip)
        path = os.path.join(folder, clip["title"] + ".nfo")
        try:
            with open(path, encoding="utf-8") as f:
                same = f.read() == text
        except FileNotFoundError:
            same = False
        if not same:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            changed = True
    return changed


class Jellyfin:
    def __init__(self, base: str, token: str):
        self.base, self.token = base, token

    def call(self, method: str, path: str, body=None):
        answer = requests.request(method, self.base + path, json=body, timeout=60,
                                  headers={"Authorization": AUTH + ', Token="%s"' % self.token})
        if answer.status_code >= 300:
            raise SystemExit("Jellyfin %s %s -> HTTP %d %s"
                             % (method, path, answer.status_code, answer.text[:200]))
        return answer.json() if answer.content else None

    def library_id(self):
        return next((f["ItemId"] for f in self.call("GET", "/Library/VirtualFolders")
                     if f["Name"] == LIBRARY), None)

    def clips(self, library_id: str) -> List[Dict]:
        query = urllib.parse.urlencode({"parentId": library_id, "includeItemTypes": "MusicVideo",
                                        "recursive": "true"})
        return self.call("GET", "/Items?" + query)["Items"]


def scanned(clips: List[Dict]) -> bool:
    """Every clip is in, with the artists of its nfo."""
    by_name = {c["Name"]: c for c in clips}
    return all(sorted(by_name.get(c["title"], {}).get("Artists") or []) == sorted(c["artists"])
               for c in CLIPS)


def ensure_library(jf: Jellyfin, changed: bool) -> str:
    library_id = jf.library_id()
    if library_id is None:
        print("kdev_musicvideos: adding library %s" % LIBRARY)
        query = urllib.parse.urlencode({"name": LIBRARY, "collectionType": "musicvideos",
                                        "paths": "/media/" + FOLDER, "refreshLibrary": "true"})
        # no internet lookups: the nfo files are the metadata, as for kdev's other libraries
        options = {"LibraryOptions": {"EnableRealtimeMonitor": False, "TypeOptions": [
            {"Type": "MusicVideo", "MetadataFetchers": [], "ImageFetchers": []}]}}
        jf.call("POST", "/Library/VirtualFolders?" + query, options)
        library_id = jf.library_id()
    elif changed or not scanned(jf.clips(library_id)):
        query = urllib.parse.urlencode({"Recursive": "true", "MetadataRefreshMode": "FullRefresh",
                                        "ReplaceAllMetadata": "true"})
        jf.call("POST", "/Items/%s/Refresh?%s" % (library_id, query))
    deadline = time.monotonic() + 300
    while not scanned(jf.clips(library_id)):
        if time.monotonic() > deadline:
            raise SystemExit("kdev_musicvideos: the scan did not bring the three clips in")
        time.sleep(2)
    return library_id


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--instance", required=True, help="kodi-dev worker, e.g. jellybear-1")
    args = parser.parse_args(argv)
    if args.instance.startswith("pool-"):
        raise SystemExit("%s belongs to the shared pools: use a jellybear worker" % args.instance)
    instance_dir = os.path.join(KDEV, "instances", args.instance)
    seed_path = os.path.join(instance_dir, "data", "seed.json")
    with open(seed_path, encoding="utf-8") as f:
        seed = json.load(f)
    with open(os.path.join(instance_dir, "ports.env"), encoding="utf-8") as f:
        ports = dict(line.strip().partition("=")[::2] for line in f if "=" in line)

    changed = write_media(os.path.join(instance_dir, "data", "media"))
    jf = Jellyfin("http://127.0.0.1:%s" % ports["JELLYFIN_PORT"], seed["admin"]["token"])
    library_id = ensure_library(jf, changed)

    if seed["libraries"].get(LIBRARY) != library_id:
        seed["libraries"][LIBRARY] = library_id
        tmp = seed_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(seed, f, indent=2)
        os.replace(tmp, seed_path)
    print("kdev_musicvideos: %s has %s %s" % (args.instance, LIBRARY, library_id))
    return 0


if __name__ == "__main__":
    sys.exit(main())
