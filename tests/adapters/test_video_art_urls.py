from jellybear.adapters.kodi_db.routed_store import RoutedLibraryStore

PREFIX = "http://jf:8096/"


def art(db, media_id, media_type, kind, url):
    db.conn.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, ?, ?, ?)",
                    (media_id, media_type, kind, url))
    db.conn.commit()


def test_art_urls_lists_our_servers_library_art_newest_first(db, store):
    art(db, 1, "movie", "poster", PREFIX + "Items/m1/Images/Primary/0?tag=a")
    art(db, 1, "movie", "fanart", PREFIX + "Items/m1/Images/Backdrop/0?tag=b|verifypeer=false")
    art(db, 2, "set", "poster", PREFIX + "Items/b1/Images/Primary/0")
    art(db, 3, "tvshow", "banner", PREFIX + "Items/s1/Images/Banner/0")
    art(db, 4, "season", "poster", PREFIX + "Items/s1/Images/Primary/0")    # shared url
    art(db, 5, "episode", "thumb", PREFIX + "Items/e1/Images/Primary/0")
    art(db, 6, "musicvideo", "clearlogo", PREFIX + "Items/v1/Images/Logo/0")
    art(db, 7, "tvshow", "poster", PREFIX + "Items/s1/Images/Primary/0")
    art(db, 8, "actor", "thumb", PREFIX + "Items/p1/Images/Primary/0")      # cast
    art(db, 9, "movie", "icon", PREFIX + "Items/m9/Images/Primary/0")       # not shown
    art(db, 10, "movie", "poster", "http://other:8096/Items/x/Images/Primary/0")
    art(db, 11, "movie", "poster", "http://jf:80961/Items/y/Images/Primary/0")
    with store.reading() as reader:
        urls = reader.art_urls(PREFIX)
    assert urls == [
        PREFIX + "Items/s1/Images/Primary/0",
        PREFIX + "Items/v1/Images/Logo/0",
        PREFIX + "Items/e1/Images/Primary/0",
        PREFIX + "Items/s1/Images/Banner/0",
        PREFIX + "Items/b1/Images/Primary/0",
        PREFIX + "Items/m1/Images/Backdrop/0?tag=b|verifypeer=false",
        PREFIX + "Items/m1/Images/Primary/0?tag=a",
    ]


def test_a_prefix_with_like_wildcards_matches_only_itself(db, store):
    art(db, 1, "movie", "poster", "http://j_f:8096/Items/m1/Images/Primary/0")
    art(db, 2, "movie", "poster", "http://jxf:8096/Items/m2/Images/Primary/0")
    with store.reading() as reader:
        assert reader.art_urls("http://j_f:8096/") == ["http://j_f:8096/Items/m1/Images/Primary/0"]


def test_the_routed_reader_asks_the_video_db(db, store):
    art(db, 1, "movie", "poster", PREFIX + "Items/m1/Images/Primary/0")
    with RoutedLibraryStore(store, None).reading() as reader:
        assert reader.art_urls(PREFIX) == [PREFIX + "Items/m1/Images/Primary/0"]
