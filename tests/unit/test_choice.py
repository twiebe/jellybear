from jellybear.domain.choice import blocked_by, can_choose
from jellybear.domain.model import LibraryChoice, Mode


def test_a_library_is_chosen_once_per_server():
    held = [LibraryChoice("s1", "lib", "c1", Mode.SYNC)]
    assert not can_choose(held, "s1", "lib", "c2")
    assert blocked_by(held, "s1", "lib", "c2") == "c1"


def test_browse_also_holds_a_library():
    held = [LibraryChoice("s1", "lib", "c1", Mode.BROWSE)]
    assert not can_choose(held, "s1", "lib", "c2")


def test_off_does_not_hold_a_library():
    held = [LibraryChoice("s1", "lib", "c1", Mode.OFF)]
    assert can_choose(held, "s1", "lib", "c2")
    assert blocked_by(held, "s1", "lib", "c2") is None


def test_other_server_same_library_id_is_free():
    assert can_choose([LibraryChoice("s1", "lib", "c1", Mode.SYNC)], "s2", "lib", "c3")


def test_other_library_is_free():
    assert can_choose([LibraryChoice("s1", "lib", "c1", Mode.SYNC)], "s1", "other", "c2")


def test_own_choice_can_be_changed():
    held = [LibraryChoice("s1", "lib", "c1", Mode.SYNC)]
    assert can_choose(held, "s1", "lib", "c1")
    assert blocked_by(held, "s1", "lib", "c1") is None
