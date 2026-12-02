"""The "Jellybear …" context menu of a title: favourite and metadata refresh."""
from __future__ import annotations

import sqlite3
from typing import Callable, Optional

from .. import log, strings
from ..adapters.kodi import ipc
from ..domain.errors import AuthRejected, ConnectionLost, ItemError, ServerRefused
from ..domain.model import ItemRef
from ..ports.media_server import MediaServer
from ..ports.ui import UiPort

_LOG = log.get("item_actions")


class ItemActions:
    def __init__(self, lookup: Callable[[str, int], Optional[ItemRef]],
                 api_for: Callable[[str], MediaServer], ui: UiPort, request=ipc.request,
                 label_of: Callable[[str], str] = str) -> None:
        self._lookup = lookup
        self._api_for = api_for
        self._ui = ui
        self._request = request
        self._label_of = label_of      # connection id -> "{server} ({user})"

    def menu(self, kodi_type: str, kodi_id: int) -> None:
        ref = None
        try:
            ref = self._lookup(kodi_type, kodi_id)
            if ref is None:
                self._ui.notify(strings.get(strings.NOT_OURS))
                return
            api = self._api_for(ref.connection_id)
            favorite = api.user_data(ref.item_id).favorite
            options = [strings.get(strings.FAVORITE_REMOVE if favorite
                                   else strings.FAVORITE_ADD),
                       strings.get(strings.REFRESH)]
            pick = self._ui.select(strings.get(strings.TITLE), options)
            if pick == 0:
                self._favorite(api, ref, not favorite)
            elif pick == 1:
                self._refresh(api, ref)
        except ConnectionLost:
            self._ui.ok(strings.get(strings.TITLE), strings.get(strings.SERVER_UNREACHABLE))
        except AuthRejected:
            name = self._label_of(ref.connection_id) if ref else ""
            self._ui.ok(strings.get(strings.TITLE), strings.text(strings.RELOGIN, name=name))
        except ItemError:       # the connection of the item is gone
            self._ui.notify(strings.get(strings.NOT_OURS))
        # a busy mapping, a local OSError (jellybear.db, secrets.json), a server refusal
        except (sqlite3.Error, OSError, ServerRefused) as exc:
            _LOG.warning("context menu failed: %s", exc)
            self._ui.notify(strings.get(strings.TRY_AGAIN))

    def _favorite(self, api: MediaServer, ref: ItemRef, favorite: bool) -> None:
        # favourites live on the server only (Settled 5)
        api.set_favorite(ref.item_id, favorite)
        self._ui.notify(strings.get(strings.FAVORITE_ADDED if favorite
                                    else strings.FAVORITE_REMOVED))

    def _refresh(self, api: MediaServer, ref: ItemRef) -> None:
        """Ask the server to search again, and the service to rewrite the Kodi rows now.
        Only an admin may do the first; a 403 still gets the second (R30)."""
        accepted = True
        try:
            api.refresh(ref.item_id)
        except ServerRefused as exc:
            if exc.status != 403:
                _LOG.warning("refresh of %s failed: %s", ref.item_id, exc)
                self._ui.ok(strings.get(strings.TITLE), strings.get(strings.SERVER_REFUSED))
                return
            _LOG.info("a non-admin: the server refused the refresh of %s", ref.item_id)
            accepted = False
        if not self._tell_service(ref):
            if not accepted:
                self._ui.ok(strings.get(strings.TITLE), strings.get(strings.SERVICE_DOWN))
                return
        self._ui.notify(strings.get(strings.REFRESH_STARTED if accepted
                                    else strings.REFRESH_LOCAL_ONLY))

    def _tell_service(self, ref: ItemRef) -> bool:
        try:
            answer = self._request({"op": "refresh_item", "connection_id": ref.connection_id,
                                    "item_id": ref.item_id})
        except ipc.IpcError as exc:
            _LOG.info("service not reached: %s", exc)
            return False
        if not answer.get("ok"):
            _LOG.warning("service refused refresh_item: %s", answer.get("error"))
            return False
        return True
