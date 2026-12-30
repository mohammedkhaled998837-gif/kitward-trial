"""Asset deposit trend cohort: monthly custody loading and allocation."""

from __future__ import annotations

from typing import Any, Protocol

from kitward.store import Store
from kitward.trend_support import CohortWindow as _CohortWindow
from kitward.trend_support import blank_month_fn as _blank_month_fn
from kitward.trend_support import cohort_state as _cohort_state
from kitward.trend_support import proportional_allocate as _allocate
from kitward.trend_support import stamp_seen_counts as _stamp_seen_counts

SUM_KEYS = (
    "taken_cents",
    "refunded_cents",
    "net_custody_cents",
    "required_cents",
    "checkout_count",
    "deposit_checkout_count",
    "refund_count",
)


blank_month = _blank_month_fn(SUM_KEYS, ("rental_count",))


def add_event(cell: dict[str, Any], column: str, part: int, required: int, amount: int) -> None:
    """One attributed share (or a whole unattributed event) into a cell."""
    cell[column] += part
    cell["net_custody_cents"] += part if column == "taken_cents" else -part
    if column == "taken_cents":
        cell["required_cents"] += required
        cell["checkout_count"] += 1
        cell["deposit_checkout_count"] += 1 if amount > 0 else 0
    else:
        cell["refund_count"] += 1


def allocate(amount: int, weights: list[int]) -> list[int]:
    """Split a non-negative amount over lines by deposit weight: exact
    shares floored, remaining cents to the largest fractional parts,
    earliest line first on ties; all-zero weights split evenly."""
    return _allocate(amount, weights, zero_remainder="spread", negative="floor")


class DepositRecorder(Protocol):
    """One custody event into a scope's cells; ``month`` None is pre-window."""

    def __call__(
        self,
        *,
        month: str | None,
        column: str,
        amount: int,
        required: int,
        rental_id: int | None,
        customer_id: int,
        lines: list[tuple[int, int]],
    ) -> None: ...


def feed_deposit_events(
    store: Store,
    start_text: str,
    end_text: str,
    window: dict[str, Any],
    record: DepositRecorder,
    *,
    customer: bool,
) -> None:
    """Feed every checkout and marker refund before ``end_text``.

    Lines load in house split order (depot then asset code) with
    their deposit weights; checkouts feed ``taken_cents`` with the
    lines' required total, marker refunds ``refunded_cents``. Window
    checkout/refund counts are line incidences. ``customer`` keeps
    the reservation join the kit reading needs for its customer
    counts; without it a rental whose reservation is gone still
    feeds, with customer 0.
    """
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
    join = "JOIN reservations rv ON rv.id = rt.reservation_id " if customer else ""
    customer_column = "rv.customer_id, " if customer else ""
    for row in store.fetch_all(
        f"SELECT rt.id AS rental_id, rt.reservation_id, {customer_column}"  # noqa: S608
        "rt.deposit_held_cents, rt.checked_out_at, "
        "substr(rt.checked_out_at, 1, 7) AS month FROM rentals rt "
        f"{join}WHERE rt.checked_out_at < ? ORDER BY rt.id",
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
            customer_id=int(row["customer_id"]) if customer else 0,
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


def aggregates(
    store: Store,
    cohort: _CohortWindow,
    scope_ids: set[int],
) -> dict[str, Any]:
    """Per-asset monthly custody in scope, plus reconciliation figures.
    Events before the window fold into opening balances; three set-based
    queries: lines (depot then asset code), checkouts, marker refunds."""
    start_text, end_text, segments = cohort
    state = _cohort_state(segments, blank_month, SUM_KEYS)
    opening: dict[int, int] = {}
    outside_opening = unattributed_opening = window_opening = 0
    window_rentals: set[int] = set()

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
        del customer_id  # asset cells count rentals, never customers
        nonlocal outside_opening, unattributed_opening, window_opening
        sign = 1 if column == "taken_cents" else -1
        if month is None:
            window_opening += sign * amount
        else:
            state.window[column] += amount
            state.window["net_custody_cents"] += sign * amount
            state.window["required_cents"] += required
            if rental_id is not None:
                window_rentals.add(rental_id)
        if not lines:
            if month is None:
                unattributed_opening += sign * amount
            else:
                add_event(state.unattributed[month], column, amount, required, amount)
                if rental_id is not None:
                    state.stray_rentals[month].add(rental_id)
            return
        parts = allocate(amount, [weight for _asset, weight in lines])
        for (asset_id, weight), part in zip(lines, parts, strict=True):
            if month is None:
                if asset_id in scope_ids:
                    opening[asset_id] = opening.get(asset_id, 0) + sign * part
                else:
                    outside_opening += sign * part
                continue
            if asset_id not in scope_ids:
                add_event(state.outside, column, part, weight, amount)
                continue
            cell = state.cell(asset_id, month, blank_month)
            add_event(cell, column, part, weight, amount)
            state.track_seen(asset_id, month, rental_id=rental_id)

    feed_deposit_events(store, start_text, end_text, state.window, record, customer=False)
    _stamp_seen_counts(
        state.monthly,
        state.unattributed,
        rentals_seen=state.rentals_seen,
        stray_rentals=state.stray_rentals,
    )
    return dict(
        monthly=state.monthly,
        opening=opening,
        asset_rentals=state.asset_rentals,
        scope_rentals_by_month=state.scope_rentals_by_month,
        unattributed=state.unattributed,
        outside=state.outside,
        window=state.window,
        outside_opening=outside_opening,
        unattributed_opening=unattributed_opening,
        window_opening=window_opening,
        window_rental_count=len(window_rentals),
    )
