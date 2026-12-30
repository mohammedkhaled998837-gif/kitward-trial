"""Final batch, group D: lost table, parts cost floor, pickup name, tzdata."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import ensure_depot_category, insert_asset, insert_customer, insert_reservation
from kitward import authorized_pickup, scan
from kitward.errors import EnvironmentError_, ValidationError
from kitward.maintenance import complete_maintenance, schedule_maintenance
from kitward.spare_parts import add_spare_part, issue_spare_part
from kitward.store import Store
from test_webui import (
    GOOD_CUSTOMER,
    Screen,
    add_registry,
    assert_ok,
    form_fields,
    import_customers,
    rows,
)

UTC = timezone.utc
ROOT = Path(__file__).resolve().parents[1]


def test_missing_instalment_payments_table_refuses_and_names_it(tmp_path: Path) -> None:
    path = tmp_path / "updated.db"
    with Store.open(path):
        pass
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE deposit_instalment_payments")
    conn.commit()
    conn.close()
    # Before: the table was recreated empty and the plan read "paid 0".
    with pytest.raises(EnvironmentError_) as caught:
        Store.open(path)
    assert caught.value.code == "db_schema"
    assert "deposit_instalment_payments" in str(caught.value)


def test_maintenance_close_below_issued_parts_refused(store: Store, actor: str) -> None:
    depot, category = ensure_depot_category(store)
    insert_asset(store, "EXC-1", depot, category)
    order = schedule_maintenance(
        store,
        actor,
        "EXC-1",
        "service",
        datetime(2026, 1, 10, 9, tzinfo=UTC),
        datetime(2026, 1, 10, 17, tzinfo=UTC),
        cost_cents=0,
    )
    add_spare_part(store, actor, "FILTER-1", "Oil filter", stock=5, unit_cost_cents=7500)
    issue = issue_spare_part(store, actor, int(order["id"]), "FILTER-1", 2)
    assert issue["total_cents"] == 15000  # parts issued: 150.00
    # Closing at --cost 0 (or anything under 150.00) must refuse.
    for bad in (0, 14999):
        with pytest.raises(ValidationError) as caught:
            complete_maintenance(store, actor, int(order["id"]), cost_cents=bad)
        assert caught.value.code == "cost_below_parts"
    done = complete_maintenance(store, actor, int(order["id"]), cost_cents=15000)
    assert done["cost_cents"] == 15000


def _seed_pickup(store: Store, actor: str) -> int:
    depot, category = ensure_depot_category(store)
    asset_id = insert_asset(
        store, "GEN-1", depot, category, daily_rate_cents=3750, deposit_cents=20000
    )
    customer_id = insert_customer(store, "CUST-1")
    authorized_pickup.add_pickup_person(
        store, actor, "CUST-1", "Sam Driver", "national_id", "2027-03-01"
    )
    return insert_reservation(
        store,
        customer_id,
        [(asset_id, 3750)],
        starts_at="2026-01-05T09:00:00Z",
        ends_at="2026-01-07T09:00:00Z",
        quoted_cents=7500,
        deposit_cents=20000,
    )


def test_scan_checkout_takes_pickup_name(store: Store, actor: str) -> None:
    _seed_pickup(store, actor)
    at = datetime(2026, 1, 5, 9, tzinfo=UTC)
    with pytest.raises(Exception) as caught:
        scan.scan_checkout(store, actor, "GEN-1", at, deposit_held_cents=20000)
    assert getattr(caught.value, "code", "") == "pickup_required"
    result = scan.scan_checkout(
        store, actor, "GEN-1", at, deposit_held_cents=20000, pickup_name="Sam Driver"
    )
    assert result["rental"]["pickup"]["authorized"] is True
    assert result["rental"]["pickup"]["pickup_name"] == "Sam Driver"


def test_screen_checkout_form_takes_pickup_name(tmp_path: Path) -> None:
    screen = Screen(tmp_path / "kitward.db")
    assert_ok(
        screen.post(
            "/setup",
            {
                "name": "Harbor Hire",
                "timezone": "Africa/Cairo",
                "currency": "EGP",
                "tax_percent": "10",
                "terms_days": "14",
            },
        )
    )
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    with Store.open(screen.db_path) as store:
        authorized_pickup.add_pickup_person(
            store, "clerk", "CUST-1", "Sam Driver", "national_id", "2028-03-01"
        )
    preview = assert_ok(
        screen.preview(
            "bookings",
            b"customer_code,asset_code,starts_on,ends_on\nCUST-1,DRILL-1,27/12/2027,29/12/2027\n",
            filename="bookings.csv",
            date_format="%d/%m/%Y",
        )
    )
    applied, _fields = screen.apply("bookings", preview)
    assert_ok(applied)
    reservation_id = rows(screen.db_path, "SELECT id FROM reservations")[0][0]
    base = f"/reservations/{reservation_id}"
    fields = form_fields(screen.get().text, f"{base}/checkout")
    assert "pickup_name" in fields
    assert_ok(
        screen.post(
            f"{base}/checkout",
            {"deposit_held": "100.00", "at": "2027-12-27T09:00", "pickup_name": "Sam Driver"},
        )
    )
    assert rows(screen.db_path, "SELECT status FROM rentals") == [("out",)]


def test_tzdata_declared_for_windows() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    assert "tzdata" in pyproject and 'sys_platform == \\"win32\\"' in pyproject
    assert 'name = "tzdata"' in lock
