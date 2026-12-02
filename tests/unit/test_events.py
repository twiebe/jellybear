from datetime import datetime, timezone

from jellybear.domain.events import Change, ChangeKind, coalesce
from jellybear.domain.model import ItemRef, UserData

A = ItemRef("c", "a")
B = ItemRef("c", "b")


def ud(n, played=False):
    return UserData(played, n, 0.0, datetime(2026, 1, 1, tzinfo=timezone.utc), False)


def test_removed_beats_updated_beats_userdata():
    out = coalesce([
        Change(A, ChangeKind.UPDATED), Change(A, ChangeKind.REMOVED), Change(A, ChangeKind.USERDATA, ud(1)),
        Change(B, ChangeKind.USERDATA, ud(1)), Change(B, ChangeKind.UPDATED),
    ])
    assert out[A].kind is ChangeKind.REMOVED
    assert out[B].kind is ChangeKind.UPDATED


def test_latest_user_data_wins():
    out = coalesce([Change(A, ChangeKind.USERDATA, ud(1)), Change(A, ChangeKind.USERDATA, ud(2))])
    assert out[A].user_data.play_count == 2


def test_equal_kinds_later_wins_and_input_may_be_a_generator():
    out = coalesce(c for c in [Change(A, ChangeKind.UPDATED), Change(A, ChangeKind.UPDATED, ud(5))])
    assert out[A].user_data.play_count == 5


def test_updated_after_removed_brings_the_item_back():
    out = coalesce([Change(A, ChangeKind.REMOVED), Change(A, ChangeKind.UPDATED)])
    assert out[A] == Change(A, ChangeKind.UPDATED)


def test_user_data_rides_on_a_higher_change():
    out = coalesce([Change(A, ChangeKind.UPDATED), Change(A, ChangeKind.USERDATA, ud(3))])
    assert out[A] == Change(A, ChangeKind.UPDATED, ud(3))
    out = coalesce([Change(A, ChangeKind.USERDATA, ud(3)), Change(A, ChangeKind.UPDATED)])
    assert out[A] == Change(A, ChangeKind.UPDATED, ud(3))


def test_removed_drops_user_data():
    out = coalesce([Change(A, ChangeKind.USERDATA, ud(3)), Change(A, ChangeKind.REMOVED),
                    Change(A, ChangeKind.USERDATA, ud(4))])
    assert out[A] == Change(A, ChangeKind.REMOVED)
