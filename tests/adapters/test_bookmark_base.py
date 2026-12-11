import sqlite3

from jellybear.adapters.mapping.bookmarks import BookmarkBase


def test_commit_sets_base_and_thumbs_at_once(tmp_path):
    store = BookmarkBase(str(tmp_path / "bookmarks.db"))
    assert store.base("c1", "k") == frozenset()
    store.commit("c1", "k", {331, 106}, "a" * 32, [], {106: "a.jpg", 7: "x.jpg"})
    assert store.base("c1", "k") == {106, 331}
    assert (store.doc_of("c1", "k"), store.doc_of("c1", "other")) == ("a" * 32, None)
    assert store.thumbs("c1", "k") == {106: "a.jpg"}
    store.commit("c1", "k", {331}, "b" * 32, [], {})
    assert store.thumbs("c1", "k") == {}
    assert BookmarkBase(str(tmp_path / "bookmarks.db")).base("c1", "k") == {331}


def test_the_tables_of_earlier_betas_are_brought_along(tmp_path):
    path = str(tmp_path / "bookmarks.db")
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE file (connection_id TEXT, path TEXT, name TEXT);"
        "CREATE TABLE doc (connection_id TEXT PRIMARY KEY, doc_id TEXT NOT NULL);"
        "CREATE TABLE base (connection_id TEXT NOT NULL, key TEXT NOT NULL, "
        "seconds TEXT NOT NULL, PRIMARY KEY (connection_id, key));"
        "INSERT INTO base VALUES ('c1', 'k', '5');")
    conn.commit()
    conn.close()
    store = BookmarkBase(path)
    assert (store.base("c1", "k"), store.doc_of("c1", "k")) == ({5}, None)
    conn = sqlite3.connect(path)
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name IN ('file', 'doc')"
                            ).fetchall()
    conn.close()


def test_items_by_key(tmp_path):
    store = BookmarkBase(str(tmp_path / "bookmarks.db"))
    store.note("c1", "AA", "movie/tmdb/603")
    store.note("c1", "bb", "movie/tmdb/603")
    store.note("c1", "cc", "movie/id/cc")
    assert store.key_of("c1", "aa") == "movie/tmdb/603"
    assert store.key_of("c2", "aa") is None
    assert store.ids_of("c1", "movie/tmdb/603") == {"aa", "bb"}
    store.commit("c1", "movie/tmdb/603", {1}, "a" * 32, ["AA"], {})
    assert store.ids_of("c1", "movie/tmdb/603") == {"bb"}
