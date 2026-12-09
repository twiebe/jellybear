import pytest

from jellybear.domain import browse_filter as bf
from jellybear.domain.browse import BrowseEntry, Listing
from jellybear.domain.model import Stream

BASE = "plugin://plugin.video.jellybear/browse/c1/p"


def video(width=1920, height=1080, hdr=""):
    return Stream("video", "hevc", width, height, 1.78, 0, 0, "", hdr)


def audio(codec="ac3", channels=6):
    return Stream("audio", codec, 0, 0, 0.0, 0, channels, "", "")


def entry(iid="i", playcount=0, resume=0.0, genres=(), studios=(), streams=(), props=None,
          media="movie"):
    info = {"playcount": playcount, "genres": list(genres), "studios": list(studios)}
    return BrowseEntry("c1", iid, "Movie", iid, False, media, info, (resume, 100.0), {},
                       tuple(streams), props or {})


def kept(entries, query, content="movies"):
    return [e.item_id for e in bf.apply(Listing(content, tuple(entries)), bf.parse(query)).entries]


def test_parse_keeps_known_keys_and_values_once_in_their_fixed_order():
    assert bf.parse("?res=720&res=2160&res=9999&watched=watched&watched=watched&x=1&genre=") == {
        "res": ("2160", "720"), "watched": ("watched",)}
    assert bf.parse("genre=Sci-Fi%20%26%20Fantasy&genre=Drama&studio=A24") == {
        "genre": ("Sci-Fi & Fantasy", "Drama"), "studio": ("A24",)}
    assert bf.parse("") == {} and bf.parse("start=200") == {}


def test_query_round_trip_in_group_order():
    chosen = {"studio": ("A&B",), "genre": ("Sci-Fi & Fantasy",), "watched": ("unwatched",)}
    query = bf.to_query(chosen)
    assert query == "watched=unwatched&genre=Sci-Fi%20%26%20Fantasy&studio=A%26B"
    assert bf.parse(query) == chosen
    assert bf.url(BASE, {}) == BASE and bf.url(BASE, chosen) == BASE + "?" + query


@pytest.mark.parametrize("content, groups", [
    ("movies", ("watched", "genre", "res", "hdr", "audio", "channels", "studio")),
    ("tvshows", ("watched", "genre", "studio")),
    ("episodes", ("watched",)),
    ("musicvideos", ("watched", "genre", "res", "hdr", "audio", "channels")),
    ("albums", ("genre",)), ("artists", ("genre",)), ("songs", ("genre",)),
    ("files", ()), ("seasons", ()), ("videos", ())])
def test_groups_by_content(content, groups):
    assert bf.groups(content) == groups


def test_watched_states():
    titles = [entry("new"), entry("started", resume=30.0), entry("seen", playcount=1),
              entry("seen_again", playcount=2, resume=10.0)]
    assert kept(titles, "watched=unwatched") == ["new", "started"]
    assert kept(titles, "watched=inprogress") == ["started", "seen_again"]
    assert kept(titles, "watched=watched") == ["seen", "seen_again"]
    assert kept(titles, "watched=unwatched&watched=watched") == [e.item_id for e in titles]


def test_a_show_half_seen_is_in_progress():
    shows = [entry("half", props={"WatchedEpisodes": "3", "UnWatchedEpisodes": "5"}),
             entry("none", props={"WatchedEpisodes": "0", "UnWatchedEpisodes": "8"}),
             entry("all", playcount=1, props={"WatchedEpisodes": "8", "UnWatchedEpisodes": "0"})]
    assert kept(shows, "watched=inprogress", "tvshows") == ["half"]
    assert kept(shows, "watched=unwatched", "tvshows") == ["half", "none"]


def test_genres_or_within_and_across_groups():
    titles = [entry("a", genres=["Drama"], studios=["A24"]),
              entry("b", genres=["Crime", "Drama"], playcount=1),
              entry("c", genres=["Comedy"])]
    assert kept(titles, "genre=drama&genre=Comedy") == ["a", "b", "c"]
    assert kept(titles, "genre=Drama&watched=unwatched") == ["a"]
    assert kept(titles, "studio=A24") == ["a"]


@pytest.mark.parametrize("size, res", [
    ((0, 0), ""), ((720, 576), "480"), ((1024, 576), "480"), ((1280, 720), "720"),
    ((1280, 800), "720"), ((1920, 800), "1080"), ((1920, 1080), "1080"),
    ((3840, 1600), "2160"), ((3840, 2160), "2160"), ((7680, 4320), "2160")])
def test_resolution_classes_as_kodi(size, res):
    assert bf.resolution(*size) == res


def test_res_hdr_audio_channels_from_streams():
    titles = [entry("uhd_dv", streams=[video(3840, 2160, "dolbyvision"), audio("truehd", 8)]),
              entry("hd_sdr", streams=[video(), audio("dtshd_ma", 6), audio("ac3", 2)]),
              entry("hd_hdr10", streams=[video(hdr="hdr10"), audio("eac3", 6)]),
              entry("nothing")]
    assert kept(titles, "res=2160") == ["uhd_dv"]
    assert kept(titles, "res=1080&hdr=hdr") == ["hd_hdr10"]
    assert kept(titles, "hdr=sdr") == ["hd_sdr"]
    assert kept(titles, "hdr=hdr10&hdr=dolbyvision") == ["uhd_dv", "hd_hdr10"]
    assert kept(titles, "audio=dtshd") == ["hd_sdr"]
    assert kept(titles, "audio=ac3") == ["hd_sdr"]       # any audio stream
    assert kept(titles, "channels=2") == ["hd_sdr"]
    assert kept(titles, "channels=8&channels=6") == ["uhd_dv", "hd_sdr", "hd_hdr10"]


@pytest.mark.parametrize("codec, family", [
    ("truehd_atmos", "truehd"), ("dts", "dts"), ("dca", "dts"), ("dtshd_hra", "dtshd"),
    ("eac3_ddp_atmos", "eac3"), ("he_aac", "aac"), ("pcm_s24le", "pcm"), ("PCM_BLURAY", "pcm"),
    ("vorbis", None), ("", None)])
def test_audio_families(codec, family):
    assert bf.audio_family(codec) == family


def test_groups_outside_the_content_are_ignored():
    songs = [entry("s", genres=["Rock"], media="song")]
    assert kept(songs, "watched=watched&genre=Rock", "songs") == ["s"]
    assert kept([entry("f")], "watched=watched", "files") == ["f"]


def test_offer_from_the_whole_folder():
    whole = Listing("tvshows", (entry("a", genres=["drama", "Crime"], studios=["HBO"]),
                                entry("b", genres=["Drama", " "], studios=["AMC", "HBO"])))
    offer = bf.offer(whole, BASE, {"watched": ("watched",), "res": ("2160",)})
    assert offer.groups == ("watched", "genre", "studio")
    assert offer.genres == ("Crime", "drama") and offer.studios == ("AMC", "HBO")
    assert offer.chosen == {"watched": ("watched",)}          # res does not fit shows
    assert offer.properties() == {
        "filter.groups": "watched,genre,studio", "filter.base": BASE,
        "filter.active": "watched=watched", "filter.genre": "Crime|drama",
        "filter.studio": "AMC|HBO"}
    assert offer.values("watched") == ("unwatched", "inprogress", "watched")


def test_music_offers_only_genre():
    offer = bf.offer(Listing("albums", (entry("x", genres=["Jazz"], media="album"),)), BASE, {})
    assert offer.properties() == {"filter.groups": "genre", "filter.base": BASE,
                                  "filter.active": "", "filter.genre": "Jazz"}


def test_no_offer_for_a_mixed_folder():
    assert bf.offer(Listing("files", ()), BASE, {}) is None
