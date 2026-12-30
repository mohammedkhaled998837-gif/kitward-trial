"""Asset warranty trend: monthly warranty claims per asset over time.

Read-only cohort of claims opened in ``[starts_at, ends_at)``, by
UTC opened month. Distinct from the claim summary (one exact
snapshot): this follows each asset's claim exposure month by
month. A claim's outcome is its current terminal state, so
approved money lands in the month the claim was opened, not the
month it was resolved; a claim resolved after the window still
counts as resolved here, and one still open is exposure, never
assumed approved or rejected. Resolution lag is reported beside
the money so a slow adjuster is visible without moving cohorts.

Claimed money splits by outcome: open exposure, resolved claimed
and approved sit beside each other, and the shortfall (resolved
claimed less approved, rejections included at their full claimed
amount) is never netted silently into the claimed total. Full,
partial and zero approvals are counted apart, because an approval
that pays nothing is a different signal from a rejection. Depot
and category are current register values and may filter scope;
every asset in scope appears, retired/lost included, zero-filled.
Months are zero-filled, partial months ``complete: False``, never
scaled. The trend is a least-squares fit of monthly claimed
cents; direction compares slope with mean absolute claimed
(beyond 5%/month ``growing``/``declining``, else ``stable``),
under two claimed months ``insufficient_data``. Rows rank by
claimed cents, claim count, code; ``limit`` caps the list only.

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

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_warranty_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.asset_warranty_trend_cohort import add_claim as _add_claim
from kitward.asset_warranty_trend_cohort import aggregates as _aggregates
from kitward.asset_warranty_trend_cohort import blank_month as _blank_month
from kitward.store import Store
from kitward.trend_support import asset_scaffold_fn as _scaffold_fn
from kitward.trend_support import asset_trend_rows_fn as _rows_fn
from kitward.trend_support import asset_trend_single_fn as _single_fn
from kitward.trend_support import decorate_series_fn as _decorate_fn
from kitward.trend_support import finish_money_asset_report as _finish_money
from kitward.trend_support import finish_money_entries as _finish_entries
from kitward.trend_support import money_reasons_fn as _reasons_fn
from kitward.trend_support import per_count as _per_count
from kitward.trend_support import per_day as _per_day
from kitward.trend_support import percent as _percent
from kitward.trend_support import series_trend_fn as _series_trend_fn

Instant = datetime | str

__all__ = [
    "_DIRECTIONS",
    "_SUM_KEYS",
    "Instant",
    "_add_claim",
    "_blank_month",
    "_decorate",
    "_rates",
    "_trend",
    "asset_warranty_trend",
    "asset_warranty_trend_report",
    "asset_warranty_trend_rows",
]

_DIRECTIONS = ("growing", "stable", "declining", "insufficient_data")


_trend = _series_trend_fn(value_key="claimed_cents", count_key="claim_count", label="claimed")


def _rates(cell: Mapping[str, Any]) -> dict[str, Any]:
    """Outcome rates from exact figures; unjudgeable stays ``None``."""
    claims = int(cell["claim_count"])
    resolved = int(cell["resolved_count"])
    return dict(
        average_claimed_cents=_per_count(int(cell["claimed_cents"]), claims),
        approval_rate_percent=_percent(int(cell["approved_count"]), resolved),
        rejection_rate_percent=_percent(int(cell["rejected_count"]), resolved),
        recovery_percent=_percent(int(cell["approved_cents"]), int(cell["resolved_claimed_cents"])),
        open_share_percent=_percent(int(cell["open_claimed_cents"]), int(cell["claimed_cents"])),
        average_resolution_days=_per_day(int(cell["resolution_seconds"]), resolved, "0.01"),
    )


_decorate = _decorate_fn(
    "claimed_cents", "claimed", lambda month, claimed: _rates(month), extra_after_trailing=True
)

_scaffold = _scaffold_fn(
    "daily_rate_cents", _aggregates, _blank_month, _SUM_KEYS, "claim_count",
    lambda _data, _asset, _asset_id, months: (
        dict(document_count=sum(int(m["document_count"]) for m in months)), {}),
    moment_fn=_checked_moment, extra_sum_keys=("document_count",),
    rental_counts_key=None, unattributed_key=None)  # fmt: skip


def asset_warranty_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly warranty-claim trend per asset; read-only. Bad
    instants, reversed/empty or >10-year windows and unknown
    filters refused; ``limit`` caps the list only."""
    scope, data, entries, fleet_months = _scaffold(
        store, starts_at, ends_at, depot_code, category_code, limit
    )

    def finish(entry: dict[str, Any], grand_claimed: int) -> None:
        entry.update(_rates(entry))
        entry["share_of_scope_claimed_percent"] = _percent(
            int(entry["claimed_cents"]), grand_claimed
        )

    _finish_entries(entries, fleet_months, "claimed_cents", _decorate, _trend, _reasons, finish)
    return _finish_money(
        scope,
        entries,
        fleet_months,
        _SUM_KEYS,
        rank_keys=("claimed_cents", "claim_count"),
        active_key="claim_count",
        directions=_DIRECTIONS,
        totals_hook=lambda totals: totals.update(_rates(totals)),
        after=dict(unreadable_records=data["unreadable_records"]),
        outside=data["outside"],
        window=data["window"],
        unattributed=False,
    )


_reasons = _reasons_fn(
    ("claim_count", "claims_growing", "claims_declining", "no_claims"),
    lambda e: (
        (bool(e["open_count"]), "open_claims_present"),
        (bool(e["rejected_count"]), "rejected_claims_present"),
        (bool(e["partial_approval_count"]), "partial_approvals_present"),
        (bool(e["zero_approval_count"]), "zero_approvals_present"),
        (
            int(e["resolved_claimed_cents"]) > 0
            and int(e["approved_cents"]) * 2 < int(e["resolved_claimed_cents"]),
            "low_recovery",
        ),
    ),
    "claims_after_retirement",
)


asset_warranty_trend = _single_fn(asset_warranty_trend_report)


asset_warranty_trend_rows = _rows_fn("claimed_cents", "asset_warranty_trend_report")
