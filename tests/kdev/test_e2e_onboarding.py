"""The setup's welcome and jellyfin-kodi check end to end in a kodi-dev worker.

    KDEV_INSTANCE=jellybear-2 .venv/bin/pytest -m kdev tests/kdev/test_e2e_onboarding.py -v

The worker carries jellyfin-kodi signed in from the pool template. The module saves the
worker's DBs and jellyfin-kodi's state, seeds Jellybear with no connection, and puts all of
it back at the end. ``KDEV_SCREENSHOTS=DIR`` keeps a copy of each screenshot there. Run the
tests in file order, on one worker at a time; only on jellybear-2 and jellybear22-2.
"""
import subprocess
import time

import pytest

from conftest import INSTANCE
from jellybear import strings
from kdev_helpers import (_booleans, close_dialogs, dialog_labels, jellybear_db, label,
                          wait_for)
from migration_helpers import never_active
from onboarding_helpers import (CONTINUED_KEY, CUSTOM, DISABLE_OFFERED_KEY, NO, OPEN_ROOT, YES,
                                empty_jfk_mapping, heading, jfk_enabled, jfk_library_names,
                                meta, press, restart, restore_state, save_state,
                                screenshot, set_jfk_enabled, start_fresh, stored_connections,
                                text, wait_dialog)

WORKERS = ("jellybear-2", "jellybear22-2", "jellybear-0", "jellybear22-0")      # this step's own workers
# the module reseeds the worker and restarts its Kodi: only on those
pytestmark = [pytest.mark.kdev, pytest.mark.skipif(
    INSTANCE not in WORKERS,
    reason="KDEV_INSTANCE=%s: run on %s" % (INSTANCE, " or ".join(WORKERS)))]


@pytest.fixture(scope="module")
def fresh(worker, kdev, tmp_path_factory):
    """No Jellybear connection, jellyfin-kodi off; the worker's state back afterwards."""
    folder = str(tmp_path_factory.mktemp("before"))
    saved = save_state(worker, folder)
    try:
        start_fresh(worker, kdev, jfk_on=False)
    except BaseException:       # the shared worker must not stay without its connection
        restore_state(worker, kdev, folder, saved)
        raise
    yield
    close_dialogs(kdev, worker)
    restore_state(worker, kdev, folder, saved)


@pytest.fixture
def closed(worker, kdev):
    yield
    close_dialogs(kdev, worker)


def _open_root(worker, kdev) -> None:
    close_dialogs(kdev, worker)
    kdev("builtin", OPEN_ROOT)
    wait_dialog(worker, label(worker, strings.WELCOME_HEADING))


def _to_check(worker, kdev) -> None:
    """The welcome answered "Set up": the jellyfin-kodi check opens."""
    _open_root(worker, kdev)
    press(worker, kdev, YES)
    wait_dialog(worker, label(worker, strings.JFK_FOUND_HEADING))


def _server_step(worker) -> str:
    """The setup's server step is open: the found servers or the address input."""
    select, keyboard = "Window.IsActive(selectdialog)", "Window.IsActive(virtualkeyboard)"

    def which():
        found = _booleans(worker, select, keyboard)
        if found[select] and heading(worker) == label(worker, strings.SERVER_HEADING):
            return "select"
        return "keyboard" if found[keyboard] else ""
    return wait_for(which, 30, "server step", interval=0.5)


def test_fresh_profile_shows_welcome(worker, kdev, fresh, closed):
    assert not jfk_enabled(worker)
    _open_root(worker, kdev)
    assert text(worker) == label(worker, strings.WELCOME_TEXT)
    focus = "Control.HasFocus(%d)" % YES
    wait_for(lambda: _booleans(worker, focus)[focus], 5, "focus on Set up", interval=0.3)
    screenshot(worker, kdev, "welcome")

    press(worker, kdev, NO)
    # off: no check; cancelled: no server step
    assert never_active(worker, "yesnodialog") and never_active(worker, "selectdialog")
    assert never_active(worker, "virtualkeyboard", 0.5)
    assert stored_connections(worker) == 0


def test_check_shown_when_jellyfin_kodi_holds_rows(worker, kdev, fresh, closed):
    # on from Kodi's start: switched on at run time, its service's start-up can swallow
    # the click on the welcome
    restart(worker, kdev, lambda: set_jfk_enabled(worker, True))
    assert jfk_enabled(worker)
    _to_check(worker, kdev)
    assert text(worker) == label(worker, strings.JFK_FOUND_TEXT)
    focus = "Control.HasFocus(%d)" % YES
    assert _booleans(worker, focus)[focus], "focus on Open Jellyfin for Kodi"
    buttons = {YES: strings.JFK_OPEN, CUSTOM: strings.JFK_CONTINUE, NO: strings.CANCEL}
    labels = worker.rpc("XBMC.GetInfoLabels", {"labels": [
        "Control.GetLabel(%d)" % b for b in buttons]})
    assert {b: labels["Control.GetLabel(%d)" % b] for b in buttons} == {
        b: label(worker, sid) for b, sid in buttons.items()}
    screenshot(worker, kdev, "check")

    worker.rpc("Input.Back")        # none: the setup ends, nothing is remembered
    assert never_active(worker, "selectdialog")
    assert not meta(worker, CONTINUED_KEY)


def test_check_closed_from_outside_remembers_nothing(worker, kdev, fresh, closed):
    # Kodi answers a forced close with the no button (0): that is "Cancel", not "Continue"
    _to_check(worker, kdev)
    kdev("builtin", "Dialog.Close(all,true)")
    assert never_active(worker, "selectdialog", 5)
    assert never_active(worker, "virtualkeyboard", 0.5)
    assert not meta(worker, CONTINUED_KEY)
    assert stored_connections(worker) == 0


def test_continue_leads_into_setup(worker, kdev, fresh, closed):
    _to_check(worker, kdev)
    press(worker, kdev, CUSTOM)
    print("\nserver step: %s" % _server_step(worker))
    assert meta(worker, CONTINUED_KEY) == "1"
    assert stored_connections(worker) == 0


def test_open_runs_removelibs(worker, kdev, fresh, closed):
    # "Continue anyway" of the test before is remembered: forgotten while Kodi is down
    restart(worker, kdev, lambda: _forget(worker, CONTINUED_KEY))
    wanted = jfk_library_names(worker)
    assert wanted
    _to_check(worker, kdev)
    press(worker, kdev, YES)
    # jellyfin-kodi's own multi-select of its synced libraries, "All" first
    labels = wait_for(lambda: dialog_labels(worker), 30, "jellyfin-kodi's library select")
    print("\njellyfin-kodi's select: %s" % labels)
    assert set(wanted) <= set(labels)
    worker.rpc("Input.Back")        # never confirm: that would remove its libraries
    select = "Window.IsActive(selectdialog)"
    wait_for(lambda: not _booleans(worker, select)[select], 10, "select closed")
    assert stored_connections(worker) == 0
    assert not meta(worker, CONTINUED_KEY)


def test_empty_mapping_offers_disable(worker, kdev, fresh, closed):
    def edit():
        empty_jfk_mapping(worker)
        set_jfk_enabled(worker, True)
        _forget(worker, CONTINUED_KEY, DISABLE_OFFERED_KEY)
    restart(worker, kdev, edit)
    assert jfk_enabled(worker)
    _open_root(worker, kdev)
    press(worker, kdev, YES)
    wait_dialog(worker, label(worker, strings.FOREIGN_JELLYFIN))
    assert text(worker) == label(worker, strings.JFK_EMPTY_TEXT)
    press(worker, kdev, YES)
    wait_for(lambda: not jfk_enabled(worker), 10, "jellyfin-kodi off")
    assert meta(worker, DISABLE_OFFERED_KEY) == "1"
    print("\nserver step: %s" % _server_step(worker))
    time.sleep(10)
    assert worker.rpc("JSONRPC.Ping") == "pong"
    running = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}",
                              "kodi-dev-%s-kodi-1" % worker.name], stdout=subprocess.PIPE,
                             text=True, check=True).stdout.strip()
    assert running == "true"


def _forget(worker, *keys) -> None:
    for key in keys:
        jellybear_db(worker, "DELETE FROM meta WHERE key=?", (key,))
