"""Depot warranty trend: monthly warranty claims per depot over time.

Read-only cohort of claims opened in ``[starts_at, ends_at)``, by
UTC opened month. Distinct from the asset warranty trend (one row
per machine) and the claim summary (one exact snapshot): this
follows each depot's claim exposure month by month, so a site
whose fleet keeps failing under warranty is visible beside a site
whose claims settle cleanly. A claim lands at the depot its asset
is currently homed at; moving an asset moves its whole claim
history with it, stated rather than reconstructed. A claim's
outcome is its current terminal state, so approved money lands in
the month the claim was opened, not the month it was resolved; a
claim resolved after the window still counts as resolved here, and
one still open is exposure, never assumed approved or rejected.

Claimed money splits by outcome exactly as the asset view: open
exposure, resolved claimed and approved sit beside each other, and
the shortfall (resolved claimed less approved, rejections at full
claimed) is never netted silently into the claimed total. Full,
partial and zero approvals are counted apart. A category filter
narrows scope to claims on assets in that category (excluded
claims beside scope as out-of-scope); a depot filter lists only
that depot at fleet rank with fleet totals. Every depot appears,
inactive and asset-less included, zero-filled. Months are
zero-filled, partial months ``complete: False``, never scaled.
The trend is a least-squares fit of monthly claimed cents;
direction compares slope with mean absolute claimed (beyond
5%/month ``growing``/``declining``, else ``stable``), under two
claimed months ``insufficient_data``. Rows rank by claimed cents,
claim count, code; ``limit`` caps the list only.

Unreadable claim markers are counted beside the totals, never
listed as money; the count is fleet-wide, not window-filtered,
because an unreadable marker has no trustworthy opened instant.
A marker naming a vanished asset is invisible, exactly as the
claims register reads it. Money reconciles exactly: scope plus
out-of-scope equals every claim opened in the window.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward import warranty_claims
from kitward.asset_charge_trend import _checked_moment
from kitward.asset_revenue_trend import (
    _percent,
    _require_filter,
)
from kitward.asset_warranty_trend import (
    _SUM_KEYS,
    _add_claim,
    _blank_month,
    _decorate,
    _rates,
    _trend,
)
from kitward.scoped_trend_support import depot_register as _depot_register
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import finish_seen_counts as _finish_seen_counts
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import money_reasons as _money_reasons
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_money_single as _money_single
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store

Instant = datetime | str


_fleet_months = _scoped_fleet_months_fn(
    _blank_month,
    _SUM_KEYS,
    "depot",
    ("claim_count",),
    bound_extra_keys=("document_count", "claimed_asset_count"),
    scope_counts=(),
    entry_sum_keys=(),
    unattributed_keys=None,
)


def _aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    homes: dict[int, tuple[str, str]],
    category: str | None,
) -> dict[str, Any]:
    """Per-depot monthly claims in scope, plus reconciliation parts.

    Claims come from the claims register itself, so readable and
    unreadable markers are judged exactly as everywhere else; only
    the opened instant decides window membership, and the asset's
    current home decides the depot.
    """
    blank = {str(segment["month"]): segment for segment in segments}
    monthly: dict[tuple[str, str], dict[str, Any]] = {}
    documents_seen: dict[tuple[str, str], set[int]] = {}
    assets_seen: dict[tuple[str, str], set[int]] = {}
    outside, window = dict.fromkeys(_SUM_KEYS, 0), dict.fromkeys(_SUM_KEYS, 0)
    claims, unreadable = warranty_claims._claims(store)
    for claim in claims:
        opened_at = str(claim["opened_at"])
        if not start_text <= opened_at < end_text:
            continue
        _add_claim(window, claim)
        asset_id = int(claim["asset_id"])
        depot_code, category_code = homes[asset_id]
        if category is not None and category_code != category:
            _add_claim(outside, claim)
            continue
        month = opened_at[:7]
        cell = monthly.setdefault((depot_code, month), _blank_month(blank[month]))
        _add_claim(cell, claim)
        documents_seen.setdefault((depot_code, month), set()).add(
            int(claim["warranty_document"]["id"])
        )
        assets_seen.setdefault((depot_code, month), set()).add(asset_id)
    _finish_seen_counts(
        monthly, {"document_count": documents_seen, "claimed_asset_count": assets_seen}
    )
    claimed_assets: dict[str, set[int]] = {}
    for (depot_code, _month), seen in assets_seen.items():
        claimed_assets.setdefault(depot_code, set()).update(seen)
    return dict(
        monthly=monthly,
        claimed_assets={code: len(seen) for code, seen in claimed_assets.items()},
        outside=outside,
        window=window,
        unreadable_records=unreadable,
    )


def depot_warranty_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly warranty-claim trend per depot; read-only. Bad
    instants, reversed/empty or >10-year windows and unknown
    filters refused; ``limit`` caps the list only. A depot filter
    keeps fleet rank and fleet totals."""
    win = _report_window(starts_at, ends_at, limit, moment_fn=_checked_moment)
    _start, _end, _checked_limit, _wanted, start_text, end_text, segments = win
    depot = _require_filter(store, depot_code, field="depot")
    category = _require_filter(store, category_code, field="category")
    depots = _depot_register(store, "asset_count")
    homes = {
        int(row["id"]): (str(row["depot_code"]), str(row["category_code"]))
        for row in store.fetch_all(
            """
            SELECT a.id, d.code AS depot_code, c.code AS category_code
            FROM assets a JOIN depots d ON d.id = a.depot_id
            JOIN categories c ON c.id = a.category_id
            """
        )
    }
    data = _aggregates(store, start_text, end_text, segments, homes, category)
    entries: list[dict[str, Any]] = []
    for row, code, months in _entity_month_rows(
        depots, data, segments, _blank_month, ("claimed_asset_count",), id_key="code"
    ):
        entries.append(
            dict(
                depot_code=code,
                name=str(row["name"]),
                active=bool(row["active"]),
                registered_asset_count=int(row["asset_count"]),
                claimed_asset_count=int(data["claimed_assets"].get(code, 0)),
                months=months,
                **_month_sums(months, ("document_count", *_SUM_KEYS)),
            )
        )

    fleet_months = _fleet_months(entries, data, segments)
    scope_claimed = [int(fleet["claimed_cents"]) for fleet in fleet_months]
    grand_claimed = sum(scope_claimed)
    for entry in entries:
        _decorate(entry["months"], scope_claimed)
        entry.update(_trend(entry["months"]), **_rates(entry))
        entry["share_of_scope_claimed_percent"] = _percent(
            int(entry["claimed_cents"]), grand_claimed
        )
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        lambda e: (-int(e["claimed_cents"]), -int(e["claim_count"]), e["depot_code"]),
    )
    direction_counts = _money_direction_counts(entries)
    outside, window = data["outside"], data["window"]
    totals = dict(
        **_totals_head("depot", entries, segments, "claim_count"),
        **_totals_sums(fleet_months, _SUM_KEYS, outside=outside, window=window),
        unreadable_records=data["unreadable_records"],
        direction_counts=direction_counts,
    )
    totals.update(_rates(totals))
    return _trend_report(
        ranked,
        "depot",
        win,
        fleet_months,
        totals,
        head=dict(depot_code=depot, category_code=category),
        wanted=depot,
    )


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags, in a fixed order, from exact figures."""
    resolved_claimed = int(entry["resolved_claimed_cents"])
    return _money_reasons(
        entry,
        ("claims_growing", "claims_declining", "claim_count", "no_claims"),
        (bool(entry["open_count"]), "open_claims_present"),
        (bool(entry["rejected_count"]), "rejected_claims_present"),
        (bool(entry["partial_approval_count"]), "partial_approvals_present"),
        (bool(entry["zero_approval_count"]), "zero_approvals_present"),
        (
            resolved_claimed > 0 and int(entry["approved_cents"]) * 2 < resolved_claimed,
            "low_recovery",
        ),
        (not entry["active"] and bool(entry["claim_count"]), "inactive_depot"),
        (not entry["registered_asset_count"], "empty_depot"),
    )


def depot_warranty_trend(
    store: Store, depot_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One depot's entry at fleet rank, with fleet months and totals."""
    return _money_single(depot_warranty_trend_report, store, starts_at, ends_at, depot_code)


depot_warranty_trend_rows = _scoped_money_rows_fn(
    "depot", "claimed_cents", "depot_warranty_trend_report"
)
