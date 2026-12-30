"""Kit deposit trend cohort: monthly custody loading.

The loading layer behind the kit deposit trend report: the set-based
aggregates that attribute each deposit taken or refunded to a rental's
lines in proportion to their snapshotted deposits, land each share in
every kit containing the asset, fold pre-window events into opening
custody balances, and total the distinct, unkitted and unattributed
reconciliation beside the window figures.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_deposit_trend import _SUM_KEYS, _add_event, _allocate, _blank_month
from kitward.scoped_trend_support import BESIDE_PREFIXES as PREFIXES
from kitward.scoped_trend_support import (
    aggregate_setup,
    beside_months,
    beside_seen,
    finish_beside_counts,
    finish_seen_counts,
)
from kitward.store import Store


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    components: dict[int, list[dict[str, Any]]],
    kits_of_asset: dict[int, list[int]],
) -> dict[str, Any]:
    """Per-kit monthly custody, plus distinct/unkitted/stray figures.

    Events before the window fold into opening balances; three
    set-based queries: lines (depot then asset code), checkouts,
    marker refunds. A line share lands in every kit containing the
    asset; the distinct figures take it once.
    """
    blank, monthly, _scope_rentals_by_month, window_rentals = aggregate_setup(segments)
    opening: dict[int, int] = {}
    rentals_seen: dict[tuple[int, str], set[int]] = {}
    customers_seen: dict[tuple[int, str], set[int]] = {}
    kit_rentals: dict[int, set[int]] = {}
    kit_customers: dict[int, set[int]] = {}
    beside = beside_months(blank, _blank_month)
    beside_rentals, beside_customers = beside_seen(blank)
    beside_opening = dict.fromkeys(PREFIXES, 0)
    window = dict.fromkeys(_SUM_KEYS, 0)
    window_opening = 0
    lines_by_reservation: dict[int, list[tuple[int, int]]] = {}
    for row in store.fetch_all(
        "SELECT rl.reservation_id, rl.asset_id, rl.deposit_cents FROM reservation_lines rl "
        "JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id "
        "WHERE rl.reservation_id IN (SELECT reservation_id FROM rentals "
        "WHERE checked_out_at < ? UNION SELECT rt.reservation_id FROM payments p "
        "JOIN rentals rt ON rt.id = p.rental_id WHERE p.created_at < ? "
        "AND p.kind = 'refund' AND lower(p.note) LIKE 'deposit refund%') "
        "ORDER BY rl.reservation_id, d.code, a.code",
        (end_text, end_text),
    ):
        lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(
            (int(row["asset_id"]), int(row["deposit_cents"]))
        )

    def record(
        *,
        month: str | None,
        column: str,
        amount: int,
        required: int,
        rental_id: int | None,
        customer_id: int,
        lines: list[tuple[int, int]],
    ) -> None:
        """One custody event: ``month`` None means before the window."""
        nonlocal window_opening
        sign = 1 if column == "taken_cents" else -1
        if month is None:
            window_opening += sign * amount
        else:
            window[column] += amount
            window["net_custody_cents"] += sign * amount
            window["required_cents"] += required
            if rental_id is not None:
                window_rentals.add(rental_id)
        if not lines:
            if month is None:
                beside_opening["unattributed"] += sign * amount
            else:
                _add_event(beside["unattributed"][month], column, amount, required, amount)
                if rental_id is not None:
                    beside_rentals["unattributed"][month].add(rental_id)
                beside_customers["unattributed"][month].add(customer_id)
            return
        parts = _allocate(amount, [weight for _asset, weight in lines])
        held: dict[int, set[int]] = {}
        for (asset_id, weight), part in zip(lines, parts, strict=True):
            kit_ids = kits_of_asset.get(asset_id, [])
            prefix = "distinct" if kit_ids else "unkitted"
            if month is None:
                beside_opening[prefix] += sign * part
            else:
                _add_event(beside[prefix][month], column, part, weight, amount)
                if rental_id is not None:
                    beside_rentals[prefix][month].add(rental_id)
                beside_customers[prefix][month].add(customer_id)
            for kit_id in kit_ids:
                if month is None:
                    opening[kit_id] = opening.get(kit_id, 0) + sign * part
                    continue
                cell = monthly.setdefault((kit_id, month), _blank_month(blank[month]))
                _add_event(cell, column, part, weight, amount)
                held.setdefault(kit_id, set()).add(asset_id)
                if rental_id is not None:
                    rentals_seen.setdefault((kit_id, month), set()).add(rental_id)
                    kit_rentals.setdefault(kit_id, set()).add(rental_id)
                customers_seen.setdefault((kit_id, month), set()).add(customer_id)
                kit_customers.setdefault(kit_id, set()).add(customer_id)
        if month is not None:
            for kit_id, assets_held in held.items():
                members = {int(member["asset_id"]) for member in components[kit_id]}
                cell = monthly[(kit_id, month)]
                key = "whole_event_count" if members <= assets_held else "partial_event_count"
                cell[key] = int(cell.get(key, 0)) + 1

    for row in store.fetch_all(
        "SELECT rt.id AS rental_id, rt.reservation_id, rv.customer_id, "
        "rt.deposit_held_cents, rt.checked_out_at, "
        "substr(rt.checked_out_at, 1, 7) AS month FROM rentals rt "
        "JOIN reservations rv ON rv.id = rt.reservation_id "
        "WHERE rt.checked_out_at < ? ORDER BY rt.id",
        (end_text,),
    ):
        lines = lines_by_reservation.get(int(row["reservation_id"]), [])
        in_window = str(row["checked_out_at"]) >= start_text
        if in_window:
            window["checkout_count"] += len(lines) or 1
            if int(row["deposit_held_cents"]) > 0:
                window["deposit_checkout_count"] += len(lines) or 1
        record(
            month=str(row["month"]) if in_window else None,
            column="taken_cents",
            amount=int(row["deposit_held_cents"]),
            required=sum(weight for _asset, weight in lines),
            rental_id=int(row["rental_id"]),
            customer_id=int(row["customer_id"]),
            lines=lines,
        )
    for row in store.fetch_all(
        "SELECT p.rental_id, p.customer_id, rt.reservation_id, p.amount_cents, "
        "p.created_at, substr(p.created_at, 1, 7) AS month FROM payments p "
        "LEFT JOIN rentals rt ON rt.id = p.rental_id WHERE p.created_at < ? "
        "AND p.kind = 'refund' AND lower(p.note) LIKE 'deposit refund%' ORDER BY p.id",
        (end_text,),
    ):
        lines = (
            lines_by_reservation.get(int(row["reservation_id"]), [])
            if row["rental_id"] is not None
            else []
        )
        in_window = str(row["created_at"]) >= start_text
        if in_window:
            window["refund_count"] += len(lines) if lines else 1
        record(
            month=str(row["month"]) if in_window else None,
            column="refunded_cents",
            amount=int(row["amount_cents"]),
            required=0,
            rental_id=None if row["rental_id"] is None else int(row["rental_id"]),
            customer_id=int(row["customer_id"]),
            lines=lines,
        )
    finish_seen_counts(monthly, {"rental_count": rentals_seen, "customer_count": customers_seen})
    finish_beside_counts(
        beside, {"rental_count": beside_rentals, "customer_count": beside_customers}
    )
    return dict(
        monthly=monthly,
        opening=opening,
        kit_rentals=kit_rentals,
        kit_customers=kit_customers,
        beside=beside,
        beside_opening=beside_opening,
        window=window,
        window_opening=window_opening,
        window_rental_count=len(window_rentals),
    )
