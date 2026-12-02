"""KodiMusicStore: writes Jellybear artists, albums and songs into Kodi's MyMusic DB.

The MyMusic counterpart of KodiVideoStore (same transactions, savepoints, retries and
StoreBusy, same attached jellybear.db). Coexistence:
- artists and genres are shared rows (SharedRows, marked under kodi_db 'music'); a foreign
  artist is linked by name and never written, its biography and art stay (M1);
- an album row is ours only while its mark "{connection_id}/{strAlbum}" matches the row
  (``album``, or ``single`` for the album of a song without one, M3); a foreign album is
  never used;
- a song is ours by its file: our path PLAY_PREFIX + connection id + "/" (exact strPath)
  and strFileName = its item id. Path rows are looked up only under our prefix;
- a MusicBrainz id is written only while no other row holds it under Kodi's unique index
  (M4); role rows are never read or written (idRole = Kodi's ROLE_ARTIST).

Removal deletes only those rows: a song by its file, an album by its mark (Kodi's
tgrDeleteAlbum takes every song on it, so an album with a foreign song on it stays), an
artist or genre only through the M2 release. Path rows go with their last song.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import (Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence,
                    Set, Tuple)

from ... import log
from ...domain import dates
from ...domain.errors import ItemError
from ...domain.jellyfin_kodi import JfkRow
from ...domain.model import ItemKind, ItemRef, KodiRef, UserData, removal_rank
from ...domain.music import MusicItem
from ...ports.library_store import VerifyOf
from ..jellyfin.artwork import KIND_OF_ART
from . import jfk_music
from . import sql_music as M
from .schema_music import MusicSchemaProfile
from .shared_rows import SharedRows
from .writer_common import (
    CACHE_KIB, CID, RetryingCursor, RetryPolicy, SavepointTxn, joined, play_url, resize_art,
    sleep_wait, unique,
)

LOG = log.get("kodi_db.music_writer")

_ALBUM = "album"     # mark table of an album item's row
_SINGLE = "single"   # mark table of the album row of a song without an album (M3)


def _unique_ids(ids: Iterable[int]) -> List[int]:
    out: List[int] = []
    for row_id in ids:
        if row_id not in out:
            out.append(row_id)
    return out


def _release_date(item: MusicItem) -> Optional[str]:
    return item.release_date or (str(item.year) if item.year else None)


def _song_path(item: MusicItem) -> str:
    return M.PLAY_PREFIX + item.ref.connection_id + "/"


def _album_mark(connection_id: str, title: str) -> str:
    return "%s/%s" % (connection_id, title)


def _times_played(ud: UserData) -> int:
    # as the video play count: a played item counts at least once
    return max(ud.play_count, 1) if ud.played else 0


def _mark_owner(name: str, title: str) -> Optional[str]:
    """The connection id of an album mark ``name`` while the row carries ``title``."""
    suffix = "/" + title
    if not name.endswith(suffix):
        return None
    cid = name[:-len(suffix)]
    return cid if cid and "/" not in cid else None


def _path_owner(path: Optional[str]) -> Optional[str]:
    """The connection id of our song path PLAY_PREFIX + id + "/" (exact prefix)."""
    if not path or not path.startswith(M.PLAY_PREFIX) or not path.endswith("/"):
        return None
    cid = path[len(M.PLAY_PREFIX):-1]
    return cid if cid and "/" not in cid else None


def _song_row_owner(kref: KodiRef, id_path: Any, str_path: Optional[str],
                    file_name: Optional[str], url: Optional[str]) -> Optional[str]:
    """The connection id of our song row (idPath, strPath, strFileName) of ``kref``: its
    path is ours and is ``kref.path_id`` when the ref names one; with ``url``, path and
    file name are that URL."""
    if kref.path_id is not None and id_path != kref.path_id:
        return None
    cid = _path_owner(str_path)
    if cid is None:
        return None
    if url is not None and (str_path or "") + (file_name or "") != url:
        return None
    return cid


def _marks_owner(title: Optional[str], marks: Iterable[Optional[str]]) -> Optional[str]:
    """The connection id of the first of an album row's ``marks`` (album, single; None
    without one) that names its ``title``."""
    for name in marks:
        cid = None if name is None else _mark_owner(name or "", title or "")
        if cid is not None:
            return cid
    return None


# kodi type -> the statement that reads a connection's mapped rows of it (drift repair)
_MAPPED_ROWS = {"song": M.GET_MAPPED_SONGS, "album": M.GET_MAPPED_ALBUMS,
                "artist": M.GET_MAPPED_ARTISTS_THERE}
# kodi type -> the statement that reads a connection's mapped rows Kodi cannot open
_UNLINKED_ROWS = {"song": M.GET_UNLINKED_SONGS, "album": M.GET_UNLINKED_ALBUMS}


class KodiMusicStore:
    def __init__(self, conn: sqlite3.Connection, profile: MusicSchemaProfile, jellybear_db: str,
                 retry: RetryPolicy = RetryPolicy(attempts=20, wait_s=0.5),
                 wait: Callable[[float], bool] = sleep_wait) -> None:
        conn.isolation_level = None  # explicit transactions only
        # the retry policy alone bounds the wait for a lock (see KodiVideoStore)
        conn.execute("PRAGMA busy_timeout = 0")
        conn.execute("PRAGMA cache_size = -%d" % CACHE_KIB)
        self._conn = conn
        self._profile = profile
        self._cur = RetryingCursor(conn, retry, wait, db=M.MUSIC_DB)
        attached = [r[1] for r in conn.execute("PRAGMA database_list")]
        if "jb" not in attached:
            self._cur.execute("ATTACH DATABASE ? AS jb", (jellybear_db,))

    @contextmanager
    def transaction(self) -> Iterator["_MusicTxn"]:
        self._cur.execute("BEGIN IMMEDIATE")
        try:
            yield _MusicTxn(self._conn, self._cur, self._profile)
            self._cur.execute("COMMIT")
        except BaseException:
            self._rollback()
            raise

    @contextmanager
    def reading(self) -> Iterator["_MusicReader"]:
        # autocommit: each statement takes SQLite's shared lock only while it runs
        yield _MusicReader(_MusicTxn(self._conn, self._cur, self._profile))

    def _rollback(self) -> None:
        if not self._conn.in_transaction:
            return
        try:
            self._conn.execute("ROLLBACK")
        except sqlite3.Error as exc:  # keep the original error
            LOG.warning("rollback failed: %s", exc)


class _MusicReader:
    """The read-only part of _MusicTxn; nothing here writes."""

    def __init__(self, txn: "_MusicTxn") -> None:
        self._txn = txn

    def exists(self, kref: KodiRef, of: Optional[ItemRef] = None) -> bool:
        return self._txn.exists(kref, of)

    def existing(self, connection_id: str, items: Mapping[str, KodiRef]) -> Set[str]:
        return self._txn.existing(connection_id, items)

    def unlinked(self, connection_id: str, items: Mapping[str, KodiRef]) -> Set[str]:
        return self._txn.unlinked(connection_id, items)

    def own_rows(self, connection_id: str) -> List[KodiRef]:
        return self._txn.own_rows(connection_id)

    def own_connection_ids(self) -> List[str]:
        return self._txn.own_connection_ids()


class _MusicTxn(SavepointTxn):
    _SAVEPOINT = "jb_music_item"

    def __init__(self, conn: sqlite3.Connection, cur: RetryingCursor,
                 profile: MusicSchemaProfile) -> None:
        self._conn = conn
        self._cur = cur
        self._profile = profile
        self._shared = SharedRows(cur, M.MUSIC_TABLES, M.MUSIC_MARKS)
        # album rows written in this transaction: their mappings are not written yet
        self._albums: Set[int] = set()
        # album rows a song moved off or was removed from in this transaction (left_albums)
        self._left: Set[int] = set()
        # artist row -> artist items removed in this transaction: their mapping rows are
        # still there (R9), so they do not hold the row
        self._artists_removed: Dict[int, int] = {}
        self._jfk = jfk_music.Candidates()

    def _forget(self) -> None:
        super()._forget()
        self._artists_removed.clear()  # undercounted at worst: a row stays, never one held

    # LibraryTxn

    def upsert(self, item: MusicItem, existing: Optional[KodiRef],
               parent: Optional[KodiRef] = None, *,
               members: Sequence[KodiRef] = ()) -> KodiRef:
        if item.kind is ItemKind.MUSIC_ARTIST:
            return self._upsert_artist(item, existing)
        if item.kind is ItemKind.MUSIC_ALBUM:
            return self._upsert_album(item, existing)
        if item.kind is ItemKind.AUDIO:
            return self._upsert_song(item, existing, parent)
        raise ItemError("not supported: %s" % item.kind.value)

    def remove(self, kref: KodiRef, *, children: Sequence[KodiRef] = (),
               of: Optional[ItemRef] = None) -> List[KodiRef]:
        """Remove ``children``, then ``kref``; a row that is not ours, or gone, stays as it
        is; a song only when it plays the URL of ``of`` (if given). Returns the songs an
        album took along (extras the caller maps back)."""
        removers = {"song": self._remove_song, "album": self._remove_album,
                    "artist": self._remove_artist}
        remover = removers.get(kref.kodi_type)
        if remover is None:
            raise ItemError("not supported: %s" % kref.kodi_type)
        extra: List[KodiRef] = []
        for child in sorted(children, key=lambda c: removal_rank(c.kodi_type)):
            extra.extend(self.remove(child))
        extra.extend(self._remove_song(kref, of) if kref.kodi_type == "song" else remover(kref))
        return extra

    def remove_jellyfin_kodi(self, row: JfkRow, direct_paths: bool) -> bool:
        return jfk_music.remove(self._cur, row, direct_paths, self._jfk)

    def sweep_jellyfin_kodi(self) -> int:
        gone = jfk_music.sweep(self._cur, self._jfk, self.item)
        self._shared.forget()  # artist and genre rows went outside SharedRows
        return gone

    def exists(self, kref: KodiRef, of: Optional[ItemRef] = None) -> bool:
        """Our song (on our path; with ``of``, playing that item's URL), our album (mark
        valid) or an artist row, ours or not."""
        if kref.kodi_type == "song":
            return self._song_of(kref, of) is not None
        if kref.kodi_type == "album":
            return self._album_owner(kref.kodi_id) is not None
        if kref.kodi_type == "artist":
            return self._cur.execute(M.GET_ARTIST_NAME, (kref.kodi_id,)).fetchone() is not None
        return False

    def existing(self, connection_id: str, items: Mapping[str, KodiRef]) -> Set[str]:
        """The item ids of ``items`` (item id -> its mapped row) for which
        ``exists(kref, ItemRef(connection_id, item_id))`` holds: one statement per type,
        joined with the attached mapping (drift repair)."""
        by_type: Dict[str, Dict[str, KodiRef]] = {}
        for item_id, kref in items.items():
            by_type.setdefault(kref.kodi_type, {})[item_id] = kref
        found: Set[str] = set()
        for kodi_type, refs in by_type.items():
            sql = _MAPPED_ROWS.get(kodi_type)
            if sql is None:
                continue
            for row in self._cur.execute(sql, (connection_id, M.MUSIC_DB)).fetchall():
                kref = refs.get(row[0])
                if kref is None or kref.kodi_id != row[1]:
                    continue
                if kodi_type == "song":
                    ours = _song_row_owner(kref, row[3], row[4], row[5], play_url(
                        ItemRef(connection_id, row[0]), "song")) is not None
                elif kodi_type == "album":
                    ours = _marks_owner(row[2], row[3:5]) is not None
                else:   # an artist row, ours or not
                    ours = True
                if ours:
                    found.add(row[0])
        return found

    def unlinked(self, connection_id: str, items: Mapping[str, KodiRef]) -> Set[str]:
        """The item ids of ``items`` (item id -> its mapped row) whose album has no
        album_artist row or no song, or whose song has no song_artist row: Kodi's GetAlbum
        fails on them and the album's info waits for ever. One statement per type (drift
        repair); another add-on that deletes an artist row we link takes our links along
        (Kodi's trigger)."""
        types = {kref.kodi_type for kref in items.values()}
        # without Kodi's [Missing Tag] row an item without artists has no link to write:
        # rewriting it would not help, at every start
        no_tag = self._missing_tag() is None
        found: Set[str] = set()
        for kodi_type, sql in sorted(_UNLINKED_ROWS.items()):
            if kodi_type not in types:
                continue
            for item_id, kodi_id, artists, has_song in self._cur.execute(
                    sql, (connection_id, M.MUSIC_DB)).fetchall():
                kref = items.get(item_id)
                if (kref is None or kref.kodi_type != kodi_type
                        or kref.kodi_id != kodi_id):
                    continue
                if no_tag and not artists and has_song:
                    continue
                found.add(item_id)
        return found

    def left_albums(self) -> List[KodiRef]:
        """Our albums (not singles) a song of this transaction moved off or was removed
        from, that are now without a song; the record is cleared."""
        left, self._left = sorted(self._left), set()
        out: List[KodiRef] = []
        for album_id in left:
            owner = self._album_owner(album_id)
            kref = KodiRef("album", album_id, None, None)
            if owner is not None and owner[0] == _ALBUM and self.empty_album(kref):
                out.append(kref)
        return out

    def empty_album(self, kref: KodiRef) -> bool:
        """``kref`` is an album row without a song."""
        return (kref.kodi_type == "album" and self._cur.execute(
            M.GET_ALBUM_HAS_SONGS, (kref.kodi_id,)).fetchone() is None)

    def own_rows(self, connection_id: str) -> List[KodiRef]:
        """The songs on the connection's path, then its albums (not one with a foreign song
        on it) and its singles left without a song (a single is never mapped and goes with
        its last song), then the artist rows of ours its artist items map to. Other artists
        are shared rows and never listed."""
        out = [KodiRef("song", int(r[0]), None, int(r[1])) for r in self._cur.execute(
            M.GET_PATH_SONGS, (M.PLAY_PREFIX + connection_id + "/",)).fetchall()]
        head = connection_id + "/"
        for row_id, name, title in self._cur.execute(M.GET_ALBUM_MARKS_OF, (
                M.MUSIC_DB, _ALBUM, _SINGLE, _SINGLE, len(head), head,
                len(M.PLAY_PREFIX), M.PLAY_PREFIX)).fetchall():
            if _mark_owner(name or "", title or "") == connection_id:
                out.append(KodiRef("album", int(row_id), None, None))
        for (artist_id,) in self._cur.execute(M.GET_MAPPED_ARTISTS_OF, (
                connection_id, M.MUSIC_DB)).fetchall():
            if self._shared.is_ours("artist", artist_id):
                out.append(KodiRef("artist", int(artist_id), None, None))
        return out

    def own_connection_ids(self) -> List[str]:
        """Connection ids of our song paths, valid album marks and the artist items mapped
        to artist rows of ours (what own_rows lists); ids that are not 32 hex digits are
        left out."""
        found = set()
        for (path,) in self._cur.execute(M.GET_OUR_PATHS, ()).fetchall():
            cid = _path_owner(path)  # LIKE ignores ASCII case: only the exact prefix
            if cid is not None:
                found.add(cid)
        for _row_id, name, title in self._cur.execute(M.GET_ALBUM_MARKS, (
                M.MUSIC_DB, _ALBUM, _SINGLE, _SINGLE, len(M.PLAY_PREFIX),
                M.PLAY_PREFIX)).fetchall():
            cid = _mark_owner(name or "", title or "")
            if cid is not None:
                found.add(cid)
        for cid, artist_id in self._cur.execute(M.GET_MAPPED_ARTISTS, (M.MUSIC_DB,)).fetchall():
            if cid not in found and self._shared.is_ours("artist", artist_id):
                found.add(cid)
        return sorted(cid for cid in found if CID.fullmatch(cid + "/"))

    def rewrite_art(self, kref: KodiRef, widths: Dict[str, int],
                    verify_of: Optional[VerifyOf] = None) -> int:
        """The art of our album or of an artist that is ours (the video writer's rules).
        Songs have no art of their own."""
        if kref.kodi_type == "album":
            ours = self._album_owner(kref.kodi_id) is not None
        elif kref.kodi_type == "artist":
            ours = self._shared.is_ours("artist", kref.kodi_id)
        else:
            return 0
        if not ours:
            return 0
        changed = 0
        for art_id, art_type, url in self._cur.execute(
                M.GET_ART_URLS, (kref.kodi_id, kref.kodi_type)).fetchall():
            changed += resize_art(self._cur, M.UPDATE_ART_URL, art_id, url, KIND_OF_ART.get(art_type), widths, verify_of)
        return changed

    def set_user_data(self, kref: KodiRef, ud: UserData) -> None:
        """Play count and last played of our song; artists and albums have none."""
        if kref.kodi_type != "song" or self._song_of(kref) is None:
            return
        self._cur.execute(M.UPDATE_SONG_PLAYED, (
            _times_played(ud), dates.to_kodi(ud.last_played), kref.kodi_id))

    # video only: nothing of these in the music DB

    def set_movie_parents(self, connection_id: str) -> int:
        return 0

    def own_set_members(self, kref: KodiRef, connection_id: str) -> List[KodiRef]:
        return []

    def rewrite_actor_art(self, widths: Dict[str, int], after: int = 0, limit: int = 100,
                          verify_of: Optional[VerifyOf] = None) -> Tuple[int, Optional[int]]:
        return 0, None

    # removal

    def _song_of(self, kref: KodiRef, of: Optional[ItemRef] = None
                 ) -> Optional[Tuple[Optional[int], int, str]]:
        """(idAlbum, idPath, connection id) if ``kref`` is our song: its path is ours and
        is ``kref.path_id`` when the ref names one; with ``of``, path and file name are
        that item's play URL."""
        if kref.kodi_type != "song":
            return None
        row = self._cur.execute(M.GET_SONG_PATH, (kref.kodi_id,)).fetchone()
        if row is None:
            return None
        cid = _song_row_owner(kref, row[1], row[2], None, None)
        if cid is None:
            return None
        if of is not None:
            named = self._cur.execute(M.GET_SONG, (kref.kodi_id,)).fetchone()
            if named is None or _song_row_owner(kref, row[1], named[2], named[1],
                                                play_url(of, "song")) is None:
                return None
        return (row[0], int(row[1]), cid)

    def _remove_song(self, kref: KodiRef, of: Optional[ItemRef] = None) -> List[KodiRef]:
        own = self._song_of(kref, of)
        if own is None:
            return []
        album_id, path_id, cid = own
        artists = [r[0] for r in self._cur.execute(M.GET_SONG_ARTISTS, (kref.kodi_id,))]
        genres = [r[0] for r in self._cur.execute(M.GET_SONG_GENRES, (kref.kodi_id,))]
        self._cur.execute(M.DELETE_SONG, (kref.kodi_id,))  # Kodi's trigger: links and art
        self._release("artist", _unique_ids(artists))
        self._release("genre", _unique_ids(genres))
        if album_id is not None:
            self._left.add(album_id)
            self._release_single(album_id, cid)
        self._release_path(path_id)
        return []

    def _remove_album(self, kref: KodiRef) -> List[KodiRef]:
        owner = self._album_owner(kref.kodi_id)
        if owner is None:
            return []
        table, _cid = owner
        album_id = kref.kodi_id
        songs = self._cur.execute(M.GET_ALBUM_SONGS, (album_id,)).fetchall()
        ours = [KodiRef("song", int(s), None, int(p)) for s, p, path in songs
                if _path_owner(path) is not None]
        artists = [r[0] for r in self._cur.execute(M.GET_ALBUM_ARTISTS, (album_id,))]
        if len(ours) < len(songs):
            # Kodi's trigger would take the foreign songs along: only ours go
            LOG.info("album %d: %d songs of another source on it, it stays",
                     album_id, len(songs) - len(ours))
            for song in ours:
                self._remove_song(song)
            self._release("artist", _unique_ids(artists))
            return ours
        genres: List[int] = []
        for song in ours:
            artists += [r[0] for r in self._cur.execute(M.GET_SONG_ARTISTS, (song.kodi_id,))]
            genres += [r[0] for r in self._cur.execute(M.GET_SONG_GENRES, (song.kodi_id,))]
        # Kodi's triggers: the songs with their links and art, album_artist, album art
        self._cur.execute(M.DELETE_ALBUM, (album_id,))
        self._unmark(table, album_id)
        self._albums.discard(album_id)
        self._release("artist", _unique_ids(artists))
        self._release("genre", _unique_ids(genres))
        for path_id in _unique_ids(s.path_id for s in ours):
            self._release_path(path_id)
        return ours

    def _remove_artist(self, kref: KodiRef) -> List[KodiRef]:
        """Release only (M2). The removed artist item's own mapping row is still there
        until after the commit (R9), so it does not hold the row. Nor do the other
        mapping rows of its connection (one sweep of a gone connection lists the row
        once), nor those of the artist items removed before it in this transaction. A
        mapping row of another connection does. Each artist item is removed once per
        transaction (the callers take distinct mapping rows)."""
        artist_id = kref.kodi_id
        removed = self._artists_removed.get(artist_id, 0) + 1
        self._artists_removed[artist_id] = removed
        mapped, connections = self._cur.execute(
            M.GET_ARTIST_MAPPINGS, (M.MUSIC_DB, artist_id)).fetchone()
        if ((connections <= 1 or mapped <= removed)
                and self._shared.is_ours("artist", artist_id)
                and not self._artist_linked(artist_id)):
            self._cur.execute(M.DELETE_ARTIST, (artist_id,))  # Kodi's trigger: art
            self._unmark("artist", artist_id)
            self._shared.forget()
            return []
        self._shared.release("artist", artist_id)  # a stale mark goes, the row stays
        return []

    def _artist_linked(self, artist_id: int) -> bool:
        for link_table, column in M.MUSIC_TABLES["artist"].links:
            sql = M.GET_SHARED_IN_USE.format(LinkTable=link_table, IdColumn=column)
            if self._cur.execute(sql, (artist_id,)).fetchone() is not None:
                return True
        return False

    def _release_path(self, path_id: int) -> None:
        """Our path row goes with its last song."""
        if self._cur.execute(M.GET_PATH_HAS_SONGS, (path_id,)).fetchone() is None:
            self._cur.execute(M.DELETE_PATH, (path_id,))

    def _album_owner(self, album_id: int) -> Optional[Tuple[str, str]]:
        """(mark table, connection id) of our album row: marked ``album`` or ``single``
        and still carrying the title the mark names."""
        row = self._cur.execute(M.GET_ALBUM_NAME, (album_id,)).fetchone()
        if row is None:
            return None
        for table in (_ALBUM, _SINGLE):
            mark = self._cur.execute(M.GET_SHARED_MARK, (M.MUSIC_DB, table, album_id)).fetchone()
            cid = None if mark is None else _marks_owner(row[0], (mark[0],))
            if cid is not None:
                return table, cid
        return None

    # marks of album rows

    def _mark(self, table: str, row_id: int, name: str) -> None:
        self._cur.execute(M.MARK_SHARED, (M.MUSIC_DB, table, row_id, name))

    def _unmark(self, table: str, row_id: int) -> None:
        self._cur.execute(M.UNMARK_SHARED, (M.MUSIC_DB, table, row_id))

    def _own_album(self, table: str, album_id: int, connection_id: str) -> bool:
        """The album row is marked ``table`` for ``connection_id`` and still has the title
        the mark names (Kodi reuses freed ids before MyMusic85)."""
        mark = self._cur.execute(M.GET_SHARED_MARK, (M.MUSIC_DB, table, album_id)).fetchone()
        if mark is None:
            return False
        row = self._cur.execute(M.GET_ALBUM_NAME, (album_id,)).fetchone()
        return row is not None and mark[0] == _album_mark(connection_id, row[0] or "")

    # M4

    def _free_mbid(self, item: MusicItem, kind: str, value: Optional[str], sql: str,
                   args: tuple) -> Optional[str]:
        """``value`` if no other row holds it under Kodi's unique index, else None."""
        if not value:
            return None
        if self._cur.execute(sql, (value,) + args).fetchone() is None:
            return value
        LOG.info("%s: MusicBrainz %s id %s is held by another row, left out",
                 item.ref.item_id, kind, value)
        return None

    # artists

    def _upsert_artist(self, item: MusicItem, existing: Optional[KodiRef]) -> KodiRef:
        if not item.title.strip():
            raise ItemError("%s: artist without a name" % item.ref.item_id)
        artist_id = self._shared.id_for("artist", item.title)
        if self._shared.is_ours("artist", artist_id):
            # a foreign artist keeps its own biography, ids and art (M1)
            mbid = self._free_mbid(item, "artist", item.musicbrainz.get("artist"),
                                   M.GET_ARTIST_MBID_TAKEN, (artist_id,))
            self._cur.execute(M.UPDATE_ARTIST, (
                item.sort_title or None, item.plot or None, joined(item.genres) or None,
                mbid, item.date_added or None, artist_id))
            self._write_art(artist_id, "artist", item.artwork)
        if (existing is not None and existing.kodi_type == "artist"
                and existing.kodi_id != artist_id):
            # renamed: the old row goes if ours and nothing holds it
            self._shared.release("artist", existing.kodi_id)
        return KodiRef("artist", artist_id, None, None)

    def _artist_ids(self, names: Iterable[str]) -> List[Tuple[int, str]]:
        """(idArtist, name) in order, one per artist row. No name: Kodi's [Missing Tag]
        row, as Kodi's scanner links it (none when the DB has no such row)."""
        out: List[Tuple[int, str]] = []
        for name in unique(names):
            artist_id = self._shared.id_for("artist", name)
            if all(artist_id != a for a, _ in out):
                out.append((artist_id, name))
        if not out:
            missing = self._missing_tag()
            if missing is not None:
                out.append((missing, M.MISSING_TAG))
        return out

    def _missing_tag(self) -> Optional[int]:
        """Kodi's [Missing Tag] artist row: linked, never written, marked or released."""
        row = self._cur.execute(M.GET_MISSING_TAG, (M.MISSING_TAG,)).fetchone()
        return None if row is None else int(row[0])

    def _release(self, table: str, ids: Iterable[int]) -> None:
        keep = self._missing_tag() if table == "artist" else None
        for row_id in ids:
            if row_id != keep:
                self._shared.release(table, row_id)

    # albums

    def _album_fields(self, item: MusicItem, album_id: Optional[int], title: str,
                      artists: Sequence[str], review: str, release_type: str) -> tuple:
        mbid = self._free_mbid(item, "album", item.musicbrainz.get("album"),
                               M.GET_ALBUM_MBID_TAKEN, (album_id,))
        return (title, joined(artists), joined(item.genres) or None, _release_date(item),
                review or None, release_type, mbid, item.musicbrainz.get("releasegroup") or None,
                item.rating or 0.0, item.date_added or None)

    def _write_album(self, item: MusicItem, album_id: Optional[int], table: str, title: str,
                     artists: Sequence[str], review: str, release_type: str) -> int:
        """Insert (``album_id`` None) or update our album row, mark it and link its artists."""
        fields = self._album_fields(item, album_id, title, artists, review, release_type)
        old: List[int] = []
        if album_id is None:
            album_id = int(self._cur.execute(M.ADD_ALBUM, fields).lastrowid)
        else:
            self._cur.execute(M.UPDATE_ALBUM, fields + (album_id,))
            old = [r[0] for r in self._cur.execute(M.GET_ALBUM_ARTISTS, (album_id,))]
            self._cur.execute(M.DELETE_ALBUM_ARTISTS, (album_id,))
        self._mark(table, album_id, _album_mark(item.ref.connection_id, title))
        for order, (artist_id, name) in enumerate(self._artist_ids(artists)):
            self._cur.execute(M.ADD_ALBUM_ARTIST, (artist_id, album_id, order, name))
        self._release("artist", old)
        return album_id

    def _upsert_album(self, item: MusicItem, existing: Optional[KodiRef]) -> KodiRef:
        album_id = None
        if existing is not None:
            if existing.kodi_type == "album" and self._own_album(
                    _ALBUM, existing.kodi_id, item.ref.connection_id):
                album_id = existing.kodi_id
            else:
                LOG.warning("%s: Kodi row %r is not ours any more, looking up its mark",
                            item.ref.item_id, existing)
        if album_id is None:
            album_id = self._unmapped_album(item)
        album_id = self._write_album(item, album_id, _ALBUM, item.title, item.artists,
                                     item.plot, "album")
        self._albums.add(album_id)
        self._write_art(album_id, "album", item.artwork)
        return KodiRef("album", album_id, None, None)

    def _unmapped_album(self, item: MusicItem) -> Optional[int]:
        """Our album of this title that no mapping row and no album of this transaction
        holds: written before, but its mapping was lost. Two same-title albums of one
        connection never share a row: the other one is mapped or written in this
        transaction."""
        cid = item.ref.connection_id
        title = item.title
        for (album_id,) in self._cur.execute(M.GET_UNMAPPED_ALBUMS, (
                title, None if title == "" else title, M.MUSIC_DB, _ALBUM,
                _album_mark(cid, title), M.MUSIC_DB)).fetchall():
            if album_id not in self._albums and self._own_album(_ALBUM, album_id, cid):
                return int(album_id)
        return None

    def _release_single(self, album_id: int, connection_id: str) -> None:
        """Our single goes with its last song (M3)."""
        if not self._own_album(_SINGLE, album_id, connection_id):
            return
        if self._cur.execute(M.GET_ALBUM_HAS_SONGS, (album_id,)).fetchone() is not None:
            return
        artists = [r[0] for r in self._cur.execute(M.GET_ALBUM_ARTISTS, (album_id,))]
        self._cur.execute(M.DELETE_ALBUM, (album_id,))  # Kodi's trigger: links and art
        self._unmark(_SINGLE, album_id)
        self._release("artist", artists)

    # songs

    def _our_path(self, path: str) -> int:
        row = self._cur.execute(M.GET_OUR_PATH, (path,)).fetchone()
        if row is not None:
            return int(row[0])
        return int(self._cur.execute(M.ADD_PATH, (path,)).lastrowid)

    def _own_song(self, kref: KodiRef, item: MusicItem) -> Optional[Tuple[Optional[int]]]:
        """(idAlbum,) if ``kref`` is our row of this item, else None."""
        if kref.kodi_type != "song":
            return None
        row = self._cur.execute(M.GET_SONG, (kref.kodi_id,)).fetchone()
        if row is None or row[1] != item.ref.item_id or row[2] != _song_path(item):
            return None
        return (row[0],)

    def _song_album(self, item: MusicItem, parent: Optional[KodiRef],
                    current: Optional[int]) -> Tuple[int, bool]:
        """(idAlbum, whether it is the song's single)."""
        cid = item.ref.connection_id
        if parent is not None:
            if parent.kodi_type != "album" or not self._own_album(_ALBUM, parent.kodi_id, cid):
                raise ItemError("%s: parent %r is not our album" % (item.ref.item_id, parent))
            return parent.kodi_id, False
        if item.album_id:
            raise ItemError("%s: album not synced: %s" % (item.ref.item_id, item.album_id))
        single = None
        if current is not None and self._own_album(_SINGLE, current, cid):
            single = current
        artists = item.album_artists or item.artists
        return self._write_album(item, single, _SINGLE, item.title, artists, "", "single"), True

    def _upsert_song(self, item: MusicItem, existing: Optional[KodiRef],
                     parent: Optional[KodiRef]) -> KodiRef:
        path_id = self._our_path(_song_path(item))
        song_id: Optional[int] = None
        own = None
        if existing is not None:
            own = self._own_song(existing, item)
            if own is not None:
                song_id = existing.kodi_id
            else:
                LOG.warning("%s: Kodi row %r is not ours any more, looking up the file",
                            item.ref.item_id, existing)
        if song_id is None:
            row = self._cur.execute(M.GET_SONG_BY_FILE, (path_id, item.ref.item_id)).fetchone()
            if row is not None:
                song_id = int(row[0])
                own = self._own_song(KodiRef("song", song_id, None, path_id), item)
        current = own[0] if own is not None else None  # the album the song is on now
        album_id, _ = self._song_album(item, parent, current)
        track = (item.disc or 0) * 65536 + (item.track or 0)
        mbid = self._free_mbid(item, "track", item.musicbrainz.get("track"),
                               M.GET_SONG_MBID_TAKEN, (album_id, track, song_id))
        fields = (album_id, path_id, joined(item.artists), joined(item.genres) or None,
                  item.title, track, item.runtime_seconds, _release_date(item),
                  item.ref.item_id, mbid, _times_played(item.user_data),
                  dates.to_kodi(item.user_data.last_played), item.rating or 0.0,
                  item.plot or None, item.bitrate, item.sample_rate, item.channels,
                  item.date_added or None)
        old_artists: List[int] = []
        old_genres: List[int] = []
        if song_id is None:
            song_id = int(self._cur.execute(M.ADD_SONG, fields).lastrowid)
        else:
            self._cur.execute(M.UPDATE_SONG, fields + (song_id,))
            old_artists = [r[0] for r in self._cur.execute(M.GET_SONG_ARTISTS, (song_id,))]
            old_genres = [r[0] for r in self._cur.execute(M.GET_SONG_GENRES, (song_id,))]
            self._cur.execute(M.DELETE_SONG_ARTISTS, (song_id,))
            self._cur.execute(M.DELETE_SONG_GENRES, (song_id,))
        for order, (artist_id, name) in enumerate(self._artist_ids(item.artists)):
            self._cur.execute(M.ADD_SONG_ARTIST,
                              (artist_id, song_id, M.ROLE_ARTIST, order, name))
        linked: List[int] = []
        for name in unique(item.genres):
            genre_id = self._shared.id_for("genre", name)
            if genre_id not in linked:
                self._cur.execute(M.ADD_SONG_GENRE, (genre_id, song_id, len(linked)))
                linked.append(genre_id)
        self._release("artist", old_artists)
        self._release("genre", old_genres)
        if current is not None and current != album_id:
            self._left.add(current)
            self._release_single(current, item.ref.connection_id)
        return KodiRef("song", song_id, None, path_id)

    # art

    def _write_art(self, media_id: int, media_type: str, artwork: Dict[str, str]) -> None:
        self._cur.execute(M.DELETE_ART, (media_id, media_type))
        for art_type, url in artwork.items():
            self._cur.execute(M.ADD_ART, (media_id, media_type, art_type, url))
