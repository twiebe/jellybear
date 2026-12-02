"""The recorded Jellyfin music answers and the empty MyMusic fixtures later tasks build on."""
import json
import os
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "fixtures"
JELLYFIN = ROOT / "jellyfin"
KODI_DB = ROOT / "kodi_db"


def _items(name):
    return json.loads((JELLYFIN / name).read_text(encoding="utf-8"))["Items"]


def test_recorded_music_has_four_artists_seven_albums_thirty_songs():
    artists = _items("music_artists.json")
    albums = _items("music_albums.json")
    songs = _items("music_songs.json")
    assert (len(artists), len(albums), len(songs)) == (4, 7, 30)
    assert {a["Type"] for a in artists} == {"MusicArtist"}
    assert {a["Type"] for a in albums} == {"MusicAlbum"}
    assert {s["Type"] for s in songs} == {"Audio"}
    assert all(a["Id"] and a["Name"] and "ProviderIds" in a for a in artists)


def test_every_song_names_its_album_and_artists():
    albums = {a["Id"] for a in _items("music_albums.json")}
    artists = {a["Id"] for a in _items("music_artists.json")}
    for song in _items("music_songs.json"):
        assert song["AlbumId"] in albums, song["Name"]
        assert song["Album"], song["Name"]
        assert song["ArtistItems"], song["Name"]
        assert {a["Id"] for a in song["AlbumArtists"]} <= artists, song["Name"]
        assert song["MediaSources"][0]["Container"], song["Name"]


def test_recorded_playback_info_is_a_direct_play_audio_source():
    info = json.loads((JELLYFIN / "playback_info_audio.json").read_text(encoding="utf-8"))
    source = info["MediaSources"][0]
    assert source["SupportsDirectPlay"] is True
    assert [s["Type"] for s in source["MediaStreams"]][:1] == ["Audio"]


def test_recorded_music_carries_no_token():
    for name in ("music_artists.json", "music_albums.json", "music_songs.json",
                 "playback_info_audio.json"):
        text = (JELLYFIN / name).read_text(encoding="utf-8")
        assert "ApiKey=" not in text and "api_key=" not in text, name


@pytest.mark.parametrize("name,version", [("MyMusic83.db", 83), ("MyMusic84.db", 84)])
def test_mymusic_fixtures_are_83_and_84_and_empty(name, version):
    conn = sqlite3.connect("file:%s?mode=ro" % os.path.join(KODI_DB, name), uri=True)
    try:
        assert conn.execute("SELECT idVersion FROM version").fetchall() == [(version,)]
        for table in ("song", "album", "path", "genre", "song_artist", "album_artist", "art",
                      "discography", "infosetting", "source"):
            assert conn.execute("SELECT count(*) FROM %s" % table).fetchone()[0] == 0, table
        assert conn.execute("SELECT idArtist, strArtist FROM artist").fetchall() == [
            (1, "[Missing Tag]")]
        assert conn.execute("SELECT count(*) FROM role").fetchone()[0] > 0
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        filled = {t for t in tables
                  if conn.execute('SELECT count(*) FROM "%s"' % t).fetchone()[0]}
        assert filled <= {"version", "role", "versiontagscan", "artist"}
        # Kodi's own triggers and unique MusicBrainz indexes come along with the schema
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        assert {"tgrDeleteAlbum", "idxArtist1", "idxAlbum_2", "idxSong7"} <= names
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    finally:
        conn.close()
