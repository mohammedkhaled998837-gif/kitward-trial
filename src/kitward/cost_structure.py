"""Cost structure: what recorded operating cost is made of.

Read-only. The window is half-open ``[starts_at, ends_at)``.
Recorded operating cost has exactly three components, recognised
the way the rest of the ledger recognises them:

- **maintenance** -- ``done`` orders starting in the window (the
  depot-profit rule), attributed to the asset's current depot and
  category;
- **credits** -- the magnitude of negative charges created in the
  window (revenue handed back);
- **write-offs** -- bad debt recorded in the window.

Credits and write-offs name a customer, not an asset, so depot and
category views carry them on the ``unattributed`` row and every
view reconciles to the same total. Gross and net revenue come
from :func:`kitward.revenue_by_category.revenue_breakdown`, so the
cost ratios agree with the waterfall cent-for-cent.

Beside the total, never inside it: committed maintenance
(scheduled or in-progress orders starting in the window) and
procurement ordered in the window (capital, split received /
unreceived). Deposits are custody and appear nowhere. There is
no payroll, rent or fuel ledger, so none is invented: this is the
structure of recorded cost, stated as such.

Shares, ratios and the component concentration (HHI over the
three components) are exact fractions at two decimals, half away
from zero; ``None`` over a non-positive denominator. The band is
judged on cost as a percent of net revenue on the exact fraction.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward import revenue_by_category
from kitward.cost_structure_sections import assets as _assets
from kitward.cost_structure_sections import by_kind as _by_kind
from kitward.cost_structure_sections import by_month as _by_month
from kitward.cost_structure_sections import components as _components
from kitward.cost_structure_sections import rollup as _rollup
from kitward.cost_structure_support import Instant
from kitward.cost_structure_support import band as _band
from kitward.cost_structure_support import checked_limit as _checked_limit
from kitward.cost_structure_support import moment as _moment
from kitward.cost_structure_support import months as _months
from kitward.cost_structure_support import percent as _percent
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code

__all__ = [
    "Instant",
    "cost_structure_report",
    "cost_structure_rows",
    "depot_cost_structure",
]


def cost_structure_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    limit: int | None = None,
) -> dict[str, Any]:
    """Recorded cost structure for the window. Read-only.

    ``limit`` caps the ranked per-asset maintenance list only;
    totals and every rollup cover the whole window.
    """
    start = _moment(starts_at, field="starts_at")
    end = _moment(ends_at, field="ends_at")
    if end <= start:
        raise ValidationError("ends_at must be after starts_at", code="bad_window")
    if (end - start).days > 3660:
        raise ValidationError("window is longer than 3660 days", code="bad_window")
    cap = _checked_limit(limit)
    start_text, end_text = format_instant(start), format_instant(end)
    month_labels = _months(start, end)

    breakdown = revenue_by_category.revenue_breakdown(store, start, end)
    gross = int(breakdown["totals"]["gross_cents"])
    net = int(breakdown["totals"]["total_cents"])
    credits = gross - net

    maintenance_rows = store.fetch_all(
        "SELECT mo.kind AS kind, mo.cost_cents AS cost, mo.starts_at AS starts_at, "
        "a.code AS asset_code, d.code AS depot_code, c.code AS category_code "
        "FROM maintenance_orders mo "
        "JOIN assets a ON a.id = mo.asset_id "
        "JOIN depots d ON d.id = a.depot_id "
        "JOIN categories c ON c.id = a.category_id "
        "WHERE mo.status = 'done' AND mo.starts_at >= ? AND mo.starts_at < ?",
        (start_text, end_text),
    )
    committed = store.fetch_one(
        "SELECT COALESCE(SUM(cost_cents), 0) AS total, COUNT(*) AS orders "
        "FROM maintenance_orders WHERE status IN ('scheduled', 'in_progress') "
        "AND starts_at >= ? AND starts_at < ?",
        (start_text, end_text),
    )
    cancelled = store.fetch_one(
        "SELECT COUNT(*) AS orders FROM maintenance_orders "
        "WHERE status = 'cancelled' AND starts_at >= ? AND starts_at < ?",
        (start_text, end_text),
    )
    writeoff_rows = store.fetch_all(
        "SELECT amount_cents, created_at FROM payments "
        "WHERE kind = 'writeoff' AND created_at >= ? AND created_at < ?",
        (start_text, end_text),
    )
    credit_rows = store.fetch_all(
        "SELECT kind, -amount_cents AS magnitude, created_at FROM charges "
        "WHERE amount_cents < 0 AND created_at >= ? AND created_at < ?",
        (start_text, end_text),
    )
    procurement = store.fetch_one(
        "SELECT COALESCE(SUM(l.quantity * l.unit_cost_cents), 0) AS ordered, "
        "COALESCE(SUM(l.received_quantity * l.unit_cost_cents), 0) AS received, "
        "COUNT(DISTINCT po.id) AS orders "
        "FROM purchase_orders po "
        "JOIN purchase_order_lines l ON l.po_id = po.id "
        "WHERE po.status IN ('placed', 'partially_received', 'received') "
        "AND po.ordered_at >= ? AND po.ordered_at < ?",
        (start_text, end_text),
    )

    maintenance = sum(int(row["cost"]) for row in maintenance_rows)
    writeoffs = sum(int(row["amount_cents"]) for row in writeoff_rows)
    credit_total = sum(int(row["magnitude"]) for row in credit_rows)
    # The breakdown underneath is the revenue authority; the two
    # credit figures are the same charges, so they must agree.
    assert credit_total == credits
    amounts = {"maintenance": maintenance, "writeoffs": writeoffs, "credits": credit_total}
    counts = {
        "maintenance": len(maintenance_rows),
        "writeoffs": len(writeoff_rows),
        "credits": len(credit_rows),
    }
    total_cost = sum(amounts.values())

    components, hhi = _components(amounts, counts, total_cost, net, gross)

    depots = store.fetch_all("SELECT code FROM depots ORDER BY code", ())
    categories = store.fetch_all("SELECT code FROM categories ORDER BY code", ())
    unattributed_total = writeoffs + credit_total
    by_depot = _rollup("depot", depots, maintenance_rows, unattributed_total, total_cost)
    by_category = _rollup("category", categories, maintenance_rows, unattributed_total, total_cost)

    by_kind = _by_kind(maintenance_rows, credit_rows, total_cost)
    assets = _assets(maintenance_rows, maintenance)
    by_month = _by_month(month_labels, maintenance_rows, writeoff_rows, credit_rows, total_cost)

    committed_cents = int(committed["total"]) if committed else 0
    ordered_cents = int(procurement["ordered"]) if procurement else 0
    received_cents = int(procurement["received"]) if procurement else 0
    flags: list[str] = []
    if total_cost > 0 and maintenance * 2 > total_cost:
        flags.append("maintenance_dominant")
    if writeoffs > 0:
        flags.append("writeoffs_present")
    if gross > 0 and credit_total * 10 > gross:
        flags.append("credits_heavy")
    if committed_cents > maintenance:
        flags.append("committed_exceeds_done")
    if ordered_cents > total_cost:
        flags.append("procurement_exceeds_cost")
    if total_cost == 0:
        flags.append("no_recorded_cost")

    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "band": _band(total_cost, net),
        "flags": flags,
        "totals": {
            "gross_billed_revenue_cents": gross,
            "credits_cents": credit_total,
            "net_revenue_cents": net,
            "maintenance_cents": maintenance,
            "writeoff_cents": writeoffs,
            "total_cost_cents": total_cost,
            "operating_profit_cents": net - maintenance - writeoffs,
            "cost_percent_of_net_revenue": _percent(total_cost, net),
            "cost_percent_of_gross_revenue": _percent(total_cost, gross),
            "component_hhi": hhi,
            "largest_component": components[0]["component"] if total_cost > 0 else None,
            "largest_component_share_percent": (
                components[0]["share_of_total_cost_percent"] if total_cost > 0 else None
            ),
        },
        "components": components,
        "by_depot": by_depot,
        "by_category": by_category,
        "by_kind": by_kind,
        "by_month": by_month,
        "assets": assets if cap is None else assets[:cap],
        "assets_total": len(assets),
        "memo": {
            "committed_maintenance_cents": committed_cents,
            "committed_maintenance_orders": int(committed["orders"]) if committed else 0,
            "cancelled_maintenance_orders": int(cancelled["orders"]) if cancelled else 0,
            "procurement_ordered_cents": ordered_cents,
            "procurement_received_cents": received_cents,
            "procurement_unreceived_cents": ordered_cents - received_cents,
            "procurement_orders": int(procurement["orders"]) if procurement else 0,
        },
    }


def depot_cost_structure(
    store: Store, depot_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One depot's cost row with the fleet totals beside it."""
    code = require_code(depot_code, field="depot_code")
    if store.fetch_one("SELECT id FROM depots WHERE code = ?", (code,)) is None:
        raise NotFoundError(f"depot {code} not found", code="depot_not_found")
    report = cost_structure_report(store, starts_at, ends_at)
    row = next(entry for entry in report["by_depot"] if entry["depot_code"] == code)
    return {
        "starts_at": report["starts_at"],
        "ends_at": report["ends_at"],
        "depot": row,
        "totals": report["totals"],
        "band": report["band"],
    }


def cost_structure_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a report to one row per cost component."""
    components = report.get("components") if isinstance(report, Mapping) else None
    if not isinstance(components, list) or not all(
        isinstance(entry, Mapping) and "component" in entry and "amount_cents" in entry
        for entry in components
    ):
        raise ValidationError("report is not a cost structure report", code="bad_report")
    keys = (
        "rank",
        "component",
        "amount_cents",
        "count",
        "average_cents",
        "share_of_total_cost_percent",
        "percent_of_net_revenue",
        "percent_of_gross_revenue",
    )
    return [{key: entry.get(key) for key in keys} for entry in components]
