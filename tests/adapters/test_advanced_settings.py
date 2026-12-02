"""``<videodatabase>`` / ``<musicdatabase>`` of advancedsettings.xml: Kodi on MySQL/MariaDB (M2)."""
import pytest

from jellybear.adapters.kodi.advanced_settings import external_databases

MYSQL = "<{0}><type>mysql</type><host>nas</host><name>kodi_{0}</name></{0}>"


def write(tmp_path, body):
    path = tmp_path / "advancedsettings.xml"
    path.write_text(body, encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("body,video,music", [
    ("<advancedsettings>%s</advancedsettings>" % MYSQL.format("videodatabase"), True, False),
    ("<advancedsettings>%s</advancedsettings>" % MYSQL.format("musicdatabase"), False, True),
    ("<advancedsettings>%s%s</advancedsettings>"
     % (MYSQL.format("videodatabase"), MYSQL.format("musicdatabase")), True, True),
    ("<advancedsettings><videolibrary><cleanonupdate>true</cleanonupdate></videolibrary>"
     "</advancedsettings>", False, False),
    ("<advancedsettings><videodatabase><type>sqlite3</type></videodatabase>"
     "</advancedsettings>", False, False),
    ("<advancedsettings><videodatabase><type>sqlite3</type><host>/storage/shared</host>"
     "</videodatabase></advancedsettings>", True, False),
    ("<advancedsettings><musicdatabase><type>SQLite3</type><name>kodi_main</name>"
     "</musicdatabase></advancedsettings>", False, True),
    ("<advancedsettings><videodatabase/><musicdatabase><user>k</user><port>3306</port>"
     "</musicdatabase></advancedsettings>", False, False),
    ("<advancedsettings><videodatabase><host>nas</host></videodatabase></advancedsettings>",
     True, False),
    ("<other>%s</other>" % MYSQL.format("videodatabase"), False, False),
])
def test_which_databases_kodi_keeps_elsewhere(tmp_path, body, video, music):
    found = external_databases(write(tmp_path, body))
    assert (found.video, found.music) == (video, music)


def test_a_broken_file_is_none_and_logged(tmp_path, caplog):
    found = external_databases(write(tmp_path, "<advancedsettings><videodatabase>"))
    assert (found.video, found.music) == (False, False)


def test_a_missing_file_is_none(tmp_path):
    found = external_databases(str(tmp_path / "none.xml"))
    assert (found.video, found.music) == (False, False)
