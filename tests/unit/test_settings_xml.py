import xml.etree.ElementTree as ET
from pathlib import Path

from po import lookup

ADDON = Path(__file__).resolve().parents[2] / "plugin.video.jellybear"
DE = lookup("de_de")
SEGMENTS = ["segments.intro", "segments.recap", "segments.outro", "segments.preview",
            "segments.commercial"]


def root():
    return ET.parse(ADDON / "resources" / "settings.xml").getroot()


def settings():
    return list(root().iter("setting"))


def label(element):
    return DE(int(element.get("label")))


def test_settings_xml_has_exactly_the_v01_options():
    r = root()
    assert r.get("version") == "1"
    by_id = {s.get("id"): s for s in settings()}
    assert set(by_id) == {"connection.setup", "library.rebuild", *SEGMENTS,
                          "playback.max_bitrate", "bookmarks.server", "context.delete",
                          "library.preload_images", "library.preload_workers"}
    assert [by_id[i].findtext("default") for i in SEGMENTS] == ["0", "0", "0", "2", "1"]
    for i in SEGMENTS:
        s = by_id[i]
        assert s.get("type") == "integer"
        options = [(label(o), o.text) for o in s.iter("option")]
        assert options == [("Knopf zeigen", "0"), ("Automatisch überspringen", "1"),
                           ("Nichts", "2")]
        assert s.find("control").get("type") == "list"
    assert [label(by_id[i]) for i in SEGMENTS] == ["Intro", "Rückblick", "Abspann", "Vorschau",
                                                   "Werbung"]


def test_categories_in_order_with_their_settings():
    cats = list(root().iter("category"))
    assert [label(c) for c in cats] == ["Verbindung", "Wiedergabe", "Kontextmenü", "Erweitert"]
    assert [[s.get("id") for s in c.iter("setting")] for c in cats] == [
        ["connection.setup"], SEGMENTS + ["playback.max_bitrate", "bookmarks.server"],
        ["context.delete"],
        ["library.rebuild", "library.preload_images", "library.preload_workers"]]
    groups = [g for g in cats[1].iter("group")]
    assert [label(g) for g in groups] == ["Überspringen", "Streaming", "Lesezeichen"]


def test_max_bitrate_is_a_spinner_from_no_limit_up():
    s = {s.get("id"): s for s in settings()}["playback.max_bitrate"]
    assert (s.get("type"), s.findtext("default"), label(s)) == ("integer", "0", "Maximale Bitrate")
    c = s.find("constraints")
    assert (c.findtext("minimum"), c.findtext("step"), c.findtext("maximum")) == ("0", "2", "200")
    control = s.find("control")
    assert control.get("type") == "spinner"
    # Kodi reads the label of the lowest value from <minimum label=...>, not from the control
    assert DE(int(c.find("minimum").get("label"))) == "Kein Limit"
    assert DE(int(control.findtext("formatlabel"))) == "{0:d} Mbit/s"


def test_connection_setup_is_the_first_setting():
    first_category = root().find("section").find("category")
    first = next(first_category.iter("setting"))
    assert first.get("id") == "connection.setup"
    assert first.findtext("level") == "0"
    assert first.get("type") == "action"
    assert label(first) == "Verbindungen verwalten …"
    assert first.findtext("data") == "RunPlugin(plugin://plugin.video.jellybear/?action=setup)"


def test_rebuild_is_an_expert_action():
    s = [s for s in settings() if s.get("id") == "library.rebuild"][0]
    assert s.get("type") == "action"
    assert s.findtext("level") == "3"
    assert label(s) == "Bibliothek neu aufbauen …"
    assert s.findtext("data") == "RunPlugin(plugin://plugin.video.jellybear/?action=rebuild)"


def test_every_visible_setting_has_help():
    for s in settings():
        assert s.get("help"), s.get("id")
        assert DE(int(s.get("help"))), s.get("id")
        assert s.findtext("level") in ("0", "1", "2", "3")


def test_deleting_is_offered_by_default():
    s = next(x for x in settings() if x.get("id") == "context.delete")
    assert s.get("type") == "boolean" and s.findtext("default") == "true"
    assert label(s) == "Löschen vom Server anbieten"
    assert s.find("control").get("type") == "toggle"


def test_bookmarks_are_backed_up_by_default():
    s = next(x for x in settings() if x.get("id") == "bookmarks.server")
    assert s.get("type") == "boolean" and s.findtext("default") == "true"
    assert label(s) == "Lesezeichen auf dem Server sichern"
    assert s.find("control").get("type") == "toggle"


def test_preload_images_is_a_toggle_on_by_default():
    s = [s for s in settings() if s.get("id") == "library.preload_images"][0]
    assert s.get("type") == "boolean" and s.findtext("default") == "true"
    assert s.findtext("level") == "0"
    assert label(s) == "Bilder vorladen"


def test_preload_workers_is_a_slider_from_1_to_8_shown_while_preloading():
    s = [s for s in settings() if s.get("id") == "library.preload_workers"][0]
    assert s.get("type") == "integer" and s.findtext("default") == "4"
    assert s.findtext("level") == "2"
    assert label(s) == "Bilder gleichzeitig laden"
    assert (s.findtext("constraints/minimum"), s.findtext("constraints/step"),
            s.findtext("constraints/maximum")) == ("1", "1", "8")
    assert s.find("control").get("type") == "slider"
    dep = s.find("dependencies/dependency")
    assert dep.get("type") == "visible"
    assert dep.find("condition").get("setting") == "library.preload_images"
    assert dep.find("condition").text == "true"
