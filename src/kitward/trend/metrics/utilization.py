"""Utilization metric: booked time against hireable capacity.

Monthly by asset, category and depot; weekly by category and kit
(``utilization-weekly``). Fields and meanings only, on shared
trend support; monthly exposure splits exactly, weekly windows
are complete UTC weeks of merged confirmed/fulfilled lines.

The window, series, week and kit assemblers live in
``scoped_trend_support`` beside the booking, profit and damage
ones. This file is utilization's fields, meanings and wiring.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward import scoped_trend_support as scoped
from kitward import trend_support as support
from kitward.asset_report_support import DAY_SECONDS, RENTABLE, WEEK, scoped_assets
from kitward.errors import NotFoundError, ValidationError
from kitward.kit_utilization_support import instant
from kitward.store import Store, registered_code, utc_now
from kitward.timeparse import aware_instant, format_instant, parse_instant
from kitward.trend_support import Instant, TrendCall
from kitward.validation import bounded_whole, require_code, require_int

Row = dict[str, Any]
Opt = str | None
At = Instant
scoped.UTILIZATION_SECONDS_PER_WEEK = 604800
SPLIT = support.UTILIZATION_SPLIT_KEYS
_SS = tuple(f"{key}_seconds" for key in SPLIT)
_pct, _shown = support.utilization_percent, support.shown_percent
_clip, _secs = support.clipped_intervals, support.interval_seconds
_merged, _subtract = support.merged_intervals, support.subtract_intervals
_entries, _cohort = support.utilization_entries, support.utilization_cohort_load
_month_rows, _rows_fn = support.utilization_month_rows, scoped.scoped_rows_fn
_rank, _select = scoped.rank_entries, scoped.select_entries
_pick, _drop = scoped.pick_entry, support.drop_exact
_reg, _parse, _fmt = registered_code, parse_instant, format_instant
kit_instant, _bw = instant, bounded_whole
_blank = scoped.cohort_blank_fn(
    ("zero", _SS), ("zero", "asset_count active_assets idle_assets reservation_lines")
)


def utilization_trend(
    store: Store,
    *,
    as_of: At | None = None,
    weeks: int = 8,
    category_code: Opt = None,
    idle_threshold_percent: int = 0,
) -> Row:
    count = require_int(weeks, field="weeks", minimum=1, maximum=52)
    threshold = require_int(
        idle_threshold_percent, field="idle_threshold_percent", minimum=0, maximum=100
    )
    anchor = utc_now() if as_of is None else aware_instant(as_of, field="as_of", fractional="whole")
    start, end, starts = scoped.utilization_weekly_window(
        anchor, count, "as_of is too early for the requested weeks"
    )
    window_seconds = count * scoped.UTILIZATION_SECONDS_PER_WEEK
    categories = store.fetch_all("SELECT id, code, name FROM categories ORDER BY code")
    if category_code is not None:
        wanted = require_code(category_code, field="category_code")
        categories = [row for row in categories if row["code"] == wanted]
        if not categories:
            raise NotFoundError(f"no category with code {wanted!r}", code="category_not_found")
    category_ids = {int(row["id"]) for row in categories}
    query = (
        "SELECT a.id AS asset_id, a.code AS asset_code, a.name AS asset_name, "
        "a.category_id AS category_id, a.status AS status, d.code AS depot_code "
        "FROM assets a JOIN depots d ON d.id = a.depot_id ORDER BY a.code"
    )
    assets = [dict(r) for r in store.fetch_all(query) if int(r["category_id"]) in category_ids]
    rentable = [a for a in assets if a["status"] in RENTABLE]
    raw_lines, _ = scoped.utilization_booked_lines(
        store, start, end, {int(a["asset_id"]) for a in rentable}
    )
    merged = {asset_id: _merged(lines) for asset_id, lines in raw_lines.items()}
    report_categories: list[Row] = []
    idle_assets: list[Row] = []
    total_booked = total_capacity = 0
    for category in categories:
        cid = int(category["id"])
        fleet = [a for a in rentable if int(a["category_id"]) == cid]
        excluded = sum(int(a["category_id"]) == cid and a["status"] not in RENTABLE for a in assets)
        cap = len(fleet) * scoped.UTILIZATION_SECONDS_PER_WEEK
        week_rows: list[Row] = []
        pcts: list[Fraction] = []
        prev, cat_booked, cat_idle = None, 0, 0
        for ws in starts:
            we, week_booked, active, lines = ws + WEEK, 0, 0, 0
            for asset in fleet:
                asset_id = int(asset["asset_id"])
                seconds = _secs(_clip(merged.get(asset_id, []), ws, we))
                week_booked += seconds
                active += bool(seconds)
                lines += sum(s < we and e > ws for s, e in raw_lines.get(asset_id, []))
            w, prev = scoped.utilization_week(ws, week_booked, cap, prev, pcts)
            w.update(active_assets=active, reservation_lines=lines)
            week_rows.append(w)
            cat_booked += week_booked
        cat_cap = cap * count
        total_booked += cat_booked
        total_capacity += cat_cap
        for asset in fleet:
            asset_id = int(asset["asset_id"])
            stretches = merged.get(asset_id, [])
            booked = _secs(_clip(stretches, start, end))
            share = Fraction(booked * 100, window_seconds)
            if share <= threshold:
                cat_idle += 1
                idle: Row = {"asset_code": asset["asset_code"], "asset_name": asset["asset_name"]}
                u = idle.update
                u(
                    category_code=category["code"],
                    depot_code=asset["depot_code"],
                    status=asset["status"],
                )
                u(booked_seconds=booked, window_seconds=window_seconds)
                u(utilization_percent=support.rounded_places(share))
                u(last_booked_end=_fmt(stretches[-1][1]) if stretches else None)
                idle_assets.append(idle)
        first, last, change, slope, direction, peak, trough = scoped.utilization_series(
            pcts, single=True
        )
        e: Row = {"category_code": category["code"], "category_name": category["name"]}
        u = e.update
        u(fleet_size=len(fleet), excluded_assets=excluded, booked_seconds=cat_booked)
        u(capacity_seconds=cat_cap, utilization_percent=_shown(_pct(cat_booked, cat_cap)))
        u(first_week_percent=first, last_week_percent=last, change_percentage_points=change)
        u(direction=direction, slope_percentage_points_per_week=slope)
        u(peak_week_start=_fmt(starts[peak]) if peak is not None else None)
        u(trough_week_start=_fmt(starts[trough]) if trough is not None else None)
        u(idle_assets=cat_idle, weeks=week_rows)
        report_categories.append(e)
    idle_assets.sort(key=lambda row: (row["utilization_percent"], row["asset_code"]))
    totals: Row = {"fleet_size": len(rentable), "booked_seconds": total_booked}
    totals.update(capacity_seconds=total_capacity)
    totals.update(utilization_percent=_shown(_pct(total_booked, total_capacity)))
    totals.update(idle_asset_count=len(idle_assets))
    report: Row = {"as_of": _fmt(anchor), "window_start": _fmt(start), "window_end": _fmt(end)}
    report.update(weeks=count, idle_threshold_percent=threshold, categories=report_categories)
    report.update(idle_assets=idle_assets, totals=totals)
    return report


utilization_trend_rows = scoped.utilization_rows_fn("wc")


def _asset_row(
    a: Row, months: Any, start: datetime, end: datetime, intervals: Any, counts: Any
) -> Any:
    booked_raw, maintenance, transfers = intervals
    scheduled, planned = counts
    created = _parse(str(a["created_at"]))
    if created >= end:
        return None
    exposure_start, booked = max(start, created), _merged(booked_raw)
    buckets: list[Row] = []
    for _label, seg_start, seg_end, _complete in months:
        span_start = max(seg_start, exposure_start)
        exposure = max(0, int((seg_end - span_start).total_seconds()))
        bp = _clip(booked, span_start, seg_end)
        mp = _subtract(_clip(maintenance, span_start, seg_end), bp)
        tp = _subtract(_clip(transfers, span_start, seg_end), _merged(bp + mp))
        if not exposure:
            bp = mp = tp = []
        sb, sm, st = _secs(bp), _secs(mp), _secs(tp)
        lines = sum(bool(exposure) and s < seg_end and e > span_start for s, e in booked_raw)
        b: Row = _blank()
        u = b.update
        u(exposure_seconds=exposure, booked_seconds=sb, maintenance_seconds=sm)
        u(transfer_seconds=st, idle_seconds=exposure - sb - sm - st)
        u(asset_count=bool(exposure), active_assets=bool(sb), reservation_lines=lines)
        u(idle_assets=bool(exposure and not sb))
        buckets.append(b)
    code = str(a["code"])

    def head(row: Any, entry_code: str) -> Row:
        e: Row = {"asset_code": entry_code, "asset_name": a["name"], "depot_code": a["depot_code"]}
        e.update(category_code=a["category_code"], status=a["status"])
        e.update(rentable=a["status"] in RENTABLE)
        return e

    entries, exact = _entries(
        [{"code": code}],
        months,
        buckets,
        {code: buckets},
        {code: 1},
        head=head,
        extra_checks=lambda row, entry_code: (),
    )
    built = entries[0]
    drop = ("asset_count", "active_assets", "idle_assets", "share_of_fleet_booked_percent")
    month_rows: list[Row] = []
    for month in built["months"]:
        kept = {k: v for k, v in month.items() if k not in drop}
        kept["reservation_lines"] = month["reservation_lines"]
        month_rows.append(kept)
    pcts = [
        (i, p)
        for i, r in enumerate(month_rows)
        if (p := _pct(r["booked_seconds"], r["exposure_seconds"])) is not None
    ]
    half, momentum = len(pcts) // 2, None
    if half:
        cut = pcts[half - 1][0] + 1
        parts = [
            _pct(s["booked_seconds"], s["exposure_seconds"])
            for s in (
                scoped.utilization_sums(month_rows[:cut]),
                scoped.utilization_sums(month_rows[cut:]),
            )
        ]
        if parts[0] is not None and parts[1] is not None:
            momentum = parts[1] - parts[0]
    reasons = support.flags(
        [
            (built["exposure_seconds"] > 0 and built["booked_seconds"] == 0, "never_booked"),
            (built["direction"] == "declining", "declining"),
            (bool(built["idle_months"]) and built["idle_months"] * 2 >= len(pcts), "mostly_idle"),
            (built["maintenance_seconds"] > built["booked_seconds"], "maintenance_heavy"),
            (created > start, "registered_mid_window"),
        ]
    )
    head_keys = ("asset_code", "asset_name", "depot_code", "category_code", "status", "rentable")
    e = {key: built[key] for key in head_keys + _SS}
    u = e.update
    u(booked_days=support.rounded(Fraction(built["booked_seconds"], DAY_SECONDS)))
    trend_keys: tuple[str, ...] = (
        "utilization_percent",
        "first_month_percent",
        "last_month_percent",
    )
    trend_keys += ("change_percentage_points", "slope_percentage_points_per_month")
    u({key: built[key] for key in trend_keys})
    u(momentum_percentage_points=_shown(momentum), direction=built["direction"])
    u(band=built["band"], peak_month=built["peak_month"], trough_month=built["trough_month"])
    u(active_months=built["active_months"], idle_months=built["idle_months"])
    u(longest_idle_streak_months=built["longest_idle_streak_months"])
    u(scheduled_maintenance_orders=scheduled, planned_transfers=planned)
    u(reasons=reasons, months=month_rows)
    return e, exact[code]


def _asset_build(store: Store, starts_at: At, ends_at: At, *rest: Any) -> Any:
    depot_code, category_code, limit = (*rest, None, None, None)[:3]
    start, end, cap = scoped.utilization_monthly_window(starts_at, ends_at, limit)
    df = _reg(store, "depots", depot_code, field="depot_code") if depot_code else None
    cf = _reg(store, "categories", category_code, field="category_code") if category_code else None
    months = support.calendar_months(start, end)
    columns = (
        "a.id AS asset_id, a.code, a.name, a.status, a.created_at, "
        "d.code AS depot_code, c.code AS category_code"
    )
    asset_rows = scoped_assets(store, columns)
    booked_raw, maintenance, transfers = support.utilization_intervals(store, start, end)
    bounds = (_fmt(end), _fmt(start))

    def counted(table: str, status: str) -> dict[int, int]:
        query = f"SELECT asset_id, COUNT(*) AS n FROM {table} WHERE status = ? "  # noqa: S608
        query += "AND starts_at < ? AND ends_at > ? GROUP BY asset_id"
        rows = store.fetch_all(query, (status, bounds[0], bounds[1]))
        return {int(row["asset_id"]): int(row["n"]) for row in rows}

    scheduled = counted("maintenance_orders", "scheduled")
    planned = counted("transfers", "planned")
    entries: list[Row] = []
    exact: dict[str, Fraction | None] = {}
    excl_retired = excl_future = 0
    for asset in asset_rows:
        asset_id = int(asset["asset_id"])
        intervals = (
            booked_raw.get(asset_id, []),
            maintenance.get(asset_id, []),
            transfers.get(asset_id, []),
        )
        counts = (scheduled.get(asset_id, 0), planned.get(asset_id, 0))
        built = _asset_row(asset, months, start, end, intervals, counts)
        if built is None:
            excl_future += 1
            continue
        entry, overall = built
        excl_retired += not entry["rentable"]
        exact[str(asset["code"])] = overall
        entries.append(entry)

    def in_scope(e: Row) -> bool:
        depot_ok = df is None or e["depot_code"] == df
        category_ok = cf is None or e["category_code"] == cf
        return bool(e["rentable"]) and depot_ok and category_ok

    scope = scoped.utilization_ranked([e for e in entries if in_scope(e)], exact, "asset_code")
    for entry in entries:
        entry.setdefault("rank", None)
    fleet_buckets = [_blank() for _ in months]
    for entry in scope:
        for row, bucket in zip(entry["months"], fleet_buckets, strict=True):
            bucket.update(
                {f"{k}_seconds": bucket[f"{k}_seconds"] + row[f"{k}_seconds"] for k in SPLIT}
            )
            bucket["asset_count"] += row["exposure_seconds"] > 0
            bucket["active_assets"] += row["booked_seconds"] > 0
            bucket["idle_assets"] += row["exposure_seconds"] > 0 and row["booked_seconds"] == 0
            bucket["reservation_lines"] += row["reservation_lines"]
    fleet_keys = ("month", "segment_start", "segment_end", "complete", "asset_count", *_SS)
    fleet_keys += ("utilization_percent", "delta_percentage_points", "active_assets")
    fleet_keys += ("idle_assets", "reservation_lines")
    fleet_months = [
        {key: m[key] for key in fleet_keys}
        for m in _month_rows(months, fleet_buckets, fleet_buckets)
    ]

    def rollup(key: str, table: str, only: Opt) -> list[Row]:
        if only:
            codes = [only]
        else:
            query = f"SELECT code FROM {table} ORDER BY code"  # noqa: S608
            codes = [str(r["code"]) for r in store.fetch_all(query)]
        result: list[Row] = []
        for code in codes:
            members = [entry for entry in scope if entry[key] == code]
            sums = scoped.utilization_sums(members)
            row: Row = {key: code, "asset_count": len(members), **sums}
            row.update(
                utilization_percent=_shown(_pct(sums["booked_seconds"], sums["exposure_seconds"]))
            )
            monthly = [
                scoped.utilization_sums([e["months"][i] for e in members])
                for i in range(len(months))
            ]
            percents = [_shown(_pct(m["booked_seconds"], m["exposure_seconds"])) for m in monthly]
            row.update(monthly_utilization_percent=percents)
            result.append(row)
        return result

    head: Row = {"asset_count": len(scope), "excluded_retired_or_lost": excl_retired}
    head.update(excluded_not_in_service=excl_future)
    best = scope[0]["asset_code"] if scope else None
    worst = scope[-1]["asset_code"] if scope else None
    summary = scoped.utilization_totals(
        head, len(months), scoped.utilization_sums(scope), scope, best, worst, "asset"
    )
    report: Row = {"starts_at": _fmt(start), "ends_at": _fmt(end), "depot_code": df}
    u = report.update
    u(category_code=cf, assets=scope[:cap] if cap is not None else scope)
    u(fleet_months=fleet_months, by_depot=rollup("depot_code", "depots", df))
    u(by_category=rollup("category_code", "categories", cf), totals=summary)
    return report, entries


@support.trend_report("depot_code", "category_code", "limit")
def monthly_utilization_trend_report(call: TrendCall) -> Row:
    args = (call.store, call.starts_at, call.ends_at, call.depot_code, call.category_code)
    report, _ = _asset_build(*args, call.limit)
    result: Row = report
    return result


def asset_monthly_utilization(store: Store, asset_code: str, starts_at: At, ends_at: At) -> Row:
    code = require_code(asset_code, field="asset_code")
    report, entries = _asset_build(store, starts_at, ends_at)
    for entry in entries:
        if entry["asset_code"] == code:
            return {**entry, "starts_at": report["starts_at"], "ends_at": report["ends_at"]}
    if store.fetch_one("SELECT created_at FROM assets WHERE code = ?", (code,)) is None:
        raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    raise ValidationError("asset was not in service in the window", code="bad_time")


monthly_utilization_trend_rows = scoped.utilization_rows_fn("asset")


def _scoped(store: Store, starts_at: At, ends_at: At, scope: str, *rest: Any) -> Any:
    wanted_code, narrow_code, limit = rest
    start, end, cap = scoped.utilization_monthly_window(starts_at, ends_at, limit)
    entries_key = "categories" if scope == "category" else "depots"
    narrow_table = "depots" if scope == "category" else "categories"
    code_key = f"{scope}_code"
    narrow_key = "depot_code" if scope == "category" else "category_code"
    wanted = _reg(store, entries_key, wanted_code, field=code_key) if wanted_code else None
    narrow = _reg(store, narrow_table, narrow_code, field=narrow_key) if narrow_code else None
    months = support.calendar_months(start, end)
    if scope == "category":
        register_query = "SELECT code, name FROM categories ORDER BY code"
    else:
        register_query = "SELECT code, name, active FROM depots ORDER BY code"
    kwargs: Row = dict(register_query=register_query, group_field=code_key)
    kwargs.update(filter_field=narrow_key, filter_value=narrow, rentable=RENTABLE)
    kwargs.update(blank_month=_blank, seen_field="depot_code" if scope == "category" else None)
    cohort = _cohort(store, start, end, months, **kwargs)
    register, bk, fb, counts, seen, excl_r, excl_f, scoped_n = cohort
    fleet_months = _month_rows(months, fb, fb)

    def head(row: Any, code: str) -> Row:
        e: Row = {code_key: code, "name": row["name"]}
        if scope == "depot":
            e.update(active=bool(row["active"]))
        e.update(asset_count=counts[code])
        if scope == "category":
            e.update(depot_count=len(seen[code]))
        return e

    def extra(row: Any, code: str) -> tuple[tuple[str, bool], ...]:
        return (("inactive_depot", not row["active"]),) if scope == "depot" else ()

    entries, exact = _entries(register, months, fb, bk, counts, head=head, extra_checks=extra)
    ranked = scoped.utilization_ranked(entries, exact, code_key)
    rated = [entry for entry in ranked if exact[entry[code_key]] is not None]
    selected, truncated = _select(ranked, code_key=code_key, wanted=wanted, limit=cap)
    head_totals: Row = {f"{scope}_count": len(register), "asset_count": scoped_n}
    head_totals.update(excluded_retired_or_lost=excl_r, excluded_not_in_service=excl_f)
    best = rated[0][code_key] if rated else None
    worst = rated[-1][code_key] if rated else None
    totals = scoped.utilization_totals(
        head_totals, len(months), scoped.utilization_sums(fleet_months), entries, best, worst, scope
    )
    report: Row = {"starts_at": _fmt(start), "ends_at": _fmt(end), code_key: wanted}
    report.update({narrow_key: narrow, entries_key: selected, f"{scope}_count": len(selected)})
    report.update(truncated=truncated, fleet_months=fleet_months, totals=totals)
    return report, ranked


@support.trend_report("category_code", "depot_code", "limit")
def category_utilization_trend_report(call: TrendCall) -> Row:
    args = (call.store, call.starts_at, call.ends_at, "category", call.category_code)
    report, _ = _scoped(*args, call.depot_code, call.limit)
    result: Row = report
    return result


@support.trend_report("depot_code", "category_code", "limit")
def depot_utilization_trend_report(call: TrendCall) -> Row:
    args = (call.store, call.starts_at, call.ends_at, "depot", call.depot_code)
    report, _ = _scoped(*args, call.category_code, call.limit)
    result: Row = report
    return result


def _scoped_single(
    store: Store, scope: str, value: str, starts_at: At, ends_at: At, narrow: Opt
) -> Row:
    code = require_code(value, field=f"{scope}_code")
    report, ranked = _scoped(store, starts_at, ends_at, scope, None, narrow, None)
    entries_key = "categories" if scope == "category" else "depots"
    kwargs = dict(message=f"no {scope} with code {code!r}", error_code=f"{scope}_not_found")
    entry = _pick({entries_key: ranked}, entries_key, f"{scope}_code", code, **kwargs)
    return scoped.single_entry(report, entries_key=entries_key, entry_key=scope, entry=entry)


def category_utilization_trend(
    store: Store, category_code: str, starts_at: At, ends_at: At, *, depot_code: Opt = None
) -> Row:
    return _scoped_single(store, "category", category_code, starts_at, ends_at, depot_code)


def depot_utilization_trend(
    store: Store, depot_code: str, starts_at: At, ends_at: At, *, category_code: Opt = None
) -> Row:
    return _scoped_single(store, "depot", depot_code, starts_at, ends_at, category_code)


category_utilization_trend_rows = scoped.utilization_rows_fn("category")
depot_utilization_trend_rows = scoped.utilization_rows_fn("depot")


def kit_utilization_trend_report(
    store: Store,
    *,
    as_of: At | None = None,
    weeks: int = 8,
    kit_code: Opt = None,
    limit: int | None = None,
) -> Row:
    count = _bw(
        weeks, field="weeks", minimum=1, maximum=52, range_message="weeks must be from 1 to 52"
    )
    cap = None
    if limit is not None:
        cap = _bw(
            limit,
            field="limit",
            minimum=1,
            maximum=1000,
            range_message="limit must be from 1 to 1000",
        )
    anchor = kit_instant(as_of, field="as_of") if as_of is not None else utc_now()
    start, end, starts = scoped.utilization_weekly_window(
        anchor, count, "as_of is too early for the weeks"
    )
    kits, kit_ids = scoped.kit_register(store, kit_code)
    by_kit: dict[int, list[Row]] = {kit_id: [] for kit_id in kit_ids}
    comp_ids: set[int] = set()
    query = (
        "SELECT ki.kit_id AS kit_id, a.id AS asset_id, a.status AS status "
        "FROM kit_items ki JOIN assets a ON a.id = ki.asset_id ORDER BY ki.kit_id, a.code"
    )
    for row in store.fetch_all(query):
        if int(row["kit_id"]) in kit_ids:
            by_kit[int(row["kit_id"])].append(dict(row))
            comp_ids.add(int(row["asset_id"]))
    raw, raw_lines = scoped.utilization_booked_lines(store, start, end, comp_ids)
    booked = {asset_id: _merged(lines) for asset_id, lines in raw.items()}
    entries = [
        scoped.utilization_kit_row(dict(kit), by_kit[int(kit["id"])], booked, raw_lines, starts)
        for kit in kits
    ]
    ranked = _rank(
        [e for e in entries if e["_u"] is not None],
        lambda e: (e["_s"] is None, -(e["_s"] or Fraction(0)), -e["_u"], e["kit_code"]),
    )
    ordered = ranked + [e for e in entries if e["_u"] is None]
    if entries:
        grouped: list[Any] = list(zip(*[e["weeks"] for e in entries], strict=True))
    else:
        grouped = [[] for _ in starts]
    fleet_weeks: list[Row] = []
    fleet_pcts: list[Fraction] = []
    prev = None
    for ws, rows in zip(starts, grouped, strict=True):
        booked_seconds = scoped.utilization_total(rows, "component_booked_seconds")
        fleet_cap = scoped.utilization_total(rows, "component_capacity_seconds")
        fleet, prev = scoped.utilization_week(
            ws, booked_seconds, fleet_cap, prev, fleet_pcts, kit=True
        )
        fleet.update(whole_kit_seconds=scoped.utilization_total(rows, "whole_kit_seconds"))
        fleet.update(partial_seconds=scoped.utilization_total(rows, "partial_seconds"))
        fleet.update(active_kits=sum(r["any_component_seconds"] > 0 for r in rows))
        fleet_weeks.append(fleet)
    total_booked = scoped.utilization_total(entries, "component_booked_seconds")
    total_cap = scoped.utilization_total(entries, "component_capacity_seconds")
    first, last, change, slope, _, _, _ = scoped.utilization_series(fleet_pcts)
    totals: Row = {"kit_count": len(entries), "empty_kit_count": sum(e["empty"] for e in entries)}
    u = totals.update
    u(
        component_slots=scoped.utilization_total(entries, "component_count"),
        distinct_component_assets=len(comp_ids),
    )
    u(component_booked_seconds=total_booked, component_capacity_seconds=total_cap)
    u(utilization_percent=_shown(_pct(total_booked, total_cap)))
    u(whole_kit_seconds=scoped.utilization_total(entries, "whole_kit_seconds"))
    u(
        partial_seconds=scoped.utilization_total(entries, "partial_seconds"),
        first_week_percent=first,
    )
    u(last_week_percent=last, change_percentage_points=change)
    u(slope_percentage_points_per_week=slope)
    bands = ("improving", "stable", "declining", "insufficient_data")
    u({f"{band}_kit_count": sum(e["trend"] == band for e in entries) for band in bands})
    u(
        idle_latest_week_kit_count=sum(
            not e["empty"] and e["weeks"][-1]["any_component_seconds"] == 0 for e in entries
        )
    )
    _drop(ordered, "_s", "_u")
    shown, _truncated = _select(ordered, code_key="kit_code", wanted=None, limit=cap)
    report: Row = {"as_of": _fmt(anchor), "window_start": _fmt(start), "window_end": _fmt(end)}
    report.update(weeks=count, kits=shown, fleet_weeks=fleet_weeks, totals=totals)
    return report


def kit_utilization_trend(
    store: Store, kit_code: str, *, as_of: At | None = None, weeks: int = 8
) -> Row:
    wanted = require_code(kit_code, field="kit_code")
    report = kit_utilization_trend_report(store, as_of=as_of, weeks=weeks)
    kwargs = dict(message=f"no kit with code {wanted!r}", error_code="kit_not_found")
    entry = _pick(report, "kits", "kit_code", wanted, **kwargs)
    head = {k: report[k] for k in ("as_of", "window_start", "window_end")}
    return {**head, "weeks_count": report["weeks"], **entry}


kit_utilization_trend_rows = scoped.utilization_rows_fn("kit")
