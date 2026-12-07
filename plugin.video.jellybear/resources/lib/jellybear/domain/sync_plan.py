from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterator, List, Mapping, Optional, Sequence, Set

SAFETY = timedelta(minutes=5)
PAGE_SIZE = 150
PLAY_STATE_PAGE = 300       # ids and user data only; Kodi's exit is checked per page
PLAY_STATE_EVERY = timedelta(minutes=15)   # full play state listing while the socket is down
BURST = 200


@dataclass(frozen=True)
class SyncDiff:
    added: Set[str]
    changed: Set[str]
    removed: Set[str]


def since(watermark: Optional[datetime]) -> Optional[datetime]:
    return None if watermark is None else watermark - SAFETY


def diff(server: Mapping[str, str], local: Mapping[str, str]) -> SyncDiff:
    """Compare item_id -> etag maps."""
    return SyncDiff(
        added={i for i in server if i not in local},
        changed={i for i in server if i in local and server[i] != local[i]},
        removed={i for i in local if i not in server},
    )


def batches(ids: Sequence[str], size: int = 100) -> Iterator[List[str]]:
    for i in range(0, len(ids), size):
        yield list(ids[i:i + size])
