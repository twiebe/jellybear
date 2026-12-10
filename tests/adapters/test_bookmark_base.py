from jellybear.adapters.mapping.bookmarks import BookmarkBase


def test_base_round_trip_per_connection(tmp_path):
    store = BookmarkBase(str(tmp_path / "bookmarks.db"))
    assert store.base("c1", "movie/tmdb/603") == frozenset()
    store.set_base("c1", "movie/tmdb/603", {331, 106})
    store.set_base("c2", "movie/tmdb/603", {1})
    assert store.base("c1", "movie/tmdb/603") == {106, 331}
    store.set_base("c1", "movie/tmdb/603", set())
    assert store.base("c1", "movie/tmdb/603") == frozenset()
    assert BookmarkBase(str(tmp_path / "bookmarks.db")).base("c2", "movie/tmdb/603") == {1}


def test_items_by_key(tmp_path):
    store = BookmarkBase(str(tmp_path / "bookmarks.db"))
    store.note("c1", "AA", "movie/tmdb/603")
    store.note("c1", "bb", "movie/tmdb/603")
    store.note("c1", "cc", "movie/id/cc")
    assert store.key_of("c1", "aa") == "movie/tmdb/603"
    assert store.key_of("c2", "aa") is None
    assert store.ids_of("c1", "movie/tmdb/603") == {"aa", "bb"}
    store.forget_ids("c1", ["AA"])
    assert store.ids_of("c1", "movie/tmdb/603") == {"bb"}


def test_thumbs_follow_the_kept_seconds(tmp_path):
    store = BookmarkBase(str(tmp_path / "bookmarks.db"))
    store.remember_thumbs("c1", "k", {10: "a.jpg", 20: "b.jpg"}, keep=[10, 20])
    store.remember_thumbs("c1", "k", {}, keep=[20])
    assert store.thumbs("c1", "k") == {20: "b.jpg"}
    store.remember_thumbs("c1", "k", {}, keep=[])
    assert store.thumbs("c1", "k") == {}

