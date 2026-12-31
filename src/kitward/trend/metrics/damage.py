"""Damage metric: are rentals coming back damaged more often?

One cohort for every scope: rentals returned in the half-open
window, in their return UTC month, whenever the damage charge was
recorded. A return is damaged when its rental carries a positive
``damage`` charge; a later credit shows beside the gross, never
erasing the incident. Gross, credits and net stay apart, severe
is a net share of at least ``SEVERE_NET_CENTS``, and damage on
rentals still out at the window end is open exposure beside the
trend, never in the rate. Asset, category and kit split each
figure evenly across the rental's lines (house split, remainder
on the first line by depot then asset code) and collect their
shares; depot takes the whole rental at its first line's depot,
the customer the whole rental. Line-less rentals are unattributed
where the scope has such a row, never guessed. Trend is the exact
slope of the monthly damage rate over returned months only.
Claims sit beside charges, never summed. Zero-filled register,
ten-year cap, ``limit`` caps the ranked list only.

The cohort, entry and totals assemblers live in
``scoped_trend_support`` beside the booking and profit ones.
This file is damage's fields, meanings and attribution wiring.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward import scoped_trend_support as scoped
from kitward import trend_support as support
from kitward.depot_trend_report import depot_rate_report_fn, rate_totals_tail
from kitward.timeparse import require_window
from kitward.validation import require_code

Row = dict[str, Any]
Months = list[Row]
SEVERE_NET_CENTS = scoped.DAMAGE_SEVERE_NET_CENTS
DIRECTIONS = support.RETURN_DIRECTIONS
CUSTOMER_DIRECTIONS = (*support.IMPROVING_DIRECTIONS, "no_damage", "no_returns")
_OPEN = scoped.DAMAGE_OPEN
_pct, _ints = support.percent, support.month_ints


def _rows(scope: str, message: str, spec: str, **options: Any) -> Any:
    return scoped.scoped_rows_fn(scope, message, scoped.damage_keys(spec), **options)


_asset_scaffold = support.rate_scaffold_fn(
    lambda store, scope: scoped.damage_collect(
        scoped.damage_returned(store, scope.starts, scope.ends),
        scope.month_index,
        scoped.damage_asset_blank,
        "asset",
    ),
    scoped.damage_asset_blank,
    scoped.damage_trend_fn,
    moment_fn=support.aware_moment,
    require_window_fn=require_window,
    month_segments_fn=support.month_second_segments,
    extra_fn=lambda store, scope: scoped.damage_open(
        scoped.damage_still_out(store, scope.ends), "asset"
    )[0],
    max_key="max_net_cents",
)


@support.trend_report("depot_code", "category_code", "limit")
def asset_damage_trend_report(call: support.TrendCall) -> Row:
    """Damage trend per asset; read-only, zero-filled, ranked by damaged."""
    scope, assets, cohort, fleet, trend, open_damage = _asset_scaffold(
        call.store, call.starts_at, call.ends_at, call.depot_code, call.category_code, call.limit
    )
    segments, labels = scope.segments, scope.labels
    fleet_net = scoped.damage_total(fleet, "net_cents")

    def build(asset: Mapping[str, Any], code: str, months: Months) -> Row:
        damaged, net = (
            scoped.damage_total(months, "damaged"),
            scoped.damage_total(months, "net_cents"),
        )
        entry = scoped.damage_entry(
            {**asset, "months_touched": len(segments)},
            months,
            labels,
            int(trend["damaged"]),
            fleet_net,
            open_damage.get(code, _OPEN),
            support.per_count(net, damaged),
            "asset",
        )
        entry["average_net_per_return_cents"] = support.per_count(net, int(entry["returns"]))
        return entry

    entries = support.rate_entries(
        assets,
        cohort,
        [{} for _ in segments],
        scoped.damage_asset_blank,
        build,
        scoped.damage_asset_reasons,
        lambda e: (-int(e["damaged"]), -int(e["net_cents"]), e["asset_code"]),
    )
    extremes = support.rate_extremes(entries, DIRECTIONS, "damaged")
    months = [
        {
            **scoped.month_head(y, m, labels, scope.exposure, pos),
            **_ints(fleet[pos], "returns damaged"),
            "damage_rate_percent": _pct(int(fleet[pos]["damaged"]), int(fleet[pos]["returns"])),
            **_ints(fleet[pos], "gross_cents credits_cents net_cents"),
        }
        for pos, (y, m, _s) in enumerate(segments)
    ]
    totals = {
        **scoped.damage_pick(
            "returns:returns damaged:damaged clean:clean damage_rate_percent:damage_rate_percent",
            trend,
        ),
        **scoped.damage_sums(
            entries,
            "charges gross_cents credits_cents net_cents severe open_damaged open_net_cents",
        ),
        **support.rate_totals_tail(
            scope, assets, entries, trend, extremes, "damaged", "assets_with_damage"
        ),
    }
    return support.finish_rate_report(
        scope, months, entries, totals, severe_net_cents=SEVERE_NET_CENTS
    )


asset_damage_trend = support.rate_asset_single_fn(
    asset_damage_trend_report, "fleet_damaged", "damaged"
)
asset_damage_trend_rows = support.rate_flat_rows_fn(
    "damage",
    "returns damaged clean damage_rate_percent charges gross_cents"
    " credits_cents net_cents max_net_cents severe",
)


@support.trend_report("depot_code", "limit")
def category_damage_trend_report(call: support.TrendCall) -> Row:
    """Damage trend per category; read-only, zero-filled, ranked by damaged."""
    store = call.store
    starts, ends, segments, month_index, exposure, labels = scoped.rate_window(
        call.starts_at, call.ends_at
    )
    depot = support.depot_filter(store, call.depot_code)
    cap = support.checked_limit(call.limit)
    buckets = scoped.damage_collect(
        scoped.damage_returned(store, starts, ends),
        month_index,
        scoped.damage_category_blank,
        "category",
        depot=depot,
    )
    fleet = buckets.pop("_fleet", [scoped.damage_category_blank() for _ in segments])
    unattributed = buckets.pop("_unattributed", [scoped.damage_category_blank() for _ in segments])
    open_map, _counted = scoped.damage_open(
        scoped.damage_still_out(store, ends), "category", depot=depot
    )
    fleet_open = open_map.pop("_fleet", dict(_OPEN))
    attributed_damaged = sum(scoped.damage_total(m, "damaged") for m in buckets.values())
    attributed_net = sum(scoped.damage_total(m, "net_cents") for m in buckets.values())
    trend = scoped.damage_trend_fn(fleet, labels)
    register = store.fetch_all(
        "SELECT categories.code AS code, COUNT(assets.id) AS assets,"
        " SUM(CASE WHEN assets.status NOT IN ('retired', 'lost') THEN 1 ELSE 0 END) AS rentable"
        " FROM categories LEFT JOIN assets ON assets.category_id = categories.id"
        " GROUP BY categories.code ORDER BY categories.code"
    )
    entries = scoped.damage_category_entries(
        register, buckets, segments, labels, attributed_damaged, attributed_net, open_map
    )
    fastest, worst, direction_counts = scoped.finish_exact_counts(
        entries, DIRECTIONS, slope_key="_exact_slope", rate_key="_exact_rate", event_key="damaged"
    )
    totals = scoped.damage_category_totals(
        entries,
        fleet,
        unattributed,
        fleet_open,
        trend,
        attributed_damaged,
        attributed_net,
        segments,
        direction_counts,
        fastest,
        worst,
    )
    return scoped.damage_report(
        starts,
        ends,
        {"depot_code": depot, "severe_net_cents": SEVERE_NET_CENTS},
        segments,
        labels,
        exposure,
        lambda pos: {
            **_ints(fleet[pos], "returns lines damaged"),
            "damage_rate_percent": _pct(int(fleet[pos]["damaged"]), int(fleet[pos]["returns"])),
            **_ints(fleet[pos], "gross_cents credits_cents net_cents"),
            "unattributed_returns": int(unattributed[pos]["returns"]),
            "unattributed_damaged": int(unattributed[pos]["damaged"]),
        },
        "categories",
        entries[:cap] if cap is not None else entries,
        totals,
    )


category_damage_trend = scoped.scoped_rate_single_fn(
    category_damage_trend_report,
    {"fleet_damaged": "damaged"},
    head=("depot_code",),
    pick=True,
    exists=True,
)
category_damage_trend_rows = _rows(
    "category",
    "report is not a category damage trend report",
    "label returns lines damaged clean damage_rate_percent charges gross_cents"
    " credits_cents net_cents max_net_cents severe customers",
    entries_key="categories",
)


@support.trend_report("customer_code", "depot_code", "category_code", "limit")
def customer_damage_trend_report(call: support.TrendCall) -> Row:
    """Damage-rate trend per customer; ranked by damaged, rate, net, code."""
    store = call.store
    starts, ends, segments, month_index, exposure, labels = scoped.rate_window(
        call.starts_at, call.ends_at
    )
    wanted, depot, category = scoped.customer_scope_filters(
        store, call.customer_code, call.depot_code, call.category_code
    )
    cap, count = support.checked_limit(call.limit), len(segments)
    by_customer, gross_by, settled_by, unattributed = scoped.damage_customer_cohort(
        store, starts, ends, month_index, count, depot, category
    )

    def fleet_series(key: str) -> list[int]:
        return [sum(s[key][pos] for s in by_customer.values()) for pos in range(count)]

    fleet = {
        key: fleet_series(key)
        for key in (
            "returns",
            "damaged",
            "gross",
            "credits",
            "claims",
            "claimed",
            "assessed",
            "recovery",
        )
    }
    rows = store.fetch_all("SELECT code, blocked FROM customers ORDER BY code")
    customers = [(str(row["code"]), bool(row["blocked"])) for row in rows]
    ranked = scoped.damage_customer_entries(
        customers, by_customer, gross_by, settled_by, fleet["damaged"], labels, count
    )
    worsening, improving, direction_counts = scoped.finish_exact_counts(
        ranked, CUSTOMER_DIRECTIONS, slope_key="_exact_slope", drop_keys=("_exact_share_shift",)
    )
    trend = scoped.damage_customer_trend_fn(
        fleet["returns"], fleet["damaged"], fleet["damaged"], labels
    )
    listed, _truncated = scoped.select_entries(
        ranked, code_key="customer_code", wanted=wanted, limit=cap
    )
    totals = scoped.damage_customer_totals(
        ranked,
        customers,
        fleet,
        settled_by,
        unattributed,
        segments,
        trend,
        direction_counts,
        worsening,
        improving,
    )
    for key in (
        "fastest_worsening_customer",
        "most_improving_customer",
        "top_damage_customer",
    ):
        totals[key] = scoped.chosen_customer_name(totals[key], wanted)
    return scoped.damage_report(
        starts,
        ends,
        {"customer_code": wanted, "depot_code": depot, "category_code": category},
        segments,
        labels,
        exposure,
        lambda pos: scoped.damage_pick(
            "returns:returns damaged:damaged damage_rate_percent:rate"
            " damage_gross_cents:gross damage_credits_cents:credits damage_net_cents:net"
            " claims:claims active_customers:active damaging_customers:damaging",
            {
                **{k: v[pos] for k, v in fleet.items()},
                "rate": _pct(fleet["damaged"][pos], fleet["returns"][pos]),
                "net": fleet["gross"][pos] - fleet["credits"][pos],
                "active": sum(1 for s in by_customer.values() if s["returns"][pos] > 0),
                "damaging": sum(1 for s in by_customer.values() if s["damaged"][pos] > 0),
            },
        ),
        "customers",
        listed,
        totals,
        with_exposure=False,
    )


customer_damage_trend = scoped.scoped_rate_single_fn(
    customer_damage_trend_report,
    {"fleet_damaged": "damaged"},
    head=("depot_code", "category_code"),
    raw=True,
)
customer_damage_trend_rows = _rows(
    "customer",
    "report is not a customer damage trend",
    "label returns damaged undamaged damage_rate_percent share_percent damage_gross_cents"
    " damage_credits_cents damage_net_cents claims claimed_cents",
)

depot_damage_trend_report, depot_damage_trend, depot_damage_trend_rows = depot_rate_report_fn(
    name="depot_damage_trend_report",
    doc="Damage trend per depot; read-only, zero-filled, ranked by damaged.",
    blank=scoped.damage_depot_blank,
    cohort_fn=lambda store, starts, ends, category, month_index: scoped.damage_collect(
        scoped.damage_returned(store, starts, ends),
        month_index,
        scoped.damage_depot_blank,
        "depot",
        category=category,
    ),
    extra_fn=lambda store, ends, category: scoped.damage_open(
        scoped.damage_still_out(store, ends), "depot", category=category
    )[0],
    fleet_kwargs=dict(union_keys=("customers", "assets"), max_keys=("max_net_cents",)),
    trend_fn=scoped.damage_trend_fn,
    entries_fn=lambda depots, shapes, cohort, extra, labels, trend, fleet, segments: (
        scoped.damage_depot_entries(
            shapes,
            cohort,
            extra,
            labels,
            int(trend["damaged"]),
            scoped.damage_total(fleet, "net_cents"),
        )
    ),
    event_key="damaged",
    directions=DIRECTIONS,
    head_extra={"severe_net_cents": SEVERE_NET_CENTS},
    month_fn=lambda _pos, fleet: {
        **_ints(fleet, ("returns", "damaged")),
        "damage_rate_percent": _pct(int(fleet["damaged"]), int(fleet["returns"])),
        **_ints(fleet, ("gross_cents", "credits_cents", "net_cents")),
    },
    totals_fn=lambda ctx: scoped.damage_depot_totals(ctx, rate_totals_tail),
    single_map={"fleet_damaged": "damaged"},
    rows_message="report is not a depot damage trend report",
    rows_keys=scoped.damage_keys(
        "label returns damaged clean damage_rate_percent charges gross_cents"
        " credits_cents net_cents max_net_cents severe customers assets lines"
    ),
)


@support.trend_report("kit_code", "limit")
def kit_damage_trend_report(call: support.TrendCall) -> Row:
    """Damage trend per kit; read-only, zero-filled, ranked by damaged."""
    store = call.store
    starts, ends, segments, month_index, exposure, labels = scoped.rate_window(
        call.starts_at, call.ends_at
    )
    cap = support.checked_limit(call.limit)
    wanted = require_code(call.kit_code, field="kit_code") if call.kit_code is not None else None
    kits, components, kits_of = scoped.checked_kit_components(store, wanted)
    tallies, side, open_damage, distinct_open, fleet = scoped.damage_kit_cohort(
        store, starts, ends, segments, month_index, components, kits_of
    )
    trend = scoped.damage_kit_trend_fn(fleet, labels)
    entries = scoped.damage_kit_entries(
        kits, components, tallies, open_damage, labels, int(trend["damaged"])
    )
    fastest, worst, direction_counts = scoped.finish_exact_counts(
        entries, DIRECTIONS, slope_key="_exact_slope", rate_key="_exact_rate", event_key="damaged"
    )
    shown, _truncated = scoped.select_entries(
        entries, code_key="kit_code", wanted=wanted, limit=cap
    )
    totals = scoped.damage_kit_totals(
        entries, trend, side, distinct_open, segments, direction_counts, fastest, worst
    )
    return scoped.damage_report(
        starts,
        ends,
        {"kit_code": wanted},
        segments,
        labels,
        exposure,
        lambda pos: scoped.damage_pick(
            "returns:returns distinct_returns:distinct damaged:damaged"
            " distinct_damaged:distinct_damaged damage_rate_percent:rate"
            " gross_cents:gross_cents credits_cents:credits_cents net_cents:net_cents"
            " claims:claims active_kits:active",
            {
                **fleet[pos],
                "distinct": list(side["distinct"])[pos],
                "distinct_damaged": list(side["distinct_damaged"])[pos],
                "rate": _pct(int(fleet[pos]["damaged"]), int(fleet[pos]["returns"])),
                "active": sum(1 for e in entries if int(e["months"][pos]["returns"]) > 0),
            },
        ),
        "kits",
        shown,
        totals,
    )


kit_damage_trend = scoped.scoped_rate_single_fn(
    kit_damage_trend_report, {"fleet_damaged": "damaged"}, exists=True
)
kit_damage_trend_rows = _rows(
    "kit",
    "report is not a kit damage trend report",
    "label customers returns whole partial damaged whole_damaged damage_rate_percent"
    " charges gross_cents credits_cents net_cents severe claims claimed_cents",
    entry_fields=("components", "empty", "rank", "kit_code", "direction"),
)
