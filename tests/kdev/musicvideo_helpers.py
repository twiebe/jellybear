"""Helpers for the music video end-to-end tests: our music videos, their rows and links in
Kodi's video database, their Jellyfin ids, the Kodi menus on one of them."""
from kdev_helpers import (OURS, choose, close_dialogs, context_menu, focus_in_videos,
                          library_filter, read_db)

LIBRARY = "Music Videos"            # tools/kdev_musicvideos.py LIBRARY
PROPERTIES = ["album", "artist", "file", "playcount", "resume", "title"]
# the tables Kodi links a music video's details through (media_type 'musicvideo')
LINKS = {
    "actor_link": "SELECT actor_id, role, cast_order FROM actor_link",
    "director_link": "SELECT actor_id FROM director_link",
    "genre_link": "SELECT genre_id FROM genre_link",
    "studio_link": "SELECT studio_id FROM studio_link",
    "tag_link": "SELECT tag_id FROM tag_link",
    "uniqueid": "SELECT uniqueid_id, type, value FROM uniqueid",
    "art": "SELECT art_id, type, url FROM art",
}


def our_musicvideos(worker) -> dict:
    """Jellybear's music videos by title, from Kodi's JSON-RPC."""
    answer = worker.rpc("VideoLibrary.GetMusicVideos", {"properties": PROPERTIES})
    return {m["title"]: m for m in answer.get("musicvideos", [])
            if m["file"].startswith(OURS)}


def musicvideo_details(worker, mvid: int, *props: str) -> dict:
    return worker.rpc("VideoLibrary.GetMusicVideoDetails", {
        "musicvideoid": mvid, "properties": list(props)})["musicvideodetails"]


def clip_ids(worker) -> dict:
    """The library's music videos on the server: {name: item id}."""
    answer = worker.jf("GET", "/Items?ParentId=%s&Recursive=true&IncludeItemTypes=MusicVideo"
                       % worker.seed["libraries"][LIBRARY])
    return {i["Name"]: i["Id"] for i in answer["Items"]}


def musicvideo_row(worker, mvid: int) -> dict:
    """The musicvideo row with its file's strFilename and idPath, by column name."""
    columns = [r[1] for r in read_db(worker.video_db, "PRAGMA table_info(musicvideo)")]
    sql = ("SELECT musicvideo.*, files.strFilename, files.idPath FROM musicvideo"
           " JOIN files ON files.idFile = musicvideo.idFile WHERE idMVideo=?")
    rows = read_db(worker.video_db, sql, (mvid,))
    assert rows, "no musicvideo row %d" % mvid
    return dict(zip(columns + ["strFilename", "idPath"], rows[0]))


def musicvideo_links(worker, mvid: int) -> dict:
    """The music video's rows in Kodi's link tables: {table: sorted rows}."""
    return {table: sorted(read_db(worker.video_db,
                                  sql + " WHERE media_type='musicvideo' AND media_id=?",
                                  (mvid,)), key=repr)
            for table, sql in LINKS.items()}


def videoversions(worker, mvids) -> list:
    """videoversion rows of these music videos (Kodi writes none for a music video)."""
    tables = {r[0] for r in read_db(worker.video_db,
                                    "SELECT name FROM sqlite_master WHERE type='table'")}
    if "videoversion" not in tables:
        return []
    return [r for r in read_db(worker.video_db,
                               "SELECT idFile, idMedia, media_type FROM videoversion")
            if r[2] == "musicvideo" and r[1] in set(mvids)]


def mapped(worker, mvid: int) -> list:
    """Jellybear's mapping rows of this Kodi music video."""
    return read_db(worker.addon_data + "/jellybear.db",
                   "SELECT connection_id, item_id, kodi_db FROM item_map"
                   " WHERE kodi_type='musicvideo' AND kodi_id=?", (mvid,))


def focus_musicvideo(worker, kdev, mv: dict) -> None:
    focus_in_videos(worker, kdev, library_filter("musicvideos", mv["title"]),
                    mv["musicvideoid"])


def reset_resume_of_musicvideo(worker, kdev, mv: dict) -> None:
    """Kodi's own "Reset resume position" of the music video's context menu (see
    kdev_helpers.reset_resume_from_menu for why not JSON-RPC)."""
    try:
        focus_musicvideo(worker, kdev, mv)
        entries = context_menu(worker, "Reset resume position")
        choose(worker, kdev, entries, "Reset resume position")
    finally:
        close_dialogs(kdev, worker)


def diff(before: dict, after: dict) -> dict:
    """{key: (before, after)} of the keys whose value changed."""
    return {k: (before.get(k), after.get(k)) for k in sorted(set(before) | set(after))
            if before.get(k) != after.get(k)}
