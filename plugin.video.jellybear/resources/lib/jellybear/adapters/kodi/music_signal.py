"""Music signals to Kodi, and the one KodiSignal over video and music.

The music refresh is the video one's: an AudioLibrary.Scan of a missing dir. Kodi 21 and
22 scan no source for it and, with <musiclibrary><cleanonupdate> on, run no music clean
after it (Task 2 check 3), so unlike the video signal there is no Kodi 21 exception.

That scan also ends in ResetLibraryBools(): Kodi caches Library.HasContent and only a scan
(or Kodi's own DB transaction) recomputes it. Where the video signal sends no scan (Kodi 21
with cleanonupdate), RoutedSignal sends one music scan per batch for that, through the music
signal, or through a scan-only KodiMusicSignal when there is no music DB. Never a second
scan while one runs: Kodi's updatelibrary(music) stops a running scan.
"""
from __future__ import annotations

from typing import Callable, FrozenSet, Optional, Sequence


from ...domain import dates
from ...domain.errors import ItemError
from ...domain.model import ItemRef, KodiRef, UserData
from ...domain.music import kodi_db_of
from ...ports.clock import Clock
from . import jsonrpc
from .signal import KodiJsonRpcSignal, RowCheck, ScanSignal


class KodiMusicSignal(ScanSignal):
    _SCAN = "AudioLibrary.Scan"
    _SCANNING = "Library.IsScanningMusic"
    _WHAT = "music"

    def __init__(self, addon_profile_dir: str, clock: Clock) -> None:
        super().__init__(addon_profile_dir, clock)
        self._rows = RowCheck()

    def apply_user_data(self, kref: KodiRef, ud: UserData, *,
                        total: Optional[float] = None, of: ItemRef) -> None:
        """A song's play count and last played, on a row that plays ``of``'s URL; albums
        and artists have no play state."""
        if kref.kodi_type != "song":
            return
        self._rows.details("song", kref.kodi_id, of)
        # the video rule (and the music writer's): a played song counts at least once,
        # Jellyfin's count of an unplayed one is no play in Kodi
        playcount = max(ud.play_count, 1) if ud.played else 0
        params = {"songid": kref.kodi_id, "playcount": playcount}
        last_played = dates.to_kodi(ud.last_played)
        if last_played:
            params["lastplayed"] = last_played
        jsonrpc.call("AudioLibrary.SetSongDetails", **params)

    def owner(self, kodi_type: str, kodi_id: int,
              refs: Sequence[ItemRef]) -> Optional[ItemRef]:
        return self._rows.owner(kodi_type, kodi_id, refs)

    def take_drift(self) -> bool:
        return self._rows.take_drift()


class RoutedSignal:
    """KodiSignal over both DBs. ``written`` names the DBs committed with a write since the
    last call (RoutedLibraryStore.take_written). ``scan_only`` is a KodiMusicSignal for
    scans alone, used when there is no ``music``."""

    def __init__(self, video: KodiJsonRpcSignal, music: Optional[KodiMusicSignal],
                 written: Callable[[], FrozenSet[str]], *,
                 scan_only: Optional[KodiMusicSignal] = None) -> None:
        self._video = video
        self._music = music
        self._scanner = music or scan_only
        self._written = written

    def apply_user_data(self, kref: KodiRef, ud: UserData, *,
                        total: Optional[float] = None, of: ItemRef) -> None:
        if kodi_db_of(kref.kodi_type) == "video":
            self._video.apply_user_data(kref, ud, total=total, of=of)
        elif self._music is not None:
            self._music.apply_user_data(kref, ud, total=total, of=of)
        else:
            # not "applied": the callers then keep the old mapped play state, so the next
            # difference is still seen once the music DB is back
            raise ItemError("music library not available")

    def batch_written(self) -> None:
        written = self._written() or frozenset(("video",))  # v0.2: a write we did not see
        if "video" in written:
            self._video.batch_written()
        # one music scan per round: for written music, or, with no video scan, to reset
        # Kodi's library flags (at batch time, it does not wait for video playback)
        wanted = ("music" in written and self._music is not None) or (
            "video" in written and self._video.refresh_only)
        if wanted and self._scanner is not None:
            self._scanner.batch_written()

    def tick(self) -> None:
        self._video.tick()
        if self._scanner is not None:
            self._scanner.tick()

    def is_echo(self, kodi_type: str, kodi_id: int) -> bool:
        return self._video.is_echo(kodi_type, kodi_id)

    def owner(self, kodi_type: str, kodi_id: int,
              refs: Sequence[ItemRef]) -> Optional[ItemRef]:
        if kodi_db_of(kodi_type) == "video":
            return self._video.owner(kodi_type, kodi_id, refs)
        return None if self._music is None else self._music.owner(kodi_type, kodi_id, refs)

    def take_drift(self) -> bool:
        video = self._video.take_drift()
        music = self._music is not None and self._music.take_drift()
        return video or music
