"""Depot benchmark ranking: every depot against the fleet it belongs to.

Figures come from :func:`kitward.depot_performance.depot_scorecard`
unchanged, so a benchmark row can never disagree with the scorecard
for the same half-open window. Each real depot is measured against
the fleet benchmark (asset-weighted totals of the real depots) and
the median depot, then ranked by a transparent composite score. The
``unattributed`` pseudo-depot is never ranked; its revenue and
profit are reported separately and the totals reconcile with the
scorecard once it is added back. Survey figures follow the
scorecard convention; the benchmark average is its headline, where
each survey counts once.

Composite score, renormalised to 100 over the components a depot
has evidence for: utilization 35 (booked share relative to the
fleet share, full marks at one and a half times the benchmark),
profitability 35 (profit per asset on the same scale; when the
fleet figure is not positive a ratio would invert its meaning, so
a sign band applies instead: positive full marks, zero half,
negative none), reliability 20 (one minus the overdue line rate)
and maintenance efficiency 10 (one minus maintenance as a share of
revenue, capped at the whole of revenue). A depot with no available
component is ``unrated`` with no score or rank, never a fabricated
zero. Ranking is by exact score, then profit, then depot code.
Ratios are exact fractions; presentation rounds half-up to two
decimals and never feeds back into a decision.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward import depot_performance
from kitward.customer_acquisition_support import median as _median
from kitward.depot_benchmark_entry import entry as _entry
from kitward.depot_benchmark_scoring import _COMPONENT_MAX as _COMPONENT_MAX
from kitward.depot_benchmark_scoring import _RELATIVE_CAP as _RELATIVE_CAP
from kitward.depot_benchmark_scoring import _present as _present
from kitward.depot_benchmark_scoring import _relative_points as _relative_points
from kitward.depot_benchmark_scoring import _two_decimals as _two_decimals
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.trend_support import checked_limit as _checked_limit
from kitward.validation import require_code

Instant = datetime | str


def depot_benchmark(
    store: Store, starts_at: Instant, ends_at: Instant, *, limit: int | None = None
) -> dict[str, Any]:
    """Ranked depot benchmark for the half-open window. Read-only.

    ``limit`` caps the ranked list after ranking; benchmark and
    totals always cover every depot.
    """
    checked_limit = _checked_limit(limit)
    scorecard = depot_performance.depot_scorecard(store, starts_at, ends_at)
    rows = [row for row in scorecard["depots"] if row["depot_code"] != "unattributed"]
    unattributed = next(
        (row for row in scorecard["depots"] if row["depot_code"] == "unattributed"),
        None,
    )

    asset_count = sum(int(row["asset_count"]) for row in rows)
    booked = sum(int(row["booked_seconds"]) for row in rows)
    capacity = sum(int(row["capacity_seconds"]) for row in rows)
    revenue = sum(int(row["revenue_cents"]) for row in rows)
    maintenance = sum(int(row["maintenance_cost_cents"]) for row in rows)
    profit = sum(int(row["profit_cents"]) for row in rows)
    due = sum(int(row["due_lines"]) for row in rows)
    overdue = sum(int(row["overdue_lines"]) for row in rows)

    fleet_utilization = Fraction(booked, capacity) if capacity else None
    fleet_profit_per_asset = Fraction(profit, asset_count) if asset_count else None
    fleet_overdue_rate = Fraction(overdue, due) if due else None

    utilizations = [
        Fraction(int(row["booked_seconds"]), int(row["capacity_seconds"]))
        for row in rows
        if int(row["capacity_seconds"]) > 0
    ]
    profits_per_asset = [
        Fraction(int(row["profit_cents"]), int(row["asset_count"]))
        for row in rows
        if int(row["asset_count"]) > 0
    ]
    median_utilization = _median(utilizations)
    median_profit_per_asset = _median(profits_per_asset)

    benchmark = {
        "asset_count": asset_count,
        "booked_seconds": booked,
        "capacity_seconds": capacity,
        "utilization_percent": _present(
            fleet_utilization * 100 if fleet_utilization is not None else None
        ),
        "median_utilization_percent": _present(
            median_utilization * 100 if median_utilization is not None else None
        ),
        "revenue_cents": revenue,
        "maintenance_cost_cents": maintenance,
        "profit_cents": profit,
        "profit_per_asset_cents": _present(fleet_profit_per_asset),
        "median_profit_per_asset_cents": _present(median_profit_per_asset),
        "revenue_per_booked_day_cents": _present(
            Fraction(revenue * 86400, booked) if booked else None
        ),
        "profit_per_booked_day_cents": _present(
            Fraction(profit * 86400, booked) if booked else None
        ),
        "due_lines": due,
        "overdue_lines": overdue,
        "overdue_rate_percent": _present(
            fleet_overdue_rate * 100 if fleet_overdue_rate is not None else None
        ),
        "survey_count": scorecard["totals"]["survey_count"],
        "survey_average_score": scorecard["totals"]["survey_average_score"],
        "survey_low_score_count": scorecard["totals"]["survey_low_score_count"],
    }

    entries = [
        _entry(
            row,
            fleet_utilization=fleet_utilization,
            fleet_profit_per_asset=fleet_profit_per_asset,
            fleet_overdue_rate=fleet_overdue_rate,
            fleet_revenue=revenue,
            fleet_profit=profit,
        )
        for row in rows
    ]

    rated = [entry for entry in entries if entry["_exact_score"] is not None]
    unrated = [entry for entry in entries if entry["_exact_score"] is None]
    rated.sort(
        key=lambda entry: (-entry["_exact_score"], -entry["profit_cents"], entry["depot_code"])
    )
    unrated.sort(key=lambda entry: entry["depot_code"])
    for position, entry in enumerate(rated, start=1):
        entry["rank"] = position
        entry["percentile"] = (
            _two_decimals(Fraction((len(rated) - position) * 100, len(rated) - 1))
            if len(rated) > 1
            else 100.0
        )
    ranked = rated + unrated
    for entry in ranked:
        del entry["_exact_score"]
        for component in entry["components"].values():
            del component["_exact"]

    returned = ranked[:checked_limit] if checked_limit is not None else ranked
    unattributed_revenue = int(unattributed["revenue_cents"]) if unattributed else 0
    unattributed_profit = int(unattributed["profit_cents"]) if unattributed else 0
    return {
        "starts_at": scorecard["starts_at"],
        "ends_at": scorecard["ends_at"],
        "window_seconds": scorecard["window_seconds"],
        "depots": returned,
        "benchmark": benchmark,
        "totals": {
            "depot_count": len(rows),
            "rated_count": len(rated),
            "unrated_count": len(unrated),
            "returned_count": len(returned),
            "truncated": len(returned) < len(ranked),
            "asset_count": asset_count,
            "booked_seconds": booked,
            "capacity_seconds": capacity,
            "revenue_cents": revenue,
            "maintenance_cost_cents": maintenance,
            "profit_cents": profit,
            "due_lines": due,
            "overdue_lines": overdue,
            "unattributed_revenue_cents": unattributed_revenue,
            "unattributed_profit_cents": unattributed_profit,
            "revenue_including_unattributed_cents": revenue + unattributed_revenue,
            "profit_including_unattributed_cents": profit + unattributed_profit,
            "leader_code": rated[0]["depot_code"] if rated else None,
            "laggard_code": rated[-1]["depot_code"] if rated else None,
        },
        "survey_unreadable_records": scorecard["survey_unreadable_records"],
    }


def depot_benchmark_entry(
    store: Store, depot_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One depot's benchmark row, keeping its fleet rank.

    Unknown codes are ``depot_not_found``, never a zero-filled row.
    """
    code = require_code(depot_code, field="depot_code")
    found = store.fetch_one("SELECT code FROM depots WHERE code = ?", (code,))
    if found is None:
        raise NotFoundError(f"no depot with code {code!r}", code="depot_not_found")
    report = depot_benchmark(store, starts_at, ends_at)
    entry = next(row for row in report["depots"] if row["depot_code"] == code)
    return {
        "starts_at": report["starts_at"],
        "ends_at": report["ends_at"],
        "window_seconds": report["window_seconds"],
        "depot": entry,
        "benchmark": report["benchmark"],
    }


def benchmark_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a benchmark report to one scalar row per depot."""
    depots = report.get("depots")
    if not isinstance(depots, list) or not all(
        isinstance(row, Mapping) and "depot_code" in row and "components" in row for row in depots
    ):
        raise ValidationError("benchmark_rows needs a depot_benchmark result", code="bad_report")
    rows: list[dict[str, Any]] = []
    for row in depots:
        flat = {key: value for key, value in row.items() if key not in {"components", "reasons"}}
        for name, component in row["components"].items():
            flat[f"{name}_points"] = component["points"]
        flat["reasons"] = ";".join(row["reasons"])
        rows.append(flat)
    return rows
