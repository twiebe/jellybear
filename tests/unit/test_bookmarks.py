import sqlite3

from jellybear.adapters.kodi_db import bookmarks as KB
from jellybear.domain import bookmarks as B

SERVER = "http://jellyfin:8096"
ITEM = "334c6e0a50df245973358fed7db54cb8"


def test_encode_decode_round_trip():
    assert B.encode([331.7, 106.0, 106.2]) == "106,331"
    assert B.decode("106,331, x,") == {106, 331}
    assert B.decode(None) == frozenset()


def test_from_prefs_keeps_only_item_ids():
    prefs = {ITEM: "106,331", "tvhome": "", "skipBackLength": "10000", "a" * 32: ""}
    assert B.from_prefs(prefs) == {ITEM: {106, 331}}


def test_merge_keeps_adds_of_both_sides_and_drops_removals_of_either():
    base = {10, 20, 30}
    local = {10, 20, 40}      # 30 removed here, 40 added
    server = {10, 30, 50}     # 20 removed elsewhere, 50 added
    assert B.merge(base, local, server) == {10, 40, 50}


def test_item_of_stream_dir_direct_transcode_and_options():
    assert B.item_of_stream_dir(SERVER, SERVER + "/Videos/%s/" % ITEM) == ITEM
    assert B.item_of_stream_dir(SERVER + "/", SERVER + "/videos/%s/" % ITEM.upper()) == ITEM
    assert B.item_of_stream_dir(SERVER, SERVER + "/Videos/%s/|verifypeer=false" % ITEM) == ITEM
    assert B.item_of_stream_dir("http://other:8096", SERVER + "/Videos/%s/" % ITEM) is None
    assert B.item_of_stream_dir(SERVER, SERVER + "/Audio/%s/" % ITEM) is None


def test_kodi_crc_matches_the_thumb_kodi_21_wrote():
    # kodi-dev K21: special://masterprofile/Thumbnails/Video/Bookmarks/80d1bb09_106.jpg
    path = "plugin://plugin.video.jellybear/play/988e5ca5e94d4eab99d0527a6191af7c/movie/" + ITEM
    assert B.kodi_crc(path) == "80d1bb09"


def _kodi_db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        "CREATE TABLE path (idPath integer primary key, strPath text);"
        "CREATE TABLE files (idFile integer primary key, idPath integer, strFilename text);"
        "CREATE TABLE bookmark (idBookmark integer primary key, idFile integer,"
        " timeInSeconds double, totalTimeInSeconds double, thumbNailImage text,"
        " player text, playerState text, type integer);")
    return conn


def test_replace_read_and_wipe():
    conn = _kodi_db()
    path, name = KB.stream_key(SERVER, ITEM)
    KB.replace(conn, path, name, [KB.Mark(331, 600, "", ""), KB.Mark(106, 600, "t.jpg", "")])
    conn.execute("INSERT INTO bookmark(idFile, timeInSeconds, type) VALUES (1, 50, 1)")
    marks = KB.read(conn, SERVER)
    assert [(m.seconds, m.thumb) for m in marks[ITEM]] == [(106, "t.jpg"), (331, "")]
    assert marks[ITEM][0].file == SERVER + "/Videos/%s/stream" % ITEM
    KB.replace(conn, path, name, [KB.Mark(5, 600, "", "")])   # same files row again
    assert conn.execute("SELECT count(*) FROM files").fetchone()[0] == 1
    assert [m.seconds for m in KB.read(conn, SERVER)[ITEM]] == [5]
    assert KB.wipe(conn, SERVER, ITEM) == 1
    assert KB.read(conn, SERVER) == {}
    # the resume point stays
    assert conn.execute("SELECT count(*) FROM bookmark WHERE type = 1").fetchone()[0] == 1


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


def test_from_prefs_takes_stable_keys():
    prefs = {"movie/tmdb/603": "5", "episode/series/%s/001001" % ITEM: "7", "tvhome": "1",
             "landing/x/y": "3"}
    assert set(B.from_prefs(prefs)) == {"movie/tmdb/603", "episode/series/%s/001001" % ITEM}
