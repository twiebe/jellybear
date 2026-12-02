"""What the video and the music writer share: the retrying cursor, the savepoint of one
item, the art width rule, the play URL, and the small name helpers."""
from __future__ import annotations

import itertools
import re
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence

from ... import log
from ...domain.errors import ConnectionLost, ItemError
from ...domain.model import ItemRef
from ...ports.library_store import StoreBusy, VerifyOf
from ..jellyfin.kodi_url import for_kodi
from .schema import is_busy as _is_busy
from .sql_video import PLAY_KINDS, PLAY_PREFIX

LOG = log.get("kodi_db.writer")
CACHE_KIB = 32 * 1024      # the writer's page cache; small for the ARM boxes

# V2: a connection id and the slash after it, as our play URLs and series paths carry it
CID = re.compile(r"[0-9a-f]{32}/")
MAX_WIDTH = re.compile(r"(?<=[?&])maxWidth=\d+")


@dataclass(frozen=True)
class RetryPolicy:
    attempts: int
    wait_s: float


def sleep_wait(seconds: float) -> bool:
    time.sleep(seconds)
    return False


class RetryingCursor:
    """Runs statements on ``conn``; SQLITE_BUSY is retried, then StoreBusy.

    ``wait(seconds)`` returns True when an abort is requested (Clock.wait); that ends the
    retries at once with StoreBusy.
    """

    def __init__(self, conn: Any, retry: RetryPolicy, wait: Callable[[float], bool],
                 db: str = "video") -> None:
        self._conn = conn
        self._db = db  # the Kodi DB named in StoreBusy
        self._retry = retry
        self._wait = wait

    def execute(self, sql: str, args: Sequence[Any] = ()) -> Any:
        attempts = self._retry.attempts if self._retry.attempts > 0 else 1
        for attempt in range(1, attempts + 1):
            try:
                return self._conn.execute(sql, args)
            except sqlite3.OperationalError as exc:
                if not _is_busy(exc):
                    raise
                if attempt == attempts:
                    raise StoreBusy("Kodi %s DB stays locked: %s" % (self._db, exc)) from exc
                if self._wait(self._retry.wait_s):
                    raise StoreBusy("aborted while the Kodi %s DB is locked" % self._db) from exc
        raise AssertionError("unreachable")


def unique(names: Iterable[str]) -> List[str]:
    out: List[str] = []
    for name in names:
        if name and name.strip() and name not in out:
            out.append(name)
    return out


def joined(names: Iterable[str]) -> str:
    return " / ".join(unique(names))


def play_folder(connection_id: str, kodi_type: str) -> str:
    """The folder a movie, episode or music video of the connection plays from."""
    if kodi_type not in PLAY_KINDS:
        raise ValueError("no play folder for %r" % kodi_type)
    return PLAY_PREFIX + "%s/%s/" % (connection_id, kodi_type)


def play_url(ref: ItemRef, kodi_type: str) -> str:
    """The file of our row of ``ref``, a ``kodi_type``: Kodi's ``file`` of a movie, episode
    or music video of ours sits in its kind folder (play_folder), a song's is
    PLAY_PREFIX + cid/id (the music writer splits it into path and file name)."""
    if kodi_type == "song":
        return PLAY_PREFIX + "%s/%s" % (ref.connection_id, ref.item_id)
    return play_folder(ref.connection_id, kodi_type) + ref.item_id


def resize_art(cur: Any, update_sql: str, art_id: int, url: Optional[str],
               kind: Optional[str], widths: Dict[str, int],
               verify_of: Optional[VerifyOf]) -> int:
    """Set an art row's URL to its ``maxWidth`` for ``kind`` and the signed form, when that
    differs; 1 if the row changed."""
    if not url:
        return 0
    new = url
    if kind is not None and kind in widths:
        new = MAX_WIDTH.sub("maxWidth=%d" % widths[kind], new)
    verify = verify_of(new) if verify_of is not None else None
    if verify is not None:
        new = for_kodi(new, verify)
    if new == url:
        return 0
    cur.execute(update_sql, (new, art_id))
    return 1


class SavepointTxn:
    """The savepoint around one item of a writer transaction; ``_cur`` and ``_shared`` are
    the subclass's."""

    _savepoints = itertools.count(1)
    _SAVEPOINT = "jb_item"

    _cur: Any
    _shared: Any

    @contextmanager
    def item(self, name: str) -> Iterator[None]:
        # generated name: the item name never reaches the SQL text
        sp = "%s_%d" % (self._SAVEPOINT, next(self._savepoints))
        self._cur.execute("SAVEPOINT %s" % sp)
        try:
            yield
        except (ConnectionLost, StoreBusy):
            try:
                self._undo(sp)
            except sqlite3.Error as exc:
                LOG.warning("rollback of %s failed: %s", name, exc)
            raise
        except BaseException as exc:
            self._undo(sp)  # if this fails the batch aborts with that error
            if isinstance(exc, ItemError) or not isinstance(exc, Exception):
                raise
            raise ItemError("%s: %s" % (name, exc)) from exc
        self._cur.execute("RELEASE %s" % sp)

    def _forget(self) -> None:
        self._shared.forget()  # rows the item inserted are gone again

    def _undo(self, sp: str) -> None:
        self._forget()
        self._cur.execute("ROLLBACK TO %s" % sp)
        self._cur.execute("RELEASE %s" % sp)
