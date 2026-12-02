from datetime import datetime, timedelta, timezone

from jellybear.domain.dates import parse, to_kodi

UTC = timezone.utc


def test_parse_seven_fraction_digits_and_z():
    assert parse("2026-11-29T18:05:01.1234567Z") == datetime(2026, 11, 29, 18, 5, 1, 123456, tzinfo=UTC)


def test_parse_offset_zero():
    assert parse("2026-11-29T18:05:01+00:00") == datetime(2026, 11, 29, 18, 5, 1, tzinfo=UTC)


def test_parse_other_offset_converts_to_utc():
    assert parse("2026-11-29T18:05:01+02:00") == datetime(2026, 11, 29, 16, 5, 1, tzinfo=UTC)


def test_parse_short_fraction():
    assert parse("2026-11-29T18:05:01.5Z") == datetime(2026, 11, 29, 18, 5, 1, 500000, tzinfo=UTC)


def test_parse_no_zone_is_utc():
    assert parse("2026-11-29T18:05:01") == datetime(2026, 11, 29, 18, 5, 1, tzinfo=UTC)


def test_parse_date_only():
    assert parse("2026-11-29") == datetime(2026, 11, 29, tzinfo=UTC)


def test_parse_result_is_utc_aware():
    assert parse("2026-11-29T18:05:01Z").utcoffset() == timedelta(0)


def test_parse_garbage_is_none():
    assert parse("0001-01-01T00:00:00.0000000Z") is None
    assert parse("nope") is None
    assert parse(None) is None
    assert parse("") is None
    assert parse("2026-13-45") is None


def test_to_kodi_format():
    assert to_kodi(datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)) == "2026-01-02 03:04:05"


def test_to_kodi_none():
    assert to_kodi(None) is None


def test_to_kodi_converts_to_utc():
    dt = datetime(2026, 1, 2, 5, 4, 5, tzinfo=timezone(timedelta(hours=2)))
    assert to_kodi(dt) == "2026-01-02 03:04:05"
