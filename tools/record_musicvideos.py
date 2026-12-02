#!/usr/bin/env python3
"""Record the page of kdev's "Music Videos" library as a test fixture.

    .venv/bin/python tools/record_musicvideos.py --instance jellybear-1

Run tools/kdev_musicvideos.py on the worker first. Signs in as ``tester`` and records
``/Items`` of the library (MusicVideo, recursive, SYNC_FIELDS) into
``tests/fixtures/jellyfin/musicvideos_page.json``, scrubbed like record_jellyfin.py's.
"""
import argparse
import json
import os
import sys

import requests

from record_jellyfin import CLIENT, _items, login, scrub

KDEV = "/workspaces/kodi-dev"
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "tests", "fixtures", "jellyfin", "musicvideos_page.json")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", required=True, help="kodi-dev worker, e.g. jellybear-1")
    ap.add_argument("--user", default="tester")
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args(argv)
    instance_dir = os.path.join(KDEV, "instances", args.instance)
    with open(os.path.join(instance_dir, "data", "seed.json"), encoding="utf-8") as f:
        seed = json.load(f)
    with open(os.path.join(instance_dir, "ports.env"), encoding="utf-8") as f:
        ports = dict(line.strip().partition("=")[::2] for line in f if "=" in line)
    library_id = seed["libraries"].get("Music Videos")
    if not library_id:
        raise SystemExit("no Music Videos library in seed.json: run tools/kdev_musicvideos.py")

    base = "http://127.0.0.1:%s" % ports["JELLYFIN_PORT"]
    token, user_id = login(base, args.user, seed["users"][args.user]["password"])
    params = _items(library_id, "MusicVideo", limit="50")
    params["userId"] = user_id
    r = requests.get(base + "/Items", params=params, timeout=(5, 30),
                     headers={"Authorization": CLIENT + ', Token="%s"' % token,
                              "Accept": "application/json"})
    r.raise_for_status()
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(scrub(r.json()), fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    print("recorded", os.path.normpath(args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
