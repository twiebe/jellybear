"""UiPort over xbmcgui dialogs, and what Kodi tells about itself."""
from __future__ import annotations

import json
import threading
import time
from typing import List, Optional, Sequence

import xbmc
import xbmcgui

from ... import log, strings

_GREY = "[COLOR grey]%s[/COLOR]"
_FOCUS_WAIT = 2.0           # seconds the focus thread waits for the select dialog to show
_FOCUS_POLL = 0.02
_SELECT_LIST = 3            # id of the list in DialogSelect.xml (6 with details)


def _focus_later(index: int) -> threading.Thread:
    """Kodi's select() marks a row to focus it and focuses the first marked row. To focus
    another one without marking it, a thread waits for the dialog and moves the cursor."""
    def run() -> None:
        deadline = time.monotonic() + _FOCUS_WAIT
        while time.monotonic() < deadline:
            # SetFocus goes to the focused window: wait until the select dialog is on top
            if (xbmc.getCondVisibility("Window.IsActive(selectdialog)")
                    and xbmc.getCondVisibility("Window.IsModalDialogTopmost(selectdialog)")):
                xbmc.executebuiltin("SetFocus(%d,%d,absolute)" % (_SELECT_LIST, index))
                return
            time.sleep(_FOCUS_POLL)
    thread = threading.Thread(target=run, name="jellybear-select-focus", daemon=True)
    thread.start()
    return thread


class KodiUi:
    def __init__(self) -> None:
        self._bg: Optional[xbmcgui.DialogProgressBG] = None
        self._wait: Optional[xbmcgui.DialogProgress] = None

    def progress(self, title: str, percent: int, text: str) -> None:
        if self._bg is None:
            self._bg = xbmcgui.DialogProgressBG()
            self._bg.create(title, text)
        self._bg.update(percent, title, text)

    def progress_close(self) -> None:
        if self._bg is not None:
            self._bg.close()
            self._bg = None

    def notify(self, message: str) -> None:
        xbmcgui.Dialog().notification(strings.get(strings.TITLE), message,
                                      xbmcgui.NOTIFICATION_INFO, 5000, False)

    def ok(self, heading: str, text: str) -> None:
        xbmcgui.Dialog().ok(heading, text)

    def yesno(self, heading: str, text: str, default_yes: bool = False) -> bool:
        button = xbmcgui.DLG_YESNO_YES_BTN if default_yes else xbmcgui.DLG_YESNO_NO_BTN
        return bool(xbmcgui.Dialog().yesno(heading, text, defaultbutton=button))

    def ask(self, heading: str, text: str, no_label: str, yes_label: str,
            default_yes: bool = False) -> Optional[bool]:
        button = xbmcgui.DLG_YESNO_YES_BTN if default_yes else xbmcgui.DLG_YESNO_NO_BTN
        # an empty custom label hides the third button
        answer = xbmcgui.Dialog().yesnocustom(heading, text, "", no_label, yes_label,
                                              defaultbutton=button)
        return {1: True, 0: False}.get(answer)

    def choose(self, heading: str, text: str, no_label: str, yes_label: str,
               custom_label: str, default_yes: bool = False) -> int:
        button = xbmcgui.DLG_YESNO_YES_BTN if default_yes else xbmcgui.DLG_YESNO_NO_BTN
        return xbmcgui.Dialog().yesnocustom(heading, text, custom_label, no_label, yes_label,
                                            defaultbutton=button)

    def select(self, heading: str, options: Sequence[str], preselect: int = -1,
               disabled: Sequence[int] = (), marked: Optional[Sequence[int]] = None) -> int:
        labels = [_GREY % o if i in disabled else o for i, o in enumerate(options)]
        items = None
        if marked is not None:
            items = []
            for i, label in enumerate(labels):
                item = xbmcgui.ListItem(label)
                item.select(i in marked)
                items.append(item)
        while True:
            if items is None:
                pick = xbmcgui.Dialog().select(heading, labels, preselect=preselect)
            else:
                if preselect != (min(marked) if marked else 0):
                    _focus_later(max(preselect, 0))
                pick = xbmcgui.Dialog().select(heading, items)
            if pick not in disabled:
                return pick
            preselect = pick        # Kodi has no disabled entries: stay and ask again

    def multiselect(self, heading: str, options: Sequence[str],
                    preselect: Sequence[int] = ()) -> Optional[List[int]]:
        picks = xbmcgui.Dialog().multiselect(heading, list(options), preselect=list(preselect))
        return None if picks is None else list(picks)

    def gone(self) -> None:
        for dialog in ("movieinformation", "musicinformation", "songinformation"):
            xbmc.executebuiltin("Dialog.Close(%s,true)" % dialog)
        self.refresh()

    def refresh(self) -> None:
        xbmc.executebuiltin("Container.Refresh")

    def input(self, heading: str, default: str = "", hidden: bool = False) -> str:
        option = xbmcgui.ALPHANUM_HIDE_INPUT if hidden else 0
        return xbmcgui.Dialog().input(heading, default, xbmcgui.INPUT_ALPHANUM, option)

    def wait_open(self, heading: str, text: str) -> None:
        self._wait = xbmcgui.DialogProgress()
        self._wait.create(heading, text)

    def wait_update(self, percent: int, text: str) -> bool:
        if self._wait is None:
            return True
        self._wait.update(percent, text)
        return bool(self._wait.iscanceled())

    def wait_close(self) -> None:
        if self._wait is not None:
            self._wait.close()
            self._wait = None


def has_addon(addon_id: str) -> bool:
    return bool(xbmc.getCondVisibility("System.HasAddon(%s)" % addon_id))


def addon_enabled(addon_id: str) -> bool:
    """Installed and enabled (System.HasAddon is true for a disabled add-on too)."""
    return bool(xbmc.getCondVisibility("System.AddonIsEnabled(%s)" % addon_id))


def open_jellyfin_kodi() -> None:
    """jellyfin-kodi's own "remove libraries" action, run by it, never by us."""
    xbmc.executebuiltin("RunPlugin(plugin://plugin.video.jellyfin/?mode=removelibs)")


def disable_addon(addon_id: str) -> bool:
    """Switch an add-on off through Kodi (never on). False, logged, when Kodi refuses."""
    request = {"jsonrpc": "2.0", "id": 1, "method": "Addons.SetAddonEnabled",
               "params": {"addonid": addon_id, "enabled": False}}
    try:
        answer = json.loads(xbmc.executeJSONRPC(json.dumps(request)))
        error = answer.get("error")
    except Exception as exc:
        log.get("kodi.ui").error("disabling %s failed: %s %s", addon_id, type(exc).__name__, exc)
        return False
    if error:
        log.get("kodi.ui").error("disabling %s refused: %s", addon_id, error.get("message", error) if isinstance(error, dict) else error)
        return False
    return True


SYNC_OFF_PROP = "jellybear.sync_off"


def mark_sync_off(off: bool) -> None:
    """The service tells the plugin, for this Kodi session, that it runs without sync."""
    window = xbmcgui.Window(10000)
    if off:
        window.setProperty(SYNC_OFF_PROP, "1")
    else:
        window.clearProperty(SYNC_OFF_PROP)


def sync_off() -> bool:
    return xbmcgui.Window(10000).getProperty(SYNC_OFF_PROP) == "1"


MUSIC_OFF_PROP = "jellybear.music_off"


def mark_music_off(off: bool) -> None:
    """The service tells the plugin, for this Kodi session, that it has no usable music
    library: a music library cannot be set to Sync."""
    window = xbmcgui.Window(10000)
    if off:
        window.setProperty(MUSIC_OFF_PROP, "1")
    else:
        window.clearProperty(MUSIC_OFF_PROP)


def music_off() -> bool:
    return xbmcgui.Window(10000).getProperty(MUSIC_OFF_PROP) == "1"


def device_name() -> str:
    return xbmc.getInfoLabel("System.FriendlyName") or "Kodi"
