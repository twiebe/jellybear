#!/usr/bin/env python3
"""Record Jellyfin browse answers as test fixtures.

    .venv/bin/python tools/record_browse.py --instance jellybear-2 [--keep]

As ``tester`` it creates the playlist "Kdev Mix" (Kdev Alpha, Kdev Show S01E01) when it is
missing, records the seven browse answers into tests/fixtures/jellyfin, and deletes "Kdev Mix"
again unless --keep is given. Scrubbing and placeholders are those of record_jellyfin.py.
"""
import argparse
import json
import os
import sys

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "plugin.video.jellybear", "resources", "lib"))

from jellybear.adapters.jellyfin.browse_api import BROWSE_FIELDS  # noqa: E402
from kdev_seed import KDEV, _ports  # noqa: E402
from record_jellyfin import CLIENT, fill, login, scrub  # noqa: E402

PLAYLIST = "Kdev Mix"
OUT = os.path.join(HERE, "..", "tests", "fixtures", "jellyfin")


class Server:
    def __init__(self, base, user, password):
        self.base = base.rstrip("/")
        token, self.user_id = login(self.base, user, password)
        self.headers = {"Authorization": CLIENT + ', Token="%s"' % token,
                        "Accept": "application/json"}

    def call(self, method, path, params=None, body=None):
        r = requests.request(method, self.base + path, params=params, json=body,
                             headers=self.headers, timeout=(5, 30))
        r.raise_for_status()
        return r.json() if r.content else None

    def get(self, path, params=None):
        return self.call("GET", path, params)

    def items(self, **params):
        params.update(userId=self.user_id)
        return self.get("/Items", params)["Items"]


def _named(items, name, what):
    try:
        return next(i["Id"] for i in items if i["Name"] == name)
    except StopIteration:
        raise SystemExit("%s %r not found: seed the Jellyfin of this instance first" % (what, name))


def ensure_playlist(srv, view_id, series_id):
    existing = srv.items(parentId=view_id, includeItemTypes="Playlist", recursive="true")
    for item in existing:
        if item["Name"] == PLAYLIST:
            return item["Id"]
    movies = srv.items(includeItemTypes="Movie", recursive="true", searchTerm="Kdev Alpha")
    episodes = srv.get("/Shows/%s/Episodes" % series_id, {"userId": srv.user_id})["Items"]
    episode = next((e for e in episodes if e.get("ParentIndexNumber") == 1
                    and e.get("IndexNumber") == 1), None)
    if episode is None:
        raise SystemExit("Kdev Show S01E01 not found")
    made = srv.call("POST", "/Playlists", body={
        "Name": PLAYLIST, "UserId": srv.user_id, "MediaType": "Video",
        "Ids": [_named(movies, "Kdev Alpha", "movie"), episode["Id"]]})
    return made["Id"]


def record(srv):
    ctx = {"user_id": srv.user_id}
    views = srv.get("/UserViews", {"userId": srv.user_id})
    ctx["movies_id"] = _named(views["Items"], "Movies", "view")
    ctx["shows_id"] = _named(views["Items"], "Shows", "view")
    ctx["playlists_id"] = _named(views["Items"], "Playlists", "view")
    shows = srv.items(parentId=ctx["shows_id"], recursive="false")
    ctx["series_id"] = _named(shows, "Kdev Show", "series")
    ctx["playlist_id"] = ensure_playlist(srv, ctx["playlists_id"], ctx["series_id"])

    def children(parent, limit):
        return {"parentId": parent, "recursive": "false", "userId": "{user_id}",
                "sortBy": "ParentIndexNumber,IndexNumber,SortName", "startIndex": "0",
                "limit": limit, "fields": BROWSE_FIELDS, "enableUserData": "true",
                "enableTotalRecordCount": "true"}

    captures = [
        ("browse_views", "/UserViews", {"userId": "{user_id}"}),
        ("browse_movies", "/Items", children("{movies_id}", "5")),
        ("browse_series", "/Items", children("{shows_id}", "5")),
        ("browse_seasons", "/Items", children("{series_id}", "5")),
        ("browse_episodes", "/Items", None),     # parent is the first season, set below
        ("browse_playlists", "/Items", {
            "parentId": "{playlists_id}", "includeItemTypes": "Playlist", "recursive": "true",
            "userId": "{user_id}", "fields": BROWSE_FIELDS, "enableUserData": "true"}),
        ("browse_playlist_items", "/Playlists/{playlist_id}/Items", {
            "userId": "{user_id}", "startIndex": "0", "limit": "200", "fields": BROWSE_FIELDS,
            "enableUserData": "true"}),
    ]
    os.makedirs(OUT, exist_ok=True)
    for name, path, params in captures:
        if name == "browse_episodes":
            params = children(ctx["season_id"], "5")
        params = fill(params, ctx)
        answer = srv.get(fill(path, ctx), params)
        if name == "browse_seasons":
            ctx["season_id"] = answer["Items"][0]["Id"]
        target = os.path.join(OUT, name + ".json")
        with open(target, "w", encoding="utf-8") as fh:
            json.dump(scrub(answer), fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        print("recorded", os.path.normpath(target))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instance", required=True)
    ap.add_argument("--user", default="tester")
    ap.add_argument("--password", default="tester")
    ap.add_argument("--keep", action="store_true", help="leave the playlist 'Kdev Mix' in place")
    args = ap.parse_args(argv)
    ports = _ports(os.path.join(KDEV, "instances", args.instance))
    srv = Server("http://127.0.0.1:%s" % ports["JELLYFIN_PORT"], args.user, args.password)
    try:
        record(srv)
    finally:
        if not args.keep:
            made = srv.items(includeItemTypes="Playlist", recursive="true", searchTerm=PLAYLIST)
            for item in made:
                if item["Name"] == PLAYLIST:
                    srv.call("DELETE", "/Items/%s" % item["Id"])
                    print("deleted playlist", PLAYLIST)
    return 0


if __name__ == "__main__":
    sys.exit(main())
