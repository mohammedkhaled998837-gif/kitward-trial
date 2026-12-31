"""Support for the weekly cash-flow report: bounds, weeks, figures.

Also the one cash function: :func:`cash_movements` reads every table
money moves in -- ``payments``, ``consumable_sales`` and
``deposit_instalment_payments`` -- and classifies each row once, so
the drawer, the cash report and every other cash surface read the
same movements instead of each counting one table of three.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from kitward.asset_report_support import WEEK as WEEK
from kitward.errors import ValidationError
from kitward.ledger_rows import DEPOSIT_REFUND_MARKER as DEPOSIT_REFUND_MARKER
from kitward.scoped_trend_support import UTC as UTC
from kitward.trend_support import Instant as Instant
from kitward.trend_support import percent as percent
from kitward.trend_support import required_moment as moment  # noqa: F401  (re-exported)

if TYPE_CHECKING:
    from kitward.store import Store


def cash_movements(store: Store) -> list[dict[str, Any]]:
    """Every money movement, classified once, oldest first.

    Kinds: the payment kinds as recorded (``payment``, ``deposit``,
    ``refund``, ``writeoff``), ``consumable_cash`` /
    ``consumable_account`` for counter sales, and ``instalment`` for
    deposit-plan payments on account. A ``payment`` whose method is
    ``deposit`` is deposit kept against the balance: internal, no
    money crosses the counter. ``at`` is when the money moved
    (``paid_at`` for instalments, ``created_at`` otherwise). A table
    that cannot be read raises, never reads as no movements.
    """
    movements: list[dict[str, Any]] = []
    for row in store.fetch_all(
        "SELECT id, customer_id, rental_id, kind, amount_cents, method, note,"
        " created_at FROM payments ORDER BY id"
    ):
        movements.append({**row, "source": "payments", "at": row["created_at"], "charge_id": None})
    for row in store.fetch_all(
        "SELECT id, customer_id, rental_id, total_cents, settlement, charge_id,"
        " method, note, created_at FROM consumable_sales ORDER BY id"
    ):
        movements.append(
            {
                "id": row["id"],
                "customer_id": row["customer_id"],
                "rental_id": row["rental_id"],
                "kind": f"consumable_{row['settlement']}",
                "amount_cents": row["total_cents"],
                "method": row["method"],
                "note": row["note"],
                "created_at": row["created_at"],
                "source": "consumable_sales",
                "at": row["created_at"],
                "charge_id": row["charge_id"],
            }
        )
    for row in store.fetch_all(
        "SELECT p.id, r.customer_id AS customer_id, p.amount_cents, p.method,"
        " p.note, p.paid_at, p.created_at FROM deposit_instalment_payments p"
        " JOIN deposit_instalment_plans pl ON pl.id = p.plan_id"
        " JOIN reservations r ON r.id = pl.reservation_id ORDER BY p.id"
    ):
        movements.append(
            {
                "id": row["id"],
                "customer_id": row["customer_id"],
                "rental_id": None,
                "kind": "instalment",
                "amount_cents": row["amount_cents"],
                "method": row["method"],
                "note": row["note"],
                "created_at": row["created_at"],
                "source": "deposit_instalment_payments",
                "at": row["paid_at"],
                "charge_id": None,
            }
        )
    movements.sort(key=lambda m: (str(m["at"]), str(m["source"]), int(m["id"])))
    return movements


def is_internal_deposit(movement: dict[str, Any]) -> bool:
    """Deposit kept against the balance: no counter cash moves."""
    return movement["source"] == "payments" and str(movement["method"]).strip().lower() == "deposit"


# Ten years of weekly buckets is far beyond any real reporting
# window; the cap keeps a forged or mistyped window from building an
# unbounded week list.
MAX_WEEKS = 520


class Week:
    """Exact accumulator for one calendar week's movements."""

    __slots__ = (
        "billed_credits_cents",
        "billed_gross_cents",
        "charge_count",
        "deposit_refunds_out_cents",
        "deposits_in_cents",
        "payment_count",
        "payments_in_cents",
        "refunds_out_cents",
        "tax_cents",
        "writeoff_cents",
    )

    billed_credits_cents: int
    billed_gross_cents: int
    charge_count: int
    deposit_refunds_out_cents: int
    deposits_in_cents: int
    payment_count: int
    payments_in_cents: int
    refunds_out_cents: int
    tax_cents: int
    writeoff_cents: int

    def __init__(self) -> None:
        for field in self.__slots__:
            setattr(self, field, 0)

    def add(self, other: Week) -> None:
        """Fold another week's figures into this one, field by field."""
        for field in self.__slots__:
            setattr(self, field, getattr(self, field) + getattr(other, field))

    @property
    def cash_in_cents(self) -> int:
        return self.payments_in_cents + self.deposits_in_cents

    @property
    def cash_out_cents(self) -> int:
        return self.refunds_out_cents + self.deposit_refunds_out_cents

    @property
    def net_cash_cents(self) -> int:
        return self.cash_in_cents - self.cash_out_cents

    @property
    def billed_net_cents(self) -> int:
        return self.billed_gross_cents - self.billed_credits_cents

    @property
    def receivables_change_cents(self) -> int:
        return (
            self.billed_net_cents
            + self.tax_cents
            - self.payments_in_cents
            + self.refunds_out_cents
            - self.writeoff_cents
        )

    @property
    def custody_change_cents(self) -> int:
        return self.deposits_in_cents - self.deposit_refunds_out_cents

    def figures(self) -> dict[str, Any]:
        order = (
            "payments_in_cents",
            "deposits_in_cents",
            "cash_in_cents",
            "refunds_out_cents",
            "deposit_refunds_out_cents",
            "cash_out_cents",
            "net_cash_cents",
            "writeoff_cents",
            "billed_gross_cents",
            "billed_credits_cents",
            "billed_net_cents",
            "tax_cents",
            "receivables_change_cents",
            "custody_change_cents",
        )
        figures = {field: getattr(self, field) for field in order}
        figures["collection_percent"] = percent(
            self.payments_in_cents, self.billed_net_cents + self.tax_cents
        )
        figures["payment_count"] = self.payment_count
        figures["charge_count"] = self.charge_count
        return figures


def week_starts(start: datetime, end: datetime) -> list[datetime]:
    """Monday 00:00 UTC of every week intersecting ``[start, end)``."""
    first = (start - timedelta(days=start.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0, tzinfo=UTC
    )
    starts: list[datetime] = []
    cursor = first
    while cursor < end:
        starts.append(cursor)
        if len(starts) > MAX_WEEKS:
            raise ValidationError(f"window spans more than {MAX_WEEKS} weeks", code="bad_window")
        cursor += WEEK
    return starts
