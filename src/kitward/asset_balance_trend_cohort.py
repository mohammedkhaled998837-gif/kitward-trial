"""Asset balance trend cohort: monthly balance shares loading.

The loading layer behind the asset balance trend report: blank month
cells, the balance-column signs, settlement classification, and the
set-based aggregates that split charges and settlements across rental
lines, fold pre-window events into opening balances, and total the
unattributed, out-of-scope and excluded-custody reconciliation.
"""

from __future__ import annotations

from typing import Any, Protocol, TypeVar

from kitward.asset_revenue_trend_cohort import split as _split
from kitward.store import Store
from kitward.trend_support import CohortWindow as _CohortWindow
from kitward.trend_support import blank_month_fn as _blank_month_fn
from kitward.trend_support import cohort_state as _cohort_state
from kitward.trend_support import reservation_lines as _reservation_lines
from kitward.trend_support import stamp_seen_counts as _stamp_seen_counts

SUM_KEYS = (
    "charges_cents",
    "payments_cents",
    "refunds_cents",
    "writeoffs_cents",
    "net_change_cents",
    "charge_count",
    "settlement_count",
    "event_count",
)
# How each column moves the balance: charges/refunds up, payments/write-offs down.
SIGNS = {"charges_cents": 1, "payments_cents": -1, "refunds_cents": 1, "writeoffs_cents": -1}


blank_month = _blank_month_fn(SUM_KEYS, ("rental_count", "customer_count"))


def add(cell: dict[str, Any], column: str, part: int) -> None:
    """One attributed share (or a whole unattributed event) into a cell."""
    cell[column] += part
    cell["net_change_cents"] += SIGNS[column] * part
    cell["charge_count" if column == "charges_cents" else "settlement_count"] += 1
    cell["event_count"] += 1


def settlement_column(kind: str, note: str) -> str | None:
    """The balance column a payment row feeds, or ``None`` for custody
    (deposit rows and marker refunds settle nothing, as in the ledger)."""
    if kind == "payment":
        return "payments_cents"
    if kind == "refund":
        return None if note.lower().startswith("deposit refund") else "refunds_cents"
    if kind == "writeoff":
        return "writeoffs_cents"
    return None


Line = TypeVar("Line")


class BalanceRecorder(Protocol[Line]):
    """One balance event into a scope's cells; ``month`` None is pre-window."""

    def __call__(
        self,
        *,
        month: str | None,
        column: str,
        amount: int,
        rental_id: int | None,
        customer_id: int,
        lines: list[Line],
    ) -> None: ...


def feed_balance_events(
    store: Store,
    start_text: str,
    end_text: str,
    lines_by_reservation: dict[int, list[Line]],
    record: BalanceRecorder[Line],
) -> dict[str, int]:
    """Feed every charge and settlement before ``end_text`` to ``record``.

    Charges first, then payment rows, each in id order; custody rows
    in the window total into the returned excluded figures beside the
    balance, never through ``record``.
    """
    excluded = {"deposit_cents": 0, "deposit_refund_cents": 0, "custody_count": 0}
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
        column = settlement_column(str(row["kind"]), str(row["note"]))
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
    return excluded


def aggregates(
    store: Store,
    cohort: _CohortWindow,
    scope_ids: set[int],
) -> dict[str, Any]:
    """Per-asset monthly balance shares in scope, plus reconciliation.

    Events before the window fold into opening balances. Three
    set-based queries: lines (depot then asset code), charges, and
    payment rows; custody rows in the window total beside.
    """
    start_text, end_text, segments = cohort
    state = _cohort_state(segments, blank_month, SUM_KEYS)
    opening: dict[int, int] = {}
    outside_opening = unattributed_opening = window_opening = 0
    window_rentals: set[int] = set()
    lines_by_reservation = _reservation_lines(
        store,
        "SELECT rt.reservation_id FROM charges ch "
        "JOIN rentals rt ON rt.id = ch.rental_id WHERE ch.created_at < ? "
        "UNION SELECT rt.reservation_id FROM payments p "
        "JOIN rentals rt ON rt.id = p.rental_id WHERE p.created_at < ?",
        (end_text, end_text),
    )

    def record(
        *,
        month: str | None,
        column: str,
        amount: int,
        rental_id: int | None,
        customer_id: int,
        lines: list[int],
    ) -> None:
        """One balance event: ``month`` None means before the window."""
        nonlocal outside_opening, unattributed_opening, window_opening
        sign = SIGNS[column]
        if month is None:
            window_opening += sign * amount
        else:
            add(state.window, column, amount)
            # Window counts are line incidences, like the scope cells.
            extra = (len(lines) or 1) - 1
            state.window["charge_count" if column == "charges_cents" else "settlement_count"] += (
                extra
            )
            state.window["event_count"] += extra
            if rental_id is not None:
                window_rentals.add(rental_id)
        if not lines:
            if month is None:
                unattributed_opening += sign * amount
            else:
                add(state.unattributed[month], column, amount)
                if rental_id is not None:
                    state.stray_rentals[month].add(rental_id)
                state.stray_customers[month].add(customer_id)
            return
        share, remainder = _split(amount, len(lines))
        for index, asset_id in enumerate(lines):
            part = share + (remainder if index == 0 else 0)
            if month is None:
                if asset_id in scope_ids:
                    opening[asset_id] = opening.get(asset_id, 0) + sign * part
                else:
                    outside_opening += sign * part
                continue
            if asset_id not in scope_ids:
                add(state.outside, column, part)
                continue
            cell = state.cell(asset_id, month, blank_month)
            add(cell, column, part)
            state.track_seen(asset_id, month, rental_id=rental_id, customer_id=customer_id)

    excluded = feed_balance_events(store, start_text, end_text, lines_by_reservation, record)
    _stamp_seen_counts(
        state.monthly,
        state.unattributed,
        rentals_seen=state.rentals_seen,
        stray_rentals=state.stray_rentals,
        customers_seen=state.customers_seen,
        stray_customers=state.stray_customers,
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
        excluded=excluded,
    )
