"""What the user changes in Kodi's library goes to the server: Reset resume position and
Mark as (un)watched.

The service loop's worker (R12) calls ``on_kodi_update`` with each queued
``VideoLibrary.OnUpdate`` payload and ``tick`` about every second. Kodi announces a reset of
a season or a show per episode before it commits its transaction, so the announcements are
collected until Kodi was quiet for QUIET_SECONDS (at most MAX_WAIT_SECONDS) and Kodi is asked
for the play state only then.

A change the server does not get because it is unreachable (or the token was rejected, or
it answered 5xx) waits in jellybear.db's queue and goes out with ``flush_queued``: before
the next sync of the connection and on the service loop's own timer. The local state is the
change already, and the sync leaves a queued item's play state alone, so a catch-up does
not bring back the old resume point meanwhile.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Callable, Dict, Mapping, Optional, Tuple

from .. import log
from ..domain.errors import AuthRejected, ConnectionLost, ServerRefused
from ..domain.model import ItemRef, QueuedUserData, UserData
from ..ports.clock import Clock
from ..ports.kodi_signal import KodiSignal
from ..ports.mapping_store import MappingStore
from ..ports.media_server import MediaServer

_LOG = log.get("userdata")
QUIET_SECONDS = 1.0
MAX_WAIT_SECONDS = 10.0
_DETAILS = {"movie": "VideoLibrary.GetMovieDetails",
            "musicvideo": "VideoLibrary.GetMusicVideoDetails",
            "episode": "VideoLibrary.GetEpisodeDetails"}
# 403: a user without EnableUserPreferenceAccess; 404: no user data route
_REFUSED = (403, 404)

Rpc = Callable[..., dict]


class UserDataService:
    def __init__(self, mapping: MappingStore, servers: Callable[[str], MediaServer],
                 signal: KodiSignal, rpc: Rpc, *, clock: Clock,
                 played_lately: Callable[[ItemRef], bool]) -> None:
        self._mapping = mapping
        self._servers = servers
        self._signal = signal
        self._rpc = rpc
        self._clock = clock
        self._played_lately = played_lately   # PlaybackState.played_lately
        self._pending: Dict[Tuple[str, int], None] = {}   # in announcement order
        self._first = 0.0
        self._last = 0.0

    def on_kodi_update(self, data: object) -> None:
        try:
            self._on_update(data)
        except Exception:
            _LOG.exception("library update failed")

    def tick(self) -> None:
        if not self._pending:
            return
        now = self._clock.monotonic()
        if now - self._last < QUIET_SECONDS and now - self._first < MAX_WAIT_SECONDS:
            return
        batch, self._pending = list(self._pending), {}
        for kodi_type, kodi_id in batch:
            try:
                self._send(kodi_type, kodi_id)
            except Exception:
                _LOG.exception("play state of %s %s failed", kodi_type, kodi_id)

    def _on_update(self, data: object) -> None:
        if not isinstance(data, dict) or data.get("transaction"):
            return                      # a scan's update is not the user's
        item = data.get("item", data)
        if not isinstance(item, dict):
            return
        kodi_type, kodi_id = item.get("type"), item.get("id")
        if kodi_type not in _DETAILS or not isinstance(kodi_id, int):
            return
        if self._signal.is_echo(kodi_type, kodi_id):
            return
        now = self._clock.monotonic()
        if not self._pending:
            self._first = now
        self._last = now
        self._pending[(kodi_type, kodi_id)] = None

    def _send(self, kodi_type: str, kodi_id: int) -> None:
        refs = self._mapping.refs_for_kodi(kodi_type, kodi_id)
        if not refs:
            return                      # another source's item
        # the row's file decides (I4): Kodi may have given a mapped id to another row; a
        # mapping row whose item the row does not play is drift (the signal tells the loop)
        ref = self._signal.owner(kodi_type, kodi_id, refs)
        if ref is None:
            _LOG.info("%s %s plays none of our items any more: not sent", kodi_type, kodi_id)
            return
        if self._played_lately(ref):
            _LOG.debug("%s played just now, left to the playback report", ref.item_id)
            return
        known = self._mapping.user_data_of(ref)
        if known is None:
            return
        details = (self._rpc(_DETAILS[kodi_type], **{
            kodi_type + "id": kodi_id, "properties": ["resume", "playcount"]}) or {}
        ).get(kodi_type + "details")
        if not details:
            return
        position = float((details.get("resume") or {}).get("position") or 0.0)
        play_count = int(details.get("playcount") or 0)
        played: Optional[bool] = None
        if bool(play_count) != known.played:
            played = bool(play_count)
        elif position != 0 or known.position_seconds == 0:
            return                      # Kodi still has a resume point, or nothing changed
        self._apply(ref, known, played, play_count)

    def _apply(self, ref: ItemRef, known: UserData, played: Optional[bool],
               play_count: int) -> None:
        try:
            if not self._deliver(ref, known, played):
                return
        except Exception as error:
            if not _unreachable(error):
                _LOG.error("the server refused the play state of %s: %s", ref.item_id, error)
                return
            _LOG.info("server unreachable: play state of %s kept for later (%s)",
                      ref.item_id, type(error).__name__)
            self._mapping.queue_user_data(ref, played, play_count, self._clock.now())
        else:
            self._mapping.drop_queued_user_data(ref)   # an older change must not follow it
        self._mapping.set_user_data(ref, _changed(known, played, play_count))

    def _deliver(self, ref: ItemRef, known: UserData, played: Optional[bool]) -> bool:
        """Send one change; False when the server refused it and that was logged. An
        unreachable server or any other refusal raises."""
        return send_play_state(self._servers(ref.connection_id), ref.item_id, played,
                               lambda: known.played)

    # changes the server did not get

    def flush_queued(self, connection_id: Optional[str] = None,
                     reported: Optional[Mapping[ItemRef, datetime]] = None) -> int:
        """Send the queued changes of one connection (None: of all); return how many went.

        ``reported``: items whose kept stop report the server took, with the time of the
        stop (Kodi's clock). A stop older than the queued change is ours: the newer
        LastPlayedDate is that report's, not a play elsewhere. A younger one is a newer play. A lost server stops that
        connection's flush and keeps the rest of its queue; a server refusal drops the entry,
        an error of ours keeps it.
        """
        cids = ([connection_id] if connection_id is not None
                else [c.id for c in self._mapping.connections()])
        return sum(self._flush(cid, reported or {}) for cid in cids)

    def _flush(self, connection_id: str, reported: Mapping[ItemRef, datetime]) -> int:
        sent = 0
        for entry in self._mapping.queued_user_data(connection_id):
            stopped = reported.get(entry.ref)
            try:
                if self._flush_one(entry, stopped is not None and stopped <= entry.queued_at):
                    sent += 1
            except Exception as error:
                if _unreachable(error):
                    _LOG.info("server of %s still unreachable: %s queued play states kept",
                              connection_id, type(error).__name__)
                    return sent
                if _status(error) is None:
                    _LOG.exception("queued play state of %s failed, kept", entry.ref.item_id)
                    continue
                _LOG.error("the server refused the queued play state of %s: %s",
                           entry.ref.item_id, error)
            self._mapping.drop_queued_user_data(entry.ref)
        return sent

    def _flush_one(self, entry: QueuedUserData, reported: bool) -> bool:
        ref = entry.ref
        known = self._mapping.user_data_of(ref)
        if known is None:
            return False                # no longer in our library
        if not reported:
            newer = self._played_since(entry)
            if newer is not None:
                _LOG.info("%s was played elsewhere after the queued change: not sent",
                          ref.item_id)
                self._to_kodi(ref, newer)   # its websocket user data was skipped meanwhile
                return False
        if not self._deliver(ref, known, entry.played):
            return False
        if reported:
            # the report's delivery wrote its position into Kodi: the later change goes back
            self._to_kodi(ref, _changed(known, entry.played, entry.play_count))
        return True

    def _played_since(self, entry: QueuedUserData) -> Optional[UserData]:
        """The server's user data when it has a newer play than the queued change (Review
        Focus 4), else None.

        R24: LastPlayedDate is the server's clock, ``queued_at`` Kodi's; the skew stays.
        """
        try:
            newer = self._servers(entry.ref.connection_id).user_data(entry.ref.item_id)
        except Exception as error:
            if _unreachable(error) or _status(error) is None:
                raise
            _LOG.debug("user data of %s not read (%s): sent anyway", entry.ref.item_id, error)
            return None
        if newer.last_played is not None and newer.last_played > entry.queued_at:
            return newer
        return None

    def _to_kodi(self, ref: ItemRef, ud: UserData) -> None:
        """Play state into Kodi and the mapping, as an incoming user data change goes."""
        if self._played_lately(ref):
            return                      # the playback report has it
        entry = self._mapping.get_item(ref)
        if entry is None:
            return
        try:
            self._signal.apply_user_data(entry[0], ud,
                                         total=self._mapping.runtime_of(ref) or None, of=ref)
        except Exception as error:      # e.g. a row the user removed in Kodi
            _LOG.warning("play state of %s not applied in Kodi: %s", ref.item_id, error)
            return
        self._mapping.set_user_data(ref, ud)


def send_play_state(server: MediaServer, item_id: str, played: Optional[bool],
                    was_played: Callable[[], bool]) -> bool:
    """Watched or unwatched (``played`` None: as it is), without a resume point; False when
    the server refused it and that was logged. An unreachable server or any other refusal
    raises. ``was_played``: the title's watched mark, asked only when the route is refused."""
    try:
        server.set_user_data(item_id, 0, played=played)
    except Exception as error:
        if _status(error) not in _REFUSED:
            raise
        if was_played() if played is None else played:
            # a watched item would need mark_played, which v0.1 does not have
            _LOG.error("no user data route for %s (%s): the reset stays undone",
                       item_id, _status(error))
            return False
        # the played route: unwatched without a resume point, as the fork does
        server.unmark_played(item_id)
    _LOG.info("play state of %s sent: played %s", item_id, played)
    return True


def _changed(known: UserData, played: Optional[bool], play_count: int) -> UserData:
    """``known`` after a change from Kodi: played None is a reset of the resume point only."""
    if played is None:
        return replace(known, position_seconds=0.0)
    return replace(known, played=played, play_count=play_count, position_seconds=0.0)


def _unreachable(error: Exception) -> bool:
    """The server did not take the change but may later: keep it."""
    if isinstance(error, (ConnectionLost, AuthRejected)):
        return True
    status = _status(error)
    return status is not None and status >= 500


def _status(error: Exception) -> Optional[int]:
    """The HTTP status of a refused request, None for other errors."""
    return error.status if isinstance(error, ServerRefused) else None
