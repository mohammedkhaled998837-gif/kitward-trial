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

from kitward.asset_revenue_trend import (
    _percent,
)
from kitward.asset_warranty_trend import (
    _SUM_KEYS,
    _blank_month,
    _decorate,
    _rates,
    _trend,
)
from kitward.asset_warranty_trend_cohort import scoped_aggregates as _scoped_aggregates
from kitward.depot_trend_report import decorate_money_entries as _decorate_money_entries
from kitward.depot_trend_report import depot_trend_report_fn
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import money_reasons as _money_reasons
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.store import Store
from kitward.trend_support import CohortWindow as _CohortWindow

Instant = datetime | str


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


def _aggregates(
    store: Store,
    cohort: _CohortWindow,
    homes: dict[int, tuple[str, str]],
    category: str | None,
) -> dict[str, Any]:
    """Per-depot monthly claims in scope, plus reconciliation parts."""
    return _scoped_aggregates(store, cohort, homes, category, key_index=0)


def _load(store: Any, win: tuple[Any, ...], category: str | None) -> tuple[dict[str, Any], Any]:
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
    return _aggregates(store, _CohortWindow(win[4], win[5], win[6]), homes, category), None


def _entry(
    row: Any, code: Any, months: list[dict[str, Any]], data: dict[str, Any], _extra: Any
) -> dict[str, Any]:
    return dict(
        depot_code=code,
        name=str(row["name"]),
        active=bool(row["active"]),
        registered_asset_count=int(row["asset_count"]),
        claimed_asset_count=int(data["claimed_assets"].get(code, 0)),
        months=months,
        **_month_sums(months, ("document_count", *_SUM_KEYS)),
    )


def _finish(
    entries: list[dict[str, Any]],
    fleet_months: list[dict[str, Any]],
    data: dict[str, Any],
    segments: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    def entry_fields(entry: dict[str, Any], grand_claimed: int) -> None:
        entry.update(**_rates(entry))
        entry["share_of_scope_claimed_percent"] = _percent(
            int(entry["claimed_cents"]), grand_claimed
        )

    _decorate_money_entries(
        entries,
        fleet_months,
        scope_key="claimed_cents",
        decorate=_decorate,
        trend=_trend,
        entry_fields=entry_fields,
        reasons=_reasons,
    )
    ranked = _rank_entries(
        entries,
        lambda e: (-int(e["claimed_cents"]), -int(e["claim_count"]), e["depot_code"]),
    )
    totals = dict(
        **_totals_head("depot", entries, segments, "claim_count"),
        **_totals_sums(fleet_months, _SUM_KEYS, outside=data["outside"], window=data["window"]),
        unreadable_records=data["unreadable_records"],
        direction_counts=_money_direction_counts(entries),
    )
    totals.update(_rates(totals))
    return ranked, totals


depot_warranty_trend_report, depot_warranty_trend, depot_warranty_trend_rows = (
    depot_trend_report_fn(
        name="depot_warranty_trend_report",
        doc="Monthly warranty-claim trend per depot; read-only. Bad "
        "instants, reversed/empty or >10-year windows and unknown "
        "filters refused; ``limit`` caps the list only. A depot filter "
        "keeps fleet rank and fleet totals.",
        blank_month=_blank_month,
        sum_keys=_SUM_KEYS,
        count_keys=("claim_count",),
        fleet_kwargs=dict(
            bound_extra_keys=("document_count", "claimed_asset_count"),
            scope_counts=(),
            entry_sum_keys=(),
            unattributed_keys=None,
        ),
        load=_load,
        entry=_entry,
        finish=_finish,
        rows_key="claimed_cents",
        defaults=("claimed_asset_count",),
        id_key="code",
        depot_filter=True,
        money_single=True,
    )
)
