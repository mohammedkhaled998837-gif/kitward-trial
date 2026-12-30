"""Weekly cash flow: money in, money out, and what was billed beside it.

The report is read-only and uses a half-open window
``[starts_at, ends_at)``. Every UTC calendar week (Monday 00:00 to
the next Monday, the same convention as the demand forecast) that
intersects the window appears, zero-filled, with its clipped bounds,
so a quiet week reads as an explicit zero rather than a gap. A
payment or charge belongs to the week in which it was recorded;
rows recorded outside the window never appear, and a row exactly at
``ends_at`` belongs to the next window.

Cash is kept apart from billing, because the two answer different
questions. Cash in is settlement ``payment`` rows plus deposits
received: a deposit is custody money, not revenue, but it is real
cash through the till while it is held. Cash out is ordinary
refunds plus deposit refunds (the ``refund`` rows whose note carries
the ledger's ``"deposit refund"`` marker, matched case-insensitively
exactly as the balance calculation matches it). ``net_cash_cents``
is cash in less cash out, and ``cumulative_net_cash_cents`` runs
that net forward from the window start; it is a movement within the
window, not a bank balance, because the report knows nothing about
cash held before the window opened.

Write-offs move no cash, so they are reported beside the cash
figures as ``writeoff_cents`` and never folded into them. Charges
are the accrual side: ``billed_gross_cents`` is positive charges,
``billed_credits_cents`` the magnitude of negative adjustment
charges, and ``billed_net_cents`` the difference. The two sides
meet in ``receivables_change_cents`` -- billed net, less settlement
payments in, plus ordinary refunds out, less write-offs -- which is
exactly how much the amount customers owe moved in that week, the
same identity the customer balance is built from. Deposit custody
has its own movement, ``custody_change_cents``: deposits received
less deposit refunds, never netted against receivables.

``collection_percent`` is settlement payments in as a percentage of
billed net, two decimals half-up. It is ``None`` when billed net is
not positive, because collecting against zero or negative billing
is not a meaningful percentage, and it can exceed 100 when a week
collects earlier weeks' billing. Money is exact integer cents
throughout; every weekly figure sums to the headline totals.

An optional customer filter restricts both sides to one customer:
payments by their recorded customer, charges through their rental's
reservation. An unknown code is refused rather than reported as a
quiet customer. Payments carry no business instant separate from
their recording instant, so a payment recorded late lands in the
week it was recorded, not the week the money changed hands; that
limit is stated rather than papered over.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward import markers
from kitward.cash_flow_support import DEPOSIT_REFUND_MARKER as _DEPOSIT_REFUND_MARKER
from kitward.cash_flow_support import WEEK as _WEEK
from kitward.cash_flow_support import Instant, cash_movements, is_internal_deposit
from kitward.cash_flow_support import Week as _Week
from kitward.cash_flow_support import moment as _moment
from kitward.cash_flow_support import week_starts as _week_starts
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, require_window
from kitward.validation import require_code

__all__ = ["Instant", "cash_flow", "cash_flow_rows"]


def cash_flow(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
) -> dict[str, Any]:
    """Weekly cash in/out beside billing over ``[starts_at, ends_at)``.

    Read-only. Weeks are UTC Monday-to-Monday, zero-filled, with
    bounds clipped to the window. ``customer_code`` restricts both
    the payment and charge sides to one customer; an unknown code
    is ``customer_not_found``, never a zero-filled report.
    """
    start = _moment(starts_at, field="starts_at")
    end = _moment(ends_at, field="ends_at")
    require_window(start, end)
    customer_id: int | None = None
    if customer_code is not None:
        code = require_code(customer_code, field="customer_code")
        row = store.fetch_one("SELECT id FROM customers WHERE code = ?", (code,))
        if row is None:
            raise NotFoundError(f"customer {code} not found", code="customer_not_found")
        customer_id = int(row["id"])

    starts = _week_starts(start, end)
    weeks = [_Week() for _ in starts]

    def bucket(created_at: str) -> _Week:
        moment = markers.stored_moment(created_at, field="created_at")
        index = (moment - starts[0]).days // 7
        return weeks[index]

    # One cash function for all three money tables; deposit kept
    # against the balance (method "deposit") is internal and never
    # cash in or out, and its custody twin is not a cash refund.
    for row in cash_movements(store):
        at = str(row["at"])
        if not format_instant(start) <= at < format_instant(end):
            continue
        if customer_id is not None and row["customer_id"] != customer_id:
            continue
        if is_internal_deposit(row):
            continue
        week = bucket(at)
        amount = int(row["amount_cents"])
        kind = str(row["kind"])
        if kind == "consumable_account":
            # Billed, not cash; a rental sale already sits in charges.
            if row["charge_id"] is None:
                week.billed_gross_cents += amount
                week.charge_count += 1
            continue
        week.payment_count += 1
        if kind in ("payment", "consumable_cash"):
            week.payments_in_cents += amount
            if kind == "consumable_cash":
                week.billed_gross_cents += amount
                week.charge_count += 1
        elif kind in ("deposit", "instalment"):
            week.deposits_in_cents += amount
        elif kind == "writeoff":
            week.writeoff_cents += amount
        elif str(row["note"]).lower().startswith(_DEPOSIT_REFUND_MARKER):
            week.deposit_refunds_out_cents += amount
        else:
            week.refunds_out_cents += amount

    charge_sql = (
        "SELECT ch.amount_cents, ch.created_at FROM charges ch "
        "JOIN rentals rt ON rt.id = ch.rental_id "
        "JOIN reservations r ON r.id = rt.reservation_id "
        "WHERE ch.created_at >= ? AND ch.created_at < ?"
    )
    charge_params: list[Any] = [format_instant(start), format_instant(end)]
    if customer_id is not None:
        charge_sql += " AND r.customer_id = ?"
        charge_params.append(customer_id)
    for row in store.fetch_all(charge_sql, tuple(charge_params)):
        week = bucket(str(row["created_at"]))
        amount = int(row["amount_cents"])
        week.charge_count += 1
        if amount > 0:
            week.billed_gross_cents += amount
        elif amount < 0:
            week.billed_credits_cents -= amount

    entries: list[dict[str, Any]] = []
    cumulative = 0
    for week_start, week in zip(starts, weeks, strict=True):
        cumulative += week.net_cash_cents
        entries.append(
            {
                "week_start": format_instant(week_start),
                "starts_at": format_instant(max(week_start, start)),
                "ends_at": format_instant(min(week_start + _WEEK, end)),
                **week.figures(),
                "cumulative_net_cash_cents": cumulative,
            }
        )

    totals_week = _Week()
    for week in weeks:
        totals_week.payments_in_cents += week.payments_in_cents
        totals_week.deposits_in_cents += week.deposits_in_cents
        totals_week.refunds_out_cents += week.refunds_out_cents
        totals_week.deposit_refunds_out_cents += week.deposit_refunds_out_cents
        totals_week.writeoff_cents += week.writeoff_cents
        totals_week.billed_gross_cents += week.billed_gross_cents
        totals_week.billed_credits_cents += week.billed_credits_cents
        totals_week.payment_count += week.payment_count
        totals_week.charge_count += week.charge_count
    totals = totals_week.figures()
    totals["week_count"] = len(entries)
    totals["positive_weeks"] = sum(1 for week in weeks if week.net_cash_cents > 0)
    totals["negative_weeks"] = sum(1 for week in weeks if week.net_cash_cents < 0)

    return {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "customer_code": customer_code,
        "weeks": entries,
        "totals": totals,
    }


def cash_flow_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a cash-flow report's weeks for CSV/table rendering.

    A mapping that is not a cash-flow report is refused with
    ``bad_report`` rather than rendered as nonsense rows.
    """
    weeks = report.get("weeks") if isinstance(report, Mapping) else None
    if not isinstance(weeks, list) or not all(isinstance(week, Mapping) for week in weeks):
        raise ValidationError("not a cash flow report", code="bad_report")
    rows: list[dict[str, Any]] = []
    for week in weeks:
        if "week_start" not in week or "net_cash_cents" not in week:
            raise ValidationError("not a cash flow report", code="bad_report")
        rows.append(dict(week))
    return rows
