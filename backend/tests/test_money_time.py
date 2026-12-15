from datetime import date, datetime

import pytest

from app.core.money import MoneyParseError, format_aud, gst_from_inclusive_cents, parse_money_to_cents
from app.core.timeutil import LocalTimeError, local_day_bounds_utc, parse_timestamp


@pytest.mark.parametrize("raw,cents", [("12.50", 1250), ("$1,234.05", 123405), ("-3", -300), ("(4.20)", -420),
                                       ("0.1", 10), ("AUD 7.00", 700), ("", None), (None, None)])
def test_parse_money(raw, cents):
    assert parse_money_to_cents(raw) == cents


def test_money_rejects_floats_and_sub_cent():
    with pytest.raises(MoneyParseError):
        parse_money_to_cents(0.1)
    with pytest.raises(MoneyParseError):
        parse_money_to_cents("1.005")
    assert parse_money_to_cents("1250", unit="cents") == 1250


def test_gst_and_format():
    assert gst_from_inclusive_cents(1100) == 100
    assert gst_from_inclusive_cents(1970) == 179  # 179.09 -> 179
    assert gst_from_inclusive_cents(1650) == 150
    assert sum(parse_money_to_cents(x) for x in ["0.10"] * 10) == 100  # no float drift
    assert format_aud(-123456) == "-$1,234.56"


def test_dst_end_ambiguous_hour():
    # DST ends Sunday 5 April 2026 03:00 AEDT -> 02:00 AEST; 02:30 happens twice
    p = parse_timestamp("2026-04-05 02:30:00", "Australia/Sydney")
    assert p.ambiguous and p.utc == datetime.fromisoformat("2026-04-04T15:30:00+00:00")
    later = parse_timestamp("2026-04-05 02:30:00", "Australia/Sydney", ambiguous="later")
    assert later.utc == datetime.fromisoformat("2026-04-04T16:30:00+00:00")


def test_dst_start_gap_rejected():
    # DST starts Sunday 4 October 2026 02:00 AEST -> 03:00 AEDT; 02:30 never exists
    with pytest.raises(LocalTimeError):
        parse_timestamp("2026-10-04 02:30:00", "Australia/Sydney")


def test_au_date_format_and_offsets():
    p = parse_timestamp("03/03/2026 12:00:00", "Australia/Sydney")  # DD/MM/YYYY, AEDT
    assert p.utc == datetime.fromisoformat("2026-03-03T01:00:00+00:00")
    p = parse_timestamp("2026-07-01T12:00:00+10:00", "Australia/Sydney")
    assert p.utc.hour == 2


def test_local_day_lengths_across_dst():
    s, e = local_day_bounds_utc(date(2026, 4, 5), "Australia/Sydney")
    assert (e - s).total_seconds() == 25 * 3600
    s, e = local_day_bounds_utc(date(2026, 10, 4), "Australia/Sydney")
    assert (e - s).total_seconds() == 23 * 3600
