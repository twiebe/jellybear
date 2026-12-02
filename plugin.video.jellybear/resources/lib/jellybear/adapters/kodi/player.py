"""Kodi's player: callbacks only queue events (R12); getters for the worker thread."""
from __future__ import annotations

import queue
from typing import Optional

import xbmc

from ...domain.model import ItemRef
from ...ports.player import EventKind, PlayerEvent
from .router import PATH_PROP, SESSION_PROP, parse


class KodiPlayer(xbmc.Player):
    """Every callback puts one event on the service queue and returns at once.

    STARTED takes what tells our own playback from that of other add-ons now, while that
    item still plays: the playing file and our ListItem properties. Kodi calls are cheap
    getters; nothing waits.
    """

    def __init__(self, events: "queue.Queue") -> None:
        xbmc.Player.__init__(self)
        self._events = events

    def onAVStarted(self) -> None:
        file = self.playing_file() or ""
        if not file:
            return                      # Player.OnAVChange after a stop: nothing plays
        item = self._playing_item()
        parsed = parse(file) or (parse(item.getProperty(PATH_PROP)) if item else None)
        self._events.put(PlayerEvent(
            EventKind.STARTED, file=file,
            session=item.getProperty(SESSION_PROP) if item else "",
            ref=ItemRef(*parsed) if parsed else None,
            video=self.is_playing_video()))

    def onPlayBackPaused(self) -> None:
        self._events.put(PlayerEvent(EventKind.PAUSED))

    def onPlayBackResumed(self) -> None:
        self._events.put(PlayerEvent(EventKind.RESUMED))

    def onPlayBackSeek(self, time, seek_offset) -> None:
        self._events.put(PlayerEvent(EventKind.SEEKED, position=time / 1000.0))

    def onPlayBackStopped(self) -> None:
        self._events.put(PlayerEvent(EventKind.STOPPED))

    def onPlayBackError(self) -> None:
        self._events.put(PlayerEvent(EventKind.STOPPED))

    def onPlayBackEnded(self) -> None:
        self._events.put(PlayerEvent(EventKind.ENDED))

    # PlayerPort; Kodi raises RuntimeError while nothing plays

    def is_playing_video(self) -> bool:
        try:
            return bool(self.isPlayingVideo())
        except RuntimeError:
            return False

    def playing_file(self) -> Optional[str]:
        try:
            return self.getPlayingFile()
        except RuntimeError:
            return None

    def session(self) -> Optional[str]:
        item = self._playing_item()
        return (item.getProperty(SESSION_PROP) or None) if item else None

    def position(self) -> Optional[float]:
        try:
            return float(self.getTime())
        except RuntimeError:
            return None

    def runtime(self) -> Optional[float]:
        try:
            return float(self.getTotalTime())
        except RuntimeError:
            return None

    def seek(self, seconds: float) -> None:
        try:
            self.seekTime(seconds)
        except RuntimeError:
            pass                        # it stopped meanwhile

    def _playing_item(self):
        try:
            return self.getPlayingItem()
        except RuntimeError:
            return None
