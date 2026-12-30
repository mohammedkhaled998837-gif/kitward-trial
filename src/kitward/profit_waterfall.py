"""Profit waterfall: from gross billed revenue to operating profit.

The report is read-only and uses a half-open window
``[starts_at, ends_at)``. It walks the recorded profit-and-loss items
for the window in waterfall order, in exact integer cents:

1. **Gross billed revenue** -- positive charges created in the
   window, every kind.
2. Less **credits** -- the magnitude of negative charges created in
   the window (goodwill adjustments, reversed delivery fees and the
   like), giving **net revenue**. Net revenue is exactly the window
   total of :func:`kitward.reports.revenue`; the gross/credit split
   and the by-kind, by-depot and by-month revenue figures come from
   :func:`kitward.revenue_by_category.revenue_breakdown`, so they
   reconcile cent-for-cent with that report, including its even
   split of a charge across the rental's reservation lines and its
   ``unattributed`` bucket for rentals with no lines.
3. Less **maintenance cost** -- ``done`` maintenance orders starting
   in the window, the same recognition rule as
   :func:`kitward.reports.depot_profit`, giving **gross profit**.
   Scheduled and in-progress work starting in the window is not a
   cost yet; it is reported as a memo figure, never subtracted.
4. Less **write-offs** -- ``writeoff`` payment rows recorded in the
   window, the period's bad-debt expense, giving **operating
   profit**. A write-off settles a balance without cash and may
   relate to charges billed in an earlier window; it is recognised
   when recorded, so a window can carry write-offs against revenue
   it never billed. That cohort mismatch is stated, not smoothed.

Nothing else is subtracted, because nothing else in the register is
a recorded operating expense for the window. In particular
procurement ordered in the window is capital spending on fleet, not
an expense, and deposit money is custody, not income; both appear
only as memo figures beside the waterfall, with cash collected
(payments less ordinary refunds recorded in the window), so the
reader can see them without them distorting profit. Depreciation
is a valuation model over replacement cost, not a recorded charge,
so it is deliberately absent rather than estimated into the walk.

Write-offs name a customer, not a depot, so the by-depot view
attributes them to the ``unattributed`` row instead of guessing a
depot; depot rows plus that row reconcile to the fleet waterfall
exactly. Every registered depot appears zero-filled. The by-month
view recognises each item in its own month (charges and write-offs
by recording instant, maintenance by start instant), zero-filled
for every UTC month intersecting the window, and sums back to the
fleet figures.

Margins are percentages of net revenue and are ``None`` when net
revenue is not positive, because a margin over zero or negative
revenue would read as a performance figure it is not; the cents
always speak for themselves. Step shares of gross billed revenue
are ``None`` when nothing was billed. All percentages are exact
fractions presented to two decimals, half-up.

Category and depot are the register's current values, as in the
breakdown underneath: reclassifying an asset moves its past
revenue and maintenance between depots.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward import revenue_by_category
from kitward.errors import NotFoundError, ValidationError
from kitward.profit_waterfall_data import charge_counts as _charge_counts
from kitward.profit_waterfall_data import maintenance as _maintenance
from kitward.profit_waterfall_data import memo as _memo
from kitward.profit_waterfall_data import writeoffs as _writeoffs
from kitward.profit_waterfall_support import figures as _figures
from kitward.profit_waterfall_support import percent as _percent
from kitward.profit_waterfall_support import steps as _steps
from kitward.store import Store
from kitward.validation import require_code

__all__ = [
    "Instant",
    "depot_waterfall",
    "profit_waterfall",
    "waterfall_rows",
]

Instant = datetime | str

_UNATTRIBUTED = "unattributed"


def profit_waterfall(store: Store, starts_at: Instant, ends_at: Instant) -> dict[str, Any]:
    """The profit waterfall for the half-open window, exact cents.

    Read-only. See the module docstring for the walk, the recognition
    rules and what is deliberately only a memo figure. Instants may
    be aware datetimes or ISO-8601 text with an offset; fractional
    seconds, reversed or empty windows and windows spanning more
    than 600 months are refused by the breakdown underneath.
    """
    breakdown = revenue_by_category.revenue_breakdown(store, starts_at, ends_at)
    start_text = str(breakdown["starts_at"])
    end_text = str(breakdown["ends_at"])
    totals = breakdown["totals"]

    maintenance_by_depot, maintenance_by_month, done_count, committed, committed_count = (
        _maintenance(store, start_text, end_text)
    )
    writeoff_cents, writeoff_count, writeoff_by_month = _writeoffs(store, start_text, end_text)
    gross_count, credit_count = _charge_counts(store, start_text, end_text)

    figures = _figures(
        int(totals["gross_cents"]),
        int(totals["credits_cents"]),
        sum(maintenance_by_depot.values()),
        writeoff_cents,
    )
    operating = int(figures["operating_profit_cents"])
    if operating > 0:
        band = "profitable"
    elif operating < 0:
        band = "loss_making"
    else:
        band = "break_even"
    flags: list[str] = []
    if int(figures["gross_billed_revenue_cents"]) == 0:
        flags.append("no_revenue")
    if int(figures["net_revenue_cents"]) < 0:
        flags.append("negative_net_revenue")
    if 0 < int(figures["net_revenue_cents"]) < int(figures["maintenance_cost_cents"]):
        flags.append("maintenance_exceeds_net_revenue")
    if writeoff_cents > 0:
        flags.append("writeoffs_present")
    if operating < 0:
        flags.append("operating_loss")

    depot_rows: list[dict[str, Any]] = []
    seen_unattributed = False
    for row in breakdown["by_depot"]:
        code = str(row["depot_code"])
        seen_unattributed = seen_unattributed or code == _UNATTRIBUTED
        depot_writeoffs = writeoff_cents if code == _UNATTRIBUTED else 0
        depot_rows.append(
            {
                "depot_code": code,
                "name": str(row["name"]),
                "active": row["active"],
                **_figures(
                    int(row["gross_cents"]),
                    int(row["credits_cents"]),
                    maintenance_by_depot.get(code, 0),
                    depot_writeoffs,
                ),
                "charge_count": int(row["charge_count"]),
                "rental_count": int(row["rental_count"]),
            }
        )
    if writeoff_cents > 0 and not seen_unattributed:
        depot_rows.append(
            {
                "depot_code": _UNATTRIBUTED,
                "name": "Unattributed",
                "active": None,
                **_figures(0, 0, 0, writeoff_cents),
                "charge_count": 0,
                "rental_count": 0,
            }
        )
    depot_rows.sort(key=lambda row: (row["depot_code"] == _UNATTRIBUTED, str(row["depot_code"])))
    ranked = sorted(
        depot_rows,
        key=lambda row: (-int(row["operating_profit_cents"]), str(row["depot_code"])),
    )
    for position, row in enumerate(ranked, start=1):
        row["rank"] = position
        row["share_of_operating_profit_percent"] = _percent(
            int(row["operating_profit_cents"]), operating
        )

    month_rows = []
    for row in breakdown["by_month"]:
        month = str(row["month"])
        month_rows.append(
            {
                "month": month,
                "starts_at": row["starts_at"],
                "ends_at": row["ends_at"],
                **_figures(
                    int(row["gross_cents"]),
                    int(row["credits_cents"]),
                    maintenance_by_month.get(month, 0),
                    writeoff_by_month.get(month, 0),
                ),
                "charge_count": int(row["charge_count"]),
                "rental_count": int(row["rental_count"]),
            }
        )

    memo = _memo(store, start_text, end_text)
    memo["maintenance_committed_cents"] = committed
    memo["maintenance_committed_orders"] = committed_count

    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "band": band,
        "flags": flags,
        "steps": _steps(figures),
        "totals": {
            **figures,
            "charge_count": int(totals["charge_count"]),
            "gross_charge_count": gross_count,
            "credit_charge_count": credit_count,
            "rental_count": int(totals["rental_count"]),
            "maintenance_orders": done_count,
            "writeoff_count": writeoff_count,
            "unattributed_cents": int(totals["unattributed_cents"]),
            "depot_count": int(totals["depot_count"]),
            "month_count": int(totals["month_count"]),
        },
        "by_kind": [
            {
                "kind": str(row["kind"]),
                "gross_cents": int(row["gross_cents"]),
                "credits_cents": int(row["credits_cents"]),
                "net_cents": int(row["total_cents"]),
                "charge_count": int(row["charge_count"]),
                "rental_count": int(row["rental_count"]),
                "share_of_gross_percent": _percent(
                    int(row["gross_cents"]), int(figures["gross_billed_revenue_cents"])
                ),
                "share_of_net_percent": _percent(
                    int(row["total_cents"]), int(figures["net_revenue_cents"])
                ),
            }
            for row in breakdown["by_kind"]
        ],
        "by_depot": depot_rows,
        "by_month": month_rows,
        "memo": memo,
    }


def depot_waterfall(
    store: Store, depot_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One depot's waterfall row, with its fleet rank and the window.

    An unknown code is ``depot_not_found``, never a zero-filled row:
    a mistyped code must not read as a break-even depot. The
    ``unattributed`` row answers only when it holds revenue or the
    window's write-offs. Write-offs are never attributed to a real
    depot (see the module docstring), so a real depot's operating
    profit is its gross profit; the fleet write-off total travels
    beside the row rather than inside it.
    """
    code = require_code(depot_code, field="depot_code")
    report = profit_waterfall(store, starts_at, ends_at)
    for row in report["by_depot"]:
        if row["depot_code"] == code:
            return {
                "starts_at": report["starts_at"],
                "ends_at": report["ends_at"],
                "fleet_writeoff_cents": report["totals"]["writeoff_cents"],
                "fleet_operating_profit_cents": report["totals"]["operating_profit_cents"],
                **row,
            }
    raise NotFoundError(f"no depot with code {code!r}", code="depot_not_found")


def waterfall_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a waterfall report to one row per step.

    Refuses mappings that did not come from :func:`profit_waterfall`,
    so a hand-built dict cannot be rendered as if it were measured.
    """
    steps = report.get("steps") if isinstance(report, Mapping) else None
    if not isinstance(steps, list) or not all(
        isinstance(row, Mapping) and "step" in row and "amount_cents" in row for row in steps
    ):
        raise ValidationError("report did not come from profit_waterfall", code="bad_report")
    return [dict(row) for row in steps]
