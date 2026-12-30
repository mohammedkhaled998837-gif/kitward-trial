"""Cohort loading for the asset payment trend.

Classification of settlement rows into money columns, blank month buckets,
and the two set-based queries that split each settlement evenly across its
rental's lines (sign-carrying remainder to the first line by depot then
asset code), total shares outside the scope and unattributed rows beside,
and collect per-asset method totals. The report module owns validation,
trend reading and assembly; this layer only loads and attributes cash.
"""

from __future__ import annotations

from typing import Any

from kitward.store import Store
from kitward.trend_support import CohortWindow as _CohortWindow
from kitward.trend_support import SplitAggregate as _SplitAggregate
from kitward.trend_support import blank_month_fn as _blank_month_fn
from kitward.trend_support import reservation_lines as _reservation_lines

SUM_KEYS = (
    "payments_cents",
    "refunds_cents",
    "net_cash_cents",
    "writeoff_cents",
    "deposit_cents",
    "deposit_refund_cents",
    "settlement_count",
)


def signed(kind: str, note: str, amount: int) -> tuple[str, int]:
    """The money column a settlement row feeds, and its signed share basis.

    Classification matches the ledger balance exactly: a refund carrying
    the deposit marker is custody out, an ordinary refund is cash back,
    a write-off is non-cash, a deposit is custody in.
    """
    if kind == "payment":
        return "payments_cents", amount
    if kind == "refund":
        if note.lower().startswith("deposit refund"):
            return "deposit_refund_cents", amount
        return "refunds_cents", amount
    if kind == "writeoff":
        return "writeoff_cents", amount
    return "deposit_cents", amount


blank_month = _blank_month_fn(SUM_KEYS, ("rental_count", "customer_count"))


def add_share(month: dict[str, Any], column: str, share: int) -> None:
    month[column] += share
    if column == "payments_cents":
        month["net_cash_cents"] += share
        month["settlement_count"] += 1
    elif column == "refunds_cents":
        month["net_cash_cents"] -= share
        month["settlement_count"] += 1


def aggregates(
    store: Store,
    cohort: _CohortWindow,
    scope_ids: set[int],
) -> dict[str, Any]:
    """Per-asset monthly shares in scope, plus reconciliation figures.

    Two set-based queries (settlements, their rentals' lines ordered depot
    then asset code); shares outside the scope and unattributed rows
    totalled beside. Method totals collect net cash shares in scope.
    """
    start_text, end_text, segments = cohort
    split = _SplitAggregate(
        segments, blank_month, SUM_KEYS, scope_ids=scope_ids, track_customers=True
    )
    methods: dict[int, dict[str, int]] = {}
    lines_by_reservation = _reservation_lines(
        store,
        "SELECT rt.reservation_id FROM payments p "
        "JOIN rentals rt ON rt.id = p.rental_id "
        "WHERE p.created_at >= ? AND p.created_at < ?",
        (start_text, end_text),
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
    for row in settlements:
        column, amount = signed(str(row["kind"]), str(row["note"]), int(row["amount_cents"]))
        rental_id = row["rental_id"]
        lines = (
            lines_by_reservation.get(int(row["reservation_id"]), [])
            if rental_id is not None
            else []
        )

        def method_total(asset_id: int, part: int, column: str = column, row: Any = row) -> None:
            if column in ("payments_cents", "refunds_cents"):
                signed_part = part if column == "payments_cents" else -part
                by_method = methods.setdefault(asset_id, {})
                by_method[str(row["method"])] = by_method.get(str(row["method"]), 0) + signed_part

        def apply_share(cell: dict[str, Any], part: int, column: str = column) -> None:
            add_share(cell, column, part)

        split.attribute(
            month=str(row["month"]),
            amount=amount,
            lines=lines,
            apply=apply_share,
            rental_id=None if rental_id is None else int(rental_id),
            customer_id=int(row["customer_id"]),
            extra=method_total,
        )
    split.finish()
    return split.result(methods=methods)
