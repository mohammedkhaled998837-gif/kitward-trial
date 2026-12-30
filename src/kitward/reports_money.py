"""Window money reports: revenue and per-depot profit.

Both reports total charges created in a half-open window and split each
charge evenly across its rental's reservation lines, so the depot figures
always reconcile with the headline total. Money stays in integer cents.
"""

from __future__ import annotations

from typing import Any

from kitward.reports_support import PROFIT_COLUMNS, Instant, depot_charge_totals, window
from kitward.store import Store

__all__ = ["depot_profit", "revenue"]


def revenue(store: Store, starts_at: Instant, ends_at: Instant) -> dict[str, Any]:
    """Charges created in the window, totalled overall, by kind and by depot.

    A charge belongs to a rental, and a rental may span assets from several
    depots. The charge is split evenly across the rental's reservation
    lines: each line's depot receives the integer-division share for its
    lines, and the remainder cents (which carry the sign of the charge, so
    negative adjustment charges split exactly too) go to the depot of the
    first line, ordered by depot code then asset code. The depot figures
    therefore always sum back to ``total_cents`` exactly. A charge whose
    rental has no lines at all is attributed to ``unattributed`` rather
    than dropped, so the total still reconciles.
    """
    start_text, end_text, _ = window(starts_at, ends_at)
    kind_rows = store.fetch_all(
        """
        SELECT kind,
               SUM(amount_cents) AS total_cents,
               COUNT(*) AS charge_count
        FROM charges
        WHERE created_at >= ? AND created_at < ?
        GROUP BY kind
        ORDER BY kind
        """,
        (start_text, end_text),
    )
    by_kind = [
        {
            "kind": row["kind"],
            "total_cents": int(row["total_cents"]),
            "charge_count": int(row["charge_count"]),
        }
        for row in kind_rows
    ]
    by_depot = depot_charge_totals(store, start_text, end_text)
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        # The headline figures are the by-kind rows summed, so the two
        # views of the window can never disagree.
        "total_cents": sum(row["total_cents"] for row in by_kind),
        "charge_count": sum(row["charge_count"] for row in by_kind),
        "by_kind": by_kind,
        "by_depot": [
            {"depot_code": code, "total_cents": total} for code, total in sorted(by_depot.items())
        ],
    }


def depot_profit(store: Store, starts_at: Instant, ends_at: Instant) -> dict[str, Any]:
    """Per-depot profit for charges created in the half-open window.

    Revenue uses the same even split across reservation lines as
    :func:`revenue`. ``gross_revenue_cents`` excludes negative delivery
    charges; ``delivery_reversals_cents`` is their (positive) magnitude,
    split the same way, so ``revenue_cents`` is gross less reversals and
    equals the depot figure in :func:`revenue` for the window.
    ``delivery_fees_net_cents`` is delivery charges net of reversals, for
    reference; it is already inside revenue and is not subtracted again.
    Maintenance cost counts ``done`` orders starting in the window,
    attributed to the asset's current depot; scheduled work is an
    estimate, not yet a cost. Every depot is listed, even at zero, plus
    ``unattributed`` when charges or reversals cannot be split.
    ``profit_cents`` is revenue less maintenance cost.
    """
    start_text, end_text, _ = window(starts_at, ends_at)
    gross = depot_charge_totals(store, start_text, end_text, "gross")
    reversals = depot_charge_totals(store, start_text, end_text, "delivery_reversals")
    delivery_net = depot_charge_totals(store, start_text, end_text, "delivery_net")
    maintenance_rows = store.fetch_all(
        """
        SELECT d.code AS depot_code, SUM(mo.cost_cents) AS cost_cents
        FROM maintenance_orders mo
        JOIN assets a ON a.id = mo.asset_id
        JOIN depots d ON d.id = a.depot_id
        WHERE mo.status = 'done' AND mo.starts_at >= ? AND mo.starts_at < ?
        GROUP BY d.code
        """,
        (start_text, end_text),
    )
    maintenance = {row["depot_code"]: int(row["cost_cents"]) for row in maintenance_rows}
    depot_codes = [row["code"] for row in store.fetch_all("SELECT code FROM depots")]
    codes = sorted(set(depot_codes) | set(gross) | set(reversals) | set(maintenance))
    depots: list[dict[str, Any]] = []
    for code in codes:
        gross_cents = gross.get(code, 0)
        reversal_cents = -reversals.get(code, 0)
        revenue_cents = gross_cents - reversal_cents
        maintenance_cents = maintenance.get(code, 0)
        money = (
            gross_cents,
            reversal_cents,
            delivery_net.get(code, 0),
            revenue_cents,
            maintenance_cents,
            revenue_cents - maintenance_cents,
        )
        depots.append({"depot_code": code, **dict(zip(PROFIT_COLUMNS, money, strict=True))})
    totals = {key: sum(int(row[key]) for row in depots) for key in PROFIT_COLUMNS}
    return {"starts_at": start_text, "ends_at": end_text, "depots": depots, "totals": totals}
