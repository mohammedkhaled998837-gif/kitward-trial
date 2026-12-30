"""Depot revenue trend: monthly billed revenue per depot over time.

Read-only, half-open window ``[starts_at, ends_at)``; a charge belongs to the UTC month it was
created in, the revenue breakdown's recording basis, so depot months sum cent-for-cent to that
report. Each charge splits evenly across its rental's lines, truncating toward zero with the
sign-carrying remainder on the first line by depot then asset code (the house rule), and a depot
collects its lines' shares. A rental with no lines sits on an ``unattributed`` row, shown only
when such a charge exists, so rows plus unattributed reconcile to every charge. Depot is the
asset's current register home; with no register history, a transferred asset's past revenue
follows its present home. Positive shares are gross, negative shares credits; the mix splits net
into core (``rental`` + ``delivery``), friction (``late`` + ``damage`` + ``cleaning``) and
``other``. Deposits (custody) and payments (cash) never appear: this is billed revenue. Months
are zero-filled UTC calendar months, partly covered ones ``complete: False`` and never scaled
up; silent months are real zeros. The trend line is a least-squares fit of monthly net, exact
fractions at two decimals; direction compares slope with mean absolute monthly net (beyond five
percent per month ``improving``/``declining``, inside ``stable``, fewer than two active months
``insufficient_data``). Momentum and share movement compare the second half with the first;
volatility is the population standard deviation, its coefficient shown only against a positive
mean. Every registered depot appears, inactive flagged; rows rank by net, gross, code;
``limit`` caps that list only and a depot filter keeps the fleet rank. Exact cents throughout.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from kitward.depot_revenue_trend_cohort import KINDS as _KINDS
from kitward.depot_revenue_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.depot_revenue_trend_cohort import UNATTRIBUTED as _UNATTRIBUTED
from kitward.depot_revenue_trend_cohort import allocations as _allocations
from kitward.depot_revenue_trend_cohort import blank_month as _blank_month
from kitward.depot_revenue_trend_reading import DIRECTIONS as _DIRECTIONS
from kitward.depot_revenue_trend_reading import reasons as _reasons
from kitward.depot_revenue_trend_reading import trend as _trend
from kitward.depot_revenue_trend_reading import walk as _walk
from kitward.depot_revenue_trend_support import Instant
from kitward.depot_revenue_trend_support import checked_limit as _checked_limit
from kitward.depot_revenue_trend_support import moment as _moment
from kitward.depot_revenue_trend_support import month_segments as _month_segments
from kitward.depot_revenue_trend_support import percent as _percent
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
    "depot_revenue_trend",
    "depot_revenue_trend_report",
    "depot_revenue_trend_rows",
]


def depot_revenue_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly revenue trend per depot; read-only.

    Fractional, naive or offset-less instants and reversed, empty or
    over-ten-year windows are refused. ``depot_code`` lists only that
    depot at its fleet rank (unknown ``depot_not_found``;
    ``unattributed`` names the no-line row when it exists); fleet
    months and totals always cover every depot.
    """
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
        month = _blank_month(segment)
        if bucket is not None:
            for key in _SUM_KEYS:
                month[key] = int(bucket[key])
            month["charge_count"] = len(bucket["charge_ids"])
            month["rental_count"] = len(bucket["rental_ids"])
        return month

    fleet_months = [filled(segment, fleet.get(str(segment["month"]))) for segment in segments]

    roster = [(str(r["code"]), str(r["name"]), bool(r["active"])) for r in depots]
    if has_unattributed:
        roster.append((_UNATTRIBUTED, "Unattributed", False))
    entries: list[dict[str, Any]] = []
    for code, name, active in roster:
        months: list[dict[str, Any]] = []
        kind_totals = {kind: 0 for kind in _KINDS}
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
        entries.append(
            {
                "depot_code": code,
                "name": name,
                "active": active,
                "months": months,
                **_month_sums(months, _SUM_KEYS),
                "charge_count": len(charge_ids),
                "rental_count": len(rental_ids),
                **_kind_fields(kind_totals, _KINDS, "cents"),
            }
        )

    total_net = sum(int(entry["net_cents"]) for entry in entries)
    half = len(segments) // 2
    fleet_first = sum(int(m["net_cents"]) for m in fleet_months[:half])
    fleet_second = sum(int(m["net_cents"]) for m in fleet_months[half:])
    for entry in entries:
        _walk(entry["months"])
        for index, month in enumerate(entry["months"]):
            net = int(month["net_cents"])
            month["share_of_fleet_net_percent"] = _percent(
                net, int(fleet_months[index]["net_cents"])
            )
            month["credit_rate_percent"] = _percent(
                int(month["credits_cents"]), int(month["gross_revenue_cents"])
            )
            month["friction_share_percent"] = _percent(int(month["friction_cents"]), net)
        entry.update(_trend(entry["months"]))
        entry["net_share_percent"] = _percent(int(entry["net_cents"]), total_net)
        first_share = _percent(int(entry["first_half_net_cents"] or 0), fleet_first)
        second_share = _percent(int(entry["second_half_net_cents"]), fleet_second)
        entry["first_half_share_percent"] = first_share if half else None
        entry["second_half_share_percent"] = second_share
        entry["share_change_points"] = (
            None
            if not half or first_share is None or second_share is None
            else round(second_share - first_share, 2)
        )
        entry["credit_rate_percent"] = _percent(
            int(entry["credits_cents"]), int(entry["gross_revenue_cents"])
        )
        entry["friction_share_percent"] = _percent(
            int(entry["friction_cents"]), int(entry["net_cents"])
        )
        entry["reasons"] = _reasons(entry)

    _walk(fleet_months)
    for index, fleet_month in enumerate(fleet_months):
        fleet_month["active_depot_count"] = sum(
            1
            for entry in entries
            if entry["depot_code"] != _UNATTRIBUTED and entry["months"][index]["charge_count"]
        )

    ranked = _rank_entries(
        entries,
        lambda e: (-int(e["net_cents"]), -int(e["gross_revenue_cents"]), str(e["depot_code"])),
    )
    direction_counts = _direction_counts(entries, _DIRECTIONS)
    totals = {
        "depot_count": len(depots),
        "entry_count": len(entries),
        "active_depot_count": sum(
            1 for e in entries if e["depot_code"] != _UNATTRIBUTED and e["charge_count"]
        ),
        "month_count": len(segments),
        **_month_sums(fleet_months, (*_SUM_KEYS, "charge_count")),
        **_kind_totals(entries, _KINDS, "cents"),
        "unattributed_net_cents": sum(
            int(e["net_cents"]) for e in entries if e["depot_code"] == _UNATTRIBUTED
        ),
        "direction_counts": direction_counts,
        "top_depot": ranked[0]["depot_code"] if ranked else None,
    }
    return _scoped_report(
        ranked,
        code_key="depot_code",
        wanted=wanted,
        limit=checked_limit,
        window=(start_text, end_text),
        months=(segments, fleet_months),
        totals=totals,
    )


depot_revenue_trend = _scoped_single_fn(depot_revenue_trend_report, "depot", "depot_code")


depot_revenue_trend_rows = _scoped_rows_fn(
    "depot",
    "report did not come from depot_revenue_trend_report",
    required_entry_keys=("depot_code",),
    required_period_keys=("month", "net_cents"),
)
