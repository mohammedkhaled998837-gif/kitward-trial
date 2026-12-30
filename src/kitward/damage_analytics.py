"""Damage analytics: inspections, damage charges and claims, exactly.
One read-only report over a half-open window ``[starts_at, ends_at)``
joining the three recorded views of damage: inspections in the window
(pass/fail, estimated damage), damage charges created in the window
(gross, credit magnitude, net), and claims opened in the window
judged by current status (claimed, assessed, settled recovery). The
views can describe the same damage, so they are never summed into one
invented total; net charges already reflect settlement credits. A
damage charge splits evenly across the rental's lines -- truncating
division, sign-carrying remainder to the first line by depot then
asset code, as the revenue breakdown splits -- attributed to each
asset's current category and home depot. A rental with no lines is
unattributed for asset views but counts for customer, month and
totals; under a filter such charges are excluded and reported as
``excluded_unattributed_net_cents``. A *damage event* is an inspection
with positive damage or a claim opened; repeats are listed. Incidence
is damaged over returned rentals, distinct. Percents are exact
rationals, half-up; shares over zero are ``None``.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from statistics import median
from typing import Any

from kitward.damage_analytics_cohort import load as _load
from kitward.damage_analytics_support import COUNTERS as _COUNTERS
from kitward.damage_analytics_support import SEVERITY_BANDS, Instant
from kitward.damage_analytics_support import blank as _blank
from kitward.damage_analytics_support import days as _days
from kitward.damage_analytics_support import finish as _finish
from kitward.damage_analytics_support import instant as _instant
from kitward.damage_analytics_support import months as _months
from kitward.damage_analytics_support import percent as _percent
from kitward.damage_data import _scope
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, require_window
from kitward.validation import require_code

__all__ = ["SEVERITY_BANDS", "Instant", "asset_damage", "damage_report", "damage_rows"]


def damage_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Damage by asset, category, depot, customer and month, exact."""
    start = _instant(starts_at, field="starts_at")
    end = _instant(ends_at, field="ends_at")
    require_window(start, end)
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000
    ):
        raise ValidationError("limit must be a whole number from 1 to 1000", code="bad_int")
    month_keys = _months(start, end)
    assets, scope = _scope(store, depot_code, category_code)
    filtered = depot_code is not None or category_code is not None
    start_text, end_text = format_instant(start), format_instant(end)

    cohort = _load(store, assets, scope, month_keys, start_text, end_text, filtered)
    by_asset = cohort.by_asset
    by_customer = cohort.by_customer
    by_month = cohort.by_month
    severity = cohort.severity
    totals = cohort.totals
    by_status = cohort.by_status
    assessed_claimed = cohort.assessed_claimed
    settlement_lags = cohort.settlement_lags
    damaged_rentals = cohort.damaged_rentals
    returned_rentals = cohort.returned_rentals
    excluded_unattributed_net = cohort.excluded_unattributed_net

    asset_rows = []
    for entry in by_asset.values():
        entry["damaged_rentals"] = len(entry.pop("_damaged_rentals"))
        asset_rows.append(_finish(entry))
    asset_rows.sort(
        key=lambda e: (-e["charge_net_cents"], -e["inspection_damage_cents"], e["asset_code"])
    )
    net_total = int(totals["charge_gross_cents"]) - int(totals["charge_credits_cents"])
    for rank, entry in enumerate(asset_rows, start=1):
        entry["rank"] = rank
        entry["share_of_net_damage_percent"] = _percent(int(entry["charge_net_cents"]), net_total)

    def rollup(key: str) -> list[dict[str, Any]]:
        grouped: dict[str, dict[str, Any]] = {}
        for entry in asset_rows:
            row = grouped.setdefault(
                str(entry[key]),
                {key: entry[key], **_blank(), "settled_claimed_cents": 0, "damaged_rentals": 0},
            )
            for field in (*_COUNTERS, "damaged_rentals", "settled_claimed_cents"):
                row[field] += int(entry[field])
        rows = [_finish(row) for row in grouped.values()]
        return sorted(rows, key=lambda row: (-int(row["charge_net_cents"]), str(row[key])))

    customer_rows = []
    for entry in by_customer.values():
        entry["damaged_rentals"] = len(entry.pop("_damaged_rentals"))
        customer_rows.append(_finish(entry))
    customer_rows.sort(
        key=lambda entry: (-int(entry["charge_net_cents"]), str(entry["customer_code"]))
    )
    month_rows = [_finish(by_month[key]) for key in month_keys]
    totals["excluded_unattributed_net_cents"] = excluded_unattributed_net
    totals["damaged_rentals"] = len(damaged_rentals)
    _finish(totals)
    totals["incidence_percent"] = _percent(len(damaged_rentals), len(returned_rentals))
    totals["assessed_percent"] = _percent(int(totals["assessed_cents"]), assessed_claimed)
    totals["asset_count"] = len(asset_rows)
    totals["assets_with_damage"] = sum(1 for entry in asset_rows if int(entry["damage_events"]) > 0)
    totals["by_status"] = by_status
    totals["severity"] = [severity[name] for name, _, _ in SEVERITY_BANDS]
    totals["settlement_lag_days"] = (
        {
            "count": len(settlement_lags),
            "average": _days(Fraction(sum(settlement_lags), len(settlement_lags))),
            "median": _days(Fraction(median(settlement_lags))),
            "minimum": _days(Fraction(min(settlement_lags))),
            "maximum": _days(Fraction(max(settlement_lags))),
        }
        if settlement_lags
        else None
    )
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "assets": asset_rows[:limit] if limit is not None else asset_rows,
        "by_category": rollup("category_code"),
        "by_depot": rollup("depot_code"),
        "by_customer": customer_rows,
        "by_month": month_rows,
        "repeat_assets": [entry for entry in asset_rows if int(entry["damage_events"]) >= 2],
        "repeat_customers": [
            entry for entry in customer_rows if int(entry["damaged_rentals"]) >= 2
        ],
        "totals": totals,
    }


def asset_damage(
    store: Store, asset_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One asset's damage entry with its fleet rank; unknown refused."""
    code = require_code(asset_code, field="asset_code")
    if store.fetch_one("SELECT id FROM assets WHERE code = ?", (code,)) is None:
        raise NotFoundError(f"asset {code!r} does not exist", code="asset_not_found")
    report = damage_report(store, starts_at, ends_at)
    for entry in report["assets"]:
        if entry["asset_code"] == code:
            return {"starts_at": report["starts_at"], "ends_at": report["ends_at"], **entry}
    raise NotFoundError(
        f"asset {code!r} does not exist", code="asset_not_found"
    )  # pragma: no cover


def damage_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flat per-asset rows for CSV/table rendering."""
    assets = report.get("assets") if isinstance(report, Mapping) else None
    if not isinstance(assets, list) or any(
        not isinstance(entry, Mapping) or "asset_code" not in entry for entry in assets
    ):
        raise ValidationError("report is not a damage report", code="bad_report")
    fields = [
        "rank",
        "asset_code",
        "depot_code",
        "category_code",
        "status",
        "inspections",
        "failed_inspections",
        "inspection_damage_cents",
        "damage_events",
        "charge_gross_cents",
        "charge_credits_cents",
        "charge_net_cents",
        "claims",
        "claimed_cents",
        "assessed_cents",
        "settled_recovery_cents",
        "rentals_returned",
        "damaged_rentals",
    ]
    return [{field: entry[field] for field in fields} for entry in assets]
