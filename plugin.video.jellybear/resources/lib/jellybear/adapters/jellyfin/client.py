"""Jellyfin HTTP client: auth header, error mapping, version gate."""
from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Optional, Tuple

import requests

import jellybear
from jellybear.adapters.jellyfin import auth
from jellybear.domain.errors import (AuthRejected, CertificateRejected,
                                     ConnectionLost, ServerRefused, ServerTooOld)

TIMEOUT = (5, 30)
# connect, read: reports and segments share the one worker with sync calls (R12); a skip
# that is due comes late while one of them waits (M2)
PLAYBACK_TIMEOUT = (3, 5)
MIN_MAJOR = 12


class JellyfinClient:
    def __init__(self, base_url: str, verify_tls: bool, device_id: str, device_name: str,
                 token: Optional[str] = None,
                 session: Optional[requests.Session] = None) -> None:
        self._base = base_url.rstrip("/")
        self._verify = verify_tls
        self._device_id = device_id
        self._device_name = device_name
        self._token = token
        self._session = session if session is not None else requests.Session()
        self._last_date: Optional[str] = None

    @property
    def base_url(self) -> str:
        return self._base

    @property
    def token(self) -> Optional[str]:
        return self._token

    @property
    def verify_tls(self) -> bool:
        return self._verify

    def get(self, path: str, params: Optional[dict] = None,
            timeout: Optional[Tuple[float, float]] = None) -> Any:
        return self._call("GET", path, params=params, timeout=timeout)

    def post(self, path: str, json: Any = None, params: Optional[dict] = None,
             timeout: Optional[Tuple[float, float]] = None) -> Any:
        return self._call("POST", path, params=params, json=json, timeout=timeout)

    def delete(self, path: str, params: Optional[dict] = None) -> Any:
        return self._call("DELETE", path, params=params)

    def server_date(self) -> Optional[datetime]:
        if not self._last_date:
            return None
        try:
            parsed = parsedate_to_datetime(self._last_date)
        except (TypeError, ValueError):
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    def _call(self, method: str, path: str, timeout: Optional[Tuple[float, float]] = None,
              **kwargs: Any) -> Any:
        headers = {
            "Authorization": auth.header(self._device_id, self._device_name,
                                         jellybear.__version__, self._token),
            "Accept": "application/json",
        }
        try:
            response = self._session.request(
                method, self._base + path, headers=headers, timeout=timeout or TIMEOUT,
                verify=self._verify, **kwargs)
        except requests.exceptions.SSLError as exc:
            if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                raise CertificateRejected(str(exc)) from exc
            raise ConnectionLost(str(exc)) from exc
        except requests.exceptions.RequestException as exc:   # also a timeout, a cut body
            raise ConnectionLost(str(exc)) from exc
        date = response.headers.get("Date")
        if date:
            self._last_date = date
        if response.status_code == 401:
            raise AuthRejected("401 for %s" % path)
        if response.status_code >= 400:
            # the path without its query: a parameter may carry a secret
            raise ServerRefused(response.status_code,
                                "%d for %s" % (response.status_code, path))
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise ConnectionLost("not JSON from %s" % path) from exc


def check_server(client: JellyfinClient) -> Tuple[str, str, str]:
    info = client.get("/System/Info/Public") or {}
    if not isinstance(info, dict):
        raise ServerTooOld("", "")
    name = info.get("ServerName", "")
    version = str(info.get("Version", ""))
    if info.get("ProductName") != "Jellyfin Server":
        raise ServerTooOld(name, version)
    try:
        major = int(version.split(".")[0])
    except ValueError:
        raise ServerTooOld(name, version)
    if major < MIN_MAJOR:
        raise ServerTooOld(name, version)
    return info.get("Id", ""), name, version
