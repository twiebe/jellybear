from jellybear.adapters.kodi_db.shared_rows import SharedRows
from jellybear.domain.model import KodiRef
from kodi_video_helpers import (
    add, boxset, count, insert_foreign_movie, marks, movie, one, remove,
)
from shared_marks import is_marked


def set_of(conn, ref):
    return one(conn, "SELECT idSet FROM movie WHERE idMovie = ?", (ref.kodi_id,))[0]


def set_id(conn, name):
    row = one(conn, "SELECT idSet FROM sets WHERE strSet = ?", (name,))
    return row[0] if row else None


def test_set_shared_by_name_with_foreign_set(db, store):
    c = db.conn
    c.execute("INSERT INTO sets(strSet, strOverview) VALUES ('Alien', 'Kodi''s own')")
    alien = set_id(c, "Alien")
    foreign = insert_foreign_movie(c)
    c.execute("UPDATE movie SET idSet = ? WHERE idMovie = ?", (alien, foreign.kodi_id))
    lonely = insert_foreign_movie(c, "/media/movies/Other.mkv", "/media/other/")
    m1 = add(store, movie("m1"))
    ref = add(store, boxset("b1", "alien"), members=[m1, lonely])
    assert ref == KodiRef("set", alien, None, None)
    assert set_of(c, m1) == alien
    assert set_of(c, lonely) is None  # foreign movies never join through us
    assert count(c, "sets") == 1
    # a foreign set is not renamed, not overwritten and not marked
    assert one(c, "SELECT strSet, strOverview FROM sets WHERE idSet = ?", (alien,)) == (
        "Alien", "Kodi's own")
    assert count(c, "art", "media_type = 'set'") == 0
    assert not is_marked(db.mapping, "sets", alien)
    remove(store, ref, children=[m1, foreign])  # the foreign movie is not ours: kept
    assert set_of(c, m1) is None and set_of(c, foreign) == alien
    assert set_id(c, "Alien") == alien
    # nothing links the foreign set any more: still never deleted
    remove(store, m1)
    c.execute("UPDATE movie SET idSet = NULL WHERE idMovie = ?", (foreign.kodi_id,))
    add(store, boxset("b1", "Alien"), members=[add(store, movie("m2"))])
    remove(store, KodiRef("set", alien, None, None))
    assert set_id(c, "Alien") == alien


def test_our_empty_set_is_deleted_on_last_member_removal(db, store):
    c = db.conn
    m1 = add(store, movie("m1"))
    m2 = add(store, movie("m2"))
    ref = add(store, boxset(), members=[m1, m2])
    assert set_of(c, m1) == ref.kodi_id == set_of(c, m2)
    assert one(c, "SELECT strSet, strOverview FROM sets WHERE idSet = ?", (ref.kodi_id,)) == (
        "Kdev Saga", "All of them.")
    assert one(c, "SELECT url FROM art WHERE media_id = ? AND media_type = 'set'",
               (ref.kodi_id,)) == ("http://s/set.jpg",)
    with store.transaction():
        assert SharedRows(c).is_ours("sets", ref.kodi_id)
    remove(store, m1)
    assert set_id(c, "Kdev Saga") == ref.kodi_id
    remove(store, m2)
    assert set_id(c, "Kdev Saga") is None
    assert count(c, "art", "media_type = 'set'") == 0
    assert not is_marked(db.mapping, "sets", ref.kodi_id)
    # the later remove of the BoxSet itself is a no-op
    remove(store, ref)
    assert marks(c, "sets") == 0 and count(c, "sets") == 0


def test_remove_boxset_clears_our_movies_and_releases_our_set(db, store):
    c = db.conn
    m1 = add(store, movie("m1"))
    ref = add(store, boxset(), members=[m1])
    remove(store, ref, children=[m1])
    assert set_of(c, m1) is None
    assert count(c, "sets") == 0 and marks(c, "sets") == 0


def test_our_set_linked_by_a_foreign_movie_is_kept(db, store):
    c = db.conn
    m1 = add(store, movie("m1"))
    ref = add(store, boxset(), members=[m1])
    foreign = insert_foreign_movie(c)
    c.execute("UPDATE movie SET idSet = ? WHERE idMovie = ?", (ref.kodi_id, foreign.kodi_id))
    remove(store, ref, children=[m1, foreign])
    assert set_of(c, m1) is None and set_of(c, foreign) == ref.kodi_id
    assert set_id(c, "Kdev Saga") == ref.kodi_id


def test_membership_follows_members_and_rename(db, store):
    c = db.conn
    m1 = add(store, movie("m1"))
    m2 = add(store, movie("m2"))
    ref = add(store, boxset(), members=[m1, m2])
    again = add(store, boxset(), ref, members=[m2])
    assert again == ref
    assert set_of(c, m1) is None and set_of(c, m2) == ref.kodi_id
    renamed = add(store, boxset(title="Kdev Saga Complete"), ref, members=[m1, m2])
    assert renamed.kodi_id != ref.kodi_id
    assert set_of(c, m1) == renamed.kodi_id == set_of(c, m2)
    assert set_id(c, "Kdev Saga") is None  # ours and empty: released
    # a movie update keeps its set
    add(store, movie("m1", title="Changed"), m1)
    assert set_of(c, m1) == renamed.kodi_id
    # no own member left: the set goes
    add(store, boxset(title="Kdev Saga Complete"), renamed, members=[])
    assert count(c, "sets") == 0 and marks(c, "sets") == 0
    assert set_of(c, m1) is None and set_of(c, m2) is None


def test_movie_moved_to_another_set_releases_the_old_one(db, store):
    c = db.conn
    m1 = add(store, movie("m1"))
    first = add(store, boxset("b1", "Kdev A"), members=[m1])
    second = add(store, boxset("b2", "Kdev B"), members=[m1])
    assert set_of(c, m1) == second.kodi_id
    assert set_id(c, "Kdev A") is None and first.kodi_id != second.kodi_id


def test_remove_boxset_without_children_only_releases(db, store):
    c = db.conn
    m1 = add(store, movie("m1"))
    ref = add(store, boxset(), members=[m1])
    remove(store, ref)
    assert set_of(c, m1) == ref.kodi_id  # not listed: untouched, so the set stays linked
    assert set_id(c, "Kdev Saga") == ref.kodi_id


def test_same_named_sets_of_two_connections_keep_each_others_members(db, store):
    c = db.conn
    a1 = add(store, movie("a1", cid="c1"))
    b1 = add(store, movie("b1", cid="c2"))
    a_set = add(store, boxset("ba", "Alien Collection", cid="c1"), members=[a1])
    b_set = add(store, boxset("bb", "Alien Collection", cid="c2"), members=[b1])
    assert a_set.kodi_id == b_set.kodi_id
    assert set_of(c, a1) == a_set.kodi_id == set_of(c, b1)
    # upserting one connection's boxset keeps the other's members
    add(store, boxset("ba", "Alien Collection", cid="c1"), a_set, members=[a1])
    assert set_of(c, b1) == b_set.kodi_id
    add(store, boxset("bb", "Alien Collection", cid="c2"), b_set, members=[b1])
    assert set_of(c, a1) == a_set.kodi_id
    # a rename of c1's collection moves only c1's movies
    renamed = add(store, boxset("ba", "Alien Saga", cid="c1"), a_set, members=[a1])
    assert set_of(c, a1) == renamed.kodi_id and set_of(c, b1) == b_set.kodi_id
    add(store, boxset("ba", "Alien Collection", cid="c1"), renamed, members=[a1])
    assert set_id(c, "Alien Saga") is None
    # removing c1's boxset clears only its listed members; c2 still links the set
    remove(store, a_set, children=[a1])
    assert set_of(c, a1) is None and set_of(c, b1) == b_set.kodi_id
    assert set_id(c, "Alien Collection") == b_set.kodi_id
    remove(store, b_set, children=[b1])
    assert set_of(c, b1) is None and set_id(c, "Alien Collection") is None
    assert marks(c, "sets") == 0


def test_own_set_members_are_the_connections_movies_in_that_set(db, store):
    c = db.conn
    a1 = add(store, movie("a1", cid="c1"))
    a2 = add(store, movie("a2", cid="c1"))
    add(store, movie("a3", cid="c1"))                   # in no set
    b1 = add(store, movie("b1", cid="c2"))
    foreign = insert_foreign_movie(c)
    box = add(store, boxset("ba", "Alien Collection", cid="c1"), members=[a1, a2])
    add(store, boxset("bb", "Alien Collection", cid="c2"), members=[b1])
    c.execute("UPDATE movie SET idSet = ? WHERE idMovie = ?", (box.kodi_id, foreign.kodi_id))
    with store.transaction() as tx:
        members = tx.own_set_members(box, "c1")
        assert sorted(m.kodi_id for m in members) == sorted([a1.kodi_id, a2.kodi_id])
        assert {(m.file_id, m.path_id) for m in members} == {(a1.file_id, a1.path_id),
                                                            (a2.file_id, a2.path_id)}
        tx.remove(box, children=members)
    assert set_of(c, a1) is None and set_of(c, a2) is None
    assert set_of(c, b1) == box.kodi_id and set_of(c, foreign) == box.kodi_id
