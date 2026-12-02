import json
from pathlib import Path

import pytest

from jellybear.adapters.jellyfin.artwork import ArtUrls
from jellybear.adapters.jellyfin.dto import (to_media_item, to_segments, to_server_item,
                                            to_user_data)
from jellybear.domain.errors import ItemError
from jellybear.domain.model import ItemKind, SegmentKind

FIX = Path(__file__).parent.parent / "fixtures" / "jellyfin"
ART = ArtUrls("http://s:8096", 1080)


def fx(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))["Items"]


def test_movie_from_fixture_maps_core_fields():
    m = to_media_item(fx("movies_page.json")[0], "c1", "L", ART)
    assert (m.title, m.year, m.kind) == ("The Matrix", 1999, ItemKind.MOVIE)
    assert m.runtime_seconds == 600 and m.unique_ids["imdb"] == "tt0133093"
    assert m.unique_ids["tmdb"] == "603"
    assert m.date_added == "2026-10-28 00:55:52" and m.user_data.play_count == 15
    assert [s.kind for s in m.streams] == ["video", "audio"]
    assert m.streams[0].height == 360 and m.streams[0].codec == "h264" and m.streams[0].hdr == ""
    assert m.streams[0].aspect == pytest.approx(16 / 9, abs=1e-3)


def test_artwork_has_tag_and_width():
    raw = dict(fx("movies_page.json")[0], ImageTags={"Primary": "abc"})
    m = to_media_item(raw, "c1", "L", ART)
    assert "tag=abc" in m.artwork["poster"] and "maxWidth=" in m.artwork["poster"]


def test_episode_carries_series_season_numbers():
    e = to_media_item(fx("show_episodes.json")[0], "c1", "L", ART)
    assert (e.kind, e.season_number, e.episode_number) == (ItemKind.EPISODE, 1, 1)
    assert e.series_id == "7a5a4ad312c0f0bb89ff450c0bfc0761"
    assert e.season_id == "2de22dfec8d4f2511a50df3a9ac4cd89"


def test_episode_without_season_keeps_none():
    raw = dict(fx("show_episodes.json")[0])
    del raw["ParentIndexNumber"]
    assert to_media_item(raw, "c", "L", ART).season_number is None


def test_season_and_series():
    s = to_media_item(fx("show_seasons.json")[0], "c1", "L", ART)
    assert (s.kind, s.season_number, s.series_id) == (ItemKind.SEASON, 1, "7a5a4ad312c0f0bb89ff450c0bfc0761")
    sh = to_media_item(fx("shows_page.json")[0], "c1", "L", ART)
    assert sh.kind is ItemKind.SERIES and sh.unique_ids["tvdb"] == "81189" and sh.year == 2008


def test_boxset():
    raw = {"Id": "b", "Type": "BoxSet", "Name": "Trilogy", "Overview": "o", "Etag": "e"}
    m = to_media_item(raw, "c", "L", ART)
    assert (m.kind, m.title, m.plot) == (ItemKind.BOXSET, "Trilogy", "o")


def test_sparse_item_maps_without_errors():
    raw = {"Id": "x", "Name": "Amélie", "Type": "Movie", "Etag": "e",
           "PremiereDate": "2001-04-25T00:00:00.0000000Z", "UserData": {}}
    m = to_media_item(raw, "c1", "L", ART)
    assert m.year is None and m.runtime_seconds == 0 and m.artwork == {} and m.premiered == "2001-04-25"
    assert m.date_added == "" and m.trailer == "" and m.people == () and m.streams == ()
    assert m.title == "Amélie" and m.user_data.played is False


def test_unsupported_type_is_item_error():
    with pytest.raises(ItemError):
        to_media_item({"Id": "x", "Type": "Audio"}, "c", "L", ART)


def test_people_map_and_thumb():
    raw = {"Id": "x", "Type": "Movie", "People": [
        {"Id": "p1", "Name": "Keanu", "Role": "Neo", "Type": "Actor", "PrimaryImageTag": "t"},
        {"Id": "p2", "Name": "Lana", "Type": "Director"},
        {"Id": "p3", "Name": "Guest", "Type": "GuestStar"}]}
    p = to_media_item(raw, "c", "L", ART).people
    assert [(x.name, x.role, x.kind) for x in p] == [("Keanu", "Neo", "Actor"), ("Lana", "", "Director")]
    assert "Items/p1/Images/Primary/0?tag=t" in p[0].thumb and p[1].thumb is None


@pytest.mark.parametrize("url,expected", [
    ("https://www.youtube.com/watch?v=abc123", "plugin://plugin.video.youtube/play/?video_id=abc123"),
    ("https://youtu.be/abc123", "plugin://plugin.video.youtube/play/?video_id=abc123"),
    ("https://example.com/t.mp4", "https://example.com/t.mp4"),
])
def test_trailer(url, expected):
    raw = {"Id": "x", "Type": "Movie", "RemoteTrailers": [{"Url": url}]}
    assert to_media_item(raw, "c", "L", ART).trailer == expected


@pytest.mark.parametrize("rng,hdr", [("DOVIWithHDR10", "dolbyvision"), ("DOVI", "dolbyvision"),
                                      ("HDR10", "hdr10"), ("HDR10Plus", "hdr10"), ("HLG", "hlg"),
                                      ("SDR", ""), (None, "")])
def test_hdr(rng, hdr):
    raw = {"Id": "x", "Type": "Movie", "MediaStreams": [
        {"Type": "Video", "Codec": "hevc", "Width": 3840, "Height": 2160, "VideoRangeType": rng}]}
    assert to_media_item(raw, "c", "L", ART).streams[0].hdr == hdr


def test_user_data_ticks_to_seconds():
    ud = to_user_data({"PlaybackPositionTicks": 6_000_000_000, "Played": False, "PlayCount": 0})
    assert ud.position_seconds == 600.0 and ud.last_played is None


def test_user_data_fixture():
    ud = to_user_data(json.loads((FIX / "user_data.json").read_text()))
    assert ud.play_count == 15 and ud.last_played.year == 2026 and not ud.favorite


def test_segments_drop_unknown_and_convert_ticks():
    raw = [{"Id": "1", "Type": "Intro", "StartTicks": 425000000, "EndTicks": 1220000000},
           {"Id": "2", "Type": "Outro", "StartTicks": 24580000000, "EndTicks": 25200000000},
           {"Id": "3", "Type": "Unknown", "StartTicks": 0, "EndTicks": 10000000}]
    segs = to_segments(raw)
    assert [(s.kind, s.start, s.end) for s in segs] == [
        (SegmentKind.INTRO, 42.5, 122.0), (SegmentKind.OUTRO, 2458.0, 2520.0)]


def test_segments_all_kinds_and_empty():
    kinds = ["Intro", "Recap", "Outro", "Preview", "Commercial"]
    segs = to_segments([{"Type": k, "StartTicks": 0, "EndTicks": 10_000_000} for k in kinds])
    assert [s.kind.value for s in segs] == [k.lower() for k in kinds]
    assert to_segments([]) == []


def test_server_item_of_an_episode_carries_its_parents_and_name():
    raw = fx("show_episodes.json")[0]
    si = to_server_item(dict(raw, Name="Pilot", SeriesName="Kdev Show"), "c1", "L", ART)
    assert (si.id, si.kind, si.name) == (raw["Id"], ItemKind.EPISODE, "Kdev Show: Pilot")
    assert si.series_id == "7a5a4ad312c0f0bb89ff450c0bfc0761"
    assert si.season_id == "2de22dfec8d4f2511a50df3a9ac4cd89"
    assert si.parent_ids == (si.series_id, si.season_id)
    assert si.item == to_media_item(dict(raw, Name="Pilot", SeriesName="Kdev Show"), "c1", "L",
                                    ART)
    assert si.user_data == si.item.user_data and si.error == ""


def test_server_item_of_a_movie_has_no_parents():
    raw = dict(fx("movies_page.json")[0], SeriesId="x", SeasonId="y")
    si = to_server_item(raw, "c1", "L", ART)
    assert (si.kind, si.series_id, si.season_id, si.parent_ids) == (
        ItemKind.MOVIE, None, None, ())
    assert si.name == "The Matrix"


def test_server_item_that_cannot_be_read_keeps_id_name_and_user_data():
    raw = {"Id": "x", "Type": "Nonsense", "Name": "Odd", "UserData": {"PlayCount": 2}}
    si = to_server_item(raw, "c1", "L", ART)
    assert (si.id, si.kind, si.name, si.item) == ("x", None, "Odd", None)
    assert "unsupported" in si.error and si.user_data is None
    nameless = to_server_item({"Type": "Movie"}, "c1", "L", ART)
    assert (nameless.id, nameless.name, nameless.item) == ("", "", None)


@pytest.mark.parametrize("user_data", [{"PlaybackPositionTicks": "12"}, {"PlayCount": "x"},
                                       "not a dict"])
def test_server_item_with_malformed_user_data_is_one_failed_item(user_data):
    raw = {"Id": "m1", "Type": "Movie", "Name": "Odd", "UserData": user_data}
    si = to_server_item(raw, "c1", "L", ART)
    assert (si.id, si.kind, si.name, si.item, si.user_data) == (
        "m1", ItemKind.MOVIE, "Odd", None, None)
    assert si.error


@pytest.mark.parametrize("raw", [None, "junk", {"Id": 5, "Type": ["Movie"], "Name": 7}])
def test_server_item_of_a_malformed_raw_is_one_failed_item(raw):
    si = to_server_item(raw, "c1", "L", ART)
    assert si.item is None and si.user_data is None and si.error
    assert si.kind is None


def test_video_converter_hands_music_to_music_dto():
    raw = next(r for r in fx("music_songs.json") if r["Name"] == "Midnight Grid")
    si = to_server_item(raw, "c1", "L", ART)
    assert si.kind is ItemKind.AUDIO and si.album_id == raw["AlbumId"]
    assert si.item is not None and si.error == ""


def test_media_item_refuses_a_music_kind():
    for raw in (fx("music_artists.json")[0], fx("music_albums.json")[0],
                fx("music_songs.json")[0]):
        with pytest.raises(ItemError):
            to_media_item(raw, "c1", "L", ART)


def _clip(name):
    return next(r for r in fx("musicvideos_page.json") if r["Name"] == name)


def test_musicvideo_kind_album_track():
    recorded = to_media_item(_clip("Kdev Clip One"), "c1", "L", ART)
    assert recorded.kind is ItemKind.MUSIC_VIDEO and recorded.album == "Afterglow Avenue"
    assert recorded.track is None      # Jellyfin ignores <track> in a music video nfo
    assert recorded.premiered is None and recorded.year == 2019
    # modified copy: the recording has no IndexNumber, a server with track numbers sends one
    numbered = to_media_item(dict(_clip("Kdev Clip One"), IndexNumber=1), "c1", "L", ART)
    assert numbered.track == 1
    assert (numbered.series_id, numbered.season_id, numbered.season_number,
            numbered.episode_number) == (None, None, None, None)


def test_artists_join_the_people():
    m = to_media_item(_clip("Kdev Clip Three"), "c1", "L", ART)
    assert [(p.name, p.kind) for p in m.people] == [("Kdev Actor", "Actor"),
                                                    ("Chrome Saints", "Artist")]
    assert m.people[1].role == "" and m.people[1].thumb is None


def test_two_artists_in_order():
    m = to_media_item(_clip("Kdev Clip Two"), "c1", "L", ART)
    assert [(p.name, p.kind) for p in m.people] == [("Neon Drift", "Artist"),
                                                    ("Kaito Mori", "Artist")]
    assert m.album == ""


def test_artists_fall_back_and_dedupe():
    raw = dict(_clip("Kdev Clip Two"), ArtistItems=[], Artists=["A", "B", "A"])
    assert [p.name for p in to_media_item(raw, "c1", "L", ART).people] == ["A", "B"]


def test_movie_keeps_empty_album_and_track():
    m = to_media_item(fx("movies_page.json")[0], "c1", "L", ART)
    assert (m.album, m.track) == ("", None)
    assert all(p.kind != "Artist" for p in m.people)
