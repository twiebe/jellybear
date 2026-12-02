"""Library signals to Kodi: user data via JSON-RPC, a scan of a missing dir for refreshes."""
from __future__ import annotations

from typing import Dict, Optional, Sequence, Tuple

import xbmc
import xbmcvfs

from ... import log
from ...domain import dates
from ...domain.addon import ADDON_ID, PLUGIN_URL
from ...domain.errors import NotOurRow
from ...domain.model import ItemRef, KodiRef, UserData
from ...ports.clock import Clock
from ..kodi_db.writer_common import play_url
from . import jsonrpc
from .advanced_settings import ADVANCED_SETTINGS, read_root

_log = log.get("signal")
ECHO_SECONDS = 10.0
# Scan returns at once and Kodi flips IsScanningVideo a moment later.
SCAN_START_GRACE = 1.0
# After a failed Scan the next try waits this long.
SCAN_RETRY_SECONDS = 60.0
_FALSE = ("off", "no", "disabled", "false", "0")

_DETAILS = {
    "movie": ("VideoLibrary.SetMovieDetails", "movieid"),
    "musicvideo": ("VideoLibrary.SetMusicVideoDetails", "musicvideoid"),
    "episode": ("VideoLibrary.SetEpisodeDetails", "episodeid"),
}
# kodi type -> (method, id key, result key) of the row's details
_ROW = {
    "movie": ("VideoLibrary.GetMovieDetails", "movieid", "moviedetails"),
    "musicvideo": ("VideoLibrary.GetMusicVideoDetails", "musicvideoid", "musicvideodetails"),
    "episode": ("VideoLibrary.GetEpisodeDetails", "episodeid", "episodedetails"),
    "song": ("AudioLibrary.GetSongDetails", "songid", "songdetails"),
}


def cleans_on_update(path: str) -> bool:
    """``<videolibrary><cleanonupdate>`` of advancedsettings.xml, read as Kodi reads it
    (XMLUtils::GetBoolean). A missing or broken file is off."""
    root = read_root(path)
    if root is None:
        return False
    value = root.findtext("videolibrary/cleanonupdate")
    value = (value or "").strip().lower()
    return bool(value) and value not in _FALSE


_IN_OWN_FOLDER = "String.StartsWith(Container.FolderPath,%s)" % PLUGIN_URL


def _row(kodi_type: str, kodi_id: int, properties: Sequence[str]) -> Optional[dict]:
    """Kodi's row with its ``file`` and ``properties``; None when Kodi has no such row (an
    error for the id) or the answer is unreadable."""
    method, id_key, result_key = _ROW[kodi_type]
    try:
        details = (jsonrpc.call(method, **{id_key: kodi_id,
                                           "properties": ["file"] + list(properties)})
                   or {})[result_key]
    except (RuntimeError, KeyError, TypeError):
        return None
    return details if isinstance(details, dict) else None


class RowCheck:
    """Play state goes to a mapped Kodi row only while the row plays its item's own URL,
    built as the SQL writers build it (I4): Kodi reuses freed ids, for PlexKodiConnect's
    rows, local ones or a newer item of ours. A mapped row found gone or playing another
    file is drift; ``take_drift`` tells the service loop, whose drift repair drops the
    mapping row and fetches the item again."""

    def __init__(self) -> None:
        self._drift = False

    def details(self, kodi_type: str, kodi_id: int, of: ItemRef,
                properties: Sequence[str] = ()) -> dict:
        """The row's details when it plays ``of``'s URL; else NotOurRow, and drift."""
        row = _row(kodi_type, kodi_id, properties)
        if row is None or row.get("file") != play_url(of, kodi_type):
            self._drift = True
            raise NotOurRow("%s %d is gone or plays another file" % (kodi_type, kodi_id))
        return row

    def owner(self, kodi_type: str, kodi_id: int,
              refs: Sequence[ItemRef]) -> Optional[ItemRef]:
        """The one of ``refs`` whose URL the row plays; the others are drift."""
        row = _row(kodi_type, kodi_id, ())
        file = None if row is None else row.get("file")
        found = next((ref for ref in refs if play_url(ref, kodi_type) == file), None)
        if found is None or len(refs) > 1:
            self._drift = True
        return found

    def take_drift(self) -> bool:
        drift, self._drift = self._drift, False
        return drift


def _announces(now: dict, playcount: int, last_played: Optional[str]) -> bool:
    """Whether Kodi will announce OnUpdate: only for a changed playcount or lastplayed
    (VideoLibrary.cpp SetMovieDetails). An echo armed for nothing would swallow the
    user's next change, e.g. a reset from the context menu. Unknown counts as yes."""
    try:
        return now["playcount"] != playcount or bool(
            last_played and now["lastplayed"] != last_played)
    except (KeyError, TypeError):
        return True


class ScanSignal:
    """Scan, pause and retry of a refresh signal: one Scan of a missing dir per batch,
    held back while a scan runs (or just started) and for a minute after a failed one."""

    _SCAN = "VideoLibrary.Scan"
    _SCANNING = "Library.IsScanningVideo"
    _WHAT = "library"

    def __init__(self, addon_profile_dir: str, clock: Clock) -> None:
        self._scan_dir = addon_profile_dir.rstrip("/") + "/no-such-dir/"
        self._clock = clock
        self._pending = False
        self._sent_at: Optional[float] = None
        self._retry_at: Optional[float] = None

    def batch_written(self) -> None:
        if self._busy() or self._backing_off():
            self._pending = True
        else:
            self._scan()

    def tick(self) -> None:
        if self._pending and not self._busy() and not self._backing_off():
            self._scan()

    def _backing_off(self) -> bool:
        return self._retry_at is not None and self._clock.monotonic() < self._retry_at

    def _busy(self) -> bool:
        if self._sent_at is not None:
            if self._clock.monotonic() - self._sent_at < SCAN_START_GRACE:
                return True
            self._sent_at = None
        return bool(xbmc.getCondVisibility(self._SCANNING))

    def _scan(self) -> None:
        try:
            jsonrpc.call(self._SCAN, directory=self._scan_dir, showdialogs=False)
        except RuntimeError as error:
            self._pending = True        # tick() tries again once the pause is over
            if self._retry_at is None:  # one warning per run of failures
                _log.warning("%s scan signal failed, will retry: %s", self._WHAT, error)
            self._retry_at = self._clock.monotonic() + SCAN_RETRY_SECONDS
            return
        self._retry_at = None
        self._pending = False
        self._sent_at = self._clock.monotonic()


class KodiJsonRpcSignal(ScanSignal):
    def __init__(self, addon_profile_dir: str, clock: Clock, *,
                 kodi_major: Optional[int] = None,
                 advanced_settings: str = ADVANCED_SETTINGS) -> None:
        super().__init__(addon_profile_dir, clock)
        # Kodi 21 cleans the whole library after a scan of a dir it does not find, if
        # cleanonupdate is on (CVideoInfoScanner::Process; 22 skips that clean): then
        # only the open container refreshes, and a music scan resets the library flags
        # (RoutedSignal). Read once, at service start.
        self._refresh_only = kodi_major == 21 and cleans_on_update(
            xbmcvfs.translatePath(advanced_settings))
        self._refresh_told = False
        self._echoes: Dict[Tuple[str, int], float] = {}
        self._rows = RowCheck()

    def apply_user_data(self, kref: KodiRef, ud: UserData, *,
                        total: Optional[float] = None, of: ItemRef) -> None:
        method, id_key = _DETAILS[kref.kodi_type]
        resume = {"position": ud.position_seconds}
        if total is not None:
            resume["total"] = total
        # Kodi counts any play count as watched; Jellyfin also counts plays of unplayed items
        playcount = max(ud.play_count, 1) if ud.played else 0
        params = {id_key: kref.kodi_id, "playcount": playcount, "resume": resume}
        last_played = dates.to_kodi(ud.last_played)
        if last_played:
            params["lastplayed"] = last_played
        now = self._rows.details(kref.kodi_type, kref.kodi_id, of, ("playcount", "lastplayed"))
        if _announces(now, playcount, last_played):
            self._echoes[(kref.kodi_type, kref.kodi_id)] = self._clock.monotonic() + ECHO_SECONDS
        jsonrpc.call(method, **params)

    def owner(self, kodi_type: str, kodi_id: int,
              refs: Sequence[ItemRef]) -> Optional[ItemRef]:
        return self._rows.owner(kodi_type, kodi_id, refs)

    def take_drift(self) -> bool:
        return self._rows.take_drift()

    def is_echo(self, kodi_type: str, kodi_id: int) -> bool:
        expires = self._echoes.pop((kodi_type, kodi_id), None)
        return expires is not None and self._clock.monotonic() < expires

    @property
    def refresh_only(self) -> bool:
        """Kodi 21 with cleanonupdate: no video scan goes out, so nothing resets Kodi's
        cached Library.HasContent flags (RoutedSignal sends a music scan for that)."""
        return self._refresh_only

    def _scan(self) -> None:
        if self._refresh_only:
            self._refresh()
            return
        super()._scan()

    def _refresh(self) -> None:
        if not self._refresh_told:
            self._refresh_told = True
            _log.info("Kodi 21 with cleanonupdate: no scan signal, the open list refreshes"
                      " now and widgets refresh later")
        if xbmc.getCondVisibility("Player.HasVideo"):
            self._pending = True        # design 7.4: no Container.Refresh during video
            return
        if xbmc.getCondVisibility(_IN_OWN_FOLDER):
            # a refresh re-runs the plugin (server round trip, busy dialog; two at once
            # exit Kodi 21): wait until the user left the folder
            self._pending = True
            return
        self._pending = False
        xbmc.executebuiltin("Container.Refresh")
