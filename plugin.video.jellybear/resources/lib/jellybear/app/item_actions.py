"""The "Jellybear …" context menu of a title, of Kodi's library or of a Browse folder: play
state (Browse only, Kodi's own entries work in the library), its playlists,
favourite, deleting it on the server and metadata refresh (library only)."""
from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, List, Optional, Sequence, Tuple

from .. import log, strings
from ..adapters.kodi import ipc
from ..domain.errors import AuthRejected, ConnectionLost, ItemError, ServerRefused
from ..domain import deleting, playlists
from ..domain.model import ItemRef
from ..ports.media_server import MediaServer
from ..ports.ui import UiPort
from .userdata_service import send_play_state

_LOG = log.get("item_actions")
PLAYLIST_READERS = 6    # at once: Jellyfin cannot be asked which playlists hold a title


def _choices(api: MediaServer, lists: Sequence[playlists.Playlist],
             ids: Sequence[str]) -> List[playlists.Choice]:
    """What each playlist holds of ``ids``, in the order of ``lists``. One the server refuses
    is left out: another user's open playlist, not ours to change."""
    def read(playlist: playlists.Playlist) -> Optional[playlists.Choice]:
        try:
            return playlists.choice(playlist, api.playlist_item_ids(playlist.id), ids)
        except ServerRefused as exc:
            _LOG.info("playlist %s not offered: %s", playlist.id, exc)
            return None
    if not lists:
        return []
    pool = ThreadPoolExecutor(max_workers=min(PLAYLIST_READERS, len(lists)))
    try:
        return [c for c in pool.map(read, lists) if c is not None]
    finally:        # with the server lost, the rest is not asked for any more
        pool.shutdown(wait=False, cancel_futures=True)


class ItemActions:
    def __init__(self, lookup: Callable[[str, int], Optional[ItemRef]],
                 api_for: Callable[[str], MediaServer], ui: UiPort, request=ipc.request,
                 label_of: Callable[[str], str] = str,
                 offer_delete: Callable[[], bool] = lambda: True) -> None:
        self._lookup = lookup
        self._offer_delete = offer_delete
        self._api_for = api_for
        self._ui = ui
        self._request = request
        self._label_of = label_of      # connection id -> "{server} ({user})"

    def menu(self, kodi_type: str, kodi_id: int) -> None:
        """The menu of a library title (``kodi_type`` as Kodi's DBTYPE)."""
        self._guarded(lambda: self._lookup(kodi_type, kodi_id),
                      lambda api, ref: self._menu(api, ref, kodi_type, in_library=True))

    def browse_menu(self, ref: ItemRef, kodi_type: str) -> None:
        """The menu of a line in a Browse folder: it carries its server id."""
        self._guarded(lambda: ref,
                      lambda api, ref: self._menu(api, ref, kodi_type, in_library=False))

    def _guarded(self, find: Callable[[], Optional[ItemRef]],
                 act: Callable[[MediaServer, ItemRef], None]) -> None:
        ref = None
        try:
            ref = find()
            if ref is None:
                self._ui.notify(strings.get(strings.NOT_OURS))
                return
            act(self._api_for(ref.connection_id), ref)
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

    def _menu(self, api: MediaServer, ref: ItemRef, kodi_type: str, in_library: bool) -> None:
        state, can_delete = api.menu_state(ref.item_id)
        entries: List[Tuple[int, Callable[[], None]]] = []
        media = playlists.media_of(kodi_type)
        if media == playlists.VIDEO and not in_library:
            entries.append((strings.MARK_UNWATCHED if state.played else strings.MARK_WATCHED,
                            lambda: self._play_state(api, ref, not state.played)))
            if state.position_seconds > 0:
                entries.append((strings.RESET_RESUME, lambda: self._play_state(api, ref, None)))
        if media:
            entries.append((strings.PLAYLIST_ENTRY,
                            lambda: self._playlists(api, ref, kodi_type, in_library)))
        entries.append((strings.FAVORITE_REMOVE if state.favorite else strings.FAVORITE_ADD,
                        lambda: self._favorite(api, ref, not state.favorite)))
        # only what the server lets this user delete: no entry that ends in a refusal
        if can_delete and deleting.offered(kodi_type) and self._offer_delete():
            entries.append((strings.DELETE_ENTRY, lambda: self._delete(api, ref, kodi_type)))
        if in_library:      # it rewrites the Kodi rows; Browse lists what the server has
            entries.append((strings.REFRESH, lambda: self._refresh(api, ref)))
        pick = self._ui.select(strings.get(strings.TITLE), [strings.get(i) for i, _ in entries])
        if 0 <= pick < len(entries):
            entries[pick][1]()

    def _playlists(self, api: MediaServer, ref: ItemRef, kodi_type: str,
                   in_library: bool) -> None:
        """The playlists of the title's media type, those that hold it ticked: a new tick adds
        it, one taken away removes it. An album goes in and out as its songs, in server order,
        each once, and counts as held when all of them are."""
        media = playlists.media_of(kodi_type)
        if media is None:
            return
        ids = (api.child_ids(ref.item_id) if kodi_type in playlists.FOLDERS
               else [ref.item_id])
        if not ids:
            self._ui.notify(strings.get(strings.PLAYLIST_NOTHING))
            return
        choices = _choices(api, playlists.fitting(api.playlists(), media), ids)
        options = [strings.get(strings.PLAYLIST_NEW)] + [
            strings.text(strings.PLAYLIST_PART, name=c.playlist.name) if c.holds_part
            else c.playlist.name for c in choices]
        picks = self._ui.multiselect(
            strings.get(strings.PLAYLIST_HEADING), options,
            preselect=[i for i, c in enumerate(choices, 1) if c.holds_all])
        if picks is None:
            return
        name = self._ui.input(strings.get(strings.PLAYLIST_NAME)).strip() if 0 in picks else ""
        added: List[str] = []
        removed: List[str] = []
        failed: List[str] = []
        try:
            if name:
                api.add_to_playlist(api.create_playlist(name, media), ids)
                added.append(name)
            for i, c in enumerate(choices, 1):
                if (i in picks) == c.holds_all:
                    continue
                try:
                    if c.holds_all:
                        api.remove_from_playlist(c.playlist.id, c.held)
                        removed.append(c.playlist.name)
                    else:
                        api.add_to_playlist(c.playlist.id, c.missing)
                        added.append(c.playlist.name)
                except ServerRefused as exc:
                    _LOG.warning("changing playlist %s failed: %s", c.playlist.id, exc)
                    failed.append(c.playlist.name)
        finally:        # also when the server is lost halfway
            if added or removed:
                self._drop_listings(ref.connection_id)
        if removed and not in_library:      # the open folder may be that playlist
            self._ui.refresh()
        if failed:
            self._ui.ok(strings.get(strings.TITLE),
                        strings.text(strings.PLAYLIST_FAILED, names=", ".join(failed)))
        elif len(added) + len(removed) > 1:
            self._ui.notify(strings.text(strings.PLAYLIST_CHANGED_MANY,
                                         count=len(added) + len(removed)))
        elif added:
            self._ui.notify(strings.text(strings.PLAYLIST_ADDED_ONE, name=added[0]))
        elif removed:
            self._ui.notify(strings.text(strings.PLAYLIST_REMOVED_ONE, name=removed[0]))

    def _delete(self, api: MediaServer, ref: ItemRef, kodi_type: str) -> None:
        """Ask, with No as the default, then delete on the server. Kodi's library and the
        Browse listings let go of it at once, before the server's own announcement."""
        if not deleting.offered(kodi_type):
            return
        target = api.delete_target(ref.item_id)
        if not target.can_delete:
            self._ui.notify(strings.get(strings.SERVER_REFUSED))
            return
        name = "\u201c%s\u201d" % target.title
        if kodi_type in deleting.FOLDERS:
            question = strings.text(strings.DELETE_SONGS if kodi_type in deleting.SONG_FOLDERS
                                    else strings.DELETE_EPISODES,
                                    name=name, count=target.count)
        else:
            question = strings.text(strings.DELETE_ONE, name=name)
        if not self._ui.yesno(strings.get(strings.DELETE_HEADING), question, default_yes=False):
            return
        below = api.descendant_ids(ref.item_id) if kodi_type in deleting.FOLDERS else []
        try:
            api.delete_item(ref.item_id)
        except ServerRefused as exc:    # e.g. no right to remove the files there (500)
            _LOG.warning("delete of %s refused: %s", ref.item_id, exc)
            self._ui.ok(strings.get(strings.DELETE_HEADING), strings.get(strings.DELETE_FAILED))
            return
        _LOG.info("deleted %s %s on the server with %d below", kodi_type, ref.item_id,
                  len(below))
        try:
            self._request({"op": "item_deleted", "connection_id": ref.connection_id,
                           "item_ids": [ref.item_id] + below})
        except ipc.IpcError as exc:     # the server's announcement removes it later
            _LOG.info("service not reached: %s", exc)
        self._ui.gone()
        self._ui.notify(strings.text(strings.DELETED, name=target.title))

    def _play_state(self, api: MediaServer, ref: ItemRef, played: Optional[bool]) -> None:
        """Watched or unwatched, both without a resume point as in Kodi; None resets only the
        resume point. Kodi's own entries write only Kodi's database and announce nothing for
        a title without a library row, so the server never learns of them."""
        try:
            sent = send_play_state(api, ref.item_id, played,
                                   lambda: api.user_data(ref.item_id).played)
        except ServerRefused as exc:
            if exc.status >= 500:
                raise
            _LOG.warning("play state of %s refused: %s", ref.item_id, exc)
            sent = False
        if not sent:
            self._ui.ok(strings.get(strings.TITLE), strings.get(strings.SERVER_REFUSED))
            return
        self._drop_listings(ref.connection_id)
        self._ui.refresh()

    def _drop_listings(self, connection_id: str) -> None:
        """The service's Browse cache still holds the playlists or play states as they were."""
        try:
            self._request({"op": "browse_drop", "connection_id": connection_id})
        except ipc.IpcError as exc:
            _LOG.info("service not reached: %s", exc)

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
