"""The library picker's marker end to end: Kodi's selected mark means "on" (Browse or Sync),
and the focus stays on the row last clicked, also when clicks come quickly.

Run on one worker at a time (``KDEV_INSTANCE``), seeded with
``tools/kdev_seed.py --add "tester:Movies,Shows=browse,Music=browse"``. Every test clicks a
library round to where it started and leaves through Done, so nothing is stored.
``KDEV_SCREENSHOTS=DIR`` keeps the screenshots.
"""
import time

import pytest

from kdev_helpers import (close_dialogs, dialog_labels, label, pick_in_dialog, wait_for)
from kdev_helpers import _booleans, _labels
from onboarding_helpers import screenshot

pytestmark = pytest.mark.kdev

ROOT = "plugin://plugin.video.jellybear/"
LIBRARIES_ENTRY, DONE = 32164, 32125
LIB_SYNC, LIB_BROWSE = 32127, 32240
ACTIVE = "Window.IsActive(selectdialog)"


def _rows(worker):
    """(labels, marks, focused row) of the open dialog, or None when it is not (yet) a
    populated select dialog."""
    if not _booleans(worker, ACTIVE)[ACTIVE]:
        return None
    info = _labels(worker, "Container(3).NumItems", "Container(3).CurrentItem")
    count = int(info["Container(3).NumItems"] or 0)
    current = int(info["Container(3).CurrentItem"] or 0)
    if not count or not current:
        return None
    marks = _booleans(worker, *["Container(3).ListItemAbsolute(%d).IsSelected" % n
                                for n in range(count)])
    texts = _labels(worker, *["Container(3).ListItemAbsolute(%d).Label" % n
                              for n in range(count)])
    return ([texts["Container(3).ListItemAbsolute(%d).Label" % n] for n in range(count)],
            [bool(marks["Container(3).ListItemAbsolute(%d).IsSelected" % n]) for n in range(count)],
            current - 1)


def _on(worker, row_label):
    """A library row that is on: its mode word is Sync or Browse."""
    return any(row_label.endswith(": " + label(worker, mode)) for mode in (LIB_SYNC, LIB_BROWSE))


def _check(worker, focus):
    """The dialog is up with the marks on the rows that are on, Done unmarked and the
    cursor on ``focus`` (given up to 1 s to settle). The row labels."""
    labels, marks, focused = wait_for(lambda: _rows(worker), 10, "library dialog", interval=0.2)
    deadline = time.monotonic() + 1
    while focused != focus and time.monotonic() < deadline:
        time.sleep(0.1)
        labels, marks, focused = _rows(worker) or (labels, marks, focused)
    assert marks[0] is False, "Done is marked: %r" % (labels,)
    for text, mark in zip(labels[1:], marks[1:]):
        assert mark == _on(worker, text), "mark of %r is %s: %r" % (text, mark, labels)
    assert focused == focus, "focus on row %d, wanted %d: %r" % (focused, focus, labels)
    return labels


def _focus_is(worker, row):
    seen = _rows(worker)
    return seen is not None and seen[2] == row


def _click(worker, row):
    """Move the cursor to ``row`` (when it is not there) and press it."""
    current = wait_for(lambda: _rows(worker), 10, "dialog before click", interval=0.1)[2]
    for _ in range(abs(row - current)):
        worker.rpc("Input.Down" if row > current else "Input.Up")
    wait_for(lambda: _focus_is(worker, row), 5, "row %d focused" % row, interval=0.1)
    worker.rpc("Input.Select")


def _reopened(worker, before, row):
    """Wait until the dialog shows again with another label on ``row`` than ``before``."""
    def shown():
        seen = _rows(worker)
        return seen is not None and seen[0][row] != before
    wait_for(shown, 10, "row %d moved on" % row, interval=0.05)


@pytest.fixture
def picker(worker, kdev):
    """The library dialog of tester, open; closed again afterwards."""
    kdev("builtin", "RunPlugin(%s?action=setup)" % ROOT)
    pick_in_dialog(worker, "(tester)")
    pick_in_dialog(worker, label(worker, LIBRARIES_ENTRY))
    try:
        yield
    finally:
        # Back, level by level: the menus end their run (Dialog.Close would leave the
        # service in the old one and the next open would go nowhere)
        quiet = 0
        for _ in range(20):
            if _booleans(worker, ACTIVE)[ACTIVE]:
                quiet = 0
                worker.rpc("Input.Back")
            else:
                quiet += 1
                if quiet == 3:
                    break
            time.sleep(0.5)
        close_dialogs(kdev, worker)


def _library_row(worker, name):
    wait_for(lambda: _rows(worker), 10, "library dialog", interval=0.2)
    labels = _check(worker, _rows(worker)[2])
    return next(i for i, t in enumerate(labels) if t.startswith(name + ": "))


def test_first_open_marks_what_is_on_and_focuses_done(worker, kdev, picker):
    labels = _check(worker, 0)
    screenshot(worker, kdev, "picker-first-open")


def _round(worker, kdev, name, shot):
    """Click a library three times (a full round of modes): after each click the marks equal
    the libraries that are on and the cursor is on the clicked row."""
    row = _library_row(worker, name)
    first = _check(worker, _rows(worker)[2])
    shots = [1, 2, 3]
    for _ in range(3):
        before = _check(worker, _rows(worker)[2])[row]
        _click(worker, row)
        _reopened(worker, before, row)
        _check(worker, row)
        screenshot(worker, kdev, "%s-%d" % (shot, shots.pop(0)))
    assert _check(worker, row)[row] == first[row]


def test_marks_follow_the_clicks_and_focus_stays_on_the_clicked_row(worker, kdev, picker):
    _round(worker, kdev, "Movies", "picker-movies")
    _round(worker, kdev, "Shows", "picker-shows")       # another row: the cursor follows it


def _quick(worker, row):
    """Row ``row``'s label and the focused row, from one cheap call; None when no dialog."""
    info = _labels(worker, "Container(3).CurrentItem",
                   "Container(3).ListItemAbsolute(%d).Label" % row)
    current = int(info["Container(3).CurrentItem"] or 0)
    return (info["Container(3).ListItemAbsolute(%d).Label" % row], current - 1) if current else None


def test_three_fast_clicks_on_one_row(worker, kdev, picker):
    row = _library_row(worker, "Shows")
    first = _check(worker, 0)
    _click(worker, row)                 # the cursor is on the row; the next ones are presses
    _reopened(worker, first[row], row)
    stamps = []
    for _ in range(2):
        seen = wait_for(lambda: _quick(worker, row), 10, "dialog", interval=0.02)
        wait_for(lambda: _quick(worker, row) == (seen[0], row), 5, "cursor on the row",
                 interval=0.02)
        stamps.append(time.monotonic())
        worker.rpc("Input.Select")
        wait_for(lambda: (_quick(worker, row) or (seen[0],))[0] != seen[0], 10, "row moved on",
                 interval=0.02)
    stamps.append(time.monotonic())
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    print("seconds from click to the next one: %s" % ["%.2f" % g for g in gaps])
    assert all(g < 1.0 for g in gaps), "clicks were not fast: %r" % gaps
    labels = _check(worker, row)        # marks and cursor after the third click
    assert labels[row] == first[row]    # sync, browse, off: three clicks, one round
    screenshot(worker, kdev, "picker-fast-clicks")


def test_done_closes_the_dialog(worker, kdev, picker):
    labels = _check(worker, 0)
    worker.rpc("Input.Select")          # the cursor is on Done
    wait_for(lambda: (_rows(worker) or (None,))[0] != labels, 10, "library dialog closed",
             interval=0.2)
