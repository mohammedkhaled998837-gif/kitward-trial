"""Profit metric: monthly profit trend, every scope.

Asset: net billed revenue less ``done`` maintenance, write-offs
and modelled depreciation (rentable assets wear replacement value
straight-line over ``life_years`` from registration, largest-
remainder monthly cents); operating profit stops before
depreciation. Category: each month is ``category_profitability``
for that segment, write-offs and no-line revenue unattributed.
Customer: contribution after write-offs and capital wear for hire
time (maintenance hangs off assets, not hires, so absent). Depot:
operating profit only, committed maintenance a memo. Kit: net
revenue less component maintenance, depreciation and write-offs,
whole-kit revenue beside partial. Charges and write-offs split
evenly across their rental's lines, sign-carrying remainder to
the first line by depot then asset code, except the customer who
takes them whole; line-less money is unattributed, never guessed.
Deposits are custody and never appear. Months are zero-filled UTC
calendar months, partly covered ones ``complete: False``, never
scaled up; exact integer cents throughout.

The entry, fleet and totals assemblers live in
``scoped_trend_support`` beside the booking ones. This file is
profit's fields, meanings and attribution wiring.
"""

from __future__ import annotations

from datetime import timedelta
from functools import partial
from typing import Any

from kitward import category_profitability
from kitward import scoped_trend_support as scoped
from kitward import trend_support as support
from kitward.asset_report_support import UNATTRIBUTED
from kitward.depot_trend_report import depot_allocation_report_fn
from kitward.errors import NotFoundError, ValidationError
from kitward.ledger_rows import CHARGE_KINDS as KINDS
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import bounded_whole, checked_range, require_code

Instant = support.Instant
DIRECTIONS = support.UTILIZATION_DIRECTIONS
Entry = dict[str, Any]
depot_band = scoped.profit_depot_band

# Asset: economic profit, operating profit beside it.
ASSET_SUM_KEYS = scoped.profit_keys(
    "gross_revenue_cents credits_cents net_revenue_cents maintenance_cents writeoff_cents "
    "depreciation_cents operating_profit_cents profit_cents charge_count "
    "maintenance_order_count writeoff_count"
)
ASSET_STRAY_KEYS = scoped.profit_keys(
    "gross_revenue_cents credits_cents net_revenue_cents writeoff_cents charge_count writeoff_count"
)
_asset_blank = support.blank_month_fn(ASSET_SUM_KEYS, ("rental_count",))
_asset_trend = support.series_trend_fn(
    value_key="profit_cents",
    count_key="charge_count",
    label="profit",
    annualised=False,
    active_keys=("maintenance_order_count", "writeoff_count"),
    up_label="improving",
)


@support.trend_report("life_years", "depot_code", "category_code", "limit")
def asset_profit_trend_report(call: support.TrendCall) -> Entry:
    """Monthly economic profit trend per asset; read-only. Bad instants,
    reversed/empty or >10-year windows, out-of-range ``life_years``/
    ``limit`` and unknown filters refused; ``limit`` caps the list."""
    store = call.store
    start = support.moment(call.starts_at, field="starts_at")
    end = support.moment(call.ends_at, field="ends_at")
    if end <= start:
        raise ValidationError("ends_at must be after starts_at", code="bad_window")
    support.require_window_cap(start, end)
    life = bounded_whole(
        call.life_years,
        field="life_years",
        minimum=1,
        maximum=100,
        type_message="life_years must be 1 to 100",
        range_message="life_years must be 1 to 100",
    )
    checked_limit = support.checked_limit(call.limit)
    depot = support.require_filter(store, call.depot_code, field="depot")
    category = support.require_filter(store, call.category_code, field="category")
    start_text, end_text = format_instant(start), format_instant(end)
    segments = support.month_segments(start, end, bounds=True)
    monthly, unattributed, scope_rentals = scoped.profit_asset_cohort(
        store, start_text, end_text, segments, _asset_blank
    )
    entries = scoped.profit_asset_entries(
        store, segments, monthly, life, _asset_blank, ASSET_SUM_KEYS, depot, category
    )
    scope = [entry for entry in entries if entry["_in_scope"]]
    outside = [entry for entry in entries if not entry["_in_scope"]]
    fleet_months = scoped.profit_asset_fleet_months(
        scope,
        outside,
        segments,
        _asset_blank,
        ASSET_SUM_KEYS,
        ASSET_STRAY_KEYS,
        unattributed,
        scope_rentals,
    )
    total_profit = scoped.profit_total(fleet_months, "profit_cents")
    scoped.profit_finish(
        entries,
        fleet_months,
        _asset_trend,
        lambda entry: scoped.profit_asset_finish(entry, total_profit),
    )
    ranked = scoped.profit_ranked(scope, "asset_code", "profit_cents", "operating_profit_cents")
    for entry in entries:
        entry.pop("_in_scope")
    totals = scoped.profit_asset_totals(
        scope, segments, fleet_months, ASSET_SUM_KEYS, ASSET_STRAY_KEYS, DIRECTIONS
    )
    truncated = checked_limit is not None and len(ranked) > checked_limit
    selected = ranked[:checked_limit] if truncated else ranked
    report: Entry = dict(starts_at=start_text, ends_at=end_text, life_years=life)
    report.update(depot_code=depot, category_code=category)
    report["months"] = [
        {k: s[k] for k in ("month", "starts_at", "ends_at", "complete")} for s in segments
    ]
    report.update(fleet_months=fleet_months, assets=selected, asset_count=len(selected))
    report.update(truncated=truncated, totals=totals)
    return report


asset_profit_trend = support.asset_trend_single_fn(asset_profit_trend_report, ("life_years", 10))
asset_profit_trend_rows = support.asset_trend_rows_fn(
    "profit_cents", "asset_profit_trend_report", ("band",)
)

# Category: one category-profitability report per month segment.
CATEGORY_SUM_KEYS = scoped.profit_keys(
    "gross_revenue_cents credits_cents net_revenue_cents maintenance_cents maintenance_orders "
    "depreciation_cents writeoff_cents direct_cost_cents profit_cents charge_count rental_count"
)
_category_blank = scoped.scoped_blank_month_fn(CATEGORY_SUM_KEYS)
_CATEGORY_ACTIVE = scoped.profit_keys(
    "gross_revenue_cents credits_cents maintenance_cents depreciation_cents writeoff_cents"
)


@support.trend_report("life_years", "category_code", "limit")
def category_profit_trend_report(call: support.TrendCall) -> Entry:
    """Monthly profit trend per category; read-only. Bad instants and
    reversed/empty/over-ten-year windows refused; ``category_code``
    lists only that category at its fleet rank, totals cover every
    category (``unattributed`` names the write-off/no-line row)."""
    store = call.store
    life = checked_range(call.life_years, field="life_years", low=1, high=50)
    checked_limit = (
        None if call.limit is None else checked_range(call.limit, field="limit", low=1, high=1000)
    )
    start = scoped.scoped_moment(call.starts_at, field="starts_at")
    end = scoped.scoped_moment(call.ends_at, field="ends_at")
    if end <= start or end - start > timedelta(days=3660):
        raise ValidationError("window must be positive and within ten years", code="bad_window")
    wanted = (
        None
        if call.category_code is None
        else require_code(call.category_code, field="category_code")
    )
    segments = support.month_segments(start, end, bounds=True)
    monthly_rows: list[dict[str, Entry]] = []
    names: dict[str, str] = {}
    for segment in segments:
        report = category_profitability.category_profitability_report(
            store, segment["_start"], segment["_end"], life_years=life
        )
        rows = {str(row["category_code"]): row for row in report["categories"]}
        monthly_rows.append(rows)
        for code, row in rows.items():
            names.setdefault(code, str(row["name"]))
    registered = {
        str(row["code"]) for row in store.fetch_all("SELECT code FROM categories ORDER BY code", ())
    }
    if wanted is not None and wanted not in registered and wanted not in names:
        raise NotFoundError(f"category {wanted!r} does not exist", code="category_not_found")
    codes = sorted(registered | set(names) - {UNATTRIBUTED})
    if UNATTRIBUTED in names:
        codes.append(UNATTRIBUTED)
    entries = scoped.profit_category_entries(
        codes, segments, monthly_rows, names, _category_blank, CATEGORY_SUM_KEYS
    )
    fleet_months = scoped.profit_category_fleet_months(
        entries, segments, _category_blank, CATEGORY_SUM_KEYS, _CATEGORY_ACTIVE
    )
    total_profit = scoped.profit_total(entries, "profit_cents")
    total_net = scoped.profit_total(entries, "net_revenue_cents")
    scoped.profit_finish(
        entries,
        fleet_months,
        lambda months: scoped.profit_trend(
            months,
            value_key="profit_cents",
            stem="profit",
            active=lambda month: scoped.profit_category_active(month, _CATEGORY_ACTIVE),
            sign_counts=True,
        ),
        lambda entry: scoped.profit_category_finish(entry, total_profit, total_net),
    )
    scoped.profit_walk(fleet_months)
    ranked = scoped.profit_ranked(entries, "category_code", "profit_cents", "net_revenue_cents")
    totals = scoped.profit_category_totals(
        entries,
        ranked,
        registered,
        segments,
        fleet_months,
        CATEGORY_SUM_KEYS,
        total_profit,
        total_net,
        DIRECTIONS,
    )
    return scoped.scoped_report(
        ranked,
        code_key="category_code",
        wanted=wanted,
        limit=checked_limit,
        window=(format_instant(start), format_instant(end)),
        months=(
            [{k: s[k] for k in ("month", "starts_at", "ends_at", "complete")} for s in segments],
            fleet_months,
        ),
        totals=totals,
        head=dict(life_years=life),
        entries_key="categories",
    )


category_profit_trend = scoped.scoped_single_fn(
    category_profit_trend_report, "category", "category_code", ("life_years",), "categories"
)
category_profit_trend_rows = scoped.scoped_rows_fn(
    "category",
    "report did not come from category_profit_trend_report",
    None,
    entries_key="categories",
    required_entry_keys=("category_code",),
    required_period_keys=("month", "profit_cents"),
)

# Customer: contribution after write-offs and hire-time wear.
CUSTOMER_SUM_KEYS = scoped.profit_keys(
    "gross_revenue_cents credits_cents net_revenue_cents writeoff_cents depreciation_cents "
    "direct_costs_cents profit_cents charge_count"
)


@support.trend_report("life_years", "customer_code", "limit")
def customer_profit_trend_report(call: support.TrendCall) -> Entry:
    """Monthly customer profit trend; read-only. Bad instants and
    reversed/empty/over-ten-year windows refused; ``customer_code``
    lists only that customer at its fleet rank, totals cover every
    customer."""
    store = call.store
    start, end = scoped.ordered_window(call.starts_at, call.ends_at, scoped.scoped_moment)
    support.require_window_cap(start, end)
    life = support.checked_int(call.life_years, field="life_years", minimum=1, maximum=100)
    checked_limit = support.checked_limit(call.limit)
    wanted = (
        None
        if call.customer_code is None
        else require_code(call.customer_code, field="customer_code")
    )
    start_text, end_text = format_instant(start), format_instant(end)
    segments: list[Any] = [
        (cursor.strftime("%Y-%m"), low, high, complete)
        for cursor, _following, low, high, complete in support.month_windows(start, end)
    ]
    customers = store.fetch_all("SELECT id, code, name, blocked FROM customers ORDER BY code")
    scoped.require_known_code(
        customers, wanted, code="customer_not_found", message=f"customer {wanted!r} does not exist"
    )
    buckets, customer_rentals, provisional = scoped.profit_customer_buckets(
        store, start_text, end_text, segments, customers, life
    )
    entries = scoped.profit_customer_entries(
        customers, buckets, customer_rentals, provisional, segments, CUSTOMER_SUM_KEYS
    )

    def blank_fleet(segment: Any) -> Entry:
        seg_month, seg_start, seg_end, complete = segment
        return dict(
            month=seg_month,
            complete=complete,
            starts_at=format_instant(seg_start),
            ends_at=format_instant(seg_end),
        )

    def fill_fleet(fleet: Entry, index: int, segment: Any) -> None:
        fleet["margin_percent"] = support.percent(
            int(fleet["profit_cents"]), int(fleet["net_revenue_cents"])
        )

    fleet_months = scoped.fleet_months(
        entries, segments, blank_fleet, CUSTOMER_SUM_KEYS, fill_fleet
    )
    totals = scoped.profit_customer_totals(entries, CUSTOMER_SUM_KEYS)
    listed, _truncated = scoped.select_entries(
        entries, code_key="customer_code", wanted=wanted, limit=checked_limit
    )
    return dict(
        starts_at=start_text,
        ends_at=end_text,
        life_years=life,
        months=fleet_months,
        customers=listed,
        totals=totals,
    )


def customer_profit_trend(
    store: Store, customer_code: str, starts_at: Instant, ends_at: Instant, *, life_years: int = 10
) -> Entry:
    """One customer's entry at fleet rank, with fleet months and totals."""
    report = customer_profit_trend_report(
        store, starts_at, ends_at, life_years=life_years, customer_code=customer_code
    )
    return dict(
        starts_at=report["starts_at"],
        ends_at=report["ends_at"],
        life_years=report["life_years"],
        customer=report["customers"][0],
        months=report["months"],
        totals=report["totals"],
    )


customer_profit_trend_rows = scoped.scoped_rows_fn(
    "customer",
    "report was not produced by this module",
    None,
    entry_fields=("rank", "customer_code"),
    required_entry_keys=(),
    required_period_keys=(),
    foreign_report_ok=False,
)

# Depot: operating profit, committed maintenance as a memo.
DEPOT_SUM_KEYS = scoped.profit_keys(
    "gross_revenue_cents credits_cents net_revenue_cents maintenance_cents "
    "committed_maintenance_cents gross_profit_cents writeoff_cents operating_profit_cents"
)
DEPOT_COUNT_KEYS = scoped.profit_keys(
    "maintenance_order_count committed_maintenance_order_count writeoff_count"
)
_depot_bucket = scoped.cohort_blank_fn(
    ("zero", (*DEPOT_SUM_KEYS, *DEPOT_COUNT_KEYS, *(f"{kind}_cents" for kind in KINDS))),
    ("set", "charge_ids rental_ids"),
)


def _depot_month_extra(month: Entry, _fleet_month: Entry) -> None:
    scoped.profit_depot_rates(month)


def _depot_entry_before_share(entry: Entry) -> None:
    entry["band"] = depot_band(
        int(entry["net_revenue_cents"]), int(entry["operating_profit_cents"])
    )
    scoped.profit_depot_rates(entry)


def _depot_fleet_extra(fleet_month: Entry) -> None:
    fleet_month["operating_margin_percent"] = support.percent(
        int(fleet_month["operating_profit_cents"]), int(fleet_month["net_revenue_cents"])
    )


_depot_options: Entry = dict(name="depot_profit_trend_report")
_depot_options["doc"] = """Monthly operating profit trend per depot; read-only. Bad instants and
        reversed/empty/over-ten-year windows refused; ``depot_code`` lists only
        that depot at fleet rank (unknown ``depot_not_found``)."""
_depot_options.update(
    moment=partial(scoped.scoped_moment, type_name="an aware datetime or ISO text"),
    checked_limit=support.checked_limit,
)
_depot_options.update(
    month_segments=support.month_segments,
    percent=support.percent,
    allocations=lambda store, start_text, end_text: scoped.profit_depot_allocations(
        store, start_text, end_text, _depot_bucket
    ),
    blank_month=lambda segment: scoped.profit_depot_blank_month(
        segment, DEPOT_SUM_KEYS, DEPOT_COUNT_KEYS
    ),
)
_depot_options.update(
    fill_keys=(*DEPOT_SUM_KEYS, *DEPOT_COUNT_KEYS),
    entry_sum_keys=(*DEPOT_SUM_KEYS, *DEPOT_COUNT_KEYS),
)
_depot_options.update(
    totals_sum_keys=(*DEPOT_SUM_KEYS, *DEPOT_COUNT_KEYS, "charge_count"),
    kinds=KINDS,
    unattributed=UNATTRIBUTED,
)
_depot_options["walk"] = scoped.money_walk_fn("operating_profit", support.change_percent)
_depot_options["trend"] = scoped.money_trend_fn(
    "operating_profit",
    "charge_count maintenance_order_count writeoff_count",
    streak_mode="trailing",
    volatility_mode="float",
    momentum_percent=support.change_percent,
    half_detail=True,
    sign_counts="tail",
)
_depot_options.update(
    reasons=scoped.profit_depot_reasons,
    directions=DIRECTIONS,
    headline_key="operating_profit_cents",
)
_depot_options.update(
    share_key="share_of_fleet_operating_profit_percent",
    entry_share_key="operating_profit_share_percent",
)
_depot_options.update(
    first_half_key="first_half_operating_profit_cents",
    second_half_key="second_half_operating_profit_cents",
)
_depot_options.update(
    month_extra=_depot_month_extra,
    entry_before_share=_depot_entry_before_share,
    fleet_extra=_depot_fleet_extra,
)
_depot_options.update(
    active_month=lambda month: month["charge_count"] or month["maintenance_order_count"],
    active_entry=lambda entry: entry["charge_count"] or entry["maintenance_order_count"],
)
_depot_options.update(
    rank_key=lambda e: (
        -int(e["operating_profit_cents"]),
        -int(e["net_revenue_cents"]),
        str(e["depot_code"]),
    ),
    unattributed_total_key="unattributed_operating_profit_cents",
)
_depot_options.update(
    top_skip_unattributed=True,
    rows_options=dict(
        entry_fields=("depot_code", "rank", "direction", "band"),
        required_entry_keys=("depot_code",),
        required_period_keys=("month", "operating_profit_cents"),
    ),
)
depot_profit_trend_report, depot_profit_trend, depot_profit_trend_rows = depot_allocation_report_fn(
    **_depot_options
)

# Kit: bundle profit, whole-kit revenue beside partial.


@support.trend_report("life_years", "kit_code", "limit")
def kit_profit_trend_report(call: support.TrendCall) -> Entry:
    """Ranked monthly kit profit trend; read-only. Kits rank by profit,
    then net revenue, then code; empty kits unranked last. ``limit``
    caps the list only, ``kit_code`` narrows to one kit."""
    store = call.store
    start, end = scoped.ordered_window(call.starts_at, call.ends_at, support.moment)
    support.require_window_cap(start, end)
    life = support.checked_int(call.life_years, field="life_years", minimum=1, maximum=100)
    checked_limit = (
        None
        if call.limit is None
        else support.checked_int(call.limit, field="limit", minimum=1, maximum=1000)
    )
    window_seconds = int((end - start).total_seconds())
    start_text, end_text = format_instant(start), format_instant(end)
    segments = scoped.scoped_month_segments(start, end, include_seconds=True)
    month_names = [str(segment["month"]) for segment in segments]
    kits, kit_ids = scoped.kit_register(store, call.kit_code)
    components_by_kit, kits_by_asset, component_sets = scoped.profit_kit_components(store, kit_ids)
    monthly, fleet, window_writeoff, unlinked_writeoff, window_maintenance = (
        scoped.profit_kit_cohort(
            store, start_text, end_text, month_names, kit_ids, kits_by_asset, component_sets
        )
    )
    entries = [
        scoped.profit_kit_entry(
            dict(kit),
            components_by_kit[int(kit["id"])],
            monthly[int(kit["id"])],
            segments,
            window_seconds,
            life,
        )
        for kit in kits
    ]
    ranked = scoped.profit_ranked(
        [e for e in entries if not e["empty"]], "kit_code", "profit_cents", "net_revenue_cents"
    )
    ordered = ranked + [entry for entry in entries if entry["empty"]]
    fleet_months = scoped.profit_kit_fleet_months(entries, segments, fleet)
    totals = scoped.profit_kit_totals(entries, fleet_months)
    totals.update(
        window_maintenance_cents=window_maintenance,
        window_writeoff_cents=window_writeoff,
        unlinked_writeoff_cents=unlinked_writeoff,
    )
    shown = ordered[:checked_limit] if checked_limit is not None else ordered
    return dict(
        starts_at=start_text,
        ends_at=end_text,
        window_seconds=window_seconds,
        life_years=life,
        kits=shown,
        fleet_months=fleet_months,
        totals=totals,
    )


kit_profit_trend = scoped.scoped_rate_single_fn(
    kit_profit_trend_report, {"window_seconds": None, "life_years": None}, pick=True
)
_KIT_ROW_KEYS = scoped.profit_keys(
    "month month_start month_end complete gross_cents credits_cents net_cents whole_kit_net_cents "
    "partial_net_cents whole_kit_share_percent maintenance_cents maintenance_orders "
    "depreciation_cents writeoff_cents direct_costs_cents profit_cents margin_percent charge_count "
    "rental_count whole_kit_rentals partial_rentals writeoff_count cumulative_profit_cents "
    "change_cents change_percent"
) + tuple(f"{kind}_cents" for kind in KINDS)
kit_profit_trend_rows = scoped.scoped_rows_fn(
    "kit",
    "report must come from kit_profit_trend_report",
    _KIT_ROW_KEYS,
    entry_fields=("kit_code",),
    required_entry_keys=("kit_code",),
    required_period_keys=_KIT_ROW_KEYS,
)
