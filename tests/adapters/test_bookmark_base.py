import sqlite3

from jellybear.adapters.mapping.bookmarks import BookmarkBase


def test_commit_sets_base_and_thumbs_at_once(tmp_path):
    store = BookmarkBase(str(tmp_path / "bookmarks.db"))
    assert store.base("c1", "k") == frozenset()
    store.commit("c1", "k", {331, 106}, [], {106: "a.jpg", 7: "x.jpg"})
    assert store.base("c1", "k") == {106, 331}
    assert store.thumbs("c1", "k") == {106: "a.jpg"}
    store.commit("c1", "k", {331}, [], {})
    assert store.thumbs("c1", "k") == {}
    assert BookmarkBase(str(tmp_path / "bookmarks.db")).base("c1", "k") == {331}


def test_document_id_per_connection(tmp_path):
    store = BookmarkBase(str(tmp_path / "bookmarks.db"))
    assert store.doc_id("c1") is None
    store.set_doc_id("c1", "a" * 32)
    store.set_doc_id("c1", "b" * 32)
    assert (store.doc_id("c1"), store.doc_id("c2")) == ("b" * 32, None)


def test_the_file_table_of_earlier_betas_goes(tmp_path):
    path = str(tmp_path / "bookmarks.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE file (connection_id TEXT, path TEXT, name TEXT)")
    conn.commit()
    conn.close()
    BookmarkBase(path)
    conn = sqlite3.connect(path)
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'file'").fetchall()
    conn.close()


def test_items_by_key(tmp_path):
    store = BookmarkBase(str(tmp_path / "bookmarks.db"))
    store.note("c1", "AA", "movie/tmdb/603")
    store.note("c1", "bb", "movie/tmdb/603")
    store.note("c1", "cc", "movie/id/cc")
    assert store.key_of("c1", "aa") == "movie/tmdb/603"
    assert store.key_of("c2", "aa") is None
    assert store.ids_of("c1", "movie/tmdb/603") == {"aa", "bb"}
    store.commit("c1", "movie/tmdb/603", {1}, ["AA"], {})
    assert store.ids_of("c1", "movie/tmdb/603") == {"bb"}
