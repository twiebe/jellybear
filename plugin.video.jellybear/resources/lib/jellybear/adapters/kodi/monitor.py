"""Kodi's notifications: the callback only queues what the service needs (R12)."""
from __future__ import annotations

import queue
from dataclasses import dataclass

import xbmc

from .signal import ADDON_ID

_METHODS = ("VideoLibrary.OnUpdate", "System.OnWake", "VideoLibrary.OnCleanFinished",
            "AudioLibrary.OnCleanFinished", "VideoLibrary.OnRemove", "AudioLibrary.OnRemove")


@dataclass(frozen=True)
class Notification:
    sender: str
    method: str
    data: str


class KodiMonitor(xbmc.Monitor):
    """``abortRequested``/``waitForAbort`` are Kodi's own; the service loop uses them."""

    def __init__(self, events: "queue.Queue") -> None:
        xbmc.Monitor.__init__(self)
        self._events = events

    def onNotification(self, sender, method, data) -> None:
        # our own JSONRPC.NotifyAll arrives as Other.<message> from our add-on id
        if method in _METHODS or sender == ADDON_ID:
            self._events.put(Notification(sender, method, data))
