"""One LibraryStore over Kodi's video and music databases (ruling M6, R9).

Both stores ATTACH the same jellybear.db, so two open BEGIN IMMEDIATE would lock each
other out: a transaction here opens the DB of its first routed call lazily, and a call
for the other DB commits the open one first. An error rolls back the open transaction
only; commits made earlier in it stay (drift repair covers them, R9).
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import (Any, Callable, ContextManager, Dict, FrozenSet, Iterator, List, Mapping,
                    Optional, Sequence, Set, Tuple, Union)

from ...domain.errors import ConnectionLost, ItemError, MusicUnavailable
from ...domain.jellyfin_kodi import JfkRow
from ...domain.model import ItemRef, KodiRef, MediaItem, UserData
from ...domain.music import MUSIC_KINDS, MusicItem, kodi_db_of
from ...ports.library_store import LibraryStore, LibraryTxn, StoreBusy, VerifyOf

_NO_MUSIC = "music library not available"


def _db_of_item(item: Union[MediaItem, MusicItem]) -> str:
    return "music" if item.kind in MUSIC_KINDS else "video"


def _union(first: List[str], second: List[str]) -> List[str]:
    return first + [c for c in second if c not in first]


class RoutedLibraryStore:
    def __init__(self, video: LibraryStore, music: Optional[LibraryStore]) -> None:
        self._stores: Dict[str, LibraryStore] = {"video": video}
        if music is not None:
            self._stores["music"] = music
        self._written: Set[str] = set()

    @contextmanager
    def transaction(self) -> Iterator["_RoutedTxn"]:
        txn = _RoutedTxn(self._stores, self._written)
        try:
            yield txn
        except BaseException as exc:
            txn.close(exc)
            raise
        txn.close(None)

    @contextmanager
    def reading(self) -> Iterator["_RoutedReader"]:
        yield _RoutedReader(self._stores)

    def take_written(self) -> FrozenSet[str]:
        """The DBs committed with a write since the last call."""
        written = frozenset(self._written)
        self._written.clear()
        return written


class _RoutedReader:
    """No transaction on either DB: each store's own reader."""

    def __init__(self, stores: Dict[str, LibraryStore]) -> None:
        self._stores = stores

    def exists(self, kref: KodiRef, of: Optional[ItemRef] = None) -> bool:
        store = self._stores.get(kodi_db_of(kref.kodi_type))
        if store is None:
            return False
        with store.reading() as reader:
            return reader.exists(kref, of)

    def existing(self, connection_id: str, items: Mapping[str, KodiRef]) -> Set[str]:
        """Each DB's reader once for its rows; without the music store a music row is not
        there, as exists says."""
        by_db: Dict[str, Dict[str, KodiRef]] = {}
        for item_id, kref in items.items():
            by_db.setdefault(kodi_db_of(kref.kodi_type), {})[item_id] = kref
        found: Set[str] = set()
        for db, refs in by_db.items():
            store = self._stores.get(db)
            if store is None:
                continue
            with store.reading() as reader:
                found |= reader.existing(connection_id, refs)
        return found

    def unlinked(self, connection_id: str, items: Mapping[str, KodiRef]) -> Set[str]:
        """Music rows only; without the music store none."""
        store = self._stores.get("music")
        refs = {i: k for i, k in items.items() if kodi_db_of(k.kodi_type) == "music"}
        if store is None or not refs:
            return set()
        with store.reading() as reader:
            return reader.unlinked(connection_id, refs)

    def own_rows(self, connection_id: str) -> List[KodiRef]:
        found: List[KodiRef] = []
        for store in self._stores.values():
            with store.reading() as reader:
                found += reader.own_rows(connection_id)
        return found

    def own_connection_ids(self) -> List[str]:
        found: List[str] = []
        for store in self._stores.values():
            with store.reading() as reader:
                found = _union(found, reader.own_connection_ids())
        return found

    def paths_due(self, connection_id: str) -> bool:
        """Play URLs and content paths are the video DB's."""
        with self._stores["video"].reading() as reader:
            return reader.paths_due(connection_id)

    def art_urls(self, prefix: str) -> List[str]:
        """The precached art is the video DB's."""
        with self._stores["video"].reading() as reader:
            return reader.art_urls(prefix)


class _Item:
    def __init__(self, name: str) -> None:
        self.name = name
        self.db: Optional[str] = None
        self.savepoint: Optional[ContextManager[None]] = None
        self.caller_bug: Optional[ValueError] = None


class _RoutedTxn:
    def __init__(self, stores: Dict[str, LibraryStore], written: Set[str]) -> None:
        self._stores = stores
        self._written = written
        self._db: Optional[str] = None
        self._outer: Optional[ContextManager[LibraryTxn]] = None
        self._txn: Optional[LibraryTxn] = None
        self._dirty = False
        self._item: Optional[_Item] = None
        # jellyfin-kodi's removal: the DB with candidates to sweep, shared rows swept so far
        self._jfk_db: Optional[str] = None
        self._jfk_swept = 0
        # left_albums of a music transaction this one committed before switching DBs
        self._left: List[KodiRef] = []

    # the open transaction

    def _open(self, db: str, write: bool = False) -> LibraryTxn:
        item = self._item
        if item is not None and item.db not in (None, db):
            item.caller_bug = ValueError("item %r spans the %s and the %s database"
                                         % (item.name, item.db, db))
            raise item.caller_bug
        store = self._stores.get(db)
        if store is None:
            raise MusicUnavailable(_NO_MUSIC)
        if self._db != db:
            self._sweep_jellyfin_kodi()  # its candidates must go before it commits
            self.close(None)
            outer = store.transaction()
            self._txn = outer.__enter__()
            self._outer, self._db = outer, db
        assert self._txn is not None
        if item is not None and item.db is None:
            savepoint = self._txn.item(item.name)
            savepoint.__enter__()
            item.db, item.savepoint = db, savepoint
        self._dirty = self._dirty or write
        return self._txn

    def close(self, error: Optional[BaseException]) -> None:
        """Commit the open transaction, or roll it back on ``error``."""
        outer, db, dirty = self._outer, self._db, self._dirty
        if outer is None:
            return
        if error is None and db == "music" and self._txn is not None:
            txn: Any = self._txn
            self._left.extend(txn.left_albums())
        self._outer = self._txn = self._db = None
        self._dirty = False
        if error is None:
            outer.__exit__(None, None, None)
            if dirty and db is not None:
                self._written.add(db)
        else:
            outer.__exit__(type(error), error, error.__traceback__)

    # LibraryTxn

    @contextmanager
    def item(self, name: str) -> Iterator[None]:
        """Savepoint in the DB of the item's first routed call; the failure handling is the
        underlying store's. An item that touches both DBs is a caller bug: ValueError."""
        item = self._item = _Item(name)
        try:
            yield
        except BaseException as exc:
            self._item = None
            if item.savepoint is None:
                if (isinstance(exc, (ItemError, ConnectionLost, StoreBusy))
                        or not isinstance(exc, Exception)):
                    raise
                raise ItemError("%s: %s" % (name, exc)) from exc
            try:
                item.savepoint.__exit__(type(exc), exc, exc.__traceback__)
            except ItemError:
                if exc is item.caller_bug:
                    raise exc
                raise
            raise
        self._item = None
        if item.savepoint is not None:
            item.savepoint.__exit__(None, None, None)

    def upsert(self, item: Union[MediaItem, MusicItem], existing: Optional[KodiRef],
               parent: Optional[KodiRef] = None, *,
               members: Sequence[KodiRef] = ()) -> KodiRef:
        return self._open(_db_of_item(item), write=True).upsert(
            item, existing, parent, members=members)

    def remove(self, kref: KodiRef, *, children: Sequence[KodiRef] = (),
               of: Optional[ItemRef] = None) -> List[KodiRef]:
        return self._open(kodi_db_of(kref.kodi_type), write=True).remove(
            kref, children=children, of=of)

    def set_user_data(self, kref: KodiRef, ud: UserData) -> None:
        """Music only (video play state goes through Kodi): another row is a caller bug."""
        if kodi_db_of(kref.kodi_type) != "music":
            raise ValueError("set_user_data of a %s row" % kref.kodi_type)
        txn: Any = self._open("music", write=True)
        txn.set_user_data(kref, ud)

    def remove_jellyfin_kodi(self, row: JfkRow, direct_paths: bool) -> bool:
        """In the DB of ``row``. A music row without the music store is an ItemError, not
        "nothing to do": the move counts it as kept and stays offered."""
        txn = self._open(row.kodi_db, write=True)
        self._jfk_db = row.kodi_db
        return txn.remove_jellyfin_kodi(row, direct_paths)

    def sweep_jellyfin_kodi(self) -> int:
        """Sweeps the open DB; a DB committed earlier in this transaction was swept before
        its commit. Returns the shared rows of both."""
        self._sweep_jellyfin_kodi()
        gone, self._jfk_swept = self._jfk_swept, 0
        return gone

    def _sweep_jellyfin_kodi(self) -> None:
        if self._txn is not None and self._jfk_db == self._db:
            self._jfk_swept += self._txn.sweep_jellyfin_kodi()
        self._jfk_db = None

    def left_albums(self) -> List[KodiRef]:
        left, self._left = self._left, []
        if self._db == "music" and self._txn is not None:
            txn: Any = self._txn
            left = left + txn.left_albums()
        return left

    def empty_album(self, kref: KodiRef) -> bool:
        if kref.kodi_type != "album":
            return False
        txn: Any = self._open("music")
        return txn.empty_album(kref)

    def exists(self, kref: KodiRef, of: Optional[ItemRef] = None) -> bool:
        """A music row without the music store is an ItemError, not "gone": the row may
        still be in Kodi, so a caller that drops a gone row's mapping keeps it."""
        return self._open(kodi_db_of(kref.kodi_type)).exists(kref, of)

    def rewrite_art(self, kref: KodiRef, widths: Dict[str, int],
                    verify_of: Optional[VerifyOf] = None) -> int:
        return self._open(kodi_db_of(kref.kodi_type), write=True).rewrite_art(
            kref, widths, verify_of)

    def rewrite_actor_art(self, widths: Dict[str, int], after: int = 0, limit: int = 100,
                          verify_of: Optional[VerifyOf] = None) -> Tuple[int, Optional[int]]:
        return self._open("video", write=True).rewrite_actor_art(widths, after, limit,
                                                                 verify_of)

    def set_movie_parents(self, connection_id: str) -> int:
        return self._open("video", write=True).set_movie_parents(connection_id)

    def move_play_urls(self, connection_id: str) -> int:
        return self._open("video", write=True).move_play_urls(connection_id)

    def move_show_paths(self, connection_id: str) -> int:
        return self._open("video", write=True).move_show_paths(connection_id)

    def restore_content_paths(self, connection_id: str) -> int:
        return self._open("video", write=True).restore_content_paths(connection_id)

    def own_set_members(self, kref: KodiRef, connection_id: str) -> List[KodiRef]:
        return self._open("video").own_set_members(kref, connection_id)

    def own_rows(self, connection_id: str) -> List[KodiRef]:
        found = {db: rows for db, rows in self._read_each(
            lambda reader: reader.own_rows(connection_id))}
        return [kref for db in self._stores for kref in found[db]]

    def own_connection_ids(self) -> List[str]:
        found = dict(self._read_each(lambda reader: reader.own_connection_ids()))
        joined: List[str] = []
        for db in self._stores:
            joined = _union(joined, found[db])
        return joined

    def _read_each(self, read: Callable[[Any], Any]) -> List[Tuple[str, Any]]:
        """``read`` on each DB, the open one first through its transaction, the others
        through their readers (no second transaction)."""
        results = []
        if self._txn is not None and self._db is not None:
            results.append((self._db, read(self._txn)))
        for db, store in self._stores.items():
            if db != self._db:
                with store.reading() as reader:
                    results.append((db, read(reader)))
        return results
