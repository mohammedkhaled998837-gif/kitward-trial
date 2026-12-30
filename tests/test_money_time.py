from __future__ import annotations

from datetime import timedelta

import pytest

from kitward.errors import ValidationError
from kitward.money import format_money, parse_money, percent_of, split_evenly
from kitward.timeparse import (
    billable_days,
    format_instant,
    late_days,
    overlaps,
    parse_instant,
)


def test_parse_and_format_money_round_trip() -> None:
    assert parse_money("12") == 1200
    assert parse_money("12.5") == 1250
    assert parse_money("-3.25") == -325
    assert format_money(1250) == "12.50"
    assert format_money(-5) == "-0.05"


@pytest.mark.parametrize("bad", ["", "1.234", "1,000.00", "1e3", "abc", ".5", "12."])
def test_parse_money_refuses_ambiguous_amounts(bad: str) -> None:
    with pytest.raises(ValidationError) as raised:
        parse_money(bad)
    assert raised.value.code == "bad_money"
    assert raised.value.exit_status == 2


def test_percent_and_split_are_exact() -> None:
    assert percent_of(1001, 10) == 100
    assert percent_of(1005, 10) == 101
    assert split_evenly(100, 3) == [34, 33, 33]
    assert sum(split_evenly(-100, 3)) == -100


def test_parse_instant_converts_offsets_and_refuses_naive() -> None:
    moment = parse_instant("2026-01-05T11:00:00+02:00")
    assert format_instant(moment) == "2026-01-05T09:00:00Z"
    with pytest.raises(ValidationError):
        parse_instant("2026-01-05T09:00:00")
    with pytest.raises(ValidationError):
        parse_instant("2026-01-05")


def test_overlap_is_half_open() -> None:
    start = parse_instant("2026-01-05T09:00:00Z")
    mid = parse_instant("2026-01-06T09:00:00Z")
    end = parse_instant("2026-01-07T09:00:00Z")
    assert overlaps(start, end, mid, end)
    assert not overlaps(start, mid, mid, end)


def test_billable_and_late_days_respect_grace() -> None:
    start = parse_instant("2026-01-05T09:00:00Z")
    grace = timedelta(hours=2)
    assert billable_days(start, parse_instant("2026-01-06T09:00:00Z"), grace=grace) == 1
    assert billable_days(start, parse_instant("2026-01-06T11:00:00Z"), grace=grace) == 1
    assert billable_days(start, parse_instant("2026-01-06T11:00:01Z"), grace=grace) == 2
    due = parse_instant("2026-01-07T09:00:00Z")
    assert late_days(due, parse_instant("2026-01-07T11:00:00Z"), grace=grace) == 0
    assert late_days(due, parse_instant("2026-01-08T10:00:00Z"), grace=grace) == 1
    assert late_days(due, parse_instant("2026-01-09T12:00:00Z"), grace=grace) == 3
