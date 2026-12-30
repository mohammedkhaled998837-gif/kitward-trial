"""Cohort loading for the customer tax trend report.

Per-customer monthly tax cells in scope, plus the out-of-scope and
whole-window reconciliation on the same floored, rounded basis.
"""

from __future__ import annotations

from typing import Any

from kitward.ledger import CHARGE_KINDS
from kitward.money import percent_of
from kitward.scoped_trend_support import month_seen_sets, scoped_blank_month_fn, segments_by_month
from kitward.store import Store
from kitward.tax_reports import TAXABLE_KINDS

SUM_KEYS = (
    "gross_taxable_cents",
    "taxable_adjustments_cents",
    "net_taxable_cents",
    "taxable_base_cents",
    "non_taxable_cents",
    "charges_total_cents",
    "tax_cents",
    "total_with_tax_cents",
    "charge_count",
    "taxable_charge_count",
    "non_taxable_charge_count",
    "adjustment_count",
)


blank_month = scoped_blank_month_fn(SUM_KEYS, ("rental_count", "asset_count"))


def blank_kind(kind: str) -> dict[str, Any]:
    return dict(
        kind=kind,
        taxable=kind in TAXABLE_KINDS,
        gross_cents=0,
        adjustments_cents=0,
        total_cents=0,
        charge_count=0,
    )


def finish(cell: dict[str, Any], tax_percent: int) -> None:
    """Derive base, tax and total for one customer-month cell."""
    cell["net_taxable_cents"] = cell["gross_taxable_cents"] + cell["taxable_adjustments_cents"]
    cell["taxable_base_cents"] = max(int(cell["net_taxable_cents"]), 0)
    cell["charges_total_cents"] = cell["net_taxable_cents"] + cell["non_taxable_cents"]
    cell["tax_cents"] = percent_of(int(cell["taxable_base_cents"]), tax_percent)
    cell["total_with_tax_cents"] = cell["charges_total_cents"] + cell["tax_cents"]


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    depot: str | None,
    category: str | None,
    tax_percent: int,
) -> dict[str, Any]:
    """Per-customer monthly tax cells in scope, plus reconciliation."""
    blank = segments_by_month(segments)
    first_line: dict[int, tuple[str, str]] = {}
    for row in store.fetch_all(
        """
        SELECT rl.reservation_id, d.code AS depot_code, c.code AS category_code
        FROM reservation_lines rl
        JOIN assets a ON a.id = rl.asset_id
        JOIN depots d ON d.id = a.depot_id
        JOIN categories c ON c.id = a.category_id
        WHERE rl.reservation_id IN (SELECT rt.reservation_id FROM rentals rt
            JOIN charges ch ON ch.rental_id = rt.id
            WHERE ch.created_at >= ? AND ch.created_at < ?)
        ORDER BY rl.reservation_id, d.code, a.code
        """,
        (start_text, end_text),
    ):
        first_line.setdefault(
            int(row["reservation_id"]), (str(row["depot_code"]), str(row["category_code"]))
        )
    # Cells keyed by scope so excluded tax is floored and rounded on
    # the same per-customer-month basis and reconciles exactly.
    cells: dict[tuple[int, str, bool], dict[str, Any]] = {}
    kinds: dict[int, dict[str, dict[str, Any]]] = {}
    rentals_seen: dict[tuple[int, str], set[int]] = {}
    customer_rentals: dict[int, set[int]] = {}
    scope_rentals_by_month = month_seen_sets(blank)
    window_charge_count = 0
    for row in store.fetch_all(
        """
        SELECT ch.rental_id, ch.kind, ch.amount_cents,
               substr(ch.created_at, 1, 7) AS month,
               rt.reservation_id, rv.customer_id
        FROM charges ch
        JOIN rentals rt ON rt.id = ch.rental_id
        JOIN reservations rv ON rv.id = rt.reservation_id
        WHERE ch.created_at >= ? AND ch.created_at < ?
        ORDER BY ch.id
        """,
        (start_text, end_text),
    ):
        window_charge_count += 1
        customer_id, month = int(row["customer_id"]), str(row["month"])
        kind, amount = str(row["kind"]), int(row["amount_cents"])
        home = first_line.get(int(row["reservation_id"]))
        in_scope = not (
            (depot is not None and (home is None or home[0] != depot))
            or (category is not None and (home is None or home[1] != category))
        )
        cell = cells.setdefault((customer_id, month, in_scope), blank_month(blank[month]))
        cell["charge_count"] += 1
        if kind in TAXABLE_KINDS:
            cell["taxable_charge_count"] += 1
            if amount > 0:
                cell["gross_taxable_cents"] += amount
            elif amount < 0:
                cell["taxable_adjustments_cents"] += amount
                cell["adjustment_count"] += 1
        else:
            cell["non_taxable_charge_count"] += 1
            cell["non_taxable_cents"] += amount
            if amount < 0:
                cell["adjustment_count"] += 1
        if not in_scope:
            continue
        rental_id = int(row["rental_id"])
        rentals_seen.setdefault((customer_id, month), set()).add(rental_id)
        customer_rentals.setdefault(customer_id, set()).add(rental_id)
        scope_rentals_by_month[month].add(rental_id)
        by_kind = kinds.setdefault(customer_id, {k: blank_kind(k) for k in CHARGE_KINDS})
        entry = by_kind[kind]
        entry["total_cents"] += amount
        entry["charge_count"] += 1
        if amount > 0:
            entry["gross_cents"] += amount
        elif amount < 0:
            entry["adjustments_cents"] += amount
    assets_seen: dict[tuple[int, str], set[int]] = {}
    for row in store.fetch_all(
        """
        SELECT rv.customer_id, substr(ch.created_at, 1, 7) AS month, rl.asset_id
        FROM charges ch
        JOIN rentals rt ON rt.id = ch.rental_id
        JOIN reservations rv ON rv.id = rt.reservation_id
        JOIN reservation_lines rl ON rl.reservation_id = rt.reservation_id
        WHERE ch.created_at >= ? AND ch.created_at < ?
        """,
        (start_text, end_text),
    ):
        key = (int(row["customer_id"]), str(row["month"]))
        if (key[0], key[1], True) in cells:
            assets_seen.setdefault(key, set()).add(int(row["asset_id"]))
    monthly: dict[tuple[int, str], dict[str, Any]] = {}
    outside, window = dict.fromkeys(SUM_KEYS, 0), dict.fromkeys(SUM_KEYS, 0)
    for (customer_id, month, in_scope), cell in cells.items():
        finish(cell, tax_percent)
        for sum_key in SUM_KEYS:
            window[sum_key] += int(cell[sum_key])
            if not in_scope:
                outside[sum_key] += int(cell[sum_key])
        if in_scope:
            cell["rental_count"] = len(rentals_seen.get((customer_id, month), set()))
            cell["asset_count"] = len(assets_seen.get((customer_id, month), set()))
            monthly[(customer_id, month)] = cell
    return dict(
        monthly=monthly,
        kinds=kinds,
        customer_rentals=customer_rentals,
        scope_rentals_by_month=scope_rentals_by_month,
        outside=outside,
        window=window,
        window_charge_count=window_charge_count,
    )
