"""Depot charge trend cohort loading: per-depot monthly charge shares.

Two set-based queries (charges, their lines ordered depot then asset
code); each charge splits evenly across its rental's lines, the
sign-carrying remainder to the first line, each share landing at the
depot the asset is homed at. Shares outside the category scope and
line-less charges are totalled beside, never guessed. Kind totals
collect net shares and incidences.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_charge_trend import _add_share, _blank_month
from kitward.scoped_trend_support import (
    aggregate_setup,
    blank_month_cells,
    charge_reservation_lines,
    charge_rows,
    finish_seen_counts,
    month_seen_sets,
    split_parts,
)
from kitward.store import Store

KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
SUM_KEYS = (
    "gross_charges_cents",
    "credits_cents",
    "net_charges_cents",
    "rental_cents",
    "extras_cents",
    "charge_count",
    "positive_count",
    "negative_count",
    "zero_count",
)


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    category: str | None,
) -> dict[str, Any]:
    """Per-depot monthly shares in scope, plus reconciliation figures."""
    blank, monthly, scope_rentals_by_month, window_rentals = aggregate_setup(segments)
    kinds: dict[int, dict[str, int]] = {}
    kind_counts: dict[int, dict[str, int]] = {}
    rentals_seen: dict[tuple[int, str], set[int]] = {}
    customers_seen: dict[tuple[int, str], set[int]] = {}
    assets_seen: dict[tuple[int, str], set[int]] = {}
    depot_rentals: dict[int, set[int]] = {}
    depot_assets: dict[int, set[int]] = {}
    unattributed = blank_month_cells(blank, _blank_month)
    stray_rentals = month_seen_sets(blank)
    stray_customers = month_seen_sets(blank)
    outside, window = dict.fromkeys(SUM_KEYS, 0), dict.fromkeys(SUM_KEYS, 0)
    lines_by_reservation: dict[int, list[tuple[int, int, str]]] = charge_reservation_lines(
        store, start_text, end_text, ("asset_id", "depot_id", "category_code")
    )
    charges = charge_rows(store, start_text, end_text)
    for charge in charges:
        rental_id, month = int(charge["rental_id"]), str(charge["month"])
        kind, amount = str(charge["kind"]), int(charge["amount_cents"])
        window_rentals.add(rental_id)
        _add_share(window, kind, amount)
        lines = lines_by_reservation.get(int(charge["reservation_id"]), [])
        if not lines:
            _add_share(unattributed[month], kind, amount)
            stray_rentals[month].add(rental_id)
            stray_customers[month].add(int(charge["customer_id"]))
            continue
        for part, (asset_id, depot_id, line_category) in split_parts(amount, lines):
            if category is not None and line_category != category:
                _add_share(outside, kind, part)
                continue
            cell = monthly.setdefault((depot_id, month), _blank_month(blank[month]))
            _add_share(cell, kind, part)
            rentals_seen.setdefault((depot_id, month), set()).add(rental_id)
            customers_seen.setdefault((depot_id, month), set()).add(int(charge["customer_id"]))
            assets_seen.setdefault((depot_id, month), set()).add(asset_id)
            depot_rentals.setdefault(depot_id, set()).add(rental_id)
            depot_assets.setdefault(depot_id, set()).add(asset_id)
            scope_rentals_by_month[month].add(rental_id)
            kinds.setdefault(depot_id, dict.fromkeys(KINDS, 0))[kind] += part
            kind_counts.setdefault(depot_id, dict.fromkeys(KINDS, 0))[kind] += 1
    finish_seen_counts(
        monthly,
        {
            "rental_count": rentals_seen,
            "customer_count": customers_seen,
            "asset_count": assets_seen,
        },
    )
    finish_seen_counts(
        unattributed, {"rental_count": stray_rentals, "customer_count": stray_customers}
    )
    for cell in unattributed.values():
        cell["asset_count"] = 0
    return dict(
        monthly=monthly,
        kinds=kinds,
        kind_counts=kind_counts,
        depot_rentals=depot_rentals,
        depot_assets=depot_assets,
        scope_rentals_by_month=scope_rentals_by_month,
        unattributed=unattributed,
        outside=outside,
        window=window,
        window_rental_count=len(window_rentals),
    )
