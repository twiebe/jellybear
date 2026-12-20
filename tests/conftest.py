import pytest

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
import xbmcvfs


@pytest.fixture(autouse=True)
def _reset_stubs():
    xbmc.reset()
    xbmcgui.reset()
    xbmcplugin.reset()
    xbmcaddon.Addon.SETTINGS.clear()
    xbmcvfs.PROFILE = None
    xbmcvfs.reset()
    yield
    xbmcvfs.PROFILE = None


@pytest.fixture
def kodi_profile(tmp_path):
    xbmcvfs.PROFILE = tmp_path
    return tmp_path
