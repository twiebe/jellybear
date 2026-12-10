#!/usr/bin/env python3
"""Research prototype: one item's Kodi user bookmarks to Jellyfin and back, on a kodi-dev
worker (docs/research/bookmarks.md).

    tools/bookmarks_proto.py --instance bm-0 --item ID show|backup|wipe|restore
        [--thumbs keep|none|url:URL]

backup: Kodi's bookmarks of the item (all its streams) are merged into the user's
DisplayPreferences ``jellybear-bookmarks`` (client ``jellybear``). wipe: removes them from
Kodi. restore: writes the server's list into Kodi under the direct-play stream key, with
the thumb Kodi 21 made if it is still on disk (``keep``), none, or a fixed URL.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "plugin.video.jellybear", "resources", "lib"))
sys.path.insert(1, os.path.join(HERE, "..", "tests", "stubs"))  # xbmc stubs for the log

from jellybear.adapters.jellyfin.api import JellyfinApi  # noqa: E402
from jellybear.adapters.jellyfin.client import JellyfinClient  # noqa: E402
from jellybear.adapters.kodi_db import bookmarks as KB  # noqa: E402
from jellybear.domain import bookmarks as B  # noqa: E402

KDEV = "/workspaces/kodi-dev"
PLAY = "plugin://plugin.video.jellybear/play/%s/%s/%s"


def _host_url(instance: str) -> str:
    port = subprocess.run(["docker", "port", "kodi-dev-%s-jellyfin-1" % instance, "8096"],
                          capture_output=True, text=True, check=True).stdout.split(":")[-1]
    return "http://127.0.0.1:%s" % port.strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance", required=True)
    ap.add_argument("--item", required=True)
    ap.add_argument("--kind", default="movie")
    ap.add_argument("--thumbs", default="keep")
    ap.add_argument("step", choices=("show", "backup", "wipe", "restore"))
    args = ap.parse_args()

    userdata = os.path.join(KDEV, "instances", args.instance, "data", "kodi", "userdata")
    addon = os.path.join(userdata, "addon_data", "plugin.video.jellybear")
    jb = sqlite3.connect(os.path.join(addon, "jellybear.db"))
    cid, server_url, user_id, device_id = jb.execute(
        "SELECT id, server_url, user_id, device_id FROM connection").fetchone()
    runtime = (jb.execute("SELECT runtime FROM item_map WHERE connection_id = ? AND item_id = ?",
                          (cid, args.item)).fetchone() or (0,))[0] or 0
    token = json.load(open(os.path.join(addon, "secrets.json")))[cid]["token"]
    api = JellyfinApi(JellyfinClient(_host_url(args.instance), True, device_id, "proto",
                                     token), user_id)
    db = [f for f in os.listdir(os.path.join(userdata, "Database"))
          if f.startswith("MyVideos") and f.endswith(".db")]
    kodi = sqlite3.connect(os.path.join(userdata, "Database", sorted(db)[-1]), timeout=10)

    local = KB.read(kodi, server_url).get(args.item, [])
    server_all = B.from_prefs(api.custom_prefs(B.PREFS_ID, B.PREFS_CLIENT))
    print("kodi:  ", [(int(m.seconds), m.file.rsplit("/", 1)[-1], m.thumb) for m in local])
    print("server:", sorted(server_all.get(args.item, ())))

    if args.step == "backup":
        mine = frozenset(int(m.seconds) for m in local)
        server_all[args.item] = B.merge(frozenset(), mine, server_all.get(args.item, frozenset()))
        api.set_custom_prefs(B.PREFS_ID, B.PREFS_CLIENT, B.to_prefs(server_all))
        print("backed up:", B.to_prefs(server_all))
    elif args.step == "wipe":
        print("wiped:", KB.wipe(kodi, server_url, args.item))
    elif args.step == "restore":
        thumbs = os.path.join(userdata, "Thumbnails", "Video", "Bookmarks")
        crc = B.kodi_crc(PLAY % (cid, args.kind, args.item))
        marks = []
        for s in sorted(server_all.get(args.item, ())):
            thumb = ""
            if args.thumbs == "keep" and os.path.exists(os.path.join(thumbs, "%s_%d.jpg" % (crc, s))):
                thumb = "special://masterprofile/Thumbnails/Video/Bookmarks/%s_%d.jpg" % (crc, s)
            elif args.thumbs.startswith("url:"):
                thumb = args.thumbs[4:]
            marks.append(KB.Mark(s, runtime, thumb, ""))
        path, name = KB.stream_key(server_url, args.item)
        KB.replace(kodi, path, name, marks)
        print("restored:", [(int(m.seconds), m.thumb) for m in marks])
    return 0


if __name__ == "__main__":
    sys.exit(main())
