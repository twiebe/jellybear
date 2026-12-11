import sqlite3

from jellybear.adapters.mapping.bookmarks import BookmarkBase

F1, F2 = ("http://s/Videos/a/", "stream"), ("http://s/Videos/a/", "master.m3u8")


def test_commit_sets_base_files_and_thumbs_at_once(tmp_path):
    store = BookmarkBase(str(tmp_path / "bookmarks.db"))
    assert store.base("c1", "k") == frozenset()
    store.commit("c1", "k", {331, 106}, {F1: (7, "2026-12-11 09:30:00"), F2: None}, [], [],
                 {106: "a.jpg", 7: "x.jpg"})
    assert store.base("c1", "k") == {106, 331}
    files = store.files("c1")
    assert files[F1] == ("k", {106, 331}, (7, "2026-12-11 09:30:00"))
    assert files[F2] == ("k", {106, 331}, None)
    assert store.thumbs("c1", "k") == {106: "a.jpg"}
    store.commit("c1", "k", {331}, {F1: (7, "2026-12-11 09:30:00")}, [F2], [], {})
    assert list(store.files("c1")) == [F1] and store.thumbs("c1", "k") == {}
    assert BookmarkBase(str(tmp_path / "bookmarks.db")).base("c1", "k") == {331}


def test_a_file_table_of_beta2_gets_the_identity_columns(tmp_path):
    path = str(tmp_path / "bookmarks.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE file (connection_id TEXT NOT NULL, path TEXT NOT NULL, "
                 "name TEXT NOT NULL, key TEXT NOT NULL, seconds TEXT NOT NULL, "
                 "PRIMARY KEY (connection_id, path, name))")
    conn.execute("INSERT INTO file VALUES ('c1', 'p', 'stream', 'k', '5')")
    conn.commit()
    conn.close()
    assert BookmarkBase(path).files("c1") == {("p", "stream"): ("k", {5}, None)}


def test_items_by_key(tmp_path):
    store = BookmarkBase(str(tmp_path / "bookmarks.db"))
    store.note("c1", "AA", "movie/tmdb/603")
    store.note("c1", "bb", "movie/tmdb/603")
    store.note("c1", "cc", "movie/id/cc")
    assert store.key_of("c1", "aa") == "movie/tmdb/603"
    assert store.key_of("c2", "aa") is None
    assert store.ids_of("c1", "movie/tmdb/603") == {"aa", "bb"}
    store.commit("c1", "movie/tmdb/603", {1}, {}, [], ["AA"], {})
    assert store.ids_of("c1", "movie/tmdb/603") == {"bb"}
