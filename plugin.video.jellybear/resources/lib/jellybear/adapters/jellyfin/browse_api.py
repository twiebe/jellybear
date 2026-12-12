"""Jellyfin reads for browse mode: folders, playlists and their items (OpenAPI 12.x).

The wire layer only. It returns raw item dicts; the browse adapter above maps them.
"""
from __future__ import annotations

from typing import List

from jellybear import log
from jellybear.adapters.jellyfin.artwork import ArtUrls
from jellybear.adapters.jellyfin.browse_dto import to_entry
from jellybear.adapters.jellyfin.client import JellyfinClient
from jellybear.domain.browse import PAGE_SIZE, BrowseEntry
from jellybear.domain.model import Library

LOG = log.get("browse")

TIMEOUT = (5, 15)   # connect, read: inside the plugin's IPC wait, so a slow server is unreachable
BROWSE_FIELDS = ("Overview,Genres,Studios,ProviderIds,DateCreated,PremiereDate,ProductionYear,"
                 "OfficialRating,CommunityRating,MediaStreams,MediaSources,ChildCount,"
                 "RecursiveItemCount,SeriesName,Taglines,Tags,ProductionLocations,"
                 "OriginalTitle,RemoteTrailers,CanDelete")
# Cast and crew only for a folder of one page (a season, a small collection): measured in
# kdev, People tripled the read of a 1000-title folder with only 5 people a title, and real
# titles carry 20 to 50 (docs/browse-filter.md).
PEOPLE_FIELD = "People"
PICTURES = ("Photo", "PhotoAlbum")      # a video add-on lists none (home videos libraries hold them)


def _items(answer: object) -> List[dict]:
    return list((answer or {}).get("Items") or [])  # type: ignore[union-attr]


def _total(answer: object, default: int) -> int:
    return int((answer or {}).get("TotalRecordCount") or default)  # type: ignore[union-attr]


class JellyfinBrowse:
    def __init__(self, client: JellyfinClient, user_id: str) -> None:
        self._client = client
        self._user_id = user_id

    def views(self) -> List[Library]:
        answer = self._client.get("/UserViews", {"userId": self._user_id}, timeout=TIMEOUT)
        views = []
        for i in _items(answer):
            if not i.get("Id"):
                LOG.warning("skipped browse view without an Id: %s", i.get("Name"))
                continue
            views.append(Library(i["Id"], i.get("Name", ""), i.get("CollectionType") or ""))
        return views

    def children(self, parent_id: str) -> List[dict]:
        return self._all("/Items", {
            "parentId": parent_id,
            "recursive": "false",
            "excludeItemTypes": ",".join(PICTURES),
            "userId": self._user_id,
            "sortBy": "ParentIndexNumber,IndexNumber,SortName",
            "fields": BROWSE_FIELDS + "," + PEOPLE_FIELD,
            "enableUserData": "true",
            "enableTotalRecordCount": "true",
        }, people_once=True)

    def item(self, item_id: str) -> List[dict]:
        return _items(self._client.get("/Items", {
            "ids": item_id,
            "userId": self._user_id,
            "fields": BROWSE_FIELDS + "," + PEOPLE_FIELD,
            "enableUserData": "true",
        }, timeout=TIMEOUT))

    def name(self, item_id: str) -> str:
        answer = self._client.get("/Items/%s" % item_id, {"userId": self._user_id},
                                  timeout=TIMEOUT)
        return str((answer or {}).get("Name") or "")  # type: ignore[union-attr]

    def playlists(self, view_id: str) -> List[dict]:
        answer = self._client.get("/Items", {
            "parentId": view_id,
            "includeItemTypes": "Playlist",
            "recursive": "true",
            "userId": self._user_id,
            "fields": BROWSE_FIELDS,
            "enableUserData": "true",
        }, timeout=TIMEOUT)
        return _items(answer)

    def playlist_items(self, playlist_id: str) -> List[dict]:
        return self._all("/Playlists/%s/Items" % playlist_id, {
            "userId": self._user_id,
            "fields": BROWSE_FIELDS,
            "enableUserData": "true",
        })

    def first_media_type(self, playlist_id: str) -> str:
        answer = self._client.get("/Playlists/%s/Items" % playlist_id, {
            "userId": self._user_id, "startIndex": 0, "limit": 1, "enableUserData": "false",
            "enableImages": "false"}, timeout=TIMEOUT)
        page = _items(answer)
        return str(page[0].get("MediaType") or "") if page and isinstance(page[0], dict) else ""

    def _all(self, path: str, params: dict, people_once: bool = False) -> List[dict]:
        """Every item of a listing, read in pages of PAGE_SIZE, in server order. With
        people_once, People is asked for on the first page only, and kept only when that page
        is the whole listing: all titles of a folder carry cast or none does."""
        raws: List[dict] = []
        start = 0
        while True:
            answer = self._client.get(path, dict(params, startIndex=start, limit=PAGE_SIZE),
                                      timeout=TIMEOUT)
            page = _items(answer)
            raws.extend(page)
            start += PAGE_SIZE
            # without a total (absent or null), only a short page ends the read
            total = _total(answer, 0)
            if not page or (start >= total if total else len(page) < PAGE_SIZE):
                return raws
            if people_once:
                people_once = False
                for raw in raws:
                    raw.pop(PEOPLE_FIELD, None)
                params = dict(params, fields=params["fields"].replace(
                    "," + PEOPLE_FIELD, ""))


class JellyfinBrowseSource:
    """``BrowseSource`` over the wire reads: raws become entries."""

    def __init__(self, api: JellyfinBrowse, connection_id: str, art: ArtUrls) -> None:
        self._api = api
        self._connection_id = connection_id
        self._art = art

    def _entries(self, raws: List[dict]) -> List[BrowseEntry]:
        out: List[BrowseEntry] = []
        for raw in raws:
            if isinstance(raw, dict) and raw.get("Type") in PICTURES:
                continue
            try:
                out.append(to_entry(raw, self._connection_id, self._art))
            except Exception as error:      # one odd item never costs the page
                name = raw.get("Name") or raw.get("Id") if isinstance(raw, dict) else raw
                LOG.warning("skipped browse item %s: %s", name, error)
        return out

    def views(self) -> List[Library]:
        return self._api.views()

    def children(self, parent_id: str) -> List[BrowseEntry]:
        return self._entries(self._api.children(parent_id))

    def playlists(self, view_id: str) -> List[BrowseEntry]:
        return self._entries(self._api.playlists(view_id))

    def name(self, item_id: str) -> str:
        return self._api.name(item_id)

    def playlist_items(self, playlist_id: str) -> List[BrowseEntry]:
        return self._entries(self._api.playlist_items(playlist_id))

    def item(self, item_id: str) -> List[BrowseEntry]:
        return self._entries(self._api.item(item_id))

    def first_media_type(self, playlist_id: str) -> str:
        return self._api.first_media_type(playlist_id)
