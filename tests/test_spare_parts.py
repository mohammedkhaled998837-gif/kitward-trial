"""Spare-parts stock issued to maintenance orders."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    cli_ok,
    insert_asset,
    insert_category,
    insert_depot,
    run_cli,
    run_cli_json,
    seed_cli,
)
from kitward.errors import ConflictError, EnvironmentError_, NotFoundError, StateError
from kitward.maintenance import complete_maintenance, list_maintenance, schedule_maintenance
from kitward.spare_parts import (
    add_spare_part,
    issue_spare_part,
    list_spare_part_issues,
    list_spare_parts,
    restock_spare_part,
)
from kitward.store import Store

UTC = timezone.utc


@pytest.fixture()
def order_id(store: Store, actor: str) -> int:
    depot = insert_depot(store, "MAIN")
    category = insert_category(store, "GEN", name="General")
    insert_asset(store, "EXC-1", depot, category)
    order = schedule_maintenance(
        store,
        actor,
        "EXC-1",
        "service",
        datetime(2026, 1, 10, 9, tzinfo=UTC),
        datetime(2026, 1, 10, 17, tzinfo=UTC),
        cost_cents=1000,
    )
    return int(order["id"])


def test_issue_deducts_stock_and_costs_order_in_cents(
    store: Store, actor: str, order_id: int
) -> None:
    part = add_spare_part(
        store, actor, "FILTER-1", "Oil filter", stock=5, reorder_level=3, unit_cost_cents=7500
    )
    assert part["low_stock"] is False
    assert part["stock_value_cents"] == 37500

    issue = issue_spare_part(store, actor, order_id, "FILTER-1", 2)
    assert issue["total_cents"] == 15000
    assert issue["remaining_stock"] == 3
    assert issue["low_stock"] is True
    assert issue["order_cost_cents"] == 16000
    assert list_maintenance(store)[0]["cost_cents"] == 16000
    assert [row["spare_part_code"] for row in list_spare_part_issues(store, order_id)] == [
        "FILTER-1"
    ]
    assert [row["code"] for row in list_spare_parts(store, low_only=True)] == ["FILTER-1"]


def test_issue_beyond_stock_refused_whole(store: Store, actor: str, order_id: int) -> None:
    add_spare_part(store, actor, "BELT-1", "Drive belt", stock=1, unit_cost_cents=2500)
    with pytest.raises(ConflictError) as caught:
        issue_spare_part(store, actor, order_id, "BELT-1", 2)
    assert caught.value.code == "insufficient_stock"
    assert list_spare_parts(store)[0]["stock"] == 1
    assert list_maintenance(store)[0]["cost_cents"] == 1000
    assert list_spare_part_issues(store, order_id) == []


def test_issue_to_done_order_and_unknowns_refused(store: Store, actor: str, order_id: int) -> None:
    add_spare_part(store, actor, "BELT-1", "Drive belt", stock=4, unit_cost_cents=2500)
    complete_maintenance(store, actor, order_id)
    with pytest.raises(StateError):
        issue_spare_part(store, actor, order_id, "BELT-1", 1)
    with pytest.raises(NotFoundError):
        issue_spare_part(store, actor, 9999, "BELT-1", 1)
    with pytest.raises(NotFoundError):
        list_spare_part_issues(store, 9999)


def test_restock_and_duplicate_code(store: Store, actor: str) -> None:
    add_spare_part(store, actor, "BAT-1", "Battery", stock=1, reorder_level=2, unit_cost_cents=9000)
    with pytest.raises(ConflictError):
        add_spare_part(store, actor, "BAT-1", "Battery again")
    part = restock_spare_part(store, actor, "BAT-1", 4, unit_cost_cents=9500)
    assert part["stock"] == 5
    assert part["unit_cost_cents"] == 9500
    assert part["low_stock"] is False


def test_read_error_is_not_empty(store: Store) -> None:
    store.connection.execute("DROP TABLE spare_part_issues")
    store.connection.execute("DROP TABLE spare_parts")
    with pytest.raises(EnvironmentError_) as caught:
        list_spare_parts(store)
    assert caught.value.code == "spare_parts_read_failed"
    assert caught.value.exit_status == 2


def test_cli_spare_part_flow(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    part = cli_ok(
        db,
        capsys,
        "spare-part",
        "add",
        "--code",
        "FILTER-1",
        "--name",
        "Oil filter",
        "--stock",
        "5",
        "--reorder-level",
        "3",
        "--unit-cost",
        "75",
    )
    assert part["unit_cost_cents"] == 7500
    order = cli_ok(
        db,
        capsys,
        "maintenance",
        "schedule",
        "--asset",
        "DRILL-1",
        "--kind",
        "service",
        "--from",
        "2027-01-10T09:00:00+02:00",
        "--to",
        "2027-01-10T17:00:00+02:00",
        "--cost",
        "10.00",
    )
    issue = cli_ok(
        db,
        capsys,
        "spare-part",
        "issue",
        "--order",
        str(order["id"]),
        "--part",
        "FILTER-1",
        "--quantity",
        "2",
    )
    assert issue["total_cents"] == 15000
    assert issue["order_cost_cents"] == 16000
    assert issue["remaining_stock"] == 3
    code, document = run_cli_json(
        db,
        capsys,
        "spare-part",
        "issue",
        "--order",
        str(order["id"]),
        "--part",
        "FILTER-1",
        "--quantity",
        "99",
    )
    assert code == 1
    assert document["error"] == "insufficient_stock"
    # Text rendering shows money as 75.00, never bare cents.
    assert run_cli(db, "spare-part", "list") == 0
    assert "75.00" in capsys.readouterr().out
