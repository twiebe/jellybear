import sqlite3

from fakes import FakeJfkSource, FakeUi
from jellybear import strings
from jellybear.adapters.mapping.store import SqliteMappingStore
from jellybear.app.onboarding import CONTINUED_KEY, DISABLE_OFFERED_KEY, Onboarding
from jellybear.domain.jellyfin_kodi import JfkRow
from po import lookup

DE = lookup("de_de")
ROWS = [JfkRow("j1", "movie", 1, 1, 1, None)]
BACK, CANCEL, OPEN, CONTINUE = -1, 0, 1, 2      # Kodi's yesnocustom results


class Rig:
    def __init__(self, rows=ROWS, jfk="fake"):
        self.ui = FakeUi()
        self.mapping = SqliteMappingStore(":memory:")
        self.jfk = FakeJfkSource(rows) if jfk == "fake" else jfk
        self.opened = 0
        self.disabled = 0
        self.onb = Onboarding(self.ui, self.mapping, self.jfk, self.open, self.disable, text=DE)

    def open(self):
        self.opened += 1

    def disable(self):
        self.disabled += 1


def test_welcome_first_then_server_step():
    r = Rig(rows=[])
    r.jfk.on = False
    r.ui.asks.append(True)

    assert r.onb.start(first=True) is True

    (_, heading, text, no, yes, default_yes), = r.ui.of("ask")
    assert heading == DE(strings.WELCOME_HEADING) and text == DE(strings.WELCOME_TEXT)
    assert (no, yes) == (DE(strings.CANCEL), DE(strings.WELCOME_GO))
    assert default_yes is True


def test_welcome_cancel_or_back_ends_setup():
    for answer in (False, None):
        r = Rig()
        r.ui.asks.append(answer)
        assert r.onb.start(first=True) is False
        assert r.jfk.reads == [] and len(r.ui.of("ask")) == 1


def test_no_welcome_when_a_connection_exists():
    r = Rig(rows=[])
    r.jfk.on = False
    assert r.onb.start(first=False) is True
    assert r.ui.calls == []


def test_check_shown_when_enabled_with_rows():
    r = Rig()
    r.ui.chooses.append(CONTINUE)
    r.onb.start(first=False)
    assert r.ui.of("choose") == [("choose", DE(strings.JFK_FOUND_HEADING),
                                  DE(strings.JFK_FOUND_TEXT), DE(strings.CANCEL),
                                  DE(strings.JFK_OPEN), DE(strings.JFK_CONTINUE), True)]


def test_open_runs_removelibs_and_ends_setup():
    r = Rig()
    r.ui.chooses.append(OPEN)
    assert r.onb.start(first=False) is False
    assert r.opened == 1
    assert r.onb.handed_over is True
    assert r.mapping.meta_get(CONTINUED_KEY) is None


def test_continue_goes_on_and_is_remembered():
    r = Rig()
    r.ui.chooses.append(CONTINUE)
    assert r.onb.start(first=False) is True
    assert r.mapping.meta_get(CONTINUED_KEY) == "1"
    assert r.onb.start(first=False) is True
    assert len(r.ui.of("choose")) == 1


def test_back_cancel_or_a_forced_close_of_the_check_ends_setup_without_remembering():
    # Kodi answers a dialog closed from outside (Dialog.Close) with 0, the no button
    for answer in (BACK, CANCEL, None):
        r = Rig()
        if answer is not None:
            r.ui.chooses.append(answer)
        assert r.onb.start(first=False) is False
        assert r.opened == 0 and r.onb.handed_over is False
        assert r.mapping.meta_get(CONTINUED_KEY) is None


def test_check_skipped_when_disabled_or_uninstalled():
    r = Rig()
    r.mapping.meta_set(CONTINUED_KEY, "1")
    r.mapping.meta_set(DISABLE_OFFERED_KEY, "1")
    r.jfk.on = False
    assert r.onb.start(first=False) is True
    assert r.ui.calls == []
    assert r.mapping.meta_get(CONTINUED_KEY) is None
    assert r.mapping.meta_get(DISABLE_OFFERED_KEY) is None


def test_remembered_answer_returns_after_jellyfin_kodi_was_empty():
    r = Rig()
    r.mapping.meta_set(CONTINUED_KEY, "1")
    assert r.onb.start(first=False) is True
    assert r.ui.calls == []
    r.jfk.row_list = []
    r.ui.yesnos.append(False)
    r.onb.start(first=False)
    assert r.mapping.meta_get(CONTINUED_KEY) is None
    r.jfk.row_list = list(ROWS)
    r.ui.chooses.append(CONTINUE)
    r.onb.start(first=False)
    assert len(r.ui.of("choose")) == 1


def test_empty_mapping_offers_disable_once():
    r = Rig(rows=[])
    r.ui.yesnos.append(True)
    assert r.onb.start(first=False) is True
    (_, heading, text, _), = r.ui.of("yesno")
    assert heading == DE(strings.FOREIGN_JELLYFIN) and text == DE(strings.JFK_EMPTY_TEXT)
    assert r.disabled == 1
    assert r.onb.start(first=False) is True
    assert len(r.ui.of("yesno")) == 1 and r.disabled == 1


def test_empty_mapping_declined_goes_on_and_is_not_asked_again():
    r = Rig(rows=[])
    r.ui.yesnos.append(False)
    assert r.onb.start(first=False) is True
    assert r.onb.start(first=False) is True
    assert r.disabled == 0 and len(r.ui.of("yesno")) == 1


def test_disable_offer_returns_once_jellyfin_kodi_holds_rows_again():
    r = Rig(rows=[])
    r.ui.yesnos.append(False)
    r.onb.start(first=False)
    r.jfk.row_list = list(ROWS)
    r.ui.chooses.append(CONTINUE)
    r.onb.start(first=False)
    assert r.mapping.meta_get(DISABLE_OFFERED_KEY) is None


def test_no_jellyfin_db_skips_silently():
    r = Rig()
    r.jfk.missing = True
    assert r.onb.start(first=False) is True
    assert r.ui.calls == [] and r.disabled == 0


def test_unreadable_mapping_shows_the_check():
    r = Rig()
    r.jfk.unreadable = True
    r.mapping.meta_set(DISABLE_OFFERED_KEY, "1")
    r.ui.chooses.append(CONTINUE)

    assert r.onb.start(first=False) is True

    assert len(r.ui.of("choose")) == 1
    assert r.mapping.meta_get(CONTINUED_KEY) == "1"
    assert r.mapping.meta_get(DISABLE_OFFERED_KEY) == "1"      # nothing forgotten


def test_unreadable_mapping_honours_a_remembered_continue():
    r = Rig()
    r.jfk.unreadable = True
    r.mapping.meta_set(CONTINUED_KEY, "1")

    assert r.onb.start(first=False) is True
    assert r.ui.calls == []


def test_unreadable_mapping_is_not_offered_the_disable():
    r = Rig()
    r.jfk.unreadable = True
    r.ui.chooses.append(CONTINUE)
    r.onb.start(first=False)
    assert r.ui.of("yesno") == [] and r.disabled == 0


def test_open_that_raises_ends_setup_and_logs():
    r = Rig()
    r.ui.chooses.append(OPEN)

    def boom():
        raise RuntimeError("no builtin")
    r.onb._open = boom

    assert r.onb.start(first=False) is False
    assert r.onb.handed_over is False


def _busy(r):
    def busy(*args):
        raise sqlite3.OperationalError("database is locked")
    r.mapping.meta_get = r.mapping.meta_set = r.mapping.meta_delete = busy


def test_busy_jellybear_db_does_not_stop_setup():
    r = Rig()
    _busy(r)
    r.ui.chooses.append(CONTINUE)

    assert r.onb.start(first=False) is True
    assert len(r.ui.of("choose")) == 1         # the check was still asked


def test_busy_jellybear_db_still_asks_the_open_question():
    r = Rig()
    _busy(r)
    r.ui.chooses.append(OPEN)

    assert r.onb.start(first=False) is False
    assert r.opened == 1


def test_busy_jellybear_db_still_offers_the_disable():
    r = Rig(rows=[])
    _busy(r)
    r.ui.yesnos.append(True)

    assert r.onb.start(first=False) is True
    assert len(r.ui.of("yesno")) == 1 and r.disabled == 1


def test_unexpected_error_goes_on():
    r = Rig()

    def boom():
        raise RuntimeError("x")
    r.jfk.enabled = boom
    assert r.onb.start(first=False) is True


def test_without_jfk_source_only_the_welcome():
    r = Rig(jfk=None)
    r.ui.asks.append(True)
    assert r.onb.start(first=True) is True
    assert len(r.ui.calls) == 1
    assert r.onb.start(first=False) is True
    assert len(r.ui.calls) == 1
