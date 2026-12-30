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

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_revenue_trend import _percent
from kitward.asset_warranty_trend import (
    _SUM_KEYS,
    _blank_month,
    _decorate,
    _rates,
    _trend,
)
from kitward.kit_warranty_trend_cohort import PREFIXES as _PREFIXES
from kitward.kit_warranty_trend_cohort import aggregates as _aggregates
from kitward.scoped_trend_support import checked_kit_components as _checked_kit_components
from kitward.scoped_trend_support import entry_months as _entry_months
from kitward.scoped_trend_support import kit_entry_head as _kit_entry_head
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import money_reasons as _money_reasons
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store

Instant = datetime | str


_fleet_months = _scoped_fleet_months_fn(
    _blank_month,
    _SUM_KEYS,
    "kit",
    ("claim_count",),
    bound_extra_keys=("document_count", "claimed_asset_count"),
    beside_prefixes=_PREFIXES,
    beside_extra_keys=("document_count", "claimed_asset_count"),
    active_first=True,
    beside_counts=(),
)


def kit_warranty_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly warranty-claim trend per kit; read-only. Bad
    instants, reversed/empty or >10-year windows refused; a kit
    filter keeps fleet rank and fleet totals (unknown
    ``kit_not_found``); ``limit`` caps the list only."""
    win = _report_window(
        starts_at, ends_at, limit, kit_code, field="kit_code", moment_fn=_checked_moment
    )
    _start, _end, _checked_limit, wanted, start_text, end_text, segments = win
    kits, components, kits_of_asset = _checked_kit_components(store, wanted)
    data = _aggregates(store, start_text, end_text, segments, kits_of_asset)
    monthly: dict[tuple[int, str], dict[str, Any]] = data["monthly"]
    entries: list[dict[str, Any]] = []
    for kit in kits:
        kit_id = int(kit["id"])
        members = components[kit_id]
        months = _entry_months(monthly, kit_id, segments, _blank_month, ("claimed_asset_count",))
        entries.append(
            dict(
                **_kit_entry_head(kit, members),
                claimed_asset_count=int(data["claimed_assets"].get(kit_id, 0)),
                months=months,
                **_month_sums(months, ("document_count", *_SUM_KEYS)),
            )
        )

    fleet_months = _fleet_months(entries, data, segments, beside=data["beside"])
    attributed_claimed = [int(fleet["claimed_cents"]) for fleet in fleet_months]
    grand_claimed = sum(attributed_claimed)
    for entry in entries:
        _decorate(entry["months"], attributed_claimed)
        for month in entry["months"]:
            month["share_of_attributed_claimed_percent"] = month.pop(
                "share_of_scope_claimed_percent"
            )
        entry.update(_trend(entry["months"]), **_rates(entry))
        entry["share_of_attributed_claimed_percent"] = _percent(
            int(entry["claimed_cents"]), grand_claimed
        )
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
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
    return _trend_report(ranked, "kit", win, fleet_months, totals, head=dict(kit_code=wanted))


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
        (bool(entry["empty"]), "empty"),
        (bool(entry["unrentable_components"]), "unrentable_component"),
    )


kit_warranty_trend = _scoped_single_fn(kit_warranty_trend_report, "kit", "kit_code")


kit_warranty_trend_rows = _scoped_money_rows_fn("kit", "claimed_cents", "kit_warranty_trend_report")
