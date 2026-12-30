"""Credit control: who owes too much, for too long, and what to hold.

The report joins three facts that already exist elsewhere and never
recomputes them differently: settlement balances from
:func:`kitward.reports.customer_balances` (deposit custody excluded),
aging buckets from :func:`kitward.ledger_reports.receivables_aging`
(balance allocated to rentals oldest-due-first), and each customer's
credit limit and blocked flag from the register. A credit limit of zero
means checkout enforces no limit, so it can never be exceeded; only a
positive limit can be overrun, matching the checkout rule and the
doctor check.

A hold is recommended for an unblocked customer who either owes more
than a positive credit limit or whose oldest allocated debt is more
than ``threshold_days`` whole days past its rental due date. The
recommendation is advice only: :func:`credit_control_report` writes
nothing. :func:`apply_holds` is the deliberate act that blocks every
recommended customer in one transaction, auditing each block with the
reasons and figures that justified it, so the trail explains itself
without the report having to be re-run. Already-blocked customers are
never re-blocked or re-audited, and applying holds twice is a no-op
the second time. Unblocking stays a manual decision elsewhere; paying
the balance down does not silently lift a hold.
"""

from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from kitward.ledger_reports import receivables_aging
from kitward.reports import Instant, _instant_text, customer_balances
from kitward.store import Store, utc_now
from kitward.validation import require_actor, require_int

_AGING_KEYS = (
    "current_cents",
    "days_1_30_cents",
    "days_31_60_cents",
    "days_61_90_cents",
    "days_over_90_cents",
)
_MAX_THRESHOLD_DAYS = 3650


def _checked_threshold(threshold_days: int) -> int:
    return require_int(
        threshold_days, field="threshold_days", minimum=0, maximum=_MAX_THRESHOLD_DAYS
    )


def _utilisation_percent(balance_cents: int, limit_cents: int) -> float | None:
    """Balance as a percentage of a positive limit, two decimal places."""
    if limit_cents <= 0:
        return None
    percent = (Decimal(balance_cents * 100) / Decimal(limit_cents)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return float(percent)


def credit_control_report(
    store: Store,
    as_of: Instant | None = None,
    *,
    threshold_days: int = 30,
) -> dict[str, Any]:
    """Read-only credit position per owing or blocked-with-balance customer.

    Rows cover every customer with a positive balance, plus blocked
    customers carrying any non-zero balance (a blocked account in
    credit is still money to hand back). Customers who owe nothing and
    are not blocked are omitted. Each row carries the exact balance,
    deposit held separately, limit position (``over_by_cents`` is zero
    unless a positive limit is exceeded; ``headroom_cents`` and
    ``utilisation_percent`` are ``None`` when no limit is enforced),
    the five aging buckets (zero for a customer in credit, whose
    balance has no due date), ``overdue_cents`` (everything aged past
    ``current``), the oldest allocated due date and its whole-day age,
    and the hold recommendation with its reasons.

    ``hold_reasons`` lists ``over_credit_limit`` and/or
    ``overdue_beyond_threshold``; the age test is strict, so debt
    exactly ``threshold_days`` old does not trigger a hold.
    ``recommended_hold`` is true only when reasons exist and the
    customer is not already blocked.
    """
    threshold = _checked_threshold(threshold_days)
    moment, as_of_text = _instant_text(as_of if as_of is not None else utc_now(), field="as_of")
    register = {
        str(row["code"]): row
        for row in store.fetch_all(
            "SELECT id, code, name, credit_limit_cents, blocked FROM customers ORDER BY code"
        )
    }
    aging = {
        str(row["customer_code"]): row for row in receivables_aging(store, moment)["customers"]
    }
    rows: list[dict[str, Any]] = []
    for balance in customer_balances(store):
        code = str(balance["customer_code"])
        customer = register[code]
        blocked = bool(customer["blocked"])
        balance_cents = int(balance["balance_cents"])
        if balance_cents <= 0 and not (blocked and balance_cents != 0):
            continue
        limit_cents = int(customer["credit_limit_cents"])
        over_by = balance_cents - limit_cents if limit_cents > 0 else 0
        over_limit = over_by > 0
        aged = aging.get(code)
        buckets = {key: int(aged[key]) if aged is not None else 0 for key in _AGING_KEYS}
        oldest_due_at = aged["oldest_due_at"] if aged is not None else None
        oldest_age_days: int | None = None
        if oldest_due_at is not None:
            due_moment, _ = _instant_text(str(oldest_due_at), field="due_at")
            oldest_age_days = max(0, int((moment - due_moment).total_seconds()) // 86400)
        reasons: list[str] = []
        if over_limit:
            reasons.append("over_credit_limit")
        if oldest_age_days is not None and oldest_age_days > threshold:
            reasons.append("overdue_beyond_threshold")
        rows.append(
            {
                "customer_code": code,
                "name": str(customer["name"]),
                "blocked": blocked,
                "credit_limit_cents": limit_cents,
                "balance_cents": balance_cents,
                "deposit_held_cents": int(balance["deposit_held_cents"]),
                "over_limit": over_limit,
                "over_by_cents": max(0, over_by),
                "headroom_cents": limit_cents - balance_cents if limit_cents > 0 else None,
                "utilisation_percent": _utilisation_percent(balance_cents, limit_cents),
                **buckets,
                "overdue_cents": sum(buckets[key] for key in _AGING_KEYS[1:]),
                "oldest_due_at": oldest_due_at,
                "oldest_age_days": oldest_age_days,
                "hold_reasons": reasons,
                "recommended_hold": bool(reasons) and not blocked,
            }
        )
    over_limit_rows = [row for row in rows if row["over_limit"]]
    blocked_rows = [row for row in rows if row["blocked"]]
    recommended = [row for row in rows if row["recommended_hold"]]
    return {
        "as_of": as_of_text,
        "threshold_days": threshold,
        "customers": rows,
        "over_limit": [row["customer_code"] for row in over_limit_rows],
        "blocked_with_balance": [row["customer_code"] for row in blocked_rows],
        "recommended_holds": [
            {
                "customer_code": row["customer_code"],
                "reasons": row["hold_reasons"],
                "balance_cents": row["balance_cents"],
                "over_by_cents": row["over_by_cents"],
                "oldest_due_at": row["oldest_due_at"],
                "oldest_age_days": row["oldest_age_days"],
            }
            for row in recommended
        ],
        "totals": {
            "customer_count": len(rows),
            "balance_cents": sum(max(0, int(row["balance_cents"])) for row in rows),
            "over_limit_count": len(over_limit_rows),
            "over_by_cents": sum(int(row["over_by_cents"]) for row in over_limit_rows),
            "blocked_with_balance_count": len(blocked_rows),
            "blocked_balance_cents": sum(int(row["balance_cents"]) for row in blocked_rows),
            "recommended_hold_count": len(recommended),
            "overdue_cents": sum(int(row["overdue_cents"]) for row in rows),
            **{key: sum(int(row[key]) for row in rows) for key in _AGING_KEYS},
        },
    }


def apply_holds(
    store: Store,
    actor: str,
    threshold_days: int = 30,
    *,
    as_of: Instant | None = None,
) -> dict[str, Any]:
    """Block every customer the report recommends holding, atomically.

    The report is recomputed inside the write transaction, so the
    figures audited are the figures acted on. Each newly blocked
    customer gets one ``customer.block`` audit row whose detail is JSON
    naming the credit hold, its reasons, the balance, the amount over
    the limit, the oldest debt age, the threshold and the as-of
    instant. Customers already blocked are reported under
    ``already_blocked`` only when they would otherwise qualify, and are
    not touched. When nobody qualifies nothing is written and
    ``held`` is empty.
    """
    actor = require_actor(actor)
    threshold = _checked_threshold(threshold_days)
    with store.transaction() as conn:
        report = credit_control_report(store, as_of, threshold_days=threshold)
        register = {
            str(row["code"]): int(row["id"])
            for row in store.fetch_all("SELECT id, code FROM customers")
        }
        held: list[dict[str, Any]] = []
        for recommendation in report["recommended_holds"]:
            code = str(recommendation["customer_code"])
            conn.execute(
                "UPDATE customers SET blocked = 1 WHERE id = ? AND blocked = 0",
                (register[code],),
            )
            detail = json.dumps(
                {
                    "credit_hold": True,
                    "customer_code": code,
                    "reasons": recommendation["reasons"],
                    "balance_cents": recommendation["balance_cents"],
                    "over_by_cents": recommendation["over_by_cents"],
                    "oldest_due_at": recommendation["oldest_due_at"],
                    "oldest_age_days": recommendation["oldest_age_days"],
                    "threshold_days": threshold,
                    "as_of": report["as_of"],
                },
                sort_keys=True,
            )
            store.audit(actor, "customer.block", "customer", register[code], detail)
            held.append(recommendation)
        already_blocked = [
            str(row["customer_code"])
            for row in report["customers"]
            if row["blocked"] and row["hold_reasons"]
        ]
        return {
            "as_of": report["as_of"],
            "threshold_days": threshold,
            "held": held,
            "held_count": len(held),
            "already_blocked": already_blocked,
        }
