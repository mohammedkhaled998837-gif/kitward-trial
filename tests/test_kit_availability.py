"""Kit completeness: blockers at an instant and substitute ranking."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import CREATED, START, raises_code, seed_fleet, set_asset_status, stamp
from kitward import kit_availability
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc


def _reservation(
    store: Store,
    reservation_id: int,
    asset_id: int,
    starts: datetime,
    ends: datetime,
    status: str = "confirmed",
) -> None:
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (?, 1, ?, ?, ?, ?)",
            (reservation_id, stamp(starts), stamp(ends), status, CREATED),
        )
        conn.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, ?, 10000, 50000)",
            (reservation_id, asset_id),
        )


def test_complete_kit_exact_totals(store: Store) -> None:
    seed_fleet(store, kits=True)
    result = kit_availability.kit_status(store, "KIT-A", START)
    assert result["complete"] is True
    assert result["at"] == "2026-02-02T09:00:00Z"
    assert result["component_count"] == 2
    assert result["available_count"] == 2
    assert result["missing"] == []
    assert result["daily_rate_cents"] == 14000
    assert result["deposit_cents"] == 70000
    assert result["substitutable"] is False
    assert [item["asset_code"] for item in result["components"]] == ["DRILL-1", "GEN-1"]
    assert all(item["blocker"] is None for item in result["components"])


def test_missing_component_substitutes_same_depot_first(store: Store) -> None:
    seed_fleet(store, kits=True)
    set_asset_status(store, "DRILL-1", "maintenance")
    result = kit_availability.kit_status(store, "KIT-A", START)
    assert result["complete"] is False
    assert result["missing"] == ["DRILL-1"]
    assert result["substitutable"] is True
    drill = result["components"][0]
    assert drill["blocker"] == {
        "kind": "status",
        "id": None,
        "status": "maintenance",
        "starts_at": None,
        "ends_at": None,
    }
    # SAW-1 shares DRILL-1's SOUTH depot; GEN-2 is NORTH. GEN-1 is in
    # the kit and never suggested.
    assert drill["substitutes"] == [
        {
            "asset_code": "SAW-1",
            "name": "Cut-off saw",
            "depot_code": "SOUTH",
            "same_depot": True,
            "daily_rate_cents": 2500,
            "deposit_cents": 10000,
            "daily_rate_delta_cents": -1500,
            "deposit_delta_cents": -10000,
        },
        {
            "asset_code": "GEN-2",
            "name": "Generator 9kW",
            "depot_code": "NORTH",
            "same_depot": False,
            "daily_rate_cents": 15000,
            "deposit_cents": 75000,
            "daily_rate_delta_cents": 11000,
            "deposit_delta_cents": 55000,
        },
    ]


def test_booking_blocker_half_open_boundaries(store: Store) -> None:
    seed_fleet(store, kits=True)
    _reservation(store, 1, 1, START - timedelta(days=1), START)
    # Window ends exactly at the instant: no block.
    assert kit_availability.kit_status(store, "KIT-A", START)["complete"] is True
    _reservation(store, 2, 1, START, START + timedelta(days=1))
    result = kit_availability.kit_status(store, "KIT-A", START)
    assert result["missing"] == ["GEN-1"]
    gen = result["components"][1]
    assert gen["blocker"]["kind"] == "booking"
    assert gen["blocker"]["id"] == 2
    # Drafts hold nothing.
    with store.transaction() as conn:
        conn.execute("UPDATE reservations SET status = 'draft' WHERE id = 2")
    assert kit_availability.kit_status(store, "KIT-A", START)["complete"] is True


def test_overdue_rental_out_still_blocks(store: Store) -> None:
    seed_fleet(store, kits=True)
    _reservation(
        store, 1, 1, START - timedelta(days=3), START - timedelta(days=1), status="fulfilled"
    )
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, status, "
            "created_at) VALUES (1, 1, ?, ?, 'out', ?)",
            (stamp(START - timedelta(days=3)), stamp(START - timedelta(days=1)), CREATED),
        )
    result = kit_availability.kit_status(store, "KIT-A", START)
    assert result["missing"] == ["GEN-1"]
    assert result["components"][1]["blocker"]["kind"] == "rental_out"
    with store.transaction() as conn:
        conn.execute("UPDATE rentals SET status = 'returned' WHERE id = 1")
    assert kit_availability.kit_status(store, "KIT-A", START)["complete"] is True


def test_maintenance_and_transfer_blockers(store: Store) -> None:
    seed_fleet(store, kits=True)
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO maintenance_orders(id, asset_id, kind, starts_at, ends_at, status, "
            "created_at) VALUES (1, 3, 'service', ?, ?, 'scheduled', ?)",
            (stamp(START - timedelta(hours=1)), stamp(START + timedelta(hours=1)), CREATED),
        )
        conn.execute(
            "INSERT INTO transfers(id, asset_id, from_depot_id, to_depot_id, starts_at, "
            "ends_at, status, created_at) VALUES (1, 1, 1, 2, ?, ?, 'planned', ?)",
            (stamp(START), stamp(START + timedelta(days=1)), CREATED),
        )
    result = kit_availability.kit_status(store, "KIT-A", START)
    assert result["missing"] == ["DRILL-1", "GEN-1"]
    kinds = {item["asset_code"]: item["blocker"]["kind"] for item in result["components"]}
    assert kinds == {"DRILL-1": "maintenance", "GEN-1": "transfer"}


def test_substitutes_never_shared_between_missing_components(store: Store) -> None:
    seed_fleet(store, kits=True)
    set_asset_status(store, "DRILL-1", "retired")
    set_asset_status(store, "GEN-1", "lost")
    result = kit_availability.kit_status(store, "KIT-A", START)
    assert result["missing"] == ["DRILL-1", "GEN-1"]
    suggested = [sub["asset_code"] for item in result["components"] for sub in item["substitutes"]]
    assert len(suggested) == len(set(suggested))
    # DRILL-1 (code order first) takes both free POWER assets, so GEN-1
    # has none left and the kit is not fully substitutable.
    assert result["components"][0]["substitutes"]
    assert result["components"][1]["substitutes"] == []
    assert result["substitutable"] is False


def test_blocked_candidate_not_suggested(store: Store) -> None:
    seed_fleet(store, kits=True)
    set_asset_status(store, "DRILL-1", "maintenance")
    _reservation(store, 1, 4, START - timedelta(hours=1), START + timedelta(hours=1))
    result = kit_availability.kit_status(store, "KIT-A", START)
    codes = [sub["asset_code"] for sub in result["components"][0]["substitutes"]]
    assert codes == ["GEN-2"]


def test_empty_kit_and_all_statuses(store: Store) -> None:
    seed_fleet(store, kits=True)
    empty = kit_availability.kit_status(store, "KIT-EMPTY", START)
    assert empty["complete"] is False
    assert empty["component_count"] == 0
    assert empty["daily_rate_cents"] == 0
    everything = kit_availability.all_kit_statuses(store, START)
    assert everything["kit_count"] == 3
    assert everything["complete_count"] == 2
    assert everything["incomplete"] == ["KIT-EMPTY"]


def test_unknown_kit_and_bad_instants(store: Store) -> None:
    seed_fleet(store, kits=True)
    with raises_code(NotFoundError, "kit_not_found"):
        kit_availability.kit_status(store, "KIT-Z", START)
    with raises_code(ValidationError, "bad_time"):
        kit_availability.kit_status(store, "KIT-A", datetime(2026, 2, 2, 9, 0))
    with raises_code(ValidationError, "bad_time"):
        kit_availability.kit_status(store, "KIT-A", "2026-02-02T09:00:00.500Z")
    with raises_code(ValidationError, "bad_code"):
        kit_availability.kit_status(store, "not a kit!", START)
    # Offset text is normalised to UTC.
    result = kit_availability.kit_status(store, "KIT-A", "2026-02-02T11:00:00+02:00")
    assert result["at"] == "2026-02-02T09:00:00Z"


def test_read_only(store: Store) -> None:
    seed_fleet(store, kits=True)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    kit_availability.kit_status(store, "KIT-A", START)
    kit_availability.all_kit_statuses(store, START)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after
