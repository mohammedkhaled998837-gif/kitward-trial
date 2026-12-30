"""Cohort loading for the depot balance trend report.

Per-depot monthly balance shares in scope, plus reconciliation:
events before the window fold into opening balances, charges and
settlements split evenly across their rental's lines, and excluded
deposit custody totals beside the window, never in the balance.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_balance_trend import (
    _SIGNS,
    _SUM_KEYS,
    _add,
    _blank_month,
    _settlement_column,
)
from kitward.scoped_trend_support import (
    aggregate_setup,
    blank_month_cells,
    finish_nested_seen_counts,
    finish_seen_counts,
    month_seen_sets,
    split_parts,
)
from kitward.store import Store


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    category: str | None,
) -> dict[str, Any]:
    """Per-depot monthly balance shares in scope, plus reconciliation.

    Events before the window fold into opening balances. Three
    set-based queries: lines (depot then asset code), charges, and
    payment rows; custody rows in the window total beside.
    """
    blank, monthly, scope_rentals_by_month, window_rentals = aggregate_setup(segments)
    opening: dict[int, int] = {}
    seen: dict[tuple[int, str], dict[str, set[int]]] = {}
    depot_rentals: dict[int, set[int]] = {}
    depot_assets: dict[int, set[int]] = {}
    unattributed = blank_month_cells(blank, _blank_month)
    stray_rentals = month_seen_sets(blank)
    stray_customers = month_seen_sets(blank)
    outside, window = dict.fromkeys(_SUM_KEYS, 0), dict.fromkeys(_SUM_KEYS, 0)
    outside_opening = unattributed_opening = window_opening = 0
    excluded = {"deposit_cents": 0, "deposit_refund_cents": 0, "custody_count": 0}
    lines_by_reservation: dict[int, list[tuple[int, int, str]]] = {}
    for row in store.fetch_all(
        "SELECT rl.reservation_id, rl.asset_id, a.depot_id, "
        "c.code AS category_code FROM reservation_lines rl "
        "JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id "
        "JOIN categories c ON c.id = a.category_id "
        "WHERE rl.reservation_id IN (SELECT rt.reservation_id FROM charges ch "
        "JOIN rentals rt ON rt.id = ch.rental_id WHERE ch.created_at < ? "
        "UNION SELECT rt.reservation_id FROM payments p "
        "JOIN rentals rt ON rt.id = p.rental_id WHERE p.created_at < ?) "
        "ORDER BY rl.reservation_id, d.code, a.code",
        (end_text, end_text),
    ):
        lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(
            (int(row["asset_id"]), int(row["depot_id"]), str(row["category_code"]))
        )

    def record(
        *,
        month: str | None,
        column: str,
        amount: int,
        rental_id: int | None,
        customer_id: int,
        lines: list[tuple[int, int, str]],
    ) -> None:
        """One balance event: ``month`` None means before the window."""
        nonlocal outside_opening, unattributed_opening, window_opening
        sign = _SIGNS[column]
        if month is None:
            window_opening += sign * amount
        else:
            _add(window, column, amount)
            # Window counts are line incidences, like the scope cells.
            extra = (len(lines) or 1) - 1
            window["charge_count" if column == "charges_cents" else "settlement_count"] += extra
            window["event_count"] += extra
            if rental_id is not None:
                window_rentals.add(rental_id)
        if not lines:
            if month is None:
                unattributed_opening += sign * amount
            else:
                _add(unattributed[month], column, amount)
                if rental_id is not None:
                    stray_rentals[month].add(rental_id)
                stray_customers[month].add(customer_id)
            return
        for part, (asset_id, depot_id, line_category) in split_parts(amount, lines):
            if category is not None and line_category != category:
                if month is None:
                    outside_opening += sign * part
                else:
                    _add(outside, column, part)
                continue
            if month is None:
                opening[depot_id] = opening.get(depot_id, 0) + sign * part
                continue
            cell = monthly.setdefault((depot_id, month), _blank_month(blank[month]))
            _add(cell, column, part)
            cell_seen = seen.setdefault(
                (depot_id, month), {"rental": set(), "customer": set(), "asset": set()}
            )
            if rental_id is not None:
                cell_seen["rental"].add(rental_id)
                depot_rentals.setdefault(depot_id, set()).add(rental_id)
                scope_rentals_by_month[month].add(rental_id)
            cell_seen["customer"].add(customer_id)
            cell_seen["asset"].add(asset_id)
            depot_assets.setdefault(depot_id, set()).add(asset_id)

    for row in store.fetch_all(
        "SELECT ch.rental_id, rt.reservation_id, rv.customer_id, ch.amount_cents, "
        "ch.created_at, substr(ch.created_at, 1, 7) AS month FROM charges ch "
        "JOIN rentals rt ON rt.id = ch.rental_id "
        "JOIN reservations rv ON rv.id = rt.reservation_id "
        "WHERE ch.created_at < ? ORDER BY ch.id",
        (end_text,),
    ):
        created = str(row["created_at"])
        record(
            month=str(row["month"]) if created >= start_text else None,
            column="charges_cents",
            amount=int(row["amount_cents"]),
            rental_id=int(row["rental_id"]),
            customer_id=int(row["customer_id"]),
            lines=lines_by_reservation.get(int(row["reservation_id"]), []),
        )
    for row in store.fetch_all(
        "SELECT p.customer_id, p.rental_id, rt.reservation_id, p.kind, p.amount_cents, "
        "p.note, p.created_at, substr(p.created_at, 1, 7) AS month FROM payments p "
        "LEFT JOIN rentals rt ON rt.id = p.rental_id WHERE p.created_at < ? ORDER BY p.id",
        (end_text,),
    ):
        created = str(row["created_at"])
        column = _settlement_column(str(row["kind"]), str(row["note"]))
        if column is None:
            if created >= start_text:
                key = "deposit_cents" if row["kind"] == "deposit" else "deposit_refund_cents"
                excluded[key] += int(row["amount_cents"])
                excluded["custody_count"] += 1
            continue
        rental_id = row["rental_id"]
        record(
            month=str(row["month"]) if created >= start_text else None,
            column=column,
            amount=int(row["amount_cents"]),
            rental_id=None if rental_id is None else int(rental_id),
            customer_id=int(row["customer_id"]),
            lines=(
                lines_by_reservation.get(int(row["reservation_id"]), [])
                if rental_id is not None
                else []
            ),
        )
    finish_nested_seen_counts(monthly, seen, ("rental", "customer", "asset"))
    finish_seen_counts(
        unattributed, {"rental_count": stray_rentals, "customer_count": stray_customers}
    )
    return dict(
        monthly=monthly,
        opening=opening,
        depot_rentals=depot_rentals,
        depot_assets=depot_assets,
        scope_rentals_by_month=scope_rentals_by_month,
        unattributed=unattributed,
        outside=outside,
        window=window,
        outside_opening=outside_opening,
        unattributed_opening=unattributed_opening,
        window_opening=window_opening,
        window_rental_count=len(window_rentals),
        excluded=excluded,
    )
