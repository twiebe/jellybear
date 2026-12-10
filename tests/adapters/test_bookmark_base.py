from jellybear.adapters.mapping.bookmarks import BookmarkBase

F1, F2 = ("http://s/Videos/a/", "stream"), ("http://s/Videos/a/", "master.m3u8")


def test_commit_sets_base_files_and_thumbs_at_once(tmp_path):
    store = BookmarkBase(str(tmp_path / "bookmarks.db"))
    assert store.base("c1", "k") == frozenset() and not store.has_bases("c1")
    store.commit("c1", "k", {331, 106}, [F1, F2], [], [], {106: "a.jpg", 7: "x.jpg"})
    assert store.base("c1", "k") == {106, 331}
    assert store.files("c1", "k") == {F1: ("k", {106, 331}), F2: ("k", {106, 331})}
    assert store.thumbs("c1", "k") == {106: "a.jpg"}
    assert store.has_bases("c1") and not store.has_bases("c2")
    store.commit("c1", "k", {331}, [F1], [F2], [], {})
    assert store.files("c1") == {F1: ("k", {331})}
    assert store.thumbs("c1", "k") == {}
    assert BookmarkBase(str(tmp_path / "bookmarks.db")).base("c1", "k") == {331}
    store.commit("c1", "k", set(), [F1], [], [], {})
    assert not store.has_bases("c1")


def test_items_by_key(tmp_path):
    store = BookmarkBase(str(tmp_path / "bookmarks.db"))
    store.note("c1", "AA", "movie/tmdb/603")
    store.note("c1", "bb", "movie/tmdb/603")
    store.note("c1", "cc", "movie/id/cc")
    assert store.key_of("c1", "aa") == "movie/tmdb/603"
    assert store.key_of("c2", "aa") is None
    assert store.ids_of("c1", "movie/tmdb/603") == {"aa", "bb"}
    store.commit("c1", "movie/tmdb/603", {1}, [], [], ["AA"], {})
    assert store.ids_of("c1", "movie/tmdb/603") == {"bb"}
