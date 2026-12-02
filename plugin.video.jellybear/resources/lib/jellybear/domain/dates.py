"""Jellyfin date strings to UTC datetimes and Kodi DB strings."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Optional

_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})"
    r"(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,7}))?)?"
    r"\s*(Z|[+-]\d{2}:?\d{2})?)?$"
)


def parse(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    m = _RE.match(value.strip())
    if not m:
        return None
    year, month, day, hour, minute, sec, frac, zone = m.groups()
    try:
        dt = datetime(
            int(year), int(month), int(day), int(hour or 0), int(minute or 0), int(sec or 0),
            int((frac or "0").ljust(6, "0")[:6]), tzinfo=timezone.utc,
        )
        if zone and zone != "Z":
            sign = -1 if zone[0] == "-" else 1
            digits = zone[1:].replace(":", "")
            offset = timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
            dt = dt - sign * offset
    except (ValueError, OverflowError):
        return None
    if dt.year <= 1:
        return None
    return dt


def to_kodi(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%d %H:%M:%S")
