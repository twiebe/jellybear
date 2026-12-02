"""Task 6: Kodi opens every album Jellybear writes. Kodi's album info waits forever when
CMusicDatabase::GetAlbum finds no album artist or no song with an artist, so an album
never reaches Kodi (or a music scan) without one of its songs, and drift repair rewrites
our albums and songs that lost their artist links."""
from contextlib import contextmanager
from datetime import timedelta

import pytest

from fakes import SERVER_DATE, http_error
from music_fakes import album_raw, artist_raw, song_raw
from jellybear.domain.errors import ConnectionLost, ItemError
from jellybear.domain.events import Change, ChangeKind
from test_music_sync import CONN, MUSIC, Rig, real_music, ref, small_pages  # noqa: F401

SAVED = {"DateLastSaved": "2026-03-01T12:00:00Z"}


def _albums_without_songs(store):
    """Album rows of the fake store that no song row hangs on."""
    albums = {r["kref"] for r in store.rows.values() if r["kref"].kodi_type == "album"}
    held = {r["parent"] for r in store.rows.values() if r["kref"].kodi_type == "song"}
    return albums - held


def _watch_commits(store):
    """After each committed transaction of ``store``: its albums without a song."""
    seen = []
    transaction = store.transaction

    @contextmanager
    def watched():
        with transaction() as txn:
            yield txn
        seen.append(_albums_without_songs(store))
    store.transaction = watched
    return seen


def test_interrupted_first_sync_leaves_no_album_without_a_song():
    rig = Rig()
    # song i is on album (i % 3) + 1; listed newest first: s6 s5 | s4 s3 | s2 s1
    rig.library(artists=2, albums=3, songs=6)
    scans = []
    rig.signal.batch_written = lambda: scans.append(_albums_without_songs(rig.music))
    commits = _watch_commits(rig.music)
    rig.server.page_errors[2] = ConnectionLost("gone")     # the second song page

    with pytest.raises(ConnectionLost):
        rig.sync.first_sync(MUSIC)

    assert _albums_without_songs(rig.music) == set()
    assert all(not left for left in commits)
    assert scans and all(not left for left in scans)
    # the first song page brought its albums: s6 (al1), s5 (al3)
    assert rig.mapped() == {"ar1", "ar2", "al1", "al3", "s6", "s5"}
    assert rig.mapping.progress(CONN.id, MUSIC.id, "song") == 2      # resumes after s5
    assert rig.mapping.watermark(CONN.id, MUSIC.id) is None

    del rig.server.page_errors[2]
    rig.sync.first_sync(MUSIC)

    assert _albums_without_songs(rig.music) == set()
    assert all(not left for left in commits)
    assert rig.mapped() == {"ar1", "ar2", "al1", "al2", "al3",
                            "s1", "s2", "s3", "s4", "s5", "s6"}
    assert rig.mapping.watermark(CONN.id, MUSIC.id) == SERVER_DATE


def test_first_sync_skips_an_album_without_songs_and_keeps_it_from_every_listing():
    rig = Rig()
    rig.library(artists=1, albums=2, songs=3)
    rig.server.raws[MUSIC.id].append(album_raw("al9", day=9))     # no song in Jellyfin

    rig.sync.first_sync(MUSIC)

    assert "al9" not in rig.mapped() and _albums_without_songs(rig.music) == set()
    assert rig.mapping.failures(CONN.id) == []

    def listed():
        return [c for c in rig.server.calls if c[0] == "id_etags" and c[1] == MUSIC.id]

    rig.server.calls.clear()
    rig.sync.catch_up("start")      # the counts differ once: listed, al9 noted
    assert listed()
    assert "al9" not in rig.mapped() and _albums_without_songs(rig.music) == set()

    rig.server.calls.clear()
    rig.server.queries.clear()
    rig.sync.catch_up("idle")       # noted: no listing, no fetch
    assert not listed()
    assert not [q for q in rig.server.queries if q["ids"] and "al9" in q["ids"]]

    # its first song arrives: album and song in one transaction
    rig.server.raws[MUSIC.id].append(song_raw("s9", "al9", day=10, **SAVED))
    commits = _watch_commits(rig.music)
    rig.sync.catch_up("idle")

    assert {"al9", "s9"} <= rig.mapped()
    assert rig.music.rows["s9"]["parent"] == rig.kref("al9")
    assert all(not left for left in commits)


def test_catch_up_page_boundary_keeps_a_new_album_with_its_songs():
    rig = Rig(libraries=(MUSIC,))
    rig.seed(MUSIC, album_raw("al1"), song_raw("s1", "al1"))
    rig.mapping.set_watermark(CONN.id, MUSIC.id, SERVER_DATE - timedelta(days=1))
    # the delta, newest first, two per page: al8 s7 | s81 s82
    rig.server.raws[MUSIC.id] += [album_raw("al8", day=9, **SAVED),
                                  song_raw("s7", "al1", day=8, **SAVED),
                                  song_raw("s81", "al8", day=7, **SAVED),
                                  song_raw("s82", "al8", day=6, **SAVED)]
    commits = _watch_commits(rig.music)

    rig.sync.catch_up("start")

    assert all(not left for left in commits)
    assert {"al8", "s81", "s82", "s7"} <= rig.mapped()
    assert rig.music.rows["s81"]["parent"] == rig.kref("al8")


def test_a_new_album_alone_from_the_socket_waits_for_its_song():
    rig = Rig(libraries=(MUSIC,))
    rig.seed(MUSIC, album_raw("al1"), song_raw("s1", "al1"))
    rig.server.raws[MUSIC.id].append(album_raw("al9", day=9))
    rig.signal.batches = 0

    assert rig.sync.apply({ref("al9"): Change(ref("al9"), ChangeKind.UPDATED)}) == {}

    assert "al9" not in rig.mapped() and _albums_without_songs(rig.music) == set()
    assert rig.signal.batches == 0
    assert rig.mapping.failures(CONN.id) == []

    rig.server.raws[MUSIC.id].append(song_raw("s9", "al9", day=9))
    rig.sync.apply({ref("s9"): Change(ref("s9"), ChangeKind.UPDATED)})

    assert {"al9", "s9"} <= rig.mapped()
    assert rig.signal.batches == 1


def test_an_album_whose_songs_all_fail_is_not_left_behind():
    rig = Rig(music_broken=["s1", "s3", "s5"])     # every song of al2
    rig.library(artists=1, albums=2, songs=5)       # al1: s2 s4; al2: s1 s3 s5

    rig.sync.first_sync(MUSIC)

    assert _albums_without_songs(rig.music) == set()
    assert "al2" not in rig.mapped()
    assert set(rig.failed()) == {"s1", "s3", "s5"}

    rig.music.broken.clear()
    rig.clock.advance(3600)
    rig.sync.catch_up("start")                      # the retry brings the album along

    assert {"al2", "s1", "s3", "s5"} <= rig.mapped()
    assert _albums_without_songs(rig.music) == set()


# Kodi's own joins on a real MyMusic

def _get_album_fails(conn):
    """Album ids for which CMusicDatabase::GetAlbum returns false (MusicDatabase.cpp
    1579-1628): no albumartistview row, or no songview row joined with songartistview."""
    albums = [r[0] for r in conn.execute("SELECT idAlbum FROM album")]
    failing = []
    for album_id in albums:
        head = conn.execute(
            "SELECT COUNT(*) FROM albumview JOIN albumartistview"
            " ON albumview.idAlbum = albumartistview.idAlbum"
            " WHERE albumview.idAlbum = ?", (album_id,)).fetchone()[0]
        songs = conn.execute(
            "SELECT COUNT(*) FROM songview JOIN songartistview"
            " ON songview.idSong = songartistview.idSong"
            " WHERE songview.idAlbum = ?", (album_id,)).fetchone()[0]
        if not head or not songs:
            failing.append(album_id)
    return failing


def test_kodi_opens_every_album_of_an_interrupted_first_sync(real_music):
    rig = real_music
    rig.library(artists=2, albums=3, songs=6)
    rig.server.page_errors[2] = ConnectionLost("gone")

    with pytest.raises(ConnectionLost):
        rig.sync.first_sync(MUSIC)

    assert rig.conn.execute("SELECT COUNT(*) FROM album").fetchone()[0] == 2
    assert _get_album_fails(rig.conn) == []

    del rig.server.page_errors[2]
    rig.sync.first_sync(MUSIC)

    assert rig.conn.execute("SELECT COUNT(*) FROM album").fetchone()[0] == 3
    assert _get_album_fails(rig.conn) == []


def _links(conn, album_id):
    return (conn.execute("SELECT COUNT(*) FROM album_artist WHERE idAlbum = ?",
                         (album_id,)).fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM song_artist JOIN song USING (idSong)"
                         " WHERE song.idAlbum = ?", (album_id,)).fetchone()[0])


def test_drift_repair_restores_the_links_a_deleted_foreign_artist_took(real_music):
    rig = real_music
    # jellyfin-kodi's artist row of the same name: ours links it by name (M1)
    foreign = rig.conn.execute(
        "INSERT INTO artist (strArtist) VALUES ('Neon Drift')").lastrowid
    rig.conn.commit()
    rig.seed(MUSIC, album_raw("al1"), song_raw("s1", "al1"), song_raw("s2", "al1"))
    album = rig.kref("al1").kodi_id
    assert _links(rig.conn, album) == (1, 2)
    # jellyfin-kodi removes its artist; Kodi's tgrDeleteArtist takes our links along
    rig.conn.execute("DELETE FROM artist WHERE idArtist = ?", (foreign,))
    rig.conn.commit()
    assert _links(rig.conn, album) == (0, 0)
    assert _get_album_fails(rig.conn) == [album]

    rig.sync.repair_drift()

    assert rig.mapped() == {"al1", "s1", "s2"}
    assert rig.kref("al1").kodi_id == album             # the same rows, linked again
    assert _links(rig.conn, album) == (1, 2)
    assert _get_album_fails(rig.conn) == []


def test_drift_repair_rewrites_an_album_that_lost_only_its_album_artist(real_music):
    rig = real_music
    rig.seed(MUSIC, album_raw("al1"), song_raw("s1", "al1"))
    album = rig.kref("al1").kodi_id
    rig.conn.execute("DELETE FROM album_artist WHERE idAlbum = ?", (album,))
    rig.conn.commit()

    rig.sync.repair_drift()

    assert rig.kref("al1").kodi_id == album
    assert _links(rig.conn, album) == (1, 1)
    assert _get_album_fails(rig.conn) == []


def test_drift_repair_takes_out_an_album_0_3_1_left_without_songs(real_music):
    """0.3.1's album phase wrote albums before their songs; one without songs in
    Jellyfin stayed empty in Kodi and never opened."""
    rig = real_music
    rig.seed(MUSIC, album_raw("al1"), song_raw("s1", "al1"))
    rig.server.raws[MUSIC.id].append(album_raw("al9", day=9))
    # as 0.3.1 wrote it: the album row and its mapping, no song
    items = rig.server._items([r for r in rig.server.raws[MUSIC.id] if r["Id"] == "al9"],
                              MUSIC.id)
    with rig.store.transaction() as tx:
        kref = tx.upsert(items[0].item, None)
    with rig.mapping.batch():
        rig.mapping.put_item(ref("al9"), MUSIC.id, kref, items[0].item.etag,
                             items[0].item.user_data, kodi_db="music")
    assert _get_album_fails(rig.conn) == [kref.kodi_id]

    rig.sync.repair_drift()

    assert "al9" not in rig.mapped()
    assert _get_album_fails(rig.conn) == []
    assert rig.mapped() == {"al1", "s1"}


def test_a_noted_album_gone_from_the_server_is_no_longer_counted():
    rig = Rig()
    rig.library(artists=1, albums=1, songs=1)
    rig.server.raws[MUSIC.id].append(album_raw("al9", day=9))     # no song in Jellyfin
    rig.sync.first_sync(MUSIC)
    rig.sync.catch_up("start")
    assert rig.mapping.meta_get("empty_albums:%s:%s" % (CONN.id, MUSIC.id)) == "al9"

    rig.server.raws[MUSIC.id] = [r for r in rig.server.raws[MUSIC.id] if r["Id"] != "al9"]
    rig.sync.catch_up("idle")       # the counts differ once: listed, al9 forgotten

    assert rig.mapping.meta_get("empty_albums:%s:%s" % (CONN.id, MUSIC.id)) == ""
    rig.server.calls.clear()
    rig.sync.catch_up("idle")
    assert not [c for c in rig.server.calls if c[0] == "id_etags"]


# fix round: albums a song leaves, artist-less rows without [Missing Tag], failures

NOTED = "empty_albums:%s:%s" % (CONN.id, MUSIC.id)


def test_an_album_whose_last_song_moves_away_leaves_kodi(real_music):
    rig = real_music
    rig.seed(MUSIC, album_raw("al1"), album_raw("al2"), song_raw("s1", "al1"),
             song_raw("s2", "al2"))
    al1 = rig.kref("al1").kodi_id
    rig.server.raws[MUSIC.id] = [r for r in rig.server.raws[MUSIC.id] if r["Id"] != "s1"]
    rig.server.raws[MUSIC.id].append(song_raw("s1", "al2", etag="e2"))   # retagged
    rig.signal.batches = 0

    assert rig.sync.apply({ref("s1"): Change(ref("s1"), ChangeKind.UPDATED)}) == {}

    assert rig.conn.execute("SELECT 1 FROM album WHERE idAlbum = ?", (al1,)).fetchone() is None
    assert rig.mapped() == {"al2", "s1", "s2"}
    assert rig.mapping.meta_get(NOTED) == "al1"
    assert _get_album_fails(rig.conn) == []
    assert rig.signal.batches == 1


def test_an_album_whose_last_song_is_removed_leaves_kodi(real_music):
    rig = real_music
    rig.seed(MUSIC, album_raw("al1"), album_raw("al2"), song_raw("s1", "al1"),
             song_raw("s2", "al2"))
    al1 = rig.kref("al1").kodi_id

    rig.sync.apply({ref("s1"): Change(ref("s1"), ChangeKind.REMOVED)})

    assert rig.conn.execute("SELECT 1 FROM album WHERE idAlbum = ?", (al1,)).fetchone() is None
    assert rig.mapped() == {"al2", "s2"}
    assert rig.mapping.meta_get(NOTED) == "al1"
    assert _get_album_fails(rig.conn) == []


def test_drift_repair_leaves_artist_less_rows_without_a_missing_tag_row(real_music):
    rig = real_music
    rig.conn.execute("DELETE FROM artist WHERE strArtist = '[Missing Tag]'")
    rig.conn.commit()
    rig.seed(MUSIC, album_raw("al1", AlbumArtists=[]), song_raw("s1", "al1", ArtistItems=[]))

    rig.sync.repair_drift()

    assert not [q for q in rig.server.queries if q["ids"]]     # nothing fetched again
    assert rig.mapped() == {"al1", "s1"}


def test_a_failed_take_out_is_a_failure_the_retry_takes_out(monkeypatch):
    import fakes
    rig = Rig(libraries=(MUSIC,))
    rig.seed(MUSIC, album_raw("al1"), song_raw("s1", "al1"))
    rig.mapping.set_watermark(CONN.id, MUSIC.id, SERVER_DATE)
    rig.server.raws[MUSIC.id].append(album_raw("al9", day=9))
    remove = fakes._FakeTxn.remove

    def refuse(self, kref, **kw):
        raise ItemError("locked row")
    monkeypatch.setattr(fakes._FakeTxn, "remove", refuse)

    rig.sync.apply({ref("al9"): Change(ref("al9"), ChangeKind.UPDATED)})

    assert "al9" in rig.failed() and "al9" not in rig.mapped()
    monkeypatch.setattr(fakes._FakeTxn, "remove", remove)
    rig.clock.advance(3600)
    rig.sync.retry_failed()

    assert rig.failed() == {} and "al9" not in rig.mapped()
    assert rig.mapping.meta_get(NOTED) == "al9"


def test_drift_repair_with_a_mapped_artist_item_on_the_deleted_foreign_row(real_music):
    """The owner's case B: the artist item is mapped to the foreign row Jellyfin for Kodi
    deleted, and no etag changed."""
    rig = real_music
    foreign = rig.conn.execute(
        "INSERT INTO artist (strArtist) VALUES ('Neon Drift')").lastrowid
    rig.conn.commit()
    rig.seed(MUSIC, artist_raw("ar1", Name="Neon Drift"), album_raw("al1"),
             song_raw("s1", "al1"), song_raw("s2", "al1"))
    album = rig.kref("al1").kodi_id
    rig.conn.execute("DELETE FROM artist WHERE idArtist = ?", (foreign,))
    rig.conn.commit()
    assert _get_album_fails(rig.conn) == [album]

    rig.sync.repair_drift()

    assert rig.mapped() == {"ar1", "al1", "s1", "s2"}
    assert _links(rig.conn, album) == (1, 2)
    assert _get_album_fails(rig.conn) == []
    assert rig.conn.execute("SELECT COUNT(*) FROM artist WHERE idArtist = ?",
                            (rig.kref("ar1").kodi_id,)).fetchone()[0] == 1
    rig.sync.repair_drift()                                   # the second start is stable
    assert _get_album_fails(rig.conn) == []


def test_an_album_the_server_refuses_is_asked_for_once_per_run(small_pages):
    rig = Rig()
    rig.server.raws.setdefault(MUSIC.id, []).extend(
        [artist_raw("ar1", Name="Neon Drift")] + [song_raw("s%d" % i, "al1", day=i)
                                                  for i in range(1, 5)])
    rig.server.id_errors["al1"] = http_error(500)
    rig.sync.first_sync(MUSIC)
    asked = [q for q in rig.server.queries if q["ids"] and "al1" in q["ids"]]
    assert len(asked) <= 2, asked          # the batch, then the one item; not again per page
