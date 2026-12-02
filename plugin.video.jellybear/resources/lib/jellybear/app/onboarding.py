"""What a setup shows before the server step: the welcome and the jellyfin-kodi check."""
from __future__ import annotations

from typing import Callable, Optional

from .. import log, strings
from ..domain.jellyfin_kodi import JfkMissing, JfkUnreadable
from ..ports.jellyfin_kodi import JfkSource
from ..ports.mapping_store import MappingStore
from ..ports.ui import UiPort

_LOG = log.get("app.onboarding")

# "Trotzdem weiter" was chosen; forgotten once jellyfin-kodi is off or empty (R3)
CONTINUED_KEY = "jellyfin_kodi.continued"
# the empty, enabled jellyfin-kodi was offered to be disabled; forgotten with CONTINUED_KEY's
# reasons except "empty" (R4)
DISABLE_OFFERED_KEY = "jellyfin_kodi.disable_offered"
_OPEN, _CONTINUE = 1, 2         # UiPort.choose: the yes and the custom button


class Onboarding:
    def __init__(self, ui: UiPort, mapping: MappingStore, jfk: Optional[JfkSource],
                 open_jellyfin_kodi: Callable[[], None],
                 disable_jellyfin_kodi: Callable[[], None],
                 text: Callable[[int], str] = strings.get) -> None:
        self._ui = ui
        self._mapping = mapping
        self._jfk = jfk
        self._open = open_jellyfin_kodi
        self._disable = disable_jellyfin_kodi
        self._text = text
        self.handed_over = False        # the last start() sent the user to jellyfin-kodi

    def start(self, first: bool) -> bool:
        """True: go on to the server step. Never raises."""
        self.handed_over = False
        try:
            if first and not self._welcome():
                return False
            return self._check()
        except Exception as exc:        # a check must never block the setup
            _LOG.warning("onboarding skipped: %s %s", type(exc).__name__, exc)
            return True

    def _welcome(self) -> bool:
        answer = self._ui.ask(self._text(strings.WELCOME_HEADING),
                              self._text(strings.WELCOME_TEXT),
                              self._text(strings.CANCEL), self._text(strings.WELCOME_GO),
                              default_yes=True)
        return answer is True

    def _check(self) -> bool:
        if self._jfk is None:
            return True
        if not self._jfk.enabled():
            self._forget(CONTINUED_KEY, DISABLE_OFFERED_KEY)
            return True
        unreadable = False
        try:
            rows = self._jfk.rows()
        except JfkMissing:
            self._forget(CONTINUED_KEY, DISABLE_OFFERED_KEY)
            return True
        except JfkUnreadable as exc:
            _LOG.warning("jellyfin-kodi's mapping not read, check shown anyway: %s", exc)
            rows, unreadable = [], True     # enabled and unreadable: most likely it holds titles
        if not rows and not unreadable:
            self._forget(CONTINUED_KEY)
            self._offer_disable()
            return True
        if not unreadable:
            self._forget(DISABLE_OFFERED_KEY)
        if self._get(CONTINUED_KEY):
            return True
        # three buttons: a dialog closed from outside answers 0 (Kodi's no button), so
        # "continue" must not be that button
        answer = self._ui.choose(self._text(strings.JFK_FOUND_HEADING),
                                 self._text(strings.JFK_FOUND_TEXT),
                                 self._text(strings.CANCEL), self._text(strings.JFK_OPEN),
                                 self._text(strings.JFK_CONTINUE), default_yes=True)
        if answer == _OPEN:
            try:
                self._open()
                self.handed_over = True
            except Exception as exc:
                _LOG.warning("jellyfin-kodi not opened: %s %s", type(exc).__name__, exc)
            return False
        if answer != _CONTINUE:         # cancel, back or closed: nothing is remembered
            return False
        self._set(CONTINUED_KEY)
        return True

    def _offer_disable(self) -> None:
        if self._get(DISABLE_OFFERED_KEY):
            return
        answer = self._ui.yesno(self._text(strings.FOREIGN_JELLYFIN),
                                self._text(strings.JFK_EMPTY_TEXT))
        self._set(DISABLE_OFFERED_KEY)
        if answer:
            self._disable()

    # the meta keys are conveniences: a busy database never stops the setup

    def _get(self, key: str) -> str:
        try:
            return self._mapping.meta_get(key) or ""
        except Exception as exc:
            _LOG.warning("meta %s not read: %s", key, exc)
            return ""

    def _set(self, key: str) -> None:
        try:
            self._mapping.meta_set(key, "1")
        except Exception as exc:
            _LOG.warning("meta %s not written: %s", key, exc)

    def _forget(self, *keys: str) -> None:
        for key in keys:
            try:
                self._mapping.meta_delete(key)
            except Exception as exc:
                _LOG.warning("meta %s not deleted: %s", key, exc)
