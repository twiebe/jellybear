import xbmc
import xbmcvfs
import xbmcgui

import jellybear
from jellybear.log import get, mask


def test_mask_hides_every_secret():
    assert mask("t=abcdef&p=pw1234", ["abcdef", "pw1234", ""]) == "t=***&p=***"


def test_log_goes_to_kodi_with_prefix():
    get("x").info("hello")
    assert xbmc.LOGGED[-1][0].startswith("[jellybear] ")
    assert "hello" in xbmc.LOGGED[-1][0]


def test_version():
    assert jellybear.__version__ == "0.4.1~beta3"


def test_window_properties_and_profile(kodi_profile):
    w = xbmcgui.Window(10000)
    w.setProperty("a", "b")
    assert w.getProperty("a") == "b"
    w.clearProperty("a")
    assert w.getProperty("a") == ""
    assert xbmcvfs.translatePath("special://profile/x") == str(kodi_profile / "x")


def test_mask_leaves_secrets_shorter_than_six_characters():
    """A short password would turn ordinary words into *** and so give itself away."""
    assert mask("kodi plays; token abcdef", ["kodi", "abcdef"]) == "kodi plays; token ***"
