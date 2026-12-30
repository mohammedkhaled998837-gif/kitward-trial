"""Category payment trend cohort loading: monthly shares per category."""

from __future__ import annotations

from typing import Any

from kitward.asset_payment_trend import _SUM_KEYS, _add_share, _blank_month, _signed
from kitward.asset_revenue_trend import _split
from kitward.scoped_trend_support import finish_seen_counts
from kitward.store import Store


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    depot: str | None,
) -> dict[str, Any]:
    """Per-category monthly shares, plus reconciliation figures.

    Two set-based queries (settlements, their rentals' lines ordered
    depot then asset code); shares outside the depot scope and
    unattributed rows totalled beside. Method totals collect net cash
    shares per category. A settlement counts once per category it
    touches, so category settlement counts are incidences; the window
    count is rows.
    """
    blank = {str(segment["month"]): segment for segment in segments}
    monthly: dict[tuple[str, str], dict[str, Any]] = {}
    methods: dict[str, dict[str, int]] = {}
    rentals_seen: dict[tuple[str, str], set[int]] = {}
    customers_seen: dict[tuple[str, str], set[int]] = {}
    category_rentals: dict[str, set[int]] = {}
    category_customers: dict[str, set[int]] = {}
    scope_rentals_by_month: dict[str, set[int]] = {month: set() for month in blank}
    unattributed = {month: _blank_month(segment) for month, segment in blank.items()}
    stray_rentals: dict[str, set[int]] = {month: set() for month in blank}
    stray_customers: dict[str, set[int]] = {month: set() for month in blank}
    outside, window = dict.fromkeys(_SUM_KEYS, 0), dict.fromkeys(_SUM_KEYS, 0)
    window_rentals: set[int] = set()
    lines_by_reservation: dict[int, list[tuple[str, str]]] = {}
    for row in store.fetch_all(
        """
        SELECT rl.reservation_id, d.code AS depot_code, c.code AS category_code
        FROM reservation_lines rl
        JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id
        JOIN categories c ON c.id = a.category_id
        WHERE rl.reservation_id IN (SELECT rt.reservation_id FROM payments p
            JOIN rentals rt ON rt.id = p.rental_id
            WHERE p.created_at >= ? AND p.created_at < ?)
        ORDER BY rl.reservation_id, d.code, a.code
        """,
        (start_text, end_text),
    ):
        lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(
            (str(row["depot_code"]), str(row["category_code"]))
        )
    settlements = store.fetch_all(
        """
        SELECT p.customer_id, p.rental_id, rt.reservation_id, p.kind, p.amount_cents,
               p.method, p.note, substr(p.created_at, 1, 7) AS month
        FROM payments p LEFT JOIN rentals rt ON rt.id = p.rental_id
        WHERE p.created_at >= ? AND p.created_at < ? ORDER BY p.id
        """,
        (start_text, end_text),
    )
    has_unattributed = False
    for row in settlements:
        month = str(row["month"])
        column, amount = _signed(str(row["kind"]), str(row["note"]), int(row["amount_cents"]))
        _add_share(window, column, amount)
        rental_id = row["rental_id"]
        lines = (
            lines_by_reservation.get(int(row["reservation_id"]), [])
            if rental_id is not None
            else []
        )
        if rental_id is not None:
            window_rentals.add(int(rental_id))
        if not lines:
            has_unattributed = True
            _add_share(unattributed[month], column, amount)
            if rental_id is not None:
                stray_rentals[month].add(int(rental_id))
            stray_customers[month].add(int(row["customer_id"]))
            continue
        share, remainder = _split(amount, len(lines))
        touched: set[str] = set()
        for index, (depot_code, category_code) in enumerate(lines):
            part = share + (remainder if index == 0 else 0)
            if depot is not None and depot_code != depot:
                _add_share(outside, column, part)
                continue
            cell = monthly.setdefault((category_code, month), _blank_month(blank[month]))
            _add_share(cell, column, part)
            # Same category, second line: money adds, the settlement
            # incidence was already counted for this category.
            if category_code in touched and column in ("payments_cents", "refunds_cents"):
                cell["settlement_count"] -= 1
            touched.add(category_code)
            rentals_seen.setdefault((category_code, month), set()).add(int(rental_id))
            customers_seen.setdefault((category_code, month), set()).add(int(row["customer_id"]))
            category_rentals.setdefault(category_code, set()).add(int(rental_id))
            category_customers.setdefault(category_code, set()).add(int(row["customer_id"]))
            scope_rentals_by_month[month].add(int(rental_id))
            if column in ("payments_cents", "refunds_cents"):
                signed = part if column == "payments_cents" else -part
                by_method = methods.setdefault(category_code, {})
                by_method[str(row["method"])] = by_method.get(str(row["method"]), 0) + signed
    finish_seen_counts(monthly, {"rental_count": rentals_seen, "customer_count": customers_seen})
    finish_seen_counts(
        unattributed, {"rental_count": stray_rentals, "customer_count": stray_customers}
    )
    return dict(
        monthly=monthly,
        methods=methods,
        category_rentals=category_rentals,
        category_customers=category_customers,
        scope_rentals_by_month=scope_rentals_by_month,
        unattributed=unattributed,
        has_unattributed=has_unattributed,
        outside=outside,
        window=window,
        window_rental_count=len(window_rentals),
    )
