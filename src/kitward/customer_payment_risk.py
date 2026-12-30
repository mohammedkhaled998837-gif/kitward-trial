"""Customer payment-risk scoring from arrears, speed and write-offs.

The collections question at an instant: whose open balance is
least likely to arrive, and how much is at risk? Score 0-100
from five exact components; bands/ranking use the exact
fraction, presented half-up at two decimals.

Charges and settlements replay first-in-first-out, so arrears
age measures real open lots, not the net balance. A credit
charge settles oldest lots but is not cash; an ordinary refund
reverses newest cash first and reopens those lots; a refund
beyond all cash received opens a synthetic lot, so
``open - unallocated == balance`` always holds. Deposits and
deposit refunds are custody beside settlement, never netted.

Components: **arrears age (30)**, oldest open lot, full at 90
days; **exposure (25)**, balance owed against the credit limit
when set, else lifetime net billed, full at that basis;
**settlement speed (20)**, share of gross billed *not* paid in
cash within 30 days of its charge (prepayments count, write-offs
and credits never do); **write-off history (15)**, write-offs
over gross billed, full at a quarter; **overdue share (10)**,
open money aged over 30 days over gross billed, full at half.

Bands: ``critical`` 75, ``high`` 55, ``elevated`` 35, ``watch``
15, else ``low``. No positive charge by ``as_of`` is ``unrated``
(``None`` score); registered after ``as_of`` is excluded and
counted. ``expected_loss_cents`` weights balance owed by the
exact score. Judged at ``as_of``; read-only.
"""

from __future__ import annotations

from typing import Any

from kitward.customer_payment_risk_ledger import load as _load
from kitward.customer_payment_risk_scoring import row as _row
from kitward.customer_segments_support import aware_evaluation_instant as _evaluation_instant
from kitward.customer_segments_support import customer_rows_fn as _customer_rows_fn
from kitward.customer_segments_support import risk_ranking as _risk_ranking
from kitward.customer_segments_support import risk_totals as _risk_totals
from kitward.customer_segments_support import risk_watchlist as _risk_watchlist
from kitward.customer_segments_support import single_customer_risk as _single_customer_risk
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import Instant as Instant
from kitward.trend_support import checked_limit as _checked_limit

__all__ = ["Instant", "customer_payment_risk", "payment_risk_report", "payment_risk_rows"]


def payment_risk_report(
    store: Store, *, as_of: Instant | None = None, limit: int | None = None
) -> dict[str, Any]:
    """Read-only payment-risk scores for every customer at ``as_of``.

    Worst first (exact score, balance owed, code), unrated last;
    ``limit`` (1-1000) caps the list only, totals and the
    critical/high watchlist cover everyone. Absurd limits are
    ``bad_int`` unrendered; fractional/offset-less ``as_of`` is
    ``bad_time``.
    """
    cap = _checked_limit(limit)
    moment = _evaluation_instant(as_of)
    customers, ledgers, excluded = _load(store, moment)
    rows = [_row(row, ledgers[str(row["code"])], moment) for row in customers]
    rated, unrated, ranked = _risk_ranking(rows, lambda r: max(int(r["balance_cents"]), 0))
    watchlist = _risk_watchlist(
        rated,
        "rank customer_code name contact blocked band risk_score "
        "balance_cents oldest_age_days expected_loss_cents reasons",
    )
    listed = ranked if cap is None else ranked[:cap]
    totals = _risk_totals(
        rows,
        rated,
        unrated,
        excluded,
        {
            "gross_billed_cents": sum(int(row["gross_billed_cents"]) for row in rated),
            "balance_owed_cents": sum(max(int(row["balance_cents"]), 0) for row in rows),
            "overdue_cents": sum(int(row["overdue_cents"]) for row in rows),
            "writeoff_cents": sum(int(row["writeoff_cents"]) for row in rows),
            "expected_loss_cents": sum(int(row["expected_loss_cents"]) for row in rated),
        },
        watchlist,
        "watchlist_expected_loss_cents",
    )
    for row in ranked:
        del row["_score_exact"]
    return {
        "as_of": format_instant(moment),
        "customers": listed,
        "watchlist": watchlist,
        "totals": totals,
    }


def customer_payment_risk(
    store: Store, customer_code: str, *, as_of: Instant | None = None
) -> dict[str, Any]:
    """One customer's payment risk, keeping its fleet rank.

    Unknown is ``customer_not_found``; registered after
    ``as_of`` is ``bad_time``, never an unrated customer.
    """
    moment = _evaluation_instant(as_of)
    return _single_customer_risk(
        store, customer_code, moment, lambda: payment_risk_report(store, as_of=moment)
    )


payment_risk_rows = _customer_rows_fn(
    "band",
    "payment_risk_report",
    "rank customer_code name blocked band risk_score balance_cents oldest_age_days "
    "overdue_cents paid_within_30_percent writeoff_cents expected_loss_cents",
)
