"""Asset insurance trend cohort loading.

Per-asset monthly cover and premium aggregates for the report in
``asset_insurance_trend``: policies are read through the insurance
register itself, so readable and unreadable markers are judged
exactly as everywhere else, and scope plus out-of-scope reconciles
to every policy touching the window.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward import insurance
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import blank_month_fn as _blank_month_fn

SUM_KEYS = (
    "policy_count",
    "premium_cents",
    "excess_cents",
    "zero_premium_count",
    "expiring_count",
    "covered_seconds",
)


blank_month = _blank_month_fn(SUM_KEYS, ("insurer_count",))


def aggregates(
    store: Store,
    start: datetime,
    end: datetime,
    segments: list[dict[str, Any]],
    scope_codes: set[str],
) -> dict[str, Any]:
    """Per-asset monthly cover/premium in scope, plus reconciliation.

    Policies come from the insurance register itself, so readable
    and unreadable markers are judged exactly as everywhere else.
    """
    bounds = {
        str(s["month"]): (
            parse_instant(str(s["starts_at"]), field="starts_at"),
            parse_instant(str(s["ends_at"]), field="ends_at"),
        )
        for s in segments
    }
    by_month = {str(s["month"]): s for s in segments}
    monthly: dict[tuple[str, str], dict[str, Any]] = {}
    insurers_seen: dict[tuple[str, str], set[str]] = {}
    outside, window = dict.fromkeys(SUM_KEYS, 0), dict.fromkeys(SUM_KEYS, 0)
    covered_at_end: set[str] = set()
    policies, unreadable = insurance._policies(store)
    for policy in policies:
        p_start: datetime = policy["_starts"]
        p_end: datetime = policy["_ends"]
        if p_end <= start or p_start >= end:
            continue
        code = str(policy["asset_code"])
        in_scope = code in scope_codes
        if p_start < end <= p_end:
            # Cover reaches the window end; at that instant itself a
            # policy ending there no longer covers (half-open).
            covered_at_end.add(code)
        contributions: list[tuple[str, str, int]] = []
        if start <= p_start < end:
            contributions.append((format_instant(p_start)[:7], "policy_count", 1))
            contributions.append(
                (format_instant(p_start)[:7], "premium_cents", int(policy["premium_cents"]))
            )
            contributions.append(
                (format_instant(p_start)[:7], "excess_cents", int(policy["excess_cents"]))
            )
            if not int(policy["premium_cents"]):
                contributions.append((format_instant(p_start)[:7], "zero_premium_count", 1))
            if in_scope:
                insurer_key = (code, format_instant(p_start)[:7])
                insurers_seen.setdefault(insurer_key, set()).add(str(policy["insurer"]))
        if start < p_end <= end:
            # An end exactly at a month boundary belongs to the month
            # it closes, not the one it opens.
            end_month = format_instant(p_end - timedelta(seconds=1))[:7]
            if end_month in by_month:
                contributions.append((end_month, "expiring_count", 1))
        for month, (seg_start, seg_end) in bounds.items():
            overlap = int((min(p_end, seg_end) - max(p_start, seg_start)).total_seconds())
            if overlap > 0:
                contributions.append((month, "covered_seconds", overlap))
        for month, field, value in contributions:
            window[field] += value
            if not in_scope:
                outside[field] += value
                continue
            cell = monthly.setdefault((code, month), blank_month(by_month[month]))
            cell[field] += value
    for insurer_key, seen in insurers_seen.items():
        monthly.setdefault(insurer_key, blank_month(by_month[insurer_key[1]]))["insurer_count"] = (
            len(seen)
        )
    return dict(
        monthly=monthly,
        outside=outside,
        window=window,
        unreadable_records=len(unreadable),
        covered_at_end=covered_at_end,
    )
