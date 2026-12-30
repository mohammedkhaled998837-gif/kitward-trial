"""Customer wallet: money held for, and owed by, each customer.

A customer's wallet is the settlement position read the other way
round. A positive balance is money owed to the business; a negative
balance is wallet credit -- cash taken beyond what was billed, held
for the customer against future hires. Deposit custody sits beside
the wallet, never inside it: deposits are the customer's money held
as security, refunded through the deposit path, and they neither
settle charges when taken nor un-settle them when handed back. The
two figures are still worth stating together, because together they
are every cent of the customer's money the business is holding, and
custody beside an amount owed is the cover the business already has
if the balance is never paid.

Custody is floored per rental: a rental refunded beyond its deposit
holds nothing, and the excess is counted and flagged rather than
netted against another rental's deposit. Deposit refunds are the
``refund`` payments whose note carries the ledger's deposit-refund
marker, matched case-insensitively exactly as the ledger matches
them; every other refund is an ordinary settlement movement.

The position is judged at ``as_of`` from records created at or
before it, so a past instant reproduces that day's wallet. The
trailing window movements are the half-open span ending at
``as_of``. The report is read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward.customer_segments_support import (
    aware_evaluation_instant as _evaluation_instant,
)
from kitward.customer_wallet_cohort import Wallet as _Wallet
from kitward.customer_wallet_cohort import load as _load
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import rounded as _rounded
from kitward.validation import require_code

__all__ = ["Instant", "customer_wallet", "wallet_report", "wallet_rows"]

Instant = datetime | str

_BANDS = ("owing_exposed", "owing_covered", "in_credit", "settled", "dormant")


def _checked_window(window_days: int) -> int:
    if isinstance(window_days, bool) or not isinstance(window_days, int):
        raise ValidationError("window_days must be a whole number of days", code="bad_int")
    if not 1 <= window_days <= 3650:
        raise ValidationError("window_days must be between 1 and 3650", code="bad_int")
    return window_days


def _row(customer: dict[str, Any], wallet: _Wallet, moment: datetime) -> dict[str, Any]:
    balance = wallet.balance
    owed = max(balance, 0)
    credit = max(-balance, 0)
    custody, excess, excess_rentals = wallet.custody()
    limit = int(customer["credit_limit_cents"])
    active = wallet.last_movement is not None
    if not active and balance == 0:
        band = "dormant"
    elif credit > 0:
        band = "in_credit"
    elif owed == 0:
        band = "settled"
    elif custody >= owed:
        band = "owing_covered"
    else:
        band = "owing_exposed"

    reasons: list[str] = []
    if customer["blocked"]:
        reasons.append("blocked_customer")
    if limit > 0 and owed > limit:
        reasons.append("over_credit_limit")
    if owed > 0 and custody >= owed:
        reasons.append("custody_covers_balance")
    if excess > 0:
        reasons.append("over_refunded_deposits")
    window_moved = any(wallet.window.values())
    if credit > 0 and not window_moved:
        reasons.append("credit_idle")
    if band == "dormant":
        reasons.append("dormant")

    return {
        "customer_code": customer["code"],
        "name": customer["name"],
        "contact": customer["contact"],
        "blocked": bool(customer["blocked"]),
        "band": band,
        "balance_cents": balance,
        "owed_cents": owed,
        "wallet_credit_cents": credit,
        "custody_cents": custody,
        "total_customer_funds_cents": credit + custody,
        "net_exposure_cents": owed - custody,
        "charges_cents": wallet.charges,
        "payments_cents": wallet.payments,
        "refunds_cents": wallet.refunds,
        "writeoffs_cents": wallet.writeoffs,
        "deposits_taken_cents": wallet.deposits_taken,
        "deposit_refunds_cents": wallet.deposit_refunds,
        "over_refunded_cents": excess,
        "over_refunded_rentals": excess_rentals,
        "credit_limit_cents": limit,
        "credit_headroom_cents": (limit - owed) if limit > 0 else None,
        "credit_utilisation_percent": (
            _rounded(Fraction(owed * 100, limit)) if limit > 0 else None
        ),
        "window": dict(wallet.window),
        "last_movement_at": (
            format_instant(wallet.last_movement) if wallet.last_movement else None
        ),
        "days_since_movement": (
            (moment - wallet.last_movement).days if wallet.last_movement else None
        ),
        "reasons": reasons,
    }


def wallet_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    window_days: int = 90,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked customer wallets at ``as_of``, largest exposure first.

    Read-only. ``limit`` caps the ranked list only; totals, band
    counts and the watchlist cover every customer registered by
    ``as_of``. Customers registered after it are excluded and counted.
    """
    moment = _evaluation_instant(as_of)
    window = _checked_window(window_days)
    cap = _checked_limit(limit)
    window_start = moment - timedelta(days=window)

    customers, wallets, excluded = _load(store, moment, window_start)
    rows = [_row(customer, wallets[customer["code"]], moment) for customer in customers]
    rows.sort(key=lambda r: (-r["net_exposure_cents"], -r["owed_cents"], r["customer_code"]))
    for rank, row in enumerate(rows, start=1):
        row["rank"] = rank

    bands = {name: 0 for name in _BANDS}
    for row in rows:
        bands[row["band"]] += 1
    watchlist = [
        row["customer_code"]
        for row in rows
        if row["band"] == "owing_exposed" or "over_credit_limit" in row["reasons"]
    ]
    totals = {
        "customer_count": len(rows),
        "excluded_count": excluded,
        "owed_cents": sum(row["owed_cents"] for row in rows),
        "wallet_credit_cents": sum(row["wallet_credit_cents"] for row in rows),
        "custody_cents": sum(row["custody_cents"] for row in rows),
        "balance_cents": sum(row["balance_cents"] for row in rows),
        "total_customer_funds_cents": sum(row["total_customer_funds_cents"] for row in rows),
        "net_exposure_cents": sum(row["net_exposure_cents"] for row in rows),
        "over_refunded_cents": sum(row["over_refunded_cents"] for row in rows),
        "band_counts": bands,
        "watchlist": watchlist,
        "watchlist_count": len(watchlist),
    }
    return {
        "as_of": format_instant(moment),
        "window_days": window,
        "window_starts_at": format_instant(window_start),
        "customers": rows[:cap] if cap is not None else rows,
        "totals": totals,
    }


def customer_wallet(
    store: Store,
    customer_code: str,
    *,
    as_of: Instant | None = None,
    window_days: int = 90,
) -> dict[str, Any]:
    """One customer's wallet, keeping its fleet rank."""
    code = require_code(customer_code, field="customer_code")
    report = wallet_report(store, as_of=as_of, window_days=window_days)
    for row in report["customers"]:
        if row["customer_code"] == code:
            return dict(row)
    exists = store.fetch_one("SELECT code FROM customers WHERE code = ?", (code,))
    if exists is not None:
        raise ValidationError(f"customer {code} registered after as_of", code="bad_time")
    raise NotFoundError(f"customer {code} not found", code="customer_not_found")


def wallet_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten the ranked wallets for CSV/table rendering."""
    if not isinstance(report, Mapping) or "customers" not in report or "totals" not in report:
        raise ValidationError("not a customer wallet report", code="bad_report")
    rows: list[dict[str, Any]] = []
    for entry in report["customers"]:
        row = {key: value for key, value in entry.items() if key not in ("window", "reasons")}
        row.update({f"window_{key}": value for key, value in entry["window"].items()})
        row["reasons"] = ",".join(entry["reasons"])
        rows.append(row)
    return rows
