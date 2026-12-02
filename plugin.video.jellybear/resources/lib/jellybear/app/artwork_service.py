"""Rewrites the artwork sizes in our Kodi rows after the GUI resolution changed (design 7.7),
and Kodi's certificate option after a connection's certificate check changed.

One page of mapped items per step, then one page of actors per step, in idle time. The
position lives in ``meta`` so a restart resumes. Only rows of our own media and actors
created by us change.
"""
from __future__ import annotations

import hashlib
from typing import Callable, Dict, Optional, Tuple

from .. import log
from ..domain import gate
from ..domain.errors import ItemError, MusicUnavailable
from ..domain.gate import KodiState
from ..domain.music import kodi_db_of

LOG = log.get("artwork")

ART_KEY = "art_key"
CURSOR_KEY = "art_key.cursor"       # "connection id/item id" of the last item done
ACTORS_KEY = "art_key.actors"       # set once the items are done: the actor id done up to
TARGET_KEY = "art_key.target"       # the key a run in progress works towards
MUSIC_KEY = "art_key.music"         # set once a run skipped music rows (no music DB), so a
                                    # restart in the middle of that run does not forget it


def _split(cursor: str) -> Tuple[str, str]:
    cid, _, item_id = cursor.partition("/")
    return (cid, item_id) if item_id else ("", "")


def _prefix(server_url: str) -> str:
    return server_url.rstrip("/") + "/"


class ArtworkService:
    def __init__(self, store, mapping, art, state: Callable[[], KodiState],
                 batch: int = 100) -> None:
        self._store = store
        self._mapping = mapping
        self._art = art
        self._state = state
        self._batch = batch
        self._settled: Optional[str] = None     # the key known to be stored, no run open
        self._music_told = False                # no music DB: told once per run
        self._music_open = False                # music rows skipped in the run in progress

    def _checks(self) -> Dict[str, bool]:
        """Server URL prefix -> whether Kodi checks its certificate. One stored connection
        that skips the check is enough: Kodi opens the same URLs for all of them."""
        checks: Dict[str, bool] = {}
        for conn in self._mapping.connections():
            prefix = _prefix(conn.server_url)
            checks[prefix] = checks.get(prefix, True) and conn.verify_tls
        return checks

    def _key(self, checks: Dict[str, bool]) -> str:
        """The sizes, and the servers whose certificate is not checked. Without such a
        server the key is the sizes alone, as v0.2 stored it."""
        unchecked = sorted(p for p, check in checks.items() if not check)
        if not unchecked:
            return self._art.key()
        digest = hashlib.sha1("\n".join(unchecked).encode("utf-8")).hexdigest()[:8]
        return "%s-nv%s" % (self._art.key(), digest)

    def due(self) -> bool:
        """The stored key differs from the current one, or a run towards another key is
        open (pages already carry its sizes). The first start only stores the key."""
        key = self._key(self._checks())
        if self._settled == key:
            return False
        stored = self._mapping.meta_get(ART_KEY)
        if stored is None:
            self._mapping.meta_set(ART_KEY, key)
            stored = key
        target = self._mapping.meta_get(TARGET_KEY)
        if stored == key and not (target and target != key):
            self._settled = key
            return False
        return True

    def step(self) -> bool:
        """Rewrite the next page. True when the whole run is done (key stored)."""
        if not gate.is_idle(self._state()):
            return False
        checks = self._checks()
        key = self._key(checks)
        widths = self._art.widths()

        def verify_of(url: str) -> Optional[bool]:
            for prefix, check in checks.items():
                if url.startswith(prefix):
                    return check
            return None
        target = self._mapping.meta_get(TARGET_KEY)
        cursor = self._mapping.meta_get(CURSOR_KEY) or ""
        actors = self._mapping.meta_get(ACTORS_KEY) or None
        if target and target != key:        # the resolution changed again: start over
            cursor, actors = "", None
        self._settled = None
        changed = 0
        page = []
        next_actor: Optional[int] = None
        with self._store.transaction() as txn:
            if actors is None:
                page = self._mapping.items_after(_split(cursor), self._batch)
            # the routed store switches DB at most once: video rows and actors (video), then
            # music rows; the cursor stays the page's last item in mapping order
            video = [entry for entry in page if kodi_db_of(entry[1].kodi_type) == "video"]
            music = [entry for entry in page if kodi_db_of(entry[1].kodi_type) != "video"]
            changed += self._rewrite(txn, video, widths, verify_of)
            if actors is not None or len(page) < self._batch:
                n, next_actor = txn.rewrite_actor_art(widths, int(actors or 0), self._batch,
                                                      verify_of)
                changed += n
            changed += self._rewrite(txn, music, widths, verify_of, self._skipped)
        # the mapping is written after the Kodi commit (R9); a crash in between repeats a page
        done = False
        with self._mapping.batch():
            if actors is None and len(page) >= self._batch:
                last = page[-1][0]
                self._mapping.meta_set(CURSOR_KEY, "%s/%s" % (last.connection_id, last.item_id))
            elif next_actor is not None:
                self._mapping.meta_set(CURSOR_KEY, "")
                self._mapping.meta_set(ACTORS_KEY, str(next_actor))
            elif self._music_open or self._mapping.meta_get(MUSIC_KEY):
                # music rows were skipped: the old key stays, the next start redoes the run
                # (a run towards the same key finds the music rows again)
                self._mapping.meta_set(CURSOR_KEY, "")
                self._mapping.meta_set(ACTORS_KEY, "")
                self._mapping.meta_set(TARGET_KEY, "")
                self._mapping.meta_set(MUSIC_KEY, "")
                LOG.info("artwork %s done without music, music art waits for the music db",
                         key)
                done = True
            else:
                self._mapping.meta_set(ART_KEY, key)
                self._mapping.meta_set(CURSOR_KEY, "")
                self._mapping.meta_set(ACTORS_KEY, "")
                self._mapping.meta_set(TARGET_KEY, "")
                LOG.info("artwork now %s", key)
                done = True
            if not done:
                self._mapping.meta_set(TARGET_KEY, key)
                if self._music_open:
                    self._mapping.meta_set(MUSIC_KEY, "1")
        if done:                # settled only once the batch committed
            self._settled = key     # also without music: no second run before a restart
            self._music_open = False
        return done

    def _skipped(self) -> None:
        self._music_open = True
        if not self._music_told:
            self._music_told = True
            LOG.info("music database not usable: music art is redone once it is back")

    @staticmethod
    def _rewrite(txn, entries, widths: Dict[str, int],
                 verify_of: Callable[[str], Optional[bool]],
                 on_music_skipped: Callable[[], None] = lambda: None) -> int:
        changed = 0
        for ref, kref in entries:
            try:
                with txn.item(ref.item_id):
                    changed += txn.rewrite_art(kref, widths, verify_of)
            except MusicUnavailable:
                on_music_skipped()
            except ItemError as exc:
                LOG.warning("art of %s not rewritten: %s", ref.item_id, exc)
        return changed
