#!/usr/bin/env python3
"""Record Jellyfin API answers as test fixtures.

    tools/record_jellyfin.py --base http://127.0.0.1:8186 --user tester \
        --password tester --out tests/fixtures/jellyfin

Each capture is one named entry in CAPTURES. Later tasks add entries.
Run against kodi-dev's Jellyfin. Tokens are never written to fixtures.
"""
import argparse
import json
import os
import sys
from collections import namedtuple

import requests

Capture = namedtuple("Capture", "name path params needs_auth method body save",
                     defaults=("GET", None, None))

SYNC_FIELDS = ("Etag,Overview,Taglines,Genres,Studios,ProductionLocations,People,ProviderIds,"
               "DateCreated,PremiereDate,ProductionYear,OriginalTitle,SortName,OfficialRating,"
               "CommunityRating,RemoteTrailers,MediaStreams,MediaSources,ParentId,SeriesId,"
               "SeasonId,Chapters,Path")


def _view(name):
    return lambda r: next(i["Id"] for i in r["Items"] if i["Name"] == name)


def _first(r):
    return r["Items"][0]["Id"]


def _series_with_episodes(r):
    return next((i["Id"] for i in r["Items"] if i.get("RecursiveItemCount")), _first(r))


def _first_episode(r):
    return r["Items"][0]["Id"]


def _items(parent, kinds, **extra):
    params = {"userId": "{user_id}", "parentId": parent, "includeItemTypes": kinds,
              "recursive": "true", "fields": SYNC_FIELDS, "enableUserData": "true",
              "enableTotalRecordCount": "true", "sortBy": "DateCreated,SortName",
              "sortOrder": "Descending", "startIndex": "0", "limit": "5"}
    params.update(extra)
    return params


# Placeholders in path, params and body ({user_id}, {movies_id} ...) are filled from
# earlier answers via `save`. Other mutating calls (set user data, playstate reports) are
# never recorded; the favorite pair undoes itself.
CAPTURES = [
    Capture("system_info_public", "/System/Info/Public", None, False),
    Capture("users_public", "/Users/Public", None, False),
    Capture("auth_by_name", "/Users/AuthenticateByName", None, False, "POST",
            {"Username": "{user}", "Pw": "{password}"}),
    Capture("quickconnect_enabled", "/QuickConnect/Enabled", None, False),
    Capture("quickconnect_initiate", "/QuickConnect/Initiate", None, False, "POST", None,
            {"qc_secret": lambda r: r["Secret"]}),
    Capture("quickconnect_state", "/QuickConnect/Connect", {"secret": "{qc_secret}"}, False),
    Capture("views", "/UserViews", {"userId": "{user_id}"}, True, "GET", None,
            {"movies_id": _view("Movies"), "shows_id": _view("Shows")}),
    Capture("movies_page", "/Items", _items("{movies_id}", "Movie"), True, "GET", None,
            {"movie_id": _first}),
    Capture("movies_ids_etags", "/Items",
            {"userId": "{user_id}", "parentId": "{movies_id}", "includeItemTypes": "Movie",
             "recursive": "true", "fields": "Etag", "enableImages": "false",
             "enableUserData": "false", "startIndex": "0", "limit": "1000"}, True),
    Capture("shows_page", "/Items", _items("{shows_id}", "Series", limit="5"), True, "GET",
            None, {"series_id": _series_with_episodes}),
    Capture("show_episodes", "/Shows/{series_id}/Episodes",
            {"userId": "{user_id}", "fields": SYNC_FIELDS, "enableUserData": "true"}, True,
            "GET", None, {"episode_id": _first_episode}),
    Capture("show_seasons", "/Shows/{series_id}/Seasons",
            {"userId": "{user_id}", "fields": SYNC_FIELDS}, True),
    Capture("user_data", "/UserItems/{movie_id}/UserData", {"userId": "{user_id}"}, True),
    Capture("items_ancestors", "/Items/{movie_id}/Ancestors", {"userId": "{user_id}"}, True),
    Capture("items_ancestors_episode", "/Items/{episode_id}/Ancestors",
            {"userId": "{user_id}"}, True),
    # favorite and back: the pair leaves the server as it was
    Capture("user_favorite", "/UserFavoriteItems/{movie_id}", {"userId": "{user_id}"}, True,
            "POST"),
    Capture("user_unfavorite", "/UserFavoriteItems/{movie_id}", {"userId": "{user_id}"}, True,
            "DELETE"),
    Capture("media_segments", "/MediaSegments/{movie_id}", None, True),
    Capture("playback_info", "/Items/{movie_id}/PlaybackInfo", {"userId": "{user_id}"}, True,
            "POST", {"DeviceProfile": {"Name": "Jellybear", "DirectPlayProfiles": [
                {"Type": "Video"}]}, "EnableDirectPlay": True, "EnableDirectStream": True,
                "EnableTranscoding": True, "AutoOpenLiveStream": False}),
]

CLIENT = 'MediaBrowser Client="Jellybear", Device="recorder", DeviceId="jellybear-recorder", Version="0"'
PLACEHOLDER = "ACCESS_TOKEN_PLACEHOLDER"


def scrub(value):
    """Replace every AccessToken in a decoded answer with a placeholder."""
    if isinstance(value, dict):
        return {k: (PLACEHOLDER if k == "AccessToken" else scrub(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


def fill(value, ctx):
    """Substitute {name} placeholders in strings, dicts and lists."""
    if isinstance(value, str):
        return value.format(**ctx)
    if isinstance(value, dict):
        return {k: fill(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(v, ctx) for v in value]
    return value


def login(base, user, password):
    r = requests.post(base + "/Users/AuthenticateByName", json={"Username": user, "Pw": password},
                      headers={"Authorization": CLIENT}, timeout=(5, 30))
    r.raise_for_status()
    answer = r.json()
    return answer["AccessToken"], answer["User"]["Id"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", required=True)
    ap.add_argument("--user", default="tester")
    ap.add_argument("--password", default="tester")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    base = args.base.rstrip("/")
    os.makedirs(args.out, exist_ok=True)
    ctx = {"user": args.user, "password": args.password}
    token = None
    for cap in CAPTURES:
        headers = {"Authorization": CLIENT, "Accept": "application/json"}
        if cap.needs_auth:
            if token is None:
                token, ctx["user_id"] = login(base, args.user, args.password)
            headers["Authorization"] = CLIENT + ', Token="%s"' % token
        r = requests.request(cap.method, base + fill(cap.path, ctx),
                             params=fill(cap.params, ctx), json=fill(cap.body, ctx),
                             headers=headers, timeout=(5, 30))
        r.raise_for_status()
        answer = r.json()
        for key, pick in (cap.save or {}).items():
            ctx[key] = pick(answer)
        target = os.path.join(args.out, cap.name + ".json")
        with open(target, "w", encoding="utf-8") as fh:
            json.dump(scrub(answer), fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        print("recorded", target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
