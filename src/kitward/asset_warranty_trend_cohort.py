"""Asset warranty trend cohort: claim loading into month cells.

Claims come from the claims register itself, so readable and
unreadable markers are judged exactly as everywhere else; only
the opened instant decides window membership. Claimed money
splits by outcome in each cell: open exposure, resolved claimed
and approved sit beside each other, and the shortfall is never
netted silently into the claimed total.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward import warranty_claims
from kitward.store import Store
from kitward.timeparse import parse_instant
from kitward.trend_support import blank_month_fn as _blank_month_fn
from kitward.trend_support import segments_by_month as _segments_by_month

SUM_KEYS = (
    "claim_count",
    "claimed_cents",
    "open_count",
    "open_claimed_cents",
    "approved_count",
    "rejected_count",
    "resolved_count",
    "resolved_claimed_cents",
    "approved_cents",
    "shortfall_cents",
    "full_approval_count",
    "partial_approval_count",
    "zero_approval_count",
    "resolution_seconds",
)


blank_month = _blank_month_fn(SUM_KEYS, ("document_count",))


def add_claim(cell: dict[str, Any], claim: Mapping[str, Any]) -> None:
    """One opened claim into a month cell, outcome beside exposure."""
    claimed = int(claim["claimed_cents"])
    cell["claim_count"] += 1
    cell["claimed_cents"] += claimed
    status = str(claim["status"])
    if status == "open":
        cell["open_count"] += 1
        cell["open_claimed_cents"] += claimed
        return
    approved = int(claim["approved_cents"] or 0)
    cell[f"{status}_count"] += 1
    cell["resolved_count"] += 1
    cell["resolved_claimed_cents"] += claimed
    cell["approved_cents"] += approved
    cell["shortfall_cents"] += claimed - approved
    if status == "approved":
        if approved == claimed:
            cell["full_approval_count"] += 1
        elif approved:
            cell["partial_approval_count"] += 1
        else:
            cell["zero_approval_count"] += 1
    opened = parse_instant(str(claim["opened_at"]), field="opened_at")
    resolved = parse_instant(str(claim["resolved_at"]), field="resolved_at")
    cell["resolution_seconds"] += int((resolved - opened).total_seconds())


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    scope_ids: set[int],
) -> dict[str, Any]:
    """Per-asset monthly claims in scope, plus reconciliation parts.

    Claims come from the claims register itself, so readable and
    unreadable markers are judged exactly as everywhere else; only
    the opened instant decides window membership.
    """
    blank = _segments_by_month(segments)
    monthly: dict[tuple[int, str], dict[str, Any]] = {}
    documents_seen: dict[tuple[int, str], set[int]] = {}
    scope_claims_by_month: dict[str, int] = dict.fromkeys(blank, 0)
    outside, window = dict.fromkeys(SUM_KEYS, 0), dict.fromkeys(SUM_KEYS, 0)
    claims, unreadable = warranty_claims._claims(store)
    for claim in claims:
        opened_at = str(claim["opened_at"])
        if not start_text <= opened_at < end_text:
            continue
        add_claim(window, claim)
        asset_id = int(claim["asset_id"])
        if asset_id not in scope_ids:
            add_claim(outside, claim)
            continue
        month = opened_at[:7]
        cell = monthly.setdefault((asset_id, month), blank_month(blank[month]))
        add_claim(cell, claim)
        documents_seen.setdefault((asset_id, month), set()).add(
            int(claim["warranty_document"]["id"])
        )
        scope_claims_by_month[month] += 1
    for key, seen in documents_seen.items():
        monthly[key]["document_count"] = len(seen)
    return dict(
        monthly=monthly,
        scope_claims_by_month=scope_claims_by_month,
        outside=outside,
        window=window,
        unreadable_records=unreadable,
    )
