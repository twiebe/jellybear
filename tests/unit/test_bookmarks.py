from jellybear.domain import bookmarks as B

SERVER = "http://jellyfin:8096"
ITEM = "334c6e0a50df245973358fed7db54cb8"


def test_encode_decode_round_trip():
    assert B.encode([331.7, 106.0, 106.2]) == "106,331"
    assert B.decode("106,331, x,") == {106, 331}
    assert B.decode(None) == frozenset()


def test_stable_key_follows_jellyfins_user_data_keys():
    # seen on Jellyfin 12.3: The Matrix answers UserData.Key "603", a movie without
    # provider ids its id, a BulkShow episode "<series id>001001"
    assert B.stable_key("movie", ITEM, {"Imdb": "tt0133093", "Tmdb": "603"}) == "movie/tmdb/603"
    assert B.stable_key("movie", ITEM, {"Imdb": "tt0133093"}) == "movie/imdb/tt0133093"
    assert B.stable_key("movie", ITEM.upper(), {}) == "movie/id/" + ITEM
    assert B.stable_key("musicvideo", ITEM, {}) == "musicvideo/id/" + ITEM
    assert B.stable_key("episode", ITEM, {}, "S" * 32, {"Tvdb": "81189", "Imdb": "tt0903747"},
                        1, 2) == "episode/tvdb/81189/001002"
    assert B.stable_key("episode", ITEM, {}, "ab" * 16, {}, 10, 3) == \
        "episode/series/%s/010003" % ("ab" * 16)
    assert B.stable_key("episode", ITEM, {}, "ab" * 16, {}, None, 3) == "episode/id/" + ITEM


def test_to_item_reads_key_chapters_and_backdrop():
    raw = {"Id": ITEM.upper(), "Type": "Episode", "SeriesId": "S1", "ParentIndexNumber": 1,
           "IndexNumber": 2, "RunTimeTicks": 6_000_000_000,
           "Chapters": [{"StartPositionTicks": 0, "ImageTag": "a"},
                        {"StartPositionTicks": 1_000_000_000}],
           "ParentBackdropItemId": "S1", "ParentBackdropImageTags": ["bt"]}
    item = B.to_item(raw, {"ProviderIds": {"Tvdb": "81189"}})
    assert item.item_id == ITEM
    assert item.key == "episode/tvdb/81189/001002"
    assert item.runtime == 600.0
    assert item.chapters == (B.Chapter(0.0, 0, "a"), B.Chapter(100.0, 1, ""))
    assert item.backdrop == ("S1", "bt")
    assert B.to_item({"Id": ITEM, "Type": "Folder"}).key == "video/id/" + ITEM


def test_from_prefs_keeps_only_our_keys():
    prefs = {"movie/tmdb/603": "106,331", "episode/series/%s/001001" % ITEM: "7",
             "tvhome": "", "skipBackLength": "10000", ITEM: "5", "movie/id/x": ""}
    assert B.from_prefs(prefs) == {"movie/tmdb/603": {106, 331},
                                   "episode/series/%s/001001" % ITEM: {7}}
    assert B.to_prefs({"movie/tmdb/603": {331, 106}, "movie/id/x": set()}, "a" * 32) == \
        {"movie/tmdb/603": "106,331", B.MARKER: "a" * 32}


def test_merge_keeps_adds_of_both_sides_and_drops_removals_of_either():
    base = {10, 20, 30}
    local = {10, 20, 40}      # 30 removed here, 40 added
    server = {10, 30, 50}     # 20 removed elsewhere, 50 added
    assert B.merge(base, local, server) == {10, 40, 50}
    assert B.merge(set(), {1}, {2}) == {1, 2}           # never synced: union


def test_item_of_stream_dir_direct_transcode_and_options():
    assert B.item_of_stream_dir(SERVER, SERVER + "/Videos/%s/" % ITEM) == ITEM
    assert B.item_of_stream_dir(SERVER + "/", SERVER + "/videos/%s/" % ITEM.upper()) == ITEM
    assert B.item_of_stream_dir(SERVER, SERVER + "/Videos/%s/|verifypeer=false" % ITEM) == ITEM
    assert B.item_of_stream_dir("http://other:8096", SERVER + "/Videos/%s/" % ITEM) is None
    assert B.item_of_stream_dir(SERVER, SERVER + "/Audio/%s/" % ITEM) is None


def test_kodi_file_key_drops_the_query_and_keeps_protocol_options():
    url = SERVER + "/Videos/%s/stream?static=true&playSessionId=p&ApiKey=t" % ITEM
    assert B.kodi_file_key(url) == (SERVER + "/Videos/%s/" % ITEM, "stream")
    assert B.kodi_file_key(url + "|verifypeer=false") == \
        (SERVER + "/Videos/%s/|verifypeer=false" % ITEM, "stream")
    assert B.kodi_file_key(SERVER + "/videos/%s/master.m3u8?x=1" % ITEM) == \
        (SERVER + "/videos/%s/" % ITEM, "master.m3u8")


def test_thumb_for_prefers_chapter_image_then_backdrop():
    item = B.BookmarkItem(ITEM, "k", 600, (B.Chapter(0, 0, "a"), B.Chapter(100, 1, "b"),
                                           B.Chapter(300, 2, "")), (ITEM, "bd"))
    assert B.thumb_for(50, item, SERVER) == SERVER + "/Items/%s/Images/Chapter/0?tag=a" % ITEM
    assert B.thumb_for(350, item, SERVER) == SERVER + "/Items/%s/Images/Chapter/1?tag=b" % ITEM
    no_chapters = B.BookmarkItem(ITEM, "k", 600, (), ("S1", "bd"))
    assert B.thumb_for(50, no_chapters, SERVER) == SERVER + "/Items/S1/Images/Backdrop/0?tag=bd"
    assert B.thumb_for(50, B.BookmarkItem(ITEM, "k"), SERVER) == ""


def test_kodi_thumb():
    assert B.kodi_thumb("special://masterprofile/Thumbnails/Video/Bookmarks/80d1bb09_106.jpg")
    assert not B.kodi_thumb("http://s/Items/x/Images/Chapter/0")
    assert not B.kodi_thumb("")


ODD_IDS = ["603", "tt0133093", "a/b", "x y", "ü", "%2F", "a%b/c", ".."]


def test_every_stable_key_survives_the_server_round_trip():
    keys = [B.stable_key("movie", ITEM, {"Tmdb": v}) for v in ODD_IDS]
    keys += [B.stable_key("episode", ITEM, {}, "S1", {"Tvdb": v}, 1, 2) for v in ODD_IDS]
    keys += [B.stable_key("episode", ITEM, {}, "S1", {"Tvdb": "9"}, s, e)
             for s, e in [(1, 1001), (1000, 1), (0, 0), (100, 1001), (1001, 1)]]
    marks = {k: {7} for k in keys}
    assert len(set(keys)) == len(keys)
    assert B.from_prefs(B.to_prefs(marks, "a" * 32)) == marks
    assert all(B.is_key(k) for k in keys)


def test_large_episode_numbers_do_not_collide():
    key = lambda s, e: B.stable_key("episode", ITEM, {}, "S1", {"Tvdb": "9"}, s, e)
    assert key(1001, 1) != key(100, 1001)
    assert key(1, 2) == "episode/tvdb/9/001002"          # Jellyfin's own form stays
    assert key(-1, 2) == "episode/id/" + ITEM


def test_the_document_id_goes_out_with_every_document_and_is_no_item_key():
    prefs = B.to_prefs({}, "0123456789abcdef" * 2)
    assert B.doc_id(prefs) == "0123456789abcdef" * 2
    assert B.doc_id({"movie/tmdb/603": "1"}) is None
    assert B.doc_id({B.MARKER: "1"}) is None             # 0.4.1~beta3's marker: no id
    assert B.from_prefs(prefs) == {}
    assert not B.is_key(B.MARKER)


def test_an_episode_without_its_series_gets_no_key():
    raw = {"Id": ITEM, "Type": "Episode", "SeriesId": "S1", "ParentIndexNumber": 1,
           "IndexNumber": 2}
    assert B.to_item(raw).key == ""
    assert B.to_item(raw, {"ProviderIds": {}}).key == "episode/series/s1/001002"
