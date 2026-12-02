"""Authorization header for Jellyfin requests."""
from __future__ import annotations

from typing import Optional


def _clean(value: str) -> str:
    return str(value).replace('"', "")


def header(device_id: str, device_name: str, version: str, token: Optional[str]) -> str:
    text = 'MediaBrowser Client="Jellybear", Device="%s", DeviceId="%s", Version="%s"' % (
        _clean(device_name), _clean(device_id), _clean(version))
    if token:
        text += ', Token="%s"' % _clean(token)
    return text
