"""Depot discount trend cohort: monthly loading and reconciliation.

The loading layer behind :mod:`kitward.depot_discount_trend`:
per-depot monthly discount sums in scope, plus the unattributed,
out-of-scope and window figures that reconcile to every window
reservation exactly. Quoted cents split evenly across lines, the
sign-carrying remainder to the first line by depot then asset
code; list price stays per line, so each line's discount lands
at the depot the asset is homed at.
"""

from __future__ import annotations

from typing import Any

from kitward.discount_effectiveness import _band
from kitward.pricing import GRACE
from kitward.scoped_trend_support import (
    aggregate_setup,
    blank_month_cells,
    finish_seen_counts,
    month_seen_sets,
    scoped_blank_month_fn,
    split_parts,
)
from kitward.store import Store
from kitward.timeparse import billable_days, parse_instant

BANDS = ("premium", "none", "shallow", "standard", "deep", "extreme", "no_list")
SUM_KEYS = (
    "list_cents",
    "quoted_cents",
    "discount_cents",
    "gross_discount_cents",
    "gross_uplift_cents",
    "reservation_count",
    "discounted_count",
    "premium_count",
    "full_price_count",
    "no_list_count",
    "line_days",
)


blank_month = scoped_blank_month_fn(SUM_KEYS, ("customer_count", "asset_count"))


def add_share(cell: dict[str, Any], list_cents: int, quoted: int, days: int) -> str:
    """One line share (or a line-less whole) into a month cell."""
    discount = list_cents - quoted
    band = _band(list_cents, discount)
    cell["list_cents"] += list_cents
    cell["quoted_cents"] += quoted
    cell["discount_cents"] += discount
    if band != "no_list":
        cell["gross_discount_cents"] += max(0, discount)
        cell["gross_uplift_cents"] += max(0, -discount)
    cell["reservation_count"] += 1
    cell["discounted_count"] += band in ("shallow", "standard", "deep", "extreme")
    cell["premium_count"] += band == "premium"
    cell["full_price_count"] += band == "none"
    cell["no_list_count"] += band == "no_list"
    cell["line_days"] += days
    return band


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    category: str | None,
) -> dict[str, Any]:
    """Per-depot monthly discount sums in scope, plus reconciliation.

    Two set-based queries (reservations, their lines ordered depot
    then asset code). Quoted cents split across lines; list stays
    per line, so scope, out-of-scope and unattributed sum to the
    window exactly whatever the filter.
    """
    blank, monthly, scope_reservations_by_month, window_reservations = aggregate_setup(segments)
    lines_by_reservation: dict[int, list[tuple[int, int, str, int]]] = {}
    for row in store.fetch_all(
        """
        SELECT rl.reservation_id, rl.asset_id, a.depot_id,
               c.code AS category_code, rl.daily_rate_cents
        FROM reservation_lines rl
        JOIN assets a ON a.id = rl.asset_id
        JOIN depots d ON d.id = a.depot_id
        JOIN categories c ON c.id = a.category_id
        WHERE rl.reservation_id IN (SELECT id FROM reservations
            WHERE created_at >= ? AND created_at < ?)
        ORDER BY rl.reservation_id, d.code, a.code
        """,
        (start_text, end_text),
    ):
        line = (
            int(row["asset_id"]),
            int(row["depot_id"]),
            str(row["category_code"]),
            int(row["daily_rate_cents"]),
        )
        lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(line)
    bands: dict[int, dict[str, int]] = {}
    depot_reservations: dict[int, set[int]] = {}
    depot_assets: dict[int, set[int]] = {}
    month_reservations: dict[tuple[int, str], set[int]] = {}
    month_customers: dict[tuple[int, str], set[int]] = {}
    month_assets: dict[tuple[int, str], set[int]] = {}
    scope_assets_by_month = month_seen_sets(blank)
    scope_customers_by_month = month_seen_sets(blank)
    unattributed = blank_month_cells(blank, blank_month)
    stray_reservations = month_seen_sets(blank)
    stray_customers = month_seen_sets(blank)
    outside = dict.fromkeys(SUM_KEYS, 0)
    window = dict.fromkeys(SUM_KEYS, 0)
    for reservation in store.fetch_all(
        """
        SELECT id, customer_id, starts_at, ends_at, quoted_cents,
               substr(created_at, 1, 7) AS month
        FROM reservations
        WHERE created_at >= ? AND created_at < ? ORDER BY id
        """,
        (start_text, end_text),
    ):
        reservation_id = int(reservation["id"])
        month, quoted = str(reservation["month"]), int(reservation["quoted_cents"])
        customer_id = int(reservation["customer_id"])
        days = billable_days(
            parse_instant(str(reservation["starts_at"]), field="starts_at"),
            parse_instant(str(reservation["ends_at"]), field="ends_at"),
            grace=GRACE,
        )
        window_reservations.add(reservation_id)
        lines = lines_by_reservation.get(reservation_id, [])
        if not lines:
            add_share(window, 0, quoted, 0)
            add_share(unattributed[month], 0, quoted, 0)
            stray_reservations[month].add(reservation_id)
            stray_customers[month].add(customer_id)
            continue
        for part, (asset_id, depot_id, line_category, rate) in split_parts(quoted, lines):
            list_cents = rate * days
            add_share(window, list_cents, part, days)
            if category is not None and line_category != category:
                add_share(outside, list_cents, part, days)
                continue
            bucket = monthly.setdefault((depot_id, month), blank_month(blank[month]))
            band = add_share(bucket, list_cents, part, days)
            depot_bands = bands.setdefault(depot_id, dict.fromkeys(BANDS, 0))
            depot_bands[band] += 1
            depot_reservations.setdefault(depot_id, set()).add(reservation_id)
            depot_assets.setdefault(depot_id, set()).add(asset_id)
            month_reservations.setdefault((depot_id, month), set()).add(reservation_id)
            month_customers.setdefault((depot_id, month), set()).add(customer_id)
            month_assets.setdefault((depot_id, month), set()).add(asset_id)
            scope_reservations_by_month[month].add(reservation_id)
            scope_assets_by_month[month].add(asset_id)
            scope_customers_by_month[month].add(customer_id)
    finish_seen_counts(monthly, {"customer_count": month_customers, "asset_count": month_assets})
    finish_seen_counts(unattributed, {"customer_count": stray_customers})
    return dict(
        monthly=monthly,
        bands=bands,
        depot_reservations=depot_reservations,
        depot_assets=depot_assets,
        scope_reservations_by_month=scope_reservations_by_month,
        scope_assets_by_month=scope_assets_by_month,
        scope_customers_by_month=scope_customers_by_month,
        unattributed=unattributed,
        outside=outside,
        window=window,
        window_reservation_count=len(window_reservations),
    )
