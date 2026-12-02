"""Logging through xbmc.log with a [jellybear] prefix."""
from __future__ import annotations

import logging
import threading
from typing import Callable, Iterable, Optional

import xbmc

PREFIX = "[jellybear] "


class _KodiHandler(logging.Handler):
    _LEVELS = {
        logging.DEBUG: xbmc.LOGDEBUG,
        logging.INFO: xbmc.LOGINFO,
        logging.WARNING: xbmc.LOGWARNING,
        logging.ERROR: xbmc.LOGERROR,
        logging.CRITICAL: xbmc.LOGFATAL,
    }

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level = self._LEVELS.get(record.levelno, xbmc.LOGINFO)
            xbmc.log(PREFIX + _masked(self.format(record)), level)
        except Exception:  # logging must never raise
            pass


# What install_mask set: the secrets to hide from every line, tracebacks included.
_secrets: Optional[Callable[[], Iterable[str]]] = None
_inside = threading.local()


def install_mask(secrets: Optional[Callable[[], Iterable[str]]]) -> None:
    """Hide the values ``secrets()`` returns from every line of the jellybear loggers."""
    global _secrets
    _secrets = secrets


def _masked(text: str) -> str:
    source = _secrets
    if source is None or getattr(_inside, "active", False):
        return text
    _inside.active = True       # reading the secrets may log itself
    try:
        return mask(text, source())
    except Exception:
        return "(log line dropped: secrets unreadable)"
    finally:
        _inside.active = False


_handler = _KodiHandler()
_handler.setFormatter(logging.Formatter("%(name)s: %(message)s"))


def _install(logger: logging.Logger) -> logging.Logger:
    if _handler not in logger.handlers:
        logger.addHandler(_handler)
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
    return logger


# The parent of every jellybear logger: one made with logging.getLogger (the domain, which
# does not import Kodi) reaches Kodi through it.
_install(logging.getLogger("jellybear"))


def get(name: str) -> logging.Logger:
    return _install(logging.getLogger(
        "jellybear." + name if not name.startswith("jellybear") else name))


# A shorter secret is not masked by value: masking "kodi" turns ordinary words into *** and
# so shows what the password is. The code never logs a secret itself.
MASK_MIN = 6


def mask(text: str, secrets: Iterable[str]) -> str:
    for secret in secrets:
        if len(secret) >= MASK_MIN:
            text = text.replace(secret, "***")
    return text
