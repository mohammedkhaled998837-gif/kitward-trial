"""Rate-change impact measured exactly on a seeded before/after world."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import (
    ensure_depot_category,
    insert_asset,
    insert_customer,
    insert_reservation,
    raises_code,
)
from kitward import price_elasticity, price_history
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.store import Store

UTC = timezone.utc
CHANGE_AT = "2026-03-01T00:00:00Z"
AS_OF = "2026-03-29T00:00:00Z"


def _rental_with_charge(
    store: Store,
    reservation_id: int,
    *,
    checked_out_at: str,
    due_at: str,
    amount_cents: int,
    kind: str = "rental",
) -> None:
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, created_at) VALUES (?, ?, ?, ?, 'returned', ?)",
        (reservation_id, checked_out_at, due_at, due_at, checked_out_at),
    )
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, ?, ?, ?)",
        (int(cursor.lastrowid or 0), kind, amount_cents, checked_out_at),
    )


def _hire(
    store: Store,
    customer_id: int,
    asset_id: int,
    rate: int,
    starts_at: str,
    ends_at: str,
    charge_cents: int,
    *,
    status: str = "confirmed",
) -> int:
    reservation_id = insert_reservation(
        store,
        customer_id,
        [(asset_id, rate)],
        starts_at=starts_at,
        ends_at=ends_at,
        status=status,
        quoted_cents=charge_cents,
    )
    if status in ("confirmed", "fulfilled"):
        _rental_with_charge(
            store,
            reservation_id,
            checked_out_at=starts_at,
            due_at=ends_at,
            amount_cents=charge_cents,
        )
    return reservation_id


@pytest.fixture()
def world(store: Store) -> Store:
    """GEN-1 raised 25 percent, SAW-1 cut 20 percent, both 1 March.

    With a 28-day window the before side is February and the after
    side is 1-29 March. GEN-1 is booked 14 of 28 days before and 7
    of 28 after; SAW-1 is booked 7 before and 14 after.
    """
    depot_id, category_id = ensure_depot_category(store)
    customer_id = insert_customer(store, "CUST-1")
    gen_id = insert_asset(store, "GEN-1", depot_id, category_id, daily_rate_cents=10000)
    saw_id = insert_asset(store, "SAW-1", depot_id, category_id, daily_rate_cents=10000)
    with store.transaction():
        _hire(
            store,
            customer_id,
            gen_id,
            10000,
            "2026-02-01T00:00:00Z",
            "2026-02-15T00:00:00Z",
            140000,
        )
        _hire(
            store,
            customer_id,
            gen_id,
            12500,
            "2026-03-01T00:00:00Z",
            "2026-03-08T00:00:00Z",
            87500,
        )
        # A draft and a cancellation inside the after window hold
        # nothing and must not move utilisation.
        _hire(
            store,
            customer_id,
            gen_id,
            12500,
            "2026-03-10T00:00:00Z",
            "2026-03-24T00:00:00Z",
            175000,
            status="draft",
        )
        _hire(
            store,
            customer_id,
            gen_id,
            12500,
            "2026-03-10T00:00:00Z",
            "2026-03-24T00:00:00Z",
            175000,
            status="cancelled",
        )
        _hire(
            store,
            customer_id,
            saw_id,
            10000,
            "2026-02-01T00:00:00Z",
            "2026-02-08T00:00:00Z",
            70000,
        )
        _hire(
            store,
            customer_id,
            saw_id,
            8000,
            "2026-03-01T00:00:00Z",
            "2026-03-15T00:00:00Z",
            112000,
        )
    price_history.record_rate_change(store, "tester", "GEN-1", 12500, "spring demand", at=CHANGE_AT)
    price_history.record_rate_change(store, "tester", "SAW-1", 8000, "quiet fleet", at=CHANGE_AT)
    return store


def test_price_rise_impact_is_exact(world: Store) -> None:
    report = price_elasticity.rate_change_impact(world, "GEN-1", window_days=28, as_of=AS_OF)
    assert report["excluded_asset_codes"] == []
    (entry,) = report["changes"]
    assert entry["old_daily_rate_cents"] == 10000
    assert entry["new_daily_rate_cents"] == 12500
    assert entry["direction"] == "increase"
    assert entry["price_change_percent"] == 25.0
    before, after = entry["before"], entry["after"]
    assert before["starts_at"] == "2026-02-01T00:00:00Z"
    assert before["ends_at"] == CHANGE_AT
    assert before["complete"] is True and after["complete"] is True
    assert before["window_seconds"] == 28 * 86400
    assert before["booked_seconds"] == 14 * 86400
    assert before["utilization_percent"] == 50.0
    assert after["booked_seconds"] == 7 * 86400
    assert after["utilization_percent"] == 25.0
    assert before["bookings_started"] == 1
    assert after["bookings_started"] == 1
    assert before["revenue_cents"] == 140000
    assert after["revenue_cents"] == 87500
    assert before["rental_revenue_cents"] == 140000
    assert before["revenue_per_booked_day_cents"] == 10000.0
    assert after["revenue_per_booked_day_cents"] == 12500.0
    assert entry["utilization_change_percentage_points"] == -25.0
    assert entry["utilization_change_percent"] == -50.0
    assert entry["revenue_change_cents"] == -52500
    assert entry["revenue_change_percent"] == -37.5
    # -50 percent demand over +25 percent price.
    assert entry["elasticity"] == -2.0
    assert entry["classification"] == "elastic"
    assert entry["insufficient_reasons"] == []


def test_price_cut_and_fleet_summary(world: Store) -> None:
    report = price_elasticity.elasticity_report(world, window_days=28, as_of=AS_OF)
    assert [e["asset_code"] for e in report["changes"]] == ["GEN-1", "SAW-1"]
    saw = report["changes"][1]
    assert saw["direction"] == "decrease"
    assert saw["price_change_percent"] == -20.0
    assert saw["before"]["utilization_percent"] == 25.0
    assert saw["after"]["utilization_percent"] == 50.0
    assert saw["utilization_change_percent"] == 100.0
    assert saw["revenue_change_cents"] == 42000
    assert saw["revenue_change_percent"] == 60.0
    assert saw["elasticity"] == -5.0
    summary = report["summary"]
    assert summary["change_count"] == 2
    assert summary["asset_count"] == 2
    assert summary["increase_count"] == 1
    assert summary["decrease_count"] == 1
    assert summary["measured_count"] == 2
    assert summary["mean_elasticity"] == -3.5
    assert summary["classifications"] == {"elastic": 2}
    assert summary["revenue_before_cents"] == 210000
    assert summary["revenue_after_cents"] == 199500
    assert summary["revenue_change_cents"] == -10500
    rows = price_elasticity.elasticity_rows(report)
    assert rows[0]["asset_code"] == "GEN-1"
    assert rows[0]["before_utilization_percent"] == 50.0
    assert rows[0]["elasticity"] == -2.0
    assert rows[1]["classification"] == "elastic"


def test_change_id_selects_one_change(world: Store) -> None:
    full = price_elasticity.rate_change_impact(world, "GEN-1", window_days=28, as_of=AS_OF)
    change_id = full["changes"][0]["change_id"]
    selected = price_elasticity.rate_change_impact(
        world, "GEN-1", change_id=change_id, window_days=28, as_of=AS_OF
    )
    assert [e["change_id"] for e in selected["changes"]] == [change_id]
    with raises_code(NotFoundError, "rate_change_not_found"):
        price_elasticity.rate_change_impact(
            world, "GEN-1", change_id=change_id + 100, window_days=28, as_of=AS_OF
        )


def test_neighbouring_changes_clip_windows(store: Store) -> None:
    depot_id, category_id = ensure_depot_category(store)
    customer_id = insert_customer(store, "CUST-1")
    asset_id = insert_asset(store, "GEN-1", depot_id, category_id, daily_rate_cents=10000)
    with store.transaction():
        # Booked solidly across both changes; overlapping lines merge.
        _hire(
            store,
            customer_id,
            asset_id,
            10000,
            "2026-02-20T00:00:00Z",
            "2026-03-20T00:00:00Z",
            280000,
        )
        _hire(
            store,
            customer_id,
            asset_id,
            10000,
            "2026-03-05T00:00:00Z",
            "2026-03-12T00:00:00Z",
            70000,
        )
    price_history.record_rate_change(
        store, "tester", "GEN-1", 11000, "first", at="2026-03-01T00:00:00Z"
    )
    price_history.record_rate_change(
        store, "tester", "GEN-1", 12100, "second", at="2026-03-11T00:00:00Z"
    )
    report = price_elasticity.rate_change_impact(
        store, "GEN-1", window_days=30, as_of="2026-04-10T00:00:00Z"
    )
    first, second = report["changes"]
    # The first after window stops at the second change, ten days in.
    assert first["after"]["ends_at"] == "2026-03-11T00:00:00Z"
    assert first["after"]["window_seconds"] == 10 * 86400
    assert first["after"]["complete"] is False
    assert first["after"]["utilization_percent"] == 100.0
    assert first["after"]["bookings_started"] == 1
    # The second before window starts at the first change.
    assert second["before"]["starts_at"] == "2026-03-01T00:00:00Z"
    assert second["before"]["complete"] is False
    assert second["before"]["utilization_percent"] == 100.0
    assert second["after"]["complete"] is True
    # The first before window is 30 days with 9 booked (30 percent);
    # utilisation then rose to 100 percent despite the price rise:
    # +233.33 percent demand over +10 percent price.
    assert first["before"]["utilization_percent"] == 30.0
    assert first["utilization_change_percent"] == 233.33
    assert first["elasticity"] == 23.33
    assert first["classification"] == "perverse"
    # The second change saw utilisation fall from 100 percent over
    # its clipped before window to 9 of 30 days after.
    assert second["after"]["utilization_percent"] == 30.0
    assert second["elasticity"] == -7.0
    assert second["classification"] == "elastic"


def test_insufficient_data_is_named_not_invented(store: Store) -> None:
    depot_id, category_id = ensure_depot_category(store)
    insert_customer(store, "CUST-1")
    insert_asset(store, "IDLE-1", depot_id, category_id, daily_rate_cents=10000)
    insert_asset(store, "FREE-1", depot_id, category_id, daily_rate_cents=0)
    price_history.record_rate_change(store, "tester", "IDLE-1", 12000, "test", at=CHANGE_AT)
    price_history.record_rate_change(
        store, "tester", "FREE-1", 5000, "start charging", at=CHANGE_AT
    )
    report = price_elasticity.elasticity_report(store, window_days=28, as_of=CHANGE_AT)
    by_code = {e["asset_code"]: e for e in report["changes"]}
    idle = by_code["IDLE-1"]
    assert idle["after"]["window_seconds"] == 0
    assert idle["after"]["utilization_percent"] is None
    assert idle["elasticity"] is None
    assert idle["classification"] == "insufficient_data"
    assert idle["insufficient_reasons"] == [
        "after_window_empty",
        "zero_before_utilization",
    ]
    assert idle["revenue_change_percent"] is None
    free = by_code["FREE-1"]
    assert free["price_change_percent"] is None
    assert "zero_old_rate" in free["insufficient_reasons"]
    assert report["summary"]["measured_count"] == 0
    assert report["summary"]["mean_elasticity"] is None


def test_multi_line_charge_split_reconciles(store: Store) -> None:
    depot_id, category_id = ensure_depot_category(store)
    customer_id = insert_customer(store, "CUST-1")
    first_id = insert_asset(store, "AAA-1", depot_id, category_id, daily_rate_cents=10000)
    second_id = insert_asset(store, "BBB-1", depot_id, category_id, daily_rate_cents=10000)
    with store.transaction():
        reservation_id = insert_reservation(
            store,
            customer_id,
            [(first_id, 10000), (second_id, 10000)],
            starts_at="2026-02-01T00:00:00Z",
            ends_at="2026-02-08T00:00:00Z",
            quoted_cents=10001,
        )
        # Odd cents: the remainder cent lands on the first line,
        # exactly as the depot revenue report splits it.
        _rental_with_charge(
            store,
            reservation_id,
            checked_out_at="2026-02-01T00:00:00Z",
            due_at="2026-02-08T00:00:00Z",
            amount_cents=10001,
        )
    price_history.record_rate_change(store, "tester", "AAA-1", 11000, "rise", at=CHANGE_AT)
    price_history.record_rate_change(store, "tester", "BBB-1", 11000, "rise", at=CHANGE_AT)
    report = price_elasticity.elasticity_report(store, window_days=28, as_of=AS_OF)
    by_code = {e["asset_code"]: e for e in report["changes"]}
    assert by_code["AAA-1"]["before"]["revenue_cents"] == 5001
    assert by_code["BBB-1"]["before"]["revenue_cents"] == 5000
    assert report["summary"]["revenue_before_cents"] == 10001


def test_drifted_history_excluded_and_refused(store: Store) -> None:
    depot_id, category_id = ensure_depot_category(store)
    insert_asset(store, "GEN-1", depot_id, category_id, daily_rate_cents=10000)
    price_history.record_rate_change(store, "tester", "GEN-1", 11000, "rise", at=CHANGE_AT)
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET daily_rate_cents = 9999 WHERE code = 'GEN-1'")
    report = price_elasticity.elasticity_report(store, window_days=28, as_of=AS_OF)
    assert report["changes"] == []
    assert report["excluded_asset_codes"] == ["GEN-1"]
    with raises_code(StateError, "rate_history_corrupt"):
        price_elasticity.rate_change_impact(store, "GEN-1", window_days=28, as_of=AS_OF)


def test_no_changes_and_filters(world: Store) -> None:
    depot_id, category_id = ensure_depot_category(world)
    insert_asset(world, "QUIET-1", depot_id, category_id, daily_rate_cents=5000)
    report = price_elasticity.rate_change_impact(world, "QUIET-1", window_days=28, as_of=AS_OF)
    assert report["changes"] == []
    assert report["summary"]["change_count"] == 0
    limited = price_elasticity.elasticity_report(world, window_days=28, as_of=AS_OF, limit=1)
    assert len(limited["changes"]) == 1
    assert limited["truncated"] is True
    assert limited["summary"]["change_count"] == 2
    by_category = price_elasticity.elasticity_report(
        world, window_days=28, as_of=AS_OF, category_code="CAT-1"
    )
    assert by_category["summary"]["change_count"] == 2
    with raises_code(NotFoundError, "category_not_found"):
        price_elasticity.elasticity_report(world, category_code="NOPE")
    with raises_code(NotFoundError, "asset_not_found"):
        price_elasticity.rate_change_impact(world, "NOPE")


def test_offset_as_of_and_read_only(world: Store) -> None:
    before = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None
    report = price_elasticity.elasticity_report(
        world,
        window_days=28,
        as_of=datetime(2026, 3, 29, 4, 0, tzinfo=timezone(timedelta(hours=2))),
    )
    assert report["as_of"] == "2026-03-29T02:00:00Z"
    after = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert after is not None
    assert after["n"] == before["n"]


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"window_days": 0}, "bad_int"),
        ({"window_days": 3651}, "bad_int"),
        ({"window_days": True}, "bad_int"),
        ({"limit": 0}, "bad_int"),
        ({"as_of": "2026-03-29T00:00:00.5Z"}, "bad_time"),
        ({"as_of": "2026-03-29"}, "bad_time"),
        ({"as_of": datetime(2026, 3, 29)}, "bad_time"),
    ],
)
def test_validation_matrix(world: Store, kwargs: dict, code: str) -> None:
    with raises_code(ValidationError, code):
        price_elasticity.elasticity_report(world, **kwargs)


def test_rows_refuse_foreign_report() -> None:
    with raises_code(ValidationError, "bad_report"):
        price_elasticity.elasticity_rows({"changes": [{"change_id": 1}]})
    with raises_code(ValidationError, "bad_report"):
        price_elasticity.elasticity_rows({})
