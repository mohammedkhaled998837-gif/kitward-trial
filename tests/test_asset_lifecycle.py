"""Asset lifecycle timeline: merged table, marker and audit events."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from conftest import raises_code, seed_fleet
from kitward import asset_lifecycle
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc


def _audit(
    store: Store, action: str, detail: object, created_at: str, *, actor: str = "sam"
) -> int:
    text = detail if isinstance(detail, str) else json.dumps(detail, sort_keys=True)
    cursor = store.connection.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
        "VALUES (?, ?, 'asset', 1, ?, ?)",
        (actor, action, text, created_at),
    )
    return int(cursor.lastrowid or 0)


@pytest.fixture()
def life(store: Store) -> Store:
    """GEN-1 with one of nearly everything, at known instants."""
    seed_fleet(store)
    conn = store.connection
    conn.execute(
        "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
        "quoted_cents, deposit_cents, created_at) VALUES "
        "(1, 1, '2026-02-02T09:00:00Z', '2026-02-04T09:00:00Z', 'fulfilled', "
        "20000, 50000, '2026-01-30T09:00:00Z')"
    )
    conn.execute(
        "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
        "deposit_cents) VALUES (1, 1, 10000, 50000)"
    )
    conn.execute(
        "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES "
        "(1, 1, '2026-02-02T09:00:00Z', '2026-02-04T09:00:00Z', "
        "'2026-02-04T10:00:00Z', 'returned', 50000, '2026-02-02T09:00:00Z')"
    )
    conn.execute(
        "INSERT INTO maintenance_orders(id, asset_id, kind, starts_at, ends_at, status, "
        "cost_cents, meter_at_service, note, created_at) VALUES "
        "(1, 1, 'service', '2026-01-10T08:00:00Z', '2026-01-10T12:00:00Z', 'done', "
        "7500, 120, 'oil and filters', '2026-01-09T08:00:00Z')"
    )
    conn.execute(
        "INSERT INTO inspections(id, asset_id, rental_id, result, damage_cents, note, "
        "created_at) VALUES (1, 1, 1, 'fail', 12000, 'bent guard', "
        "'2026-02-04T11:00:00Z')"
    )
    conn.execute(
        "INSERT INTO transfers(id, asset_id, from_depot_id, to_depot_id, starts_at, "
        "ends_at, status, note, created_at) VALUES "
        "(1, 1, 1, 2, '2026-01-20T07:00:00Z', '2026-01-20T15:00:00Z', 'received', "
        "'', '2026-01-19T07:00:00Z')"
    )
    _audit(store, "asset.status", "GEN-1: available -> maintenance", "2026-01-08T09:00:00Z")
    _audit(store, "asset.meter", "GEN-1: 100 -> 120 hours", "2026-01-09T09:00:00Z")
    _audit(
        store,
        "asset.rate_change",
        {
            "asset_code": "GEN-1",
            "old_daily_rate_cents": 9000,
            "new_daily_rate_cents": 10000,
            "reason": "season",
            "changed_at": "2026-01-05T00:00:00Z",
        },
        "2026-01-06T09:00:00Z",
    )
    _audit(
        store,
        "insurance.policy_recorded",
        {
            "insurer": "Acme Mutual",
            "policy_number": "POL-1",
            "premium_cents": 30000,
            "excess_cents": 50000,
            "starts_at": "2026-01-15T00:00:00Z",
            "ends_at": "2027-01-15T00:00:00Z",
        },
        "2026-01-15T10:00:00Z",
    )
    _audit(
        store,
        "fuel.purchase",
        {
            "millilitres": 40000,
            "total_cost_cents": 6150,
            "bought_at": "2026-01-25T09:00:00Z",
            "supplier": "Depot Fuels",
            "note": "",
        },
        "2026-01-25T09:05:00Z",
    )
    _audit(
        store,
        "asset_document.registered",
        {
            "kind": "warranty",
            "title": "Maker warranty",
            "reference": "W-1",
            "expires_at": "2027-01-01T00:00:00Z",
        },
        "2026-02-01T09:00:00Z",
    )
    _audit(
        store,
        "warranty_claim.opened",
        {
            "description": "starter fault",
            "claimed_cents": 25000,
            "opened_at": "2026-02-05T09:00:00Z",
        },
        "2026-02-05T09:01:00Z",
    )
    _audit(
        store,
        "warranty_claim.resolved",
        {
            "claim_id": 7,
            "outcome": "approved",
            "approved_cents": 20000,
            "note": "",
            "resolved_at": "2026-02-06T09:00:00Z",
        },
        "2026-02-06T09:01:00Z",
    )
    _audit(
        store,
        "asset_disposal.proposed",
        {
            "reason": "worn out",
            "expected_proceeds_cents": 15000,
            "proposed_by": "sam",
            "proposed_at": "2026-03-01T09:00:00Z",
        },
        "2026-03-01T09:00:00Z",
    )
    _audit(
        store,
        "asset_disposal.approved",
        {"approved_by": "pat", "approved_at": "2026-03-02T09:00:00Z"},
        "2026-03-02T09:00:00Z",
        actor="pat",
    )
    _audit(
        store,
        "asset_disposal.completed",
        {
            "kind": "sale",
            "proceeds_cents": 15000,
            "buyer": "Yard Co",
            "gain_loss_cents": 3000,
            "completed_by": "sam",
            "completed_at": "2026-03-03T09:00:00Z",
        },
        "2026-03-03T09:00:00Z",
    )
    return store


def test_full_life_chronological_exact(life: Store) -> None:
    timeline = asset_lifecycle.asset_timeline(life, "GEN-1")
    assert timeline["asset_code"] == "GEN-1"
    assert timeline["depot_code"] == "NORTH"
    assert timeline["registered_at"] == "2026-01-01T00:00:00Z"
    assert [(e["at"], e["kind"]) for e in timeline["events"]] == [
        ("2026-01-01T00:00:00Z", "registered"),
        ("2026-01-05T00:00:00Z", "rate_change"),
        ("2026-01-08T09:00:00Z", "status_change"),
        ("2026-01-09T09:00:00Z", "meter_update"),
        ("2026-01-10T08:00:00Z", "maintenance"),
        ("2026-01-15T10:00:00Z", "insurance"),
        ("2026-01-20T07:00:00Z", "transfer"),
        ("2026-01-25T09:00:00Z", "fuel_purchase"),
        ("2026-02-01T09:00:00Z", "document"),
        ("2026-02-02T09:00:00Z", "reservation"),
        ("2026-02-02T09:00:00Z", "rental_checkout"),
        ("2026-02-04T10:00:00Z", "rental_return"),
        ("2026-02-04T11:00:00Z", "inspection"),
        ("2026-02-05T09:00:00Z", "warranty_claim_opened"),
        ("2026-02-06T09:00:00Z", "warranty_claim_resolved"),
        ("2026-03-01T09:00:00Z", "disposal_proposed"),
        ("2026-03-02T09:00:00Z", "disposal_approved"),
        ("2026-03-03T09:00:00Z", "disposal_completed"),
    ]
    assert timeline["total_events"] == 18
    assert timeline["event_count"] == 18
    assert timeline["truncated"] is False
    assert timeline["unreadable_records"] == 0
    assert timeline["first_event_at"] == "2026-01-01T00:00:00Z"
    assert timeline["last_event_at"] == "2026-03-03T09:00:00Z"
    counts = timeline["counts_by_kind"]
    assert counts["rental_checkout"] == 1
    assert counts["disposal_rejected"] == 0
    assert sum(counts.values()) == 18

    by_kind = {e["kind"]: e for e in timeline["events"]}
    assert by_kind["registered"]["detail"]["replacement_cents"] == 900000
    assert by_kind["maintenance"]["detail"] == {
        "maintenance_id": 1,
        "kind": "service",
        "status": "done",
        "starts_at": "2026-01-10T08:00:00Z",
        "ends_at": "2026-01-10T12:00:00Z",
        "cost_cents": 7500,
        "meter_at_service": 120,
        "note": "oil and filters",
    }
    assert by_kind["transfer"]["detail"]["from_depot_code"] == "NORTH"
    assert by_kind["transfer"]["detail"]["to_depot_code"] == "SOUTH"
    assert by_kind["rental_return"]["detail"]["deposit_held_cents"] == 50000
    assert by_kind["inspection"]["detail"]["damage_cents"] == 12000
    assert by_kind["document"]["detail"]["reference"] == "W-1"
    assert by_kind["document"]["detail"]["recorded_by"] == "sam"
    assert by_kind["insurance"]["detail"]["premium_cents"] == 30000
    assert by_kind["rate_change"]["detail"]["new_daily_rate_cents"] == 10000
    assert by_kind["rate_change"]["detail"]["recorded_at"] == "2026-01-06T09:00:00Z"
    assert by_kind["disposal_completed"]["detail"]["gain_loss_cents"] == 3000
    assert by_kind["status_change"]["source"] == "audit"
    assert by_kind["document"]["source"] == "marker"
    assert by_kind["maintenance"]["source"] == "table"


def test_window_kinds_and_limit(life: Store) -> None:
    windowed = asset_lifecycle.asset_timeline(
        life, "GEN-1", starts_at="2026-02-01T00:00:00Z", ends_at="2026-03-01T00:00:00Z"
    )
    assert [e["kind"] for e in windowed["events"]] == [
        "document",
        "reservation",
        "rental_checkout",
        "rental_return",
        "inspection",
        "warranty_claim_opened",
        "warranty_claim_resolved",
    ]
    assert windowed["window"] == {
        "starts_at": "2026-02-01T00:00:00Z",
        "ends_at": "2026-03-01T00:00:00Z",
    }
    # Half-open: an event exactly at ends_at is out, at starts_at is in.
    edge = asset_lifecycle.asset_timeline(
        life, "GEN-1", starts_at="2026-02-02T09:00:00Z", ends_at="2026-02-04T10:00:00Z"
    )
    assert [e["kind"] for e in edge["events"]] == ["reservation", "rental_checkout"]
    # Offset text names the same window.
    offset = asset_lifecycle.asset_timeline(
        life, "GEN-1", starts_at="2026-02-02T11:00:00+02:00", ends_at="2026-02-04T12:00:00+02:00"
    )
    assert offset["events"] == edge["events"]

    kinds = asset_lifecycle.asset_timeline(
        life, "GEN-1", kinds=["maintenance", "transfer", "maintenance"]
    )
    assert [e["kind"] for e in kinds["events"]] == ["maintenance", "transfer"]
    assert kinds["counts_by_kind"] == {"maintenance": 1, "transfer": 1}

    capped = asset_lifecycle.asset_timeline(life, "GEN-1", limit=3)
    assert [e["kind"] for e in capped["events"]] == [
        "registered",
        "rate_change",
        "status_change",
    ]
    assert capped["total_events"] == 18
    assert capped["truncated"] is True
    assert sum(capped["counts_by_kind"].values()) == 18
    assert capped["last_event_at"] == "2026-01-08T09:00:00Z"


def test_other_asset_and_unreadable_marker(life: Store) -> None:
    quiet = asset_lifecycle.asset_timeline(life, "GEN-2")
    assert [e["kind"] for e in quiet["events"]] == ["registered"]
    assert quiet["total_events"] == 1

    _audit(life, "asset_document.registered", "not json", "2026-02-10T09:00:00Z")
    _audit(
        life,
        "fuel.purchase",
        {"millilitres": 1000, "bought_at": "not-a-time"},
        "2026-02-11T09:00:00Z",
    )
    timeline = asset_lifecycle.asset_timeline(life, "GEN-1")
    assert timeline["unreadable_records"] == 2
    assert timeline["total_events"] == 18


def test_rows_and_read_only(life: Store) -> None:
    before = life.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    timeline = asset_lifecycle.asset_timeline(life, "GEN-1", limit=2)
    after = life.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after
    assert asset_lifecycle.timeline_rows(timeline) == [
        {
            "asset_code": "GEN-1",
            "at": "2026-01-01T00:00:00Z",
            "kind": "registered",
            "source": "table",
            "source_id": 1,
            "title": "Registered",
        },
        {
            "asset_code": "GEN-1",
            "at": "2026-01-05T00:00:00Z",
            "kind": "rate_change",
            "source": "marker",
            "source_id": timeline["events"][1]["source_id"],
            "title": "Daily rate changed",
        },
    ]
    with raises_code(ValidationError, "bad_timeline"):
        asset_lifecycle.timeline_rows({"events": "nope"})  # type: ignore[arg-type]


def test_refusals(life: Store) -> None:
    with raises_code(NotFoundError, "asset_not_found"):
        asset_lifecycle.asset_timeline(life, "NOPE-1")
    with raises_code(ValidationError, "bad_code"):
        asset_lifecycle.asset_timeline(life, "not a code!")
    with raises_code(ValidationError, "bad_kinds"):
        asset_lifecycle.asset_timeline(life, "GEN-1", kinds="maintenance")
    with raises_code(ValidationError, "bad_kinds"):
        asset_lifecycle.asset_timeline(life, "GEN-1", kinds=[])
    with raises_code(ValidationError, "bad_choice"):
        asset_lifecycle.asset_timeline(life, "GEN-1", kinds=["explosion"])
    with raises_code(ValidationError, "bad_window"):
        asset_lifecycle.asset_timeline(
            life, "GEN-1", starts_at="2026-02-02T00:00:00Z", ends_at="2026-02-02T00:00:00Z"
        )
    with raises_code(ValidationError, "bad_time"):
        asset_lifecycle.asset_timeline(life, "GEN-1", starts_at=datetime(2026, 2, 2))
    with raises_code(ValidationError, "bad_time"):
        asset_lifecycle.asset_timeline(
            life, "GEN-1", starts_at=datetime(2026, 2, 2, 9, 0, 0, 500000, tzinfo=UTC)
        )
    for bad_limit in (0, -1, True, 10**30):
        with raises_code(ValidationError, "bad_int"):
            asset_lifecycle.asset_timeline(life, "GEN-1", limit=bad_limit)  # type: ignore[arg-type]
