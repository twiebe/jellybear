"""KodiVideoStore: writes Jellybear items into Kodi's MyVideos DB.

Coexistence: only rows of Jellybear's own media are changed or deleted. An existing
KodiRef is used only after its row is checked to be Jellybear's (a movie or episode by its
play URL, a show by its link to our series path, a season by its show); a stale ref is
never applied to whatever row holds that ID now. Shared lookup rows (sets included) go
through SharedRows. Path rows are looked up only under plugin://plugin.video.jellybear/;
a play folder (play/<cid>/<kind>/) by its exact name, and it goes with its last file. Series
rows and library tops live under show/<cid>/ (0.3.0 wrote them at <cid>/, still ours until
the repair moves them).
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import (
    Any, Callable, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Set,
    Tuple,
)

from ... import log
from ...domain import dates
from ...domain.errors import ItemError
from ...domain.jellyfin_kodi import JfkRow
from ...domain.model import (ItemKind, ItemRef, KodiRef, MediaItem, Stream, UserData,
                             removal_rank)
from ...ports.library_store import VerifyOf
from ..jellyfin.artwork import KIND_OF_ART
from . import jfk_video
from . import sql_video as Q
from .schema import SchemaProfile
from .shared_rows import SharedRows
from .writer_common import (
    CACHE_KIB, CID, RetryingCursor, RetryPolicy, SavepointTxn, joined, play_folder, play_url,
    resize_art, sleep_wait, unique,
)

LOG = log.get("kodi_db.video_writer")

_UID_ORDER = ("imdb", "tmdb", "tvdb")
_ART_OWNERS = ("movie", "tvshow", "season", "episode", "musicvideo")
# rows with a play URL: their own item is checked by it
_PLAYED = ("movie", "musicvideo", "episode")
# Kodi's "not set" for episode.c13 (episode number) and c15/c16 (airs before)
_UNSET = -1


class _Media(NamedTuple):
    refs: str  # UPDATE of the rating and uniqueid columns
    shared: Tuple[str, ...]  # shared tables linked, as in Kodi's delete trigger
    people: Tuple[str, ...]


_MEDIA = {
    "movie": _Media(Q.update_movie_refs, ("genre", "studio", "country"),
                    ("Actor", "Director", "Writer")),
    "tvshow": _Media(Q.update_tvshow_refs, ("genre", "studio"), ("Actor", "Director")),
    "episode": _Media(Q.update_episode_refs, (), ("Actor", "Director", "Writer")),
    "musicvideo": _Media(Q.update_musicvideo_refs, ("genre", "studio"),
                         ("Actor", "Artist", "Director")),
}
# Kodi keeps no rating for these (CVideoDatabase::SetDetailsForMusicVideo writes none)
_UNRATED = ("musicvideo",)


def _like_prefix(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _url_of(of: Optional[ItemRef], kodi_type: str) -> Optional[str]:
    return None if of is None else play_url(of, kodi_type)


def _folder_of(filename: str, kodi_type: str) -> Optional[str]:
    """The play folder of our file ``filename`` of ``kodi_type``; None for another form
    (a file written before 0.3.1 holds play/<cid>/<id>)."""
    if not filename.startswith(Q.PLAY_PREFIX):
        return None
    parts = filename[len(Q.PLAY_PREFIX):].split("/")
    if len(parts) != 3 or parts[1] != kodi_type or not parts[0] or not parts[2]:
        return None
    return play_folder(parts[0], kodi_type)


def _folder_obj(kodi_type: str) -> tuple:
    """(strContent, strScraper, noUpdate, useFolderNames) of ``kodi_type``'s play folder."""
    content, folder_names = Q.PLAY_KINDS[kodi_type]
    return (content, Q.PLAY_SCRAPER, 1, folder_names)


def _file_ours(kref: KodiRef, row: Optional[Sequence[Any]],
               url: Optional[str]) -> Optional[tuple]:
    """``row`` (idFile, strFilename, idPath) of ``kref``'s Kodi row if it is ours: the
    mapped file, under our play prefix, and ``url`` when given."""
    if row is None or row[0] != kref.file_id:
        return None
    filename = row[1] or ""
    if url is not None and filename != url:
        return None
    if not filename.startswith(Q.PLAY_PREFIX):
        return None
    return tuple(row)


def _link_ours(linked: Optional[str], path: Optional[str]) -> bool:
    """A show's linked path is ours: ``path`` if given, else a series path of ours."""
    linked = linked or ""
    if path is not None:
        return linked == path
    return linked.startswith(Q.OUR_PREFIX) and not linked.startswith(Q.PLAY_PREFIX)


# kodi type -> the statement that reads a connection's mapped rows of it (drift repair)
_MAPPED_ROWS = {"movie": Q.get_mapped_movie_files, "musicvideo": Q.get_mapped_musicvideo_files,
                "episode": Q.get_mapped_episode_files, "tvshow": Q.get_mapped_tvshow_links,
                "season": Q.get_mapped_season_links, "set": Q.get_mapped_sets}


def _mapped_row_ours(kref: KodiRef, rest: Sequence[Any], url: Optional[str]) -> bool:
    """What exists(kref, of) says, from the row a _MAPPED_ROWS statement read."""
    if kref.kodi_type in _PLAYED:
        return (kref.file_id is not None and url is not None
                and _file_ours(kref, rest, url) is not None)
    if kref.kodi_type in ("tvshow", "season"):
        return kref.path_id is not None and _link_ours(rest[0], None)
    return kref.kodi_type == "set"


def _series_path(item: MediaItem, series_id: Optional[str]) -> str:
    if not series_id:
        raise ItemError("%s: no series" % item.ref.item_id)
    return _show_path(item.ref.connection_id, series_id)


def _show_path(connection_id: str, item_id: str) -> str:
    """The series row of show ``item_id``, or the top of library ``item_id``."""
    return Q.SHOW_PREFIX + "%s/%s/" % (connection_id, item_id)


def _old_show_path(connection_id: str, item_id: str) -> str:
    """The same as 0.3.0 wrote it."""
    return Q.OUR_PREFIX + "%s/%s/" % (connection_id, item_id)


def _premiered(item: MediaItem) -> Optional[str]:
    return item.premiered or (str(item.year) if item.year else None)


def _season_number(item: MediaItem) -> int:
    # Kodi keeps specials and episodes without a season in season 0
    return item.season_number if item.season_number is not None else 0


def _uid_order(unique_ids: dict) -> List[Tuple[str, str]]:
    known = [k for k in _UID_ORDER if unique_ids.get(k)]
    rest = sorted(k for k in unique_ids if k not in known and unique_ids[k])
    return [(k, unique_ids[k]) for k in known + rest]


class KodiVideoStore:
    def __init__(self, conn: sqlite3.Connection, profile: SchemaProfile, jellybear_db: str,
                 retry: RetryPolicy = RetryPolicy(attempts=20, wait_s=0.5),
                 wait: Callable[[float], bool] = sleep_wait) -> None:
        conn.isolation_level = None  # explicit transactions only
        # The retry policy alone bounds the wait for a lock. SQLite's own busy handler
        # (sqlite3.connect timeout, 30 s from open_checked) would block every attempt
        # first, in C code that no abort reaches.
        conn.execute("PRAGMA busy_timeout = 0")
        # 32 MB: with SQLite's 2 MB default a page's transaction spills to the file before
        # the commit and holds the EXCLUSIVE lock from then on, so Kodi's readers wait
        conn.execute("PRAGMA cache_size = -%d" % CACHE_KIB)
        self._conn = conn
        self._profile = profile
        self._cur = RetryingCursor(conn, retry, wait)
        attached = [r[1] for r in conn.execute("PRAGMA database_list")]
        if "jb" not in attached:
            self._cur.execute("ATTACH DATABASE ? AS jb", (jellybear_db,))

    @contextmanager
    def transaction(self) -> Iterator["_Txn"]:
        self._cur.execute("BEGIN IMMEDIATE")
        try:
            yield _Txn(self._conn, self._cur, self._profile)
            self._cur.execute("COMMIT")
        except BaseException:
            self._rollback()
            raise

    @contextmanager
    def reading(self) -> Iterator["_Reader"]:
        # autocommit: each statement takes SQLite's shared lock only while it runs
        yield _Reader(_Txn(self._conn, self._cur, self._profile))

    def _rollback(self) -> None:
        if not self._conn.in_transaction:
            return
        try:
            self._conn.execute("ROLLBACK")
        except sqlite3.Error as exc:  # keep the original error
            LOG.warning("rollback failed: %s", exc)


class _Reader:
    """The read-only part of _Txn; nothing here writes."""

    def __init__(self, txn: "_Txn") -> None:
        self._txn = txn

    def exists(self, kref: KodiRef, of: Optional[ItemRef] = None) -> bool:
        return self._txn.exists(kref, of)

    def existing(self, connection_id: str, items: Mapping[str, KodiRef]) -> Set[str]:
        return self._txn.existing(connection_id, items)

    def unlinked(self, connection_id: str, items: Mapping[str, KodiRef]) -> Set[str]:
        return set()    # music only

    def own_rows(self, connection_id: str) -> List[KodiRef]:
        return self._txn.own_rows(connection_id)

    def own_connection_ids(self) -> List[str]:
        return self._txn.own_connection_ids()

    def paths_due(self, connection_id: str) -> bool:
        return self._txn.paths_due(connection_id)

    def art_urls(self, prefix: str) -> List[str]:
        rows = self._txn._cur.execute(Q.get_precached_art, (_like_prefix(prefix),))
        return list(dict.fromkeys(row[0] for row in rows))     # each once, newest first


class _Txn(SavepointTxn):

    def __init__(self, conn: sqlite3.Connection, cur: RetryingCursor,
                 profile: SchemaProfile) -> None:
        self._conn = conn
        self._cur = cur
        self._profile = profile
        self._shared = SharedRows(cur)
        self._jfk = jfk_video.Candidates()

    # LibraryTxn

    def upsert(self, item: MediaItem, existing: Optional[KodiRef],
               parent: Optional[KodiRef] = None, *,
               members: Sequence[KodiRef] = ()) -> KodiRef:
        if item.kind is ItemKind.MOVIE:
            return self._upsert_movie(item, existing)
        if item.kind is ItemKind.MUSIC_VIDEO:
            return self._upsert_musicvideo(item, existing)
        if item.kind is ItemKind.SERIES:
            return self._upsert_series(item, existing)
        if item.kind is ItemKind.SEASON:
            return self._upsert_season(item, existing, parent)
        if item.kind is ItemKind.EPISODE:
            return self._upsert_episode(item, existing, parent)
        if item.kind is ItemKind.BOXSET:
            return self._upsert_set(item, existing, members)
        raise ItemError("not supported: %s" % item.kind.value)

    def remove(self, kref: KodiRef, *, children: Sequence[KodiRef] = (),
               of: Optional[ItemRef] = None) -> List[KodiRef]:
        if kref.kodi_type == "set":
            self._remove_set(kref, children)
            return []
        removers = {"movie": self._remove_movie, "musicvideo": self._remove_musicvideo,
                    "tvshow": self._remove_tvshow,
                    "season": self._remove_season, "episode": self._remove_episode}
        remover = removers.get(kref.kodi_type)
        if remover is None:
            raise ItemError("not supported: %s" % kref.kodi_type)
        extra: List[KodiRef] = []
        for child in sorted(children, key=lambda c: removal_rank(c.kodi_type)):
            extra.extend(self.remove(child))
        if kref.kodi_type in _PLAYED:       # with ``of``: only that item's row
            extra.extend(remover(kref, _url_of(of, kref.kodi_type)))
        else:
            extra.extend(remover(kref))
        return extra

    def remove_jellyfin_kodi(self, row: JfkRow, direct_paths: bool) -> bool:
        return jfk_video.remove(self._cur, row, direct_paths, self._jfk)

    def sweep_jellyfin_kodi(self) -> int:
        gone = jfk_video.sweep(self._cur, self._jfk, self.item)
        self._shared.forget()  # shared rows went outside SharedRows
        return gone

    def left_albums(self) -> List[KodiRef]:
        return []    # music only

    def empty_album(self, kref: KodiRef) -> bool:
        return False    # music only

    def exists(self, kref: KodiRef, of: Optional[ItemRef] = None) -> bool:
        """Our row; with ``of``, our row that plays that item's URL (a row with a play URL:
        a movie, music video or episode)."""
        url = _url_of(of, kref.kodi_type) if kref.kodi_type in _PLAYED else None
        if kref.kodi_type == "movie":
            return self._own_movie(kref, url) is not None
        if kref.kodi_type == "musicvideo":
            return self._own_musicvideo(kref, url) is not None
        if kref.kodi_type == "episode":
            return self._own_episode(kref, url) is not None
        if kref.kodi_type == "tvshow":
            return self._own_tvshow(kref)
        if kref.kodi_type == "season":
            return self._own_season(kref) is not None
        if kref.kodi_type == "set":
            return self._cur.execute(Q.get_set_name, (kref.kodi_id,)).fetchone() is not None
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
            for row in self._cur.execute(sql, (connection_id,)).fetchall():
                kref = refs.get(row[0])
                url = (play_url(ItemRef(connection_id, row[0]), kodi_type)
                       if kodi_type in _PLAYED else None)
                if kref is not None and kref.kodi_id == row[1] and _mapped_row_ours(
                        kref, row[2:], url):
                    found.add(row[0])
        return found

    def rewrite_art(self, kref: KodiRef, widths: Dict[str, int],
                    verify_of: Optional[VerifyOf] = None) -> int:
        if kref.kodi_type == "set":
            ours = self._shared.is_ours("sets", kref.kodi_id)
        else:
            ours = kref.kodi_type in _ART_OWNERS and self.exists(kref)
        if not ours:
            return 0
        changed = 0
        for art_id, art_type, url in self._cur.execute(
                Q.get_art_urls, (kref.kodi_id, kref.kodi_type)).fetchall():
            changed += resize_art(self._cur, Q.update_art_url, art_id, url, KIND_OF_ART.get(art_type), widths, verify_of)
        return changed

    def rewrite_actor_art(self, widths: Dict[str, int], after: int = 0, limit: int = 100,
                          verify_of: Optional[VerifyOf] = None) -> Tuple[int, Optional[int]]:
        """One page: the next ``limit`` actors of ours after actor id ``after``. Returns the
        rows changed and the id to continue after, None when no actor is left."""
        changed, last, seen = 0, after, set()
        for art_id, actor_id, url in self._cur.execute(
                Q.get_actor_art_urls, (after, limit)).fetchall():
            seen.add(actor_id)
            last = actor_id
            changed += resize_art(self._cur, Q.update_art_url, art_id, url, "poster", widths, verify_of)
        return changed, (last if len(seen) >= limit else None)

    def own_rows(self, connection_id: str) -> List[KodiRef]:
        files = _like_prefix(Q.PLAY_PREFIX + connection_id + "/")
        paths = (_like_prefix(Q.SHOW_PREFIX + connection_id + "/"),
                 _like_prefix(Q.OUR_PREFIX + connection_id + "/"))   # 0.3.0's, until moved
        out = [KodiRef("movie", r[0], r[1], r[2])
               for r in self._cur.execute(Q.get_own_movies, (files,))]
        out += [KodiRef("musicvideo", r[0], r[1], r[2])
                for r in self._cur.execute(Q.get_own_musicvideos, (files,))]
        out += [KodiRef("tvshow", r[0], None, r[1])
                for r in self._cur.execute(Q.get_own_tvshows, paths)]
        out += [KodiRef("season", r[0], None, r[1])
                for r in self._cur.execute(Q.get_own_seasons, paths)]
        out += [KodiRef("episode", r[0], r[1], r[2])
                for r in self._cur.execute(Q.get_own_episodes, (files,))]
        return out

    def set_movie_parents(self, connection_id: str) -> int:
        """Our movies of ``connection_id`` without a parent path (written before v0.2.1)
        get their file's path, which keeps them through Kodi's clean. Returns how many."""
        files = _like_prefix(Q.PLAY_PREFIX + connection_id + "/")
        return int(self._cur.execute(Q.update_own_movie_parents, (files,)).rowcount)

    def paths_due(self, connection_id: str) -> bool:
        """A file 0.3.0 wrote that move_play_urls would move, a path row move_show_paths
        would move, or one restore_content_paths would write. Reads only."""
        return (any(not self._taken(row[1], row[3]) for row in self._old_play_files(connection_id))
                or self._show_moves(connection_id, write=False) > 0
                or self._content_paths(connection_id, write=False) > 0)

    def move_play_urls(self, connection_id: str) -> int:
        """0.3.0's files of the connection, play/<cid>/<id>, get their kind URL in place:
        idFile, idPath and the Kodi ids stay, and with them bookmarks, resume points, play
        counts and stream details; an episode's c18 moves along while it holds the old URL
        exactly. A file whose new name is already taken on its path stays
        (Kodi's index on files(idPath, strFilename)). Returns the files moved."""
        count = 0
        for kind in Q.PLAY_KINDS:
            moved = 0
            for file_id, path_id, old, new in self._old_play_files(connection_id, kind):
                if self._taken(path_id, new):   # checked per file: one may take another's
                    LOG.warning("file %d keeps %s: %s is taken", file_id, old, new)
                    continue
                try:
                    self._cur.execute(Q.update_file_name, (new, file_id))
                except sqlite3.IntegrityError as exc:
                    # only this statement is undone; the others still move, and a file
                    # that cannot must not keep every later sync write from running
                    LOG.warning("file %d keeps %s: %s", file_id, old, exc)
                    continue
                if kind == "episode":
                    self._cur.execute(Q.update_episode_base_path, (new, file_id, old))
                moved += 1
            if moved:
                self._play_folder(connection_id, kind)
            count += moved
        return count

    def move_show_paths(self, connection_id: str) -> int:
        """0.3.0's series rows of the connection's mapped shows and their library tops,
        <cid>/<id>/, move under show/<cid>/<id>/ in place: idPath stays, and with it
        tvshowlinkpath, the episodes' c19 and the series rows' idParentPath. A row whose new
        name is taken stays. Returns the rows moved."""
        return self._show_moves(connection_id, write=True)

    def _show_moves(self, connection_id: str, write: bool) -> int:
        """The rows move_show_paths moves; with ``write`` False only counted."""
        count = 0
        libraries = set()
        for row in self._cur.execute(Q.get_mapped_series_paths, (connection_id,)).fetchall():
            item_id, library_id, path_id, path = row[:4]
            # exactly the series row of that show (LIKE and the mapping alone are not)
            old = _old_show_path(connection_id, item_id)
            if path not in (old, _show_path(connection_id, item_id)):
                continue
            if library_id:
                libraries.add(library_id)
            if path == old and self._rename_path(
                    int(path_id), old, _show_path(connection_id, item_id), write):
                count += 1
        for library_id in sorted(libraries):
            old = _old_show_path(connection_id, library_id)
            row = self._cur.execute(Q.get_our_path, (old,)).fetchone()
            # a top whose new name is taken stays: restore links the series rows to the new
            # one and releases it
            if row is not None and self._rename_path(
                    int(row[0]), old, _show_path(connection_id, library_id), write,
                    quiet=True):
                count += 1
        return count

    def _rename_path(self, path_id: int, old: str, new: str, write: bool,
                     quiet: bool = False) -> bool:
        """Our path row ``path_id`` takes the name ``new`` unless a row holds it already."""
        if self._cur.execute(Q.get_path_taken, (new,)).fetchone() is not None:
            if write and not quiet:
                LOG.warning("path %d keeps %s: %s is taken", path_id, old, new)
            return False
        if write:
            self._cur.execute(Q.update_path_name, (new, path_id, old))
        return True

    def restore_content_paths(self, connection_id: str) -> int:
        """Kodi's clean deletes every path row with content it cannot check, a plugin's
        too (VideoDatabase.cpp, "Cleaning paths that don't exist and have content set"):
        the play folder of each kind the connection has files of, and the library top path
        of its mapped shows, their series paths linked to it again. Only what is missing or
        changed is written. Returns the rows written."""
        return self._content_paths(connection_id, write=True)

    def _old_play_files(self, connection_id: str,
                        kind: Optional[str] = None) -> List[Tuple[int, int, str, str]]:
        """(idFile, idPath, old name, new name) of the connection's files 0.3.0 wrote, of
        ``kind`` or of every kind."""
        prefix = Q.PLAY_PREFIX + connection_id + "/"
        n = len(prefix)
        out = []
        for k in ((kind,) if kind else tuple(Q.PLAY_KINDS)):
            for file_id, path_id, name in self._cur.execute(
                    Q.get_old_play_files[k], (_like_prefix(prefix), n, prefix, n, n)).fetchall():
                out.append((int(file_id), int(path_id), name,
                            play_url(ItemRef(connection_id, name[n:]), k)))
        return out

    def _taken(self, path_id: int, name: str) -> bool:
        return self._cur.execute(Q.get_file_taken, (path_id, name)).fetchone() is not None

    def _content_paths(self, connection_id: str, write: bool) -> int:
        """The path rows restore_content_paths writes; with ``write`` False only counted."""
        off = 0
        for kind in Q.PLAY_KINDS:
            folder = play_folder(connection_id, kind)
            if self._cur.execute(Q.get_kind_file_in_folder[kind],
                                 (Q.FILE_PATH, folder, folder[:-1] + "0")).fetchone() is None:
                continue
            row = self._cur.execute(Q.get_play_folder, (folder,)).fetchone()
            if row is not None and tuple(row[1:]) == _folder_obj(kind):
                continue
            off += 1
            if write:
                self._play_folder(connection_id, kind)
        tops: Dict[str, List[Tuple[int, Optional[int], tuple]]] = {}
        for row in self._cur.execute(Q.get_mapped_series_paths, (connection_id,)).fetchall():
            item_id, library_id, path_id, path, parent = row[:5]
            # exactly our series row of that show (LIKE and the mapping alone are not)
            if library_id and path == _show_path(connection_id, item_id):
                tops.setdefault(library_id, []).append(
                    (int(path_id), None if parent is None else int(parent), tuple(row[5:])))
        for library_id, series in sorted(tops.items()):
            top = _show_path(connection_id, library_id)
            row = self._cur.execute(Q.get_our_path, (top,)).fetchone()
            top_id = None if row is None else int(row[0])
            if row is None or tuple(row[1:]) != Q.update_path_toptvshow_obj:
                off += 1
                if write:
                    top_id = self._our_path(top, Q.update_path_toptvshow_obj)
            for path_id, parent, obj in series:
                if obj != Q.update_path_series_obj:
                    off += 1
                    if write:
                        self._cur.execute(Q.update_folder, Q.update_path_series_obj + (path_id,))
                if top_id is not None and parent == top_id:
                    continue
                off += 1
                if write:
                    self._cur.execute(Q.update_path_parent_id, (top_id, path_id))
                    self._release_path(parent)      # e.g. 0.3.0's top, once nothing hangs on it
        return off

    def own_connection_ids(self) -> List[str]:
        found = set()
        for sql, prefix in ((Q.get_own_file_cids, Q.PLAY_PREFIX),
                            (Q.get_own_path_cids, Q.SHOW_PREFIX),
                            (Q.get_own_path_cids, Q.OUR_PREFIX)):   # 0.3.0's, until moved
            # LIKE ignores ASCII case: only the exact prefix is ours
            for (full,) in self._cur.execute(sql, (len(prefix) + 33,)):
                head = full[len(prefix):] if full.startswith(prefix) else ""
                if CID.fullmatch(head):
                    found.add(head[:-1])
        return sorted(found)

    # ownership

    def _own_file(self, kref: KodiRef, kind: str, sql: str,
                  url: Optional[str]) -> Optional[tuple]:
        """(idFile, strFilename, idPath) if ``kref`` is a Jellybear item of ``kind``."""
        if kref.kodi_type != kind or kref.file_id is None:
            return None
        return _file_ours(kref, self._cur.execute(sql, (kref.kodi_id,)).fetchone(), url)

    def _by_url(self, sql: str, kind: str, url: str) -> Optional[KodiRef]:
        """Our row of ``kind`` playing ``url``: written before, but its mapping was lost."""
        row = self._cur.execute(sql, (url,)).fetchone()
        return None if row is None else KodiRef(kind, int(row[0]), int(row[1]), row[2])

    def _own_movie(self, kref: KodiRef, url: Optional[str] = None) -> Optional[tuple]:
        return self._own_file(kref, "movie", Q.get_movie_file, url)

    def _own_musicvideo(self, kref: KodiRef, url: Optional[str] = None) -> Optional[tuple]:
        return self._own_file(kref, "musicvideo", Q.get_musicvideo_file, url)

    def _own_episode(self, kref: KodiRef, url: Optional[str] = None) -> Optional[tuple]:
        return self._own_file(kref, "episode", Q.get_episode_file, url)

    def _own_tvshow(self, kref: KodiRef, path: Optional[str] = None) -> bool:
        """The show is linked to ``kref.path_id``, a Jellybear series path (``path`` if given)."""
        if kref.kodi_type != "tvshow" or kref.path_id is None:
            return False
        row = self._cur.execute(Q.get_tvshow_link, (kref.kodi_id, kref.path_id)).fetchone()
        return row is not None and _link_ours(row[0], path)

    def _own_season(self, kref: KodiRef, path: Optional[str] = None) -> Optional[tuple]:
        """(idShow, season) if ``kref`` is a season of a Jellybear show.

        ``kref.path_id`` is the series path; the season's show must be linked to it.
        """
        if kref.kodi_type != "season" or kref.path_id is None:
            return None
        row = self._cur.execute(Q.get_season_row, (kref.kodi_id,)).fetchone()
        if row is None or not self._own_tvshow(KodiRef("tvshow", row[0], None, kref.path_id),
                                               path):
            return None
        return tuple(row)

    # movies

    def _upsert_movie(self, item: MediaItem, existing: Optional[KodiRef]) -> KodiRef:
        url = play_url(item.ref, "movie")
        if existing is not None:
            row = self._own_movie(existing, url)
            if row is not None:
                return self._update_movie(item, existing, url, old_path=row[2])
            LOG.warning("%s: Kodi row %r is not ours any more, looking up the play URL",
                        item.ref.item_id, existing)
        found = self._by_url(Q.get_movie_by_url, "movie", url)
        if found is not None:
            return self._update_movie(item, found, url, old_path=found.path_id)
        return self._add_movie(item, url)

    def _remove_movie(self, kref: KodiRef, url: Optional[str] = None) -> List[KodiRef]:
        row = self._own_movie(kref, url)
        if row is None:
            return []
        set_row = self._cur.execute(Q.get_movie_set, (kref.kodi_id,)).fetchone()
        shared = self._clear_media(kref.kodi_id, "movie", kref.file_id)
        self._cur.execute(Q.delete_movie, (kref.kodi_id,))
        self._cur.execute(Q.delete_file, (kref.file_id,))
        self._release(shared)
        if set_row is not None and set_row[0] is not None:
            self._shared.release("sets", set_row[0])
        self._release_path(row[2])
        self._release_play_folder(row[1], "movie")
        return []

    def _our_path(self, path: str, obj: tuple) -> int:
        row = self._cur.execute(Q.get_our_path, (path,)).fetchone()
        if row is not None and tuple(row[1:]) == obj:
            return int(row[0])      # as it should be: no write for every item
        path_id = int(row[0]) if row else int(self._cur.execute(Q.add_path, (path,)).lastrowid)
        self._cur.execute(Q.update_path, (path,) + obj + (path_id,))
        return path_id

    def _file_path(self) -> int:
        return self._our_path(Q.FILE_PATH, Q.update_path_file_obj)

    def _play_folder(self, connection_id: str, kodi_type: str) -> int:
        """The path row of the folder ``kodi_type``'s files of the connection play from,
        with its content and scraper; written only when missing or changed."""
        folder = play_folder(connection_id, kodi_type)
        obj = _folder_obj(kodi_type)
        row = self._cur.execute(Q.get_play_folder, (folder,)).fetchone()
        if row is not None and tuple(row[1:]) == obj:
            return int(row[0])      # as it should be: no write for every item
        path_id = int(row[0]) if row else int(self._cur.execute(Q.add_path, (folder,)).lastrowid)
        self._cur.execute(Q.update_folder, obj + (path_id,))
        return path_id

    def _release_play_folder(self, filename: Optional[str], kodi_type: str) -> None:
        """After our file ``filename`` went: its play folder goes too once no file is left
        in it. In the write transaction, so a file written meanwhile keeps it."""
        folder = _folder_of(filename or "", kodi_type)
        if folder is None:
            return
        if self._cur.execute(Q.get_play_folder_used,
                             (Q.FILE_PATH, folder, folder[:-1] + "0")).fetchone():
            return
        row = self._cur.execute(Q.get_play_folder, (folder,)).fetchone()
        if row is not None:
            self._release_path(int(row[0]))

    def _has(self, table: str, column: str) -> bool:
        return column in self._profile.columns.get(table, frozenset())

    def _movie_fields(self, item: MediaItem) -> tuple:
        directors = (p.name for p in item.people if p.kind == "Director")
        writers = (p.name for p in item.people if p.kind == "Writer")
        premiered = _premiered(item)
        return (
            item.title, item.plot, "", item.tagline, item.votes, None, joined(writers),
            item.year or None, None, item.sort_title, item.runtime_seconds, item.mpaa,
            joined(item.genres), joined(directors), item.original_title or item.title,
            joined(item.studios), item.trailer, joined(item.countries), premiered,
        )

    def _lang(self) -> tuple:
        # movie.originalLanguage is empty in v0.1
        return ("",) if self._has("movie", "originalLanguage") else ()

    def _add_movie(self, item: MediaItem, url: str) -> KodiRef:
        self._play_folder(item.ref.connection_id, "movie")
        path_id = self._file_path()
        file_id = int(self._cur.execute(Q.add_file, (path_id, url)).lastrowid)
        self._cur.execute(Q.update_file, (path_id, url, item.date_added or None, file_id))
        sql = Q.add_movie_lang if self._lang() else Q.add_movie
        movie_id = int(self._cur.execute(
            sql, (file_id,) + self._movie_fields(item) + (str(path_id),)
            + self._lang()).lastrowid)
        self._write_details(movie_id, "movie", file_id, item)
        return KodiRef("movie", movie_id, file_id, path_id)

    def _update_movie(self, item: MediaItem, kref: KodiRef, url: str,
                      old_path: Optional[int]) -> KodiRef:
        self._play_folder(item.ref.connection_id, "movie")
        path_id = self._file_path()
        self._cur.execute(Q.update_file, (path_id, url, item.date_added or None, kref.file_id))
        sql = Q.update_movie_lang if self._lang() else Q.update_movie
        self._cur.execute(sql, self._movie_fields(item) + (str(path_id),) + self._lang()
                          + (kref.kodi_id,))
        shared = self._clear_media(kref.kodi_id, "movie", kref.file_id)
        self._write_details(kref.kodi_id, "movie", kref.file_id, item)
        self._release(shared)
        if old_path is not None and old_path != path_id:
            self._release_path(old_path)
        return KodiRef("movie", kref.kodi_id, kref.file_id, path_id)

    # music videos: files and path as for a movie

    def _upsert_musicvideo(self, item: MediaItem, existing: Optional[KodiRef]) -> KodiRef:
        url = play_url(item.ref, "musicvideo")
        if existing is not None:
            row = self._own_musicvideo(existing, url)
            if row is not None:
                return self._update_musicvideo(item, existing, url, old_path=row[2])
            LOG.warning("%s: Kodi row %r is not ours any more, looking up the play URL",
                        item.ref.item_id, existing)
        found = self._by_url(Q.get_musicvideo_by_url, "musicvideo", url)
        if found is not None:
            return self._update_musicvideo(item, found, url, old_path=found.path_id)
        self._play_folder(item.ref.connection_id, "musicvideo")
        path_id = self._file_path()
        file_id = int(self._cur.execute(Q.add_file, (path_id, url)).lastrowid)
        self._cur.execute(Q.update_file, (path_id, url, item.date_added or None, file_id))
        mv_id = int(self._cur.execute(
            Q.add_musicvideo, (file_id,) + self._musicvideo_fields(item, path_id)).lastrowid)
        self._write_details(mv_id, "musicvideo", file_id, item)
        return KodiRef("musicvideo", mv_id, file_id, path_id)

    def _musicvideo_fields(self, item: MediaItem, path_id: int) -> tuple:
        directors = (p.name for p in item.people if p.kind == "Director")
        artists = (p.name for p in item.people if p.kind == "Artist")
        track = item.track if item.track is not None else _UNSET
        return (item.title, item.runtime_seconds, joined(directors), joined(item.studios),
                item.plot, item.album, joined(artists), joined(item.genres), track,
                _premiered(item), str(path_id))

    def _update_musicvideo(self, item: MediaItem, kref: KodiRef, url: str,
                           old_path: Optional[int]) -> KodiRef:
        self._play_folder(item.ref.connection_id, "musicvideo")
        path_id = self._file_path()
        self._cur.execute(Q.update_file, (path_id, url, item.date_added or None, kref.file_id))
        self._cur.execute(Q.update_musicvideo,
                          self._musicvideo_fields(item, path_id) + (kref.kodi_id,))
        shared = self._clear_media(kref.kodi_id, "musicvideo", kref.file_id)
        self._write_details(kref.kodi_id, "musicvideo", kref.file_id, item)
        self._release(shared)
        if old_path is not None and old_path != path_id:
            self._release_path(old_path)
        return KodiRef("musicvideo", kref.kodi_id, kref.file_id, path_id)

    def _remove_musicvideo(self, kref: KodiRef, url: Optional[str] = None) -> List[KodiRef]:
        row = self._own_musicvideo(kref, url)
        if row is None:
            return []
        shared = self._clear_media(kref.kodi_id, "musicvideo", kref.file_id)
        self._cur.execute(Q.delete_musicvideo, (kref.kodi_id,))
        self._cur.execute(Q.delete_file, (kref.file_id,))  # Kodi's trigger drops bookmarks
        self._release(shared)
        self._release_path(row[2])
        self._release_play_folder(row[1], "musicvideo")
        return []

    # series, seasons, episodes

    def _series_paths(self, item: MediaItem) -> Tuple[int, int]:
        """(top path, series path): both hold content and scraper, the series row for Kodi's
        info dialog on a bare show item, the library's top for Kodi's clean."""
        top = _show_path(item.ref.connection_id, item.library_id)
        top_id = self._our_path(top, Q.update_path_toptvshow_obj)
        path_id = self._series_row(_series_path(item, item.ref.item_id))
        self._cur.execute(Q.update_path_parent_id, (top_id, path_id))
        return top_id, path_id

    def _series_row(self, path: str) -> int:
        """The series row ``path`` with its content; written only when missing or changed."""
        obj = Q.update_path_series_obj
        row = self._cur.execute(Q.get_show_path, (path,)).fetchone()
        if row is not None and tuple(row[1:]) == obj:
            return int(row[0])
        path_id = int(row[0]) if row else int(self._cur.execute(Q.add_path, (path,)).lastrowid)
        self._cur.execute(Q.update_folder, obj + (path_id,))
        return path_id

    def _tvshow_fields(self, item: MediaItem) -> tuple:
        # c02 status and c10 episode guide stay empty
        return (item.title, item.plot, None, _premiered(item), joined(item.genres),
                item.original_title or item.title, "", item.mpaa, joined(item.studios),
                item.sort_title, item.trailer)

    def _upsert_series(self, item: MediaItem, existing: Optional[KodiRef]) -> KodiRef:
        path = _series_path(item, item.ref.item_id)
        if existing is not None:
            if self._own_tvshow(existing, path):
                return self._update_series(item, existing)
            LOG.warning("%s: Kodi row %r is not ours any more, looking up the series path",
                        item.ref.item_id, existing)
        row = self._cur.execute(Q.get_tvshow_by_path, (path,)).fetchone()
        if row is not None:
            return self._update_series(item, KodiRef("tvshow", int(row[0]), None, int(row[1])))
        _, path_id = self._series_paths(item)
        show_id = int(self._cur.execute(Q.add_tvshow, self._tvshow_fields(item)).lastrowid)
        self._cur.execute(Q.add_tvshow_link, (show_id, path_id))
        self._write_details(show_id, "tvshow", None, item)
        return KodiRef("tvshow", show_id, None, path_id)

    def _update_series(self, item: MediaItem, kref: KodiRef) -> KodiRef:
        old_top = self._path_parent(kref.path_id)
        top_id, path_id = self._series_paths(item)
        self._cur.execute(Q.update_tvshow, self._tvshow_fields(item) + (kref.kodi_id,))
        shared = self._clear_media(kref.kodi_id, "tvshow", None)
        self._write_details(kref.kodi_id, "tvshow", None, item)
        self._release(shared)
        if old_top is not None and old_top != top_id:
            self._release_path(old_top)
        return KodiRef("tvshow", kref.kodi_id, None, path_id)

    def _remove_tvshow(self, kref: KodiRef) -> List[KodiRef]:
        if not self._own_tvshow(kref):
            return []
        if self._cur.execute(Q.get_tvshow_has_episodes, (kref.kodi_id,)).fetchone():
            # an episode not passed to us still hangs on the show; Kodi's delete trigger
            # would take its seasons along
            LOG.warning("tvshow %d keeps episodes that are not removed, keeping it", kref.kodi_id)
            return []
        # Kodi's trigger deletes the show's remaining seasons (ours and empty); they are
        # reported so the caller drops their mapping entries
        dropped = [KodiRef("season", int(r[0]), None, kref.path_id)
                   for r in self._cur.execute(Q.get_tvshow_seasons, (kref.kodi_id,))]
        top = self._path_parent(kref.path_id)
        shared = self._clear_media(kref.kodi_id, "tvshow", None)
        self._cur.execute(Q.delete_tvshow_link, (kref.kodi_id, kref.path_id))
        self._cur.execute(Q.delete_tvshow, (kref.kodi_id,))
        self._release(shared)
        self._release_path(kref.path_id)
        self._release_path(top)
        return dropped

    def _path_parent(self, path_id: Optional[int]) -> Optional[int]:
        if path_id is None:
            return None
        row = self._cur.execute(Q.get_path_parent, (path_id,)).fetchone()
        return None if row is None or row[0] is None else int(row[0])

    def _parent_show(self, item: MediaItem, parent: Optional[KodiRef],
                     kinds: Tuple[str, ...]) -> Tuple[int, int]:
        """(idShow, series path) of our series that ``parent`` is or belongs to."""
        path = _series_path(item, item.series_id)
        show_id = None
        if parent is not None and parent.kodi_type in kinds:
            if parent.kodi_type == "tvshow":
                show_id = parent.kodi_id
            else:
                row = self._cur.execute(Q.get_season_row, (parent.kodi_id,)).fetchone()
                show_id = row[0] if row else None
        row = None
        if show_id is not None:
            row = self._cur.execute(Q.get_tvshow_path, (show_id, path)).fetchone()
        if row is None:
            raise ItemError("%s: parent %r is not our series %s"
                            % (item.ref.item_id, parent, item.series_id))
        return int(show_id), int(row[0])

    def _season_for(self, show_id: int, number: int) -> int:
        row = self._cur.execute(Q.get_season, (show_id, number)).fetchone()
        if row is not None:
            return int(row[0])
        return int(self._cur.execute(Q.add_season, (show_id, number, None)).lastrowid)

    def _upsert_season(self, item: MediaItem, existing: Optional[KodiRef],
                       parent: Optional[KodiRef]) -> KodiRef:
        show_id, path_id = self._parent_show(item, parent, ("tvshow",))
        number = _season_number(item)
        season_id = None
        if existing is not None:
            row = self._own_season(existing, _series_path(item, item.series_id))
            if row is not None and row[0] == show_id:
                season_id = existing.kodi_id
            else:
                LOG.warning("%s: Kodi row %r is not ours any more, adding a new one",
                            item.ref.item_id, existing)
        if season_id is None:
            season_id = self._season_for(show_id, number)
        self._cur.execute(Q.update_season, (number, item.title or None, season_id))
        self._cur.execute(Q.delete_art, (season_id, "season"))
        for art_type, url in item.artwork.items():
            self._cur.execute(Q.add_art, (season_id, "season", art_type, url))
        return KodiRef("season", season_id, None, path_id)

    def _remove_season(self, kref: KodiRef) -> List[KodiRef]:
        if self._own_season(kref) is None:
            return []
        if self._cur.execute(Q.get_season_has_episodes, (kref.kodi_id,)).fetchone():
            LOG.warning("season %d keeps episodes that are not removed, keeping it",
                        kref.kodi_id)
            return []
        self._cur.execute(Q.delete_season, (kref.kodi_id,))  # Kodi's trigger drops its art
        return []

    def _episode_fields(self, item: MediaItem, show_id: int, season_id: int, url: str,
                        path_id: int) -> tuple:
        directors = (p.name for p in item.people if p.kind == "Director")
        writers = (p.name for p in item.people if p.kind == "Writer")
        number = item.episode_number if item.episode_number is not None else _UNSET
        return (item.title, item.plot, joined(writers), _premiered(item), item.runtime_seconds,
                joined(directors), _season_number(item), number,
                item.original_title or item.title, show_id, _UNSET, _UNSET, season_id, url,
                path_id)

    def _upsert_episode(self, item: MediaItem, existing: Optional[KodiRef],
                        parent: Optional[KodiRef]) -> KodiRef:
        show_id, series_path = self._parent_show(item, parent, ("season", "tvshow"))
        number = _season_number(item)
        season_id = None
        if parent is not None and parent.kodi_type == "season":
            row = self._cur.execute(Q.get_season_row, (parent.kodi_id,)).fetchone()
            if row is not None and row[1] == number:
                season_id = parent.kodi_id
        if season_id is None:
            season_id = self._season_for(show_id, number)
        url = play_url(item.ref, "episode")
        fields = self._episode_fields(item, show_id, season_id, url, series_path)
        # the ref carries the series path (R10: a series' children share it); the file sits
        # on the file path
        if existing is not None:
            row = self._own_episode(existing, url)
            if row is not None:
                return self._update_episode(item, existing, url, fields, series_path,
                                            old_path=row[2])
            LOG.warning("%s: Kodi row %r is not ours any more, looking up the play URL",
                        item.ref.item_id, existing)
        found = self._by_url(Q.get_episode_by_url, "episode", url)
        if found is not None:
            return self._update_episode(item, found, url, fields, series_path,
                                        old_path=found.path_id)
        self._play_folder(item.ref.connection_id, "episode")
        path_id = self._file_path()
        file_id = int(self._cur.execute(Q.add_file, (path_id, url)).lastrowid)
        self._cur.execute(Q.update_file, (path_id, url, item.date_added or None, file_id))
        episode_id = int(self._cur.execute(Q.add_episode, (file_id,) + fields).lastrowid)
        self._write_details(episode_id, "episode", file_id, item)
        return KodiRef("episode", episode_id, file_id, series_path)

    def _update_episode(self, item: MediaItem, kref: KodiRef, url: str, fields: tuple,
                        series_path: int, old_path: Optional[int]) -> KodiRef:
        """``old_path``: the path the file sat on."""
        self._play_folder(item.ref.connection_id, "episode")
        path_id = self._file_path()
        self._cur.execute(Q.update_file, (path_id, url, item.date_added or None, kref.file_id))
        self._cur.execute(Q.update_episode, fields + (kref.kodi_id,))
        shared = self._clear_media(kref.kodi_id, "episode", kref.file_id)
        self._write_details(kref.kodi_id, "episode", kref.file_id, item)
        self._release(shared)
        if old_path is not None and old_path != path_id:
            self._release_path(old_path)
        return KodiRef("episode", kref.kodi_id, kref.file_id, series_path)

    def _remove_episode(self, kref: KodiRef, url: Optional[str] = None) -> List[KodiRef]:
        row = self._own_episode(kref, url)
        if row is None:
            return []
        shared = self._clear_media(kref.kodi_id, "episode", kref.file_id)
        self._cur.execute(Q.delete_episode, (kref.kodi_id,))
        self._cur.execute(Q.delete_file, (kref.file_id,))
        self._release(shared)
        self._release_path(row[2])
        self._release_play_folder(row[1], "episode")
        return []

    # sets

    def own_set_members(self, kref: KodiRef, connection_id: str) -> List[KodiRef]:
        if kref.kodi_type != "set":
            return []
        # LIKE ignores ASCII case: only the exact prefix is ours
        prefix = Q.PLAY_PREFIX + connection_id + "/"
        return [KodiRef("movie", int(r[0]), int(r[1]), r[2])
                for r in self._cur.execute(Q.get_own_set_movies,
                                           (kref.kodi_id, _like_prefix(prefix)))
                if (r[3] or "").startswith(prefix)]

    def _own_set_movies(self, set_id: int, connection_id: str) -> List[int]:
        # Only the boxset's own connection: another server's collection of the same name
        # shares the Kodi set and keeps its members. Two same-named collections on one
        # server still share one Kodi set and set each other's members (parked).
        return [m.kodi_id for m in self.own_set_members(KodiRef("set", set_id, None, None),
                                                        connection_id)]

    def _upsert_set(self, item: MediaItem, existing: Optional[KodiRef],
                    members: Sequence[KodiRef]) -> KodiRef:
        if not item.title.strip():
            raise ItemError("%s: set without a name" % item.ref.item_id)
        set_id = self._shared.id_for("sets", item.title)
        if self._shared.is_ours("sets", set_id):
            # a foreign set keeps its own overview and art
            self._cur.execute(Q.update_set_overview, (item.plot or None, set_id))
            self._cur.execute(Q.delete_art, (set_id, "set"))
            for art_type, url in item.artwork.items():
                self._cur.execute(Q.add_art, (set_id, "set", art_type, url))
        stale: List[int] = []
        if existing is not None and existing.kodi_type == "set" and existing.kodi_id != set_id:
            # renamed: our movies leave the old set
            for movie_id in self._own_set_movies(existing.kodi_id, item.ref.connection_id):
                self._cur.execute(Q.update_movie_set, (None, movie_id))
            stale.append(existing.kodi_id)
        wanted: List[int] = []
        for member in members:
            if self._own_movie(member) is not None and member.kodi_id not in wanted:
                wanted.append(member.kodi_id)
        for movie_id in self._own_set_movies(set_id, item.ref.connection_id):
            if movie_id not in wanted:
                self._cur.execute(Q.update_movie_set, (None, movie_id))
        for movie_id in wanted:
            row = self._cur.execute(Q.get_movie_set, (movie_id,)).fetchone()
            if row is not None and row[0] is not None and row[0] != set_id:
                stale.append(int(row[0]))
            self._cur.execute(Q.update_movie_set, (set_id, movie_id))
        if not wanted:
            stale.append(set_id)
        for old in stale:
            self._shared.release("sets", old)
        return KodiRef("set", set_id, None, None)

    def _remove_set(self, kref: KodiRef, members: Sequence[KodiRef]) -> None:
        """The listed member movies that are ours and in this set leave it; then release."""
        for member in members:
            if self._own_movie(member) is None:
                continue
            row = self._cur.execute(Q.get_movie_set, (member.kodi_id,)).fetchone()
            if row is not None and row[0] == kref.kodi_id:
                self._cur.execute(Q.update_movie_set, (None, member.kodi_id))
        self._shared.release("sets", kref.kodi_id)

    # rows of one media item

    def _write_details(self, media_id: int, media_type: str, file_id: Optional[int],
                       item: MediaItem) -> None:
        rating_id = None
        if item.rating is not None and media_type not in _UNRATED:
            rating_id = self._cur.execute(
                Q.add_ratings, (media_id, media_type, "default", item.rating, item.votes)
            ).lastrowid
        default_uid = None
        for kind, value in _uid_order(item.unique_ids):
            uid = self._cur.execute(
                Q.add_unique_id, (media_id, media_type, value, kind)).lastrowid
            default_uid = default_uid or uid
        refs = (default_uid,) if media_type in _UNRATED else (rating_id, default_uid)
        self._cur.execute(_MEDIA[media_type].refs, refs + (media_id,))
        self._link_shared(media_id, media_type, item)
        for art_type, url in item.artwork.items():
            self._cur.execute(Q.add_art, (media_id, media_type, art_type, url))
        if file_id is None:
            return
        self._write_streams(file_id, item.streams)
        if media_type == "movie":  # Kodi keeps versions for movies only
            self._cur.execute(Q.add_video_version, (
                file_id, media_id, "movie", self._profile.itemtype_version,
                Q.video_version_type_standard))
        self._write_user_data(file_id, float(item.runtime_seconds), item.user_data)

    def _link_shared(self, media_id: int, media_type: str, item: MediaItem) -> None:
        media = _MEDIA[media_type]
        for table, sql, names in (("genre", Q.add_genre_link, item.genres),
                                  ("studio", Q.add_studio_link, item.studios),
                                  ("country", Q.add_country_link, item.countries)):
            if table not in media.shared:
                continue
            linked = set()
            for name in unique(names):
                row_id = self._shared.id_for(table, name)
                if row_id not in linked:
                    linked.add(row_id)
                    self._cur.execute(sql, (row_id, media_id, media_type))
        cast_order = 0
        seen = set()
        cast = set()
        thumbs = set()
        # artists after the actors, as Kodi adds them (AddCast, then the artist links)
        for person in sorted(item.people, key=lambda p: p.kind == "Artist"):
            if person.kind not in media.people or not person.name.strip():
                continue
            actor_id = self._shared.id_for("actor", person.name)
            key = (person.kind, actor_id, person.role if person.kind == "Actor" else "")
            if key in seen or (person.kind == "Artist" and actor_id in cast):
                # Kodi links an artist only if the person has no actor_link on the item yet
                continue
            seen.add(key)
            if person.kind in ("Actor", "Artist"):
                cast.add(actor_id)
                role = person.role if person.kind == "Actor" else ""
                self._cur.execute(Q.add_actor_link,
                                  (actor_id, media_id, media_type, role, cast_order))
                cast_order += 1
            else:
                link = "director_link" if person.kind == "Director" else "writer_link"
                self._cur.execute(Q.add_link.format(LinkType=link),
                                  (actor_id, media_id, media_type))
            if person.thumb and actor_id not in thumbs and self._shared.is_ours("actor", actor_id):
                # only our own people get a picture; a foreign person's art stays as it is
                thumbs.add(actor_id)
                self._cur.execute(Q.delete_art_type, (actor_id, "actor", "thumb"))
                self._cur.execute(Q.add_art, (actor_id, "actor", "thumb", person.thumb))

    def _write_streams(self, file_id: int, streams: Sequence[Stream]) -> None:
        hdr_detail = self._has("streamdetails", "strHdrDetail")
        for s in streams:
            if s.kind == "video":
                args = (file_id, 0, s.codec, s.aspect, s.width, s.height, s.duration, "", s.hdr)
                if hdr_detail:
                    # Kodi 22 keeps only the Dolby Vision profile there, unknown here
                    self._cur.execute(Q.add_stream_video_hdr_detail, args + ("",))
                else:
                    self._cur.execute(Q.add_stream_video, args)
            elif s.kind == "audio":
                self._cur.execute(Q.add_stream_audio,
                                  (file_id, 1, s.codec, s.channels, s.language))
            elif s.kind == "subtitle":
                self._cur.execute(Q.add_stream_sub, (file_id, 2, s.language))

    def _write_user_data(self, file_id: int, total_s: float, ud: UserData) -> None:
        count = ud.play_count if ud.played else 0
        if ud.played and count < 1:
            count = 1
        self._cur.execute(Q.update_playcount,
                          (count or None, dates.to_kodi(ud.last_played), file_id))
        self._cur.execute(Q.delete_bookmark, (file_id,))
        if ud.position_seconds > 0:
            self._cur.execute(Q.add_bookmark,
                              (file_id, ud.position_seconds, total_s, "VideoPlayer", 1))

    def _clear_media(self, media_id: int, media_type: str,
                     file_id: Optional[int]) -> List[Tuple[str, int]]:
        """Delete the rows of our media item; returns the shared rows it linked to."""
        shared: List[Tuple[str, int]] = []
        for link_table, table, column in Q.media_links:
            ids = [r[0] for r in self._cur.execute(
                Q.get_links.format(LinkTable=link_table, IdColumn=column),
                (media_id, media_type))]
            shared.extend((table, i) for i in ids if (table, i) not in shared)
            self._cur.execute(Q.delete_links.format(LinkTable=link_table),
                              (media_id, media_type))
        self._cur.execute(Q.delete_art, (media_id, media_type))
        self._cur.execute(Q.delete_ratings, (media_id, media_type))
        self._cur.execute(Q.delete_unique_ids, (media_id, media_type))
        if file_id is not None:
            self._cur.execute(Q.delete_streams, (file_id,))
            self._cur.execute(Q.delete_video_version, (file_id,))
        return shared

    def _release(self, shared: Iterable[Tuple[str, int]]) -> None:
        for table, row_id in shared:
            self._shared.release(table, row_id)

    def _release_path(self, path_id: Optional[int]) -> None:
        if path_id is None:
            return
        if self._cur.execute(Q.get_path_in_use, (path_id,)).fetchone() is None:
            self._cur.execute(Q.delete_path, (path_id,))
