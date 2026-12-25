import xml.etree.ElementTree as ET
from pathlib import Path

ADDON = Path(__file__).resolve().parents[2] / "plugin.video.jellybear"


def test_addon_id_version_and_imports():
    root = ET.parse(ADDON / "addon.xml").getroot()
    assert root.get("id") == "plugin.video.jellybear"
    assert root.get("version") == "0.4.6"
    from jellybear import __version__
    assert __version__ == root.get("version")
    imports = {i.get("addon") for i in root.iter("import")}
    assert imports == {"xbmc.python", "script.module.requests", "script.module.websocket"}
    assert [e.get("point") for e in root.iter("extension")][:2] == ["xbmc.python.pluginsource", "xbmc.service"]
    assert root.find(".//extension[@point='xbmc.python.pluginsource']/provides").text == "video audio"


def test_description_names_browsing_and_playlists():
    root = ET.parse(ADDON / "addon.xml").getroot()
    texts = {d.get("lang"): d.text for d in root.iter("description")}
    assert set(texts) == {"en_GB", "de_DE"}
    assert "brows" in texts["en_GB"].lower() and "playlists" in texts["en_GB"]
    assert "durchsuch" in texts["de_DE"].lower() and "Playlists" in texts["de_DE"]


def test_description_names_several_servers_and_users():
    root = ET.parse(ADDON / "addon.xml").getroot()
    texts = {d.get("lang"): d.text for d in root.iter("description")}
    assert "servers and users" in texts["en_GB"]
    assert "Servern und Benutzern" in texts["de_DE"]


def test_description_names_music_videos():
    root = ET.parse(ADDON / "addon.xml").getroot()
    texts = {d.get("lang"): d.text for d in root.iter("description")}
    assert "music videos" in texts["en_GB"]
    assert "Musikvideos" in texts["de_DE"]


def test_description_names_music():
    root = ET.parse(ADDON / "addon.xml").getroot()
    texts = {d.get("lang"): d.text for d in root.iter("description")}
    assert "music" in texts["en_GB"].replace("music videos", "")
    assert "Musik," in texts["de_DE"] or "Musik " in texts["de_DE"]


def test_addon_xml_has_the_context_item():
    root = ET.parse(ADDON / "addon.xml").getroot()
    ext = root.find(".//extension[@point='kodi.context.item']")
    item = ext.find("menu[@id='kodi.core.main']/item")
    assert item.get("library") == "context.py"
    assert item.find("label").text == "32190"
    visible = item.find("visible").text
    assert "plugin://plugin.video.jellybear/" in visible
    for kind in ("movie", "tvshow", "season", "episode", "musicvideo", "song", "album"):
        assert "ListItem.DBTYPE,%s)" % kind in visible
    library, browse = visible[1:-1].split("] | [", 1)
    # a library album has no path to tell it by
    assert library.startswith("!String.IsEmpty(ListItem.DBID) + [")
    assert library.endswith("| String.IsEqual(ListItem.DBTYPE,album)]")
    # Browse lines have no library id. A title's URL and its kind: the root's libraries and
    # playlists, plain folders, artists and collections have none of these kinds
    for start in ("play/", "browse/", "?action=play_song"):
        assert "FileNameAndPath,plugin://plugin.video.jellybear/%s)" % start in browse
    for kind in ("movie", "tvshow", "season", "episode", "musicvideo", "video", "song", "album"):
        assert "ListItem.DBTYPE,%s)" % kind in browse
    assert visible.count("[") == visible.count("]")
    assert (ADDON / "context.py").is_file()


def test_news_names_the_release():
    root = ET.parse(ADDON / "addon.xml").getroot()
    news = root.find(".//extension[@point='xbmc.addon.metadata']/news")
    release = root.get("version").split("~")[0]       # a beta carries its release's news
    assert news is not None and news.text.startswith(release + " - ")
    assert len(news.text) <= 1500     # Kodi's limit for the news element


def test_kodi_asks_only_for_our_show_rows():
    """One check_exists call per show and library top in Kodi's clean, none per file:
    a scan path over play/ would cost a plugin run per file (≈14 min for 5000 files)."""
    root = ET.parse(ADDON / "addon.xml").getroot()
    source = root.find(".//extension[@point='xbmc.python.pluginsource']")
    paths = [(p.get("content"), p.text) for p in root.iter("medialibraryscanpath")]
    assert paths == [("tvshows", "show/")]
    assert source.find("medialibraryscanpath") is not None
    assert root.find(".//reuselanguageinvoker") is None
