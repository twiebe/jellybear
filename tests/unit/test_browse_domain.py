from jellybear.domain.browse import (
    BROWSE_TYPES, HIDDEN_TYPES, PAGE_SIZE, BrowseEntry, Listing, content_of, listing_from_json,
    listing_to_json, playlists_entry, view_entry,
)
from jellybear.domain.model import Library, Stream


def entry(media="movie", folder=False, **kw):
    fields = dict(connection_id="c1", item_id="i1", kind="Movie", title="T", folder=folder,
                  media=media, info={}, resume=(0.0, 0.0), art={}, streams=(), properties={})
    fields.update(kw)
    return BrowseEntry(**fields)


def test_constants():
    assert PAGE_SIZE == 200
    assert BROWSE_TYPES == ("movies", "tvshows", "music", "musicvideos", "homevideos", "")
    assert HIDDEN_TYPES == ("playlists",)


def test_content_of_episodes_and_of_a_mix():
    assert content_of([entry("episode"), entry("episode")]) == "episodes"
    assert content_of([entry("movie"), entry("episode"), entry("movie")]) == "movies"
    assert content_of([entry("tvshow", True)]) == "tvshows"
    assert content_of([entry("season", True)]) == "seasons"
    assert content_of([entry("song")]) == "songs"
    assert content_of([entry("album", True)]) == "albums"
    assert content_of([entry("artist", True)]) == "artists"
    assert content_of([entry("musicvideo")]) == "musicvideos"


def test_content_of_plain_folders_and_unknowns():
    assert content_of([entry("", True), entry("", True)]) == "files"
    assert content_of([entry("", False), entry("video")]) == "videos"
    assert content_of([]) == "videos"


def test_view_and_playlists_entries():
    view = view_entry(Library("L1", "Movies", "movies"), "c1")
    assert (view.connection_id, view.item_id, view.title, view.folder) == ("c1", "L1", "Movies", True)
    assert view.media == "" and view.kind == "CollectionFolder"
    playlists = playlists_entry("c1", 3)
    assert playlists.kind == "Playlists" and playlists.folder is True
    assert playlists.connection_id == "c1" and playlists.properties == {"count": "3"}


def test_listing_round_trips_through_json():
    stream = Stream("video", "h264", 640, 360, 1.7778, 100, 0, "", "hdr10")
    full = entry(info={"plot": "p", "genres": ["a", "b"], "year": 2001}, resume=(12.5, 100.0),
                 art={"poster": "http://x/p"}, streams=(stream,), properties={"TotalEpisodes": "3"})
    listing = Listing("movies", (full, entry("episode")))
    back = listing_from_json(listing_to_json(listing))
    assert back == listing
    assert isinstance(back.entries, tuple) and isinstance(back.entries[0].streams, tuple)
    assert back.entries[0].resume == (12.5, 100.0)
    assert listing_from_json(listing_to_json(Listing("files", ()))) == Listing("files", ())
    titled = Listing("movies", (), "Kdev Movies")
    assert listing_from_json(listing_to_json(titled)) == titled
    # an answer of an older service has no title
    assert listing_from_json('{"content": "movies", "entries": []}') == Listing("movies", ())


def test_playlists_entry_counts_and_filter_helpers():
    from jellybear.domain.browse import chosen_kinds, fitting_items, fitting_playlists
    views = [view_entry(Library("m", "M", "movies"), "c1"), view_entry(Library("s", "S", "music"), "c1")]
    root = playlists_entry("c1", 3, {"audio": 1, "video": 2})
    assert fitting_playlists(root, chosen_kinds(views, {"m"})).properties["count"] == "2"
    assert fitting_playlists(root, chosen_kinds(views, {"s"})).properties["count"] == "1"
    assert fitting_playlists(root, chosen_kinds(views, set())) is None
    assert fitting_playlists(playlists_entry("c1", 3), chosen_kinds(views, {"m"})).properties == {"count": "3"}
    old = [replace_props(views[0], {})]
    assert chosen_kinds(old, {"m"}) is None
    assert fitting_items([entry()], chosen_kinds(views, set())) != []   # no media type: kept


def replace_props(e, props):
    from dataclasses import replace
    return replace(e, properties=props)
