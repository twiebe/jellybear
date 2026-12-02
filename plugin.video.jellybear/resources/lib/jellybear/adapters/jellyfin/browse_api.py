"""Jellyfin reads for browse mode: folders, playlists and their items (OpenAPI 12.x).

The wire layer only. It returns raw item dicts; the browse adapter above maps them.
"""
from __future__ import annotations

from typing import List, Tuple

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
                 "RecursiveItemCount,SeriesName")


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

    def children(self, parent_id: str, start: int, limit: int) -> Tuple[List[dict], int]:
        answer = self._client.get("/Items", {
            "parentId": parent_id,
            "recursive": "false",
            "userId": self._user_id,
            "sortBy": "ParentIndexNumber,IndexNumber,SortName",
            "startIndex": start,
            "limit": limit,
            "fields": BROWSE_FIELDS,
            "enableUserData": "true",
            "enableTotalRecordCount": "true",
        }, timeout=TIMEOUT)
        items = _items(answer)
        return items, _total(answer, len(items))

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
        raws: List[dict] = []
        start = 0
        while True:
            answer = self._client.get("/Playlists/%s/Items" % playlist_id, {
                "userId": self._user_id,
                "startIndex": start,
                "limit": PAGE_SIZE,
                "fields": BROWSE_FIELDS,
                "enableUserData": "true",
            }, timeout=TIMEOUT)
            page = _items(answer)
            raws.extend(page)
            start += PAGE_SIZE
            # without a total (absent or null), only a short page ends the read
            total = _total(answer, 0)
            if not page or (start >= total if total else len(page) < PAGE_SIZE):
                return raws


class JellyfinBrowseSource:
    """``BrowseSource`` over the wire reads: raws become entries."""

    def __init__(self, api: JellyfinBrowse, connection_id: str, art: ArtUrls) -> None:
        self._api = api
        self._connection_id = connection_id
        self._art = art

    def _entries(self, raws: List[dict]) -> List[BrowseEntry]:
        out: List[BrowseEntry] = []
        for raw in raws:
            try:
                out.append(to_entry(raw, self._connection_id, self._art))
            except Exception as error:      # one odd item never costs the page
                name = raw.get("Name") or raw.get("Id") if isinstance(raw, dict) else raw
                LOG.warning("skipped browse item %s: %s", name, error)
        return out

    def views(self) -> List[Library]:
        return self._api.views()

    def children(self, parent_id: str, start: int, limit: int) -> Tuple[List[BrowseEntry], int]:
        raws, total = self._api.children(parent_id, start, limit)
        return self._entries(raws), total

    def playlists(self, view_id: str) -> List[BrowseEntry]:
        return self._entries(self._api.playlists(view_id))

    def playlist_items(self, playlist_id: str) -> List[BrowseEntry]:
        return self._entries(self._api.playlist_items(playlist_id))
