"""Depot profit trend: monthly operating profit per depot over time.

Read-only, half-open window ``[starts_at, ends_at)``. The monthly walk is
the recorded one from :mod:`kitward.profit_waterfall`, cut by depot and UTC
month: gross charges created in the month less credits is net revenue,
less ``done`` maintenance starting in the month is gross profit, less
write-offs recorded in the month is operating profit. Each charge splits
evenly across its rental's lines, truncating toward zero with the
sign-carrying remainder on the first line by depot then asset code (the
house rule); positive shares are gross, negative shares credits. Charges
on rentals with no lines, and every write-off (which names a customer, not
a depot), sit on an ``unattributed`` row shown only when either exists, so
rows reconcile to the fleet cent for cent. Scheduled/in-progress
maintenance is a committed memo, never subtracted; deposits are custody
and payments are cash, so neither appears; no depreciation is modelled
(that is :mod:`kitward.depot_profitability`'s economic view) and no
payroll, rent or fuel ledger exists to invent. Depot is the asset's
current register home, so a transferred asset's past follows its present
home. Every depot appears, inactive flagged; months are zero-filled UTC
calendar months, partly covered ones ``complete: False``, never scaled.
The trend is a least-squares fit of monthly operating profit, exact
fractions at two decimals; direction compares slope with mean absolute
profit (beyond 5% per month ``improving``/``declining``, inside
``stable``, under two active months ``insufficient_data``); momentum and
share movement compare halves; volatility is the population standard
deviation. Bands read the exact margin: ``strong`` >= 25%, ``healthy``
>= 10%, ``thin`` above zero, ``break_even``, ``loss_making``,
``no_revenue`` when net is not positive. Rows rank by operating profit,
net, code; ``limit`` caps that list only. Exact cents throughout.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from kitward.depot_profit_trend_cohort import COUNT_KEYS as _COUNT_KEYS
from kitward.depot_profit_trend_cohort import KINDS as _KINDS
from kitward.depot_profit_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.depot_profit_trend_cohort import UNATTRIBUTED as _UNATTRIBUTED
from kitward.depot_profit_trend_cohort import allocations as _allocations
from kitward.depot_profit_trend_reading import DIRECTIONS as _DIRECTIONS
from kitward.depot_profit_trend_reading import reasons as _reasons
from kitward.depot_profit_trend_reading import trend as _trend
from kitward.depot_profit_trend_reading import walk as _walk
from kitward.depot_profit_trend_support import Instant
from kitward.depot_profit_trend_support import band as _band
from kitward.depot_profit_trend_support import checked_limit as _checked_limit
from kitward.depot_profit_trend_support import moment as _moment
from kitward.depot_profit_trend_support import month_segments as _month_segments
from kitward.depot_profit_trend_support import percent as _percent
from kitward.errors import NotFoundError, ValidationError
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import kind_fields as _kind_fields
from kitward.scoped_trend_support import kind_totals as _kind_totals
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_report as _scoped_report
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code

__all__ = [
    "Instant",
    "depot_profit_trend",
    "depot_profit_trend_report",
    "depot_profit_trend_rows",
]


def depot_profit_trend_report(
    store: Store, starts_at: Instant, ends_at: Instant, *,
    depot_code: str | None = None, limit: int | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Monthly operating profit trend per depot; read-only. Bad instants and
    reversed/empty/over-ten-year windows refused; ``depot_code`` lists only
    that depot at fleet rank (unknown ``depot_not_found``)."""
    start, end = _moment(starts_at, field="starts_at"), _moment(ends_at, field="ends_at")
    if end <= start or end - start > timedelta(days=3660):
        raise ValidationError("window must be positive and within ten years", code="bad_window")
    checked_limit = _checked_limit(limit)
    wanted = None if depot_code is None else require_code(depot_code, field="depot_code")
    start_text, end_text = format_instant(start), format_instant(end)
    segments = _month_segments(start, end)
    depots = store.fetch_all("SELECT code, name, active FROM depots ORDER BY code")
    monthly, fleet = _allocations(store, start_text, end_text)
    has_unattributed = any(code == _UNATTRIBUTED for code, _ in monthly)
    if wanted is not None and not (
        any(str(row["code"]) == wanted for row in depots)
        or (wanted == _UNATTRIBUTED and has_unattributed)
    ):
        raise NotFoundError(f"depot {wanted!r} does not exist", code="depot_not_found")

    def filled(segment: Mapping[str, Any], bucket: dict[str, Any] | None) -> dict[str, Any]:
        month: dict[str, Any] = {
            "month": segment["month"], "complete": segment["complete"],
            **dict.fromkeys(_SUM_KEYS, 0), **dict.fromkeys(_COUNT_KEYS, 0),
            "charge_count": 0, "rental_count": 0,
        }  # fmt: skip
        if bucket is not None:
            for key in (*_SUM_KEYS, *_COUNT_KEYS):
                month[key] = int(bucket[key])
            month["charge_count"] = len(bucket["charge_ids"])
            month["rental_count"] = len(bucket["rental_ids"])
        return month

    fleet_months = [filled(s, fleet.get(str(s["month"]))) for s in segments]
    roster = [(str(r["code"]), str(r["name"]), bool(r["active"])) for r in depots]
    if has_unattributed:
        roster.append((_UNATTRIBUTED, "Unattributed", False))
    entries: list[dict[str, Any]] = []
    for code, name, active in roster:
        months, kind_totals = [], {kind: 0 for kind in _KINDS}
        charge_ids: set[int] = set()
        rental_ids: set[int] = set()
        for segment in segments:
            bucket = monthly.get((code, str(segment["month"])))
            if bucket is not None:
                for kind in _KINDS:
                    kind_totals[kind] += int(bucket[f"{kind}_cents"])
                charge_ids |= bucket["charge_ids"]
                rental_ids |= bucket["rental_ids"]
            months.append(filled(segment, bucket))
        entries.append({
            "depot_code": code, "name": name, "active": active, "months": months,
            **_month_sums(months, (*_SUM_KEYS, *_COUNT_KEYS)),
            "charge_count": len(charge_ids), "rental_count": len(rental_ids),
            **_kind_fields(kind_totals, _KINDS, "cents"),
        })  # fmt: skip

    total_operating = sum(int(e["operating_profit_cents"]) for e in entries)
    half = len(segments) // 2
    fleet_first = sum(int(m["operating_profit_cents"]) for m in fleet_months[:half])
    fleet_second = sum(int(m["operating_profit_cents"]) for m in fleet_months[half:])
    for entry in entries:
        _walk(entry["months"])
        for index, month in enumerate(entry["months"]):
            net, operating = int(month["net_revenue_cents"]), int(month["operating_profit_cents"])
            month["share_of_fleet_operating_profit_percent"] = _percent(
                operating, int(fleet_months[index]["operating_profit_cents"])
            )
            month["operating_margin_percent"] = _percent(operating, net)
            month["maintenance_share_percent"] = _percent(int(month["maintenance_cents"]), net)
            month["credit_rate_percent"] = _percent(
                int(month["credits_cents"]), int(month["gross_revenue_cents"])
            )
        entry.update(_trend(entry["months"]))
        net, operating = int(entry["net_revenue_cents"]), int(entry["operating_profit_cents"])
        entry["band"] = _band(net, operating)
        entry["operating_margin_percent"] = _percent(operating, net)
        entry["maintenance_share_percent"] = _percent(int(entry["maintenance_cents"]), net)
        entry["credit_rate_percent"] = _percent(
            int(entry["credits_cents"]), int(entry["gross_revenue_cents"])
        )
        entry["operating_profit_share_percent"] = _percent(operating, total_operating)
        first_share = _percent(int(entry["first_half_operating_profit_cents"] or 0), fleet_first)
        second_share = _percent(int(entry["second_half_operating_profit_cents"]), fleet_second)
        entry["first_half_share_percent"] = first_share if half else None
        entry["second_half_share_percent"] = second_share
        entry["share_change_points"] = (
            None
            if not half or first_share is None or second_share is None
            else round(second_share - first_share, 2)
        )
        entry["reasons"] = _reasons(entry)

    _walk(fleet_months)
    for index, fleet_month in enumerate(fleet_months):
        fleet_month["operating_margin_percent"] = _percent(
            int(fleet_month["operating_profit_cents"]), int(fleet_month["net_revenue_cents"])
        )
        fleet_month["active_depot_count"] = sum(
            1
            for e in entries
            if e["depot_code"] != _UNATTRIBUTED
            and (
                e["months"][index]["charge_count"] or e["months"][index]["maintenance_order_count"]
            )
        )

    ranked = _rank_entries(
        entries,
        lambda e: (
            -int(e["operating_profit_cents"]),
            -int(e["net_revenue_cents"]),
            str(e["depot_code"]),
        ),
    )
    direction_counts = _direction_counts(entries, _DIRECTIONS)
    totals = {
        "depot_count": len(depots), "entry_count": len(entries),
        "active_depot_count": sum(
            1 for e in entries if e["depot_code"] != _UNATTRIBUTED
            and (e["charge_count"] or e["maintenance_order_count"])),
        "month_count": len(segments),
        **_month_sums(fleet_months, (*_SUM_KEYS, *_COUNT_KEYS, "charge_count")),
        **_kind_totals(entries, _KINDS, "cents"),
        "unattributed_operating_profit_cents": sum(
            int(e["operating_profit_cents"]) for e in entries
            if e["depot_code"] == _UNATTRIBUTED),
        "direction_counts": direction_counts,
        "top_depot": next(
            (e["depot_code"] for e in ranked if e["depot_code"] != _UNATTRIBUTED), None),
    }  # fmt: skip
    return _scoped_report(
        ranked,
        code_key="depot_code",
        wanted=wanted,
        limit=checked_limit,
        window=(start_text, end_text),
        months=(segments, fleet_months),
        totals=totals,
    )


depot_profit_trend = _scoped_single_fn(depot_profit_trend_report, "depot", "depot_code")


depot_profit_trend_rows = _scoped_rows_fn(
    "depot",
    "report did not come from depot_profit_trend_report",
    entry_fields=("depot_code", "rank", "direction", "band"),
    required_entry_keys=("depot_code",),
    required_period_keys=("month", "operating_profit_cents"),
)
