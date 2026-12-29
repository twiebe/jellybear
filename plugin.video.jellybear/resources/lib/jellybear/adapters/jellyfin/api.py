"""Jellyfin REST calls (OpenAPI 12.x) behind the MediaServer port."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple

from jellybear.adapters.jellyfin import device_profile, dto, play_urls
from jellybear.adapters.jellyfin.artwork import ArtUrls
from jellybear.adapters.jellyfin.client import PLAYBACK_TIMEOUT, JellyfinClient
from jellybear.domain.errors import ConnectionLost, ServerRefused
from jellybear.domain.model import (ItemKind, Library, PlaySource, Segment, ServerItem,
                                    UserData)
from jellybear.domain import bookmarks
from jellybear.domain.deleting import Target
from jellybear.domain.playlists import Playlist

BOOKMARK_CHUNK = 100     # ids per /Items call of bookmarks
SYNC_FIELDS = ("Etag,Overview,Taglines,Genres,Studios,ProductionLocations,People,ProviderIds,"
               "DateCreated,PremiereDate,ProductionYear,OriginalTitle,SortName,OfficialRating,"
               "CommunityRating,RemoteTrailers,MediaStreams,MediaSources,ParentId,SeriesId,"
               "SeasonId,Chapters,Path")
ETAG_PAGE = 1000
# Virtual episodes (missing ones a metadata plugin or "show missing episodes" adds) cannot
# play, and they would make the count of a library and its listing disagree.
_PRESENT = {"isMissing": "false"}


def _iso(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _kinds(kinds: Sequence[ItemKind]) -> str:
    return ",".join(kind.value for kind in kinds)


def _login(answer: object) -> Tuple[str, str]:
    try:
        return answer["User"]["Id"], answer["AccessToken"]  # type: ignore[index]
    except (KeyError, TypeError):
        raise ConnectionLost("unexpected answer") from None


class JellyfinApi:
    def __init__(self, client: JellyfinClient, user_id: Optional[str],
                 connection_id: str = "", art: Optional[ArtUrls] = None) -> None:
        """``connection_id`` and ``art`` go into the items the sync reads; an api built
        without them reads no items."""
        self._client = client
        self._user_id = user_id
        self._connection_id = connection_id
        self._art = art

    def _items(self, raws: List[dict], library_id: str = "") -> List[ServerItem]:
        if not self._connection_id or self._art is None:
            raise ValueError("an api without connection and art reads no items")
        return [dto.to_server_item(raw, self._connection_id, library_id, self._art)
                for raw in raws]

    # login

    def public_users(self) -> List[str]:
        return [u.get("Name", "") for u in self._client.get("/Users/Public") or []]

    def authenticate(self, user: str, password: str) -> Tuple[str, str]:
        answer = self._client.post("/Users/AuthenticateByName",
                                   json={"Username": user, "Pw": password})
        return _login(answer)

    def quick_connect_enabled(self) -> bool:
        return bool(self._client.get("/QuickConnect/Enabled"))

    def quick_connect_start(self) -> Tuple[str, str]:
        answer = self._client.post("/QuickConnect/Initiate")
        try:
            return answer["Secret"], answer["Code"]
        except (KeyError, TypeError):
            raise ConnectionLost("unexpected answer") from None

    def quick_connect_state(self, secret: str) -> bool:
        answer = self._client.get("/QuickConnect/Connect", {"secret": secret})
        return bool((answer or {}).get("Authenticated"))

    def quick_connect_finish(self, secret: str) -> Tuple[str, str]:
        answer = self._client.post("/Users/AuthenticateWithQuickConnect",
                                   json={"Secret": secret})
        return _login(answer)

    def user_name(self) -> str:
        """Name of the signed-in user (Quick Connect does not say it)."""
        return (self._client.get("/Users/Me") or {}).get("Name") or ""

    def logout(self, timeout: Optional[Tuple[float, float]] = None) -> None:
        self._client.post("/Sessions/Logout", timeout=timeout)

    # libraries and items

    def libraries(self) -> List[Library]:
        answer = self._client.get("/UserViews", {"userId": self._user_id})
        return [Library(i["Id"], i.get("Name", ""), i.get("CollectionType") or "")
                for i in (answer or {}).get("Items", [])]

    def items(self, library_id: str, kinds: Sequence[ItemKind], start: int, limit: int,
              since: Optional[datetime] = None,
              ids: Optional[Sequence[str]] = None,
              parent_id: Optional[str] = None) -> Tuple[List[ServerItem], int]:
        params = {
            "userId": self._user_id,
            "parentId": parent_id or library_id,
            "includeItemTypes": _kinds(kinds),
            "recursive": "true",
            "fields": SYNC_FIELDS,
            "enableUserData": "true",
            "enableTotalRecordCount": "true",
            "sortBy": "DateCreated,SortName",
            "sortOrder": "Descending",
            "startIndex": start,
            "limit": limit,
        }
        params.update(_PRESENT)
        if since is not None:
            params["minDateLastSaved"] = _iso(since)
        if ids is not None:
            del params["parentId"]
            params["ids"] = ",".join(ids)
        answer = self._client.get("/Items", params) or {}
        return (self._items(answer.get("Items", []), library_id),
                answer.get("TotalRecordCount", 0))

    def page_ids(self, library_id: str, kinds: Sequence[ItemKind], start: int, limit: int,
                 since: Optional[datetime] = None) -> Tuple[List[str], int]:
        """The ids of one window of ``items`` (same order), without their fields."""
        params = {
            "userId": self._user_id,
            "parentId": library_id,
            "includeItemTypes": _kinds(kinds),
            "recursive": "true",
            "fields": "Etag",
            "enableImages": "false",
            "enableUserData": "false",
            "enableTotalRecordCount": "true",
            "sortBy": "DateCreated,SortName",
            "sortOrder": "Descending",
            "startIndex": start,
            "limit": limit,
            **_PRESENT,
        }
        if since is not None:
            params["minDateLastSaved"] = _iso(since)
        answer = self._client.get("/Items", params) or {}
        return ([i["Id"] for i in answer.get("Items", []) if i.get("Id")],
                answer.get("TotalRecordCount", 0))

    def play_states(self, library_id: str, kinds: Sequence[ItemKind], start: int,
                    limit: int) -> Tuple[Dict[str, UserData], int, int]:
        params = {
            "userId": self._user_id,
            "parentId": library_id,
            "includeItemTypes": _kinds(kinds),
            "recursive": "true",
            "enableImages": "false",
            "enableUserData": "true",
            "enableTotalRecordCount": "true",
            # oldest first: an item added during the run goes to the end, not between pages
            "sortBy": "DateCreated,SortName",
            "sortOrder": "Ascending",
            "startIndex": start,
            "limit": limit,
            **_PRESENT,
        }
        answer = self._client.get("/Items", params) or {}
        items = answer.get("Items") or []
        return dto.to_play_states(items), len(items), answer.get("TotalRecordCount", 0)

    def episodes(self, series_id: str) -> List[ServerItem]:
        answer = self._client.get("/Shows/%s/Episodes" % series_id, dict(
            _PRESENT, userId=self._user_id, fields=SYNC_FIELDS, enableUserData="true"))
        return self._items((answer or {}).get("Items", []))

    def seasons(self, series_id: str) -> List[ServerItem]:
        answer = self._client.get("/Shows/%s/Seasons" % series_id, dict(
            _PRESENT, userId=self._user_id, fields=SYNC_FIELDS))
        return self._items((answer or {}).get("Items", []))

    def count(self, library_id: str, kinds: Sequence[ItemKind]) -> int:
        answer = self._client.get("/Items", {
            "userId": self._user_id,
            "parentId": library_id,
            "includeItemTypes": _kinds(kinds),
            "recursive": "true",
            "enableImages": "false",
            "enableTotalRecordCount": "true",
            "limit": 0,
            **_PRESENT,
        })
        return (answer or {}).get("TotalRecordCount", 0)

    def id_etags(self, library_id: str, kinds: Sequence[ItemKind]) -> Dict[str, str]:
        etags: Dict[str, str] = {}
        start = 0
        while True:
            answer = self._client.get("/Items", {
                "userId": self._user_id,
                "parentId": library_id,
                "includeItemTypes": _kinds(kinds),
                "recursive": "true",
                "fields": "Etag",
                "enableImages": "false",
                "enableUserData": "false",
                "enableTotalRecordCount": "true",
                # Jellyfin ignores sortBy=Id; ascending creation puts new items last
                "sortBy": "DateCreated,SortName",
                "sortOrder": "Ascending",
                "startIndex": start,
                "limit": ETAG_PAGE,
                **_PRESENT,
            }) or {}
            page = answer.get("Items", [])
            for item in page:
                etags[item["Id"]] = item.get("Etag", "")
            start += len(page)
            if not page or start >= answer.get("TotalRecordCount", 0):
                return etags

    def server_date(self) -> Optional[datetime]:
        return self._client.server_date()

    # user data

    def user_data(self, item_id: str) -> UserData:
        return dto.to_user_data(self._client.get("/UserItems/%s/UserData" % item_id,
                                                 {"userId": self._user_id}) or {})

    def menu_state(self, item_id: str) -> Tuple[UserData, bool]:
        answer = self._client.get("/Items", {
            "userId": self._user_id, "ids": item_id, "fields": "CanDelete",
            "enableUserData": "true", "enableImages": "false",
            "enableTotalRecordCount": "false"}) or {}
        items = answer.get("Items") or []
        if not items:
            raise ServerRefused(404, "no such item")
        return dto.to_user_data(items[0].get("UserData") or {}), items[0].get("CanDelete") is True

    def set_user_data(self, item_id: str, position_ticks: int,
                      played: Optional[bool] = None) -> None:
        body: Dict[str, object] = {"PlaybackPositionTicks": position_ticks}
        if played is not None:
            body["Played"] = played
        self._client.post("/UserItems/%s/UserData" % item_id, json=body,
                          params={"userId": self._user_id})

    def unmark_played(self, item_id: str) -> None:
        self._client.delete("/UserPlayedItems/%s" % item_id, {"userId": self._user_id})

    # bookmarks (domain/bookmarks.py)

    def bookmark_prefs(self) -> Dict[str, Optional[str]]:
        """CustomPrefs of the user's DisplayPreferences ``jellybear-bookmarks`` (client
        ``jellybear``); the server mixes in keys of its own."""
        answer = self._client.get("/DisplayPreferences/%s" % bookmarks.PREFS_ID,
                                  {"userId": self._user_id, "client": bookmarks.PREFS_CLIENT},
                                  timeout=PLAYBACK_TIMEOUT) or {}
        return dict(answer.get("CustomPrefs") or {})

    def set_bookmark_prefs(self, prefs: Dict[str, str]) -> None:
        """Replaces all CustomPrefs of the document: the server deletes the old set and
        writes this one."""
        pid = bookmarks.PREFS_ID
        self._client.post("/DisplayPreferences/%s" % pid, json={
            "Id": pid, "Client": bookmarks.PREFS_CLIENT, "CustomPrefs": prefs,
            "SortBy": "SortName", "SortOrder": "Ascending", "RememberIndexing": False,
            "RememberSorting": False, "ScrollDirection": "Horizontal", "ShowBackdrop": True,
            "ShowSidebar": False},
            params={"userId": self._user_id, "client": bookmarks.PREFS_CLIENT},
            timeout=PLAYBACK_TIMEOUT)

    def bookmark_items(self, item_ids: Sequence[str]) -> List[bookmarks.BookmarkItem]:
        """Key and thumb sources of the items that still exist; an episode's key needs its
        series' provider ids; one whose series the server leaves out comes without a key
        (bookmarks.to_item)."""
        raws = self._items_by_id(item_ids, "ProviderIds,Chapters")
        series_ids = sorted({r["SeriesId"] for r in raws
                             if r.get("Type") == "Episode" and r.get("SeriesId")})
        series = {s["Id"]: s for s in self._items_by_id(series_ids, "ProviderIds")
                  if s.get("Id")}
        return [bookmarks.to_item(r, series.get(r.get("SeriesId") or ""))
                for r in raws if r.get("Id")]

    def _items_by_id(self, item_ids: Sequence[str], fields: str) -> List[dict]:
        found: List[dict] = []
        for start in range(0, len(item_ids), BOOKMARK_CHUNK):
            chunk = item_ids[start:start + BOOKMARK_CHUNK]
            answer = self._client.get("/Items", {"userId": self._user_id, "Ids": ",".join(chunk),
                                                 "Fields": fields},
                                      timeout=PLAYBACK_TIMEOUT) or {}
            found.extend(answer.get("Items") or [])
        return found

    def set_favorite(self, item_id: str, favorite: bool) -> None:
        route = "/UserFavoriteItems/%s" % item_id
        params = {"userId": self._user_id}
        if favorite:
            self._client.post(route, params=params)
        else:
            self._client.delete(route, params)

    def refresh(self, item_id: str) -> None:
        """Search for missing metadata and images; the server answers 403 to non-admins."""
        self._client.post("/Items/%s/Refresh" % item_id, params={
            "metadataRefreshMode": "FullRefresh", "imageRefreshMode": "FullRefresh",
            "replaceAllMetadata": "false", "replaceAllImages": "false"})

    def ancestor_ids(self, item_id: str) -> List[str]:
        answer = self._client.get("/Items/%s/Ancestors" % item_id, {"userId": self._user_id})
        return [a["Id"] for a in answer or [] if a.get("Id")]

    # playlists

    def playlists(self) -> List[Playlist]:
        answer = self._client.get("/Items", {
            "userId": self._user_id, "includeItemTypes": "Playlist", "recursive": "true",
            "fields": "MediaType", "sortBy": "SortName", "enableUserData": "false",
            "enableImages": "false"})
        return [Playlist(i["Id"], i.get("Name") or "", i.get("MediaType") or "")
                for i in (answer or {}).get("Items") or [] if i.get("Id")]

    def playlist_item_ids(self, playlist_id: str) -> List[str]:
        # 10.9 and newer: the ids without the items; only the owner or a share may read it
        answer = self._client.get("/Playlists/%s" % playlist_id)
        return [str(i) for i in (answer or {}).get("ItemIds") or []]

    def create_playlist(self, name: str, media_type: str) -> str:
        # IsPublic defaults to true on the server: the playlist would show for every user,
        # also those without access to its library. The web client makes them private.
        answer = self._client.post("/Playlists", json={
            "Name": name, "MediaType": media_type, "UserId": self._user_id, "IsPublic": False})
        try:
            return str(answer["Id"])  # type: ignore[index]
        except (KeyError, TypeError):
            raise ConnectionLost("unexpected answer") from None

    def add_to_playlist(self, playlist_id: str, item_ids: Sequence[str]) -> None:
        if item_ids:
            self._client.post("/Playlists/%s/Items" % playlist_id, params={
                "ids": ",".join(item_ids), "userId": self._user_id})

    def remove_from_playlist(self, playlist_id: str, item_ids: Sequence[str]) -> None:
        # an entry's id is its item's id; in parts, as the server refuses a request line over 8 KB
        for start in range(0, len(item_ids), 100):
            self._client.delete("/Playlists/%s/Items" % playlist_id, params={
                "entryIds": ",".join(item_ids[start:start + 100])})

    def child_ids(self, folder_id: str) -> List[str]:
        answer = self._client.get("/Items", {
            "parentId": folder_id, "userId": self._user_id, "recursive": "true",
            "isFolder": "false", "sortBy": "ParentIndexNumber,IndexNumber,SortName",
            "enableUserData": "false", "enableImages": "false"})
        return [i["Id"] for i in (answer or {}).get("Items") or [] if i.get("Id")]

    # deleting

    def delete_target(self, item_id: str) -> Target:
        raw = self._client.get("/Items/%s" % item_id, {
            "userId": self._user_id, "fields": "CanDelete,RecursiveItemCount",
            "enableImages": "false"}) or {}
        name = str(raw.get("Name") or "")
        if raw.get("Type") in ("Episode", "Season") and raw.get("SeriesName"):
            name = "%s – %s" % (raw["SeriesName"], name)
        count = int(raw.get("RecursiveItemCount") or 0) if raw.get("IsFolder") else 0
        return Target(name, raw.get("CanDelete") is True, count)

    def descendant_ids(self, item_id: str) -> List[str]:
        answer = self._client.get("/Items", {
            "parentId": item_id, "userId": self._user_id, "recursive": "true",
            "enableUserData": "false", "enableImages": "false"})
        return [i["Id"] for i in (answer or {}).get("Items") or [] if i.get("Id")]

    def delete_item(self, item_id: str) -> None:
        self._client.delete("/Items/%s" % item_id)

    # playback

    def segments(self, item_id: str) -> List[Segment]:
        answer = self._client.get("/MediaSegments/%s" % item_id,
                                  timeout=PLAYBACK_TIMEOUT) or {}
        return dto.to_segments(answer.get("Items", []))

    def playback_info(self, item_id: str, profile: dict, max_bitrate: Optional[int]) -> dict:
        params = {"userId": self._user_id}
        if max_bitrate:
            params["maxStreamingBitrate"] = max_bitrate
        return self._client.post("/Items/%s/PlaybackInfo" % item_id, params=params, json={
            "DeviceProfile": profile,
            "EnableDirectPlay": True,
            "EnableDirectStream": True,
            "EnableTranscoding": True,
            "AutoOpenLiveStream": False,
        }) or {}

    def play_source(self, item_id: str, max_bitrate: Optional[int] = None) -> PlaySource:
        info = self.playback_info(item_id, device_profile.build(max_bitrate), max_bitrate)
        return play_urls.play_source(info, item_id, self._client.base_url,
                                     self._client.verify_tls)

    def report_start(self, body: dict) -> None:
        self._client.post("/Sessions/Playing", json=body, timeout=PLAYBACK_TIMEOUT)

    def report_progress(self, body: dict) -> None:
        self._client.post("/Sessions/Playing/Progress", json=body, timeout=PLAYBACK_TIMEOUT)

    def report_stop(self, body: dict) -> None:
        self._client.post("/Sessions/Playing/Stopped", json=body, timeout=PLAYBACK_TIMEOUT)

    def capabilities(self) -> None:
        self._client.post("/Sessions/Capabilities/Full", json={
            "PlayableMediaTypes": ["Video", "Audio"],
            "SupportsMediaControl": False,
            "SupportedCommands": [],
        })
