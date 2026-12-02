#!/usr/bin/env python3
"""Record a kodi-dev worker's Jellyfin music answers as test fixtures.

    .venv/bin/python tools/record_music.py --base http://127.0.0.1:8186 \
        --out tests/fixtures/jellyfin

Signs in as ``tester`` and lists the ``Music`` library the way ``JellyfinApi.items``
does (``api.SYNC_FIELDS``, ``isMissing=false``): its artists, albums and songs, plus the
PlaybackInfo answer of one song with ``device_profile.build(None)``. Read-only; tokens
are never written (the scrubbing helpers of ``record_jellyfin.py``).
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "plugin.video.jellybear", "resources", "lib"))

from record_jellyfin import CLIENT, login, scrub  # noqa: E402

from jellybear.adapters.jellyfin import device_profile  # noqa: E402
from jellybear.adapters.jellyfin.api import SYNC_FIELDS  # noqa: E402

LIBRARY = "Music"
LISTINGS = (("music_artists", "MusicArtist"), ("music_albums", "MusicAlbum"),
            ("music_songs", "Audio"))


def _listing(user_id: str, parent: str, kind: str) -> dict:
    return {"userId": user_id, "parentId": parent, "includeItemTypes": kind,
            "recursive": "true", "fields": SYNC_FIELDS, "enableUserData": "true",
            "enableTotalRecordCount": "true", "sortBy": "DateCreated,SortName",
            "sortOrder": "Descending", "startIndex": "0", "limit": "1000",
            "isMissing": "false"}


def _save(out: str, name: str, answer: object) -> None:
    target = os.path.join(out, name + ".json")
    with open(target, "w", encoding="utf-8") as fh:
        json.dump(scrub(answer), fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    print("recorded", target)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", required=True)
    ap.add_argument("--user", default="tester")
    ap.add_argument("--password", default="tester")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    base = args.base.rstrip("/")
    os.makedirs(args.out, exist_ok=True)
    token, user_id = login(base, args.user, args.password)
    session = requests.Session()
    session.headers.update({"Authorization": CLIENT + ', Token="%s"' % token,
                            "Accept": "application/json"})

    def get(path: str, params: dict) -> dict:
        answer = session.get(base + path, params=params, timeout=(5, 30))
        answer.raise_for_status()
        return answer.json()

    views = get("/UserViews", {"userId": user_id})["Items"]
    music = next(v["Id"] for v in views if v.get("Name") == LIBRARY)
    songs = []
    for name, kind in LISTINGS:
        answer = get("/Items", _listing(user_id, music, kind))
        _save(args.out, name, answer)
        if kind == "Audio":
            songs = answer["Items"]
    info = session.post(base + "/Items/%s/PlaybackInfo" % songs[0]["Id"],
                        params={"userId": user_id}, timeout=(5, 30), json={
                            "DeviceProfile": device_profile.build(None),
                            "EnableDirectPlay": True, "EnableDirectStream": True,
                            "EnableTranscoding": True, "AutoOpenLiveStream": False})
    info.raise_for_status()
    _save(args.out, "playback_info_audio", info.json())
    return 0


if __name__ == "__main__":
    sys.exit(main())
