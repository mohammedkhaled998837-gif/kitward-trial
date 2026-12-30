"""Cohort loading for the category charge trend report."""

from __future__ import annotations

from typing import Any

from kitward.asset_charge_trend import _add_share, _blank_month
from kitward.asset_report_support import CHARGE_KINDS as KINDS
from kitward.asset_revenue_trend_cohort import split as _split
from kitward.category_trend_support import category_reservation_lines as _category_reservation_lines
from kitward.scoped_trend_support import CHARGE_TREND_SUM_KEYS as SUM_KEYS
from kitward.scoped_trend_support import finish_seen_counts
from kitward.store import Store
from kitward.trend_support import CohortWindow as _CohortWindow


def aggregates(
    store: Store,
    cohort: _CohortWindow,
    depot: str | None,
) -> dict[str, Any]:
    """Per-category monthly shares in scope, plus reconciliation.

    Two set-based queries (charges, their lines ordered depot then
    asset code); shares outside the depot scope and line-less charges
    are totalled beside. Kind totals collect net shares/incidences.
    """
    start_text, end_text, segments = cohort
    blank = {str(segment["month"]): segment for segment in segments}
    monthly: dict[tuple[int, str], dict[str, Any]] = {}
    kinds: dict[int, dict[str, int]] = {}
    kind_counts: dict[int, dict[str, int]] = {}
    rentals_seen: dict[tuple[int, str], set[int]] = {}
    customers_seen: dict[tuple[int, str], set[int]] = {}
    assets_seen: dict[tuple[int, str], set[int]] = {}
    category_rentals: dict[int, set[int]] = {}
    category_assets: dict[int, set[int]] = {}
    retired_charged: set[int] = set()
    scope_rentals_by_month: dict[str, set[int]] = {month: set() for month in blank}
    unattributed = {month: _blank_month(segment) for month, segment in blank.items()}
    stray_rentals: dict[str, set[int]] = {month: set() for month in blank}
    stray_customers: dict[str, set[int]] = {month: set() for month in blank}
    outside, window = dict.fromkeys(SUM_KEYS, 0), dict.fromkeys(SUM_KEYS, 0)
    window_rentals: set[int] = set()
    lines_by_reservation = _category_reservation_lines(
        store,
        "SELECT rt.reservation_id FROM charges ch JOIN rentals rt ON rt.id = "
        "ch.rental_id WHERE ch.created_at >= ? AND ch.created_at < ?",
        (start_text, end_text),
    )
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
        window_rentals.add(rental_id)
        _add_share(window, kind, amount)
        lines = lines_by_reservation.get(int(charge["reservation_id"]), [])
        if not lines:
            _add_share(unattributed[month], kind, amount)
            stray_rentals[month].add(rental_id)
            stray_customers[month].add(int(charge["customer_id"]))
            continue
        share, remainder = _split(amount, len(lines))
        for index, (asset_id, category_id, line_depot, status) in enumerate(lines):
            part = share + (remainder if index == 0 else 0)
            if depot is not None and line_depot != depot:
                _add_share(outside, kind, part)
                continue
            cell = monthly.setdefault((category_id, month), _blank_month(blank[month]))
            _add_share(cell, kind, part)
            rentals_seen.setdefault((category_id, month), set()).add(rental_id)
            customers_seen.setdefault((category_id, month), set()).add(int(charge["customer_id"]))
            assets_seen.setdefault((category_id, month), set()).add(asset_id)
            category_rentals.setdefault(category_id, set()).add(rental_id)
            category_assets.setdefault(category_id, set()).add(asset_id)
            if status in ("retired", "lost"):
                retired_charged.add(category_id)
            scope_rentals_by_month[month].add(rental_id)
            kinds.setdefault(category_id, dict.fromkeys(KINDS, 0))[kind] += part
            kind_counts.setdefault(category_id, dict.fromkeys(KINDS, 0))[kind] += 1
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
        category_rentals=category_rentals,
        category_assets=category_assets,
        retired_charged=retired_charged,
        scope_rentals_by_month=scope_rentals_by_month,
        unattributed=unattributed,
        outside=outside,
        window=window,
        window_rental_count=len(window_rentals),
    )
