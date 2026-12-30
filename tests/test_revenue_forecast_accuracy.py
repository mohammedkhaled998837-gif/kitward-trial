"""Revenue forecast accuracy: rolling-origin backtest, exact cents.

The anchor is Wednesday 2026-03-04, so the current Monday is
2026-03-02. With two origins, a two-week horizon and four history
weeks the origins are Mondays 2026-02-09 and 2026-02-16, targeting
the weeks of Feb 9, Feb 16 and Feb 23. Every figure below is
computed by hand in the seed comments.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import audit_count, insert_charge, seed_fleet
from kitward import quote_followup, revenue_forecast_accuracy
from kitward.errors import ValidationError
from kitward.store import Store

UTC = timezone.utc
ACTOR = "tester"
AS_OF = datetime(2026, 3, 4, 12, 0, tzinfo=UTC)


def _at(month: int, day: int, hour: int = 9) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=UTC)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _reservation(
    store: Store,
    reservation_id: int,
    customer_id: int,
    asset_id: int,
    starts: datetime,
    ends: datetime,
    quoted_cents: int,
    *,
    status: str = "fulfilled",
    confirmed_at: datetime | None = None,
    cancelled_at: datetime | None = None,
    rental: str | None = None,
) -> None:
    """One reservation with audit trail and optional rental, raw SQL.

    ``rental`` is ``"returned"`` or ``"out"``; charges are added by
    the caller with :func:`conftest.insert_charge`.
    """
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "quoted_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                reservation_id,
                customer_id,
                _stamp(starts),
                _stamp(ends),
                status,
                quoted_cents,
                _stamp(starts - timedelta(days=7)),
            ),
        )
        conn.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, 0)",
            (reservation_id, asset_id),
        )
        if confirmed_at is not None:
            conn.execute(
                "INSERT INTO audit_log(actor, action, entity, entity_id, detail, "
                "created_at) VALUES (?, 'reservation.confirmed', 'reservation', ?, '', ?)",
                (ACTOR, reservation_id, _stamp(confirmed_at)),
            )
        if cancelled_at is not None:
            conn.execute(
                "INSERT INTO audit_log(actor, action, entity, entity_id, detail, "
                "created_at) VALUES (?, 'reservation.cancelled', 'reservation', ?, '', ?)",
                (ACTOR, reservation_id, _stamp(cancelled_at)),
            )
        if rental is not None:
            conn.execute(
                "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
                "returned_at, status, deposit_held_cents, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                (
                    reservation_id,
                    reservation_id,
                    _stamp(starts),
                    _stamp(ends),
                    _stamp(ends) if rental == "returned" else None,
                    rental,
                    _stamp(starts),
                ),
            )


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
        store,
        ACTOR,
        customer,
        assets,
        (starts, ends),
        total,
        sent_at=sent_at,
        validity_hours=48,
    )
    return int(quote["id"])


def _seed(store: Store) -> None:
    seed_fleet(store)
    # History quotes, sent inside both origins' four-week history:
    # one converted (sent 8,000, booked 10,000), one lost (12,000).
    # Resolved quoted is 20,000 and the yield is exactly 50 percent.
    _quote(store, "CUST-1", ["SAW-1"], _at(1, 26), _at(1, 27), 8000, _at(1, 20))
    _reservation(store, 1, 1, 4, _at(1, 26), _at(1, 27), 10000, confirmed_at=_at(1, 21))
    lost = _quote(store, "CUST-2", ["DRILL-1"], _at(1, 28), _at(1, 29), 12000, _at(1, 21))
    quote_followup.mark_quote_lost(store, ACTOR, lost, "went elsewhere", at=_at(1, 22))
    # Open at the Feb 9 origin (sent Feb 8, 48-hour validity), expired
    # by Feb 16. Starts in the Feb 16 week at 20,000 quoted.
    _quote(store, "CUST-1", ["GEN-1"], _at(2, 18), _at(2, 20), 20000, _at(2, 8))
    # Baseline week (Feb 2): actual 10,000.
    _reservation(
        store,
        2,
        1,
        1,
        _at(2, 3),
        _at(2, 4),
        10000,
        confirmed_at=_at(1, 30),
        rental="returned",
    )
    insert_charge(store, 2, "rental", 10000, _stamp(_at(2, 3)))
    # Week of Feb 9: committed 20,000 before the origin, actual
    # 18,000 after a 2,000 credit (the 9,999 late charge is not
    # forecast revenue), plus a 5,000 walk-in confirmed Feb 10.
    _reservation(
        store,
        3,
        1,
        1,
        _at(2, 10),
        _at(2, 12),
        20000,
        confirmed_at=_at(2, 6),
        rental="returned",
    )
    insert_charge(store, 3, "rental", 20000, _stamp(_at(2, 10)))
    insert_charge(store, 3, "rental", -2000, _stamp(_at(2, 12)))
    insert_charge(store, 3, "late", 9999, _stamp(_at(2, 12)))
    _reservation(
        store,
        4,
        2,
        3,
        _at(2, 11),
        _at(2, 12),
        5000,
        confirmed_at=_at(2, 10),
        rental="returned",
    )
    insert_charge(store, 4, "rental", 5000, _stamp(_at(2, 11)))
    # Week of Feb 16: 30,000 committed before Feb 9 but cancelled
    # Feb 12, and 10,000 confirmed Feb 15. Actual is 10,000.
    _reservation(
        store,
        5,
        1,
        2,
        _at(2, 17),
        _at(2, 19),
        30000,
        status="cancelled",
        confirmed_at=_at(2, 8),
        cancelled_at=_at(2, 12),
    )
    _reservation(
        store,
        6,
        2,
        3,
        _at(2, 18),
        _at(2, 19),
        10000,
        confirmed_at=_at(2, 15),
        rental="returned",
    )
    insert_charge(store, 6, "rental", 10000, _stamp(_at(2, 18)))
    # Week of Feb 23: nothing known at either origin; a 15,000 hire
    # confirmed Feb 20 is still out, so its actual is provisional.
    _reservation(
        store,
        7,
        1,
        1,
        _at(2, 24),
        _at(2, 26),
        15000,
        status="fulfilled",
        confirmed_at=_at(2, 20),
        rental="out",
    )
    insert_charge(store, 7, "rental", 15000, _stamp(_at(2, 24)))
    # No confirm audit row: invisible to reconstruction, counted.
    _reservation(store, 8, 2, 4, _at(2, 25), _at(2, 26), 7000, status="confirmed")


def _report(store: Store, **kwargs: Any) -> dict[str, Any]:
    kwargs.setdefault("as_of", AS_OF)
    kwargs.setdefault("origins", 2)
    kwargs.setdefault("horizon_weeks", 2)
    kwargs.setdefault("history_weeks", 4)
    return revenue_forecast_accuracy.forecast_accuracy_report(store, **kwargs)


def test_backtest_entries_exact(store: Store) -> None:
    _seed(store)
    report = _report(store)
    assert report["first_origin"] == "2026-02-09T00:00:00Z"
    assert report["last_origin"] == "2026-02-16T00:00:00Z"
    assert report["evaluated_weeks"] == 3
    assert report["unreadable_quote_records"] == 0
    assert report["reservations_without_confirm_audit"] == 1
    entries = report["entries"]
    assert [
        (
            entry["origin"][:10],
            entry["lead_weeks"],
            entry["committed_cents"],
            entry["expected_open_cents"],
            entry["forecast_cents"],
            entry["actual_cents"],
            entry["error_cents"],
        )
        for entry in entries
    ] == [
        # Feb 9 origin, week 1: walk-in and credit missed.
        ("2026-02-09", 1, 20000, 0, 20000, 23000, 3000),
        # Feb 9 origin, week 2: cancelled 30,000 plus 10,000 expected
        # from the open quote at the 50 percent yield.
        ("2026-02-09", 2, 30000, 10000, 40000, 10000, -30000),
        # Feb 16 origin, week 1: cancellation and quote expiry are
        # known now, so the forecast is exact.
        ("2026-02-16", 1, 10000, 0, 10000, 10000, 0),
        # Feb 16 origin, week 2: the 15,000 hire is not yet booked.
        ("2026-02-16", 2, 0, 0, 0, 15000, 15000),
    ]
    # At the Feb 16 origin the expired 20,000 quote has joined the
    # resolved history, so the yield falls to 10,000 / 40,000.
    assert [entry["yield_percent"] for entry in entries] == [50.0, 50.0, 25.0, 25.0]
    assert [entry["baseline_cents"] for entry in entries] == [10000, 23000, 23000, 10000]
    assert [entry["ape_percent"] for entry in entries] == [13.04, 300.0, 0.0, 100.0]
    assert entries[3]["provisional_rentals"] == 1
    assert entries[0]["within_10_percent"] is False
    assert entries[0]["within_25_percent"] is True


def test_backtest_totals_and_leads_exact(store: Store) -> None:
    _seed(store)
    report = _report(store)
    totals = report["totals"]
    assert totals["entries"] == 4
    assert totals["forecast_cents"] == 70000
    assert totals["committed_cents"] == 60000
    assert totals["expected_open_cents"] == 10000
    assert totals["actual_cents"] == 58000
    assert totals["error_cents"] == -12000
    assert totals["bias_cents"] == -3000.0
    assert totals["bias_percent"] == -20.69
    assert totals["mae_cents"] == 12000.0
    assert totals["rmse_cents"] == 16837.46
    assert totals["mape_percent"] == 103.26
    assert totals["smape_percent"] == 83.49
    assert totals["within_10_percent_count"] == 1
    assert totals["within_25_percent_count"] == 2
    assert totals["within_25_percent"] == 50.0
    assert totals["committed_only_mae_cents"] == 9500.0
    assert totals["baseline_mae_cents"] == 11000.0
    assert totals["skill_percent"] == -9.09
    assert totals["band"] == "poor"
    assert totals["provisional_entries"] == 1

    lead_one, lead_two = report["by_lead"]
    assert lead_one["mape_percent"] == 6.52
    assert lead_one["band"] == "excellent"
    assert lead_one["mae_cents"] == 1500.0
    assert lead_one["skill_percent"] == 88.46
    assert lead_two["mape_percent"] == 200.0
    assert lead_two["band"] == "poor"
    assert lead_two["mae_cents"] == 22500.0
    assert lead_two["skill_percent"] == -150.0


def test_limit_caps_entries_only(store: Store) -> None:
    _seed(store)
    report = _report(store, limit=2)
    assert len(report["entries"]) == 2
    assert report["entries_total"] == 4
    assert report["totals"]["forecast_cents"] == 70000
    rows = revenue_forecast_accuracy.forecast_accuracy_rows(report)
    assert [row["forecast_cents"] for row in rows] == [20000, 40000]


def test_empty_store_unrated_and_no_invented_yield(store: Store) -> None:
    report = _report(store)
    assert report["totals"]["entries"] == 4
    assert report["totals"]["forecast_cents"] == 0
    assert report["totals"]["actual_cents"] == 0
    assert report["totals"]["mape_percent"] is None
    assert report["totals"]["smape_percent"] is None
    assert report["totals"]["skill_percent"] is None
    assert report["totals"]["band"] == "unrated"
    assert report["totals"]["unrated_entries"] == 4
    assert all(entry["yield_percent"] is None for entry in report["entries"])


def test_offset_as_of_matches_utc(store: Store) -> None:
    _seed(store)
    shifted = _report(store, as_of="2026-03-04T14:00:00+02:00")
    assert shifted["entries"] == _report(store)["entries"]


def test_report_is_read_only(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    _report(store)
    assert audit_count(store) == before


@pytest.mark.parametrize(
    "kwargs",
    [
        {"origins": 0},
        {"origins": 53},
        {"origins": True},
        {"origins": 10**5000},
        {"horizon_weeks": 0},
        {"horizon_weeks": 13},
        {"history_weeks": 0},
        {"history_weeks": 53},
        {"limit": 0},
        {"limit": 1001},
        {"limit": 10**5000},
    ],
)
def test_counts_are_validated(store: Store, kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValidationError) as raised:
        _report(store, **kwargs)
    assert raised.value.code == "bad_int"


@pytest.mark.parametrize(
    "as_of",
    [
        "2026-03-04T12:00:00.500Z",
        "2026-03-04T12:00:00",
        datetime(2026, 3, 4, 12, 0),
        20260304,
    ],
)
def test_as_of_must_be_a_whole_second_instant(store: Store, as_of: Any) -> None:
    with pytest.raises(ValidationError) as raised:
        _report(store, as_of=as_of)
    assert raised.value.code == "bad_time"


def test_rows_refuse_foreign_report(store: Store) -> None:
    with pytest.raises(ValidationError) as raised:
        revenue_forecast_accuracy.forecast_accuracy_rows({"entries": [{"origin": "x"}]})
    assert raised.value.code == "bad_report"
    with pytest.raises(ValidationError) as raised:
        revenue_forecast_accuracy.forecast_accuracy_rows({})
    assert raised.value.code == "bad_report"
