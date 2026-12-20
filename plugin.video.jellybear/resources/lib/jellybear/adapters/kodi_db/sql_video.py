"""SQL for Kodi's MyVideos DB, ported from jellyfin-kodi objects/kodi/queries.py.

Rewritten without explicit IDs: every INSERT leaves the primary key to SQLite and the
caller reads ``cursor.lastrowid``. Only strings live here; video_writer.py holds the logic.
Tables and columns written here must be listed in schema.REQUIRED_VIDEO or OPTIONAL_VIDEO
(tests/adapters/test_schema.py checks it).
"""
from __future__ import annotations

from ...domain.addon import PLAY_URL as PLAY_PREFIX
from ...domain.addon import PLUGIN_URL as OUR_PREFIX
from ...domain.addon import SHOW_URL as SHOW_PREFIX

# path

get_our_path = """
SELECT      idPath, strContent, strScraper, noUpdate
FROM        path
WHERE       strPath = ?
AND         strPath LIKE '""" + OUR_PREFIX + """%'
ORDER BY    idPath
LIMIT       1
"""
add_path = """
INSERT INTO     path(strPath)
VALUES          (?)
"""
update_path = """
UPDATE      path
SET         strPath = ?, strContent = ?, strScraper = ?, noUpdate = ?
WHERE       idPath = ?
"""
# the path Kodi splits off our play URLs (CVideoDatabase::SplitPath: a plugin URL without
# options keeps only plugin://<id>/); movie and episode files must sit on it, or Kodi adds
# files rows of its own on playback and on SetMovieDetails
FILE_PATH = OUR_PREFIX
update_path_file_obj = (None, None, 1)
# kodi type -> (strContent, useFolderNames) of its play folder PLAY_PREFIX + cid/kind/: Kodi's
# info dialog finds the scraper by walking the file's directory string upward
# (CVideoDatabase::GetScraperForPath), and episodes need useFolderNames or it returns
# without a dialog (GUIWindowVideoBase::ShowInfo). The files rows stay on FILE_PATH.
PLAY_KINDS = {"movie": ("movies", 0), "episode": ("tvshows", 1), "musicvideo": ("musicvideos", 0)}
PLAY_SCRAPER = "metadata.local"
get_play_folder = """
SELECT      idPath, strContent, strScraper, noUpdate, useFolderNames
FROM        path
WHERE       strPath = ?
AND         strPath LIKE '""" + PLAY_PREFIX + """%'
ORDER BY    idPath
LIMIT       1
"""
# a play folder's or series row's (strContent, strScraper, noUpdate, useFolderNames)
update_folder = """
UPDATE      path
SET         strContent = ?, strScraper = ?, noUpdate = ?, useFolderNames = ?
WHERE       idPath = ?
"""
# a file left in a play folder: ``?`` FILE_PATH, then the folder and its upper bound (the
# folder with its last "/" as "0"), a binary range Kodi's ix_files index reads
get_play_folder_used = """
SELECT      1
FROM        files
WHERE       idPath IN (SELECT idPath FROM path WHERE strPath = ?)
AND         strFilename >= ?
AND         strFilename < ?
LIMIT       1
"""
# 0.3.1 moves the files 0.3.0 wrote, PLAY_PREFIX + cid/id, into their kind folder in place.
# Per kind, the files of that kind's table under ``?`` the LIKE pattern of PLAY_PREFIX + cid/
# whose name starts with exactly that prefix (``?`` its length, ``?`` the prefix: LIKE
# ignores ASCII case) and holds no further "/" after it (``?`` the length again)
_OLD_PLAY_FILES = """
SELECT      files.idFile, files.idPath, files.strFilename
FROM        files
JOIN        {0} ON {0}.idFile = files.idFile
WHERE       files.strFilename LIKE ? ESCAPE '\\'
AND         substr(files.strFilename, 1, ?) = ?
AND         length(files.strFilename) > ?
AND         instr(substr(files.strFilename, ? + 1), '/') = 0
ORDER BY    files.idFile
"""
get_old_play_files = {kind: _OLD_PLAY_FILES.format(kind) for kind in PLAY_KINDS}
get_file_taken = """
SELECT      1
FROM        files
WHERE       idPath = ?
AND         strFilename = ?
LIMIT       1
"""
# an episode's base path (c18, VIDEODB_ID_EPISODE_BASEPATH) moves with its file: ``?`` the
# new URL, the file, and the old URL it must still hold exactly
update_episode_base_path = """
UPDATE      episode
SET         c18 = ?
WHERE       idFile = ?
AND         c18 = ?
"""
update_file_name = """
UPDATE      files
SET         strFilename = ?
WHERE       idFile = ?
"""
# a file of that kind's table in a play folder, as get_play_folder_used reads it
_KIND_FILE_IN_FOLDER = """
SELECT      1
FROM        files
JOIN        {0} ON {0}.idFile = files.idFile
WHERE       files.idPath IN (SELECT idPath FROM path WHERE strPath = ?)
AND         files.strFilename >= ?
AND         files.strFilename < ?
LIMIT       1
"""
get_kind_file_in_folder = {kind: _KIND_FILE_IN_FOLDER.format(kind) for kind in PLAY_KINDS}
update_path_toptvshow_obj = ("tvshows", "metadata.local", 1)
# a series row, SHOW_PREFIX + cid/series/: (strContent, strScraper, noUpdate, useFolderNames).
# Kodi's info dialog on a bare show item finds the scraper on the series path itself
# (GetScraperForPath; the next row it reads is the plugin root), and with useFolderNames 0
# takes it for a root tvshow folder and opens nothing (GUIWindowVideoBase::OnItemInfo).
# Kodi's clean keeps the row only because check_exists vouches for it (medialibraryscanpath).
update_path_series_obj = ("tvshows", "metadata.local", 1, 1)
get_show_path = """
SELECT      idPath, strContent, strScraper, noUpdate, useFolderNames
FROM        path
WHERE       strPath = ?
AND         strPath LIKE '""" + SHOW_PREFIX + """%'
ORDER BY    idPath
LIMIT       1
"""
# 0.3.1 moves 0.3.0's series rows and library tops, OUR_PREFIX + cid/id/, under SHOW_PREFIX
# in place: ``?`` the new name, the row, the old name it must still hold exactly
update_path_name = """
UPDATE      path
SET         strPath = ?
WHERE       idPath = ?
AND         strPath = ?
"""
get_path_taken = """
SELECT      1
FROM        path
WHERE       strPath = ?
LIMIT       1
"""
update_path_parent_id = """
UPDATE      path
SET         idParentPath = ?
WHERE       idPath = ?
"""
get_path_parent = """
SELECT      idParentPath
FROM        path
WHERE       idPath = ?
"""
get_path_in_use = """
SELECT      1
FROM        path
WHERE       idPath = ?
AND         (strPath NOT LIKE '""" + OUR_PREFIX + """%'
             OR EXISTS (SELECT 1 FROM files WHERE files.idPath = path.idPath)
             OR EXISTS (SELECT 1 FROM path AS child WHERE child.idParentPath = path.idPath)
             OR EXISTS (SELECT 1 FROM tvshowlinkpath WHERE tvshowlinkpath.idPath = path.idPath))
"""
delete_path = """
DELETE FROM     path
WHERE           idPath = ?
AND             strPath LIKE '""" + OUR_PREFIX + """%'
"""

# files

add_file = """
INSERT INTO     files(idPath, strFilename)
VALUES          (?, ?)
"""
update_file = """
UPDATE      files
SET         idPath = ?, strFilename = ?, dateAdded = ?
WHERE       idFile = ?
"""
update_playcount = """
UPDATE      files
SET         playCount = ?, lastPlayed = ?
WHERE       idFile = ?
"""
delete_file = """
DELETE FROM     files
WHERE           idFile = ?
"""

# movie

# c23 is the parent path (VIDEODB_ID_PARENTPATHID), as text like Kodi writes it: Kodi's
# clean deletes a plugin movie without one at once (CVideoDatabase::CleanMediaType)
add_movie = """
INSERT INTO     movie(idFile, c00, c01, c02, c03, c04, c05, c06, c07,
                c09, c10, c11, c12, c14, c15, c16, c18, c19, c21, premiered, c23)
VALUES          (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
# Kodi 22 adds movie.originalLanguage
add_movie_lang = """
INSERT INTO     movie(idFile, c00, c01, c02, c03, c04, c05, c06, c07,
                c09, c10, c11, c12, c14, c15, c16, c18, c19, c21, premiered, c23,
                originalLanguage)
VALUES          (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
update_movie = """
UPDATE      movie
SET         c00 = ?, c01 = ?, c02 = ?, c03 = ?, c04 = ?, c05 = ?, c06 = ?,
            c07 = ?, c09 = ?, c10 = ?, c11 = ?, c12 = ?, c14 = ?, c15 = ?,
            c16 = ?, c18 = ?, c19 = ?, c21 = ?, premiered = ?, c23 = ?
WHERE       idMovie = ?
"""
update_movie_lang = """
UPDATE      movie
SET         c00 = ?, c01 = ?, c02 = ?, c03 = ?, c04 = ?, c05 = ?, c06 = ?,
            c07 = ?, c09 = ?, c10 = ?, c11 = ?, c12 = ?, c14 = ?, c15 = ?,
            c16 = ?, c18 = ?, c19 = ?, c21 = ?, premiered = ?, c23 = ?, originalLanguage = ?
WHERE       idMovie = ?
"""
# our movies of one connection written before v0.2.1 get their file's path as parent
update_own_movie_parents = """
UPDATE      movie
SET         c23 = (SELECT CAST(files.idPath AS TEXT) FROM files
                   WHERE files.idFile = movie.idFile)
WHERE       c23 IS NULL
AND         idFile IN (SELECT idFile FROM files WHERE strFilename LIKE ? ESCAPE '\\')
"""
# rating and uniqueid rows get their IDs after the movie row exists
update_movie_refs = """
UPDATE      movie
SET         c05 = ?, c09 = ?
WHERE       idMovie = ?
"""
get_movie_file = """
SELECT      movie.idFile, files.strFilename, files.idPath
FROM        movie
JOIN        files ON files.idFile = movie.idFile
WHERE       movie.idMovie = ?
"""
delete_movie = """
DELETE FROM     movie
WHERE           idMovie = ?
"""

# musicvideo (VIDEODB_ID_MUSICVIDEO_*): c14 is the parent path id as for movie.c23, Kodi's
# clean reads it; c13 (base path) stays unwritten as a movie's c22
add_musicvideo = """
INSERT INTO     musicvideo(idFile, c00, c04, c05, c06, c08, c09, c10, c11, c12, premiered, c14)
VALUES          (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
update_musicvideo = """
UPDATE      musicvideo
SET         c00 = ?, c04 = ?, c05 = ?, c06 = ?, c08 = ?, c09 = ?, c10 = ?, c11 = ?, c12 = ?,
            premiered = ?, c14 = ?
WHERE       idMVideo = ?
"""
# the uniqueid row gets its ID after the music video row exists; Kodi keeps no rating for it
update_musicvideo_refs = """
UPDATE      musicvideo
SET         c15 = ?
WHERE       idMVideo = ?
"""
get_musicvideo_file = """
SELECT      musicvideo.idFile, files.strFilename, files.idPath
FROM        musicvideo
JOIN        files ON files.idFile = musicvideo.idFile
WHERE       musicvideo.idMVideo = ?
"""
delete_musicvideo = """
DELETE FROM     musicvideo
WHERE           idMVideo = ?
"""

# tvshow

add_tvshow = """
INSERT INTO     tvshow(c00, c01, c02, c05, c08, c09, c10, c13, c14, c15, c16)
VALUES          (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
update_tvshow = """
UPDATE      tvshow
SET         c00 = ?, c01 = ?, c02 = ?, c05 = ?, c08 = ?, c09 = ?, c10 = ?, c13 = ?,
            c14 = ?, c15 = ?, c16 = ?
WHERE       idShow = ?
"""
update_tvshow_refs = """
UPDATE      tvshow
SET         c04 = ?, c12 = ?
WHERE       idShow = ?
"""
delete_tvshow = """
DELETE FROM     tvshow
WHERE           idShow = ?
"""
add_tvshow_link = """
INSERT INTO     tvshowlinkpath(idShow, idPath)
VALUES          (?, ?)
"""
delete_tvshow_link = """
DELETE FROM     tvshowlinkpath
WHERE           idShow = ?
AND             idPath = ?
"""
# the show's link to one path, with that path's name
get_tvshow_link = """
SELECT      path.strPath
FROM        tvshowlinkpath
JOIN        tvshow ON tvshow.idShow = tvshowlinkpath.idShow
JOIN        path ON path.idPath = tvshowlinkpath.idPath
WHERE       tvshowlinkpath.idShow = ?
AND         tvshowlinkpath.idPath = ?
"""
# the show's link to our series path
get_tvshow_path = """
SELECT      tvshowlinkpath.idPath
FROM        tvshowlinkpath
JOIN        tvshow ON tvshow.idShow = tvshowlinkpath.idShow
JOIN        path ON path.idPath = tvshowlinkpath.idPath
WHERE       tvshowlinkpath.idShow = ?
AND         path.strPath = ?
AND         path.strPath LIKE '""" + OUR_PREFIX + """%'
"""
get_tvshow_seasons = """
SELECT      idSeason
FROM        seasons
WHERE       idShow = ?
ORDER BY    idSeason
"""
get_tvshow_has_episodes = """
SELECT      1
FROM        episode
WHERE       idShow = ?
LIMIT       1
"""

# seasons

get_season = """
SELECT      idSeason
FROM        seasons
WHERE       idShow = ?
AND         season = ?
ORDER BY    idSeason
LIMIT       1
"""
get_season_row = """
SELECT      idShow, season
FROM        seasons
WHERE       idSeason = ?
"""
add_season = """
INSERT INTO     seasons(idShow, season, name)
VALUES          (?, ?, ?)
"""
update_season = """
UPDATE      seasons
SET         season = ?, name = ?
WHERE       idSeason = ?
"""
get_season_has_episodes = """
SELECT      1
FROM        episode
WHERE       idSeason = ?
LIMIT       1
"""
delete_season = """
DELETE FROM     seasons
WHERE           idSeason = ?
"""

# episode

add_episode = """
INSERT INTO     episode(idFile, c00, c01, c04, c05, c09, c10, c12, c13, c14,
                idShow, c15, c16, idSeason, c18, c19)
VALUES          (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
update_episode = """
UPDATE      episode
SET         c00 = ?, c01 = ?, c04 = ?, c05 = ?, c09 = ?, c10 = ?, c12 = ?, c13 = ?,
            c14 = ?, idShow = ?, c15 = ?, c16 = ?, idSeason = ?, c18 = ?, c19 = ?
WHERE       idEpisode = ?
"""
update_episode_refs = """
UPDATE      episode
SET         c03 = ?, c20 = ?
WHERE       idEpisode = ?
"""
get_episode_file = """
SELECT      episode.idFile, files.strFilename, files.idPath
FROM        episode
JOIN        files ON files.idFile = episode.idFile
WHERE       episode.idEpisode = ?
"""
delete_episode = """
DELETE FROM     episode
WHERE           idEpisode = ?
"""

# set membership of our movies

update_movie_set = """
UPDATE      movie
SET         idSet = ?
WHERE       idMovie = ?
"""
get_movie_set = """
SELECT      idSet
FROM        movie
WHERE       idMovie = ?
"""
get_own_set_movies = """
SELECT      movie.idMovie, movie.idFile, files.idPath, files.strFilename
FROM        movie
JOIN        files ON files.idFile = movie.idFile
WHERE       movie.idSet = ?
AND         files.strFilename LIKE ? ESCAPE '\\'
ORDER BY    movie.idMovie
"""
update_set_overview = """
UPDATE      sets
SET         strOverview = ?
WHERE       idSet = ?
"""

# rows that belong to one media item

add_unique_id = """
INSERT INTO     uniqueid(media_id, media_type, value, type)
VALUES          (?, ?, ?, ?)
"""
delete_unique_ids = """
DELETE FROM     uniqueid
WHERE           media_id = ?
AND             media_type = ?
"""
add_ratings = """
INSERT INTO     rating(media_id, media_type, rating_type, rating, votes)
VALUES          (?, ?, ?, ?, ?)
"""
delete_ratings = """
DELETE FROM     rating
WHERE           media_id = ?
AND             media_type = ?
"""
add_art = """
INSERT INTO     art(media_id, media_type, type, url)
VALUES          (?, ?, ?, ?)
"""
# the art the precacher keeps in Kodi's texture cache (app/art_precache.py): of one server,
# kinds and types as PRECACHED_KINDS / PRECACHED_ART, newest rows first
get_precached_art = """
SELECT      url
FROM        art
WHERE       media_type IN ('movie', 'set', 'tvshow', 'season', 'episode', 'musicvideo')
AND         type IN ('poster', 'fanart', 'thumb', 'landscape', 'clearlogo', 'banner')
AND         url LIKE ? ESCAPE '\\'
ORDER BY    art_id DESC
"""
get_art_urls = """
SELECT      art_id, type, url
FROM        art
WHERE       media_id = ?
AND         media_type = ?
AND         url LIKE '%/Images/%'
"""
# art rows of the next actors of ours after ``?`` (a page of ``?`` actors); the name check is
# SharedRows.is_ours in SQL, so a foreign actor is never selected
get_actor_art_urls = """
SELECT      art.art_id, art.media_id, art.url
FROM        art
WHERE       art.media_type = 'actor'
AND         art.type = 'thumb'
AND         art.url LIKE '%/Images/%'
AND         art.media_id IN (
    SELECT      DISTINCT art.media_id
    FROM        art
    JOIN        jb.shared_row s ON s.kodi_db = 'video' AND s.kodi_table = 'actor'
                AND s.row_id = art.media_id
    JOIN        actor a ON a.actor_id = art.media_id AND a.name = s.name COLLATE BINARY
    WHERE       art.media_type = 'actor'
    AND         art.type = 'thumb'
    AND         art.url LIKE '%/Images/%'
    AND         art.media_id > ?
    ORDER BY    art.media_id
    LIMIT       ?)
ORDER BY    art.media_id, art.art_id
"""
update_art_url = """
UPDATE      art
SET         url = ?
WHERE       art_id = ?
"""
delete_art = """
DELETE FROM     art
WHERE           media_id = ?
AND             media_type = ?
"""
delete_art_type = """
DELETE FROM     art
WHERE           media_id = ?
AND             media_type = ?
AND             type = ?
"""
add_stream_video = """
INSERT INTO     streamdetails(idFile, iStreamType, strVideoCodec, fVideoAspect, iVideoWidth,
                iVideoHeight, iVideoDuration, strStereoMode, strHdrType)
VALUES          (?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
# Kodi 22 adds streamdetails.strHdrDetail
add_stream_video_hdr_detail = """
INSERT INTO     streamdetails(idFile, iStreamType, strVideoCodec, fVideoAspect, iVideoWidth,
                iVideoHeight, iVideoDuration, strStereoMode, strHdrType, strHdrDetail)
VALUES          (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
add_stream_audio = """
INSERT INTO     streamdetails(idFile, iStreamType, strAudioCodec, iAudioChannels, strAudioLanguage)
VALUES          (?, ?, ?, ?, ?)
"""
add_stream_sub = """
INSERT INTO     streamdetails(idFile, iStreamType, strSubtitleLanguage)
VALUES          (?, ?, ?)
"""
delete_streams = """
DELETE FROM     streamdetails
WHERE           idFile = ?
"""
add_bookmark = """
INSERT INTO     bookmark(idFile, timeInSeconds, totalTimeInSeconds, player, type)
VALUES          (?, ?, ?, ?, ?)
"""
# only the resume point (type 1); other bookmarks of the file stay
delete_bookmark = """
DELETE FROM     bookmark
WHERE           idFile = ?
AND             type = 1
"""
add_video_version = """
INSERT INTO     videoversion(idFile, idMedia, media_type, itemType, idType)
VALUES          (?, ?, ?, ?, ?)
"""
video_version_type_standard = 40400
delete_video_version = """
DELETE FROM     videoversion
WHERE           idFile = ?
"""

# links from one media item to shared rows

add_genre_link = """
INSERT INTO     genre_link(genre_id, media_id, media_type)
VALUES          (?, ?, ?)
"""
add_studio_link = """
INSERT INTO     studio_link(studio_id, media_id, media_type)
VALUES          (?, ?, ?)
"""
add_country_link = """
INSERT INTO     country_link(country_id, media_id, media_type)
VALUES          (?, ?, ?)
"""
add_actor_link = """
INSERT INTO     actor_link(actor_id, media_id, media_type, role, cast_order)
VALUES          (?, ?, ?, ?, ?)
"""
# {LinkType} is director_link or writer_link
add_link = """
INSERT INTO     {LinkType}(actor_id, media_id, media_type)
VALUES          (?, ?, ?)
"""
# (link table, shared table, id column) for the links Jellybear writes for a media item.
# tag_link is not here: tags on our items come from the user and stay.
media_links = (
    ("genre_link", "genre", "genre_id"),
    ("studio_link", "studio", "studio_id"),
    ("country_link", "country", "country_id"),
    ("actor_link", "actor", "actor_id"),
    ("director_link", "actor", "actor_id"),
    ("writer_link", "actor", "actor_id"),
)
# {LinkTable} and {IdColumn} come from media_links
get_links = """
SELECT DISTINCT {IdColumn}
FROM            {LinkTable}
WHERE           media_id = ?
AND             media_type = ?
"""
delete_links = """
DELETE FROM     {LinkTable}
WHERE           media_id = ?
AND             media_type = ?
"""

# shared lookup rows (shared_rows.py); all_* is read once per transaction and matched
# by name in Python, as COLLATE NOCASE would (Kodi's unique name index is binary)

all_genre = """
SELECT      genre_id, name
FROM        genre
ORDER BY    genre_id
"""
add_genre = """
INSERT INTO     genre(name)
VALUES          (?)
"""
delete_genre = """
DELETE FROM     genre
WHERE           genre_id = ?
"""
get_genre_name = """
SELECT      name
FROM        genre
WHERE       genre_id = ?
"""
all_studio = """
SELECT      studio_id, name
FROM        studio
ORDER BY    studio_id
"""
add_studio = """
INSERT INTO     studio(name)
VALUES          (?)
"""
delete_studio = """
DELETE FROM     studio
WHERE           studio_id = ?
"""
get_studio_name = """
SELECT      name
FROM        studio
WHERE       studio_id = ?
"""
all_country = """
SELECT      country_id, name
FROM        country
ORDER BY    country_id
"""
add_country = """
INSERT INTO     country(name)
VALUES          (?)
"""
delete_country = """
DELETE FROM     country
WHERE           country_id = ?
"""
get_country_name = """
SELECT      name
FROM        country
WHERE       country_id = ?
"""
all_person = """
SELECT      actor_id, name
FROM        actor
ORDER BY    actor_id
"""
# Kodi's unique index on the name finds an exact match without a scan
get_person_by_name = """
SELECT      actor_id
FROM        actor
WHERE       name = ?
"""
add_person = """
INSERT INTO     actor(name)
VALUES          (?)
"""
delete_person = """
DELETE FROM     actor
WHERE           actor_id = ?
"""
get_person_name = """
SELECT      name
FROM        actor
WHERE       actor_id = ?
"""
all_tag = """
SELECT      tag_id, name
FROM        tag
ORDER BY    tag_id
"""
add_tag = """
INSERT INTO     tag(name)
VALUES          (?)
"""
delete_tag = """
DELETE FROM     tag
WHERE           tag_id = ?
"""
get_tag_name = """
SELECT      name
FROM        tag
WHERE       tag_id = ?
"""
all_set = """
SELECT      idSet, strSet
FROM        sets
ORDER BY    idSet
"""
add_set = """
INSERT INTO     sets(strSet)
VALUES          (?)
"""
delete_set = """
DELETE FROM     sets
WHERE           idSet = ?
"""
get_set_name = """
SELECT      strSet
FROM        sets
WHERE       idSet = ?
"""
# {LinkTable} and {IdColumn}: is a shared row still referenced by anyone
get_shared_in_use = """
SELECT      1
FROM        {LinkTable}
WHERE       {IdColumn} = ?
LIMIT       1
"""

# Jellybear's marks in the attached jellybear.db (schema jb); this writer's are kodi_db 'video'

# a new row at a reused ID replaces a stale mark's name
mark_shared = """
INSERT INTO     jb.shared_row(kodi_db, kodi_table, row_id, name)
VALUES          ('video', ?, ?, ?)
ON CONFLICT(kodi_db, kodi_table, row_id) DO UPDATE SET name = excluded.name
"""
get_shared_mark = """
SELECT      name
FROM        jb.shared_row
WHERE       kodi_db = 'video'
AND         kodi_table = ?
AND         row_id = ?
"""
unmark_shared = """
DELETE FROM     jb.shared_row
WHERE           kodi_db = 'video'
AND             kodi_table = ?
AND             row_id = ?
"""

# own rows of one connection; the LIKE patterns use ESCAPE '\'

get_movie_by_url = """
SELECT      movie.idMovie, movie.idFile, files.idPath
FROM        movie
JOIN        files ON files.idFile = movie.idFile
WHERE       files.strFilename = ?
AND         files.strFilename LIKE '""" + PLAY_PREFIX + """%'
ORDER BY    movie.idMovie
LIMIT       1
"""
get_episode_by_url = """
SELECT      episode.idEpisode, episode.idFile, files.idPath
FROM        episode
JOIN        files ON files.idFile = episode.idFile
WHERE       files.strFilename = ?
AND         files.strFilename LIKE '""" + PLAY_PREFIX + """%'
ORDER BY    episode.idEpisode
LIMIT       1
"""
get_tvshow_by_path = """
SELECT      tvshowlinkpath.idShow, tvshowlinkpath.idPath
FROM        tvshowlinkpath
JOIN        tvshow ON tvshow.idShow = tvshowlinkpath.idShow
JOIN        path ON path.idPath = tvshowlinkpath.idPath
WHERE       path.strPath = ?
AND         path.strPath LIKE '""" + OUR_PREFIX + """%'
ORDER BY    tvshowlinkpath.idShow
LIMIT       1
"""
get_own_movies = """
SELECT      movie.idMovie, movie.idFile, files.idPath
FROM        movie
JOIN        files ON files.idFile = movie.idFile
WHERE       files.strFilename LIKE ? ESCAPE '\\'
ORDER BY    movie.idMovie
"""
get_musicvideo_by_url = """
SELECT      musicvideo.idMVideo, musicvideo.idFile, files.idPath
FROM        musicvideo
JOIN        files ON files.idFile = musicvideo.idFile
WHERE       files.strFilename = ?
AND         files.strFilename LIKE '""" + PLAY_PREFIX + """%'
ORDER BY    musicvideo.idMVideo
LIMIT       1
"""
get_own_musicvideos = """
SELECT      musicvideo.idMVideo, musicvideo.idFile, files.idPath
FROM        musicvideo
JOIN        files ON files.idFile = musicvideo.idFile
WHERE       files.strFilename LIKE ? ESCAPE '\\'
ORDER BY    musicvideo.idMVideo
"""
# series rows of one connection: ``?`` SHOW_PREFIX + cid/, ``?`` 0.3.0's OUR_PREFIX + cid/
get_own_tvshows = """
SELECT      tvshowlinkpath.idShow, tvshowlinkpath.idPath
FROM        tvshowlinkpath
JOIN        path ON path.idPath = tvshowlinkpath.idPath
WHERE       (path.strPath LIKE ? ESCAPE '\\' OR path.strPath LIKE ? ESCAPE '\\')
ORDER BY    tvshowlinkpath.idShow
"""
get_own_seasons = """
SELECT      seasons.idSeason, tvshowlinkpath.idPath
FROM        seasons
JOIN        tvshowlinkpath ON tvshowlinkpath.idShow = seasons.idShow
JOIN        path ON path.idPath = tvshowlinkpath.idPath
WHERE       (path.strPath LIKE ? ESCAPE '\\' OR path.strPath LIKE ? ESCAPE '\\')
ORDER BY    seasons.idSeason
"""
get_own_episodes = """
SELECT      episode.idEpisode, episode.idFile, CAST(episode.c19 AS INTEGER)
FROM        episode
JOIN        files ON files.idFile = episode.idFile
WHERE       files.strFilename LIKE ? ESCAPE '\\'
ORDER BY    episode.idEpisode
"""
# connection ids under our prefix, of any connection; parsed and checked in video_writer
get_own_file_cids = """
SELECT DISTINCT substr(files.strFilename, 1, ?)
FROM        files
WHERE       files.strFilename LIKE '""" + PLAY_PREFIX + """%'
AND         (files.idFile IN (SELECT idFile FROM movie)
             OR files.idFile IN (SELECT idFile FROM episode)
             OR files.idFile IN (SELECT idFile FROM musicvideo))
"""
get_own_path_cids = """
SELECT DISTINCT substr(path.strPath, 1, ?)
FROM        tvshowlinkpath
JOIN        path ON path.idPath = tvshowlinkpath.idPath
WHERE       path.strPath LIKE '""" + OUR_PREFIX + """%'
"""

# drift repair: (item_id, kodi_id, ...) of a connection's mapped rows of one type that are
# still in Kodi, one statement per type instead of one per item; the caller checks each
# row as exists() does. CROSS JOIN reads the mapping first, then Kodi's rows by key.
get_mapped_movie_files = """
SELECT      m.item_id, m.kodi_id, movie.idFile, files.strFilename, files.idPath
FROM        jb.item_map AS m
CROSS JOIN  movie
JOIN        files ON files.idFile = movie.idFile
WHERE       m.connection_id = ?
AND         m.kodi_db = 'video'
AND         m.kodi_type = 'movie'
AND         movie.idMovie = m.kodi_id
"""
get_mapped_musicvideo_files = """
SELECT      m.item_id, m.kodi_id, musicvideo.idFile, files.strFilename, files.idPath
FROM        jb.item_map AS m
CROSS JOIN  musicvideo
JOIN        files ON files.idFile = musicvideo.idFile
WHERE       m.connection_id = ?
AND         m.kodi_db = 'video'
AND         m.kodi_type = 'musicvideo'
AND         musicvideo.idMVideo = m.kodi_id
"""
get_mapped_episode_files = """
SELECT      m.item_id, m.kodi_id, episode.idFile, files.strFilename, files.idPath
FROM        jb.item_map AS m
CROSS JOIN  episode
JOIN        files ON files.idFile = episode.idFile
WHERE       m.connection_id = ?
AND         m.kodi_db = 'video'
AND         m.kodi_type = 'episode'
AND         episode.idEpisode = m.kodi_id
"""
# the show's link to the mapped path (get_tvshow_link)
get_mapped_tvshow_links = """
SELECT      m.item_id, m.kodi_id, path.strPath
FROM        jb.item_map AS m
CROSS JOIN  tvshowlinkpath
JOIN        tvshow ON tvshow.idShow = tvshowlinkpath.idShow
JOIN        path ON path.idPath = tvshowlinkpath.idPath
WHERE       m.connection_id = ?
AND         m.kodi_db = 'video'
AND         m.kodi_type = 'tvshow'
AND         tvshowlinkpath.idShow = m.kodi_id
AND         tvshowlinkpath.idPath = m.path_id
"""
# the season's show linked to the mapped path (get_season_row, then get_tvshow_link)
get_mapped_season_links = """
SELECT      m.item_id, m.kodi_id, path.strPath
FROM        jb.item_map AS m
CROSS JOIN  seasons
JOIN        tvshowlinkpath ON tvshowlinkpath.idShow = seasons.idShow
                          AND tvshowlinkpath.idPath = m.path_id
JOIN        tvshow ON tvshow.idShow = tvshowlinkpath.idShow
JOIN        path ON path.idPath = tvshowlinkpath.idPath
WHERE       m.connection_id = ?
AND         m.kodi_db = 'video'
AND         m.kodi_type = 'season'
AND         seasons.idSeason = m.kodi_id
"""
# the series paths of a connection's mapped shows, with the library they are synced from:
# (item_id, library_id, idPath, strPath, idParentPath, strContent, strScraper, noUpdate,
# useFolderNames); their top path is the library's
get_mapped_series_paths = """
SELECT      m.item_id, m.library_id, path.idPath, path.strPath, path.idParentPath,
            path.strContent, path.strScraper, path.noUpdate, path.useFolderNames
FROM        jb.item_map AS m
CROSS JOIN  tvshowlinkpath
JOIN        path ON path.idPath = tvshowlinkpath.idPath
WHERE       m.connection_id = ?
AND         m.kodi_db = 'video'
AND         m.kodi_type = 'tvshow'
AND         tvshowlinkpath.idShow = m.kodi_id
AND         tvshowlinkpath.idPath = m.path_id
ORDER BY    m.library_id, path.idPath
"""
get_mapped_sets = """
SELECT      m.item_id, m.kodi_id
FROM        jb.item_map AS m
CROSS JOIN  sets
WHERE       m.connection_id = ?
AND         m.kodi_db = 'video'
AND         m.kodi_type = 'set'
AND         sets.idSet = m.kodi_id
"""
