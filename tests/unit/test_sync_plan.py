from datetime import datetime, timedelta, timezone

from jellybear.domain.sync_plan import BURST, PAGE_SIZE, SAFETY, batches, diff, since


def test_since_subtracts_five_minutes():
    w = datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc)
    assert SAFETY == timedelta(minutes=5)
    assert since(w) == datetime(2026, 11, 29, 17, 55, tzinfo=timezone.utc)
    assert since(None) is None


def test_diff_added_changed_removed():
    d = diff({"a": "1", "b": "2", "c": "3"}, {"b": "2", "c": "x", "d": "4"})
    assert d.added == {"a"} and d.changed == {"c"} and d.removed == {"d"}


def test_batches_of_100():
    assert [len(b) for b in batches([str(i) for i in range(250)])] == [100, 100, 50]
    assert list(batches([])) == []


def test_constants():
    assert (PAGE_SIZE, BURST) == (150, 200)
