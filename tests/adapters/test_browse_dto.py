import json
from pathlib import Path

import pytest

from jellybear.adapters.jellyfin.artwork import ArtUrls
from jellybear.adapters.jellyfin.browse_dto import to_entry
from jellybear.domain.errors import ItemError

FIXTURES = Path(__file__).parent.parent / "fixtures" / "jellyfin"
ART = ArtUrls("https://jf.example", 1080)


def items(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))["Items"]


def test_movie_entry_is_playable_with_streams():
    raw = items("browse_movies.json")[0]
    raw["UserData"]["PlaybackPositionTicks"] = 300_000_000
    entry = to_entry(raw, "c1", ART)
    assert (entry.connection_id, entry.item_id) == ("c1", raw["Id"])
    assert (entry.kind, entry.title, entry.media, entry.folder) == ("Movie", "Kdev Alpha", "movie", False)
    assert entry.resume == (30.0, 600.023)
    assert entry.info["year"] == 2001 and entry.info["plot"] == "Test movie one."
    assert entry.info["playcount"] == 0 and entry.info["duration"] == 600   # PlayCount 15, not Played
    assert entry.info["dateadded"] == "2026-10-24 07:22:58"
    assert [s.kind for s in entry.streams][:2] == ["video", "audio"]
    assert entry.streams[0].codec == "h264" and entry.streams[0].hdr == ""
    assert entry.properties == {}


@pytest.mark.parametrize("played, count, expected", [
    (False, 15, 0), (False, 0, 0), (True, 0, 1), (True, 3, 3), (True, None, 1)])
def test_playcount_follows_the_sync_rule(played, count, expected):
    raw = items("browse_movies.json")[0]
    raw["UserData"].update(Played=played, PlayCount=count)
    assert to_entry(raw, "c1", ART).info["playcount"] == expected


def test_played_series_folder_counts_as_watched():
    raw = items("browse_series.json")[0]
    raw["UserData"].update(Played=True, PlayCount=0)
    assert to_entry(raw, "c1", ART).info["playcount"] == 1
    raw["UserData"].update(Played=False)
    assert to_entry(raw, "c1", ART).info["playcount"] == 0


def test_hdr_type_from_video_range_type():
    raw = items("browse_movies.json")[0]
    raw["MediaSources"][0]["MediaStreams"][0]["VideoRangeType"] = "DOVIWithHDR10"
    assert to_entry(raw, "c1", ART).streams[0].hdr == "dolbyvision"


def test_dts_hd_ma_codec_from_the_profile():
    raw = items("browse_movies.json")[0]
    streams = raw["MediaSources"][0]["MediaStreams"]
    audio = [s for s in streams if s["Type"] == "Audio"][0]
    audio.update({"Codec": "dts", "Profile": "DTS-HD MA"})
    hra = dict(audio, Profile="DTS-HD HRA", Index=9)
    plain = dict(audio, Profile="DTS", Index=10)
    dtsx = dict(audio, Profile="DTS-HD MA + DTS:X", Index=11)
    streams.extend([hra, plain, dtsx])
    codecs = [s.codec for s in to_entry(raw, "c1", ART).streams if s.kind == "audio"]
    assert codecs == ["dtshd_ma", "dtshd_hra", "dts", "dtshd_ma"]


def test_streams_match_the_syncs_apart_from_the_dts_codec():
    from jellybear.adapters.jellyfin import dto
    raw = items("browse_movies.json")[0]
    assert to_entry(raw, "c1", ART).streams == dto._streams(raw, 600)


def test_series_entry_carries_episode_counts():
    entry = to_entry(items("browse_series.json")[0], "c1", ART)
    assert (entry.media, entry.folder) == ("tvshow", True)
    assert entry.properties == {"TotalSeasons": "1", "TotalEpisodes": "3", "NumEpisodes": "3",
                                "WatchedEpisodes": "0", "UnWatchedEpisodes": "3"}


def test_season_counts_have_no_season_total():
    entry = to_entry(items("browse_seasons.json")[0], "c1", ART)
    assert entry.media == "season" and "TotalSeasons" not in entry.properties
    assert entry.properties["TotalEpisodes"] == "3"
    assert entry.info["tvshowtitle"] == "Kdev Show" and entry.info["season"] == 1


def test_watched_is_the_difference():
    raw = items("browse_series.json")[0]
    raw["UserData"]["UnplayedItemCount"] = 1
    props = to_entry(raw, "c1", ART).properties
    assert (props["WatchedEpisodes"], props["UnWatchedEpisodes"]) == ("2", "1")


def test_movie_has_no_episode_counts():
    raw = items("browse_movies.json")[0]
    raw.update({"RecursiveItemCount": 5, "ChildCount": 5})
    assert to_entry(raw, "c1", ART).properties == {}


def test_episode_info():
    entry = to_entry(items("browse_episodes.json")[0], "c1", ART)
    assert entry.media == "episode" and entry.folder is False
    assert (entry.info["tvshowtitle"], entry.info["season"], entry.info["episode"]) == (
        "Kdev Show", 1, 1)


def test_entry_without_id_is_an_item_error():
    raw = items("browse_movies.json")[0]
    del raw["Id"]
    with pytest.raises(ItemError):
        to_entry(raw, "c1", ART)


def test_art_follows_verify_tls():
    raw = items("browse_movies.json")[0]
    raw["ImageTags"] = {"Primary": "tag1"}
    raw["BackdropImageTags"] = ["bd"]
    secure = to_entry(raw, "c1", ART).art
    loose = to_entry(raw, "c1", ArtUrls("https://jf.example", 1080, verify_tls=False)).art
    assert secure["poster"].startswith("https://jf.example/Items/") and "|" not in secure["poster"]
    assert all(u.endswith("|verifypeer=false") for u in loose.values()) and loose
    for url in list(secure.values()) + list(loose.values()):
        assert "token" not in url.lower() and "api_key" not in url.lower()


def test_playlist_and_unknown_types_have_no_media():
    entry = to_entry(items("browse_playlists.json")[0], "c1", ART)
    assert (entry.kind, entry.media, entry.folder) == ("Playlist", "", True)
