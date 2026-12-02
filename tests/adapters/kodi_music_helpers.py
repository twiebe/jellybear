"""Builders, the ``music_db`` fixture and queries shared by the Kodi music writer tests."""
import dataclasses
import os
import shutil
from types import SimpleNamespace

import pytest

from jellybear.adapters.kodi_db.music_writer import KodiMusicStore
from jellybear.adapters.kodi_db.schema_music import open_music_checked
from jellybear.adapters.mapping.store import SqliteMappingStore
from jellybear.domain.model import ItemKind, ItemRef, UserData
from jellybear.domain.music import MusicItem

FIXTURES = os.path.join(os.path.dirname(__file__), "..", "fixtures", "kodi_db")
PLAY = "plugin://plugin.video.jellybear/play/"
CID = "c1"

NO_USER_DATA = UserData(False, 0, 0.0, None, False)


@pytest.fixture(params=["MyMusic83.db", "MyMusic84.db"])
def music_db(request, tmp_path):
    """A copy of the music fixture (the committed file is never written), jellybear.db and
    a KodiMusicStore on them. ``conn`` is the store's connection with ``jb`` attached."""
    path = str(tmp_path / request.param)
    shutil.copyfile(os.path.join(FIXTURES, request.param), path)
    jb_path = str(tmp_path / "jellybear.db")
    mapping = SqliteMappingStore(jb_path)
    conn, profile = open_music_checked(path)
    store = KodiMusicStore(conn, profile, jb_path)
    ns = SimpleNamespace(path=path, jb_path=jb_path, conn=conn, profile=profile,
                         mapping=mapping, store=store)
    yield ns
    conn.close()
    mapping.close()


def _item(kind, item_id, cid, **fields):
    base = MusicItem(
        ref=ItemRef(cid, item_id), kind=kind, library_id="LM", etag="e1", title="",
        sort_title="", plot="", year=None, release_date=None, runtime_seconds=0, rating=None,
        genres=(), artists=(), album_artists=(), album_id=None, album_title="", track=None,
        disc=None, musicbrainz={}, artwork={}, user_data=NO_USER_DATA,
        date_added="2026-10-28 00:55:52", bitrate=0, sample_rate=0, channels=0,
    )
    return dataclasses.replace(base, **fields)


def artist(item_id="ar1", title="Kdev Artist", cid=CID, **changes):
    fields = dict(title=title, sort_title=title, plot="An artist.", genres=("Synthwave",),
                  artists=(title,), musicbrainz={"artist": "mb-" + item_id},
                  artwork={"thumb": "http://s/%s.jpg" % item_id})
    fields.update(changes)
    return _item(ItemKind.MUSIC_ARTIST, item_id, cid, **fields)


def album(item_id="al1", title="Kdev Album", artists=("Kdev Artist",), cid=CID, **changes):
    fields = dict(title=title, sort_title=title, plot="A review.", year=2020,
                  release_date="2020-05-01", rating=7.5, genres=("Synthwave",),
                  artists=artists, musicbrainz={"album": "mb-" + item_id,
                                                "releasegroup": "rg-" + item_id},
                  artwork={"thumb": "http://s/%s.jpg" % item_id})
    fields.update(changes)
    return _item(ItemKind.MUSIC_ALBUM, item_id, cid, **fields)


def song(item_id="so1", title="Kdev Song", track=1, album_id="al1", cid=CID, **changes):
    fields = dict(title=title, sort_title=title, plot="", year=2020, release_date="2020",
                  runtime_seconds=215, rating=6.0, genres=("Synthwave",),
                  artists=("Kdev Artist",), album_artists=("Kdev Artist",), album_id=album_id,
                  album_title="Kdev Album", track=track, disc=None,
                  musicbrainz={"track": "mb-" + item_id}, bitrate=320000, sample_rate=44100,
                  channels=2)
    fields.update(changes)
    return _item(ItemKind.AUDIO, item_id, cid, **fields)


def add(store, item, existing=None, parent=None):
    with store.transaction() as tx:
        return tx.upsert(item, existing, parent)


def one(conn, sql, args=()):
    return conn.execute(sql, args).fetchone()


def rows(conn, sql, args=()):
    return conn.execute(sql, args).fetchall()


def count(conn, table, where="1", args=()):
    return conn.execute("SELECT count(*) FROM %s WHERE %s" % (table, where), args).fetchone()[0]


def music_mark(conn, table, row_id):
    """The name of Jellybear's music mark on ``table`` row ``row_id``, None without one."""
    row = one(conn, "SELECT name FROM jb.shared_row WHERE kodi_db = 'music'"
                    " AND kodi_table = ? AND row_id = ?", (table, row_id))
    return None if row is None else row[0]


def artist_id(conn, name):
    row = one(conn, "SELECT idArtist FROM artist WHERE strArtist = ?", (name,))
    return None if row is None else row[0]


def genre_id(conn, name):
    row = one(conn, "SELECT idGenre FROM genre WHERE strGenre = ?", (name,))
    return None if row is None else row[0]


def insert_foreign_artist(conn, name, biography="local", mbid=None):
    """An artist row a local scan or another add-on made, with art of its own."""
    cur = conn.cursor()
    cur.execute("BEGIN")
    cur.execute("INSERT INTO artist(strArtist, strBiography, strMusicBrainzArtistID)"
                " VALUES (?, ?, ?)", (name, biography, mbid))
    row_id = cur.lastrowid
    cur.execute("INSERT INTO art(media_id, media_type, type, url) VALUES (?, 'artist', 'thumb',"
                " '/local/thumb.jpg')", (row_id,))
    cur.execute("COMMIT")
    return row_id
