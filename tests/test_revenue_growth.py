"""Revenue growth: exact window against prior window."""

from __future__ import annotations

import pytest

from conftest import (
    assert_growth_validation,
    audit_count,
    bare_rental_row,
    insert_customer,
    instant_charge_row,
    raises_code,
)
from kitward.errors import ValidationError
from kitward.revenue_growth import revenue_growth_report, revenue_growth_rows
from kitward.store import Store

START = "2026-03-01T00:00:00Z"
END = "2026-03-29T00:00:00Z"


@pytest.fixture
def world(store: Store) -> Store:
    acme = insert_customer(store, "ACME")
    beta = insert_customer(store, "BETA")
    prior_one = bare_rental_row(store, acme, "2026-02-10T09:00:00Z", commit=True)
    prior_two = bare_rental_row(store, beta, "2026-02-12T09:00:00Z", commit=True)
    instant_charge_row(store, prior_one, "rental", 30000, "2026-02-10T09:00:00Z", commit=True)
    instant_charge_row(store, prior_one, "rental", -1000, "2026-02-11T09:00:00Z", commit=True)
    instant_charge_row(store, prior_two, "late", 2000, "2026-02-12T09:00:00Z", commit=True)
    current_one = bare_rental_row(store, acme, "2026-03-10T09:00:00Z", commit=True)
    current_two = bare_rental_row(store, beta, "2026-03-12T09:00:00Z", commit=True)
    current_three = bare_rental_row(store, acme, "2026-03-15T09:00:00Z", commit=True)
    instant_charge_row(store, current_one, "rental", 45000, "2026-03-10T09:00:00Z", commit=True)
    instant_charge_row(store, current_one, "rental", -2000, "2026-03-11T09:00:00Z", commit=True)
    instant_charge_row(store, current_two, "late", 3000, "2026-03-12T09:00:00Z", commit=True)
    instant_charge_row(store, current_two, "damage", 5000, "2026-03-12T10:00:00Z", commit=True)
    instant_charge_row(store, current_three, "delivery", 1000, "2026-03-15T09:00:00Z", commit=True)
    instant_charge_row(store, current_three, "rental", 99999, "2026-04-01T09:00:00Z", commit=True)
    return store


def test_growth_exact(world: Store) -> None:
    before = audit_count(world)
    report = revenue_growth_report(world, START, END)
    assert audit_count(world) == before
    assert report["prior_starts_at"] == "2026-02-01T00:00:00Z"
    assert report["window_days"] == 28.0
    current, prior = report["current"], report["prior"]
    assert (current["gross_cents"], current["credits_cents"], current["net_cents"]) == (
        54000,
        2000,
        52000,
    )
    assert (prior["gross_cents"], prior["credits_cents"], prior["net_cents"]) == (
        32000,
        1000,
        31000,
    )
    assert current["credit_rate_percent"] == 3.7
    assert current["net_per_day_cents"] == 1857.14
    assert current["annualised_net_cents"] == 677857.14
    totals = report["totals"]
    assert totals["net_change_cents"] == 21000
    assert totals["growth_percent"] == 67.74
    assert totals["gross_growth_percent"] == 68.75
    assert totals["band"] == "surging"
    assert totals["hires"] == 3
    assert totals["prior_hires"] == 2
    assert totals["customers_billed"] == 2
    assert totals["net_per_hire_cents"] == 17333.33
    assert totals["prior_net_per_hire_cents"] == 15500.0
    assert totals["volume_effect_cents"] == 15500.0
    assert totals["rate_effect_cents"] == 5500.0
    assert totals["largest_driver"] == "rental"
    assert totals["reasons"] == []

    kinds = {entry["kind"]: entry for entry in report["by_kind"]}
    assert sum(entry["change_cents"] for entry in kinds.values()) == 21000
    assert kinds["rental"]["current_cents"] == 43000
    assert kinds["rental"]["prior_cents"] == 29000
    assert kinds["rental"]["contribution_percent"] == 66.67
    assert kinds["rental"]["rank"] == 1
    assert kinds["damage"]["band"] == "new"
    assert kinds["damage"]["growth_percent"] is None
    assert kinds["damage"]["contribution_percent"] == 23.81
    assert kinds["late"]["growth_percent"] == 50.0
    assert kinds["cleaning"]["band"] == "dormant"

    months = {entry["month"]: entry for entry in report["by_month"]}
    assert months["2026-02"]["net_cents"] == 31000
    assert months["2026-02"]["growth_percent"] is None
    assert months["2026-03"]["net_cents"] == 52000
    assert months["2026-03"]["growth_percent"] == 67.74


def test_rows_limit(world: Store) -> None:
    limited = revenue_growth_report(world, START, END, limit=2)
    assert [entry["kind"] for entry in limited["by_kind"]] == ["rental", "damage"]
    assert limited["totals"]["net_change_cents"] == 21000
    assert len(revenue_growth_rows(limited)) == 2
    with raises_code(ValidationError, "bad_report"):
        revenue_growth_rows({})


def test_validation(world: Store) -> None:
    assert_growth_validation(revenue_growth_report, world, START, END, bool_limit=True)


def test_empty(store: Store) -> None:
    report = revenue_growth_report(store, START, END)
    assert report["current"]["net_cents"] == 0
    assert report["totals"]["growth_percent"] is None
    assert report["totals"]["band"] == "dormant"
    assert report["totals"]["volume_effect_cents"] is None
    assert report["totals"]["largest_driver"] is None
    assert [entry["net_cents"] for entry in report["by_month"]] == [0, 0]
