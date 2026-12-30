"""Discount effectiveness scoring: bands, summaries, comparison.

The exact-arithmetic layer under
:mod:`kitward.discount_effectiveness`: depth bands, cohort
summaries, exact comparison rates, band assessment and
discount-code usage beside the quote figures.
"""

from __future__ import annotations

import re
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.discount_codes import DISCOUNT_ACTION
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

BANDS = ("premium", "none", "shallow", "standard", "deep", "extreme", "no_list")
OUTCOMES = ("returned", "out", "confirmed_pending", "draft_pending", "cancelled", "expired")
DETAIL = re.compile(
    r"^code (\S+) customer (\S+) quoted_cents (\d+) discount_cents (\d+) total_cents (\d+)$"
)


def per_day(total: int, line_days: int) -> float | None:
    return None if line_days == 0 else rounded(Fraction(total, line_days))


def summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    count = len(entries)
    list_cents = sum(int(e["list_cents"]) for e in entries)
    quoted = sum(int(e["quoted_cents"]) for e in entries)
    discount = sum(int(e["discount_cents"]) for e in entries)
    gross_discount = sum(max(0, int(e["discount_cents"])) for e in entries)
    # Uplift is premium only: no-list quoted cents are not an uplift.
    gross_uplift = sum(max(0, -int(e["discount_cents"])) for e in entries if e["band"] == "premium")
    line_days = sum(int(e["line_days"]) for e in entries)
    realized = sum(int(e["realized_cents"]) for e in entries)
    billed = sum(int(e["billed_cents"]) for e in entries)
    cash = sum(int(e["cash_cents"]) for e in entries)
    depths = sorted(
        Fraction(int(e["discount_cents"]) * 100, int(e["list_cents"]))
        for e in entries
        if int(e["list_cents"]) > 0
    )
    median: float | None = None
    if depths:
        mid = len(depths) // 2
        median = rounded(depths[mid] if len(depths) % 2 else (depths[mid - 1] + depths[mid]) / 2)
    outcomes = {name: sum(1 for e in entries if e["outcome"] == name) for name in OUTCOMES}
    converted = sum(1 for e in entries if e["ever_confirmed"])
    s: dict[str, Any] = dict(reservations=count, line_days=line_days, outcomes=outcomes)
    s.update(customers=len({str(e["customer_code"]) for e in entries}), list_cents=list_cents)
    s.update(lines=sum(int(e["lines"]) for e in entries), quoted_cents=quoted)
    s.update(discount_cents=discount, gross_discount_cents=gross_discount)
    s.update(gross_uplift_cents=gross_uplift, median_discount_percent=median)
    s.update(discount_percent=percent(discount, list_cents), ever_confirmed=converted)
    s.update(conversion_percent=percent(converted, count))
    s.update(completion_percent=percent(outcomes["returned"], count))
    s.update(cancellation_percent=percent(outcomes["cancelled"] + outcomes["expired"], count))
    s.update(provisional=sum(1 for e in entries if e["provisional"]), realized_cents=realized)
    s.update(realized_percent_of_list=percent(realized, list_cents))
    s.update(realized_per_line_day_cents=per_day(realized, line_days))
    s.update(discount_per_line_day_cents=per_day(discount, line_days))
    s.update(return_on_discount_percent=percent(realized, gross_discount))
    s.update(other_charges_cents=sum(int(e["other_charges_cents"]) for e in entries))
    s.update(billed_cents=billed, cash_cents=cash, collection_percent=percent(cash, billed))
    s.update(writeoff_cents=sum(int(e["writeoff_cents"]) for e in entries))
    s.update(outstanding_cents=sum(int(e["outstanding_cents"]) for e in entries))
    return s


def exact_rate(entries: list[dict[str, Any]], kind: str) -> Fraction | None:
    """Exact conversion/completion/collection/yield, for comparisons."""
    if kind in ("conversion", "completion"):
        if not entries:
            return None
        hits = sum(
            1
            for e in entries
            if (e["ever_confirmed"] if kind == "conversion" else e["outcome"] == "returned")
        )
        return Fraction(hits * 100, len(entries))
    if kind == "collection":
        billed = sum(int(e["billed_cents"]) for e in entries)
        cash = sum(int(e["cash_cents"]) for e in entries)
        return None if billed <= 0 else Fraction(cash * 100, billed)
    line_days = sum(int(e["line_days"]) for e in entries)
    realized = sum(int(e["realized_cents"]) for e in entries)
    return None if line_days == 0 else Fraction(realized, line_days)


def difference(left: list[dict[str, Any]], right: list[dict[str, Any]], kind: str) -> float | None:
    a, b = exact_rate(left, kind), exact_rate(right, kind)
    return None if a is None or b is None else rounded(a - b)


def assessment(entries: list[dict[str, Any]], baseline: list[dict[str, Any]]) -> str:
    if len(entries) < 3 or not baseline:
        return "insufficient_data"
    rates = [(exact_rate(entries, k), exact_rate(baseline, k)) for k in ("conversion", "yield")]
    if any(a is None or b is None for a, b in rates):
        return "insufficient_data"
    converts = rates[0][0] >= rates[0][1]  # type: ignore[operator]
    yields = rates[1][0] >= rates[1][1]  # type: ignore[operator]
    if converts and yields:
        return "effective"
    return "ineffective" if not converts and not yields else "mixed"


def code_usage(store: Store, start: datetime, end: datetime) -> dict[str, Any]:
    rows = store.fetch_all(
        "SELECT detail FROM audit_log WHERE action = ? "
        "AND created_at >= ? AND created_at < ? ORDER BY id",
        (DISCOUNT_ACTION, format_instant(start), format_instant(end)),
    )
    by_code: dict[str, dict[str, Any]] = {}
    all_customers: set[str] = set()
    unreadable = 0
    for row in rows:
        match = DETAIL.match(str(row["detail"]))
        if match is None:
            unreadable += 1
            continue
        code, customer = match.group(1), match.group(2)
        quoted, discount, total = (int(match.group(i)) for i in (3, 4, 5))
        all_customers.add(customer)
        bucket = by_code.setdefault(
            code,
            dict(
                code=code, uses=0, customers=set(), quoted_cents=0, discount_cents=0, total_cents=0
            ),
        )
        bucket["uses"] += 1
        bucket["customers"].add(customer)
        bucket["quoted_cents"] += quoted
        bucket["discount_cents"] += discount
        bucket["total_cents"] += total
    codes = []
    for bucket in by_code.values():
        customers = bucket.pop("customers")
        row = dict(**bucket, customers=len(customers))
        row.update(discount_percent=percent(bucket["discount_cents"], bucket["quoted_cents"]))
        row.update(
            average_discount_cents=rounded(Fraction(bucket["discount_cents"], bucket["uses"]))
        )
        codes.append(row)
    codes.sort(key=lambda row: (-int(row["discount_cents"]), str(row["code"])))
    quoted = sum(int(row["quoted_cents"]) for row in codes)
    discount = sum(int(row["discount_cents"]) for row in codes)
    usage: dict[str, Any] = dict(codes=len(codes), customers=len(all_customers), by_code=codes)
    usage.update(uses=sum(int(row["uses"]) for row in codes), quoted_cents=quoted)
    usage.update(discount_cents=discount, discount_percent=percent(discount, quoted))
    usage.update(total_cents=sum(int(row["total_cents"]) for row in codes))
    usage.update(unreadable_uses=unreadable)
    return usage
