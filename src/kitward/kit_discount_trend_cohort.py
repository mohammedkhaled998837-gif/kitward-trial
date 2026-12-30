"""Cohort loading for the kit discount trend report."""

from __future__ import annotations

from typing import Any

from kitward.asset_discount_trend import _MONEY_KEYS, _add_share, _allocate, _blank_month
from kitward.pricing import GRACE
from kitward.scoped_trend_support import BESIDE_PREFIXES as PREFIXES
from kitward.scoped_trend_support import (
    aggregate_setup,
    beside_months,
    beside_seen,
    finish_beside_counts,
    finish_seen_counts,
)
from kitward.store import Store
from kitward.timeparse import billable_days, parse_instant


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    components: dict[int, list[dict[str, Any]]],
    kits_of_asset: dict[int, list[int]],
) -> dict[str, Any]:
    """Per-kit monthly discount shares, plus reconciliation parts.

    Two set-based queries (bookings, their lines ordered depot
    then asset code). Kit cells take each component share in full;
    the distinct/unkitted/unattributed parts take each share once,
    so they sum to the window exactly whatever the kits overlap.
    """
    blank, monthly, _scope_rentals_by_month, _window_rentals = aggregate_setup(segments)
    beside = beside_months(blank, _blank_month)
    beside_bookings, beside_customers = beside_seen(blank)
    customers_seen: dict[tuple[int, str], set[int]] = {}
    kit_bookings: dict[int, set[int]] = {}
    kit_customers: dict[int, set[int]] = {}
    window_bookings = 0
    window_converted = 0
    window_completed = 0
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
    for booking in bookings:
        reservation_id, month = int(booking["id"]), str(booking["month"])
        customer_id = int(booking["customer_id"])
        quoted = int(booking["quoted_cents"])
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
        lines = lines_by_reservation.get(reservation_id, [])
        list_shares = [rate * days for _asset_id, rate in lines]
        window_bookings += 1
        window_converted += int(flags[0])
        window_completed += int(flags[1])
        if not lines:
            _add_share(beside["unattributed"][month], 0, quoted, 0, flags)
            beside_bookings["unattributed"][month].add(reservation_id)
            beside_customers["unattributed"][month].add(customer_id)
            continue
        held: dict[int, set[int]] = {}
        quoted_shares = _allocate(quoted, list_shares)
        for (asset_id, _rate), list_share, quoted_share in zip(
            lines, list_shares, quoted_shares, strict=True
        ):
            kit_ids = kits_of_asset.get(asset_id, [])
            prefix = "distinct" if kit_ids else "unkitted"
            _add_share(beside[prefix][month], list_share, quoted_share, days, flags)
            beside_bookings[prefix][month].add(reservation_id)
            beside_customers[prefix][month].add(customer_id)
            for kit_id in kit_ids:
                cell = monthly.setdefault((kit_id, month), _blank_month(blank[month]))
                _add_share(cell, list_share, quoted_share, days, flags)
                held.setdefault(kit_id, set()).add(asset_id)
                customers_seen.setdefault((kit_id, month), set()).add(customer_id)
                kit_bookings.setdefault(kit_id, set()).add(reservation_id)
                kit_customers.setdefault(kit_id, set()).add(customer_id)
        for kit_id, assets_held in held.items():
            members = {int(member["asset_id"]) for member in components[kit_id]}
            cell = monthly[(kit_id, month)]
            key = (
                "whole_reservation_count" if members <= assets_held else "partial_reservation_count"
            )
            cell[key] = int(cell.get(key, 0)) + 1
    finish_seen_counts(monthly, {"customer_count": customers_seen})
    finish_beside_counts(
        beside,
        {"customer_count": beside_customers, "distinct_reservation_count": beside_bookings},
    )
    # Window money is the sum of the beside parts, so gross figures
    # banded per share reconcile exactly, never a fresh whole band.
    window = {
        key: sum(int(beside[prefix][month][key]) for prefix in PREFIXES for month in blank)
        for key in (*_MONEY_KEYS, "line_days")
    }
    return dict(
        monthly=monthly,
        beside=beside,
        kit_bookings=kit_bookings,
        kit_customers=kit_customers,
        window=window,
        window_reservation_count=window_bookings,
        window_converted_count=window_converted,
        window_completed_count=window_completed,
    )
