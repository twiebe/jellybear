"""Shared lookup rows in Kodi's video DB (genre, studio, country, actor, tag, sets) and,
with the music tables and marks of sql_music, in its music DB (artist, genre).

Rows are reused by name, whoever created them. A row Jellybear inserts is marked in
``jb.shared_row`` (jellybear.db attached as ``jb``) under its ``kodi_db`` with its name,
so the mark commits with the row. Kodi reuses freed IDs, so a mark counts only while the
Kodi row still has that name. Only a row marked so that nothing links to any more is ever
deleted; foreign rows are never renamed, changed or deleted.

Names match case-insensitively the way SQLite's NOCASE does (ASCII letters only). Kodi's
unique name indexes are binary, so ``name = ? COLLATE NOCASE`` would scan the table for every
name under the write lock. Instead each table is read once per transaction, on first use, into
a dict that new rows join; SharedRows lives as long as one transaction. People and music
artists are many: one is looked up by the exact name through Kodi's index first, and the
table is read only when that misses.
"""
from __future__ import annotations

import string
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from . import sql_video as Q


_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def _fold(name: str) -> str:
    """The key SQLite's NOCASE compares by: ASCII letters lower-cased, nothing else."""
    return name.translate(_ASCII_LOWER)


class _Table(NamedTuple):
    all: str
    add: str
    delete: str
    name_of: str
    # (table, column) pairs that reference a row of this table
    links: Tuple[Tuple[str, str], ...]
    by_name: Optional[str] = None   # the id of the row with exactly this name, by index
    # more holds on a row: statements bound with the marks' args and the row id that find
    # one (M2: a music artist is held by its mapping row)
    holds: Tuple[str, ...] = ()


class _Marks(NamedTuple):
    """The mark statements of one Kodi DB. ``args`` are the leading parameters ``mark``,
    ``get``, ``unmark`` and a table's ``holds`` bind (the music ``kodi_db``); the video
    statements carry their 'video' literal and bind none. ``in_use`` is the template
    ({LinkTable}, {IdColumn}) that finds a link to a row."""
    mark: str
    get: str
    unmark: str
    in_use: str
    args: Tuple[Any, ...]


VIDEO_MARKS = _Marks(Q.mark_shared, Q.get_shared_mark, Q.unmark_shared, Q.get_shared_in_use, ())


_TABLES: Dict[str, _Table] = {
    "genre": _Table(Q.all_genre, Q.add_genre, Q.delete_genre, Q.get_genre_name, (("genre_link", "genre_id"),)),
    "studio": _Table(Q.all_studio, Q.add_studio, Q.delete_studio, Q.get_studio_name,
                     (("studio_link", "studio_id"),)),
    "country": _Table(Q.all_country, Q.add_country, Q.delete_country, Q.get_country_name,
                      (("country_link", "country_id"),)),
    "actor": _Table(Q.all_person, Q.add_person, Q.delete_person, Q.get_person_name,
                    (("actor_link", "actor_id"), ("director_link", "actor_id"),
                     ("writer_link", "actor_id")), Q.get_person_by_name),
    "tag": _Table(Q.all_tag, Q.add_tag, Q.delete_tag, Q.get_tag_name, (("tag_link", "tag_id"),)),
    "sets": _Table(Q.all_set, Q.add_set, Q.delete_set, Q.get_set_name, (("movie", "idSet"),)),
}


class SharedRows:
    """``cursor`` needs ``execute(sql, args)`` returning a sqlite3 cursor."""

    def __init__(self, cursor: Any, tables: Dict[str, _Table] = _TABLES,
                 marks: _Marks = VIDEO_MARKS) -> None:
        self._cur = cursor
        self._tables = tables
        self._marks = marks
        # table -> folded name -> ids of the rows with that name, lowest first
        self._ids: Dict[str, Dict[str, List[int]]] = {}

    def _names(self, table: str, t: _Table) -> Dict[str, List[int]]:
        ids = self._ids.get(table)
        if ids is None:
            ids = {}
            for row_id, name in self._cur.execute(t.all, ()).fetchall():
                if name is not None:
                    ids.setdefault(_fold(name), []).append(int(row_id))
            self._ids[table] = ids
        return ids

    def _table(self, name: str) -> _Table:
        try:
            return self._tables[name]
        except KeyError:
            raise ValueError("not a shared table: %r" % (name,))

    def forget(self) -> None:
        """Drop the name caches (after a savepoint rollback undid rows they hold)."""
        self._ids.clear()

    def id_for(self, table: str, name: str) -> int:
        """ID of the row named ``name`` (case-insensitive); inserted and marked if new."""
        t = self._table(table)
        if not name:
            raise ValueError("empty %s name" % table)
        if t.by_name is not None:  # an exact match wins, whether the table is read or not
            row = self._cur.execute(t.by_name, (name,)).fetchone()
            if row is not None:
                return int(row[0])
        ids = self._names(table, t)
        found = ids.get(_fold(name))
        if found:
            return found[0]
        row_id = int(self._cur.execute(t.add, (name,)).lastrowid)
        self._cur.execute(self._marks.mark, self._marks.args + (table, row_id, name))
        ids[_fold(name)] = [row_id]
        return row_id

    def _marked_name(self, table: str, row_id: int) -> Optional[str]:
        row = self._cur.execute(self._marks.get, self._marks.args + (table, row_id)).fetchone()
        return None if row is None else row[0]

    def _current_name(self, t: _Table, row_id: int) -> Optional[str]:
        row = self._cur.execute(t.name_of, (row_id,)).fetchone()
        return None if row is None else row[0]

    def is_ours(self, table: str, row_id: int) -> bool:
        """Marked as ours and the Kodi row still carries the name we gave it."""
        t = self._table(table)
        marked = self._marked_name(table, row_id)
        return marked is not None and marked == self._current_name(t, row_id)

    def release(self, table: str, row_id: int) -> None:
        """Delete the row if Jellybear created it and no link references it.

        A mark whose name no longer matches the Kodi row (the row was deleted and the ID
        reused) is dropped; the row is left alone.
        """
        t = self._table(table)
        marked = self._marked_name(table, row_id)
        if marked is None:
            return
        if marked != self._current_name(t, row_id):
            self._cur.execute(self._marks.unmark, self._marks.args + (table, row_id))
            return
        for link_table, column in t.links:
            sql = self._marks.in_use.format(LinkTable=link_table, IdColumn=column)
            if self._cur.execute(sql, (row_id,)).fetchone() is not None:
                return
        for sql in t.holds:
            if self._cur.execute(sql, self._marks.args + (row_id,)).fetchone() is not None:
                return
        self._cur.execute(t.delete, (row_id,))
        self._cur.execute(self._marks.unmark, self._marks.args + (table, row_id))
        self._forget_row(table, marked, row_id)

    def _forget_row(self, table: str, name: str, row_id: int) -> None:
        ids = self._ids.get(table, {}).get(_fold(name))
        if ids and row_id in ids:
            ids.remove(row_id)
