"""One trend command: four metrics registered, none invented.

Trend reports are ``report trend --metric M --scope S [--rows]``
over revenue, profit, utilization and damage. These tests pin the
registry to exactly those combinations, refuse the ones that never
existed and the seventeen removed metrics by name (with the
ordinary report for the topic), and check hand-calculated figures
through the new path.
"""

from __future__ import annotations

import argparse
import importlib
from typing import Any

import pytest

from conftest import insert_charge
from kitward import trend_registry
from kitward.cli import build_parser
from kitward.errors import ValidationError
from kitward.store import Store
from trend_seeders import TREND_MAY_END, TREND_START, hire_span, seed_asset_trend_registry


def test_every_existing_combination_is_registered() -> None:
    registered = trend_registry.registered()
    assert len(registered) == 20
    assert trend_registry.METRICS == (
        "damage",
        "profit",
        "revenue",
        "utilization",
        "utilization-weekly",
    )
    assert trend_registry.scopes_for("utilization-weekly") == ("category", "kit")
    assert trend_registry.scopes_for("utilization") == ("asset", "category", "depot")
    assert trend_registry.scopes_for("revenue") == (
        "asset",
        "category",
        "customer",
        "depot",
        "kit",
    )
    for metric, scope in registered:
        entry = trend_registry.entry_for(metric, scope)
        module = importlib.import_module(f"kitward.{entry.module}")
        assert callable(getattr(module, entry.report)), (metric, scope)
        assert callable(getattr(module, entry.rows)), (metric, scope)


@pytest.mark.parametrize(
    ("metric", "scope"),
    [("damage", "shop"), ("utilization", "customer"), ("profit", "shop")],
)
def test_missing_combination_is_refused_by_name(metric: str, scope: str) -> None:
    with pytest.raises(ValidationError) as caught:
        trend_registry.entry_for(metric, scope)
    assert metric in str(caught.value) and scope in str(caught.value)


def test_one_trend_command_and_no_old_ones() -> None:
    report = None
    for action in build_parser()._actions:
        if isinstance(action, argparse._SubParsersAction):
            report = action.choices["report"]
    assert report is not None
    names: set[str] = set()
    trend_help = ""
    for action in report._actions:
        if isinstance(action, argparse._SubParsersAction):
            names = set(action.choices)
            trend_help = action.choices["trend"].format_help()
    assert "trend" in names
    assert [name for name in names if name.endswith("-trend")] == []
    assert [name for name in names if name.endswith("-trend-rows")] == []
    for metric in ("revenue", "profit", "utilization", "damage"):
        assert metric in trend_help


@pytest.fixture()
def world(store: Store) -> Store:
    customer, gen1, _gen2, _saw, _old, _idle = seed_asset_trend_registry(store)
    hire_span(store, 1, customer, [gen1], "2026-01-02T09:00:00Z", "2026-04-09T09:00:00Z", 50_000)
    insert_charge(store, 1, "rental", 10_000, "2026-01-05T09:00:00Z")
    insert_charge(store, 1, "rental", 20_000, "2026-02-05T09:00:00Z")
    return store


def _run(world: Store, metric: str, scope: str, **options: Any) -> Any:
    base: dict[str, Any] = {"starts_at": TREND_START, "ends_at": TREND_MAY_END}
    return trend_registry.run_trend(
        world, metric, scope, rows=bool(options.pop("rows", False)), options={**base, **options}
    )


def test_revenue_by_asset_figures(world: Store) -> None:
    report = _run(world, "revenue", "asset")
    # Hand figures: 100.00 of rental in January, 200.00 in February.
    assert [month["net_revenue_cents"] for month in report["fleet_months"]] == [
        10_000,
        20_000,
        0,
        0,
    ]
    assert report["totals"]["net_revenue_cents"] == 30_000
    rows = _run(world, "revenue", "asset", rows=True)
    gen1 = [row for row in rows if row["asset_code"] == "GEN-1"]
    assert [row["net_revenue_cents"] for row in gen1] == [10_000, 20_000, 0, 0]
    assert gen1[1]["cumulative_net_cents"] == 30_000


def test_removed_metric_is_refused_with_the_ordinary_report(world: Store) -> None:
    with pytest.raises(ValidationError) as caught:
        _run(world, "tax", "asset")
    message = str(caught.value)
    assert "revenue, profit, utilization and damage" in message
    assert "report tax" in message


def test_window_report_without_window_is_refused_by_name(world: Store) -> None:
    with pytest.raises(ValidationError, match=r"revenue.*asset.*--from and --to"):
        trend_registry.run_trend(world, "revenue", "asset", rows=False, options={})
