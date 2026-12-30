"""Kit warranty trend: monthly warranty claims per kit over time.

Read-only cohort of claims opened in ``[starts_at, ends_at)``, by
UTC opened month. Distinct from the asset warranty trend (one row
per machine) and the claim summary (one exact snapshot): this
follows each kit's claim exposure month by month, so a bundle
whose components keep failing under warranty is visible beside a
bundle whose claims settle cleanly. A claim lands in full in
every kit containing its asset under the current register, so a
shared component counts in each of its kits and kit figures are
kit-attributed, never a partition of the window. A claim's
outcome is its current terminal state, so approved money lands in
the month the claim was opened, not the month it was resolved; a
claim resolved after the window still counts as resolved here,
and one still open is exposure, never assumed approved or
rejected.

Claimed money splits by outcome exactly as the asset view: open
exposure, resolved claimed and approved sit beside each other,
and the shortfall (resolved claimed less approved, rejections at
full claimed) is never netted silently into the claimed total.
Full, partial and zero approvals are counted apart. Beside the
attributed figures, ``distinct_*`` counts each claim on a kitted
asset once and ``unkitted_*`` the claims on assets in no kit;
those two reconcile exactly to every claim opened in the window.
Every kit appears, empty included, zero-filled; a kit filter
lists only that kit at fleet rank with fleet totals. Months are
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
claims register reads it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_revenue_trend import _percent
from kitward.asset_warranty_trend import (
    _SUM_KEYS,
    _blank_month,
    _decorate,
    _rates,
    _trend,
)
from kitward.kit_trend_report import MonthRows, TrendData
from kitward.kit_trend_report import decorate_entries as _decorate_entries
from kitward.kit_trend_report import kit_trend_report_fn as _kit_trend_report_fn
from kitward.kit_warranty_trend_cohort import PREFIXES as _PREFIXES
from kitward.kit_warranty_trend_cohort import aggregates as _aggregates
from kitward.scoped_trend_support import entry_months as _entry_months
from kitward.scoped_trend_support import kit_entry_fn as _kit_entry_fn
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_money_reasons_fn as _reasons_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.trend_support import CohortWindow as _CohortWindow

Instant = datetime | str


_entry = _kit_entry_fn(
    pre_ints=(("claimed_asset_count", "claimed_assets"),), sum_keys=("document_count", *_SUM_KEYS)
)


def _finish(
    entries: MonthRows, fleet_months: MonthRows, data: TrendData, segments: MonthRows, _extra: Any
) -> tuple[MonthRows, TrendData]:
    attributed_claimed = [int(fleet["claimed_cents"]) for fleet in fleet_months]
    grand_claimed = sum(attributed_claimed)

    def _fill(entry: TrendData) -> None:
        entry["share_of_attributed_claimed_percent"] = _percent(
            int(entry["claimed_cents"]), grand_claimed
        )

    _decorate_entries(
        entries,
        fleet_months,
        _decorate,
        _trend,
        attributed_claimed,
        "claimed",
        _reasons,
        _fill,
        rates=_rates,
    )
    ranked = _rank_entries(
        entries,
        lambda e: (-int(e["claimed_cents"]), -int(e["claim_count"]), e["kit_code"]),
    )
    direction_counts = _money_direction_counts(entries)
    window = data["window"]
    totals = dict(
        **_totals_head("kit", entries, segments, "claim_count", empty=True),
        **_totals_sums(
            fleet_months,
            _SUM_KEYS,
            prefixes=_PREFIXES,
            prefix_keys=(*_SUM_KEYS, "document_count", "claimed_asset_count"),
            window=window,
        ),
        unreadable_records=data["unreadable_records"],
        direction_counts=direction_counts,
    )
    totals.update(_rates(totals))
    return ranked, totals


_reasons = _reasons_fn(
    ("claims_growing", "claims_declining", "claim_count", "no_claims"),
    lambda e: (bool(e["open_count"]), "open_claims_present"),
    lambda e: (bool(e["rejected_count"]), "rejected_claims_present"),
    lambda e: (bool(e["partial_approval_count"]), "partial_approvals_present"),
    lambda e: (bool(e["zero_approval_count"]), "zero_approvals_present"),
    lambda e: (
        int(e["resolved_claimed_cents"]) > 0
        and int(e["approved_cents"]) * 2 < int(e["resolved_claimed_cents"]),
        "low_recovery",
    ),
    lambda e: (bool(e["empty"]), "empty"),
    lambda e: (bool(e["unrentable_components"]), "unrentable_component"),
)


def _months(
    kits: Any,
    data: dict[str, Any],
    segments: Any,
    blank_month: Any,
    _defaults: Any,
) -> list[tuple[Any, int, list[dict[str, Any]]]]:
    monthly = data["monthly"]
    return [
        (
            kit,
            int(kit["id"]),
            _entry_months(monthly, int(kit["id"]), segments, blank_month, ("claimed_asset_count",)),
        )
        for kit in kits
    ]


_DOC = """Monthly warranty-claim trend per kit; read-only. Bad
    instants, reversed/empty or >10-year windows refused; a kit
    filter keeps fleet rank and fleet totals (unknown
    ``kit_not_found``); ``limit`` caps the list only."""


kit_warranty_trend_report, kit_warranty_trend, kit_warranty_trend_rows = _kit_trend_report_fn(
    "kit_warranty_trend_report",
    _DOC,
    _blank_month,
    _SUM_KEYS,
    ("claim_count",),
    _entry,
    _finish,
    "claimed_cents",
    fleet_kwargs=dict(
        bound_extra_keys=("document_count", "claimed_asset_count"),
        beside_prefixes=_PREFIXES,
        beside_extra_keys=("document_count", "claimed_asset_count"),
        active_first=True,
        beside_counts=(),
    ),
    load=lambda store, win, _k, _c, kits_of_asset: (
        _aggregates(store, _CohortWindow(win[4], win[5], win[6]), kits_of_asset),
        None,
    ),
    months_fn=_months,
)
