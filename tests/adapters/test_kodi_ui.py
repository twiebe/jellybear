import xbmc
import xbmcgui

from jellybear import strings
from jellybear.adapters.kodi.ui import KodiUi


def test_notification_carries_the_addon_name():
    KodiUi().notify("Wohnzimmer: bitte neu anmelden")
    (kind, heading, message, *_), = xbmcgui.DIALOGS
    assert (kind, heading, message) == ("notification", str(strings.TITLE),
                                        "Wohnzimmer: bitte neu anmelden")


def test_ok_and_yesno_default_button():
    ui = KodiUi()
    ui.ok("H", "T")
    xbmcgui.ANSWERS["yesno"] = [True]
    assert ui.yesno("Q", "T?", default_yes=True) is True
    assert ui.yesno("Q", "T?") is False
    assert xbmcgui.DIALOGS[0] == ("ok", "H", "T")
    assert xbmcgui.DIALOGS[1][3] == xbmcgui.DLG_YESNO_YES_BTN
    assert xbmcgui.DIALOGS[2][3] == xbmcgui.DLG_YESNO_NO_BTN


def test_select_greys_out_disabled_entries_and_asks_again():
    xbmcgui.ANSWERS["select"] = [1, 2]
    pick = KodiUi().select("Server", ["a", "b – zu alt", "c"], preselect=0, disabled=[1])
    assert pick == 2
    first, second = xbmcgui.DIALOGS
    assert first[2] == ["a", "[COLOR grey]b – zu alt[/COLOR]", "c"] and first[3] == 0
    assert second[3] == 1          # back where the user was


def test_select_back_is_minus_one():
    assert KodiUi().select("Server", ["a"]) == -1


def test_input_plain_and_hidden():
    xbmcgui.ANSWERS["input"] = ["anna", "pw"]
    ui = KodiUi()
    assert ui.input("Benutzername", "x") == "anna"
    assert ui.input("Passwort", hidden=True) == "pw"
    plain, hidden = xbmcgui.DIALOGS
    assert plain[2:] == ("x", xbmcgui.INPUT_ALPHANUM, 0)
    assert hidden[4] == xbmcgui.ALPHANUM_HIDE_INPUT


def test_wait_dialog_reports_cancel():
    ui = KodiUi()
    ui.wait_open("Quick Connect", "Code 1")
    assert ui.wait_update(10, "Code 1") is False
    xbmcgui.DialogProgress.cancel_next = True
    assert ui.wait_update(20, "Code 1") is True
    ui.wait_close()
    assert [d[0] for d in xbmcgui.DIALOGS] == ["progress.create", "progress.update",
                                               "progress.update", "progress.close"]


def test_background_progress_is_created_once_and_closed():
    ui = KodiUi()
    ui.progress("Jellybear", 10, "Filme: 1 von 10")
    ui.progress("Jellybear", 20, "Filme: 2 von 10")
    ui.progress_close()
    ui.progress_close()
    assert [d[0] for d in xbmcgui.DIALOGS] == ["bg.create", "bg.update", "bg.update",
                                               "bg.close"]
    assert xbmcgui.DIALOGS[2][1:] == (20, "Jellybear", "Filme: 2 von 10")


def test_has_addon_asks_kodi():
    xbmc.COND_VISIBILITY["System.HasAddon(plugin.video.jellyfin)"] = True
    from jellybear.adapters.kodi import ui
    assert ui.has_addon("plugin.video.jellyfin") is True
    assert ui.has_addon("plugin.video.plexkodiconnect") is False


def test_addon_enabled_asks_kodi():
    xbmc.COND_VISIBILITY["System.HasAddon(plugin.video.jellyfin)"] = True
    from jellybear.adapters.kodi import ui
    assert ui.addon_enabled("plugin.video.jellyfin") is False
    xbmc.COND_VISIBILITY["System.AddonIsEnabled(plugin.video.jellyfin)"] = True
    assert ui.addon_enabled("plugin.video.jellyfin") is True


def test_sync_off_mark_lives_in_the_home_window():
    from jellybear.adapters.kodi import ui
    assert ui.sync_off() is False
    ui.mark_sync_off(True)
    assert ui.sync_off() is True
    ui.mark_sync_off(False)
    assert ui.sync_off() is False


def test_device_name_from_kodi_or_kodi():
    from jellybear.adapters.kodi import ui
    assert ui.device_name() == "Kodi"
    xbmc.INFO_LABELS["System.FriendlyName"] = "Wohnzimmer-Box"
    assert ui.device_name() == "Wohnzimmer-Box"


def test_ask_maps_buttons_and_hides_the_custom_one():
    xbmcgui.ANSWERS["yesnocustom"] = [1, 0, -1]
    ui = KodiUi()
    assert [ui.ask("H", "T", "Nein", "Ja", default_yes=True) for _ in range(3)] == [True, False, None]
    kind, _, _, button, custom, no, yes = xbmcgui.DIALOGS[0]
    assert (kind, button, custom, no, yes) == ("yesnocustom", xbmcgui.DLG_YESNO_YES_BTN,
                                               "", "Nein", "Ja")


def test_choose_passes_kodis_answer_and_all_three_labels():
    xbmcgui.ANSWERS["yesnocustom"] = [2, 1, 0, -1]
    ui = KodiUi()
    assert [ui.choose("H", "T", "Abbrechen", "Öffnen", "Weiter", default_yes=True)
            for _ in range(4)] == [2, 1, 0, -1]
    kind, heading, text, button, custom, no, yes = xbmcgui.DIALOGS[0]
    assert (kind, heading, text, button, custom, no, yes) == (
        "yesnocustom", "H", "T", xbmcgui.DLG_YESNO_YES_BTN, "Weiter", "Abbrechen", "Öffnen")


def test_open_jellyfin_kodi_runs_removelibs():
    from jellybear.adapters.kodi import ui
    ui.open_jellyfin_kodi()
    assert xbmc.BUILTINS == ["RunPlugin(plugin://plugin.video.jellyfin/?mode=removelibs)"]


def test_disable_addon_sends_set_enabled_false():
    import json
    from jellybear.adapters.kodi import ui
    assert ui.disable_addon("plugin.video.jellyfin") is True
    request = json.loads(xbmc.JSONRPC[0])
    assert request["method"] == "Addons.SetAddonEnabled"
    assert request["params"] == {"addonid": "plugin.video.jellyfin", "enabled": False}


def test_disable_addon_error_is_logged_not_raised():
    from jellybear.adapters.kodi import ui
    xbmc.JSONRPC_REPLY["value"] = lambda req: {"jsonrpc": "2.0", "id": 1,
                                               "error": {"code": -32602, "message": "nope"}}
    assert ui.disable_addon("plugin.video.jellyfin") is False
    assert any("nope" in msg and level == xbmc.LOGERROR for msg, level in xbmc.LOGGED)
    xbmc.JSONRPC_REPLY["value"] = lambda req: "not a dict"
    assert ui.disable_addon("plugin.video.jellyfin") is False
    xbmc.JSONRPC_REPLY["value"] = lambda req: {"jsonrpc": "2.0", "id": 1, "error": "plain text"}
    assert ui.disable_addon("plugin.video.jellyfin") is False


import threading
import time

from jellybear.adapters.kodi import ui as kodi_ui

DIALOG_UP = "Window.IsActive(selectdialog)"
ON_TOP = "Window.IsModalDialogTopmost(selectdialog)"


def _focus_threads():
    return [t for t in threading.enumerate() if t.name == "jellybear-select-focus"]


def _settle():
    for t in _focus_threads():
        t.join(5)


def test_select_marked_builds_marked_list_items_without_preselect():
    xbmcgui.ANSWERS["select"] = [0]
    xbmc.COND_VISIBILITY[DIALOG_UP] = xbmc.COND_VISIBILITY[ON_TOP] = True
    KodiUi().select("L", ["Done", "a", "b", "c"], preselect=2, marked=[1, 3])
    _settle()
    (_, heading, labels, preselect), = xbmcgui.DIALOGS
    assert labels == ["Done", "a", "b", "c"] and preselect == -1
    assert xbmcgui.SELECT_MARKS == [[False, True, False, True]]


def test_select_marked_focuses_the_wanted_row_when_kodi_would_not():
    xbmcgui.ANSWERS["select"] = [0]
    xbmc.COND_VISIBILITY[DIALOG_UP] = xbmc.COND_VISIBILITY[ON_TOP] = True
    KodiUi().select("L", ["Done", "a", "b", "c"], preselect=2, marked=[1, 3])
    _settle()
    assert xbmc.BUILTINS == ["SetFocus(3,2,absolute)"]


def test_select_marked_starts_no_thread_when_kodi_focuses_that_row_anyway():
    xbmcgui.ANSWERS["select"] = [0, 0]
    ui = KodiUi()
    ui.select("L", ["Done", "a", "b"], preselect=1, marked=[1, 2])     # first marked row
    ui.select("L", ["Done", "a", "b"], preselect=0, marked=[])         # none marked: row 0
    assert not _focus_threads() and xbmc.BUILTINS == []


def test_select_marked_waits_for_the_dialog_before_focusing(monkeypatch):
    xbmcgui.ANSWERS["select"] = [0]
    KodiUi().select("L", ["Done", "a", "b"], preselect=2, marked=[1])
    time.sleep(0.15)
    assert xbmc.BUILTINS == []                  # no dialog yet
    xbmc.COND_VISIBILITY[DIALOG_UP] = xbmc.COND_VISIBILITY[ON_TOP] = True
    _settle()
    assert xbmc.BUILTINS == ["SetFocus(3,2,absolute)"]


def test_select_marked_focus_thread_gives_up_after_about_two_seconds(monkeypatch):
    assert 1.5 <= kodi_ui._FOCUS_WAIT <= 3
    monkeypatch.setattr(kodi_ui, "_FOCUS_WAIT", 0.2)
    xbmcgui.ANSWERS["select"] = [0]
    KodiUi().select("L", ["Done", "a", "b"], preselect=2, marked=[1])
    _settle()
    assert not _focus_threads() and xbmc.BUILTINS == []


def test_select_marked_keeps_the_disabled_retry_loop():
    xbmcgui.ANSWERS["select"] = [1, 2]
    xbmc.COND_VISIBILITY[DIALOG_UP] = xbmc.COND_VISIBILITY[ON_TOP] = True
    pick = KodiUi().select("L", ["Done", "a", "b"], preselect=0, disabled=[1], marked=[2])
    _settle()
    assert pick == 2
    first, second = xbmcgui.DIALOGS
    assert first[2][1] == "[COLOR grey]a[/COLOR]" and second[3] == -1
    assert xbmcgui.SELECT_MARKS == [[False, False, True], [False, False, True]]
    assert sorted(xbmc.BUILTINS) == ["SetFocus(3,0,absolute)", "SetFocus(3,1,absolute)"]


def test_select_marked_does_not_focus_while_another_dialog_is_on_top():
    xbmcgui.ANSWERS["select"] = [0]
    xbmc.COND_VISIBILITY[DIALOG_UP] = True          # active, but covered
    KodiUi().select("L", ["Done", "a", "b"], preselect=2, marked=[1])
    time.sleep(0.15)
    assert xbmc.BUILTINS == []
    xbmc.COND_VISIBILITY[ON_TOP] = True
    _settle()
    assert xbmc.BUILTINS == ["SetFocus(3,2,absolute)"]
