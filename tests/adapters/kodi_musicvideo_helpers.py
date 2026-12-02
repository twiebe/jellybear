"""Builders for the music video tests of the Kodi video writer."""
import dataclasses

from jellybear.domain.model import ItemKind, Person, Stream
from kodi_video_helpers import movie

ARTISTS = ("Neon Drift", "Kaito Mori")


def musicvideo(item_id="mv1", cid="c1", **changes):
    """A music video as Task 2 maps it: its own people first, then the artists."""
    base = movie(item_id, cid, kind=ItemKind.MUSIC_VIDEO, library_id="L3",
                 title="Kdev Clip", sort_title="", original_title="",
                 plot="Lights at night.", tagline="", year=2020, premiered="2020-05-01",
                 runtime_seconds=215, rating=7.1, votes=12, mpaa="",
                 genres=("Synthwave", "Kdev Genre"), studios=("Kdev Label",), countries=(),
                 people=(Person("Kdev Actor", "Dancer", "Actor", "http://s/actor.jpg"),
                         Person("Kdev Director", "", "Director", None),
                         Person("Kdev Writer", "", "Writer", None))
                 + tuple(Person(a, "", "Artist", None) for a in ARTISTS),
                 unique_ids={"imdb": "tt9000001"},
                 artwork={"thumb": "http://s/mv-thumb.jpg", "fanart": "http://s/mv-fanart.jpg"},
                 trailer="",
                 streams=(Stream("video", "h264", 1920, 1080, 1.7778, 215, 0, "", ""),
                          Stream("audio", "aac", 0, 0, 0.0, 215, 2, "eng", "")),
                 album="Kdev Album", track=3)
    return dataclasses.replace(base, **changes)


def links(conn, table, media_id, media_type="musicvideo"):
    """(name, ...) of the people linked to one media item; actor_link with role and order."""
    if table == "actor_link":
        return conn.execute(
            "SELECT a.name, l.role, l.cast_order FROM actor_link l"
            " JOIN actor a ON a.actor_id = l.actor_id WHERE l.media_id = ? AND l.media_type = ?"
            " ORDER BY l.cast_order", (media_id, media_type)).fetchall()
    return [r[0] for r in conn.execute(
        "SELECT a.name FROM %s l JOIN actor a ON a.actor_id = l.actor_id"
        " WHERE l.media_id = ? AND l.media_type = ? ORDER BY a.name" % table,
        (media_id, media_type))]
