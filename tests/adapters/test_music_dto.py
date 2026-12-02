import json
from pathlib import Path

import pytest

from jellybear.adapters.jellyfin import music_dto
from jellybear.adapters.jellyfin.artwork import ArtUrls
from jellybear.domain.errors import ItemError
from jellybear.domain.model import ItemKind
from jellybear.domain.music import MUSIC_KINDS

FIX = Path(__file__).parent.parent / "fixtures" / "jellyfin"
ART = ArtUrls("http://s:8096", 1080)


def fx(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))["Items"]


def song(name="Midnight Grid"):
    return next(s for s in fx("music_songs.json") if s["Name"] == name)


def test_music_types_and_kinds():
    assert music_dto.MUSIC_TYPES == ("MusicArtist", "MusicAlbum", "Audio")
    assert {ItemKind(t) for t in music_dto.MUSIC_TYPES} == MUSIC_KINDS


def test_song_from_recorded_raw():
    raw = song()
    assert raw["Album"] == "Afterglow Avenue" and raw["IndexNumber"] == 1
    item = music_dto.to_music_item(raw, "c1", "L", ART)
    assert item.kind is ItemKind.AUDIO and item.ref.item_id == raw["Id"]
    assert item.album_id == raw["AlbumId"] and item.album_title == "Afterglow Avenue"
    assert item.artists == ("Neon Drift",) and item.album_artists == ("Neon Drift",)
    assert item.track == 1 and item.disc is None and item.runtime_seconds == 40
    assert item.bitrate == raw["MediaSources"][0]["Bitrate"] > 0
    stream = raw["MediaSources"][0]["MediaStreams"][0]
    assert (item.sample_rate, item.channels) == (stream["SampleRate"], stream["Channels"])
    assert item.release_date == "2019-01-01" and item.year == 2019
    assert item.date_added.startswith("2026-10-30 ")


def test_album_artists_are_the_album_artists():
    raw = fx("music_albums.json")[0]
    item = music_dto.to_music_item(dict(raw, ArtistItems=[{"Name": "Guest", "Id": "g"}]),
                                   "c1", "L", ART)
    assert item.kind is ItemKind.MUSIC_ALBUM
    assert item.artists == ("The Low Orbit",) and item.album_artists == ()
    assert (item.album_id, item.album_title, item.track) == (None, "", None)
    plain = {k: v for k, v in raw.items() if k != "AlbumArtists"}
    assert music_dto.to_music_item(plain, "c1", "L", ART).artists == ("The Low Orbit",)
    assert music_dto.to_music_item(
        dict(plain, AlbumArtist=""), "c1", "L", ART).artists == ()


def test_artist_biography_and_art():
    raw = dict(fx("music_artists.json")[0], Overview="Born in the rain.")
    item = music_dto.to_music_item(raw, "c1", "L", ART)
    assert item.kind is ItemKind.MUSIC_ARTIST and item.artists == (item.title,)
    assert item.plot == "Born in the rain."
    tag = raw["ImageTags"]["Primary"]
    assert item.artwork["thumb"] == (
        "http://s:8096/Items/%s/Images/Primary/0?tag=%s&maxWidth=640" % (raw["Id"], tag))
    assert item.artwork["fanart"] == (
        "http://s:8096/Items/%s/Images/Backdrop/0?tag=%s&maxWidth=1920"
        % (raw["Id"], raw["BackdropImageTags"][0]))
    bare = {k: v for k, v in raw.items() if k != "Overview"}
    assert music_dto.to_music_item(bare, "c1", "L", ART).plot == ""


def test_musicbrainz_ids_by_key():
    ids = {"MusicBrainzArtist": "a", "MusicBrainzAlbum": "b", "MusicBrainzReleaseGroup": "g",
           "MusicBrainzTrack": "t", "Imdb": "tt1", "MusicBrainzAlbumArtist": "x"}
    item = music_dto.to_music_item(dict(song(), ProviderIds=ids), "c1", "L", ART)
    assert item.musicbrainz == {"artist": "a", "album": "b", "releasegroup": "g", "track": "t"}
    assert music_dto.to_music_item(song(), "c1", "L", ART).musicbrainz == {}


def test_song_without_album_id():
    raw = {k: v for k, v in song().items() if k not in ("AlbumId", "Album")}
    item = music_dto.to_music_item(raw, "c1", "L", ART)
    assert item.album_id is None and item.album_title == ""
    si = music_dto.to_server_item(raw, "c1", "L", ART)
    assert si.album_id is None and si.parent_ids == () and si.name == "Midnight Grid"


def test_disc_and_artists_fallback():
    raw = {k: v for k, v in song().items() if k not in ("ArtistItems", "AlbumArtists")}
    item = music_dto.to_music_item(dict(raw, ParentIndexNumber=2, Artists=["A", "B"],
                                        AlbumArtist="C"), "c1", "L", ART)
    assert item.disc == 2 and item.artists == ("A", "B") and item.album_artists == ("C",)


@pytest.mark.parametrize("raw", [{"Type": "Audio", "Name": "x"}, {"Id": "1", "Type": "Movie"},
                                 {"Id": "1", "Type": "Nonsense"}])
def test_raw_without_id_is_an_item_error(raw):
    with pytest.raises(ItemError):
        music_dto.to_music_item(raw, "c1", "L", ART)


def test_song_has_no_art_of_its_own():
    raw = dict(song(), ImageTags={"Primary": "p"}, BackdropImageTags=["b"])
    assert ART.music(raw) == {}
    assert music_dto.to_music_item(raw, "c1", "L", ART).artwork == {}


def test_song_server_item_names_its_album():
    raw = song()
    si = music_dto.to_server_item(raw, "c1", "L", ART)
    assert si.name == "Afterglow Avenue: Midnight Grid" and si.kind is ItemKind.AUDIO
    assert si.album_id == raw["AlbumId"] and si.parent_ids == (raw["AlbumId"],)
    assert si.item == music_dto.to_music_item(raw, "c1", "L", ART)
    assert si.user_data == si.item.user_data and si.error == ""
    assert (si.series_id, si.season_id) == (None, None)


def test_artist_and_album_server_items_have_no_parents():
    for raw in (fx("music_artists.json")[0], fx("music_albums.json")[0]):
        si = music_dto.to_server_item(raw, "c1", "L", ART)
        assert si.parent_ids == () and si.name == raw["Name"] and si.item is not None


def test_broken_music_raw_is_a_failed_server_item():
    raw = dict(song(), ArtistItems="not a list")
    si = music_dto.to_server_item(raw, "c1", "L", ART)
    assert si.item is None and si.error and si.user_data is None
    assert (si.id, si.kind, si.name) == (raw["Id"], ItemKind.AUDIO,
                                         "Afterglow Avenue: Midnight Grid")
    assert si.album_id == raw["AlbumId"]
    assert music_dto.to_server_item(None, "c1", "L", ART).error


def test_music_art_carries_verifypeer_without_check():
    art = ArtUrls("http://s:8096", 1080, verify_tls=False)
    raw = dict(fx("music_artists.json")[0], ImageTags={"Primary": "p", "Logo": "l",
                                                        "Banner": "b"})
    urls = art.music(raw)
    assert set(urls) == {"thumb", "fanart", "clearlogo", "banner"}
    assert all(u.endswith("|verifypeer=false") for u in urls.values())
    assert urls["clearlogo"].split("|")[0].endswith("maxWidth=800")
