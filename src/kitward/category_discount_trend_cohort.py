"""Cohort loading for the category discount trend report."""

from __future__ import annotations

from typing import Any

from kitward.asset_revenue_trend import _split
from kitward.depot_discount_trend import _BANDS, _SUM_KEYS, _add_share, _blank_month
from kitward.pricing import GRACE
from kitward.scoped_trend_support import finish_seen_counts
from kitward.store import Store
from kitward.timeparse import billable_days, parse_instant


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    depot: str | None,
) -> dict[str, Any]:
    """Per-category monthly discount sums in scope, plus reconciliation.

    Two set-based queries (reservations, their lines ordered depot
    then asset code). Quoted cents split across lines; list stays
    per line, so scope, out-of-scope and unattributed sum to the
    window exactly whatever the filter.
    """
    blank = {str(segment["month"]): segment for segment in segments}
    lines_by_reservation: dict[int, list[tuple[int, int, str, str, int]]] = {}
    for row in store.fetch_all(
        """
        SELECT rl.reservation_id, rl.asset_id, a.category_id, a.status,
               d.code AS depot_code, rl.daily_rate_cents
        FROM reservation_lines rl
        JOIN assets a ON a.id = rl.asset_id
        JOIN depots d ON d.id = a.depot_id
        WHERE rl.reservation_id IN (SELECT id FROM reservations
            WHERE created_at >= ? AND created_at < ?)
        ORDER BY rl.reservation_id, d.code, a.code
        """,
        (start_text, end_text),
    ):
        line = (
            int(row["asset_id"]),
            int(row["category_id"]),
            str(row["depot_code"]),
            str(row["status"]),
            int(row["daily_rate_cents"]),
        )
        lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(line)
    monthly: dict[tuple[int, str], dict[str, Any]] = {}
    bands: dict[int, dict[str, int]] = {}
    category_reservations: dict[int, set[int]] = {}
    category_assets: dict[int, set[int]] = {}
    retired_discounts: set[int] = set()
    month_customers: dict[tuple[int, str], set[int]] = {}
    month_assets: dict[tuple[int, str], set[int]] = {}
    scope_reservations_by_month: dict[str, set[int]] = {month: set() for month in blank}
    scope_assets_by_month: dict[str, set[int]] = {month: set() for month in blank}
    scope_customers_by_month: dict[str, set[int]] = {month: set() for month in blank}
    unattributed = {month: _blank_month(segment) for month, segment in blank.items()}
    stray_customers: dict[str, set[int]] = {month: set() for month in blank}
    outside = dict.fromkeys(_SUM_KEYS, 0)
    window = dict.fromkeys(_SUM_KEYS, 0)
    window_reservations: set[int] = set()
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
            _add_share(window, 0, quoted, 0)
            _add_share(unattributed[month], 0, quoted, 0)
            stray_customers[month].add(customer_id)
            continue
        share, remainder = _split(quoted, len(lines))
        for index, (asset_id, category_id, line_depot, status, rate) in enumerate(lines):
            part = share + (remainder if index == 0 else 0)
            list_cents = rate * days
            _add_share(window, list_cents, part, days)
            if depot is not None and line_depot != depot:
                _add_share(outside, list_cents, part, days)
                continue
            bucket = monthly.setdefault((category_id, month), _blank_month(blank[month]))
            band = _add_share(bucket, list_cents, part, days)
            category_bands = bands.setdefault(category_id, dict.fromkeys(_BANDS, 0))
            category_bands[band] += 1
            if status in ("retired", "lost") and band in (
                "shallow",
                "standard",
                "deep",
                "extreme",
            ):
                retired_discounts.add(category_id)
            category_reservations.setdefault(category_id, set()).add(reservation_id)
            category_assets.setdefault(category_id, set()).add(asset_id)
            month_customers.setdefault((category_id, month), set()).add(customer_id)
            month_assets.setdefault((category_id, month), set()).add(asset_id)
            scope_reservations_by_month[month].add(reservation_id)
            scope_assets_by_month[month].add(asset_id)
            scope_customers_by_month[month].add(customer_id)
    finish_seen_counts(monthly, {"customer_count": month_customers, "asset_count": month_assets})
    finish_seen_counts(unattributed, {"customer_count": stray_customers})
    return dict(
        monthly=monthly,
        bands=bands,
        category_reservations=category_reservations,
        category_assets=category_assets,
        retired_discounts=retired_discounts,
        scope_reservations_by_month=scope_reservations_by_month,
        scope_assets_by_month=scope_assets_by_month,
        scope_customers_by_month=scope_customers_by_month,
        unattributed=unattributed,
        outside=outside,
        window=window,
        window_reservation_count=len(window_reservations),
    )
