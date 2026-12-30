"""Depot monthly budgets against maintenance and procurement spend.

Budgets live with the caller, like depot capacity limits: every call
takes a mapping of depot code to that depot's budget for the month,
either as a single total in integer cents or as a mapping with any of
``maintenance_cents``, ``procurement_cents`` and ``total_cents``, for
example::

    {"NORTH": 500000, "SOUTH": {"maintenance_cents": 80000,
                                 "procurement_cents": 200000}}

A depot absent from the mapping has no budget: the report says
``budget_cents: None`` and ``status: "no_budget"`` rather than
inventing a figure, while its spend is still shown. Naming a depot
that does not exist is a typed error, so a mistyped code cannot
masquerade as an unbudgeted depot. When only the two component
budgets are given, the total budget is their sum; when a total is
given alongside components, each is judged on its own and they need
not add up, because a depot may hold a contingency inside its total.

The month is the UTC calendar month, half-open from its first instant
to the first instant of the next month.

Maintenance spend counts ``done`` orders starting in the month,
attributed to the asset's current depot, the same rule as
:func:`kitward.reports.depot_profit`. Work scheduled or in progress
starting in the month is not spend yet; it is reported separately as
``maintenance_committed_cents`` so a depot can see what is already
booked against the rest of the month. Cancelled orders count nowhere.

Procurement spend is recognised when an order is placed:
``placed``, ``partially_received`` and ``received`` orders whose
``ordered_at`` falls in the month, at quantity times unit cost per
line. Drafts are not spend and cancelled orders never became spend.
A purchase order names no depot, so attribution follows the goods:
units already received are attributed to the current depot of the
asset each unit became, identified through the ``asset.create``
audit row receiving writes. Units not yet received, and received
units whose audit row cannot be matched, are reported once as
``unattributed_procurement_cents`` instead of being guessed into a
depot, so attributed plus unattributed always reconciles to the
month's ordered total. Because recognition is at order time, a unit
received in a later month still counts against the month it was
ordered in.

Variance is ``budget - spend`` and goes negative when a depot is
over. Status is ``over`` above budget, ``at_risk`` at or above 90%
of budget, ``under`` below that, and ``no_budget`` without a budget.
The report is read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.budget_spend import (
    COMMITTED_MAINTENANCE_STATUSES,
    COMMITTED_ORDER_STATUSES,
)
from kitward.budget_spend import (
    maintenance_spend as _maintenance_spend,
)
from kitward.budget_spend import (
    procurement_spend as _procurement_spend,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.ledger import require_storable_cents
from kitward.money import require_cents
from kitward.store import Store
from kitward.trend_support import percent as _percent
from kitward.validation import require_code, require_int

__all__ = [
    "COMMITTED_MAINTENANCE_STATUSES",
    "COMMITTED_ORDER_STATUSES",
    "budget_report",
    "budget_rows",
    "validate_budgets",
]

_BUDGET_FIELDS = ("maintenance_cents", "procurement_cents", "total_cents")
# At or above this share of budget a depot is flagged at risk.
_AT_RISK_PERCENT = 90


def _checked_amount(value: Any, *, field: str) -> int:
    return require_storable_cents(require_cents(value, field=field, minimum=0), field=field)


def validate_budgets(store: Store, budgets: Mapping[str, Any]) -> dict[str, dict[str, int | None]]:
    """Check a budgets mapping and return it normalised.

    Each depot maps to a total in cents or to a mapping holding any of
    ``maintenance_cents``, ``procurement_cents`` and ``total_cents``.
    The normalised form always carries all three keys, with ``None``
    where no figure was given; a total implied by both components is
    filled in as their sum. Codes are trimmed, duplicates after
    trimming and unknown depots are refused. Stores nothing.
    """
    if not isinstance(budgets, Mapping):
        raise ValidationError(
            f"budgets must map depot codes to budgets, got {budgets!r}",
            code="bad_budgets",
        )
    normalised: dict[str, dict[str, int | None]] = {}
    for depot_code, raw in budgets.items():
        depot = require_code(depot_code, field="depot code")
        if depot in normalised:
            raise ValidationError(
                f"budgets list depot {depot!r} more than once", code="duplicate_depot"
            )
        entry: dict[str, int | None] = {field: None for field in _BUDGET_FIELDS}
        if isinstance(raw, Mapping):
            unknown = sorted(set(raw) - set(_BUDGET_FIELDS))
            if unknown:
                raise ValidationError(
                    f"budget for depot {depot!r} has unknown fields: {', '.join(unknown)}",
                    code="unknown_field",
                )
            if not raw:
                raise ValidationError(
                    f"budget for depot {depot!r} names no figure", code="bad_budgets"
                )
            for field in _BUDGET_FIELDS:
                if field in raw:
                    entry[field] = _checked_amount(raw[field], field=f"{depot} {field}")
        else:
            entry["total_cents"] = _checked_amount(raw, field=f"{depot} budget")
        if (
            entry["total_cents"] is None
            and entry["maintenance_cents"] is not None
            and entry["procurement_cents"] is not None
        ):
            entry["total_cents"] = entry["maintenance_cents"] + entry["procurement_cents"]
        normalised[depot] = entry

    known_depots = {str(row["code"]) for row in store.fetch_all("SELECT code FROM depots")}
    unknown_depots = sorted(set(normalised) - known_depots)
    if unknown_depots:
        raise NotFoundError(
            f"no depot with code {', '.join(repr(code) for code in unknown_depots)}",
            code="depot_not_found",
        )
    return normalised


def _month_window(year: int, month: int) -> tuple[str, str]:
    """Half-open UTC text bounds for a calendar month."""
    checked_year = require_int(year, field="year", minimum=1970, maximum=9999)
    checked_month = require_int(month, field="month", minimum=1, maximum=12)
    start = f"{checked_year:04d}-{checked_month:02d}-01T00:00:00Z"
    if checked_month == 12:
        if checked_year == 9999:
            # No representable next month; a bound past the last second
            # of the last day keeps the half-open comparison exact.
            return start, "9999-12-31T23:59:60Z"
        end = f"{checked_year + 1:04d}-01-01T00:00:00Z"
    else:
        end = f"{checked_year:04d}-{checked_month + 1:02d}-01T00:00:00Z"
    return start, end


def _variance(budget: int | None, spend: int) -> dict[str, Any]:
    """Budget-versus-spend figures and the variance flag for one line."""
    if budget is None:
        status = "no_budget"
    elif spend > budget:
        status = "over"
    elif budget > 0 and spend * 100 >= budget * _AT_RISK_PERCENT:
        status = "at_risk"
    else:
        status = "under"
    return {
        "budget_cents": budget,
        "spend_cents": spend,
        "variance_cents": None if budget is None else budget - spend,
        "over_budget": budget is not None and spend > budget,
        "over_by_cents": 0 if budget is None else max(0, spend - budget),
        "utilisation_percent": None if budget is None else _percent(spend, budget),
        "status": status,
    }


def budget_report(
    store: Store, budgets: Mapping[str, Any], year: int, month: int
) -> dict[str, Any]:
    """One month's depot spend against ``budgets``, exact cents throughout.

    Every registered depot appears in code order, budgeted or not.
    Each depot row carries maintenance, procurement and total lines
    (budget, spend, variance, over flag, utilisation, status), the
    committed maintenance already booked into the month, and the
    counts behind the spend. Totals sum budgets only over depots that
    have one and pair them with those depots' spend, while spend
    totals cover every depot plus unattributed procurement. Read-only.
    """
    checked = validate_budgets(store, budgets)
    start, end = _month_window(year, month)
    maintenance, committed, maintenance_counts = _maintenance_spend(store, start, end)
    procurement, procurement_orders, unattributed, ordered = _procurement_spend(store, start, end)

    depot_rows: list[dict[str, Any]] = []
    for depot in store.fetch_all("SELECT id, code, name, active FROM depots ORDER BY code"):
        depot_id = int(depot["id"])
        code = str(depot["code"])
        budget = checked.get(code, {field: None for field in _BUDGET_FIELDS})
        maintenance_cents = maintenance.get(depot_id, 0)
        procurement_cents = procurement.get(depot_id, 0)
        depot_rows.append(
            {
                "depot_code": code,
                "depot_name": str(depot["name"]),
                "depot_active": bool(depot["active"]),
                "maintenance": _variance(budget["maintenance_cents"], maintenance_cents),
                "procurement": _variance(budget["procurement_cents"], procurement_cents),
                "total": _variance(budget["total_cents"], maintenance_cents + procurement_cents),
                "maintenance_committed_cents": committed.get(depot_id, 0),
                "maintenance_orders": maintenance_counts.get(depot_id, 0),
                "procurement_orders": procurement_orders.get(depot_id, 0),
            }
        )

    def totals_for(component: str) -> dict[str, Any]:
        budgeted = [row for row in depot_rows if row[component]["budget_cents"] is not None]
        budget = sum(row[component]["budget_cents"] for row in budgeted) if budgeted else None
        budgeted_spend = sum(row[component]["spend_cents"] for row in budgeted)
        line = _variance(budget, budgeted_spend)
        line["spend_cents"] = sum(row[component]["spend_cents"] for row in depot_rows)
        line["budgeted_spend_cents"] = budgeted_spend
        line["budgeted_depots"] = [row["depot_code"] for row in budgeted]
        return line

    totals = {
        "maintenance": totals_for("maintenance"),
        "procurement": totals_for("procurement"),
        "total": totals_for("total"),
        "maintenance_committed_cents": sum(
            row["maintenance_committed_cents"] for row in depot_rows
        ),
        "unattributed_procurement_cents": unattributed,
        "ordered_procurement_cents": ordered,
        "grand_spend_cents": sum(row["total"]["spend_cents"] for row in depot_rows) + unattributed,
    }
    return {
        "year": year,
        "month": month,
        "starts_at": start,
        "ends_at": end,
        "depots": depot_rows,
        "totals": totals,
        "over_budget_depots": [
            row["depot_code"] for row in depot_rows if row["total"]["over_budget"]
        ],
        "at_risk_depots": [
            row["depot_code"] for row in depot_rows if row["total"]["status"] == "at_risk"
        ],
        "over_budget": any(row["total"]["over_budget"] for row in depot_rows),
    }


def budget_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a budget report to one row per depot.

    The flat shape renders directly as CSV or a table. A mapping that
    did not come from :func:`budget_report` is refused rather than
    guessed at.
    """
    depots = report.get("depots") if isinstance(report, Mapping) else None
    if not isinstance(depots, list):
        raise ValidationError("report must come from budget_report", code="bad_report")
    rows: list[dict[str, Any]] = []
    for depot in depots:
        if not isinstance(depot, Mapping) or not isinstance(depot.get("total"), Mapping):
            raise ValidationError("report must come from budget_report", code="bad_report")
        rows.append(
            {
                "depot_code": depot["depot_code"],
                "budget_cents": depot["total"]["budget_cents"],
                "maintenance_spend_cents": depot["maintenance"]["spend_cents"],
                "procurement_spend_cents": depot["procurement"]["spend_cents"],
                "spend_cents": depot["total"]["spend_cents"],
                "variance_cents": depot["total"]["variance_cents"],
                "utilisation_percent": depot["total"]["utilisation_percent"],
                "status": depot["total"]["status"],
                "maintenance_committed_cents": depot["maintenance_committed_cents"],
            }
        )
    return rows
