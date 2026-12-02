"""Removing what a connection put into Kodi: rebuild a library or drop the connection.

Rows go in chunks, each in a short Kodi transaction: Kodi's readers wait for the writer's
lock, so one long transaction stalls every library read in Kodi. Before each chunk the
removal stops when Kodi quits or playback starts; what is left is found again, because the
caller's leaving key, library choice or due flag stays until the last chunk is done. The
watermark and the first-sync progress go with the first chunk: a library turned back on
or a connection added again after a stop then gets a first sync that writes the removed
rows again (R13).
"""
from __future__ import annotations

from typing import Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence, Set, Tuple

from .. import log
from ..domain.errors import ItemError, MusicUnavailable
from ..domain.model import REMOVE_RANK, ItemRef, KodiRef, removal_rank
from ..ports.kodi_signal import KodiSignal
from ..ports.library_store import LibraryStore
from ..ports.mapping_store import MappingStore
from ..ports.secrets import Secrets
from .connection_service import KNOWN_KEY, remember_connections
from .sync_service import empty_albums_key, first_sync_key, shared_sets_key

LOG = log.get("app.rebuild_service")

CHUNK = 200     # items per Kodi transaction
# rows under our prefix of connection ids this profile never knew, as the last removal of
# orphans counted them (``id:rows,...``; video and music): a former install's, or another
# profile's sharing Kodi's DBs. The root offers to remove them while the key names rows (I5).
STRANGERS_KEY = "orphans.strangers"


def strangers_of(value: Optional[str]) -> Dict[str, int]:
    """The rows per connection id a STRANGERS_KEY value names; malformed parts are left out."""
    found: Dict[str, int] = {}
    for part in (value or "").split(","):
        cid, _, count = part.partition(":")
        if cid and count.isdigit() and int(count) > 0:
            found[cid] = int(count)
    return found


def _strangers_value(found: Dict[str, int]) -> str:
    return ",".join("%s:%d" % (cid, count) for cid, count in sorted(found.items()))


def take_strangers(mapping: MappingStore, ids: Sequence[str]) -> List[str]:
    """The user agreed to remove the rows of ``ids`` (root entry): they become known, so
    the next removal of orphans takes them. A stored connection is never taken. Their part
    of STRANGERS_KEY goes at once: the root drops the entry also while the removal waits
    for playback. Returns the ids taken."""
    stored = {c.id for c in mapping.connections()}
    taken = [cid for cid in dict.fromkeys(ids) if cid not in stored]
    remember_connections(mapping, taken)
    with mapping.batch():
        left = strangers_of(mapping.meta_get(STRANGERS_KEY))
        for cid in taken:
            left.pop(cid, None)
        if left:
            mapping.meta_set(STRANGERS_KEY, _strangers_value(left))
        else:
            mapping.meta_delete(STRANGERS_KEY)
    return taken


class Removed(NamedTuple):
    rows: int       # mapping entries dropped (rebuild) or Kodi rows removed (orphans), by
                    # this call; a call that goes on after a stop counts only the rest
    done: bool      # False: stopped before a chunk, the rest is still there


class RebuildService:
    def __init__(self, store: LibraryStore, mapping: MappingStore, secrets: Secrets,
                 signal: KodiSignal, go_on: Callable[[], bool] = lambda: True,
                 chunk: int = CHUNK) -> None:
        """``go_on`` is asked before each chunk: False (Kodi quits, playback started) stops."""
        self._store = store
        self._mapping = mapping
        self._secrets = secrets
        self._signal = signal
        self._go_on = go_on
        self._chunk = max(1, chunk)
        self._strangers: Set[str] = set()   # ids of another profile's rows, logged once
        self._music_told = False            # the music DB is not usable: told once per run
        self._music_kept = 0                # mapped music rows left by the current rebuild

    def rebuild(self, connection_id: str, library_id: Optional[str] = None) -> Removed:
        """Remove the mapped rows of the connection (of one library, or all) and clear
        their watermark, progress and failures. Returns the mapping entries this call
        dropped and whether it got to the end.

        Only rows in our mapping are touched. The caller runs first_sync afterwards, once
        ``done``; stopped earlier, it calls again later and the rest goes.
        """
        mapped = self._mapping.items_of(connection_id, library_id)
        # episodes, then seasons, then shows across all chunks: a show goes only once no
        # episode of ours hangs on it
        rows = sorted(((item_id, kref) for item_id, (kref, _etag) in mapped.items()
                       if kref.kodi_type in REMOVE_RANK),
                      key=lambda entry: (REMOVE_RANK[entry[1].kodi_type], entry[0]))
        rest = [item_id for item_id, (kref, _etag) in mapped.items()
                if kref.kodi_type not in REMOVE_RANK]
        libraries = set(self._libraries(connection_id, library_id))
        dropped = 0
        failed = 0
        self._music_kept = 0
        try:
            for index, chunk in enumerate(_chunks(rows, self._chunk)):
                if not self._go_on():
                    LOG.info("rebuild %s: stopped, %d of %d mapped rows removed",
                             connection_id, dropped, len(mapped))
                    return Removed(dropped, False)
                # the first chunk takes the watermark: whatever stops the removal now, the
                # library syncs from scratch when it is on again
                kept = self._remove_mapped(connection_id, chunk,
                                           libraries if index == 0 else ())
                dropped += len(chunk) - kept
                failed += kept
        except Exception:
            if dropped:     # e.g. a busy Kodi DB: the chunks committed leave Kodi's views
                self._signal_quietly()
            raise
        # R9: the mapping is written only after the Kodi commit.
        with self._mapping.batch():
            for item_id in rest:
                self._mapping.drop_item(ItemRef(connection_id, item_id))
            self._mapping.clear_failures(connection_id, library_id)
            for lib in libraries:
                self._mapping.clear_progress(connection_id, lib)
                self._mapping.clear_watermark(connection_id, lib)
                self._mapping.meta_delete(shared_sets_key(connection_id, lib))
                self._mapping.meta_delete(first_sync_key(connection_id, lib))
                self._mapping.meta_delete(empty_albums_key(connection_id, lib))
        failed -= self._music_kept      # told once as info, not as a failure
        if failed:
            # kept mapped: the next rebuild tries them again; a removed connection leaves
            # them to the orphan removal at the next start
            LOG.warning("rebuild %s: %d mapped rows could not be removed", connection_id,
                        failed)
        kept = failed + self._music_kept
        LOG.info("rebuild %s: %d mapped rows removed", connection_id, len(mapped) - kept)
        return Removed(len(mapped) - kept, True)

    def _remove_mapped(self, connection_id: str, chunk: Sequence[Tuple[str, KodiRef]],
                       libraries: Iterable[str]) -> int:
        """One Kodi transaction for the chunk, then the mapping entries of the rows gone
        and the watermark and progress of ``libraries`` (R9). Returns how many rows Kodi
        refused to remove: they stay mapped."""
        extras: List[KodiRef] = []
        gone: List[str] = []
        with self._store.transaction() as tx:
            for item_id, kref in chunk:
                try:
                    with tx.item("%s %d" % (kref.kodi_type, kref.kodi_id)):
                        ref = ItemRef(connection_id, item_id)
                        if tx.exists(kref, ref):
                            # Children are gone by now. A set only gets released: its
                            # movies are removed already, so there is nothing to unlink.
                            extras.extend(tx.remove(kref, of=ref))
                except MusicUnavailable:
                    self._skip_music()      # stays mapped: removed once the music DB is back
                    continue
                except ItemError as error:
                    LOG.warning("%s %d of %s not removed: %s", kref.kodi_type, kref.kodi_id,
                                item_id, error)
                    continue
                gone.append(item_id)
        with self._mapping.batch():
            for item_id in gone:
                self._mapping.drop_item(ItemRef(connection_id, item_id))
            for kref in extras:
                ref = self._mapping.ref_for_kodi(kref.kodi_type, kref.kodi_id)
                if ref is not None and ref.connection_id == connection_id:
                    self._mapping.drop_item(ref)
            for lib in libraries:
                self._mapping.clear_progress(connection_id, lib)
                self._mapping.clear_watermark(connection_id, lib)
        return len(chunk) - len(gone)

    def _skip_music(self) -> None:
        self._music_kept += 1
        if not self._music_told:
            self._music_told = True
            LOG.info("music database not usable: mapped music rows are left as they are")

    def remove_rows(self, connection_id: str) -> bool:
        """The first half of removing a connection: its rows in Kodi and its mapped items.
        The service removes the connection itself (mapping, logout, secrets) only once it
        has checked that the stored connection is still the one that leaves. False: stopped
        before a chunk, the connection must stay leaving."""
        removed = self.rebuild(connection_id)
        if removed.rows > 0:    # a leaving key that stays rescans nothing
            self._signal.batch_written()
        return removed.done

    def remove_orphans(self, known: Set[str]) -> Removed:
        """What connections no longer stored left behind (service start). Kodi rows under
        our prefix whose connection id is not ``known`` go, then that connection's mapping
        rows and secrets (only once every row is gone). Returns the Kodi rows this call
        removed and whether it got to the end.

        Only rows under our prefix are touched, and only of ids this profile once knew: a
        profile sharing Kodi's video database writes the same prefix (M6). The rows are
        read outside a write transaction; each chunk checks them again.
        """
        # stored now too: a direct caller must not take a stored connection's rows
        keep = known | self._stored()
        rows: List[Tuple[str, KodiRef]] = []
        with self._store.reading() as reader:
            ids = reader.own_connection_ids()
            orphans = self._orphans(ids, keep)
            for cid in orphans:
                found = sorted(reader.own_rows(cid),
                               key=lambda k: removal_rank(k.kodi_type))
                rows.extend((cid, kref) for kref in found)
            strangers = {cid: len(reader.own_rows(cid)) for cid in ids
                         if cid not in keep and cid not in orphans}
        self._note_strangers(strangers)
        removed: Dict[str, int] = {}
        try:
            for chunk in _chunks(rows, self._chunk):
                if not self._go_on():
                    self._orphans_removed(removed)
                    return Removed(sum(removed.values()), False)
                self._remove_orphan_rows(chunk, removed)
        except Exception:
            if removed:     # the chunks committed leave Kodi's views
                for cid, count in sorted(removed.items()):
                    LOG.info("connection %s no longer exists: %d rows removed", cid, count)
                self._signal_quietly()
            raise
        self._orphans_removed(removed)
        # R9: the mapping is written only after the Kodi commit.
        orphans = self._orphans(self._mapping.orphan_connection_ids(), keep)
        if orphans:
            with self._mapping.batch():
                for cid in orphans:
                    self._mapping.remove_connection(cid)
        # ids first, then the stored connections: a setup stores the connection before its
        # secrets, so a token saved in between belongs to a connection read here
        ids = self._secrets.ids()
        for cid in self._orphans(ids, known | self._stored()):
            self._secrets.forget(cid)
        return Removed(sum(removed.values()), True)

    def _note_strangers(self, found: Dict[str, int]) -> None:
        """STRANGERS_KEY after the Kodi read, outside any Kodi transaction (R9); written
        only when it changes. A failing write costs the root entry, not the removal."""
        value = _strangers_value({cid: n for cid, n in found.items() if n})
        try:
            if value == (self._mapping.meta_get(STRANGERS_KEY) or ""):
                return
            with self._mapping.batch():
                if value:
                    self._mapping.meta_set(STRANGERS_KEY, value)
                else:
                    self._mapping.meta_delete(STRANGERS_KEY)
        except Exception as exc:
            LOG.warning("rows of connections never known not noted: %s", exc)

    def _remove_orphan_rows(self, chunk: Sequence[Tuple[str, KodiRef]],
                            removed: Dict[str, int]) -> None:
        with self._store.transaction() as tx:
            for cid, kref in chunk:
                try:
                    with tx.item("%s %d" % (kref.kodi_type, kref.kodi_id)):
                        if not tx.exists(kref):     # gone since it was read
                            continue
                        tx.remove(kref)
                except MusicUnavailable:
                    self._skip_music()
                    continue
                except ItemError as error:
                    LOG.warning("orphan %s %d not removed: %s", kref.kodi_type,
                                kref.kodi_id, error)
                    continue
                removed[cid] = removed.get(cid, 0) + 1

    def _orphans_removed(self, removed: Dict[str, int]) -> None:
        for cid, count in sorted(removed.items()):
            LOG.info("connection %s no longer exists: %d rows removed", cid, count)
        if removed:
            self._signal.batch_written()

    def _signal_quietly(self) -> None:
        """The signal on the way out of an error: its own failure must not hide that one."""
        try:
            self._signal.batch_written()
        except Exception:
            LOG.exception("signal after a cut removal failed")

    def _orphans(self, ids: Sequence[str], keep: Set[str]) -> List[str]:
        """The connection ids of ``ids`` that no longer exist and that this profile once
        knew: the one place that decides."""
        gone = [cid for cid in ids if cid not in keep]
        if not gone:
            return gone
        once = self._once_known()
        for cid in gone:
            if cid not in once and cid not in self._strangers:
                self._strangers.add(cid)
                LOG.info("rows of connection %s are left: this profile never knew it", cid)
        return [cid for cid in gone if cid in once]

    def _once_known(self) -> Set[str]:
        """Ids in KNOWN_KEY, or still named by this profile's mapping rows or secrets."""
        known = {cid for cid in (self._mapping.meta_get(KNOWN_KEY) or "").split(",") if cid}
        return known | set(self._mapping.orphan_connection_ids()) | set(self._secrets.ids())

    def _stored(self) -> Set[str]:
        return {c.id for c in self._mapping.connections()}

    def _libraries(self, connection_id: str, library_id: Optional[str]) -> List[str]:
        if library_id is not None:
            return [library_id]
        libs = {c.library_id for c in self._mapping.choices()
                if c.connection_id == connection_id}
        return sorted(libs)


def _chunks(rows: Sequence, size: int) -> List[Sequence]:
    return [rows[start:start + size] for start in range(0, len(rows), size)]
