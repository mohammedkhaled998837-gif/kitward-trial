"""Revenue forecast: committed pipeline plus yield-weighted open quotes.

The anchor is Wednesday 2026-03-04; the horizon starts Monday
2026-03-02 and four history weeks reach back to 2026-02-02. Every
figure in the seeded world is computed by hand in the comments.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import confirm_ok, seed_fleet, set_reservation_status
from kitward import bookings, quote_followup, revenue_forecast
from kitward.errors import ValidationError
from kitward.store import Store

UTC = timezone.utc
ACTOR = "tester"
AS_OF = datetime(2026, 3, 4, 12, 0, tzinfo=UTC)


def _at(month: int, day: int, hour: int = 9) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=UTC)


def _book(
    store: Store,
    customer: str,
    assets: list[str],
    starts: datetime,
    ends: datetime,
    *,
    confirm: bool = True,
) -> int:
    reservation = bookings.create_reservation(store, ACTOR, customer, starts, ends, assets)
    reservation_id = int(reservation["id"])
    if confirm:
        confirm_ok(store, ACTOR, reservation_id)
    return reservation_id


def _quote(
    store: Store,
    customer: str,
    assets: list[str],
    starts: datetime,
    ends: datetime,
    total: int,
    sent_at: datetime,
) -> int:
    quote = quote_followup.record_quote_sent(
        store, ACTOR, customer, assets, (starts, ends), total, sent_at=sent_at
    )
    return int(quote["id"])


def _seed(store: Store) -> None:
    seed_fleet(store)
    # Before the history window: converted, but must not enter the yield.
    _quote(store, "CUST-1", ["SAW-1"], _at(1, 26), _at(1, 27), 2000, _at(1, 20))
    _book(store, "CUST-1", ["SAW-1"], _at(1, 26), _at(1, 27))  # booked 2,500
    # History quotes: one converted (sent 19,000, booked 20,000), one
    # lost (8,000) and one expired (2,500). Resolved quoted is 29,500
    # and the yield is 20,000 / 29,500.
    _quote(store, "CUST-1", ["GEN-1"], _at(2, 9), _at(2, 11), 19000, _at(2, 3))
    _book(store, "CUST-1", ["GEN-1"], _at(2, 9), _at(2, 11))
    lost = _quote(store, "CUST-2", ["DRILL-1"], _at(2, 16), _at(2, 18), 8000, _at(2, 4))
    quote_followup.mark_quote_lost(store, ACTOR, lost, "went elsewhere", at=_at(2, 5))
    _quote(store, "CUST-1", ["SAW-1"], _at(2, 23), _at(2, 24), 2500, _at(2, 5))
    # Committed pipeline. Week 1: DRILL-1 from the horizon Monday
    # itself (4,000) and GEN-1 for two days (20,000). Week 2: GEN-2
    # and DRILL-1 fulfilled for two days (38,000).
    _book(store, "CUST-2", ["DRILL-1"], _at(3, 2, 0), _at(3, 3, 0))
    _book(store, "CUST-1", ["GEN-1"], _at(3, 3), _at(3, 5))
    fulfilled = _book(store, "CUST-1", ["GEN-2", "DRILL-1"], _at(3, 10), _at(3, 12))
    set_reservation_status(store, fulfilled, "fulfilled")
    # Never committed: a draft, a cancelled booking and an expired one.
    _book(store, "CUST-1", ["SAW-1"], _at(3, 10), _at(3, 11), confirm=False)
    cancelled = _book(store, "CUST-2", ["DRILL-1"], _at(3, 17), _at(3, 18))
    bookings.cancel_reservation(store, ACTOR, cancelled)
    expired = _book(store, "CUST-1", ["SAW-1"], _at(3, 17), _at(3, 18), confirm=False)
    set_reservation_status(store, expired, "expired")
    # In progress at the horizon start: SAW-1 out since 27 February,
    # five days at 2,500.
    _book(store, "CUST-1", ["SAW-1"], _at(2, 27), _at(3, 4))
    # Outside the horizon: GEN-1 from 30 March (20,000) and SAW-1
    # starting exactly at the horizon end, 23 March (2,500).
    _book(store, "CUST-1", ["GEN-1"], _at(3, 30), _at(4, 1))
    _book(store, "CUST-2", ["SAW-1"], _at(3, 23), _at(3, 24))
    # Open quotes, all sent 3 March so still valid at the anchor:
    # SAW-1 in week 1 (5,000), GEN-2 in week 3 (30,000), and two
    # starting at or after the horizon end (10,000 and 4,000).
    _quote(store, "CUST-1", ["SAW-1"], _at(3, 5), _at(3, 7), 5000, _at(3, 3))
    _quote(store, "CUST-2", ["GEN-2"], _at(3, 16), _at(3, 18), 30000, _at(3, 3))
    _quote(store, "CUST-1", ["GEN-1"], _at(3, 23), _at(3, 24), 10000, _at(3, 3))
    _quote(store, "CUST-2", ["DRILL-1"], _at(3, 30), _at(3, 31), 4000, _at(3, 3))


def test_weekly_forecast_exact_cents(store: Store) -> None:
    _seed(store)
    report = revenue_forecast.revenue_forecast(store, as_of=AS_OF, horizon_weeks=3, history_weeks=4)
    assert report["as_of"] == "2026-03-04T12:00:00Z"
    assert report["horizon_start"] == "2026-03-02T00:00:00Z"
    assert report["horizon_end"] == "2026-03-23T00:00:00Z"
    assert report["conversion"] == {
        "history_start": "2026-02-02T00:00:00Z",
        "history_end": "2026-03-02T00:00:00Z",
        "sent_count": 3,
        "sent_cents": 29500,
        "converted_count": 1,
        "lost_count": 1,
        "expired_count": 1,
        "open_count": 0,
        "resolved_count": 3,
        "resolved_quoted_cents": 29500,
        "converted_quoted_cents": 19000,
        "booked_cents": 20000,
        "difference_cents": 1000,
        "conversion_rate_percent": 33.33,
        "yield_percent": 67.8,
        "basis": "resolved_quotes",
        "unreadable_records": 0,
    }
    # Expected open revenue at the 20,000/29,500 yield, half-up:
    # week 1 5,000 -> 3,390 and week 3 30,000 -> 20,339.
    assert report["weeks"] == [
        {
            "week_start": "2026-03-02T00:00:00Z",
            "week_end": "2026-03-09T00:00:00Z",
            "committed_count": 2,
            "committed_cents": 24000,
            "open_quote_count": 1,
            "open_quoted_cents": 5000,
            "expected_open_cents": 3390,
            "forecast_cents": 27390,
            "cumulative_forecast_cents": 27390,
        },
        {
            "week_start": "2026-03-09T00:00:00Z",
            "week_end": "2026-03-16T00:00:00Z",
            "committed_count": 1,
            "committed_cents": 38000,
            "open_quote_count": 0,
            "open_quoted_cents": 0,
            "expected_open_cents": 0,
            "forecast_cents": 38000,
            "cumulative_forecast_cents": 65390,
        },
        {
            "week_start": "2026-03-16T00:00:00Z",
            "week_end": "2026-03-23T00:00:00Z",
            "committed_count": 0,
            "committed_cents": 0,
            "open_quote_count": 1,
            "open_quoted_cents": 30000,
            "expected_open_cents": 20339,
            "forecast_cents": 20339,
            "cumulative_forecast_cents": 85729,
        },
    ]
    assert report["totals"] == {
        "committed_count": 3,
        "committed_cents": 62000,
        "open_quote_count": 2,
        "open_quoted_cents": 35000,
        "expected_open_cents": 23729,
        "forecast_cents": 85729,
        "average_weekly_forecast_cents": 28576,
    }
    assert report["in_progress"] == {"committed_count": 1, "committed_cents": 12500}
    assert report["outside_horizon"] == {
        "committed_count": 2,
        "committed_cents": 22500,
        "open_quote_count": 2,
        "open_quoted_cents": 14000,
    }


def test_no_history_means_no_invented_weight(store: Store) -> None:
    seed_fleet(store)
    _quote(store, "CUST-1", ["SAW-1"], _at(3, 5), _at(3, 7), 5000, _at(3, 3))
    report = revenue_forecast.revenue_forecast(store, as_of=AS_OF, horizon_weeks=1)
    conversion = report["conversion"]
    assert conversion["basis"] == "none"
    assert conversion["yield_percent"] is None
    assert conversion["conversion_rate_percent"] is None
    assert report["weeks"][0]["open_quoted_cents"] == 5000
    assert report["weeks"][0]["expected_open_cents"] == 0
    assert report["totals"]["forecast_cents"] == 0


def test_still_open_history_quote_is_excluded_from_yield(store: Store) -> None:
    seed_fleet(store)
    # Sent in the history week, still open at the Monday anchor, and
    # its window starts inside the horizon: pipeline, not history.
    _quote(store, "CUST-1", ["GEN-1"], _at(3, 4), _at(3, 6), 20000, _at(3, 1, 12))
    report = revenue_forecast.revenue_forecast(
        store, as_of=_at(3, 2, 0), horizon_weeks=1, history_weeks=1
    )
    assert report["horizon_start"] == "2026-03-02T00:00:00Z"
    conversion = report["conversion"]
    assert conversion["sent_count"] == 1
    assert conversion["open_count"] == 1
    assert conversion["resolved_count"] == 0
    assert conversion["basis"] == "none"
    assert report["weeks"][0]["open_quote_count"] == 1
    assert report["weeks"][0]["open_quoted_cents"] == 20000
    assert report["weeks"][0]["expected_open_cents"] == 0


def test_yield_above_one_hundred_percent_is_not_capped(store: Store) -> None:
    seed_fleet(store)
    # History: sent 10,000, booked 20,000, so the yield is 200 percent.
    _quote(store, "CUST-1", ["GEN-1"], _at(2, 9), _at(2, 11), 10000, _at(2, 3))
    _book(store, "CUST-1", ["GEN-1"], _at(2, 9), _at(2, 11))
    _quote(store, "CUST-1", ["SAW-1"], _at(3, 5), _at(3, 6), 5000, _at(3, 3))
    report = revenue_forecast.revenue_forecast(store, as_of=AS_OF, horizon_weeks=1, history_weeks=4)
    assert report["conversion"]["conversion_rate_percent"] == 100.0
    assert report["conversion"]["yield_percent"] == 200.0
    assert report["weeks"][0]["expected_open_cents"] == 10000
    assert report["totals"]["forecast_cents"] == 10000


def test_zero_quoted_history_has_rate_but_no_yield(store: Store) -> None:
    seed_fleet(store)
    _quote(store, "CUST-1", ["GEN-1"], _at(2, 9), _at(2, 11), 0, _at(2, 3))
    _book(store, "CUST-1", ["GEN-1"], _at(2, 9), _at(2, 11))
    _quote(store, "CUST-1", ["SAW-1"], _at(3, 5), _at(3, 6), 5000, _at(3, 3))
    report = revenue_forecast.revenue_forecast(store, as_of=AS_OF, horizon_weeks=1, history_weeks=4)
    conversion = report["conversion"]
    assert conversion["resolved_quoted_cents"] == 0
    assert conversion["booked_cents"] == 20000
    assert conversion["conversion_rate_percent"] == 100.0
    assert conversion["yield_percent"] is None
    assert conversion["basis"] == "none"
    assert report["weeks"][0]["expected_open_cents"] == 0


def test_empty_store_zero_filled_and_rows(store: Store) -> None:
    report = revenue_forecast.revenue_forecast(
        store, as_of="2026-03-04T14:00:00+02:00", horizon_weeks=2
    )
    assert report["as_of"] == "2026-03-04T12:00:00Z"
    assert [week["forecast_cents"] for week in report["weeks"]] == [0, 0]
    assert report["totals"]["average_weekly_forecast_cents"] == 0
    assert report["in_progress"] == {"committed_count": 0, "committed_cents": 0}
    rows = revenue_forecast.revenue_forecast_rows(report)
    assert rows == report["weeks"]
    assert rows is not report["weeks"]
    for foreign in ({}, {"weeks": "no"}, {"weeks": [{"week_start": "x"}]}, []):
        with pytest.raises(ValidationError) as caught:
            revenue_forecast.revenue_forecast_rows(foreign)  # type: ignore[arg-type]
        assert caught.value.code == "bad_report"
        assert caught.value.exit_status == 2


def test_unreadable_quote_marker_is_counted_not_guessed(store: Store) -> None:
    seed_fleet(store)
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES (?, 'quote.sent', 'customer', 1, 'not json', '2026-02-03T09:00:00Z')",
            (ACTOR,),
        )
    report = revenue_forecast.revenue_forecast(store, as_of=AS_OF, horizon_weeks=1)
    assert report["conversion"]["unreadable_records"] == 1
    assert report["conversion"]["sent_count"] == 0
    assert report["totals"]["forecast_cents"] == 0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"horizon_weeks": 0},
        {"horizon_weeks": 27},
        {"horizon_weeks": True},
        {"history_weeks": 0},
        {"history_weeks": 53},
        {"history_weeks": 2.5},
    ],
)
def test_week_counts_are_validated(store: Store, kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError) as caught:
        revenue_forecast.revenue_forecast(store, as_of=AS_OF, **kwargs)  # type: ignore[arg-type]
    assert caught.value.code == "bad_int"
    assert caught.value.exit_status == 2


@pytest.mark.parametrize(
    "as_of",
    [datetime(2026, 3, 4, 12, 0), "2026-03-04 12:00", "not a time", 20260304],
)
def test_as_of_must_be_an_aware_instant(store: Store, as_of: object) -> None:
    with pytest.raises(ValidationError) as caught:
        revenue_forecast.revenue_forecast(store, as_of=as_of)  # type: ignore[arg-type]
    assert caught.value.code == "bad_time"
    assert caught.value.exit_status == 2


def test_forecast_is_read_only(store: Store) -> None:
    _seed(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    revenue_forecast.revenue_forecast(store, as_of=AS_OF, horizon_weeks=3, history_weeks=4)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after
    assert before is not None and int(before["n"]) > 0
