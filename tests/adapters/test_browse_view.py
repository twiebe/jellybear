import pytest
import xbmc
import xbmcgui
import xbmcplugin

from jellybear.adapters.kodi import browse_view
from jellybear.domain.browse import BrowseEntry, Listing
from jellybear.domain.model import ItemRef, Stream

BASE = "plugin://plugin.video.jellybear/"
OURS = BASE + "browse/c1/lib"
WATCHED, UNWATCHED, RESET = ("Mark as watched on server", "Mark as unwatched on server",
                             "Reset resume position on server")


@pytest.fixture(autouse=True)
def english_browse_texts(monkeypatch):
    """The browse labels as strings.po (en_gb) has them; other ids answer their number."""
    import po
    import xbmcaddon
    lookup = po.lookup("en_gb")
    monkeypatch.setattr(xbmcaddon.Addon, "getLocalizedString",
                        lambda self, sid: lookup(sid) if 32240 <= sid <= 32262 or sid in (32203, 32213, 32223, 32224, 32225) else str(sid))


def entry(item_id="m1", kind="Movie", folder=False, media="movie", info=None, resume=(0.0, 0.0),
          art=None, streams=(), properties=None, title="Title"):
    return BrowseEntry("c1", item_id, kind, title, folder, media, info or {}, resume,
                       art or {}, tuple(streams), properties or {})


def test_movie_item_has_tag_streams_and_resume():
    streams = (Stream("video", "hevc", 3840, 2160, 1.78, 7200, 0, "", "hdr10"),
               Stream("audio", "eac3", 0, 0, 0.0, 7200, 6, "eng", ""),
               Stream("subtitle", "srt", 0, 0, 0.0, 7200, 0, "ger", ""))
    art = {"poster": "http://s/p.jpg", "fanart": "http://s/f.jpg"}
    item = browse_view.list_item(entry(
        info={"year": 1999, "plot": "p", "genres": ["a"], "rating": 7.5, "playcount": 2,
              "duration": 7200, "premiered": "1999-03-31"},
        resume=(600.0, 7200.0), art=art, streams=streams))
    tag = item.video_tag
    assert tag.args("setTitle") == [("Title",)]
    assert tag.args("setMediaType") == [("movie",)]
    assert tag.args("setYear") == [(1999,)]
    assert tag.args("setPlot") == [("p",)]
    assert tag.args("setGenres") == [(["a"],)]
    assert tag.args("setPlaycount") == [(2,)]
    assert tag.args("setResumePoint") == [(600.0, 7200.0)]
    video = tag.args("addVideoStream")[0][0]
    assert (video.codec, video.width, video.hdrtype) == ("hevc", 3840, "hdr10")
    assert tag.args("addAudioStream")[0][0].channels == 6
    assert tag.args("addSubtitleStream")[0][0].language == "ger"
    assert item.art == art                      # handed over as it is
    assert item.getProperty("IsPlayable") == "true"
    assert item.path == BASE + "play/c1/m1"


def test_item_without_resume_sets_none():
    item = browse_view.list_item(entry())
    assert item.video_tag.args("setResumePoint") == []


def test_title_at_its_start_sets_a_zero_resume_point():
    """Kodi fills a list item without a resume point from its own bookmark of the plugin URL
    (kdev, Kodi 21 and 22): a title the server has at 0 says so, or Kodi's old one shows."""
    item = browse_view.list_item(entry(resume=(0.0, 600.0)))
    assert item.video_tag.args("setResumePoint") == [(0.0, 600.0)]


def test_folder_sets_no_resume_point():
    item = browse_view.list_item(entry("s1", "Series", True, "tvshow", resume=(0.0, 600.0)))
    assert item.video_tag.args("setResumePoint") == []


def test_series_item_is_a_folder_with_counts():
    props = {"TotalEpisodes": "20", "WatchedEpisodes": "5"}
    item = browse_view.list_item(entry("s1", "Series", True, "tvshow", properties=props))
    assert item.is_folder is True
    assert item.getProperty("IsPlayable") != "true"
    assert item.getProperty("TotalEpisodes") == "20"
    assert item.getProperty("WatchedEpisodes") == "5"
    assert item.video_tag.args("setMediaType") == [("tvshow",)]


def test_song_item_uses_the_music_tag():
    item = browse_view.list_item(entry(
        "a1", "Audio", False, "song",
        info={"artist": "Ar", "album": "Al", "tracknumber": 3, "year": 2001, "duration": 200},
        resume=(5.0, 200.0)))
    tag = item.recorded_music
    assert tag.args("setTitle") == [("Title",)]
    assert tag.args("setMediaType") == [("song",)]
    assert tag.args("setArtist") == [("Ar",)]
    assert tag.args("setAlbum") == [("Al",)]
    assert tag.args("setTrack") == [(3,)]
    assert item.video_tag.calls == []
    assert tag.args("setResumePoint") == []
    assert item.getProperty("IsPlayable") == "true"


def test_urls_of_folders_playlists_and_titles():
    assert browse_view.url_of(entry("f", "Folder", True, "")) == BASE + "browse/c1/f"
    assert browse_view.url_of(entry("p", "Playlist", True, "")) == BASE + "playlist/c1/p"
    assert browse_view.url_of(entry("playlists", "Playlists", True, "")) == BASE + "playlists/c1"
    assert browse_view.url_of(entry("m1")) == BASE + "play/c1/m1"


@pytest.mark.parametrize("media, url", [
    ("movie", "play/c1/movie/i"), ("episode", "play/c1/episode/i"),
    ("musicvideo", "play/c1/musicvideo/i"), ("song", "play/c1/i"), ("video", "play/c1/i"),
    ("", "play/c1/i")])
def test_a_title_with_a_library_row_plays_from_the_url_of_that_row(media, url):
    """The same URL as the library row of the item: Kodi's bookmark and watched state of
    that file show in the folder too."""
    assert browse_view.url_of(entry("i", media=media), {"i"}) == BASE + url


@pytest.mark.parametrize("media", ["movie", "episode", "musicvideo", "video", ""])
def test_a_title_without_a_library_row_plays_from_the_plain_url(media):
    """Not from the kind folder: that path of the library has a scraper, and Kodi's info
    page (select action "Show information") on a file there finds no row, starts a refresh
    a plugin does not allow, and never opens."""
    assert browse_view.url_of(entry("i", media=media)) == BASE + "play/c1/i"
    assert browse_view.url_of(entry("i", media=media), {"other"}) == BASE + "play/c1/i"


def test_show_gives_only_the_titles_with_a_row_the_kind_url():
    browse_view.show(7, Listing("movies", (entry("a"), entry("b"))), owned={"b"})
    assert [u for _, u, _, _ in xbmcplugin.ITEMS] == [BASE + "play/c1/a", BASE + "play/c1/movie/b"]


def test_show_sets_content_and_sorts():
    browse_view.show(7, Listing("movies", (entry("a"), entry("b", "Folder", True, ""))))
    assert xbmcplugin.CONTENT == [(7, "movies")]
    assert [m for _, m in xbmcplugin.SORTS] == [
        xbmcplugin.SORT_METHOD_UNSORTED, xbmcplugin.SORT_METHOD_LABEL_IGNORE_THE,
        xbmcplugin.SORT_METHOD_VIDEO_YEAR, xbmcplugin.SORT_METHOD_DATEADDED,
        xbmcplugin.SORT_METHOD_VIDEO_RATING, xbmcplugin.SORT_METHOD_VIDEO_RUNTIME,
        xbmcplugin.SORT_METHOD_LASTPLAYED, xbmcplugin.SORT_METHOD_PLAYCOUNT]
    assert [(u, f) for _, u, _, f in xbmcplugin.ITEMS] == [
        (BASE + "play/c1/a", False), (BASE + "browse/c1/b", True)]
    assert xbmcplugin.ENDED == [(7, True)]
    assert xbmcplugin.END_CACHE == [False]
    assert xbmcplugin.CATEGORY == [] and xbmcplugin.PROPERTIES == {}
    # no filter entry; the title can go into a playlist, the folder cannot
    assert [[label for label, _ in item.context_menu] for _, _, item, _ in xbmcplugin.ITEMS
            ] == [[WATCHED, "Add to playlist …"], []]


@pytest.mark.parametrize("media, folder, offered", [
    ("movie", False, True), ("episode", False, True), ("musicvideo", False, True),
    ("song", False, True), ("album", True, True), ("season", True, False),
    ("tvshow", True, False), ("artist", True, False), ("", True, False)])
def test_add_to_playlist_on_titles_and_albums_only(media, folder, offered):
    """A season or show would go in as a copy of today's episodes that never grows."""
    url = browse_view.playlist_url(entry("i", "X", folder, media))
    if not offered:
        assert url == ""
        return
    assert url == "%s?action=add_to_playlist&connection=c1&item=i&kind=%s" % (BASE, media)


def test_the_folder_name_is_the_heading():
    browse_view.show(7, Listing("movies", (entry("a"),), "Kdev Movies"))
    assert xbmcplugin.CATEGORY == [(7, "Kdev Movies")]


def test_a_filterable_folder_has_properties_and_a_filter_entry_on_every_line():
    from jellybear.domain.browse_filter import Offer
    offer = Offer(OURS, ("watched", "genre", "studio"), ("Crime", "Drama"), ("A24",),
                  {"watched": ("unwatched",), "genre": ("Drama", "Sci-Fi")})
    browse_view.show(7, Listing("tvshows", (entry("a"), entry("b"))), OURS, offer=offer)
    assert xbmcplugin.PROPERTIES == {
        "filter.groups": "watched,genre,studio", "filter.base": OURS,
        "filter.genre": "Crime|Drama", "filter.studio": "A24",
        "filter.active": "watched=unwatched&genre=Drama&genre=Sci-Fi"}
    menus = [item.context_menu for _, _, item, _ in xbmcplugin.ITEMS]
    assert len(menus) == 2 and menus[0][0] == menus[1][0]
    assert [label for label, _ in menus[0]] == [
        "Filter …", WATCHED, "Add to playlist …"]
    (label, call) = menus[0][0]
    assert call == ("RunPlugin(%s?action=filter&folder=plugin%%3A%%2F%%2Fplugin.video.jellybear"
                    "%%2Fbrowse%%2Fc1%%2Flib&query=watched%%3Dunwatched%%26genre%%3DDrama"
                    "%%26genre%%3DSci-Fi)" % BASE)


def test_an_empty_filtered_folder_is_empty_and_keeps_its_filter_properties():
    """Nothing matches: no line; the skin reads filter.active, Back leaves the filter."""
    from jellybear.domain.browse_filter import Offer
    offer = Offer(OURS, ("watched",), (), (), {"watched": ("inprogress",)})
    browse_view.show(7, Listing("episodes", ()), OURS, offer=offer)
    assert xbmcplugin.ITEMS == [] and xbmcplugin.ENDED == [(7, True)]
    assert xbmcplugin.PROPERTIES["filter.active"] == "watched=inprogress"


def test_video_tag_carries_ids_people_and_more():
    item = browse_view.list_item(entry(info={
        "uniqueids": {"imdb": "tt1", "tmdb": "2"}, "uniqueid_default": "imdb",
        "cast": [["Keanu", "Neo", "http://t"], ["Carrie", "", ""]],
        "director": ["Lana"], "writer": ["Lilly"], "tag": ["cyber"], "country": ["USA"],
        "tagline": "Free", "originaltitle": "Matrix", "votes": 12, "trailer": "http://tr"}))
    tag = item.video_tag
    assert tag.args("setUniqueIDs") == [({"imdb": "tt1", "tmdb": "2"}, "imdb")]
    (actors,), = tag.args("setCast")
    assert [(a.name, a.role, a.order, a.thumbnail) for a in actors] == [
        ("Keanu", "Neo", 0, "http://t"), ("Carrie", "", 1, "")]
    assert tag.args("setDirectors") == [(["Lana"],)] and tag.args("setWriters") == [(["Lilly"],)]
    assert tag.args("setTags") == [(["cyber"],)] and tag.args("setCountries") == [(["USA"],)]
    assert tag.args("setTagLine") == [("Free",)] and tag.args("setOriginalTitle") == [("Matrix",)]
    assert tag.args("setVotes") == [(12,)] and tag.args("setTrailer") == [("http://tr",)]


def test_show_adds_offscreen_items_in_one_batch():
    page = BASE + "browse/c1/lib"
    browse_view.show(7, Listing("movies", (entry("a"), entry("b"))), page)
    assert xbmcplugin.BATCHES == [2]
    assert [i.offscreen for _, _, i, _ in xbmcplugin.ITEMS] == [True, True]
    assert browse_view.list_item(entry()).offscreen is True


def _broken(monkeypatch, bad):
    real = browse_view._video_tag

    def tag(t, e):
        if e.item_id == bad:
            raise TypeError("odd value")
        real(t, e)
    monkeypatch.setattr(browse_view, "_video_tag", tag)


def test_one_bad_entry_is_skipped_and_logged(monkeypatch):
    _broken(monkeypatch, "b")
    browse_view.show(7, Listing("movies", (entry("a"), entry("b"), entry("c"))))
    assert [u for _, u, _, _ in xbmcplugin.ITEMS] == [BASE + "play/c1/a", BASE + "play/c1/c"]
    assert xbmcplugin.ENDED == [(7, True)]
    assert [m for m, _ in xbmc.LOGGED if "skipped browse entry" in m] == [
        "[jellybear] jellybear.browse_view: skipped browse entry b: TypeError"]


def test_a_folder_of_only_bad_entries_is_empty(monkeypatch):
    _broken(monkeypatch, "a")
    browse_view.show(7, Listing("movies", (entry("a"),)))
    assert xbmcplugin.ITEMS == [] and xbmcplugin.ENDED == [(7, True)]


def test_play_queue_skips_a_bad_entry(monkeypatch):
    _broken(monkeypatch, "m1")
    assert browse_view.play_queue(Listing("movies", playables(3)), "Video") == 2
    assert [u for u, _ in xbmc.PLAYED[0][0].entries] == [BASE + "play/c1/m0", BASE + "play/c1/m2"]


def test_an_empty_listing_is_an_empty_folder():
    """No synthetic line: the directory ends with no items and the skin shows its empty state."""
    browse_view.show(7, Listing("videos", ()))
    assert xbmcplugin.ITEMS == [] and xbmcplugin.ENDED == [(7, True)]


def test_a_big_folder_is_one_list_without_a_more_row():
    """The skin's own jump and sort need the whole folder in one container."""
    entries = tuple(entry("m%04d" % i, title="m%04d" % i) for i in range(1000))
    browse_view.show(7, Listing("movies", entries), BASE + "browse/c1/lib")
    assert xbmcplugin.BATCHES == [1000]
    assert [i.label for _, _, i, _ in xbmcplugin.ITEMS] == ["m%04d" % i for i in range(1000)]
    assert not any("start=" in u or i.getProperty("SpecialSort") for _, u, i, _ in xbmcplugin.ITEMS)


def test_text_hook_is_used():
    from jellybear.domain.browse_filter import Offer
    offer = Offer(OURS, ("watched",), (), (), {})
    browse_view.show(7, Listing("movies", (entry("m1"),)), OURS, offer=offer,
                     text=lambda key, values: "T:" + key)
    assert xbmcplugin.ITEMS[0][2].context_menu[0][0] == "T:filter"


def playables(n):
    return tuple(entry("m%d" % i) for i in range(n))


def test_play_queue_fills_the_video_playlist_in_order():
    mixed = (entry("m1"), entry("f", "Folder", True, ""), entry("m2"))
    assert browse_view.play_queue(Listing("movies", mixed), "Video") == 2
    (playlist, _), = xbmc.PLAYED
    assert playlist.type == xbmc.PLAYLIST_VIDEO
    assert [u for u, _ in playlist.entries] == [BASE + "play/c1/m1", BASE + "play/c1/m2"]


def test_play_queue_uses_the_music_playlist_for_audio():
    assert browse_view.play_queue(Listing("songs", (entry("a1", "Audio", False, "song"),)),
                                "Audio") == 1
    assert xbmc.PLAYED[0][0].type == xbmc.PLAYLIST_MUSIC


def test_play_queue_queues_every_item_of_a_long_playlist():
    assert browse_view.play_queue(Listing("movies", playables(250)), "Video") == 250
    assert xbmc.PLAYED[0][0].size() == 250


def test_play_queue_of_nothing_starts_nothing():
    assert browse_view.play_queue(Listing("movies", ()), "Video") == 0
    assert xbmc.PLAYED == []


@pytest.fixture
def drop():
    drops = []
    d = browse_view.BrowseDrop(drops.append)
    d.drops = drops
    return d


def test_a_stop_drops_the_listings_of_the_playing_connection(drop):
    drop.started(ItemRef("c1", "m1"), None, 100.0)
    drop.stopped()
    assert drop.drops == ["c1"]
    drop.started(ItemRef("c2", "m2"), None, 100.0)
    drop.stopped()
    assert drop.drops == ["c1", "c2"]


def test_a_stop_leaves_the_list_refresh_to_kodi(drop):
    """Kodi lists the folder again when it leaves the player; a refresh of ours could meet
    a starting title's busy dialog, and two busy dialogs at once make Kodi exit."""
    xbmc.INFO_LABELS["Container.FolderPath"] = OURS
    drop.started(ItemRef("c1", "m1"), None, 100.0)
    drop.stopped()
    assert xbmc.BUILTINS == []


def test_stop_without_a_start_drops_nothing(drop):
    drop.stopped()
    assert drop.drops == []


def song(item_id, track=1):
    return entry(item_id, "Audio", False, "song",
                 info={"artist": "Ar", "album": "Al", "tracknumber": track}, title="T" + item_id)


def test_a_song_in_a_shown_album_is_an_action_not_a_playable_file():
    """Kodi sends a playable plugin song of a video window to the video info page under
    selectaction Info; an action item makes it run the plugin in every skin."""
    browse_view.show(7, Listing("songs", (song("s1"), song("s2", 2))), BASE + "browse/c1/alb")
    (u1, i1, f1), (u2, _, _) = [(u, i, f) for _, u, i, f in xbmcplugin.ITEMS]
    assert u1 == BASE + "?action=play_song&connection=c1&item=s1&list=children/alb&title=Ts1"
    assert "&item=s2&list=children/alb&" in u2 and f1 is False
    assert i1.getProperty("IsPlayable") == "false"
    assert i1.path == u1
    assert i1.recorded_music.args("setMediaType") == [("song",)]      # skins still show a song
    assert i1.recorded_music.args("setTrack") == [(1,)]


def test_a_song_of_a_playlist_names_the_playlist():
    browse_view.show(7, Listing("songs", (song("s1"),)), BASE + "playlist/c1/pl")
    assert "&item=s1&list=playlist/pl&" in xbmcplugin.ITEMS[0][1]


def test_a_song_of_a_page_without_a_list_plays_alone():
    browse_view.show(7, Listing("songs", (song("s1"),)))
    assert xbmcplugin.ITEMS[0][1] == BASE + "?action=play_song&connection=c1&item=s1&title=Ts1"


def test_play_queue_keeps_the_play_urls_of_songs():
    browse_view.play_queue(Listing("songs", (song("s1"),)), "Audio")
    assert xbmc.PLAYED[0][0].entries[0][0] == BASE + "play/c1/s1"


def test_a_song_carries_its_list_and_title():
    browse_view.show(7, Listing("songs", (entry("s1", "Audio", False, "song", title="A & B"),)),
                     BASE + "browse/c1/alb")
    assert xbmcplugin.ITEMS[0][1] == (
        BASE + "?action=play_song&connection=c1&item=s1&list=children/alb&title=A+%26+B")


def test_play_song_queues_only_songs_and_the_single_song_has_its_title():
    mixed = Listing("videos", (song("s1"), entry("m1"), song("s2", 2)))
    browse_view.play_song(mixed, "c1", "s1")
    assert [u for u, _ in xbmc.PLAYED[0][0].entries] == [BASE + "play/c1/s1", BASE + "play/c1/s2"]
    browse_view.play_song(None, "c1", "s9", "Nine")
    (url, item), = xbmc.PLAYED[1][0].entries
    assert url == BASE + "play/c1/s9" and item.label == "Nine"
    assert item.recorded_music.args("setTitle") == [("Nine",)]


def test_delete_only_where_the_server_allows_and_the_setting_is_on():
    ok = entry("a", info={"can_delete": True})
    no = entry("b")
    browse_view.show(7, Listing("movies", (ok, no)), offer_delete=True)
    menus = [[label for label, _ in item.context_menu] for _, _, item, _ in xbmcplugin.ITEMS]
    assert menus == [[WATCHED, "Add to playlist …", "Delete from server …"],
                     [WATCHED, "Add to playlist …"]]
    assert browse_view.delete_url(ok) == (
        "%s?action=delete&connection=c1&item=a&kind=movie" % BASE)


def test_no_delete_with_the_setting_off_or_on_an_artist():
    browse_view.show(7, Listing("movies", (entry("a", info={"can_delete": True}),)))
    assert [label for label, _ in xbmcplugin.ITEMS[0][2].context_menu] == [
        WATCHED, "Add to playlist …"]
    assert browse_view.delete_url(entry("x", "MusicArtist", True, "artist",
                                        info={"can_delete": True})) == ""


def test_a_home_video_gets_both_menu_lines_its_folder_none():
    allowed = {"can_delete": True}
    browse_view.show(7, Listing("videos", (
        entry("v", "Video", media="video", info=allowed),
        entry("f", "Folder", True, "", info=allowed))), offer_delete=True)
    menus = [[label for label, _ in item.context_menu] for _, _, item, _ in xbmcplugin.ITEMS]
    assert menus == [[WATCHED, "Add to playlist …", "Delete from server …"], []]


@pytest.mark.parametrize("playcount, position, offered", [
    (0, 0.0, [WATCHED]), (0, 90.0, [WATCHED, RESET]),
    (2, 0.0, [UNWATCHED]), (2, 90.0, [UNWATCHED, RESET])])
def test_the_play_state_lines_fit_the_servers_state(playcount, position, offered):
    line = entry("a", info={"playcount": playcount}, resume=(position, 600.0))
    browse_view.show(7, Listing("movies", (line,)))
    assert [label for label, _ in xbmcplugin.ITEMS[0][2].context_menu] == offered + [
        "Add to playlist …"]


def test_the_play_state_lines_carry_the_title():
    line = entry("a", "Episode", media="episode", resume=(90.0, 600.0))
    browse_view.show(7, Listing("episodes", (line,)))
    calls = dict(xbmcplugin.ITEMS[0][2].context_menu)
    tail = "&connection=c1&item=a&kind=episode)"
    assert calls[WATCHED] == "RunPlugin(%s?action=mark_watched%s" % (BASE, tail)
    assert calls[RESET] == "RunPlugin(%s?action=reset_resume%s" % (BASE, tail)


@pytest.mark.parametrize("media, folder, offered", [
    ("movie", False, True), ("episode", False, True), ("musicvideo", False, True),
    ("video", False, True), ("song", False, False), ("album", True, False),
    ("season", True, False), ("tvshow", True, False), ("set", True, False), ("", True, False)])
def test_play_state_lines_on_video_titles_only(media, folder, offered):
    line = entry("i", "X", folder, media, info={"playcount": 1}, resume=(90.0, 600.0))
    assert [key for key, _ in browse_view.play_state_urls(line)] == (
        ["mark_unwatched", "reset_resume"] if offered else [])
