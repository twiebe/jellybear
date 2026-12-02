"""Jellybear's own bookkeeping: connections, choices, item mapping, sync state."""
from __future__ import annotations

from datetime import datetime
from typing import ContextManager, Dict, List, Optional, Protocol, Sequence, Tuple

from ..domain.errors import JellybearError
from ..domain.model import (Connection, FailedItem, ItemRef, KodiRef, LibraryChoice,
                            QueuedUserData, UserData)


class MappingUnusable(JellybearError):
    """jellybear.db cannot be opened; the user has to act on the file."""


class MappingTooNew(MappingUnusable):
    """Its schema is newer than this version supports (e.g. after a downgrade)."""


class MappingDamaged(MappingUnusable):
    """It is not a readable SQLite database."""


class MappingStore(Protocol):
    def batch(self) -> ContextManager[None]:
        """One jellybear.db transaction around several plain writes (put_item, fail,
        set_progress, ...): committed together, rolled back together. Not nested, and not
        around set_choice, which opens its own transaction. remove_connection joins it.
        Never open it while a Kodi store transaction is open (R9).
        """

    def connections(self) -> List[Connection]: ...
    def save_connection(self, c: Connection) -> None: ...
    def remove_connection(self, cid: str) -> None: ...

    def choices(self) -> List[LibraryChoice]: ...
    def set_choice(self, c: LibraryChoice) -> None: ...

    # kodi_db on the readers: None reads every Kodi database, a value only rows of that one
    def get_item(self, ref: ItemRef, *,
                 kodi_db: Optional[str] = None) -> Optional[Tuple[KodiRef, str]]: ...
    def put_item(self, ref: ItemRef, library_id: str, kref: KodiRef, etag: str,
                 user_data: UserData, *, kodi_db: str, runtime_seconds: float = 0.0) -> None:
        """``kodi_db`` must be in KODI_DBS and equal ``kodi_db_of(kref.kodi_type)``;
        ValueError otherwise."""
    def set_user_data(self, ref: ItemRef, user_data: UserData) -> None: ...
    def drop_item(self, ref: ItemRef, *, kodi_db: Optional[str] = None) -> None: ...
    def items_of(self, connection_id: str, library_id: Optional[str] = None, *,
                 kodi_db: Optional[str] = None) -> Dict[str, Tuple[KodiRef, str]]: ...
    def libraries_of(self, connection_id: str, item_ids: Sequence[str], *,
                     kodi_db: Optional[str] = None) -> Dict[str, str]:
        """Item id to library id for the mapped ones of ``item_ids``."""
    def items_after(self, cursor: Tuple[str, str],
                    limit: int, *,
                    kodi_db: Optional[str] = None) -> List[Tuple[ItemRef, KodiRef]]:
        """Mapped items after ``cursor``, ordered by (connection_id, item_id);
        ``("", "")`` starts at the beginning."""
    def orphan_connection_ids(self) -> List[str]:
        """Connection ids that rows name but the connection table does not have."""
    def ref_for_kodi(self, kodi_type: str, kodi_id: int, *,
                     kodi_db: Optional[str] = None) -> Optional[ItemRef]:
        """``kodi_db`` None means ``kodi_db_of(kodi_type)``."""
    def refs_for_kodi(self, kodi_type: str, kodi_id: int) -> List[ItemRef]:
        """Every item mapped to that Kodi row, ordered by (connection_id, item_id). Two
        when Kodi gave a mapped id to a newer item of ours: the row's file decides."""
    def user_data_of(self, ref: ItemRef) -> Optional[UserData]: ...
    def runtime_of(self, ref: ItemRef) -> Optional[float]:
        """Runtime in seconds as last written; 0 when unknown, None when not mapped."""

    def watermark(self, cid: str, lib: str) -> Optional[datetime]: ...
    def set_watermark(self, cid: str, lib: str, dt: datetime) -> None: ...
    def clear_watermark(self, cid: str, lib: str) -> None: ...

    def progress(self, cid: str, lib: str, kind: str) -> int: ...
    def set_progress(self, cid: str, lib: str, kind: str, start_index: int) -> None: ...
    def clear_progress(self, cid: str, lib: str) -> None: ...

    def fail(self, ref: ItemRef, error: str, *, name: str = "", library_id: str = "",
             at: Optional[datetime] = None) -> None:
        """Count a try at ``at`` (default: now); an empty ``name`` or ``library_id`` keeps
        the stored one."""
    def failures(self, cid: str) -> List[Tuple[ItemRef, int]]: ...
    def failed_items(self, connection_id: Optional[str] = None,
                     min_tries: int = 1) -> List[FailedItem]: ...
    def clear_failure(self, ref: ItemRef) -> None: ...
    def clear_failures(self, connection_id: str, library_id: Optional[str] = None) -> None: ...
    def unmapped_failures(self, connection_id: str, library_id: str) -> int:
        """Failed items of the library with no item_map row."""

    def queue_user_data(self, ref: ItemRef, played: Optional[bool], play_count: int,
                        queued_at: datetime) -> None:
        """Upsert: the latest call wins."""
    def queued_user_data(self, connection_id: str) -> List[QueuedUserData]: ...
    def drop_queued_user_data(self, ref: ItemRef) -> None: ...

    def meta_get(self, key: str) -> Optional[str]: ...
    def meta_set(self, key: str, value: str) -> None: ...
    def meta_delete(self, key: str) -> None: ...
