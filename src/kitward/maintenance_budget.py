"""Category maintenance budgets with pacing and projection.

Budgets live with the caller, like depot budgets: a mapping of category code to
its maintenance budget for the window, a single total in integer cents or a
mapping with any of ``preventive_cents``, ``corrective_cents``, ``total_cents``::

    {"POWER": {"preventive_cents": 120000, "corrective_cents": 80000}, "TOOL": 50000}

An absent category has no budget (``budget_cents: None``, ``"no_budget"``) while
its spend still shows; an unknown category is a typed error. Both components
alone imply the total as their sum; an explicit total is judged on its own and
need not add up, because a category may hold a contingency inside it.

The window is half-open. Actual spend counts ``done`` orders *starting* in the
window at final cost, the depot-budget recognition rule. An order is preventive
when its kind matches a service-plan name for the same asset, case-insensitively
(inactive plans still classify, as in the ROI report); the rest are corrective.
Open orders starting in the window are ``committed_cents``, not spend yet;
cancelled orders are only a count. Attribution follows the asset's current
category and depot, the documented register limit.

Pacing judges spend at ``as_of`` (window end by default). Expected spend is the
budget times the elapsed share, half-up to cents; ``pace_variance_cents`` is
expected minus actual, so negative means ahead of the clock. Burn rate is
actual per elapsed day; the projection scales actual by window over elapsed,
exact fractions presented half-up, ``None`` before the start and the actual
itself at or after the end. It is a straight-line run rate, not a failure
forecast. Status is ``over`` above budget, ``at_risk`` at or above 90%,
``under`` below, ``no_budget`` without one, for actual and projected alike.
Totals pair budgets only with budgeted categories' spend. Read-only.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from fractions import Fraction
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.maintenance_budget_cohort import load as _load
from kitward.maintenance_budget_lines import BUDGET_FIELDS as _BUDGET_FIELDS
from kitward.maintenance_budget_lines import COMPONENTS as _COMPONENTS
from kitward.maintenance_budget_lines import Instant, validate_budgets
from kitward.maintenance_budget_lines import blank as _blank
from kitward.maintenance_budget_lines import checked_limit as _checked_limit
from kitward.maintenance_budget_lines import instant as _instant
from kitward.maintenance_budget_lines import line as _line
from kitward.maintenance_budget_lines import percent as _percent
from kitward.maintenance_budget_lines import two_places as _two_places
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import require_window_cap
from kitward.validation import require_code

__all__ = [
    "Instant",
    "category_maintenance_budget",
    "maintenance_budget_report",
    "maintenance_budget_rows",
    "validate_budgets",
]


def maintenance_budget_report(
    store: Store,
    budgets: Mapping[str, Any],
    starts_at: Instant,
    ends_at: Instant,
    *,
    as_of: Instant | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Category spend against ``budgets``, ranked by actual spend.

    ``as_of`` (window end by default) is clamped into the window for
    pacing; ``limit`` caps the top-assets list only. Read-only.
    """
    checked = validate_budgets(store, budgets)
    start = _instant(starts_at, field="starts_at")
    end = _instant(ends_at, field="ends_at")
    if end <= start:
        raise ValidationError("window must end after it starts", code="bad_window")
    window_seconds = int((end - start).total_seconds())
    require_window_cap(start, end)
    judged = end if as_of is None else _instant(as_of, field="as_of")
    cap = _checked_limit(limit)
    elapsed_seconds = min(max(int((judged - start).total_seconds()), 0), window_seconds)
    elapsed = Fraction(elapsed_seconds, window_seconds)
    remaining_days = Fraction(window_seconds - elapsed_seconds, 86400)
    start_text, end_text = format_instant(start), format_instant(end)

    cohort = _load(store, start_text, end_text)
    by_category = cohort.by_category
    by_depot = cohort.by_depot
    by_kind = cohort.by_kind
    by_asset = cohort.by_asset

    def figures(bucket: Mapping[str, Any]) -> dict[str, int]:
        p, c = int(bucket["preventive_cents"]), int(bucket["corrective_cents"])
        pc, cc = (
            int(bucket["preventive_committed_cents"]),
            int(bucket["corrective_committed_cents"]),
        )
        return {
            "preventive": p,
            "corrective": c,
            "total": p + c,
            "preventive_committed": pc,
            "corrective_committed": cc,
            "total_committed": pc + cc,
        }

    category_rows: list[dict[str, Any]] = []
    for category_data in store.fetch_all("SELECT code, name FROM categories ORDER BY code"):
        code = str(category_data["code"])
        bucket = by_category.get(code, _blank())
        spend = figures(bucket)
        budget = checked.get(code, {field: None for field in _BUDGET_FIELDS})
        lines = {
            component: _line(
                budget[f"{component}_cents"],
                spend[component],
                spend[f"{component}_committed"],
                elapsed=elapsed,
                remaining_days=remaining_days,
            )
            for component in _COMPONENTS
        }
        total_line = lines["total"]
        remaining = total_line["remaining_after_committed_cents"]
        flags = (
            ("over_budget", total_line["over_budget"]),
            ("projected_over", total_line["projected_status"] == "over"),
            ("committed_exceeds_remaining", remaining is not None and remaining < 0),
            ("no_budget", budget["total_cents"] is None),
            (
                "corrective_dominant",
                spend["total"] > 0 and spend["corrective"] * 2 > spend["total"],
            ),
            ("no_spend", spend["total"] == 0),
        )
        reasons = [name for name, flagged in flags if flagged]
        order_count = bucket["preventive_orders"] + bucket["corrective_orders"]
        average = None if order_count == 0 else _two_places(Fraction(spend["total"], order_count))
        burn = (
            None
            if elapsed_seconds == 0
            else _two_places(Fraction(spend["total"] * 86400, elapsed_seconds))
        )
        category_rows.append(
            {
                "category_code": code,
                "category_name": str(category_data["name"]),
                **lines,
                "orders": bucket["preventive_orders"] + bucket["corrective_orders"],
                "preventive_orders": bucket["preventive_orders"],
                "corrective_orders": bucket["corrective_orders"],
                "open_orders": bucket["open_orders"],
                "cancelled_orders": bucket["cancelled_orders"],
                "average_order_cost_cents": average,
                "burn_rate_cents_per_day": burn,
                "reasons": reasons,
            }
        )
    fleet_actual = sum(row["total"]["actual_cents"] for row in category_rows)
    for row in category_rows:
        row["share_of_actual_percent"] = _percent(row["total"]["actual_cents"], fleet_actual)
    category_rows.sort(key=lambda row: (-row["total"]["actual_cents"], row["category_code"]))

    def totals_for(component: str) -> dict[str, Any]:
        budgeted = [row for row in category_rows if row[component]["budget_cents"] is not None]
        budget_total = sum(row[component]["budget_cents"] for row in budgeted) if budgeted else None
        budgeted_actual = sum(row[component]["actual_cents"] for row in budgeted)
        budgeted_committed = sum(row[component]["committed_cents"] for row in budgeted)
        line = _line(
            budget_total,
            budgeted_actual,
            budgeted_committed,
            elapsed=elapsed,
            remaining_days=remaining_days,
        )
        line["actual_cents"] = sum(row[component]["actual_cents"] for row in category_rows)
        line["committed_cents"] = sum(row[component]["committed_cents"] for row in category_rows)
        line["budgeted_actual_cents"] = budgeted_actual
        line["budgeted_committed_cents"] = budgeted_committed
        line["budgeted_categories"] = [row["category_code"] for row in budgeted]
        return line

    def rollup(rows: Mapping[str, Mapping[str, Any]], key: str) -> list[dict[str, Any]]:
        finished = []
        for code, bucket in rows.items():
            spend = figures(bucket)
            finished.append(
                {
                    key: code,
                    "preventive_cents": spend["preventive"],
                    "corrective_cents": spend["corrective"],
                    "actual_cents": spend["total"],
                    "committed_cents": spend["total_committed"],
                    "orders": bucket["preventive_orders"] + bucket["corrective_orders"],
                    "open_orders": bucket["open_orders"],
                    "cancelled_orders": bucket["cancelled_orders"],
                    "share_of_actual_percent": _percent(spend["total"], fleet_actual),
                }
            )
        finished.sort(key=lambda row: (-row["actual_cents"], row[key]))
        return finished

    depot_rows = rollup(
        {
            str(row["code"]): by_depot.get(str(row["code"]), _blank())
            for row in store.fetch_all("SELECT code FROM depots")
        },
        "depot_code",
    )
    kind_rows = rollup(by_kind, "kind")
    for row in kind_rows:
        source = by_kind[str(row["kind"]).casefold()]
        row["kind"] = source["kind"]
        row["preventive"] = source["preventive"]
    asset_rows = rollup(by_asset, "asset_code")
    for row in asset_rows:
        row["category_code"] = by_asset[str(row["asset_code"])]["category_code"]
        row["depot_code"] = by_asset[str(row["asset_code"])]["depot_code"]
    asset_rows.sort(key=lambda r: (-r["actual_cents"], -r["committed_cents"], r["asset_code"]))

    def codes(flagged: Callable[[dict[str, Any]], bool]) -> list[str]:
        return [row["category_code"] for row in category_rows if flagged(row["total"])]

    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "as_of": format_instant(judged),
        "window_days": _two_places(Fraction(window_seconds, 86400)),
        "elapsed_days": _two_places(Fraction(elapsed_seconds, 86400)),
        "remaining_days": _two_places(remaining_days),
        "elapsed_percent": _two_places(elapsed * 100),
        "categories": category_rows,
        "totals": {component: totals_for(component) for component in _COMPONENTS},
        "by_depot": depot_rows,
        "by_kind": kind_rows,
        "top_assets": asset_rows if cap is None else asset_rows[:cap],
        "over_budget_categories": codes(lambda line: line["over_budget"]),
        "projected_over_categories": codes(lambda line: line["projected_status"] == "over"),
        "at_risk_categories": codes(lambda line: line["status"] == "at_risk"),
        "over_budget": any(row["total"]["over_budget"] for row in category_rows),
    }


def category_maintenance_budget(
    store: Store,
    budgets: Mapping[str, Any],
    category_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    as_of: Instant | None = None,
) -> dict[str, Any]:
    """One category's budget row, keeping its fleet rank."""
    if not isinstance(category_code, str):
        raise ValidationError("category_code must be a category code", code="bad_code")
    code = require_code(category_code, field="category_code")
    report = maintenance_budget_report(store, budgets, starts_at, ends_at, as_of=as_of)
    for rank, row in enumerate(report["categories"], start=1):
        if row["category_code"] == code:
            head = {key: report[key] for key in ("starts_at", "ends_at", "as_of")}
            return {**head, "rank": rank, **row}
    raise NotFoundError(f"no category with code {code!r}", code="category_not_found")


def maintenance_budget_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a report to one row per category; foreign maps refused."""
    categories = report.get("categories") if isinstance(report, Mapping) else None
    if not isinstance(categories, list):
        raise ValidationError("report must come from maintenance_budget_report", code="bad_report")
    rows: list[dict[str, Any]] = []
    for category in categories:
        if not isinstance(category, Mapping) or not isinstance(category.get("total"), Mapping):
            raise ValidationError(
                "report must come from maintenance_budget_report", code="bad_report"
            )
        total = category["total"]
        fields = (
            "budget_cents",
            "actual_cents",
            "committed_cents",
            "variance_cents",
            "utilisation_percent",
            "status",
            "expected_cents",
            "pace_variance_cents",
            "projected_cents",
            "projected_status",
        )
        rows.append(
            {
                "category_code": category["category_code"],
                "preventive_cents": category["preventive"]["actual_cents"],
                "corrective_cents": category["corrective"]["actual_cents"],
                **{field: total[field] for field in fields},
                "orders": category["orders"],
                "open_orders": category["open_orders"],
            }
        )
    return rows
