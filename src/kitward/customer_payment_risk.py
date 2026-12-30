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

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.customer_payment_risk_ledger import load as _load
from kitward.customer_payment_risk_scoring import row as _row
from kitward.customer_payment_risk_scoring import two_decimals as _two_decimals
from kitward.customer_segments_support import aware_evaluation_instant as _evaluation_instant
from kitward.customer_segments_support import customer_rows_fn as _customer_rows_fn
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import checked_limit as _checked_limit
from kitward.validation import require_code

Instant = datetime | str

__all__ = [
    "Instant",
    "customer_payment_risk",
    "payment_risk_report",
    "payment_risk_rows",
]

_BANDS = ("critical", "high", "elevated", "watch", "low", "unrated")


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
    rated = [row for row in rows if row["_score_exact"] is not None]
    rated.sort(
        key=lambda r: (
            -r["_score_exact"],
            -max(int(r["balance_cents"]), 0),
            str(r["customer_code"]),
        )
    )
    unrated = sorted(
        (row for row in rows if row["_score_exact"] is None),
        key=lambda r: str(r["customer_code"]),
    )
    ranked = rated + unrated
    for position, row in enumerate(rated, start=1):
        row["rank"] = position
    for row in unrated:
        row["rank"] = None

    counts = {band: sum(1 for row in rows if row["band"] == band) for band in _BANDS}
    scores = sorted(row["_score_exact"] for row in rated)
    average = sum(scores, Fraction(0)) / len(scores) if scores else None
    median = None
    if scores:
        middle = len(scores) // 2
        median = scores[middle] if len(scores) % 2 else (scores[middle - 1] + scores[middle]) / 2
    watch_keys = [
        "rank",
        "customer_code",
        "name",
        "contact",
        "blocked",
        "band",
        "risk_score",
        "balance_cents",
        "oldest_age_days",
        "expected_loss_cents",
        "reasons",
    ]
    watchlist = [
        {key: row[key] for key in watch_keys}
        for row in rated
        if row["band"] in ("critical", "high")
    ]
    listed = ranked if cap is None else ranked[:cap]
    for row in ranked:
        del row["_score_exact"]
    return {
        "as_of": format_instant(moment),
        "customers": listed,
        "watchlist": watchlist,
        "totals": {
            "customer_count": len(rows),
            "rated_count": len(rated),
            "unrated_count": len(unrated),
            "excluded_not_registered_count": excluded,
            "band_counts": counts,
            "average_score": _two_decimals(average) if average is not None else None,
            "median_score": _two_decimals(median) if median is not None else None,
            "gross_billed_cents": sum(int(row["gross_billed_cents"]) for row in rated),
            "balance_owed_cents": sum(max(int(row["balance_cents"]), 0) for row in rows),
            "overdue_cents": sum(int(row["overdue_cents"]) for row in rows),
            "writeoff_cents": sum(int(row["writeoff_cents"]) for row in rows),
            "expected_loss_cents": sum(int(row["expected_loss_cents"]) for row in rated),
            "watchlist_count": len(watchlist),
            "watchlist_expected_loss_cents": sum(int(e["expected_loss_cents"]) for e in watchlist),
        },
    }


def customer_payment_risk(
    store: Store, customer_code: str, *, as_of: Instant | None = None
) -> dict[str, Any]:
    """One customer's payment risk, keeping its fleet rank.

    Unknown is ``customer_not_found``; registered after
    ``as_of`` is ``bad_time``, never an unrated customer.
    """
    code = require_code(customer_code, field="customer code")
    moment = _evaluation_instant(as_of)
    found = store.fetch_one("SELECT created_at FROM customers WHERE code = ?", (code,))
    if found is None:
        raise NotFoundError(f"customer {code!r} does not exist", code="customer_not_found")
    if str(found["created_at"]) > format_instant(moment):
        raise ValidationError(f"customer {code!r} was not registered at as_of", code="bad_time")
    report = payment_risk_report(store, as_of=moment)
    for row in report["customers"]:
        if row["customer_code"] == code:
            return {"as_of": report["as_of"], **row}
    raise NotFoundError(f"customer {code!r} does not exist", code="customer_not_found")


payment_risk_rows = _customer_rows_fn(
    "band",
    "payment_risk_report",
    "rank customer_code name blocked band risk_score balance_cents oldest_age_days "
    "overdue_cents paid_within_30_percent writeoff_cents expected_loss_cents",
)
