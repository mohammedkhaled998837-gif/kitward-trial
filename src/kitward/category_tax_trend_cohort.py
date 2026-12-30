"""Category tax trend cohort loading: per-category monthly tax
shares in scope, plus reconciliation.

Two set-based queries (charges, their lines ordered depot then
asset code). Shares land in category cells for composition, and
in asset-month cells for flooring and tax; shares outside the
depot scope and line-less charges totalled beside, each floored
in its own cell so the three parts sum to the window exactly.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_revenue_trend import _split
from kitward.asset_tax_trend import _KINDS, _SUM_KEYS, _add_share, _finalise
from kitward.scoped_trend_support import finish_nested_seen_counts, scoped_blank_month_fn
from kitward.store import Store

blank_month = scoped_blank_month_fn(_SUM_KEYS, ("rental_count", "customer_count", "asset_count"))


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    depot: str | None,
    tax_percent: int,
) -> dict[str, Any]:
    blank = {str(segment["month"]): segment for segment in segments}
    monthly: dict[tuple[int, str], dict[str, Any]] = {}
    asset_cells: dict[tuple[int, str], dict[str, Any]] = {}
    asset_category: dict[int, int] = {}
    seen: dict[tuple[int, str], dict[str, set[int]]] = {}
    category_rentals: dict[int, set[int]] = {}
    category_assets: dict[int, set[int]] = {}
    kinds: dict[int, dict[str, int]] = {}
    kind_counts: dict[int, dict[str, int]] = {}
    retired_charges: set[int] = set()
    scope_rentals: dict[str, set[int]] = {month: set() for month in blank}
    scope_customers: dict[str, set[int]] = {month: set() for month in blank}
    unattributed = {month: blank_month(segment) for month, segment in blank.items()}
    outside_cells: dict[tuple[int, str], dict[str, Any]] = {}
    stray_cells: dict[tuple[int, str], dict[str, Any]] = {}
    stray_seen: dict[str, dict[str, set[int]]] = {
        month: {"rental": set(), "customer": set()} for month in blank
    }
    window = dict.fromkeys(_SUM_KEYS, 0)
    window_rentals: set[int] = set()
    # reservation_id -> (asset_id, category_id, depot_code, status) lines.
    lines_by_reservation: dict[int, list[tuple[int, int, str, str]]] = {}
    for row in store.fetch_all(
        """
        SELECT rl.reservation_id, rl.asset_id, a.category_id, a.status,
               d.code AS depot_code
        FROM reservation_lines rl
        JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id
        WHERE rl.reservation_id IN (SELECT rt.reservation_id FROM charges ch
            JOIN rentals rt ON rt.id = ch.rental_id
            WHERE ch.created_at >= ? AND ch.created_at < ?)
        ORDER BY rl.reservation_id, d.code, a.code
        """,
        (start_text, end_text),
    ):
        line = (
            int(row["asset_id"]),
            int(row["category_id"]),
            str(row["depot_code"]),
            str(row["status"]),
        )
        lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(line)
    charges = store.fetch_all(
        """
        SELECT ch.rental_id, rt.reservation_id, rv.customer_id, ch.kind,
               ch.amount_cents, substr(ch.created_at, 1, 7) AS month
        FROM charges ch JOIN rentals rt ON rt.id = ch.rental_id
        JOIN reservations rv ON rv.id = rt.reservation_id
        WHERE ch.created_at >= ? AND ch.created_at < ? ORDER BY ch.id
        """,
        (start_text, end_text),
    )
    for charge in charges:
        rental_id, month = int(charge["rental_id"]), str(charge["month"])
        kind, amount = str(charge["kind"]), int(charge["amount_cents"])
        customer_id = int(charge["customer_id"])
        window_rentals.add(rental_id)
        _add_share(window, kind, amount)
        lines = lines_by_reservation.get(int(charge["reservation_id"]), [])
        if not lines:
            cell = stray_cells.setdefault((rental_id, month), blank_month(blank[month]))
            _add_share(cell, kind, amount)
            stray_seen[month]["rental"].add(rental_id)
            stray_seen[month]["customer"].add(customer_id)
            continue
        share, remainder = _split(amount, len(lines))
        for index, (asset_id, category_id, line_depot, status) in enumerate(lines):
            part = share + (remainder if index == 0 else 0)
            if depot is not None and line_depot != depot:
                cell = outside_cells.setdefault((asset_id, month), blank_month(blank[month]))
                _add_share(cell, kind, part)
                continue
            asset_category[asset_id] = category_id
            if status in ("retired", "lost"):
                retired_charges.add(category_id)
            cell = monthly.setdefault((category_id, month), blank_month(blank[month]))
            _add_share(cell, kind, part)
            asset_cell = asset_cells.setdefault((asset_id, month), blank_month(blank[month]))
            _add_share(asset_cell, kind, part)
            cell_seen = seen.setdefault(
                (category_id, month), {"rental": set(), "customer": set(), "asset": set()}
            )
            cell_seen["rental"].add(rental_id)
            cell_seen["customer"].add(customer_id)
            cell_seen["asset"].add(asset_id)
            category_rentals.setdefault(category_id, set()).add(rental_id)
            category_assets.setdefault(category_id, set()).add(asset_id)
            scope_rentals[month].add(rental_id)
            scope_customers[month].add(customer_id)
            kinds.setdefault(category_id, dict.fromkeys(_KINDS, 0))[kind] += part
            kind_counts.setdefault(category_id, dict.fromkeys(_KINDS, 0))[kind] += 1
    finish_nested_seen_counts(monthly, seen, ("rental", "customer", "asset"))
    finish_nested_seen_counts(unattributed, stray_seen, ("rental", "customer"))
    for cell in (*asset_cells.values(), *stray_cells.values(), *outside_cells.values()):
        _finalise(cell, tax_percent)
    # A category-month's base and tax are its assets' floored cells
    # summed, never a fresh floor of the category net.
    floored: set[int] = set()
    for (asset_id, month), asset_cell in asset_cells.items():
        category_id = asset_category[asset_id]
        if int(asset_cell["net_taxable_cents"]) < 0:
            floored.add(category_id)
        cell = monthly[(category_id, month)]
        cell["taxable_base_cents"] += int(asset_cell["taxable_base_cents"])
        cell["tax_cents"] += int(asset_cell["tax_cents"])
    for cell in monthly.values():
        cell["total_with_tax_cents"] = int(cell["charges_total_cents"]) + int(cell["tax_cents"])
    for (_rental_id, month), cell in stray_cells.items():
        for key in _SUM_KEYS:
            unattributed[month][key] += int(cell[key])
    outside = {key: sum(int(cell[key]) for cell in outside_cells.values()) for key in _SUM_KEYS}
    # Window base and tax are sums of the floored, rounded cells,
    # never a fresh floor of the window net.
    for key in ("taxable_base_cents", "tax_cents"):
        window[key] = (
            sum(int(cell[key]) for cell in monthly.values())
            + sum(int(cell[key]) for cell in unattributed.values())
            + outside[key]
        )
    window["total_with_tax_cents"] = window["charges_total_cents"] + window["tax_cents"]
    return dict(
        monthly=monthly,
        kinds=kinds,
        kind_counts=kind_counts,
        category_rentals=category_rentals,
        category_assets=category_assets,
        retired_charges=retired_charges,
        floored=floored,
        scope_rentals=scope_rentals,
        scope_customers=scope_customers,
        unattributed=unattributed,
        outside=outside,
        window=window,
        window_rental_count=len(window_rentals),
    )
