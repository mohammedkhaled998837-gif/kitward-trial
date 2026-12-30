"""Category warranty trend: monthly warranty claims per category.

Read-only cohort of claims opened in ``[starts_at, ends_at)``, by
UTC opened month. Distinct from the asset warranty trend (one row
per machine), the depot view (one row per site) and the claim
summary (one exact snapshot): this follows each category's claim
exposure month by month, so a class of machine that keeps
failing under warranty is visible beside a class whose claims
settle cleanly. A claim lands in the category its asset is
currently registered under; recategorising an asset moves its
whole claim history with it, stated rather than reconstructed. A
claim's outcome is its current terminal state, so approved money
lands in the month the claim was opened, not the month it was
resolved; a claim resolved after the window still counts as
resolved here, and one still open is exposure, never assumed
approved or rejected.

Claimed money splits by outcome exactly as the asset view: open
exposure, resolved claimed and approved sit beside each other,
and the shortfall (resolved claimed less approved, rejections at
full claimed) is never netted silently into the claimed total.
Full, partial and zero approvals are counted apart. A depot
filter narrows scope to claims on assets homed there (excluded
claims beside scope as out-of-scope); a category filter lists
only that category at fleet rank with fleet totals. Every
category appears, empty included, zero-filled. Months are
zero-filled, partial months ``complete: False``, never scaled.
The trend is a least-squares fit of monthly claimed cents;
direction compares slope with mean absolute claimed (beyond
5%/month ``growing``/``declining``, else ``stable``), under two
claimed months ``insufficient_data``. Rows rank by claimed
cents, claim count, code; ``limit`` caps the list only.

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
    _checked_limit,
    _month_segments,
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
from kitward.errors import NotFoundError
from kitward.scoped_trend_support import category_entry_head as _category_entry_head
from kitward.scoped_trend_support import finish_seen_counts as _finish_seen_counts
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import money_reasons as _money_reasons
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_report as _scoped_report
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import require_window_cap
from kitward.validation import require_code

Instant = datetime | str

_fleet_months = _scoped_fleet_months_fn(
    _blank_month,
    _SUM_KEYS,
    "category",
    ("claim_count",),
    scope_counts=(),
    entry_sum_keys=("document_count", "claimed_asset_count"),
    unattributed_keys=None,
)


def _aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    homes: dict[int, tuple[str, str]],
    depot: str | None,
) -> dict[str, Any]:
    """Per-category monthly claims in scope, plus reconciliation.

    Claims come from the claims register itself, so readable and
    unreadable markers are judged exactly as everywhere else;
    only the opened instant decides window membership, and the
    asset's current category decides the row.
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
        if depot is not None and depot_code != depot:
            _add_claim(outside, claim)
            continue
        month = opened_at[:7]
        cell = monthly.setdefault((category_code, month), _blank_month(blank[month]))
        _add_claim(cell, claim)
        documents_seen.setdefault((category_code, month), set()).add(
            int(claim["warranty_document"]["id"])
        )
        assets_seen.setdefault((category_code, month), set()).add(asset_id)
    _finish_seen_counts(
        monthly, {"document_count": documents_seen, "claimed_asset_count": assets_seen}
    )
    claimed_assets: dict[str, set[int]] = {}
    for (category_code, _month), seen in assets_seen.items():
        claimed_assets.setdefault(category_code, set()).update(seen)
    return dict(
        monthly=monthly,
        claimed_assets={code: len(seen) for code, seen in claimed_assets.items()},
        outside=outside,
        window=window,
        unreadable_records=unreadable,
    )


def category_warranty_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly warranty-claim trend per category; read-only. Bad
    instants, reversed/empty or >10-year windows and unknown
    filters refused; ``limit`` caps the list only. A category
    filter keeps fleet rank and fleet totals."""
    start, end = _ordered_window(starts_at, ends_at, _checked_moment)
    require_window_cap(start, end)
    checked_limit = _checked_limit(limit)
    category = _require_filter(store, category_code, field="category")
    depot = _require_filter(store, depot_code, field="depot")
    start_text, end_text = format_instant(start), format_instant(end)
    segments = _month_segments(start, end)
    categories = store.fetch_all(
        """
        SELECT c.code, c.name, COUNT(a.id) AS asset_count,
               COUNT(DISTINCT a.depot_id) AS depot_count
        FROM categories c LEFT JOIN assets a ON a.category_id = c.id
        GROUP BY c.id ORDER BY c.code
        """
    )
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
    data = _aggregates(store, start_text, end_text, segments, homes, depot)
    monthly: dict[tuple[str, str], dict[str, Any]] = data["monthly"]
    entries: list[dict[str, Any]] = []
    for row in categories:
        code = str(row["code"])
        months = []
        for segment in segments:
            cell = dict(monthly.get((code, str(segment["month"]))) or _blank_month(segment))
            cell.setdefault("claimed_asset_count", 0)
            months.append(cell)
        entries.append(
            dict(
                **_category_entry_head(row),
                claimed_asset_count=int(data["claimed_assets"].get(code, 0)),
                months=months,
                document_count=sum(int(m["document_count"]) for m in months),
                **_month_sums(months, _SUM_KEYS),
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
        key=lambda e: (-int(e["claimed_cents"]), -int(e["claim_count"]), e["category_code"]),
    )
    direction_counts = _money_direction_counts(entries)
    outside, window = data["outside"], data["window"]
    totals = dict(
        **_totals_head("category", entries, segments, "claim_count"),
        **_totals_sums(fleet_months, _SUM_KEYS, outside=outside, window=window),
        unreadable_records=data["unreadable_records"],
        direction_counts=direction_counts,
    )
    totals.update(_rates(totals))
    return _scoped_report(
        ranked,
        code_key="category_code",
        wanted=category,
        limit=checked_limit,
        window=(start_text, end_text),
        months=(segments, fleet_months),
        totals=totals,
        head=dict(category_code=category, depot_code=depot),
        entries_key="categories",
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
        (not entry["registered_asset_count"], "empty_category"),
    )


def category_warranty_trend(
    store: Store, category_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One category's entry at fleet rank, with fleet months/totals."""
    wanted = require_code(category_code, field="category_code")
    report = category_warranty_trend_report(store, starts_at, ends_at)
    for entry in report["categories"]:
        if entry["category_code"] == wanted:
            return dict(
                starts_at=report["starts_at"],
                ends_at=report["ends_at"],
                category=entry,
                fleet_months=report["fleet_months"],
                totals=report["totals"],
            )
    raise NotFoundError(f"category {wanted!r} does not exist", code="category_not_found")


category_warranty_trend_rows = _scoped_rows_fn(
    "category",
    "report did not come from category_warranty_trend_report",
    entries_key="categories",
    required_entry_keys=("category_code",),
    required_period_keys=("month", "claimed_cents"),
)
