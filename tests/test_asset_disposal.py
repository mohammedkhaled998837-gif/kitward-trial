"""Asset disposal workflow: propose, approve, sell or write off, exact cents."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from conftest import audit_count, raises_code, seeded_fleet_store
from conftest import parse_instant as instant
from kitward import asset_disposal, registry
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

PROPOSER = "proposer"
APPROVER = "approver"


fleet = seeded_fleet_store


def retire(store: Store, code: str) -> None:
    registry.set_asset_status(store, "tester", code, "retired")


def lose(store: Store, code: str) -> None:
    registry.set_asset_status(store, "tester", code, "lost")


def propose_gen1(store: Store, **overrides: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "life_years": 5,
        "salvage_percent": 10,
        "as_of": instant("2027-01-01T00:00:00Z"),
    }
    kwargs.update(overrides)
    return asset_disposal.propose_disposal(
        store, PROPOSER, "GEN-1", "engine beyond repair", 800000, **kwargs
    )


# GEN-1: replacement 900000 created 2026-01-01. Stated terms straight
# line, 5 years (60 periods), 10% salvage: salvage 90000, base 810000,
# 13500 per month. At 2027-01-01 twelve periods have elapsed, so
# accumulated is 162000 and book value is 738000.


def test_propose_records_book_value_and_expected_gain(fleet: Store) -> None:
    retire(fleet, "GEN-1")
    result = propose_gen1(fleet)
    assert result["asset_code"] == "GEN-1"
    assert result["depot_code"] == "NORTH"
    assert result["asset_status"] == "retired"
    assert result["state"] == "proposed"
    assert result["reason"] == "engine beyond repair"
    assert result["expected_proceeds_cents"] == 800000
    assert result["method"] == "straight_line"
    assert result["life_years"] == 5
    assert result["salvage_percent"] == 10
    assert result["cost_cents"] == 900000
    assert result["book_value_cents"] == 738000
    assert result["expected_gain_loss_cents"] == 62000
    assert result["proposed_by"] == PROPOSER
    assert result["proposed_at"] == "2027-01-01T00:00:00Z"


def test_full_sale_flow_exact_gain(fleet: Store) -> None:
    retire(fleet, "GEN-1")
    propose_gen1(fleet)
    approved = asset_disposal.approve_disposal(
        fleet, APPROVER, "GEN-1", as_of=instant("2027-01-02T00:00:00Z")
    )
    assert approved["state"] == "approved"
    assert approved["approved_by"] == APPROVER
    assert approved["approved_at"] == "2027-01-02T00:00:00Z"
    assert approved["book_value_cents"] == 738000
    # Sold a month later: thirteen periods elapsed, book 724500.
    sold = asset_disposal.record_sale(
        fleet, APPROVER, "GEN-1", 800000, buyer="Scrap Co", as_of=instant("2027-02-01T00:00:00Z")
    )
    assert sold["state"] == "completed"
    assert sold["kind"] == "sold"
    assert sold["proceeds_cents"] == 800000
    assert sold["buyer"] == "Scrap Co"
    assert sold["accumulated_cents"] == 175500
    assert sold["book_value_cents"] == 724500
    assert sold["gain_loss_cents"] == 75500
    assert sold["expected_proceeds_cents"] == 800000
    assert sold["proposed_by"] == PROPOSER
    assert sold["completed_by"] == APPROVER
    assert sold["completed_at"] == "2027-02-01T00:00:00Z"
    status = asset_disposal.disposal_status(fleet, "GEN-1")
    assert status["state"] == "completed"
    assert [row["action"] for row in status["history"]] == [
        "asset_disposal.proposed",
        "asset_disposal.approved",
        "asset_disposal.completed",
    ]


def test_write_off_lost_asset_exact_loss(fleet: Store) -> None:
    # SAW-1: replacement 80000. At 2026-07-01 six periods elapsed:
    # salvage 8000, base 72000, accumulated 7200, book 72800.
    lose(fleet, "SAW-1")
    proposed = asset_disposal.propose_disposal(
        fleet,
        PROPOSER,
        "SAW-1",
        "stolen from site",
        0,
        life_years=5,
        salvage_percent=10,
        as_of=instant("2026-07-01T00:00:00Z"),
    )
    assert proposed["book_value_cents"] == 72800
    assert proposed["expected_gain_loss_cents"] == -72800
    asset_disposal.approve_disposal(fleet, APPROVER, "SAW-1")
    written = asset_disposal.write_off_disposal(
        fleet, APPROVER, "SAW-1", as_of=instant("2026-07-01T00:00:00Z")
    )
    assert written["kind"] == "write_off"
    assert written["proceeds_cents"] == 0
    assert written["book_value_cents"] == 72800
    assert written["gain_loss_cents"] == -72800


def test_sale_below_book_records_loss_and_zero_proceeds_allowed(fleet: Store) -> None:
    retire(fleet, "DRILL-1")
    # DRILL-1 replacement 120000; at 2026-01-01 nothing elapsed.
    asset_disposal.propose_disposal(
        fleet,
        PROPOSER,
        "DRILL-1",
        "worn chuck",
        50000,
        life_years=5,
        salvage_percent=10,
        as_of=instant("2026-01-01T00:00:00Z"),
    )
    asset_disposal.approve_disposal(fleet, APPROVER, "DRILL-1")
    sold = asset_disposal.record_sale(
        fleet, APPROVER, "DRILL-1", 0, as_of=instant("2026-01-01T00:00:00Z")
    )
    assert sold["book_value_cents"] == 120000
    assert sold["gain_loss_cents"] == -120000


def test_custom_terms_snapshot_govern_completion(fleet: Store) -> None:
    retire(fleet, "GEN-2")
    # GEN-2 replacement 1400000, declining balance, 2 years, no salvage.
    # Monthly rate 2/24 on opening book; first period 1400000/12 =
    # 116667 (rounded), book after one month 1283333.
    proposed = asset_disposal.propose_disposal(
        fleet,
        PROPOSER,
        "GEN-2",
        "fleet renewal",
        1000000,
        method="declining_balance",
        life_years=2,
        salvage_percent=0,
        as_of=instant("2026-02-01T00:00:00Z"),
    )
    assert proposed["book_value_cents"] == 1283333
    asset_disposal.approve_disposal(fleet, APPROVER, "GEN-2")
    sold = asset_disposal.record_sale(
        fleet, APPROVER, "GEN-2", 1000000, as_of=instant("2026-02-01T00:00:00Z")
    )
    assert sold["method"] == "declining_balance"
    assert sold["life_years"] == 2
    assert sold["salvage_percent"] == 0
    assert sold["gain_loss_cents"] == 1000000 - 1283333


def test_active_and_maintenance_assets_refused(fleet: Store) -> None:
    before = audit_count(fleet)
    with raises_code(StateError, "asset_not_disposable"):
        propose_gen1(fleet)
    registry.set_asset_status(fleet, "tester", "GEN-1", "maintenance")
    with raises_code(StateError, "asset_not_disposable"):
        propose_gen1(fleet)
    # Only the status change was audited; refusals wrote nothing.
    assert audit_count(fleet) == before + 1
    assert asset_disposal.disposal_status(fleet, "GEN-1")["state"] == "none"


def test_asset_still_out_on_rental_refused(fleet: Store) -> None:
    with fleet.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "quoted_cents, deposit_cents, created_at) VALUES "
            "(1, 1, '2026-02-02T09:00:00Z', '2026-02-05T09:00:00Z', 'fulfilled', "
            "30000, 50000, '2026-02-02T09:00:00Z')"
        )
        conn.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (1, 1, 10000, 50000)"
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, status, "
            "deposit_held_cents, created_at) VALUES "
            "(1, 1, '2026-02-02T09:00:00Z', '2026-02-05T09:00:00Z', 'out', "
            "50000, '2026-02-02T09:00:00Z')"
        )
    retire(fleet, "GEN-1")
    with raises_code(StateError, "asset_out"):
        propose_gen1(fleet)


def _completion_refused(fleet: Store, sale_cents: int) -> None:
    with raises_code(StateError, "disposal_bad_state"):
        asset_disposal.record_sale(fleet, APPROVER, "GEN-1", sale_cents)
    with pytest.raises(StateError):
        asset_disposal.write_off_disposal(fleet, APPROVER, "GEN-1")


def test_double_proposal_and_double_disposal_refused(fleet: Store) -> None:
    retire(fleet, "GEN-1")
    propose_gen1(fleet)
    with raises_code(ConflictError, "disposal_already_open"):
        propose_gen1(fleet)
    asset_disposal.approve_disposal(fleet, APPROVER, "GEN-1")
    with raises_code(ConflictError, "disposal_already_open"):
        propose_gen1(fleet)
    asset_disposal.record_sale(fleet, APPROVER, "GEN-1", 800000)
    with raises_code(ConflictError, "disposal_already_completed"):
        propose_gen1(fleet)
    _completion_refused(fleet, 1)


def test_approval_requires_second_person(fleet: Store) -> None:
    retire(fleet, "GEN-1")
    propose_gen1(fleet)
    with raises_code(StateError, "disposal_same_actor"):
        asset_disposal.approve_disposal(fleet, PROPOSER, "GEN-1")
    assert asset_disposal.disposal_status(fleet, "GEN-1")["state"] == "proposed"


def test_completion_requires_approval(fleet: Store) -> None:
    retire(fleet, "GEN-1")
    propose_gen1(fleet)
    _completion_refused(fleet, 800000)


def test_reject_then_repropose(fleet: Store) -> None:
    retire(fleet, "GEN-1")
    propose_gen1(fleet)
    rejected = asset_disposal.reject_disposal(fleet, APPROVER, "GEN-1", "price too low")
    assert rejected["state"] == "rejected"
    assert rejected["rejection_reason"] == "price too low"
    assert rejected["rejected_by"] == APPROVER
    again = propose_gen1(fleet)
    assert again["state"] == "proposed"
    asset_disposal.approve_disposal(fleet, APPROVER, "GEN-1")
    # An approved disposal can still be rejected before completion.
    asset_disposal.reject_disposal(fleet, PROPOSER, "GEN-1", "buyer withdrew")
    assert asset_disposal.disposal_status(fleet, "GEN-1")["state"] == "rejected"
    with pytest.raises(StateError):
        asset_disposal.approve_disposal(fleet, APPROVER, "GEN-1")


def test_unknown_asset_and_bad_inputs(fleet: Store) -> None:
    retire(fleet, "GEN-1")
    with raises_code(NotFoundError, "asset_not_found"):
        asset_disposal.propose_disposal(
            fleet, PROPOSER, "NOPE-1", "gone", 0, life_years=5, salvage_percent=10
        )
    with pytest.raises(NotFoundError):
        asset_disposal.disposal_status(fleet, "NOPE-1")
    with raises_code(ValidationError, "blank"):
        asset_disposal.propose_disposal(
            fleet, " ", "GEN-1", "gone", 0, life_years=5, salvage_percent=10
        )
    with raises_code(ValidationError, "blank"):
        asset_disposal.propose_disposal(
            fleet, PROPOSER, "GEN-1", "  ", 0, life_years=5, salvage_percent=10
        )
    with raises_code(ValidationError, "bad_money"):
        asset_disposal.propose_disposal(
            fleet, PROPOSER, "GEN-1", "gone", -1, life_years=5, salvage_percent=10
        )
    with raises_code(ValidationError, "bad_money"):
        asset_disposal.propose_disposal(
            fleet, PROPOSER, "GEN-1", "gone", 10**30, life_years=5, salvage_percent=10
        )
    with raises_code(ValidationError, "bad_choice"):
        propose_gen1(fleet, method="units_of_production")
    with raises_code(ValidationError, "bad_time"):
        propose_gen1(fleet, as_of=datetime(2027, 1, 1))  # naive
    with raises_code(ValidationError, "bad_time"):
        propose_gen1(fleet, as_of=instant("2025-01-01T00:00:00Z"))  # before service
    assert asset_disposal.disposal_status(fleet, "GEN-1")["state"] == "none"


def test_negative_proceeds_refused_at_sale(fleet: Store) -> None:
    retire(fleet, "GEN-1")
    propose_gen1(fleet)
    asset_disposal.approve_disposal(fleet, APPROVER, "GEN-1")
    with raises_code(ValidationError, "bad_money"):
        asset_disposal.record_sale(fleet, APPROVER, "GEN-1", -500)
    assert asset_disposal.disposal_status(fleet, "GEN-1")["state"] == "approved"


def test_status_none_and_history(fleet: Store) -> None:
    status = asset_disposal.disposal_status(fleet, "GEN-1")
    assert status == {
        "asset_code": "GEN-1",
        "asset_name": "Generator 5kW",
        "depot_code": "NORTH",
        "asset_status": "available",
        "state": "none",
        "history": [],
    }


def test_report_totals_window_and_pending(fleet: Store) -> None:
    retire(fleet, "GEN-1")
    lose(fleet, "SAW-1")
    retire(fleet, "DRILL-1")
    propose_gen1(fleet)
    asset_disposal.approve_disposal(fleet, APPROVER, "GEN-1")
    asset_disposal.record_sale(
        fleet, APPROVER, "GEN-1", 800000, as_of=instant("2027-02-01T00:00:00Z")
    )
    asset_disposal.propose_disposal(
        fleet,
        PROPOSER,
        "SAW-1",
        "stolen",
        0,
        life_years=5,
        salvage_percent=10,
        as_of=instant("2026-07-01T00:00:00Z"),
    )
    asset_disposal.approve_disposal(fleet, APPROVER, "SAW-1")
    asset_disposal.write_off_disposal(
        fleet, APPROVER, "SAW-1", as_of=instant("2026-07-01T00:00:00Z")
    )
    # DRILL-1 stays pending, proposed only.
    asset_disposal.propose_disposal(
        fleet,
        PROPOSER,
        "DRILL-1",
        "worn",
        50000,
        life_years=5,
        salvage_percent=10,
        as_of=instant("2027-01-01T00:00:00Z"),
    )

    report = asset_disposal.disposal_report(fleet)
    assert [row["asset_code"] for row in report["completed"]] == ["SAW-1", "GEN-1"]
    assert report["totals"] == {
        "count": 2,
        "proceeds_cents": 800000,
        "book_value_cents": 72800 + 724500,
        "gain_loss_cents": 800000 - 72800 - 724500,
    }
    assert report["by_kind"]["sold"] == {
        "count": 1,
        "proceeds_cents": 800000,
        "book_value_cents": 724500,
        "gain_loss_cents": 75500,
    }
    assert report["by_kind"]["write_off"] == {
        "count": 1,
        "proceeds_cents": 0,
        "book_value_cents": 72800,
        "gain_loss_cents": -72800,
    }
    assert [row["asset_code"] for row in report["pending"]] == ["DRILL-1"]
    assert report["pending"][0]["state"] == "proposed"
    assert report["unreadable_records"] == 0

    # Half-open window on completed_at: February holds only the sale.
    february = asset_disposal.disposal_report(
        fleet, instant("2027-02-01T00:00:00Z"), instant("2027-03-01T00:00:00Z")
    )
    assert [row["asset_code"] for row in february["completed"]] == ["GEN-1"]
    assert february["starts_at"] == "2027-02-01T00:00:00Z"
    assert february["ends_at"] == "2027-03-01T00:00:00Z"
    # Pending is reported regardless of the window.
    assert [row["asset_code"] for row in february["pending"]] == ["DRILL-1"]

    empty = asset_disposal.disposal_report(
        fleet, instant("2028-01-01T00:00:00Z"), instant("2028-02-01T00:00:00Z")
    )
    assert empty["completed"] == []
    assert empty["totals"]["count"] == 0
    assert empty["totals"]["proceeds_cents"] == 0

    with raises_code(ValidationError, "bad_window"):
        asset_disposal.disposal_report(
            fleet, instant("2027-03-01T00:00:00Z"), instant("2027-02-01T00:00:00Z")
        )
    with raises_code(ValidationError, "bad_time"):
        asset_disposal.disposal_report(fleet, datetime(2027, 1, 1))  # naive


def test_unreadable_marker_blocks_transitions_and_is_counted(fleet: Store) -> None:
    retire(fleet, "GEN-1")
    with fleet.transaction() as conn:
        conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES ('forger', 'asset_disposal.completed', 'asset', 1, 'not json', "
            "'2027-01-01T00:00:00Z')"
        )
    status = asset_disposal.disposal_status(fleet, "GEN-1")
    assert status["state"] == "unknown"
    with raises_code(StateError, "disposal_record_corrupt"):
        propose_gen1(fleet)
    report = asset_disposal.disposal_report(fleet)
    assert report["unreadable_records"] == 1
    assert report["completed"] == []
    assert report["totals"]["count"] == 0


def test_propose_requires_owner_stated_life_and_salvage(fleet: Store) -> None:
    # Life and salvage are the shop owner's valuation policy: no
    # invented default may value a disposal (review-0926 V1).
    retire(fleet, "GEN-1")
    before = audit_count(fleet)
    with pytest.raises(TypeError):
        asset_disposal.propose_disposal(  # type: ignore[call-arg]
            fleet, PROPOSER, "GEN-1", "engine beyond repair", 800000
        )
    assert audit_count(fleet) == before
    assert asset_disposal.disposal_status(fleet, "GEN-1")["state"] == "none"
