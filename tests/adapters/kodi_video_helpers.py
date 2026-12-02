"""Builders and queries shared by the Kodi video writer tests."""
import dataclasses
import os

from jellybear.domain.model import ItemKind, ItemRef, KodiRef, MediaItem, Person, Stream, UserData

FIXTURES = os.path.join(os.path.dirname(__file__), "..", "fixtures", "kodi_db")
PLAY = "plugin://plugin.video.jellybear/play/"
OURS = "plugin://plugin.video.jellybear/"
SHOW = "plugin://plugin.video.jellybear/show/"
# a series row: strContent, strScraper, noUpdate, useFolderNames
SERIES_ROW = ("tvshows", "metadata.local", 1, 1)

NO_USER_DATA = UserData(False, 0, 0.0, None, False)


def movie(item_id="m1", cid="c1", **changes):
    base = MediaItem(
        ref=ItemRef(cid, item_id), kind=ItemKind.MOVIE, library_id="L1", etag="e1",
        title="The Matrix", sort_title="Matrix", original_title="The Matrix",
        plot="Neo wakes up.", tagline="Free your mind", year=1999, premiered="1999-03-31",
        runtime_seconds=8160, rating=8.2, votes=1000, mpaa="R",
        genres=("Kdev Genre", "Action"), studios=("Kdev Studio",), countries=("Kdev Land",),
        people=(Person("Kdev Actor", "Neo", "Actor", "http://s/actor.jpg"),
                Person("Kdev Director", "", "Director", None),
                Person("Kdev Writer", "", "Writer", None)),
        unique_ids={"imdb": "tt0133093", "tmdb": "603"},
        artwork={"poster": "http://s/poster.jpg", "fanart": "http://s/fanart.jpg"},
        trailer="plugin://plugin.video.youtube/play/?video_id=x",
        user_data=NO_USER_DATA, series_id=None, season_id=None, season_number=None,
        episode_number=None, date_added="2026-10-28 00:55:52",
        streams=(Stream("video", "h264", 1920, 1080, 1.7778, 8160, 0, "", "hdr10"),
                 Stream("audio", "aac", 0, 0, 0.0, 8160, 6, "eng", ""),
                 Stream("subtitle", "srt", 0, 0, 0.0, 8160, 0, "ger", "")),
    )
    return dataclasses.replace(base, **changes)


def series(item_id="s1", cid="c1", **changes):
    base = movie(item_id, cid, kind=ItemKind.SERIES, library_id="L2", title="Kdev Show",
                 sort_title="Show", original_title="Kdev Show Original", plot="A show.",
                 tagline="", year=2001, premiered="2001-09-01", runtime_seconds=0,
                 rating=7.5, votes=50, mpaa="TV-14", genres=("Kdev Genre",),
                 studios=("Kdev Network",), countries=(),
                 people=(Person("Kdev Actor", "Lead", "Actor", None),),
                 unique_ids={"tvdb": "12345"},
                 artwork={"poster": "http://s/show.jpg"}, trailer="", streams=())
    return dataclasses.replace(base, **changes)


def season(item_id="se1", number=1, series_id="s1", cid="c1", **changes):
    base = movie(item_id, cid, kind=ItemKind.SEASON, library_id="L2",
                 title="Season %s" % number, sort_title="", original_title="", plot="",
                 tagline="", year=None, premiered=None, runtime_seconds=0, rating=None,
                 votes=0, mpaa="", genres=(), studios=(), countries=(), people=(),
                 unique_ids={}, artwork={"poster": "http://s/season.jpg"}, trailer="",
                 streams=(), series_id=series_id, season_number=number)
    return dataclasses.replace(base, **changes)


def episode(item_id="e1", season_number=1, number=1, series_id="s1", season_id="se1",
            cid="c1", **changes):
    base = movie(item_id, cid, kind=ItemKind.EPISODE, library_id="L2",
                 title="Episode %s" % item_id, sort_title="", original_title="",
                 plot="Things happen.", tagline="", year=2001, premiered="2001-09-08",
                 runtime_seconds=2700, rating=8.0, votes=10, mpaa="", genres=("Kdev Genre",),
                 studios=(), countries=(),
                 people=(Person("Kdev Guest", "Guest", "Actor", None),
                         Person("Kdev Director", "", "Director", None),
                         Person("Kdev Writer", "", "Writer", None)),
                 unique_ids={"tvdb": "e-" + item_id},
                 artwork={"thumb": "http://s/%s.jpg" % item_id}, trailer="",
                 streams=(Stream("video", "h264", 1920, 1080, 1.7778, 2700, 0, "", ""),),
                 series_id=series_id, season_id=season_id, season_number=season_number,
                 episode_number=number)
    return dataclasses.replace(base, **changes)


def boxset(item_id="b1", title="Kdev Saga", cid="c1", **changes):
    base = movie(item_id, cid, kind=ItemKind.BOXSET, title=title, sort_title=title,
                 original_title="", plot="All of them.", tagline="", year=None,
                 premiered=None, runtime_seconds=0, rating=None, votes=0, mpaa="",
                 genres=(), studios=(), countries=(), people=(), unique_ids={},
                 artwork={"poster": "http://s/set.jpg"}, trailer="", streams=())
    return dataclasses.replace(base, **changes)


class Unbindable:
    """sqlite3 cannot bind this; the insert that gets it raises."""


def count(conn, table, where="1", args=()):
    return conn.execute("SELECT count(*) FROM %s WHERE %s" % (table, where), args).fetchone()[0]


def one(conn, sql, args=()):
    return conn.execute(sql, args).fetchone()


def add(store, item, existing=None, parent=None, members=()):
    with store.transaction() as tx:
        return tx.upsert(item, existing, parent, members=members)


def remove(store, kref, children=()):
    with store.transaction() as tx:
        tx.remove(kref, children=children)


def genre_id(conn, name):
    row = one(conn, "SELECT genre_id FROM genre WHERE name = ?", (name,))
    return row[0] if row else None


def marks(conn, table=None):
    if table is None:
        return conn.execute("SELECT count(*) FROM jb.shared_row").fetchone()[0]
    return conn.execute("SELECT count(*) FROM jb.shared_row WHERE kodi_table = ?",
                        (table,)).fetchone()[0]


def insert_foreign_movie(conn, filename="/media/movies/Local.mkv", path="/media/movies/"):
    cur = conn.cursor()
    cur.execute("BEGIN")
    cur.execute("INSERT INTO path(strPath, strContent) VALUES (?, 'movies')", (path,))
    path_id = cur.lastrowid
    cur.execute("INSERT INTO files(idPath, strFilename) VALUES (?, ?)", (path_id, filename))
    file_id = cur.lastrowid
    cur.execute("INSERT INTO movie(idFile, c00) VALUES (?, 'Local')", (file_id,))
    movie_id = cur.lastrowid
    cur.execute("COMMIT")
    return KodiRef("movie", movie_id, file_id, path_id)


def insert_foreign_show(conn, path="/media/tv/Local Show/"):
    """A show from Kodi's own scanner: tvshow, season 1, one episode. Returns the refs."""
    cur = conn.cursor()
    cur.execute("BEGIN")
    cur.execute("INSERT INTO path(strPath) VALUES (?)", (path,))
    path_id = cur.lastrowid
    cur.execute("INSERT INTO tvshow(c00) VALUES ('Local Show')")
    show_id = cur.lastrowid
    cur.execute("INSERT INTO tvshowlinkpath(idShow, idPath) VALUES (?, ?)", (show_id, path_id))
    cur.execute("INSERT INTO seasons(idShow, season) VALUES (?, 1)", (show_id,))
    season_id = cur.lastrowid
    cur.execute("INSERT INTO files(idPath, strFilename) VALUES (?, 'e1.mkv')", (path_id,))
    file_id = cur.lastrowid
    cur.execute("INSERT INTO episode(idFile, c00, c12, c13, idShow, idSeason)"
                " VALUES (?, 'Local Episode', '1', '1', ?, ?)", (file_id, show_id, season_id))
    episode_id = cur.lastrowid
    cur.execute("COMMIT")
    return (KodiRef("tvshow", show_id, None, path_id), KodiRef("season", season_id, None, None),
            KodiRef("episode", episode_id, file_id, path_id))
