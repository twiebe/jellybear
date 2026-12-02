"""jellyfin-kodi's rows in Kodi's video DB (MyVideos), removed through its mapping.

Kodi reuses freed ids, so the mapping's ids alone never prove a row is jellyfin-kodi's
(R-M1): a movie, episode or music video also needs its file in jellyfin-kodi's form, a show
a link to such a path, a season such a show. Jellybear's rows are never touched (R-M2):
rows in ``jb.item_map`` and shared rows in ``jb.shared_row`` are skipped.

A media row goes with its ``files`` row unless another media row still holds it (PKC reuses
files rows); Kodi's triggers delete the rest of the item (links, art, uniqueid, rating,
bookmark, streamdetails, a show's seasons). The shared rows it linked are recorded as
candidates; ``sweep`` deletes those nothing links any more (R-M3), paths only in
jellyfin-kodi's add-on form and walking up to their parents (R-M4).
"""
from __future__ import annotations

from typing import Callable, ContextManager, Dict, List, NamedTuple, Optional, Set, Tuple
from urllib.parse import parse_qs, urlsplit

from ... import log
from ...domain.jellyfin_kodi import JfkRow
from . import sql_video as Q
from .jfk_common import attempt

LOG = log.get("kodi_db.jfk_video")

JFK_PREFIX = "plugin://plugin.video.jellyfin/"
_PLUGIN = "plugin://"


class _Media(NamedTuple):
    get_file: str   # (idFile, strFilename, idPath) of the media id
    delete: str


_MEDIA: Dict[str, _Media] = {
    "movie": _Media(Q.get_movie_file, Q.delete_movie),
    "episode": _Media(Q.get_episode_file, Q.delete_episode),
    "musicvideo": _Media(Q.get_musicvideo_file, Q.delete_musicvideo),
}

# (link table, shared table, id column) of the links a media item can hold
_LINKS = (
    ("actor_link", "actor", "actor_id"),
    ("director_link", "actor", "actor_id"),
    ("writer_link", "actor", "actor_id"),
    ("genre_link", "genre", "genre_id"),
    ("studio_link", "studio", "studio_id"),
    ("country_link", "country", "country_id"),
    ("tag_link", "tag", "tag_id"),
)


class _Shared(NamedTuple):
    delete: str
    links: Tuple[Tuple[str, str], ...]   # (table, column) that reference a row


# in sweep order; table names as jb.shared_row's kodi_table
_SHARED: Dict[str, _Shared] = {
    "sets": _Shared(Q.delete_set, (("movie", "idSet"),)),
    "actor": _Shared(Q.delete_person, (("actor_link", "actor_id"), ("director_link", "actor_id"),
                                       ("writer_link", "actor_id"))),
    "genre": _Shared(Q.delete_genre, (("genre_link", "genre_id"),)),
    "studio": _Shared(Q.delete_studio, (("studio_link", "studio_id"),)),
    "country": _Shared(Q.delete_country, (("country_link", "country_id"),)),
    # Kodi's delete_tag trigger already drops a tag at its last link, also one in jb.shared_row
    "tag": _Shared(Q.delete_tag, (("tag_link", "tag_id"),)),
}

_is_jellybear = """
SELECT      1
FROM        jb.item_map
WHERE       kodi_db = 'video'
AND         kodi_type = ?
AND         kodi_id = ?
LIMIT       1
"""
_is_marked = """
SELECT      1
FROM        jb.shared_row
WHERE       kodi_db = 'video'
AND         kodi_table = ?
AND         row_id = ?
"""
_show_paths = """
SELECT      tvshowlinkpath.idPath, path.strPath
FROM        tvshowlinkpath
LEFT JOIN   path ON path.idPath = tvshowlinkpath.idPath
WHERE       tvshowlinkpath.idShow = ?
"""
_show_exists = """
SELECT      1
FROM        tvshow
WHERE       idShow = ?
"""
_season_has_episodes = """
SELECT      1
FROM        episode
WHERE       idShow = ?
AND         idSeason = ?
LIMIT       1
"""
# PKC reuses a files row by (idPath, strFilename): another media row may hold the file
_file_in_use = """
SELECT      1 FROM movie WHERE idFile = ?1
UNION ALL
SELECT      1 FROM episode WHERE idFile = ?1
UNION ALL
SELECT      1 FROM musicvideo WHERE idFile = ?1
LIMIT       1
"""
_get_path = """
SELECT      strPath, idParentPath
FROM        path
WHERE       idPath = ?
"""
# a path row is in use while a file, a show or a child path names it
_path_in_use = """
SELECT      1 FROM files WHERE idPath = ?1
UNION ALL
SELECT      1 FROM tvshowlinkpath WHERE idPath = ?1
UNION ALL
SELECT      1 FROM path WHERE idParentPath = ?1
LIMIT       1
"""
_delete_path = """
DELETE FROM     path
WHERE           idPath = ?
AND             strPath LIKE 'plugin://plugin.video.jellyfin/%'
"""


class Candidates:
    """Shared rows and paths the removed rows linked; the sweep checks each again."""

    def __init__(self) -> None:
        self.rows: Dict[str, Set[int]] = {table: set() for table in _SHARED}
        self.paths: Set[int] = set()

    def add(self, table: str, row_id: Optional[int]) -> None:
        if row_id is None:
            return
        if table == "path":
            self.paths.add(int(row_id))
        else:
            self.rows[table].add(int(row_id))

    def clear(self) -> None:
        for ids in self.rows.values():
            ids.clear()
        self.paths.clear()


def remove(cur, row: JfkRow, direct_paths: bool, found: Candidates) -> bool:
    """Delete the Kodi row of ``row`` if it is jellyfin-kodi's; True if it went.

    A set is only recorded in ``found``: it is a shared row, deleted by ``sweep`` once
    unlinked (False here)."""
    kind = row.media_type
    if row.kodi_db != "video" or row.kodi_id is None:
        return False
    if _jellybear(cur, kind, row.kodi_id):
        return False
    if kind == "set":
        found.add("sets", row.kodi_id)
        return False
    if kind in _MEDIA:
        return _remove_media(cur, row, direct_paths, found)
    if kind == "tvshow":
        return _remove_tvshow(cur, row, direct_paths, found)
    if kind == "season":
        return _remove_season(cur, row, direct_paths)
    return False


def sweep(cur, found: Candidates, item: Callable[[str], ContextManager[None]]) -> int:
    """Delete the candidates nothing links any more, each in its own ``item`` savepoint.

    Returns how many shared rows went (paths not counted); ``found`` is cleared."""
    gone = 0
    try:
        for table in _SHARED:
            for row_id in sorted(found.rows[table]):
                if attempt(item, "%s %d" % (table, row_id),
                            lambda t=table, i=row_id: _drop_shared(cur, t, i)):
                    gone += 1
        pending = sorted(found.paths, reverse=True)
        while pending:
            path_id = pending.pop(0)
            parent: List[Optional[int]] = []
            if attempt(item, "path %d" % path_id,
                        lambda p=path_id: _drop_path(cur, p, parent)) and parent[0] is not None:
                pending.append(parent[0])  # its parent may be unlinked now
    finally:
        found.clear()
    return gone


# identity (R-M1, R-M2)

def _jellybear(cur, kodi_type: str, kodi_id: int) -> bool:
    return cur.execute(_is_jellybear, (kodi_type, kodi_id)).fetchone() is not None


def _their_path(path: str, direct_paths: bool) -> bool:
    """Their add-on form in either mode; a real path only in direct-path mode."""
    if path.startswith(JFK_PREFIX):
        return True
    return direct_paths and bool(path) and not path.startswith(_PLUGIN)


def _their_file(filename: str, jellyfin_id: str, direct_paths: bool) -> bool:
    """Their add-on form with the row's id in either mode (the id is proof on its own); a
    real file only in direct-path mode."""
    if filename.startswith(JFK_PREFIX):
        return parse_qs(urlsplit(filename).query).get("id") == [jellyfin_id]
    return direct_paths and bool(filename) and not filename.startswith(_PLUGIN)


def _show_is_theirs(cur, show_id: int, path_id: Optional[int], direct_paths: bool) -> bool:
    """The show is linked to ``path_id`` (any of its paths if None), all in their form."""
    links = cur.execute(_show_paths, (show_id,)).fetchall()
    if path_id is not None:
        links = [link for link in links if link[0] == path_id]
    return bool(links) and all(_their_path(p or "", direct_paths) for _, p in links)


# removal

def _note_links(cur, media_id: int, media_type: str, found: Candidates) -> None:
    for link_table, table, column in _LINKS:
        for (row_id,) in cur.execute(
                Q.get_links.format(LinkTable=link_table, IdColumn=column),
                (media_id, media_type)).fetchall():
            found.add(table, row_id)


def _remove_media(cur, row: JfkRow, direct_paths: bool, found: Candidates) -> bool:
    media = _MEDIA[row.media_type]
    if row.file_id is None:
        return False
    got = cur.execute(media.get_file, (row.kodi_id,)).fetchone()
    if got is None:
        found.add("path", row.path_id)  # a stale row: its path may be left over (R-M4)
        return False
    if got[0] != row.file_id or not _their_file(got[1] or "", row.jellyfin_id, direct_paths):
        found.add("path", row.path_id)  # the id was reused: their path may be left over
        return False
    _note_links(cur, row.kodi_id, row.media_type, found)
    if row.media_type == "movie":
        set_row = cur.execute(Q.get_movie_set, (row.kodi_id,)).fetchone()
        found.add("sets", set_row[0] if set_row else None)
    found.add("path", got[2])
    cur.execute(media.delete, (row.kodi_id,))
    if cur.execute(_file_in_use, (row.file_id,)).fetchone() is None:
        cur.execute(Q.delete_file, (row.file_id,))
    return True


def _remove_tvshow(cur, row: JfkRow, direct_paths: bool, found: Candidates) -> bool:
    if row.path_id is not None and cur.execute(_show_exists,
                                               (row.kodi_id,)).fetchone() is None:
        found.add("path", row.path_id)  # a stale row: its path may be left over (R-M4)
        return False
    if row.path_id is None or not _show_is_theirs(cur, row.kodi_id, row.path_id, direct_paths):
        found.add("path", row.path_id)  # the id was reused: their path may be left over
        return False
    if cur.execute(Q.get_tvshow_has_episodes, (row.kodi_id,)).fetchone():
        # Kodi's trigger would leave the episodes without their show and seasons
        LOG.info("jellyfin-kodi show %d keeps episodes, keeping it", row.kodi_id)
        return False
    _note_links(cur, row.kodi_id, "tvshow", found)
    for path_id, _ in cur.execute(_show_paths, (row.kodi_id,)).fetchall():
        found.add("path", path_id)
    cur.execute(Q.delete_tvshow, (row.kodi_id,))  # its trigger deletes links and seasons
    return True


def _remove_season(cur, row: JfkRow, direct_paths: bool) -> bool:
    got = cur.execute(Q.get_season_row, (row.kodi_id,)).fetchone()
    if got is None or row.parent_id is None or got[0] != row.parent_id:
        return False
    show_id = int(got[0])
    if _jellybear(cur, "tvshow", show_id) or not _show_is_theirs(cur, show_id, None,
                                                                   direct_paths):
        return False
    if cur.execute(_season_has_episodes, (show_id, row.kodi_id)).fetchone():
        return False
    cur.execute(Q.delete_season, (row.kodi_id,))
    return True


# sweep (R-M3, R-M4)

def _drop_shared(cur, table: str, row_id: int) -> bool:
    if cur.execute(_is_marked, (table, row_id)).fetchone() is not None:
        return False
    if table == "sets" and _jellybear(cur, "set", row_id):
        return False
    shared = _SHARED[table]
    for link_table, column in shared.links:
        sql = Q.get_shared_in_use.format(LinkTable=link_table, IdColumn=column)
        if cur.execute(sql, (row_id,)).fetchone() is not None:
            return False
    return cur.execute(shared.delete, (row_id,)).rowcount == 1


def _drop_path(cur, path_id: int, parent: List[Optional[int]]) -> bool:
    """Delete an unlinked path of jellyfin-kodi's add-on form; ``parent`` gets its parent."""
    got = cur.execute(_get_path, (path_id,)).fetchone()
    if got is None or not (got[0] or "").startswith(JFK_PREFIX):
        return False
    if cur.execute(_path_in_use, (path_id,)).fetchone() is not None:
        return False
    if cur.execute(_delete_path, (path_id,)).rowcount != 1:
        return False
    parent.append(None if got[1] is None else int(got[1]))
    return True
