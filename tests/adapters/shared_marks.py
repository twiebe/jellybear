"""The marks Jellybear keeps for rows it created in Kodi's tables (``shared_row``).

The store has no API for them: the Kodi writers edit the table through the attached
database. Tests read and write it the same way, through the store's connection.
"""


def mark_shared(store, table, row_id, name, *, kodi_db="video"):
    store._db.execute("INSERT INTO shared_row(kodi_db, kodi_table, row_id, name) VALUES(?,?,?,?)"
                      " ON CONFLICT(kodi_db, kodi_table, row_id) DO UPDATE SET name=excluded.name",
                      (kodi_db, table, row_id, name))


def is_marked(store, table, row_id, name=None, *, kodi_db="video"):
    row = store._db.execute("SELECT name FROM shared_row WHERE kodi_db=? AND kodi_table=?"
                            " AND row_id=?", (kodi_db, table, row_id)).fetchone()
    return row is not None and (name is None or row[0] == name)


def unmark_shared(store, table, row_id, *, kodi_db="video"):
    store._db.execute("DELETE FROM shared_row WHERE kodi_db=? AND kodi_table=? AND row_id=?",
                      (kodi_db, table, row_id))
