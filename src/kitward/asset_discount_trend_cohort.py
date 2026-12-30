"""Cohort loading for the asset discount trend report."""

from __future__ import annotations

from typing import Any, NamedTuple

from kitward.pricing import GRACE
from kitward.store import Store
from kitward.timeparse import billable_days, parse_instant
from kitward.trend_support import CohortWindow as _CohortWindow
from kitward.trend_support import blank_month_fn as _blank_month_fn
from kitward.trend_support import cohort_state as _cohort_state
from kitward.trend_support import discount_band as band
from kitward.trend_support import proportional_allocate as _allocate

SUM_KEYS = (
    "list_cents",
    "quoted_cents",
    "discount_cents",
    "gross_discount_cents",
    "gross_uplift_cents",
    "reservation_count",
    "discounted_count",
    "undiscounted_count",
    "premium_count",
    "no_list_count",
    "shallow_count",
    "standard_count",
    "deep_count",
    "extreme_count",
    "converted_count",
    "completed_count",
    "line_days",
)
MONEY_KEYS = SUM_KEYS[:5]


blank_month = _blank_month_fn(SUM_KEYS, ("customer_count",))


def add_share(
    cell: dict[str, Any], list_cents: int, quoted_cents: int, days: int, flags: tuple[bool, bool]
) -> None:
    """One booking share into a month cell, banded by its own depth."""
    discount = list_cents - quoted_cents
    depth_band = band(list_cents, discount)
    cell["list_cents"] += list_cents
    cell["quoted_cents"] += quoted_cents
    cell["discount_cents"] += discount
    if depth_band not in ("premium", "no_list") and discount > 0:
        cell["gross_discount_cents"] += discount
    if depth_band == "premium":
        cell["gross_uplift_cents"] += -discount
    cell["reservation_count"] += 1
    if depth_band in ("shallow", "standard", "deep", "extreme"):
        cell["discounted_count"] += 1
        cell[f"{depth_band}_count"] += 1
    elif depth_band == "none":
        cell["undiscounted_count"] += 1
    else:
        cell[f"{depth_band}_count"] += 1
    cell["converted_count"] += int(flags[0])
    cell["completed_count"] += int(flags[1])
    cell["line_days"] += days


def allocate(quoted_cents: int, list_shares: list[int]) -> list[int]:
    """Quote per line proportional to list share, exact to the cent;
    largest fractional remainders first, even split if no list."""
    return _allocate(quoted_cents, list_shares, zero_remainder="first", negative="abs")


class DiscountBooking(NamedTuple):
    """One window booking with its lines and list shares prepared."""

    reservation_id: int
    customer_id: int
    month: str
    quoted: int
    flags: tuple[bool, bool]
    days: int
    lines: list[tuple[int, int]]
    list_shares: list[int]


def discount_bookings(store: Store, start_text: str, end_text: str) -> list[DiscountBooking]:
    """Bookings created in the window, lines in house split order.

    Two set-based queries: the lines (depot then asset code) and the
    bookings with their converted/completed evidence. Each booking's
    list shares are its lines' daily rates over the billable days.
    """
    lines_by_reservation: dict[int, list[tuple[int, int]]] = {}
    for row in store.fetch_all(
        """
        SELECT rl.reservation_id, rl.asset_id, rl.daily_rate_cents
        FROM reservation_lines rl
        JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id
        WHERE rl.reservation_id IN (SELECT id FROM reservations
            WHERE created_at >= ? AND created_at < ?)
        ORDER BY rl.reservation_id, d.code, a.code
        """,
        (start_text, end_text),
    ):
        lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(
            (int(row["asset_id"]), int(row["daily_rate_cents"]))
        )
    bookings = store.fetch_all(
        """
        SELECT r.id, r.customer_id, r.status, r.starts_at, r.ends_at,
               r.quoted_cents, substr(r.created_at, 1, 7) AS month,
               EXISTS (SELECT 1 FROM rentals rt
                   WHERE rt.reservation_id = r.id) AS has_rental,
               EXISTS (SELECT 1 FROM rentals rt
                   WHERE rt.reservation_id = r.id
                     AND rt.returned_at IS NOT NULL) AS any_returned,
               EXISTS (SELECT 1 FROM audit_log al
                   WHERE al.entity = 'reservation'
                     AND al.action = 'reservation.confirmed'
                     AND al.entity_id = r.id) AS confirmed
        FROM reservations r
        WHERE r.created_at >= ? AND r.created_at < ? ORDER BY r.id
        """,
        (start_text, end_text),
    )
    prepared: list[DiscountBooking] = []
    for booking in bookings:
        flags = (
            bool(
                booking["confirmed"]
                or booking["has_rental"]
                or str(booking["status"]) in ("confirmed", "fulfilled")
            ),
            bool(booking["any_returned"]),
        )
        starts = parse_instant(str(booking["starts_at"]), field="starts_at")
        ends = parse_instant(str(booking["ends_at"]), field="ends_at")
        days = billable_days(starts, ends, grace=GRACE)
        lines = lines_by_reservation.get(int(booking["id"]), [])
        prepared.append(
            DiscountBooking(
                reservation_id=int(booking["id"]),
                customer_id=int(booking["customer_id"]),
                month=str(booking["month"]),
                quoted=int(booking["quoted_cents"]),
                flags=flags,
                days=days,
                lines=lines,
                list_shares=[rate * days for _asset_id, rate in lines],
            )
        )
    return prepared


def aggregates(
    store: Store,
    cohort: _CohortWindow,
    scope_ids: set[int],
) -> dict[str, Any]:
    """Per-asset monthly shares in scope, plus reconciliation parts.
    Two set-based queries; outside and line-less shares beside."""
    start_text, end_text, segments = cohort
    state = _cohort_state(segments, blank_month, SUM_KEYS)
    window_reservations = 0
    for (
        reservation_id,
        customer_id,
        month,
        quoted,
        flags,
        days,
        lines,
        list_shares,
    ) in discount_bookings(store, start_text, end_text):
        window_reservations += 1
        add_share(state.window, sum(list_shares), quoted, days * len(lines), flags)
        if not lines:
            add_share(state.unattributed[month], 0, quoted, 0, flags)
            state.stray_customers[month].add(customer_id)
            continue
        for (asset_id, _rate), list_share, quoted_share in zip(
            lines, list_shares, allocate(quoted, list_shares), strict=True
        ):
            if asset_id not in scope_ids:
                add_share(state.outside, list_share, quoted_share, days, flags)
                continue
            cell = state.cell(asset_id, month, blank_month)
            add_share(cell, list_share, quoted_share, days, flags)
            state.track_seen(
                asset_id,
                month,
                rental_id=reservation_id,
                customer_id=customer_id,
                monthly_rental=False,
            )
    for (asset_id, month), seen in state.customers_seen.items():
        state.monthly[(asset_id, month)]["customer_count"] = len(seen)
    for month in state.blank:
        state.unattributed[month]["customer_count"] = len(state.stray_customers[month])
    return dict(
        monthly=state.monthly,
        asset_reservations=state.asset_rentals,
        scope_reservations_by_month=state.scope_rentals_by_month,
        unattributed=state.unattributed,
        outside=state.outside,
        window=state.window,
        window_reservation_count=window_reservations,
    )
