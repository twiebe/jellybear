from jellybear.domain import playlists
from jellybear.domain.playlists import Playlist


def test_titles_and_albums_go_in_shows_and_seasons_do_not():
    assert {k: playlists.media_of(k) for k in (
        "movie", "episode", "musicvideo", "video", "song", "album", "tvshow", "season",
        "artist", "set", "")} == {
        "movie": "Video", "episode": "Video", "musicvideo": "Video", "video": "Video",
        "song": "Audio",
        "album": "Audio", "tvshow": None, "season": None, "artist": None, "set": None,
        "": None}


def test_fitting_keeps_the_media_type_sorted_by_name():
    lists = [Playlist("1", "zeta", "Video"), Playlist("2", "Alpha", "Video"),
             Playlist("3", "beta", "Audio"), Playlist("4", "Mixed", "")]
    assert [p.id for p in playlists.fitting(lists, "Video")] == ["2", "1"]


def test_choice_lists_what_is_missing_once_in_order():
    pl = Playlist("1", "x", "Audio")
    got = playlists.choice(pl, ["b"], ["a", "b", "c", "a"])
    assert got.missing == ("a", "c") and not got.holds_all
    assert playlists.choice(pl, ["a", "b"], ["b", "a"]).holds_all
