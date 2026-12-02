"""jellyfin-kodi's rows in Kodi's music DB (MyMusic), removed through its mapping.

A song is theirs only while its ids match the mapping (idSong and idPath) and its path is
jellyfin-kodi's (R-M1): ``<server>/Audio/<jellyfin_id>/`` in either mode, in direct-path
mode also a real path, neither that http form nor ``plugin://``. Jellybear's rows are never
touched (R-M2): rows in ``jb.item_map`` and the artist, genre and album marks in
``jb.shared_row`` are skipped.

A song goes alone; Kodi's trigger deletes its artist and genre links and its art. Its
album, artists, genres and path are recorded as candidates, as are the mapped album and
artist rows; ``sweep`` deletes those nothing links any more (R-M3): an album without songs
(Kodi's tgrDeleteAlbum would take every song along), an artist without song or album link
and not Kodi's [Missing Tag], a genre without song, a path without song in jellyfin-kodi's
http form only (R-M4; music paths have no parent). Kodi's triggers write ``removed_link``
for the dropped artist links, as for the music writer's own removals.
"""
from __future__ import annotations

import re
from typing import Callable, ContextManager, Dict, NamedTuple, Optional, Set, Tuple

from ...domain.jellyfin_kodi import JfkRow
from . import sql_music as M
from .jfk_common import attempt

_PLUGIN = "plugin://"
_AUDIO_PATH = re.compile(r"^https?://.+/Audio/([0-9a-f]{32})/$")


class _Shared(NamedTuple):
    delete: str
    marks: Tuple[str, ...]               # jb.shared_row kodi_table of Jellybear's marks
    mapped: Optional[str]                # jb.item_map kodi_type of Jellybear's items
    links: Tuple[Tuple[str, str], ...]   # (table, column) that reference a row


# in sweep order: an album's artists become candidates when it goes
_SHARED: Dict[str, _Shared] = {
    "album": _Shared(M.DELETE_ALBUM, ("album", "single"), "album", (("song", "idAlbum"),)),
    "artist": _Shared(M.DELETE_ARTIST, ("artist",), "artist",
                      (("song_artist", "idArtist"), ("album_artist", "idArtist"))),
    "genre": _Shared(M.DELETE_GENRE, ("genre",), None, (("song_genre", "idGenre"),)),
}

_is_jellybear = """
SELECT      1
FROM        jb.item_map
WHERE       kodi_db = 'music'
AND         kodi_type = ?
AND         kodi_id = ?
LIMIT       1
"""
_is_marked = """
SELECT      1
FROM        jb.shared_row
WHERE       kodi_db = 'music'
AND         kodi_table = ?
AND         row_id = ?
"""
_get_path = """
SELECT      strPath
FROM        path
WHERE       idPath = ?
"""
_delete_path = """
DELETE FROM     path
WHERE           idPath = ?
AND             strPath LIKE '%/Audio/%/'
"""


class Candidates:
    """Shared rows and paths the removed songs linked or the mapping named."""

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
    """Delete the song of ``row`` if it is jellyfin-kodi's; True if it went.

    An album or artist row is only recorded in ``found``: a shared row, deleted by
    ``sweep`` once unlinked (False here)."""
    kind = row.media_type
    if row.kodi_db != "music" or row.kodi_id is None:
        return False
    if _jellybear(cur, kind, row.kodi_id):
        return False
    if kind in ("album", "artist"):
        found.add(kind, row.kodi_id)
        return False
    if kind == "song":
        return _remove_song(cur, row, direct_paths, found)
    return False


def sweep(cur, found: Candidates, item: Callable[[str], ContextManager[None]]) -> int:
    """Delete the candidates nothing links any more, each in its own ``item`` savepoint.

    Returns how many albums, artists and genres went (paths not counted); ``found`` is
    cleared."""
    gone = 0
    try:
        missing_tag = cur.execute(M.GET_MISSING_TAG, (M.MISSING_TAG,)).fetchone()
        keep = None if missing_tag is None else int(missing_tag[0])
        for table in _SHARED:
            for row_id in sorted(found.rows[table]):
                if table == "artist" and row_id == keep:
                    continue
                if attempt(item, "%s %d" % (table, row_id),
                            lambda t=table, i=row_id: _drop_shared(cur, t, i, found)):
                    gone += 1
        for path_id in sorted(found.paths):
            attempt(item, "path %d" % path_id, lambda p=path_id: _drop_path(cur, p))
    finally:
        found.clear()
    return gone


# identity (R-M1, R-M2)

def _jellybear(cur, kodi_type: str, kodi_id: int) -> bool:
    return cur.execute(_is_jellybear, (kodi_type, kodi_id)).fetchone() is not None


def _their_path(path: str, jellyfin_id: str, direct_paths: bool) -> bool:
    """Their http form with the row's id in either mode (the id is proof on its own); a
    real path only in direct-path mode."""
    audio = _AUDIO_PATH.match(path)
    if audio is not None:
        return audio.group(1) == jellyfin_id
    return direct_paths and bool(path) and not path.startswith(_PLUGIN)


def _remove_song(cur, row: JfkRow, direct_paths: bool, found: Candidates) -> bool:
    got = cur.execute(M.GET_SONG_PATH, (row.kodi_id,)).fetchone()
    if got is None:
        found.add("path", row.path_id)  # a stale row: its path may be left over (R-M4)
        return False
    album_id, path_id, path = got
    if path_id != row.path_id or not _their_path(path or "", row.jellyfin_id, direct_paths):
        found.add("path", row.path_id)  # the id was reused: their path may be left over
        return False
    for (artist_id,) in cur.execute(M.GET_SONG_ARTISTS, (row.kodi_id,)).fetchall():
        found.add("artist", artist_id)
    for (genre_id,) in cur.execute(M.GET_SONG_GENRES, (row.kodi_id,)).fetchall():
        found.add("genre", genre_id)
    found.add("album", album_id)
    found.add("path", path_id)
    cur.execute(M.DELETE_SONG, (row.kodi_id,))  # Kodi's trigger: links and art
    return True


# sweep (R-M3, R-M4)

def _drop_shared(cur, table: str, row_id: int, found: Candidates) -> bool:
    shared = _SHARED[table]
    for mark in shared.marks:
        if cur.execute(_is_marked, (mark, row_id)).fetchone() is not None:
            return False
    if shared.mapped is not None and _jellybear(cur, shared.mapped, row_id):
        return False
    for link_table, column in shared.links:
        sql = M.GET_SHARED_IN_USE.format(LinkTable=link_table, IdColumn=column)
        if cur.execute(sql, (row_id,)).fetchone() is not None:
            return False
    artists = []
    if table == "album":
        artists = [r[0] for r in cur.execute(M.GET_ALBUM_ARTISTS, (row_id,)).fetchall()]
    # Kodi's triggers: album_artist, album_source, art; an artist's discography and art
    if cur.execute(shared.delete, (row_id,)).rowcount != 1:
        return False
    for artist_id in artists:
        found.add("artist", artist_id)
    return True


def _drop_path(cur, path_id: int) -> bool:
    """Delete an unlinked path of jellyfin-kodi's http form."""
    got = cur.execute(_get_path, (path_id,)).fetchone()
    if got is None or _AUDIO_PATH.match(got[0] or "") is None:
        return False
    if cur.execute(M.GET_PATH_HAS_SONGS, (path_id,)).fetchone() is not None:
        return False
    return cur.execute(_delete_path, (path_id,)).rowcount == 1
