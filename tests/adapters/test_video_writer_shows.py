from datetime import datetime, timezone

import pytest

from jellybear.domain.errors import ItemError
from jellybear.domain.model import KodiRef, UserData
from kodi_video_helpers import (
    OURS, PLAY, SERIES_ROW, SHOW, add, count, episode, genre_id, insert_foreign_show, marks, one,
    remove, season, series,
)


def chain(store, cid="c1", sid="s1"):
    """Series sid with season 1 (e1, e2) and season 2 (e3)."""
    show = add(store, series(sid, cid))
    s1 = add(store, season(sid + "se1", 1, sid, cid), parent=show)
    s2 = add(store, season(sid + "se2", 2, sid, cid), parent=show)
    e1 = add(store, episode(sid + "e1", 1, 1, sid, sid + "se1", cid), parent=s1)
    e2 = add(store, episode(sid + "e2", 1, 2, sid, sid + "se1", cid), parent=s1)
    e3 = add(store, episode(sid + "e3", 2, 1, sid, sid + "se2", cid), parent=s2)
    return show, s1, s2, e1, e2, e3


def test_show_season_episode_chain(db, store):
    show = add(store, series())
    s1 = add(store, season(), parent=show)
    ep = add(store, episode(number=3), parent=s1)
    c = db.conn
    assert show.kodi_type == "tvshow" and show.file_id is None and show.path_id
    assert one(c, "SELECT c00, c01, c02, c05, c08, c09, c13, c14, c15, c16 FROM tvshow"
                  " WHERE idShow = ?", (show.kodi_id,)) == (
        "Kdev Show", "A show.", None, "2001-09-01", "Kdev Genre", "Kdev Show Original",
        "TV-14", "Kdev Network", "Show", "")
    assert c.execute("SELECT idShow, idPath FROM tvshowlinkpath").fetchall() == [
        (show.kodi_id, show.path_id)]
    top = one(c, "SELECT idPath, strContent, strScraper, noUpdate FROM path WHERE strPath = ?",
              (SHOW + "c1/L2/",))
    assert top[1:] == ("tvshows", "metadata.local", 1)
    # the series row carries the content itself: Kodi's info dialog finds it from a bare
    # item of the show (GetScraperForPath), useFolderNames 1 or it shows no dialog at all
    assert one(c, "SELECT strPath, strContent, strScraper, noUpdate, useFolderNames,"
                  " idParentPath FROM path WHERE idPath = ?", (show.path_id,)) == (
        (SHOW + "c1/s1/",) + SERIES_ROW + (top[0],))
    # rating and uniqueid refs of the show
    refs = one(c, "SELECT c04, c12 FROM tvshow WHERE idShow = ?", (show.kodi_id,))
    assert one(c, "SELECT rating FROM rating WHERE rating_id = ?", (int(refs[0]),)) == (
        pytest.approx(7.5),)
    assert one(c, "SELECT type, value FROM uniqueid WHERE uniqueid_id = ?", (int(refs[1]),)) == (
        "tvdb", "12345")
    assert count(c, "genre_link", "media_id = ? AND media_type = 'tvshow'", (show.kodi_id,)) == 1
    assert count(c, "actor_link", "media_id = ? AND media_type = 'tvshow'", (show.kodi_id,)) == 1
    assert one(c, "SELECT url FROM art WHERE media_id = ? AND media_type = 'tvshow'",
               (show.kodi_id,)) == ("http://s/show.jpg",)

    assert s1 == KodiRef("season", s1.kodi_id, None, show.path_id)
    assert one(c, "SELECT idShow, season, name FROM seasons WHERE idSeason = ?",
               (s1.kodi_id,)) == (show.kodi_id, 1, "Season 1")
    assert one(c, "SELECT url FROM art WHERE media_id = ? AND media_type = 'season'",
               (s1.kodi_id,)) == ("http://s/season.jpg",)

    url = PLAY + "c1/episode/e1"
    file_path = one(c, "SELECT idPath FROM path WHERE strPath = ?", (OURS,))[0]
    assert ep.kodi_type == "episode" and ep.path_id == show.path_id
    row = one(c, "SELECT idShow, idSeason, idFile, c00, c01, c04, c05, c09, c10, c12, c13, c14,"
                 " c18, c19, c03, c20 FROM episode WHERE idEpisode = ?", (ep.kodi_id,))
    assert row[:14] == (show.kodi_id, s1.kodi_id, ep.file_id, "Episode e1", "Things happen.",
                        "Kdev Writer", "2001-09-08", "2700", "Kdev Director", "1", "3",
                        "Episode e1", url, str(show.path_id))
    assert one(c, "SELECT rating FROM rating WHERE rating_id = ?", (int(row[14]),)) == (
        pytest.approx(8.0),)
    assert one(c, "SELECT value FROM uniqueid WHERE uniqueid_id = ?", (int(row[15]),)) == ("e-e1",)
    assert one(c, "SELECT idPath, strFilename, dateAdded FROM files WHERE idFile = ?",
               (ep.file_id,)) == (file_path, url, "2026-10-28 00:55:52")
    # episodes carry people, no genre links (Kodi has none for episodes)
    assert count(c, "genre_link", "media_type = 'episode'") == 0
    for link in ("actor_link", "director_link", "writer_link"):
        assert count(c, link, "media_id = ? AND media_type = 'episode'", (ep.kodi_id,)) == 1
    assert one(c, "SELECT url FROM art WHERE media_id = ? AND media_type = 'episode'",
               (ep.kodi_id,)) == ("http://s/e1.jpg",)
    assert count(c, "streamdetails", "idFile = ?", (ep.file_id,)) == 1
    assert count(c, "videoversion", "idFile = ?", (ep.file_id,)) == 0
    # Kodi's own views see the chain
    assert one(c, "SELECT strTitle, strPath FROM episode_view WHERE idEpisode = ?",
               (ep.kodi_id,)) == ("Kdev Show", OURS)
    assert one(c, "SELECT episodes FROM season_view WHERE idSeason = ?", (s1.kodi_id,)) == (1,)
    assert one(c, "SELECT totalCount, strPath FROM tvshow_view WHERE idShow = ?",
               (show.kodi_id,)) == (1, SHOW + "c1/s1/")
    with store.transaction() as tx:
        assert sorted(tx.own_rows("c1"), key=lambda r: r.kodi_type) == [ep, s1, show]
        assert tx.exists(show) and tx.exists(s1) and tx.exists(ep)


def test_episode_without_season_number_goes_to_specials(db, store):
    show = add(store, series())
    s1 = add(store, season(), parent=show)
    loose = add(store, episode("e9", season_number=None, number=None), parent=s1)
    c = db.conn
    special = one(c, "SELECT idSeason FROM seasons WHERE idShow = ? AND season = 0",
                  (show.kodi_id,))
    assert special is not None
    assert one(c, "SELECT c12, c13, idSeason FROM episode WHERE idEpisode = ?",
               (loose.kodi_id,)) == ("0", "-1", special[0])
    assert one(c, "SELECT season, episodes FROM season_view WHERE idSeason = ?",
               (special[0],)) == (0, 1)
    # the Specials season arriving later takes the same row and names it
    specials = add(store, season("se0", 0, title="Specials"), parent=show)
    assert specials.kodi_id == special[0]
    assert one(c, "SELECT name FROM seasons WHERE idSeason = ?", (special[0],)) == ("Specials",)
    # an episode whose parent is the series itself lands in season 0 too
    other = add(store, episode("e10", season_number=None, season_id=None), parent=show)
    assert one(c, "SELECT idSeason FROM episode WHERE idEpisode = ?", (other.kodi_id,)) == special
    assert count(c, "seasons", "idShow = ?", (show.kodi_id,)) == 2


def test_series_remove_cascades_own_children_only(db, store):
    show, s1, s2, e1, e2, e3 = chain(store)
    other = chain(store, sid="t1")
    f_show, f_season, f_episode = insert_foreign_show(db.conn)
    c = db.conn
    # e3 and s2 are not listed; the foreign episode is listed but not ours
    remove(store, show, children=[s1, e1, e2, f_episode])
    assert count(c, "episode", "idEpisode IN (?, ?)", (e1.kodi_id, e2.kodi_id)) == 0
    assert count(c, "files", "idFile IN (?, ?)", (e1.file_id, e2.file_id)) == 0
    assert count(c, "seasons", "idSeason = ?", (s1.kodi_id,)) == 0
    assert count(c, "episode", "idEpisode = ?", (e3.kodi_id,)) == 1
    assert count(c, "seasons", "idSeason = ?", (s2.kodi_id,)) == 1
    # e3 still hangs on the show: it stays, deleting it would cascade to s2
    assert count(c, "tvshow", "idShow = ?", (show.kodi_id,)) == 1
    assert count(c, "path", "idPath = ?", (show.path_id,)) == 1
    assert count(c, "episode", "idEpisode = ?", (f_episode.kodi_id,)) == 1

    remove(store, show, children=[e3, s2])
    assert count(c, "tvshow", "idShow = ?", (show.kodi_id,)) == 0
    assert count(c, "tvshowlinkpath", "idShow = ?", (show.kodi_id,)) == 0
    assert count(c, "seasons", "idShow = ?", (show.kodi_id,)) == 0
    assert count(c, "path", "idPath = ?", (show.path_id,)) == 0
    for media_type, ref in (("tvshow", show), ("season", s1), ("season", s2), ("episode", e3)):
        assert count(c, "art", "media_type = ? AND media_id = ?", (media_type, ref.kodi_id)) == 0
    # the other series of the same library keeps the top path and the shared rows
    assert count(c, "path", "strPath = ?", (SHOW + "c1/L2/",)) == 1
    assert genre_id(c, "Kdev Genre") is not None
    with store.transaction() as tx:
        assert all(tx.exists(r) for r in other)
    # the foreign show is untouched
    assert count(c, "tvshow", "idShow = ?", (f_show.kodi_id,)) == 1
    assert count(c, "seasons", "idSeason = ?", (f_season.kodi_id,)) == 1

    o_show = other[0]
    remove(store, o_show, children=list(other[1:]))
    assert count(c, "path", "strPath LIKE 'plugin://plugin.video.jellybear/%'") == 0
    assert count(c, "tvshow") == 1 and count(c, "episode") == 1 and count(c, "seasons") == 1
    assert count(c, "genre") == 0 and count(c, "actor") == 0 and count(c, "studio") == 0
    assert marks(c) == 0


def test_update_keeps_ids_and_replaces_details(db, store):
    show = add(store, series())
    s1 = add(store, season(), parent=show)
    ep = add(store, episode(), parent=s1)
    show2 = add(store, series(title="Kdev Show 2", genres=("Kdev Other",), rating=None), show)
    s1b = add(store, season(title="First"), s1, parent=show2)
    ep2 = add(store, episode(title="Renamed", number=5, people=()), ep, parent=s1b)
    c = db.conn
    assert (show2, s1b, ep2) == (show, s1, ep)
    assert count(c, "tvshow") == 1 and count(c, "seasons") == 1 and count(c, "episode") == 1
    assert count(c, "files") == 1 and count(c, "tvshowlinkpath") == 1
    assert one(c, "SELECT c00, c04 FROM tvshow WHERE idShow = ?", (show.kodi_id,)) == (
        "Kdev Show 2", None)
    assert genre_id(c, "Kdev Genre") is None and genre_id(c, "Kdev Other") is not None
    assert one(c, "SELECT name FROM seasons WHERE idSeason = ?", (s1.kodi_id,)) == ("First",)
    assert one(c, "SELECT c00, c13 FROM episode WHERE idEpisode = ?", (ep.kodi_id,)) == (
        "Renamed", "5")
    assert count(c, "actor_link", "media_type = 'episode'") == 0
    assert count(c, "uniqueid", "media_type = 'episode'") == 1
    assert count(c, "art", "media_type = 'season'") == 1


def test_series_moving_library_gets_new_top_path(db, store):
    show = add(store, series())
    moved = add(store, series(library_id="L3"), show)
    c = db.conn
    assert moved == show
    new_top = one(c, "SELECT idPath FROM path WHERE strPath = ?", (SHOW + "c1/L3/",))[0]
    assert one(c, "SELECT idParentPath FROM path WHERE idPath = ?", (show.path_id,)) == (new_top,)
    assert count(c, "path", "strPath = ?", (SHOW + "c1/L2/",)) == 0


def test_stale_refs_never_touch_a_foreign_show(db, store):
    f_show, f_season, f_episode = insert_foreign_show(db.conn)
    c = db.conn
    before = [one(c, "SELECT * FROM %s WHERE %s = ?" % t, (r.kodi_id,)) for t, r in (
        (("tvshow", "idShow"), f_show), (("seasons", "idSeason"), f_season),
        (("episode", "idEpisode"), f_episode))]
    show = add(store, series(), f_show)
    s1 = add(store, season(), f_season, parent=show)
    ep = add(store, episode(user_data=UserData(True, 3, 0.0, None, False)), f_episode, parent=s1)
    assert show.kodi_id != f_show.kodi_id and s1.kodi_id != f_season.kodi_id
    assert ep.kodi_id != f_episode.kodi_id
    with store.transaction() as tx:
        for ref in (f_show, f_season, f_episode):
            assert not tx.exists(ref)
        tx.remove(f_show, children=[f_season, f_episode])
    after = [one(c, "SELECT * FROM %s WHERE %s = ?" % t, (r.kodi_id,)) for t, r in (
        (("tvshow", "idShow"), f_show), (("seasons", "idSeason"), f_season),
        (("episode", "idEpisode"), f_episode))]
    assert after == before
    assert one(c, "SELECT playCount FROM files WHERE idFile = ?", (f_episode.file_id,)) == (None,)
    # a ref with our show's id but another path is not ours either
    with store.transaction() as tx:
        assert not tx.exists(KodiRef("tvshow", show.kodi_id, None, f_show.path_id))


def test_children_need_our_series(db, store):
    f_show, f_season, _ = insert_foreign_show(db.conn)
    show = add(store, series())
    with store.transaction() as tx:
        with pytest.raises(ItemError):
            tx.upsert(season(), None, f_show)
        with pytest.raises(ItemError):
            tx.upsert(season(), None, None)
        with pytest.raises(ItemError):
            tx.upsert(episode(), None, f_season)
        with pytest.raises(ItemError):  # parent of another series
            tx.upsert(episode(series_id="s2"), None, show)
    assert count(db.conn, "seasons", "idShow = ?", (show.kodi_id,)) == 0
    assert count(db.conn, "episode", "idShow = ?", (show.kodi_id,)) == 0


def test_episode_user_data(db, store):
    show = add(store, series())
    ep = add(store, episode(user_data=UserData(True, 0, 60.0, None, False)), parent=show)
    c = db.conn
    assert one(c, "SELECT playCount FROM files WHERE idFile = ?", (ep.file_id,)) == (1,)
    played = datetime(2026, 11, 1, 20, 15, 30, tzinfo=timezone.utc)
    add(store, episode(user_data=UserData(True, 2, 120.0, played, False)), ep, parent=show)
    assert one(c, "SELECT playCount, lastPlayed FROM files WHERE idFile = ?", (ep.file_id,)) == (
        2, "2026-11-01 20:15:30")
    assert c.execute("SELECT timeInSeconds, totalTimeInSeconds FROM bookmark WHERE idFile = ?",
                     (ep.file_id,)).fetchall() == [(120.0, 2700.0)]


def test_series_remove_reports_seasons_kodi_drops_with_it(db, store):
    show = add(store, series())
    s1 = add(store, season(), parent=show)
    s2 = add(store, season("se2", 2), parent=show)
    ep = add(store, episode(), parent=s1)
    with store.transaction() as tx:
        dropped = tx.remove(show, children=[ep, s1])
        assert tx.remove(ep) == [] and tx.remove(s1) == []
    assert dropped == [s2]
    assert count(db.conn, "seasons", "idSeason = ?", (s2.kodi_id,)) == 0
    # a show kept for an unlisted episode drops nothing
    show = add(store, series())
    s1 = add(store, season(), parent=show)
    add(store, episode(), parent=s1)
    with store.transaction() as tx:
        assert tx.remove(show) == []


def test_season_ref_must_carry_our_series_path(db, store):
    show = add(store, series())
    other = add(store, series("s2"))
    s1 = add(store, season(), parent=show)
    with store.transaction() as tx:
        assert tx.exists(s1)
        assert not tx.exists(KodiRef("season", s1.kodi_id, None, None))
        assert not tx.exists(KodiRef("season", s1.kodi_id, None, other.path_id))
        tx.remove(KodiRef("season", s1.kodi_id, None, other.path_id))
        assert tx.own_rows("c1").count(s1) == 1
    assert count(db.conn, "seasons", "idSeason = ?", (s1.kodi_id,)) == 1


def test_same_chain_twice_without_refs_reuses_our_rows(db, store):
    first = chain(store)
    again = chain(store)
    assert again == first
    c = db.conn
    assert count(c, "tvshow") == 1
    assert count(c, "seasons", "idShow = ? AND season > 0", (first[0].kodi_id,)) == 2
    assert count(c, "episode") == 3
    assert count(c, "files") == 3
    assert count(c, "tvshowlinkpath") == 1


def test_own_rows_and_connection_ids_see_show_paths_and_the_old_form(db, store):
    """Series rows live under show/<cid>/; 0.3.0's <cid>/<series>/ stays ours until the
    repair moves it. A lookalike in other case is never ours."""
    new, old, foreign = ("0123456789abcdef0123456789abcdef",
                         "abcdef0123456789abcdef0123456789",
                         "fedcba9876543210fedcba9876543210")
    show = add(store, series(cid=new))
    s1 = add(store, season(cid=new), parent=show)
    oshow = add(store, series(cid=old))
    os1 = add(store, season(cid=old), parent=oshow)
    db.conn.execute("UPDATE path SET strPath = ? WHERE idPath = ?",
                    (OURS + old + "/s1/", oshow.path_id))
    db.conn.commit()
    insert_foreign_show(db.conn, path="plugin://plugin.video.JELLYBEAR/show/%s/s1/" % foreign)
    insert_foreign_show(db.conn, path="Plugin://plugin.video.jellybear/show/%s/s1/" % foreign)
    with store.reading() as reader:
        assert reader.own_connection_ids() == sorted([new, old])
        assert set(reader.own_rows(new)) == {show, s1}
        assert set(reader.own_rows(old)) == {oshow, os1}
        # listed by LIKE, which ignores case, but never ours to change
        assert not any(reader.exists(r) for r in reader.own_rows(foreign))
        assert reader.exists(show) and reader.exists(s1)
        assert reader.exists(oshow) and reader.exists(os1)
