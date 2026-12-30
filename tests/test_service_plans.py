"""Preventive service plans: due by time or meter, generation idempotent."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from conftest import at, audit_actions, insert_asset, insert_category, insert_depot
from kitward import service_plans
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.maintenance import cancel_maintenance, list_maintenance, schedule_maintenance
from kitward.service_plans import (
    create_plan,
    deactivate_plan,
    due_plans,
    generate_due_orders,
    get_plan,
    list_plans,
)
from kitward.store import Store


@pytest.fixture()
def yard(store: Store) -> dict[str, int]:
    depot = insert_depot(store, "MAIN")
    category = insert_category(store, "PLANT")
    return {
        "depot": depot,
        "category": category,
        "gen": insert_asset(store, "GEN-1", depot, category, meter_hours=500),
        "exc": insert_asset(store, "EXC-1", depot, category, meter_hours=1000),
        "old": insert_asset(store, "OLD-1", depot, category, status="retired"),
    }


def set_meter(store: Store, asset_id: int, meter: int) -> None:
    store.connection.execute("UPDATE assets SET meter_hours = ? WHERE id = ?", (meter, asset_id))


def test_migration_six_creates_table_with_checks(store: Store) -> None:
    versions = {
        int(row["version"]) for row in store.fetch_all("SELECT version FROM schema_migrations")
    }
    assert 6 in versions
    depot = insert_depot(store, "MAIN")
    category = insert_category(store, "PLANT")
    asset = insert_asset(store, "GEN-1", depot, category)
    with pytest.raises(sqlite3.IntegrityError):
        store.connection.execute(
            "INSERT INTO service_plans"
            "(asset_id, name, interval_days, last_done_at, created_at) "
            "VALUES (?, 'oil', 0, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (asset,),
        )
    with pytest.raises(sqlite3.IntegrityError):
        store.connection.execute(
            "INSERT INTO service_plans"
            "(asset_id, name, interval_days, interval_meter, last_done_at, created_at) "
            "VALUES (?, 'oil', 30, 0, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (asset,),
        )


def test_create_plan_defaults_clock_to_now_and_current_meter(
    store: Store, actor: str, yard: dict[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_plans, "utc_now", lambda: at())
    plan = create_plan(store, actor, "GEN-1", "oil change", 90, interval_meter=250)
    assert plan["asset_code"] == "GEN-1"
    assert plan["asset_status"] == "available"
    assert plan["interval_days"] == 90
    assert plan["interval_meter"] == 250
    assert plan["last_done_at"] == "2026-02-02T09:00:00Z"
    assert plan["last_meter"] == 500
    assert plan["active"] == 1
    assert audit_actions(store, "service_plan", int(plan["id"])) == ["service_plan.create"]
    assert get_plan(store, int(plan["id"]))["name"] == "oil change"


def test_create_plan_records_past_service_but_meter_counts_from_now(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    plan = create_plan(
        store, actor, "GEN-1", "oil change", 90, interval_meter=250, last_done_at=at(-40)
    )
    assert plan["last_done_at"] == "2025-12-24T09:00:00Z"
    assert plan["last_meter"] == 500


def test_create_plan_refusals(store: Store, actor: str, yard: dict[str, int]) -> None:
    with pytest.raises(NotFoundError) as caught:
        create_plan(store, actor, "NOPE", "oil change", 90)
    assert caught.value.code == "asset_not_found"
    with pytest.raises(StateError) as caught:
        create_plan(store, actor, "OLD-1", "oil change", 90)
    assert caught.value.code == "asset_retired"
    for interval in (0, -1, True):
        with pytest.raises(ValidationError) as caught:
            create_plan(store, actor, "GEN-1", "oil change", interval)  # type: ignore[arg-type]
        assert caught.value.code == "bad_int"
    with pytest.raises(ValidationError):
        create_plan(store, actor, "GEN-1", "oil change", 90, interval_meter=0)
    with pytest.raises(ValidationError) as caught:
        create_plan(store, actor, "GEN-1", "  ", 90)
    assert caught.value.code == "blank"
    with pytest.raises(ValidationError) as caught:
        create_plan(store, " ", "GEN-1", "oil change", 90)
    assert caught.value.code == "blank"
    naive = datetime(2026, 1, 1, 9, 0)
    with pytest.raises(ValidationError) as caught:
        create_plan(store, actor, "GEN-1", "oil change", 90, last_done_at=naive)
    assert caught.value.code == "bad_time"
    assert list_plans(store, active_only=False) == []


def test_duplicate_active_name_refused_until_deactivated(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    first = create_plan(store, actor, "GEN-1", "oil change", 90)
    create_plan(store, actor, "EXC-1", "oil change", 90)  # same name, other asset: fine
    with pytest.raises(ConflictError) as caught:
        create_plan(store, actor, "GEN-1", "oil change", 30)
    assert caught.value.code == "duplicate_plan"
    deactivate_plan(store, actor, int(first["id"]))
    replacement = create_plan(store, actor, "GEN-1", "oil change", 30)
    assert replacement["interval_days"] == 30


def test_list_and_deactivate(store: Store, actor: str, yard: dict[str, int]) -> None:
    oil = create_plan(store, actor, "GEN-1", "oil change", 90)
    filters = create_plan(store, actor, "GEN-1", "filters", 180)
    create_plan(store, actor, "EXC-1", "oil change", 90)
    assert [plan["id"] for plan in list_plans(store)] == [oil["id"], filters["id"], 3]
    assert [plan["name"] for plan in list_plans(store, "GEN-1")] == ["oil change", "filters"]
    with pytest.raises(NotFoundError):
        list_plans(store, "NOPE")

    retired = deactivate_plan(store, actor, int(oil["id"]))
    assert retired["active"] == 0
    again = deactivate_plan(store, actor, int(oil["id"]))
    assert again["active"] == 0
    assert audit_actions(store, "service_plan", int(oil["id"])) == [
        "service_plan.create",
        "service_plan.deactivate",
    ]
    assert [plan["id"] for plan in list_plans(store)] == [filters["id"], 3]
    assert len(list_plans(store, active_only=False)) == 3
    with pytest.raises(NotFoundError) as caught:
        deactivate_plan(store, actor, 999)
    assert caught.value.code == "service_plan_not_found"


def test_due_by_time_boundary_and_overdue_days(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    create_plan(store, actor, "GEN-1", "oil change", 30, last_done_at=at(-30))
    assert due_plans(store, at(seconds=-1)) == []
    due = due_plans(store, at())
    assert len(due) == 1
    assert due[0]["reasons"] == ["time"]
    assert due[0]["due_at"] == "2026-02-02T09:00:00Z"
    assert due[0]["days_overdue"] == 0
    assert due[0]["meter_overdue"] == 0
    later = due_plans(store, at(2, 12))
    assert later[0]["days_overdue"] == 2


def test_due_by_meter_boundary_and_overdue_hours(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    create_plan(store, actor, "GEN-1", "oil change", 365, interval_meter=100, last_done_at=at(-1))
    set_meter(store, yard["gen"], 599)
    assert due_plans(store, at()) == []
    set_meter(store, yard["gen"], 600)
    due = due_plans(store, at())
    assert due[0]["reasons"] == ["meter"]
    assert due[0]["meter_since"] == 100
    assert due[0]["meter_overdue"] == 0
    assert due[0]["days_overdue"] == 0
    set_meter(store, yard["gen"], 650)
    assert due_plans(store, at())[0]["meter_overdue"] == 50


def test_due_by_both_and_inactive_never_due(store: Store, actor: str, yard: dict[str, int]) -> None:
    plan = create_plan(
        store, actor, "GEN-1", "oil change", 30, interval_meter=100, last_done_at=at(-45)
    )
    set_meter(store, yard["gen"], 700)
    due = due_plans(store, at())
    assert due[0]["reasons"] == ["time", "meter"]
    assert due[0]["days_overdue"] == 15
    assert due[0]["meter_overdue"] == 100
    deactivate_plan(store, actor, int(plan["id"]))
    assert due_plans(store, at()) == []


def test_due_plans_rejects_naive_as_of(store: Store, actor: str, yard: dict[str, int]) -> None:
    with pytest.raises(ValidationError) as caught:
        due_plans(store, datetime(2026, 2, 2, 9, 0))
    assert caught.value.code == "bad_time"


def test_generate_creates_order_resets_clock_and_is_idempotent(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    plan = create_plan(
        store, actor, "GEN-1", "oil change", 30, interval_meter=100, last_done_at=at(-40)
    )
    set_meter(store, yard["gen"], 640)
    result = generate_due_orders(store, actor, at())
    assert result["as_of"] == "2026-02-02T09:00:00Z"
    assert result["skipped"] == []
    assert len(result["generated"]) == 1
    order = result["generated"][0]
    assert order["plan_id"] == plan["id"]
    assert order["reasons"] == ["time", "meter"]
    assert order["asset_code"] == "GEN-1"
    assert order["kind"] == "oil change"
    assert order["status"] == "scheduled"
    assert order["starts_at"] == "2026-02-02T09:00:00Z"
    assert order["ends_at"] == "2026-02-03T09:00:00Z"
    assert order["note"] == f"service plan {plan['id']} due by time and meter"

    after = get_plan(store, int(plan["id"]))
    assert after["last_done_at"] == "2026-02-02T09:00:00Z"
    assert after["last_meter"] == 640
    assert audit_actions(store, "service_plan", int(plan["id"])) == [
        "service_plan.create",
        "service_plan.generate",
    ]

    second = generate_due_orders(store, actor, at())
    assert second == {"as_of": "2026-02-02T09:00:00Z", "generated": [], "skipped": []}
    assert len(list_maintenance(store, "GEN-1")) == 1
    # And it comes due again one interval later.
    assert [entry["id"] for entry in due_plans(store, at(30))] == [plan["id"]]


def test_generate_skips_when_open_order_already_covers(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    plan = create_plan(store, actor, "GEN-1", "oil change", 30, last_done_at=at(-40))
    manual = schedule_maintenance(store, actor, "GEN-1", "oil change", at(10), at(11))
    result = generate_due_orders(store, actor, at())
    assert result["generated"] == []
    assert result["skipped"][0]["plan_id"] == plan["id"]
    assert result["skipped"][0]["reason"] == "open_order_exists"
    assert str(manual["id"]) in result["skipped"][0]["detail"]
    assert get_plan(store, int(plan["id"]))["last_done_at"] == "2025-12-24T09:00:00Z"

    cancel_maintenance(store, actor, int(manual["id"]))
    retry = generate_due_orders(store, actor, at())
    assert len(retry["generated"]) == 1
    assert retry["skipped"] == []


def test_generate_skips_booking_clash_without_stopping_others(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    blocked = create_plan(store, actor, "GEN-1", "oil change", 30, last_done_at=at(-40))
    free = create_plan(store, actor, "EXC-1", "oil change", 30, last_done_at=at(-40))
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO customers(id, code, name, created_at) "
            "VALUES (1, 'CUST-1', 'Alpha', '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO reservations"
            "(id, customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (1, 1, '2026-02-02T12:00:00Z', '2026-02-04T09:00:00Z', "
            "'confirmed', '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO reservation_lines"
            "(reservation_id, asset_id, daily_rate_cents, deposit_cents) "
            "VALUES (1, ?, 10000, 50000)",
            (yard["gen"],),
        )
    result = generate_due_orders(store, actor, at())
    assert [order["plan_id"] for order in result["generated"]] == [free["id"]]
    assert len(result["skipped"]) == 1
    assert result["skipped"][0]["plan_id"] == blocked["id"]
    assert result["skipped"][0]["reason"] == "maintenance_conflict"
    assert get_plan(store, int(blocked["id"]))["last_done_at"] == "2025-12-24T09:00:00Z"
    assert list_maintenance(store, "GEN-1") == []

    store.connection.execute("UPDATE reservations SET status = 'cancelled' WHERE id = 1")
    retry = generate_due_orders(store, actor, at())
    assert [order["plan_id"] for order in retry["generated"]] == [blocked["id"]]


def test_generate_skips_retired_asset_but_due_report_shows_it(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    plan = create_plan(store, actor, "GEN-1", "oil change", 30, last_done_at=at(-40))
    store.connection.execute("UPDATE assets SET status = 'retired' WHERE id = ?", (yard["gen"],))
    due = due_plans(store, at())
    assert due[0]["asset_status"] == "retired"
    result = generate_due_orders(store, actor, at())
    assert result["generated"] == []
    assert result["skipped"][0]["reason"] == "asset_retired"
    assert get_plan(store, int(plan["id"]))["last_done_at"] == "2025-12-24T09:00:00Z"


def test_generate_lays_out_same_asset_plans_on_consecutive_days(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    create_plan(store, actor, "GEN-1", "oil change", 30, last_done_at=at(-40))
    create_plan(store, actor, "GEN-1", "filters", 30, last_done_at=at(-40))
    result = generate_due_orders(store, actor, at())
    assert result["skipped"] == []
    windows = [
        (order["kind"], order["starts_at"], order["ends_at"]) for order in result["generated"]
    ]
    assert windows == [
        ("oil change", "2026-02-02T09:00:00Z", "2026-02-03T09:00:00Z"),
        ("filters", "2026-02-03T09:00:00Z", "2026-02-04T09:00:00Z"),
    ]


def test_generate_leaves_not_due_plans_alone(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    plan = create_plan(store, actor, "GEN-1", "oil change", 90, last_done_at=at(-10))
    result = generate_due_orders(store, actor, at())
    assert result["generated"] == []
    assert result["skipped"] == []
    assert get_plan(store, int(plan["id"]))["last_done_at"] == "2026-01-23T09:00:00Z"
    with pytest.raises(ValidationError) as caught:
        generate_due_orders(store, " ", at())
    assert caught.value.code == "blank"
    with pytest.raises(ValidationError) as caught:
        generate_due_orders(store, actor, datetime(2026, 2, 2, 9, 0))
    assert caught.value.code == "bad_time"


def test_generate_defaults_as_of_to_now(
    store: Store, actor: str, yard: dict[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_plans, "utc_now", lambda: at())
    create_plan(store, actor, "GEN-1", "oil change", 30, last_done_at=at(-40))
    result = generate_due_orders(store, actor)
    assert result["as_of"] == "2026-02-02T09:00:00Z"
    assert len(result["generated"]) == 1
    # Aware input with an offset is normalised to UTC.
    shifted = at() + timedelta(hours=2)
    shifted = shifted.replace(tzinfo=timezone(timedelta(hours=2)))
    assert due_plans(store, shifted) == []


def test_create_plan_huge_meter_interval_is_typed(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    with pytest.raises(ValidationError) as caught:
        create_plan(store, actor, "GEN-1", "oil", 30, interval_meter=10**30)
    assert caught.value.code == "bad_int"
    assert list_plans(store) == []


def test_plan_id_huge_is_typed(store: Store, actor: str, yard: dict[str, int]) -> None:
    with pytest.raises(ValidationError) as caught:
        get_plan(store, 10**30)
    assert caught.value.code == "bad_int"
    with pytest.raises(ValidationError) as caught:
        deactivate_plan(store, actor, 10**30)
    assert caught.value.code == "bad_int"


def test_create_plan_fractional_last_done_refused(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    with pytest.raises(ValidationError) as caught:
        create_plan(
            store,
            actor,
            "GEN-1",
            "oil",
            30,
            last_done_at=at() + timedelta(microseconds=500_000),
        )
    assert caught.value.code == "bad_time"
    assert list_plans(store) == []


def test_due_plans_last_representable_day_no_overflow(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    create_plan(
        store,
        actor,
        "GEN-1",
        "oil",
        30,
        last_done_at=datetime(9999, 12, 20, tzinfo=timezone.utc),
    )
    assert due_plans(store, datetime(9999, 12, 31, tzinfo=timezone.utc)) == []


def test_generate_last_representable_day_skips_typed(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    create_plan(
        store,
        actor,
        "GEN-1",
        "oil",
        30,
        last_done_at=datetime(9999, 11, 1, tzinfo=timezone.utc),
    )
    result = generate_due_orders(store, actor, datetime(9999, 12, 31, 12, 0, tzinfo=timezone.utc))
    assert result["generated"] == []
    assert [row["reason"] for row in result["skipped"]] == ["bad_window"]
