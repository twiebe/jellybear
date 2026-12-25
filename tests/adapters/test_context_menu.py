import logging

import pytest
import xbmcgui

from jellybear import log
from jellybear.adapters.kodi import context_menu
from jellybear.domain.model import ItemRef

BASE = "plugin://plugin.video.jellybear/"


class Actions:
    def __init__(self, error=None):
        self.calls, self.error = [], error

    def menu(self, kodi_type, kodi_id):
        self.calls.append((kodi_type, kodi_id))
        if self.error:
            raise self.error

    def browse_menu(self, ref, kodi_type):
        self.calls.append((ref, kodi_type))


def item(media_type, db_id):
    li = xbmcgui.ListItem()
    li.video_tag = xbmcgui.VideoInfoTag(media_type, db_id)
    return li


def test_context_menu_reads_type_and_id_from_the_listitem():
    actions = Actions()
    context_menu.run(item("movie", 7), build=lambda: actions)
    assert actions.calls == [("movie", 7)]


def test_context_menu_reads_a_song_or_album_from_the_music_tag():
    actions = Actions()
    li = xbmcgui.ListItem()
    li.recorded_music = xbmcgui.MusicInfoTag("album", 4)
    context_menu.run(li, build=lambda: actions)
    assert actions.calls == [("album", 4)]


def test_context_menu_ignores_an_item_without_a_library_id():
    actions = Actions()
    context_menu.run(item("movie", -1), build=lambda: actions)
    context_menu.run(item("", 3), build=lambda: actions)
    assert actions.calls == []


@pytest.mark.parametrize("media, path", [
    ("movie", "play/c1/i9"), ("episode", "play/c1/episode/i9"), ("video", "play/c1/i9"),
    ("tvshow", "browse/c1/i9"), ("season", "browse/c1/i9")])
def test_a_browse_line_is_told_by_its_url(media, path):
    actions = Actions()
    li = item(media, -1)
    li.setPath(BASE + path)
    context_menu.run(li, build=lambda: actions)
    assert actions.calls == [(ItemRef("c1", "i9"), media)]


@pytest.mark.parametrize("media, path", [
    ("album", "browse/c1/i9"),
    ("song", "?action=play_song&connection=c1&item=i9&list=children/a1&title=x")])
def test_a_browse_line_of_music(media, path):
    actions = Actions()
    li = xbmcgui.ListItem(path=BASE + path)
    li.recorded_music = xbmcgui.MusicInfoTag(media, -1)
    context_menu.run(li, build=lambda: actions)
    assert actions.calls == [(ItemRef("c1", "i9"), media)]


def test_a_library_title_goes_by_its_id_whatever_its_path():
    actions = Actions()
    li = item("movie", 7)
    li.setPath(BASE + "play/c1/movie/i9")
    context_menu.run(li, build=lambda: actions)
    assert actions.calls == [("movie", 7)]


def test_a_line_with_no_title_behind_it_does_nothing():
    actions = Actions()
    for path in ("", BASE + "playlists/c1", "plugin://plugin.video.other/play/c1/i9"):
        li = item("movie", -1)
        li.setPath(path)
        context_menu.run(li, build=lambda: actions)
    library = item("", -1)
    library.setPath(BASE + "browse/c1/lib")
    context_menu.run(library, build=lambda: actions)
    assert actions.calls == []


def test_context_menu_never_raises_to_kodi_and_logs_why(caplog):
    caplog.set_level(logging.DEBUG)
    logger = log.get("context")         # does not propagate: hook the capture in
    logger.addHandler(caplog.handler)
    try:
        context_menu.run(item("movie", 7), build=lambda: Actions(RuntimeError("boom")))
        assert "context menu failed" in caplog.text and "boom" in caplog.text
        caplog.clear()

        def broken():
            raise OSError("no db")
        context_menu.run(item("movie", 7), build=broken)
        assert "no db" in caplog.text
    finally:
        logger.removeHandler(caplog.handler)
