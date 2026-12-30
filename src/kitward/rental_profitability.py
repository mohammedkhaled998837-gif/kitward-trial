"""Per-rental profitability for a checkout cohort.

Read-only. A rental belongs to the half-open window in which it was
checked out, and every charge recorded against it counts whenever it
was created: a cohort view, not a billing-period view (that is
:func:`kitward.customer_profitability`). A rental still out is
flagged ``provisional``; its late/damage/cleaning charges may not
exist yet.

Money is exact integer cents. Net revenue is gross billed charges
less credits, by kind. Direct costs are the three costs the records
attribute to one hire without guessing: depreciation (lines'
replacement value straight-line over ``life_years`` 365-day years for
the hire duration, checkout to return or to due while out, exact
rational rounded half-up once per rental), write-offs recorded
against the rental (bad debt), and unrecovered damage (inspection
damage linked to the rental beyond net damage charges, floored at
zero). Maintenance order costs are absent on purpose: orders hang
off assets, not hires, and spreading them would invent an
allocation; they live in the maintenance-cost and profit-waterfall
reports. Profit is contribution after capital wear, bad debt and
unrecovered damage, not full net profit.

Settlement sits beside profit, never inside it: linked cash
payments, ordinary refunds and write-offs give the outstanding
balance as the customer ledger defines it, except unlinked payments
cannot be attributed here. Deposit money is custody, reported but
never revenue, cost or settlement. A rental is attributed to the
home depot of its first asset by code (route-sheet convention), so
customer and depot rollups sum back to cohort totals; mixed hires
stay visible through ``asset_codes``. Depot/category are current
register values. Rows rank by profit, then net revenue, then id;
``limit`` caps rows, never totals or rollups.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.rental_profitability_cohort import CHARGE_KINDS as _CHARGE_KINDS
from kitward.rental_profitability_cohort import cohort_rows as _cohort_rows
from kitward.rental_profitability_cohort import line_rows as _line_rows
from kitward.rental_profitability_entry import percent as _percent
from kitward.rental_profitability_entry import rental_entry as _rental_entry
from kitward.rental_profitability_entry import two_decimals as _two_decimals
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import checked_window
from kitward.trend_support import moment as _moment
from kitward.validation import bounded_whole as _checked_int
from kitward.validation import require_choice, require_code

Instant = datetime | str

__all__ = [
    "Instant",
    "profitability_rows",
    "rental_profitability",
    "rental_profitability_report",
]

_MAX_LIFE_YEARS = 100
_STATUSES = ("out", "returned")
_MONEY_FIELDS = (
    "gross_revenue_cents",
    "credits_cents",
    "net_revenue_cents", "cash_payments_cents", "ordinary_refunds_cents",
    "writeoff_cents", "outstanding_cents", "deposit_held_cents",
    "deposit_refunded_cents", "deposit_outstanding_cents",
    "inspection_damage_cents", "unrecovered_damage_cents",
    "depreciation_cents", "direct_costs_cents", "profit_cents",
)  # fmt: skip


def _rollup(entries: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    """Cohort sums grouped by ``key``, worst profit last, reconciling."""
    groups: dict[Any, list[dict[str, Any]]] = {}
    for entry in entries:
        groups.setdefault(entry[key], []).append(entry)
    rows = []
    for name, members in groups.items():
        net = sum(int(member["net_revenue_cents"]) for member in members)
        profit = sum(int(member["profit_cents"]) for member in members)
        rows.append(
            {
                key: name,
                "rental_count": len(members),
                "loss_making_count": sum(1 for m in members if m["band"] == "loss_making"),
                "net_revenue_cents": net,
                "direct_costs_cents": sum(int(m["direct_costs_cents"]) for m in members),
                "profit_cents": profit,
                "margin_percent": _percent(profit, net),
                "outstanding_cents": sum(int(m["outstanding_cents"]) for m in members),
            }
        )
    rows.sort(key=lambda row: (-int(row["profit_cents"]), str(row[key])))
    return rows


def _totals(entries: list[dict[str, Any]]) -> dict[str, Any]:
    totals: dict[str, Any] = {
        "rental_count": len(entries),
        "returned_count": sum(1 for entry in entries if entry["status"] == "returned"),
        "out_count": sum(1 for entry in entries if entry["status"] == "out"),
        "profitable_count": sum(1 for entry in entries if entry["band"] == "profitable"),
        "break_even_count": sum(1 for entry in entries if entry["band"] == "break_even"),
        "loss_making_count": sum(1 for entry in entries if entry["band"] == "loss_making"),
        "hire_seconds": sum(int(entry["hire_seconds"]) for entry in entries),
    }
    for field in _MONEY_FIELDS:
        totals[field] = sum(int(entry[field]) for entry in entries)
    for kind in _CHARGE_KINDS:
        totals[f"{kind}_cents"] = sum(int(entry[f"{kind}_cents"]) for entry in entries)
    profits = sorted(int(entry["profit_cents"]) for entry in entries)
    if profits:
        middle = len(profits) // 2
        median = (
            Fraction(profits[middle])
            if len(profits) % 2
            else Fraction(profits[middle - 1] + profits[middle], 2)
        )
        totals["average_profit_cents"] = _two_decimals(
            Fraction(totals["profit_cents"], len(profits))
        )
        totals["median_profit_cents"] = _two_decimals(median)
    else:
        totals["average_profit_cents"] = None
        totals["median_profit_cents"] = None
    totals["margin_percent"] = _percent(totals["profit_cents"], totals["net_revenue_cents"])
    totals["collection_percent"] = _percent(
        totals["cash_payments_cents"] - totals["ordinary_refunds_cents"],
        totals["net_revenue_cents"],
    )
    return totals


def rental_profitability_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    life_years: int = 10,
    customer_code: str | None = None,
    depot_code: str | None = None,
    status: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked per-rental profitability for rentals checked out in window.

    Instants may be aware datetimes or ISO-8601 text with an offset;
    fractional seconds are refused rather than truncated across a
    boundary. Unknown customer/depot filters are typed not-found,
    never an empty cohort. Read-only.
    """
    start, end, _ = checked_window(starts_at, ends_at, moment_fn=_moment)
    checked_life = _checked_int(life_years, field="life_years", minimum=1, maximum=_MAX_LIFE_YEARS)
    checked_limit = _checked_limit(limit)
    wanted_status = None if status is None else require_choice(status, _STATUSES, field="status")
    wanted_customer = (
        None if customer_code is None else require_code(customer_code, field="customer_code")
    )
    wanted_depot = None if depot_code is None else require_code(depot_code, field="depot_code")
    if (
        wanted_customer is not None
        and store.fetch_one("SELECT id FROM customers WHERE code = ?", (wanted_customer,)) is None
    ):
        raise NotFoundError(
            f"customer {wanted_customer!r} does not exist", code="customer_not_found"
        )
    if (
        wanted_depot is not None
        and store.fetch_one("SELECT id FROM depots WHERE code = ?", (wanted_depot,)) is None
    ):
        raise NotFoundError(f"depot {wanted_depot!r} does not exist", code="depot_not_found")

    start_text, end_text = format_instant(start), format_instant(end)
    lines = _line_rows(store, start_text, end_text)
    entries = [
        _rental_entry(row, lines.get(int(row["rental_id"]), []), checked_life)
        for row in _cohort_rows(store, start_text, end_text)
    ]
    if wanted_customer is not None:
        entries = [entry for entry in entries if entry["customer_code"] == wanted_customer]
    if wanted_depot is not None:
        entries = [entry for entry in entries if entry["depot_code"] == wanted_depot]
    if wanted_status is not None:
        entries = [entry for entry in entries if entry["status"] == wanted_status]

    ranked = sorted(
        entries,
        key=lambda entry: (
            -int(entry["profit_cents"]),
            -int(entry["net_revenue_cents"]),
            int(entry["rental_id"]),
        ),
    )
    for position, entry in enumerate(ranked, start=1):
        entry["rank"] = position
    selected = ranked
    truncated = False
    if checked_limit is not None and len(selected) > checked_limit:
        selected = selected[:checked_limit]
        truncated = True
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "life_years": checked_life,
        "rentals": selected,
        "rental_count": len(selected),
        "truncated": truncated,
        "totals": _totals(entries),
        "by_customer": _rollup(entries, "customer_code"),
        "by_depot": _rollup(entries, "depot_code"),
    }


def rental_profitability(store: Store, rental_id: int, *, life_years: int = 10) -> dict[str, Any]:
    """One rental's entry; unknown ``rental_not_found``, absurd ``bad_int``."""
    checked_id = _checked_int(rental_id, field="rental_id", minimum=1, maximum=2**63 - 1)
    checked_life = _checked_int(life_years, field="life_years", minimum=1, maximum=_MAX_LIFE_YEARS)
    # An empty window plus the id selects exactly this rental through
    # the same cohort machinery, whatever its checkout instant.
    lines = _line_rows(store, "", "", rental_id=checked_id)
    rows = _cohort_rows(store, "", "", rental_id=checked_id)
    if not rows:
        raise NotFoundError(f"rental {checked_id} does not exist", code="rental_not_found")
    return _rental_entry(rows[0], lines.get(checked_id, []), checked_life)


def profitability_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One scalar row per rental; foreign mappings refused ``bad_report``."""
    rentals = report.get("rentals") if isinstance(report, Mapping) else None
    if not isinstance(rentals, list) or not all(
        isinstance(entry, Mapping) and "rental_id" in entry and "profit_cents" in entry
        for entry in rentals
    ):
        raise ValidationError(
            "report did not come from rental_profitability_report", code="bad_report"
        )
    rows = []
    for entry in rentals:
        row = dict(entry)
        row["asset_codes"] = ",".join(str(code) for code in entry.get("asset_codes", []))
        row["category_codes"] = ",".join(str(code) for code in entry.get("category_codes", []))
        row["flags"] = ",".join(str(flag) for flag in entry.get("flags", []))
        rows.append(row)
    return rows
