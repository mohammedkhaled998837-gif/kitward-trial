"""Customer credit scores from observed payment behaviour.

Measured from the ledger, not outside data: every rental whose net
charges recorded at or before ``as_of`` are positive is one payment
obligation, due ``payment_terms_days`` after the rental's due instant
(the invoice default). Settlements are payments and write-offs less
ordinary refunds; deposit custody never counts, as in customer
balances. A tied settlement applies to its rental first, any
remainder to the oldest outstanding deadline (mirroring receivables
aging); an ordinary refund reopens the newest allocated debt first.
An obligation settles at the last instant its allocated settlements
reach its full amount, so a reopening refund moves that instant to
the repayment.

Four components make 100 points, each computed with exact rational
arithmetic and presented at two decimals; the band is decided on the
exact score (``excellent`` from 85, ``good`` from 70, ``fair`` from
55, ``poor`` from 40, ``critical`` below):

- Timeliness (40): amount-weighted over obligations settled or past
  their deadline. Settling by the deadline earns the full share;
  each day late removes a sixtieth of it, reaching zero at sixty
  days. Unsettled obligations age to ``as_of``. Obligations not yet
  due and unpaid are excluded: they have had no chance to be late.
- Completeness (25): the settled share of obligations that are due
  or already settled early.
- Utilisation (20): headroom against a positive credit limit; owing
  the whole limit earns nothing here. When no limit is enforced (a
  limit of zero means none, matching checkout) the component instead
  measures overdue money against lifetime obligations, so a current
  invoice inside its terms is not treated as maxed-out credit.
- Write-off conduct (15): write-offs settle a balance without the
  customer paying, so allocated write-offs remove twice their share
  of lifetime obligations, capped at the whole component.

A component with no evidence yet earns its full points, so a new
customer can score highly; ``confidence`` (``low`` under three
obligations, ``medium`` under six, ``high`` from six) and the
``thin_history`` reason say how much history backs the number. No
positive obligation at all is ``unrated`` with a ``None`` score.
Blocked customers are scored like anyone else and flagged.
``recommended_limit_cents`` scales average monthly obligations by
band (twice excellent, 1.5 good, once fair, half poor, else zero).
Everything is judged at ``as_of``; later charges and settlements are
invisible, so a past instant reproduces that day's scores. Charges
recorded after a payment still join that rental's obligation, so
paying early can prepay later damage. The report is read-only.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.credit_score_data import _deposit_refunds, _obligations, _settlements
from kitward.credit_score_scoring import score_row as _score_row
from kitward.credit_score_scoring import two_decimals as _two_decimals
from kitward.customer_segments_support import customer_rows_fn as _customer_rows_fn
from kitward.customer_segments_support import evaluation_instant as _evaluation_instant
from kitward.errors import NotFoundError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code, require_int

Instant = datetime | str

__all__ = [
    "Instant",
    "credit_score_report",
    "credit_score_rows",
    "customer_credit_score",
]

_BANDS = ("excellent", "good", "fair", "poor", "critical", "unrated")
_WATCHLIST_KEYS = (
    "customer_code",
    "name",
    "contact",
    "blocked",
    "score",
    "band",
    "confidence",
    "balance_cents",
    "overdue_cents",
    "oldest_overdue_days",
    "reasons",
)
_ROW_KEYS = (
    "customer_code",
    "name",
    "blocked",
    "score",
    "band",
    "confidence",
    "obligations",
    "on_time_rate_percent",
    "average_late_days",
    "balance_cents",
    "overdue_cents",
    "oldest_overdue_days",
    "credit_limit_cents",
    "recommended_limit_cents",
)


def credit_score_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    payment_terms_days: int = 14,
) -> dict[str, Any]:
    """Read-only scores for every customer; watchlist worst first.

    ``as_of`` is an aware datetime or ISO text with offset; fractional
    seconds are refused (``bad_time``). Terms are 0-365 (``bad_int``).
    """
    terms = require_int(payment_terms_days, field="payment_terms_days", minimum=0, maximum=365)
    moment = _evaluation_instant(as_of)
    as_of_text = format_instant(moment)
    rentals: dict[int, list[dict[str, Any]]] = {}
    for row in _obligations(store, as_of_text):
        rentals.setdefault(int(row["customer_id"]), []).append(row)
    events: dict[int, list[dict[str, Any]]] = {}
    for row in _settlements(store, as_of_text):
        events.setdefault(int(row["customer_id"]), []).append(row)
    refunds = _deposit_refunds(store, as_of_text)
    customers = store.fetch_all(
        "SELECT id, code, name, contact, credit_limit_cents, blocked FROM customers ORDER BY code"
    )
    rows = [
        _score_row(
            customer,
            rentals.get(int(customer["id"]), []),
            events.get(int(customer["id"]), []),
            refunds.get(int(customer["id"]), 0),
            moment,
            terms,
        )
        for customer in customers
    ]
    exact_scores = [row.pop("_exact_score") for row in rows]
    rated = [score for score in exact_scores if score is not None]
    counts = {band: sum(1 for row in rows if row["band"] == band) for band in _BANDS}
    watch = [
        row for row in rows if row["band"] in ("poor", "critical") or int(row["overdue_cents"]) > 0
    ]
    watch.sort(
        key=lambda row: (
            row["score"] if row["score"] is not None else -1.0,
            -int(row["overdue_cents"]),
            str(row["customer_code"]),
        )
    )
    return {
        "as_of": as_of_text,
        "payment_terms_days": terms,
        "customers": rows,
        "watchlist": [{key: row[key] for key in _WATCHLIST_KEYS} for row in watch],
        "totals": {
            "customer_count": len(rows),
            "rated_count": len(rated),
            **{f"{band}_count": counts[band] for band in _BANDS},
            "average_score": (
                _two_decimals(sum(rated, Fraction(0)) / len(rated)) if rated else None
            ),
            "obligations_cents": sum(int(row["obligations_cents"]) for row in rows),
            "balance_cents": sum(int(row["balance_cents"]) for row in rows),
            "overdue_cents": sum(int(row["overdue_cents"]) for row in rows),
            "overdue_customer_count": sum(1 for row in rows if int(row["overdue_cents"]) > 0),
            "writeoff_cents": sum(int(row["writeoff_cents"]) for row in rows),
            "blocked_count": sum(1 for row in rows if row["blocked"]),
        },
    }


def customer_credit_score(
    store: Store,
    customer_code: str,
    *,
    as_of: Instant | None = None,
    payment_terms_days: int = 14,
) -> dict[str, Any]:
    """One customer's score; unknown codes are ``customer_not_found``."""
    code = require_code(customer_code, field="customer code")
    report = credit_score_report(store, as_of=as_of, payment_terms_days=payment_terms_days)
    for row in report["customers"]:
        if row["customer_code"] == code:
            return {
                "as_of": report["as_of"],
                "payment_terms_days": report["payment_terms_days"],
                **row,
            }
    raise NotFoundError(f"customer {code!r} does not exist", code="customer_not_found")


credit_score_rows = _customer_rows_fn("band", "credit_score_report", _ROW_KEYS)
