from datetime import datetime, timedelta, timezone

import pytest

from jellybear.domain.model import FailedItem, ItemRef

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


def item(tries, ago):
    return FailedItem(ItemRef("c1", "i1"), "Name", "L", "500", tries, last_try=NOW - ago)


@pytest.mark.parametrize("tries,wait", [(1, timedelta(0)), (2, timedelta(minutes=15)),
                                        (3, timedelta(hours=1)), (4, timedelta(hours=6)),
                                        (9, timedelta(hours=6))])
def test_the_retry_waits_longer_with_each_try(tries, wait):
    assert item(tries, wait).retry_due(NOW)
    if wait:
        assert not item(tries, wait - timedelta(seconds=1)).retry_due(NOW)


def test_a_try_without_moment_or_in_the_future_is_due():
    """A clock set back must not hold a failure for months."""
    assert FailedItem(ItemRef("c1", "i1"), "", "", "x", 5).retry_due(NOW)
    assert item(5, -timedelta(days=30)).retry_due(NOW)


def test_the_moment_is_no_part_of_equality():
    assert item(2, timedelta(0)) == FailedItem(ItemRef("c1", "i1"), "Name", "L", "500", 2)
