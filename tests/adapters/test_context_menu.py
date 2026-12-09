import logging

import xbmcgui

from jellybear import log
from jellybear.adapters.kodi import context_menu


class Actions:
    def __init__(self, error=None):
        self.calls, self.error = [], error

    def menu(self, kodi_type, kodi_id):
        self.calls.append((kodi_type, kodi_id))
        if self.error:
            raise self.error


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
