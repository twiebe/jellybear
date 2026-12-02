"""Work per music item that does not grow with the library (M6 of the v0.3 review)."""
from jellybear.adapters.kodi_db import sql_music as M
from kodi_music_helpers import (  # noqa: F401  (music_db is a fixture)
    add, album, artist, artist_id, count, insert_foreign_artist, music_db, music_mark, rows,
    song,
)


def _traced(conn):
    seen = []
    conn.set_trace_callback(seen.append)
    return seen


def _artist_scans(statements):
    return [s for s in statements if s.strip() == M.ALL_ARTIST.strip()]


# artists by exact name

def test_known_artists_are_found_by_name_without_reading_the_artist_table(music_db):
    store, conn = music_db.store, music_db.conn
    foreign = insert_foreign_artist(conn, "Neon Drift")
    add(store, album("al0", "Warm Up", artists=("Kdev Artist",)))
    ours = artist_id(conn, "Kdev Artist")
    seen = _traced(conn)
    try:
        with store.transaction() as tx:
            al = tx.upsert(album("al1", artists=("Neon Drift", "Kdev Artist")), None)
            tx.upsert(song("so1", artists=("Kdev Artist",), album_artists=("Neon Drift",)),
                      None, al)
    finally:
        conn.set_trace_callback(None)
    assert _artist_scans(seen) == []
    assert rows(conn, "SELECT idArtist FROM album_artist WHERE idAlbum = ? ORDER BY iOrder",
                (al.kodi_id,)) == [(foreign,), (ours,)]
    assert music_mark(conn, "artist", foreign) is None
    assert count(conn, "artist", "strArtist IN ('Neon Drift', 'Kdev Artist')") == 2


def test_a_case_variant_or_new_artist_reads_the_table_once_and_matches_as_before(music_db):
    store, conn = music_db.store, music_db.conn
    foreign = insert_foreign_artist(conn, "neon drift")
    seen = _traced(conn)
    try:
        with store.transaction() as tx:
            al = tx.upsert(album("al1", artists=("Neon Drift", "New One")), None)
            tx.upsert(song("so1", artists=("NEON DRIFT", "new one")), None, al)
    finally:
        conn.set_trace_callback(None)
    assert len(_artist_scans(seen)) == 1
    new = artist_id(conn, "New One")
    assert rows(conn, "SELECT idArtist FROM album_artist WHERE idAlbum = ? ORDER BY iOrder",
                (al.kodi_id,)) == [(foreign,), (new,)]
    assert music_mark(conn, "artist", new) == "New One"
    assert count(conn, "artist", "strArtist = 'new one' COLLATE NOCASE") == 1


def test_two_rows_of_one_name_link_the_lowest(music_db):
    store, conn = music_db.store, music_db.conn
    first = insert_foreign_artist(conn, "Twin", mbid="mb-1")
    insert_foreign_artist(conn, "Twin", mbid="mb-2")
    al = add(store, album("al1", artists=("Twin",)))
    assert rows(conn, "SELECT idArtist FROM album_artist WHERE idAlbum = ?",
                (al.kodi_id,)) == [(first,)]


# album marks

def _albums_of_ours(conn, start, n):
    """``n`` mapped albums of ours, as a large library leaves them."""
    cur = conn.cursor()
    cur.execute("BEGIN")
    for i in range(start, start + n):
        title = "Kdev T%d" % i
        cur.execute("INSERT INTO album(strAlbum) VALUES (?)", (title,))
        album_id = cur.lastrowid
        cur.execute("INSERT INTO jb.shared_row(kodi_db, kodi_table, row_id, name)"
                    " VALUES ('music', 'album', ?, ?)", (album_id, "c1/" + title))
        cur.execute("INSERT INTO jb.item_map(connection_id, item_id, library_id, kodi_type,"
                    " kodi_id, kodi_db) VALUES ('c1', ?, 'LM', 'album', ?, 'music')",
                    ("al-%d" % i, album_id))
    cur.execute("COMMIT")


def _steps(conn, write):
    """SQLite VM steps (in units of 10) ``write`` takes."""
    steps = [0]

    def tick():
        steps[0] += 1
        return 0
    conn.set_progress_handler(tick, 10)
    try:
        write()
    finally:
        conn.set_progress_handler(None, 0)
    return steps[0]


def test_an_unmapped_album_is_looked_up_without_scanning_all_album_marks(music_db):
    store, conn = music_db.store, music_db.conn
    _albums_of_ours(conn, 0, 200)
    small = _steps(conn, lambda: add(store, album("new1", "Kdev New 1")))
    _albums_of_ours(conn, 200, 4000)
    large = _steps(conn, lambda: add(store, album("new2", "Kdev New 2")))
    assert large < small * 1.3, (small, large)


def test_a_lost_album_is_found_by_title_and_mark_only(music_db):
    store, conn = music_db.store, music_db.conn
    first = add(store, album("al1", "Same"))
    # another connection's album and a single of that title are not this album's row
    add(store, album("al2", "Same", cid="c2"))
    conn.execute("INSERT INTO album(strAlbum) VALUES ('Same')")
    single = conn.execute("SELECT max(idAlbum) FROM album").fetchone()[0]
    conn.execute("INSERT INTO jb.shared_row(kodi_db, kodi_table, row_id, name)"
                 " VALUES ('music', 'single', ?, 'c1/Same')", (single,))
    conn.commit()
    assert add(store, album("al1", "Same")) == first
    # a row Kodi renamed keeps its stale mark and is not reused
    conn.execute("UPDATE album SET strAlbum = 'Renamed' WHERE idAlbum = ?", (first.kodi_id,))
    conn.commit()
    again = add(store, album("al1", "Same"))
    assert again.kodi_id not in (first.kodi_id, single)
    # an empty title matches a row whose title Kodi holds as NULL, as before
    empty = add(store, album("al3", ""))
    conn.execute("UPDATE album SET strAlbum = NULL WHERE idAlbum = ?", (empty.kodi_id,))
    conn.commit()
    assert add(store, album("al3", "")) == empty


# drift repair: the mapped rows with one query per type

def _map(conn, item_id, kref):
    conn.execute("INSERT INTO jb.item_map(connection_id, item_id, library_id, kodi_type,"
                 " kodi_id, file_id, path_id, kodi_db) VALUES ('c1', ?, 'LM', ?, ?, ?, ?,"
                 " 'music')", (item_id, kref.kodi_type, kref.kodi_id, kref.file_id,
                               kref.path_id))


def test_existing_agrees_with_exists_on_a_mixed_set(music_db):
    """so1 present, so2 gone, so3's file names another item, so9 maps so1's row (so1
    owns it), so4 on a foreign path; al1 present, al2 renamed (stale mark), al3 gone; a
    single's row; ar1 present (a foreign artist row counts), ar2 gone."""
    from jellybear.domain.model import ItemRef
    store, conn = music_db.store, music_db.conn
    with store.transaction() as tx:
        refs = {"al1": tx.upsert(album("al1", "One"), None),
                "al2": tx.upsert(album("al2", "Two"), None),
                "al3": tx.upsert(album("al3", "Three"), None)}
        for n in range(1, 5):
            refs["so%d" % n] = tx.upsert(song("so%d" % n, track=n), None, refs["al1"])
        refs["ar1"] = tx.upsert(artist("ar1", "Kdev Artist"), None)
        refs["ar2"] = tx.upsert(artist("ar2", "Lost Artist"), None)
        single = tx.upsert(song("so5", album_id=None), None)
    refs["so9"] = refs["so1"]
    for item_id, kref in refs.items():
        _map(conn, item_id, kref)
    conn.execute("DELETE FROM song WHERE idSong = ?", (refs["so2"].kodi_id,))
    conn.execute("UPDATE song SET strFileName = 'so1' WHERE idSong = ?", (refs["so3"].kodi_id,))
    conn.execute("INSERT INTO path(strPath) VALUES ('/music/')")
    conn.execute("UPDATE song SET idPath = (SELECT idPath FROM path WHERE strPath = '/music/'),"
                 " strFileName = 'so4.flac' WHERE idSong = ?", (refs["so4"].kodi_id,))
    conn.execute("UPDATE album SET strAlbum = 'Renamed' WHERE idAlbum = ?",
                 (refs["al2"].kodi_id,))
    conn.execute("DELETE FROM album WHERE idAlbum = ?", (refs["al3"].kodi_id,))
    conn.execute("DELETE FROM artist WHERE idArtist = ?", (refs["ar2"].kodi_id,))
    single_album = conn.execute("SELECT idAlbum FROM song WHERE idSong = ?",
                                (single.kodi_id,)).fetchone()[0]
    _map(conn, "x-single", type(single)("album", single_album, None, None))
    conn.commit()
    items = {item_id: kref for item_id, kref in refs.items()}
    items["x-single"] = type(single)("album", single_album, None, None)
    with store.reading() as reader:
        one_by_one = {item_id for item_id, kref in items.items()
                      if reader.exists(kref, ItemRef("c1", item_id))}
        seen = _traced(conn)
        try:
            batched = reader.existing("c1", items)
        finally:
            conn.set_trace_callback(None)
    assert batched == one_by_one == {"so1", "al1", "ar1", "x-single"}
    assert len(seen) == 3       # song, album, artist
