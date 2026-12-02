"""Domain errors."""
from __future__ import annotations

from typing import List


class JellybearError(Exception):
    pass


class ItemError(JellybearError):
    """One item failed; isolate it."""


class MusicUnavailable(ItemError):
    """The item needs Kodi's music library and it is not usable."""


class NotOurRow(ItemError):
    """The mapped Kodi row is gone or plays another file (Kodi reused its id): the item's
    play state is not written there, and its mapping row is drift."""


class ConnectionLost(JellybearError):
    """Network failure; pause the connection."""


class AuthRejected(JellybearError):
    """Server answered 401."""


class ServerRefused(JellybearError):
    """The server answered a call with an error status other than 401 (a 4xx or 5xx)."""

    def __init__(self, status: int, message: str = "") -> None:
        super().__init__(message or "server answered %d" % status)
        self.status = status


class ServerTooOld(JellybearError):
    def __init__(self, server_name: str, version: str) -> None:
        super().__init__("%s %s is too old" % (server_name, version))
        self.server_name = server_name
        self.version = version


class SchemaMismatch(JellybearError):
    def __init__(self, missing: List[str]) -> None:
        super().__init__("missing: %s" % ", ".join(missing))
        self.missing = missing


class CertificateRejected(ConnectionLost):
    """TLS certificate failed verification."""
