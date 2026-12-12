"""Jellybear's music end to end in a kodi-dev worker: the rows, the Jellyfin-for-Kodi rows of
the template left alone, playback and its report, play state and a rename from the server,
the refresh signal, Kodi's music clean, an unknown music schema, the library switched off.

Run on one worker at a time (``KDEV_INSTANCE``), seeded with
``tools/kdev_seed.py --add tester:Movies,Music --add nopass:Shows``.

test_foreign_music_rows_untouched compares against the pool template, which the seed
copied over the worker's music DB: run this file right after the seed. Its plays and play
states reach Jellyfin for Kodi in the template too (signed in as tester), which then
rewrites its own rows.
"""
import os
import re
import sqlite3
import tempfile
import time
from contextlib import contextmanager

import pytest

from kdev_helpers import (OURS, close_dialogs, connections, jellybear_db, log_offset,
                          log_since, ours, read_db, restart_kodi, stop, wait_for)
from music_helpers import (ALBUMS, ARTISTS, LIBRARY, LOOSE, LOOSE_ARTIST, SONGS, copy_db,
                           album_less_mp3, album_title, all_synced, audio_player,
                           audio_position, foreign_music_hash, foreign_music_tables,
                           loose_items, mapped, media_dir, music_db, notifications, our_songs,
                           play_from_album, refresh_library, server_items, song_details,
                           table_diff, template_music_db, template_music_hash)

pytestmark = pytest.mark.kdev

SCAN_DIR = "special://profile/addon_data/plugin.video.jellybear/no-such-dir/"


@pytest.fixture
def synced(worker):
    """Our songs, albums and tester's movies are in Kodi."""
    wait_for(lambda: all_synced(worker), 120, "music synced", interval=1)
    wait_for(lambda: {"Kdev Alpha", "Kdev Beta"} <= set(ours(worker, "movie")), 120,
             "movies synced", interval=1)
    return our_songs(worker)


def _played(worker, item):
    return "/UserPlayedItems/%s?userId=%s" % (item, worker.user_id)


def _playcount(worker, songid):
    return song_details(worker, songid, "playcount")["playcount"]


def _unplayed(worker, item, songid):
    """The server's play state of the song reset, and Kodi's following it."""
    worker.jf("DELETE", _played(worker, item))
    wait_for(lambda: _playcount(worker, songid) == 0, 15, "song unplayed in Kodi",
             interval=0.5)


def test_music_library_synced(worker, synced):
    tester = connections(worker)["tester"][0]
    songs = server_items(worker, "Audio")
    assert len(songs) == SONGS
    assert set(synced) == set(songs)
    for item, song in synced.items():
        assert song["file"] == "%splay/%s/%s" % (OURS, tester, item)
        assert song["title"] == songs[item]["Name"]
        assert set(song["artist"]) <= ARTISTS, song
    albums = mapped(worker, "album")
    server_albums = server_items(worker, "MusicAlbum")
    assert len(albums) == ALBUMS and set(albums) == set(server_albums)
    kodi_albums = {a["albumid"]: a["title"] for a in worker.rpc(
        "AudioLibrary.GetAlbums", {"properties": ["title"]})["albums"]}
    for item, albumid in albums.items():
        assert kodi_albums[albumid] == server_albums[item]["Name"]
    assert {s["albumid"] for s in synced.values()} == set(albums.values())
    artists = {a["artist"] for a in worker.rpc(
        "AudioLibrary.GetArtists", {"albumartistsonly": False})["artists"]}
    assert ARTISTS <= artists
    assert len(mapped(worker, "artist")) == len(ARTISTS)


def test_foreign_music_rows_untouched(worker, synced):
    """The template's Jellyfin-for-Kodi rows (its artists share our artists' names) keep
    every byte through the first sync."""
    before = template_music_hash(worker)
    after = foreign_music_hash(worker)
    if before != after:
        diff = table_diff(foreign_music_tables(template_music_db(worker)),
                          foreign_music_tables(music_db(worker),
                                               os.path.join(worker.addon_data, "jellybear.db")))
        pytest.fail("foreign music rows changed: %r" % diff)
    # the template's rows are there to compare: 30 songs, 7 albums, 5 artists
    rows = foreign_music_tables(template_music_db(worker))
    assert (len(rows["song"]), len(rows["album"]), len(rows["artist"])) == (30, 7, 5)


def test_play_count_from_the_server(worker, synced):
    item, song = sorted(synced.items())[0]
    songid = song["songid"]
    _unplayed(worker, item, songid)
    try:
        started = time.monotonic()
        worker.jf("POST", _played(worker, item))
        wait_for(lambda: _playcount(worker, songid) == 1, 10, "played in Kodi", interval=0.5)
        print("server change visible after %.1f s" % (time.monotonic() - started))
    finally:
        _unplayed(worker, item, songid)


def _album_dto(worker, item):
    return worker.jf("GET", "/Items/%s?userId=%s" % (item, worker.user_id))


def test_album_rename_arrives(worker, synced):
    item, albumid = sorted(mapped(worker, "album").items())[0]
    dto = _album_dto(worker, item)
    old, new = dto["Name"], "Jellybear e2e %d" % (int(time.time()) % 100000)
    assert album_title(worker, albumid) == old
    worker.jf("POST", "/Items/%s" % item, dict(dto, Name=new))
    try:
        # Jellyfin holds LibraryChanged for LibraryUpdateDuration (the seed sets 2 s)
        wait_for(lambda: album_title(worker, albumid) == new, 60, "album renamed in Kodi",
                 interval=1)
        assert mapped(worker, "album")[item] == albumid
    finally:
        worker.jf("POST", "/Items/%s" % item, dict(_album_dto(worker, item), Name=old))
    wait_for(lambda: album_title(worker, albumid) == old, 60, "album name back in Kodi",
             interval=1)


def test_empty_music_scan_refreshes_widgets(worker, kdev, synced):
    """A written music batch ends in AudioLibrary.OnScanFinished (what skins refresh on),
    from a scan of our missing dir: Kodi scans no music source."""
    item, albumid = sorted(mapped(worker, "album").items())[-1]
    dto = _album_dto(worker, item)
    old, new = dto.get("Overview"), "Jellybear e2e %d" % time.time()     # old: None, mostly

    def review():
        return worker.rpc("AudioLibrary.GetAlbumDetails", {
            "albumid": albumid, "properties": ["description"]})["albumdetails"]["description"]
    offset = log_offset(worker)
    with notifications(worker, kdev) as seen:
        worker.jf("POST", "/Items/%s" % item, dict(dto, Overview=new))
        try:
            wait_for(lambda: review() == new, 60, "album review in Kodi", interval=0.5)
            wait_for(lambda: ("xbmc", "AudioLibrary.OnScanFinished") in
                     {n[:2] for n in seen()}, 15, "AudioLibrary.OnScanFinished", interval=0.5)
        finally:
            worker.jf("POST", "/Items/%s" % item, dict(_album_dto(worker, item), Overview=old))
        print("notifications:", [n[1] for n in seen()])
    log = log_since(worker, offset)
    # Kodi's music scanner logs "Process - Starting scan" and, for a missing dir, skips it;
    # a scan of a source would log "DoScan Scanning dir"
    assert "Process - Starting scan" in log
    assert "DoScan" not in log and "Scanning dir" not in log
    missing = re.findall(r"directory '([^']*)' does not exist", log)
    assert missing and set(missing) == {SCAN_DIR}, missing
    wait_for(lambda: review() == (old or ""), 60, "album review back in Kodi", interval=1)


def _play_and_stop(worker, kdev, albumid, songid, item):
    """Play the song from its album in the Music window; the Jellyfin clients that showed
    it playing."""
    play_from_album(worker, kdev, albumid, songid)
    wait_for(lambda: audio_position(worker) > 0, 30, "song playing", interval=0.5)
    playing = worker.rpc("Player.GetItem", {"playerid": audio_player(worker)})["item"]
    assert (playing.get("type"), playing.get("id")) == ("song", songid), playing
    clients = wait_for(lambda: _sessions_playing(worker, item), 15,
                       "song in the server's sessions", interval=0.5)
    time.sleep(2)
    stop(worker)
    return clients


def _sessions_playing(worker, item):
    return [s.get("Client") for s in worker.jf("GET", "/Sessions")
            if (s.get("NowPlayingItem") or {}).get("Id") == item]


def _server_count(worker, item):
    return worker.userdata(item)["PlayCount"] or 0


def test_song_plays_and_reports(worker, kdev, synced, stopped):
    """Played the way a user does: the album in the Music window, the song selected (a
    JSON-RPC play by songid never reaches the plugin, a known gap)."""
    albumid = sorted(mapped(worker, "album").values())[0]
    item, song = min(((i, s) for i, s in synced.items() if s["albumid"] == albumid),
                     key=lambda p: p[1]["track"])
    songid = song["songid"]
    _unplayed(worker, item, songid)
    before = _server_count(worker, item)
    try:
        clients = _play_and_stop(worker, kdev, albumid, songid, item)
        assert "Jellybear" in clients, clients
        count = wait_for(lambda: _server_count(worker, item) == before + 1
                         and before + 1, 15, "server play count +1", interval=0.5)
        expected = max(count, 1)
        wait_for(lambda: _playcount(worker, songid) == expected, 15,
                 "Kodi play count follows the server", interval=0.5)
        time.sleep(5)       # Kodi's own count for the play must not move it again
        assert _playcount(worker, songid) == expected
        assert _server_count(worker, item) == count
    finally:
        close_dialogs(kdev, worker)
        stop(worker)
        _unplayed(worker, item, songid)


def test_music_clean_keeps_or_restores_our_songs(worker, synced):
    """Kodi's own music clean (Jellybear never runs one) leaves plugin songs alone, or the
    drift repair after OnCleanFinished brings them back."""
    ids = {item: s["songid"] for item, s in synced.items()}
    movies = set(ours(worker, "movie"))
    offset = log_offset(worker)
    worker.rpc("AudioLibrary.Clean", {"showdialogs": False})
    wait_for(lambda: "Cleaning musicdatabase done" in log_since(worker, offset), 60,
             "Kodi's music clean finished", interval=1)
    wait_for(lambda: set(our_songs(worker)) == set(ids), 60, "our songs after the clean",
             interval=1)
    time.sleep(5)       # the repair may still run: they stay
    after = {item: s["songid"] for item, s in our_songs(worker).items()}
    print("song ids kept by the clean:", after == ids)
    assert set(after) == set(ids)
    assert len(mapped(worker, "album")) == ALBUMS
    assert set(ours(worker, "movie")) == movies


def _dump(db):
    """The music DB's content, schema included (WAL read too)."""
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        copy_db(db, tmp)
        con = sqlite3.connect(tmp)
        try:
            return list(con.iterdump())
        finally:
            con.close()
    finally:
        os.unlink(tmp)


def _restore(db, saved):
    for name in (db, db + "-wal", db + "-shm"):
        if os.path.exists(name):
            os.unlink(name)
    copy_db(saved, db)


def test_unknown_music_schema_keeps_video_sync(worker, kdev, synced):
    """A music DB without a column Jellybear writes: music is off, nothing is written to
    it, video sync goes on."""
    db = music_db(worker)
    movies = set(ours(worker, "movie"))
    fd, saved = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    state = {}

    def drop_comment():
        copy_db(db, saved)
        con = sqlite3.connect(db)
        try:
            # SQLite refuses DROP COLUMN while a view names the column
            for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type='view'"
                                       " AND sql LIKE '%comment%'").fetchall():
                con.execute('DROP VIEW "%s"' % name)
            con.execute("ALTER TABLE song DROP COLUMN comment")
            con.commit()
        finally:
            con.close()
        state["dump"] = _dump(db)
    try:
        restart_kodi(worker, kdev, drop_comment)
        # Kodi starts a new log; the service's start is in it
        wait_for(lambda: "music database not supported, music off" in log_since(worker, 0),
                 30, "music off at the start", interval=1)
        wait_for(lambda: "catch-up (start)" in log_since(worker, 0), 60,
                 "video catch-up at the start", interval=1)
        assert set(ours(worker, "movie")) == movies
        time.sleep(10)      # the start's catch-up runs: still no write
        assert _dump(db) == state["dump"]
        assert "service failed" not in log_since(worker, 0)
    finally:
        restart_kodi(worker, kdev, lambda: _restore(db, saved))
        os.unlink(saved)
    wait_for(lambda: all_synced(worker), 120, "music back after the restore", interval=1)


def _set_mode(worker, mode):
    jellybear_db(worker, "UPDATE library_choice SET mode=? WHERE library_id=?",
                 (mode, worker.seed["libraries"][LIBRARY]))


def test_music_library_off_removes_its_rows(worker, kdev, synced):
    movies = set(ours(worker, "movie"))
    jb = os.path.join(worker.addon_data, "jellybear.db")
    before = foreign_music_tables(music_db(worker), jb)
    try:
        restart_kodi(worker, kdev, lambda: _set_mode(worker, "off"))
        wait_for(lambda: not our_songs(worker), 60, "our songs removed", interval=1)
        wait_for(lambda: not jellybear_db(worker, "SELECT 1 FROM item_map WHERE"
                                          " kodi_db='music'"), 30, "music mapping removed",
                 interval=1)
        assert set(ours(worker, "movie")) == movies
        diff = table_diff(before, foreign_music_tables(music_db(worker), jb))
        assert not diff, diff
    finally:
        restart_kodi(worker, kdev, lambda: _set_mode(worker, "sync"))
    wait_for(lambda: all_synced(worker), 120, "music synced again", interval=1)


# a song without an album (final review C1): the worker's own media get one file


@contextmanager
def _loose_song(worker, artist):
    """The Jellyfin item id of a song without an album (and with ``artist``, or none) in the
    Music library; the file goes again afterwards, and its song leaves Kodi."""
    folder = media_dir(worker)
    path = os.path.join(folder, LOOSE + ".mp3")
    source = os.path.join(folder, "Neon Drift", "Pulse City", "01 - Overdrive.mp3")
    assert not os.path.exists(path)
    album_less_mp3(source, path, LOOSE, artist)
    try:
        (item, _), = refresh_library(worker, lambda: loose_items(worker),
                                     "album-less song on the server").items()
        # a file at the library's top is listed but never probed by the library scan: no
        # artist, no runtime; the item's own refresh reads its tags
        worker.jf("POST", "/Items/%s/Refresh?MetadataRefreshMode=FullRefresh"
                  "&ReplaceAllMetadata=true" % item)
        dto = wait_for(lambda: loose_items(worker).get(item, {}).get("RunTimeTicks")
                       and loose_items(worker)[item], 60, "album-less song read", interval=2)
        assert not dto.get("AlbumId"), dto
        assert [a["Name"] for a in dto["ArtistItems"]] == ([artist] if artist else []), dto
        yield item
    finally:
        os.unlink(path)
        refresh_library(worker, lambda: not loose_items(worker),
                        "album-less song gone from the server")
    wait_for(lambda: len(our_songs(worker)) == SONGS, 90, "album-less song gone from Kodi",
             interval=1)


@pytest.fixture
def loose_song(worker, synced):
    with _loose_song(worker, LOOSE_ARTIST) as item:
        yield item


@pytest.fixture
def artist_less_song(worker, synced):
    with _loose_song(worker, "") as item:
        yield item


def test_album_less_song_syncs_survives_and_plays(worker, kdev, loose_song, stopped):
    """Its album is a single of ours, never mapped: the drift repair at a start must keep
    it (and the song on it), and the song plays from it."""
    item = loose_song
    # a live change cannot place a song without an album; the start's catch-up does
    restart_kodi(worker, kdev)
    song = wait_for(lambda: our_songs(worker).get(item), 90, "album-less song in Kodi",
                    interval=1)
    songid, albumid = song["songid"], song["albumid"]
    assert song["title"] == LOOSE and song["artist"] == [LOOSE_ARTIST]
    assert albumid not in mapped(worker, "album").values()
    assert len(our_songs(worker)) == SONGS + 1

    restart_kodi(worker, kdev)      # drift repair at the start
    wait_for(lambda: "catch-up (start)" in log_since(worker, 0), 60, "catch-up at the start",
             interval=1)
    time.sleep(10)
    song = our_songs(worker).get(item)
    assert song and (song["songid"], song["albumid"]) == (songid, albumid), song
    assert len(our_songs(worker)) == SONGS + 1

    _unplayed(worker, item, songid)
    try:
        clients = _play_and_stop(worker, kdev, albumid, songid, item)
        assert "Jellybear" in clients, clients
    finally:
        close_dialogs(kdev, worker)
        stop(worker)
        _unplayed(worker, item, songid)


def test_artist_less_song_shows_in_kodi(worker, kdev, artist_less_song):
    """No artist on the server: linked to Kodi's [Missing Tag] artist, as Kodi's scanner
    does, so Kodi lists it (it lists no song without an artist link)."""
    item = artist_less_song
    restart_kodi(worker, kdev)      # the start's catch-up places a song without an album
    song = wait_for(lambda: our_songs(worker).get(item), 90, "artist-less song in Kodi",
                    interval=1)
    details = song_details(worker, song["songid"], "title", "artist", "artistid", "albumid")
    assert details["title"] == LOOSE
    assert details["albumid"] == song["albumid"]
    missing = read_db(music_db(worker), "SELECT idArtist FROM artist WHERE strArtist = ?",
                      ("[Missing Tag]",))
    assert details["artistid"] == [missing[0][0]], details


# every album opens (Task 6): Kodi's album info waits for ever when GetAlbum fails, as it
# does for an album without a song or without an album artist

INFO_OPEN = "Window.IsActive(musicinformation)"


def _album_ids(worker) -> set:
    return {a["albumid"] for a in worker.rpc("AudioLibrary.GetAlbums").get("albums", [])}


def _our_albums_without_songs(worker) -> list:
    ids = ",".join(str(i) for i in mapped(worker, "album").values()) or "0"
    return read_db(music_db(worker), "SELECT a.idAlbum FROM album a WHERE a.idAlbum IN (%s)"
                   " AND NOT EXISTS (SELECT 1 FROM song s WHERE s.idAlbum = a.idAlbum)" % ids)


def _open_every_album(worker, kdev, timeout=5.0) -> dict:
    """Open each album of Nightcity's Home, Music page, "New albums" row with Action(Info),
    as a click does: {albumid: seconds until Kodi's album info showed, None if it did not
    within ``timeout``}."""
    opened = {}
    for position in range(len(_album_ids(worker))):
        close_dialogs(kdev, worker)
        wait_for(lambda: worker.rpc("XBMC.GetInfoBooleans", {"booleans": [
            "Window.IsActive(home)"]})["Window.IsActive(home)"], 10, "Home", interval=0.3)
        kdev("builtin", "SetFocus(9107)")
        time.sleep(0.8)
        kdev("builtin", "SetFocus(9801,%d,absolute)" % position)

        def focused():
            seen = worker.rpc("XBMC.GetInfoLabels", {"labels": [
                "System.CurrentControlID", "ListItem.DBID", "ListItem.DBType"]})
            ok = seen["System.CurrentControlID"] == "9801" and seen["ListItem.DBType"] == "album"
            return seen if ok else None
        seen = wait_for(focused, 10, "album card %d focused" % position, interval=0.3)
        started = time.monotonic()
        kdev("builtin", "Action(Info)")
        took = None
        while time.monotonic() - started < timeout:
            if worker.rpc("XBMC.GetInfoBooleans", {"booleans": [INFO_OPEN]})[INFO_OPEN]:
                took = round(time.monotonic() - started, 2)
                break
            time.sleep(0.1)
        opened[int(seen["ListItem.DBID"])] = took
        worker.rpc("Input.Back")
    close_dialogs(kdev, worker)
    return opened


def test_every_album_opens_while_its_songs_are_slow(worker, kdev, synced, via_faultproxy):
    """A first sync whose song listing hangs leaves no album of ours without a song: every
    album opens its info page (0.3.1 wrote the albums a phase before their songs; those
    never opened)."""
    restart_kodi(worker, kdev, lambda: _set_mode(worker, "off"))
    wait_for(lambda: not mapped(worker, "album") and not our_songs(worker), 60,
             "our music removed", interval=1)
    kdev("fault", "add", "includeItemTypes=Audio", "--delay", "20", "--times", "1")
    restart_kodi(worker, kdev, lambda: _set_mode(worker, "sync"))
    try:
        # the artists are in, the first song page waits in the fault proxy
        wait_for(lambda: len(mapped(worker, "artist")) == len(ARTISTS), 60, "artists synced",
                 interval=0.5)
        assert not our_songs(worker)
        assert not mapped(worker, "album")      # no album before its songs
        # the albums there now: the delayed song page may end while they are opened, and ours
        # then come in
        there = _album_ids(worker)
        opened = _open_every_album(worker, kdev)
        assert opened and all(opened.values()), opened
        assert set(opened) == there
    finally:
        kdev("fault", "clear")
    wait_for(lambda: all_synced(worker), 180, "music synced", interval=1)
    assert _our_albums_without_songs(worker) == []
    opened = _open_every_album(worker, kdev)
    assert set(opened) == _album_ids(worker) and len(opened) == 2 * ALBUMS, opened
    assert all(opened.values()), opened
