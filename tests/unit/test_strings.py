import re
import string
from pathlib import Path

import pytest

import po
from jellybear import strings

ADDON = Path(__file__).resolve().parents[2] / "plugin.video.jellybear"
PACKAGE = ADDON / "resources" / "lib" / "jellybear"
ID = re.compile(r"(?<![\d.])(3[0-9]{4})(?![\d.])")
NAME = re.compile(r"\bstrings\.([A-Z][A-Z0-9_]*)\b")


def used_ids():
    """Every string id the add-on uses: literal ids in settings.xml and the code, and the
    named constants of jellybear.strings the code refers to."""
    ids = set()
    settings = (ADDON / "resources" / "settings.xml").read_text(encoding="utf-8")
    ids.update(int(i) for i in re.findall(r'(?:label|help)="(\d+)"', settings))
    ids.update(int(i) for i in re.findall(r'<option label="(\d+)"', settings))
    for path in PACKAGE.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path.name == "strings.py":
            ids.update(int(i) for i in re.findall(r"^[A-Z][A-Z0-9_]* = (\d+)", text, re.M))
            continue
        ids.update(int(i) for i in ID.findall(text))
        for name in NAME.findall(text):
            assert hasattr(strings, name), "%s uses strings.%s" % (path.name, name)
            ids.add(getattr(strings, name))
    return ids


def fields(text):
    return sorted(f for _, f, _, _ in string.Formatter().parse(text) if f)


def test_every_string_id_used_exists_in_both_languages():
    used = used_ids()
    assert len(used) > 30
    en, de = po.entries("en_gb"), po.entries("de_de")
    assert used - set(en) == set()
    assert used - set(de) == set()
    assert set(en) == set(de)


def test_both_languages_carry_the_same_text_and_fields():
    en, de = po.entries("en_gb"), po.entries("de_de")
    for sid, (msgid, msgstr) in en.items():
        assert msgid and msgstr == "", sid          # en_gb: the English text is the msgid
        assert de[sid][0] == msgid, sid             # same source text in both files
        assert de[sid][1], sid                      # de_de translates every string
        assert fields(de[sid][1]) == fields(msgid), sid
    assert all(32000 <= sid < 33000 for sid in en)


@pytest.mark.parametrize("sid, german", [
    (strings.TOO_OLD_HEADING, "Jellyfin 12 nötig"),
    (strings.SERVER_UNREACHABLE, "Server nicht erreichbar"),
    (strings.KODI_UNKNOWN, "Diese Kodi-Version kennt Jellybear noch nicht"),
    (strings.RELOGIN, "{name}: bitte neu anmelden"),
    (strings.SYNC_PROGRESS, "{library}: {done} von {total}"),
    (strings.SETUP, "Verbindungen verwalten …"),
    (strings.REBUILD, "Bibliothek neu aufbauen …"),
    (strings.LIB_SYNC, "Synchronisieren"),
    (strings.LIB_OFF, "Aus"),
    (strings.MOVE_ENTRY, "Einträge von Jellyfin für Kodi entfernen"),
    (strings.MOVE_STARTED, "Einträge von Jellyfin für Kodi werden entfernt …"),
    (strings.MOVE_DONE, "{count} Einträge von Jellyfin für Kodi entfernt."),
    (strings.MOVE_UNREADABLE, "Die Datenbank von Jellyfin für Kodi ist gerade nicht lesbar. "
                              "Nichts wurde entfernt."),
    (strings.MOVE_KEPT, "{count} Einträge ließen sich nicht entfernen. Später im Jellybear-Menü "
                        "erneut versuchen."),
    (strings.MOVE_KEPT_MUSIC, "{count} Musikeinträge bleiben, bis Kodis Musikbibliothek "
                              "verfügbar ist."),
])
def test_german_texts_as_decided(sid, german):
    assert po.lookup("de_de")(sid) == german


def test_sync_progress_in_english():
    assert po.lookup("en_gb")(strings.SYNC_PROGRESS) == "{library}: {done} of {total}"


def test_lookup_goes_through_kodi(monkeypatch):
    import xbmcaddon
    monkeypatch.setattr(xbmcaddon.Addon, "getLocalizedString",
                        lambda self, sid: po.lookup("de_de")(sid))
    assert strings.get(strings.RELOGIN) == "{name}: bitte neu anmelden"
    assert strings.text(strings.RELOGIN, name="Wohnzimmer") == "Wohnzimmer: bitte neu anmelden"
    assert strings.sync_text("sync_progress", {"library": "Filme", "done": 3, "total": 9}) \
        == "Filme: 3 von 9"
    assert strings.get(strings.TITLE) == "Jellybear"


BROWSE_TEXTS = [
    ("LIB_BROWSE", 32240, "Browse", "Durchsuchen"),
    ("BROWSE_PLAYLISTS", 32241, "Playlists", "Playlists"),
    ("BROWSE_UNREACHABLE", 32244, "{name}: server not reachable",
     "{name}: Server nicht erreichbar"),
    ("BROWSE_WITH_CONNECTION", 32245, "{name} ({connection})", "{name} ({connection})"),
]


@pytest.mark.parametrize("name, sid, english, german", BROWSE_TEXTS)
def test_browse_strings_in_both_languages(name, sid, english, german):
    assert getattr(strings, name) == sid
    assert po.lookup("en_gb")(sid) == english
    assert po.lookup("de_de")(sid) == german


def test_browse_text_covers_every_browse_key(monkeypatch):
    import xbmcaddon
    monkeypatch.setattr(xbmcaddon.Addon, "getLocalizedString",
                        lambda self, sid: po.lookup("de_de")(sid))
    values = {"name": "Filme", "connection": "Wohnzimmer"}
    german = {key: strings.browse_text(key, values) for key in strings._BROWSE_KEYS}
    assert german == {"playlists": "Playlists", "unreachable": "Filme: Server nicht erreichbar",
                      "with_connection": "Filme (Wohnzimmer)", "filter": "Filtern …",
                      "add_to_playlist": "Zu Playlist hinzufügen …",
                      "delete": "Vom Server löschen …",
                          "mark_watched": "Auf dem Server als gesehen markieren",
                          "mark_unwatched": "Auf dem Server als ungesehen markieren",
                          "reset_resume": "Position auf dem Server zurücksetzen"}


def test_the_plugin_labels_browse_in_the_users_language(monkeypatch):
    """default.py hands the router the strings.po texts, not browse_view's English."""
    import sys
    import xbmcaddon
    from jellybear import composition
    from jellybear.adapters.kodi import router
    monkeypatch.setattr(xbmcaddon.Addon, "getLocalizedString",
                        lambda self, sid: po.lookup("de_de")(sid))
    monkeypatch.setattr(composition, "install_log_mask", lambda: None)
    given = []
    monkeypatch.setattr(router, "run", lambda argv, handle, text=None, **kw: given.append(text))
    monkeypatch.setattr(sys, "argv", ["plugin://plugin.video.jellybear/browse/c1/v1", "3", ""])
    entry = ADDON / "default.py"         # runpy would put the file path into sys.argv[0]
    exec(compile(entry.read_text(encoding="utf-8"), str(entry), "exec"),
         {"__name__": "__main__", "__file__": str(entry)})
    (text,) = given
    assert text("filter", {}) == "Filtern …"


def test_the_move_strings_are_in_their_range():
    ids = [strings.MOVE_ENTRY, strings.MOVE_TEXT, strings.MOVE_OFFER, strings.MOVE_STARTED,
           strings.MOVE_DONE, strings.MOVE_ADVICE, strings.MOVE_NOTHING,
           strings.MOVE_UNREADABLE, strings.MOVE_KEPT, strings.MOVE_KEPT_MUSIC]
    assert ids == list(range(32280, 32290))
    en, de = po.entries("en_gb"), po.entries("de_de")
    assert all(sid in en and sid in de for sid in ids)
    assert po.lookup("en_gb")(strings.MOVE_ADVICE) == (
        "{count} entries removed. Jellyfin for Kodi is still enabled: disable or uninstall it "
        "now, or it writes its titles again.")
    assert po.lookup("en_gb")(strings.MOVE_KEPT) == (
        "{count} entries could not be removed. Try again later from Jellybear's menu.")
    assert po.lookup("en_gb")(strings.MOVE_KEPT_MUSIC) == (
        "{count} music entries stay until Kodi's music library is available.")
