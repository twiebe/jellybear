"""Removing what jellyfin-kodi put into Kodi, in resumable chunks (R-M6).

There is no work list: each run reads jellyfin-kodi's live mapping and the store skips rows
that are gone or fail the identity check, so a resumed run only does the rest. The meta key
holds ``due`` while a run is wanted or unfinished, ``done:<fingerprint>`` after a full
run and ``kept:<fingerprint>`` after a full run in which rows failed; a mapping that
changes afterwards (new fingerprint) makes the move pending again.
"""
from __future__ import annotations

from typing import Callable, List, NamedTuple, Sequence, Tuple

from .. import log
from ..domain.errors import ItemError, MusicUnavailable
from ..domain.jellyfin_kodi import JfkMissing, JfkRow, JfkUnreadable
from ..ports.jellyfin_kodi import JfkSource
from ..ports.kodi_signal import KodiSignal
from ..ports.library_store import LibraryStore
from ..ports.mapping_store import MappingStore

LOG = log.get("app.jellyfin_kodi_move")

# Off (owner, 2026-12-01): jellyfin-kodi's DB format will change.
# Preconditions to re-enable: docs/design.md, Schritt 4.
MOVE_ENABLED = False

MOVE_KEY = "jellyfin_kodi.move"
OFFERED_KEY = "jellyfin_kodi.offered"
CHUNK = 200     # mapping rows per Kodi transaction

DUE = "due"
DONE = "done:"
KEPT = "kept:"     # a full run left failed rows: still offered, no automatic retry


class Moved(NamedTuple):
    removed: int        # jellyfin-kodi's media rows this call removed
    shared: int         # shared rows (actors, genres, sets, albums, ...) that went with them
    kept: int           # rows whose removal failed (ItemError); the key becomes kept:, the
                        # move stays offered and a run started by hand tries them again
    done: bool          # False: stopped before a chunk or unreadable, the key stays due
    unreadable: bool    # jellyfin.db could not be read; nothing was touched
    gone: bool = False  # jellyfin-kodi is gone (no add-on, no jellyfin.db): key cleared,
                        # nothing to tell
    no_music: int = 0   # of ``kept``: music rows left for want of a usable music library


class MoveService:
    def __init__(self, store: LibraryStore, source: JfkSource, mapping: MappingStore,
                 signal: KodiSignal, go_on: Callable[[], bool] = lambda: True,
                 chunk: int = CHUNK, sync_on: Callable[[], bool] = lambda: True,
                 syncing: Callable[[], bool] = lambda: True) -> None:
        """``go_on`` is asked before each chunk: False (Kodi quits, playback started) stops.
        ``sync_on``: False while the service runs without sync (it cannot remove anything).
        ``syncing``: False while no library of a staying connection is on Sync: the removal
        is then not offered, as nothing of Jellybear's would replace the rows."""
        self._store = store
        self._source = source
        self._mapping = mapping
        self._signal = signal
        self._go_on = go_on
        self._chunk = max(1, chunk)
        self._sync_on = sync_on
        self._syncing = syncing

    def pending(self) -> bool:
        """jellyfin-kodi is there, its current mapping has not been moved yet and the sync
        is on. A locked or malformed jellyfin.db counts as pending: the run reports it. No
        jellyfin.db (installed, never synced) is nothing to remove."""
        if not self._sync_on() or not self._source.found():
            return False
        try:
            fingerprint = self._source.fingerprint()
        except JfkMissing:
            return False
        except JfkUnreadable:
            return True
        return self._mapping.meta_get(MOVE_KEY) != DONE + fingerprint

    def request(self) -> None:
        self._mapping.meta_set(MOVE_KEY, DUE)

    def due(self) -> bool:
        return self._mapping.meta_get(MOVE_KEY) == DUE

    def should_offer(self) -> bool:
        return (self._mapping.meta_get(OFFERED_KEY) is None and self.pending()
                and self._syncing())

    def mark_offered(self) -> None:
        self._mapping.meta_set(OFFERED_KEY, "1")

    def run(self) -> Moved:
        """Remove jellyfin-kodi's rows chunk by chunk. After the last chunk the key becomes
        ``done:`` (or ``kept:`` when rows failed); a stop or StoreBusy leave it as it was, an
        unreadable or gone source deletes it."""
        if not self._source.found():
            LOG.info("jellyfin-kodi is gone, nothing to remove")
            self._mapping.meta_delete(MOVE_KEY)
            return Moved(0, 0, 0, False, False, gone=True)
        try:
            # before the rows: a mapping changed in between makes the next check pending
            fingerprint = self._source.fingerprint()
            rows = self._source.rows()
        except JfkMissing:
            LOG.info("jellyfin-kodi has no jellyfin.db, nothing to remove")
            self._mapping.meta_delete(MOVE_KEY)
            return Moved(0, 0, 0, False, False, gone=True)
        except JfkUnreadable as error:
            LOG.warning("jellyfin-kodi's mapping not readable: %s", error)
            # not due any more: no retry and notice at every start; pending() keeps the
            # root entry for a retry by hand
            self._mapping.meta_delete(MOVE_KEY)
            return Moved(0, 0, 0, False, True)
        direct = self._source.direct_paths()
        removed = shared = kept = no_music = 0
        try:
            for chunk in _chunks(rows, self._chunk):
                if not self._go_on():
                    LOG.info("jellyfin-kodi move stopped: %d rows removed, %d shared, "
                             "%d kept", removed, shared, kept)
                    if removed or shared:
                        self._signal.batch_written()
                    return Moved(removed, shared, kept, False, False, no_music=no_music)
                gone, swept, failed, silent = self._remove_chunk(chunk, direct)
                removed += gone
                shared += swept
                kept += failed
                no_music += silent
        except Exception:
            if removed or shared:   # e.g. a busy Kodi DB: the chunks committed leave views
                self._signal_quietly()
            raise
        if removed or shared:
            self._signal.batch_written()
        # R9: the mapping is written only after the Kodi commit.
        self._mapping.meta_set(MOVE_KEY, (KEPT if kept else DONE) + fingerprint)
        if kept:
            LOG.warning("jellyfin-kodi move: %d rows could not be removed", kept)
        LOG.info("jellyfin-kodi move done: %d rows removed, %d shared, %d kept", removed,
                 shared, kept)
        return Moved(removed, shared, kept, True, False, no_music=no_music)

    def _remove_chunk(self, chunk: Sequence[JfkRow], direct: bool) -> Tuple[int, int, int, int]:
        """One Kodi transaction: the chunk's rows, then the shared rows they left unlinked.
        Returns (removed, shared, kept, of those kept the music rows without a music
        library); counted only once the transaction committed."""
        removed = kept = no_music = 0
        with self._store.transaction() as tx:
            for row in chunk:
                try:
                    with tx.item("jellyfin-kodi %s %d" % (row.media_type, row.kodi_id)):
                        if tx.remove_jellyfin_kodi(row, direct):
                            removed += 1
                except ItemError as error:
                    if isinstance(error, MusicUnavailable):
                        no_music += 1
                    LOG.warning("jellyfin-kodi %s %d (%s) not removed: %s", row.media_type,
                                row.kodi_id, row.jellyfin_id, error)
                    kept += 1
            shared = tx.sweep_jellyfin_kodi()
        return removed, shared, kept, no_music

    def _signal_quietly(self) -> None:
        """The signal on the way out of an error: its own failure must not hide that one."""
        try:
            self._signal.batch_written()
        except Exception:
            LOG.exception("signal after a cut jellyfin-kodi move failed")


def _chunks(rows: Sequence[JfkRow], size: int) -> List[Sequence[JfkRow]]:
    return [rows[start:start + size] for start in range(0, len(rows), size)]
