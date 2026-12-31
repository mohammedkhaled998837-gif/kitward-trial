"""Revenue metric: monthly billed revenue, every scope."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from fractions import Fraction
from typing import Any, cast

from kitward import scoped_trend_support as sc
from kitward import trend_support as ts
from kitward.asset_report_support import CHARGE_KINDS as KINDS
from kitward.asset_report_support import UNATTRIBUTED
from kitward.category_trend_support import category_money_close as cat_close
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend import report as calc
from kitward.trend.revenue_customer import customer_revenue_core_report
from kitward.trend.scopes import MetricCells, asset_scope
from kitward.trend.sources import read_charges
from kitward.validation import require_code

ASK = ("gross_revenue_cents", "credits_cents", "net_revenue_cents", "charge_count")
SK = sc.REVENUE_SUM_KEYS
DIRS = ts.UTILIZATION_DIRECTIONS
pct, per, rounded = ts.percent, sc.per_unit, ts.rounded
rows_fn, single_fn = sc.scoped_rows_fn, sc.scoped_single_fn
Keys = tuple[str, ...]


def _rows(
    scope: str, source: str, period: Any = None, message: str | None = None, **options: Any
) -> Any:
    options.setdefault("required_period_keys", ("month", "net_cents"))
    text = message or f"report did not come from {source}"
    return rows_fn(scope, text, period, required_entry_keys=(f"{scope}_code",), **options)


def _mtrend(streak: str, volatility: str, percent: Any, half: bool = False) -> Any:
    keys = "streak_mode", "volatility_mode", "momentum_percent", "half_detail"
    vals = streak, volatility, percent, half
    return sc.money_trend_fn("net", "charge_count", **cast(Any, dict(zip(keys, vals, strict=True))))


def _top(code: Any, share: Any, hhi: Any) -> dict[str, Any]:
    return dict(top_gross_customer=code, top_gross_share_percent=share, gross_hhi=hhi)


def _avgs(obj: dict[str, Any], net: int) -> None:
    names = "average_net_per_rental_cents", "average_net_per_charge_cents"
    for name, key in zip(names, ("rental_count", "charge_count"), strict=True):
        obj[name] = per(net, int(obj[key]))


def _cpct(change: int | None, previous: int | None) -> float | None:
    if change is None or not previous:
        return None
    return rounded(Fraction(change * 100, abs(previous)))


_ab = ts.blank_month_fn(ASK, ("rental_count",))
_sb = sc.scoped_blank_month_fn(SK, ("charge_count", "rental_count"))


def _asset_add(cell: dict[str, Any], _kind: str, share: int) -> None:
    ts.add_revenue_share(cell, share)


_acells = MetricCells(_ab, _asset_add, ASK, KINDS)
_AT_KEYS = "value_key", "count_key", "label", "annualised_key"
_AT_VALS = "net_revenue_cents", "charge_count", "net", "annualised_run_rate_cents"
_atrend = ts.series_trend_fn(**dict(zip(_AT_KEYS, _AT_VALS, strict=True)))


_rates = ts.rates_fn("credit_rate_percent=credits_cents/gross_revenue_cents")
_adec = calc.decorate_series("net_revenue_cents", "net", _rates)


def _heavy(e: Mapping[str, Any]) -> tuple[tuple[bool, str], ...]:
    gross = int(e["gross_revenue_cents"])
    return ((gross > 0 and int(e["credits_cents"]) * 10 > gross, "credits_heavy"),)


_areas = ts.money_reasons_fn(
    ("charge_count", None, "declining_revenue", "no_revenue"), _heavy, "revenue_after_retirement"
)


def _asset_aggregates(store: Store, cohort: ts.CohortWindow, scope_ids: set[int]) -> dict[str, Any]:
    data = asset_scope(store, cohort, scope_ids, _acells)
    for cell in (*data["monthly"].values(), *data["unattributed"].values()):
        cell.pop("customer_count", None)
    return data


_ascaf = ts.asset_scaffold_fn(
    "replacement_cents", _asset_aggregates, _ab, ASK, "charge_count", ts.trend_extra_fn(kinds=KINDS)
)
_DERIVED = (
    ("share_of_scope_net_percent", "%", "net_revenue_cents", None),
    ("credit_rate_percent", "%", "credits_cents", "gross_revenue_cents"),
    ("rental_share_percent", "%", "rental_cents", "net_revenue_cents"),
    ("net_per_rental_cents", "/", "net_revenue_cents", "rental_count"),
    ("net_per_charge_cents", "/", "net_revenue_cents", "charge_count"),
)
_AREP_ARGS = _ascaf, ASK, "net_revenue_cents", (_adec, _atrend, _areas), _DERIVED
_arep = ts.derived_money_report_fn(
    *_AREP_ARGS,
    rank_keys=("net_revenue_cents", "gross_revenue_cents"),
    active_key="charge_count",
    after=lambda d, e: dict(window_rental_count=d["window_rental_count"]),
)


@ts.trend_report("depot_code", "category_code", "limit")
def asset_revenue_trend_report(call: ts.TrendCall) -> dict[str, Any]:
    """Monthly revenue trend per asset; read-only. Bad instants, reversed/empty
    or >10-year windows and unknown filters refused; ``limit`` caps the list."""
    args = call.store, call.starts_at, call.ends_at, call.depot_code, call.category_code
    return _arep(*args, call.limit)


asset_revenue_trend = ts.asset_trend_single_fn(asset_revenue_trend_report)
asset_revenue_trend_rows = ts.asset_trend_rows_fn("net_revenue_cents", "asset_revenue_trend_report")


_walk = sc.money_walk_fn("net", ts.change_percent)
_dtrend = _mtrend("trailing", "float", ts.change_percent, half=True)
_EXTRA = {"first_active_month", "last_active_month", "intercept_cents", "growth_streak_months"}
_EXTRA.add("decline_streak_months")
_catreas = sc.revenue_reasons_fn(
    "empty_category", lambda e: not e["asset_count"] and e["category_code"] != UNATTRIBUTED
)
_depreas = sc.revenue_reasons_fn(
    "inactive_depot", lambda e: not e["active"] and e["depot_code"] != UNATTRIBUTED
)
_LINES_QUERY = (
    "SELECT rl.reservation_id AS reservation_id, cat.code AS category_code, d.code AS depot_code "
    "FROM reservation_lines rl JOIN (SELECT DISTINCT rt.reservation_id AS reservation_id "
    "FROM charges c JOIN rentals rt ON rt.id = c.rental_id "
    "WHERE c.created_at >= ? AND c.created_at < ?) wc ON wc.reservation_id = rl.reservation_id "
    "JOIN assets a ON a.id = rl.asset_id JOIN categories cat ON cat.id = a.category_id "
    "JOIN depots d ON d.id = a.depot_id ORDER BY d.code, a.code"
)
_REGISTER_QUERY = {
    "category": "SELECT cat.code AS code, cat.name AS name, COUNT(a.id) AS asset_count "
    "FROM categories cat LEFT JOIN assets a ON a.category_id = cat.id "
    "GROUP BY cat.id ORDER BY cat.code",
    "depot": "SELECT code, name, active FROM depots ORDER BY code",
}


def _cf(cell: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(
        credit_rate_percent=pct(int(cell["credits_cents"]), int(cell["gross_revenue_cents"]))
    )
    out["friction_share_percent"] = pct(int(cell["friction_cents"]), int(cell["net_cents"]))
    return out


def _sm(e: Mapping[str, Any], first_total: int, second_total: int, half: int) -> dict[str, Any]:
    first = pct(int(e["first_half_net_cents"] or 0), first_total)
    second = pct(int(e["second_half_net_cents"]), second_total)
    change = None if not half or first is None or second is None else round(second - first, 2)
    return dict(
        first_half_share_percent=first if half else None,
        second_half_share_percent=second,
        share_change_points=change,
    )


def _allocation_report(call: ts.TrendCall, scope: str) -> dict[str, Any]:
    start = sc.scoped_moment(call.starts_at, field="starts_at")
    end = sc.scoped_moment(call.ends_at, field="ends_at")
    if end <= start or end - start > timedelta(days=3660):
        raise ValidationError("window must be positive and within ten years", code="bad_window")
    checked_limit = ts.checked_limit(call.limit)
    raw = call.category_code if scope == "category" else call.depot_code
    wanted = None if raw is None else require_code(raw, field=f"{scope}_code")
    start_text, end_text = format_instant(start), format_instant(end)
    segments = ts.month_segments(start, end)
    register = call.store.fetch_all(_REGISTER_QUERY[scope])
    monthly, fleet = sc.revenue_allocations(
        call.store, start_text, end_text, _LINES_QUERY, f"{scope}_code"
    )
    has_unattributed = any(code == UNATTRIBUTED for code, _ in monthly)
    known = any(str(row["code"]) == wanted for row in register)
    if wanted is not None and not (known or (wanted == UNATTRIBUTED and has_unattributed)):
        raise NotFoundError(f"{scope} {wanted!r} does not exist", code=f"{scope}_not_found")
    extra_key = "asset_count" if scope == "category" else "active"

    def filled(segment: Mapping[str, Any], bucket: dict[str, Any] | None) -> dict[str, Any]:
        return sc.filled_month(_sb, SK, segment, bucket)

    fleet_months = [filled(seg, fleet.get(str(seg["month"]))) for seg in segments]
    roster = [(str(r["code"]), str(r["name"]), r[extra_key]) for r in register]
    if has_unattributed:
        roster.append((UNATTRIBUTED, "Unattributed", 0 if scope == "category" else False))
    entries: list[dict[str, Any]] = []
    for code, name, extra in roster:
        buckets = [monthly.get((code, str(seg["month"]))) for seg in segments]
        months = [filled(seg, bucket) for seg, bucket in zip(segments, buckets, strict=True)]
        present = [bucket for bucket in buckets if bucket is not None]
        counts = {
            f"{k}_count": len(set().union(*(b[f"{k}_ids"] for b in present))) if present else 0
            for k in ("charge", "rental")
        }
        kinds = {f"{k}_cents": sum(int(b[f"{k}_cents"]) for b in present) for k in KINDS}
        head: dict[str, Any] = {f"{scope}_code": code, "name": name}
        head[extra_key] = int(extra) if scope == "category" else bool(extra)
        head["months"] = months
        entries.append({**head, **sc.month_sums(months, SK), **counts, **kinds})
    total_net = sum(int(e["net_cents"]) for e in entries)
    half = len(segments) // 2
    fleet_first = sum(int(m["net_cents"]) for m in fleet_months[:half])
    fleet_second = sum(int(m["net_cents"]) for m in fleet_months[half:])
    for e in entries:
        _walk(e["months"])
        for index, month in enumerate(e["months"]):
            fleet_net = int(fleet_months[index]["net_cents"])
            month["share_of_fleet_net_percent"] = pct(int(month["net_cents"]), fleet_net)
            month.update(_cf(month))
        trend = _dtrend(e["months"])
        e.update({k: v for k, v in trend.items() if scope == "depot" or k not in _EXTRA})
        e["net_share_percent"] = pct(int(e["net_cents"]), total_net)
        if scope == "category":
            assets = int(e["asset_count"])
            e["net_per_asset_cents"] = (
                None if not assets else rounded(Fraction(int(e["net_cents"]), assets))
            )
        e.update(_sm(e, fleet_first, fleet_second, half))
        e.update(_cf(e))
        e["reasons"] = (_catreas if scope == "category" else _depreas)(e)
    _walk(fleet_months)
    for index, fm in enumerate(fleet_months):
        active = [e for e in entries if e[f"{scope}_code"] != UNATTRIBUTED]
        fm[f"active_{scope}_count"] = sum(1 for e in active if e["months"][index]["charge_count"])
    ranked = calc.rank_by(entries, ("net_cents", "gross_revenue_cents"), f"{scope}_code")
    named = [e for e in entries if e[f"{scope}_code"] != UNATTRIBUTED]
    t: dict[str, Any] = {f"{scope}_count": len(register), "entry_count": len(entries)}
    t[f"active_{scope}_count"] = sum(1 for e in named if e["charge_count"])
    t["month_count"] = len(segments)
    t.update(sc.month_sums(fleet_months, (*SK, "charge_count")))
    t.update(sc.kind_totals(entries, KINDS, "cents"))
    t["unattributed_net_cents"] = sum(int(e["net_cents"]) for e in entries if e not in named)
    t["direction_counts"] = sc.direction_counts(entries, DIRS)
    t[f"top_{scope}"] = ranked[0][f"{scope}_code"] if ranked else None
    if scope == "category":
        args = ranked, wanted, checked_limit, start_text, end_text, segments, fleet_months, t, None
        return cat_close(*args, head={})
    return sc.scoped_report(
        ranked,
        code_key="depot_code",
        wanted=wanted,
        limit=checked_limit,
        window=(start_text, end_text),
        months=(segments, fleet_months),
        totals=t,
    )


@ts.trend_report("category_code", "limit")
def category_revenue_trend_report(call: ts.TrendCall) -> dict[str, Any]:
    """Monthly revenue trend per category; read-only. Fractional, naive
    or offset-less instants and reversed/empty/over-ten-year windows are
    refused. ``category_code`` lists only that category (unknown is
    ``category_not_found``; ``unattributed`` names the no-line row when
    it exists) at its fleet rank; totals cover every category."""
    return _allocation_report(call, "category")


category_revenue_trend = single_fn(
    category_revenue_trend_report, "category", "category_code", entries_key="categories"
)
category_revenue_trend_rows = _rows(
    "category", "category_revenue_trend_report", entries_key="categories"
)


@ts.trend_report("depot_code", "limit")
def depot_revenue_trend_report(call: ts.TrendCall) -> dict[str, Any]:
    """Monthly revenue trend per depot; read-only.

    Fractional, naive or offset-less instants and reversed, empty or
    over-ten-year windows are refused. ``depot_code`` lists only that
    depot at its fleet rank (unknown ``depot_not_found``;
    ``unattributed`` names the no-line row when it exists); fleet
    months and totals always cover every depot.
    """
    return _allocation_report(call, "depot")


depot_revenue_trend_report.__doc__ = (
    "Monthly revenue trend per depot; read-only.\n\n"
    "        Fractional, naive or offset-less instants and reversed, empty or\n"
    "        over-ten-year windows are refused. ``depot_code`` lists only that\n"
    "        depot at its fleet rank (unknown ``depot_not_found``;\n"
    "        ``unattributed`` names the no-line row when it exists); fleet\n"
    "        months and totals always cover every depot.\n        "
)


depot_revenue_trend = single_fn(depot_revenue_trend_report, "depot", "depot_code")
depot_revenue_trend_rows = _rows("depot", "depot_revenue_trend_report")


def _dcm(months: list[dict[str, Any]]) -> None:
    nets = [int(month["net_cents"]) for month in months]
    for index, month in enumerate(months):
        rolling = sum(nets[index - 2 : index + 1]) if index >= 2 else None
        previous = sum(nets[index - 3 : index]) if index >= 3 else None
        change = None if rolling is None or previous is None else rolling - previous
        percent = _cpct(change, previous)
        month["rolling_3m_net_cents"] = rolling
        month["rolling_3m_average_cents"] = per(rolling or 0, 3) if rolling is not None else None
        _avgs(month, nets[index])
        month.update(rolling_3m_change_cents=change, rolling_3m_change_percent=percent)


def _conc(gross_by_code: Mapping[str, int]) -> tuple[str | None, float | None, float | None]:
    total = sum(gross_by_code.values())
    if total <= 0:
        return None, None, None
    code, gross = min(gross_by_code.items(), key=lambda item: (-item[1], item[0]))
    squares = sum(value * value for value in gross_by_code.values())
    hhi = rounded(Fraction(10000 * squares, total * total))
    return code, pct(gross, total), hhi


_custreas = sc.revenue_reasons_fn("blocked_customer", lambda e: bool(e["blocked"]))


@ts.trend_report("customer_code", "limit")
def revenue_trend_report(call: ts.TrendCall) -> dict[str, Any]:
    """Monthly billed-revenue trend per customer; read-only.

    Fractional, naive or offset-less instants, reversed or empty
    windows, and windows over ten years are refused. A customer
    filter lists only that customer at its fleet rank; fleet months
    and totals always cover every registered customer.
    """
    checked_limit = ts.checked_limit(call.limit)
    wanted = (
        None
        if call.customer_code is None
        else require_code(call.customer_code, field="customer_code")
    )
    report = customer_revenue_core_report(call.store, call.starts_at, call.ends_at)
    entries: list[dict[str, Any]] = report["customers"]
    sc.require_known_code(
        entries,
        wanted,
        message=f"customer {wanted!r} does not exist",
        code="customer_not_found",
        key="customer_code",
    )
    fleet_months: list[dict[str, Any]] = report["fleet_months"]
    half = len(fleet_months) // 2
    fleet_first = sum(int(m["net_cents"]) for m in fleet_months[:half])
    fleet_second = sum(int(m["net_cents"]) for m in fleet_months[half:])
    gross_total = int(report["totals"]["gross_revenue_cents"])
    for e in entries:
        _dcm(e["months"])
        rolling = e["months"][-1]["rolling_3m_net_cents"] if e["months"] else None
        nets = [int(month["net_cents"]) for month in e["months"]]
        prior = sum(nets[-6:-3]) if len(nets) >= 6 else None
        change = None if rolling is None or prior is None else int(rolling) - prior
        percent = _cpct(change, prior)
        e["latest_rolling_3m_net_cents"] = rolling
        e["latest_rolling_3m_average_cents"] = per(int(rolling), 3) if rolling is not None else None
        e["annualised_run_rate_cents"] = None if rolling is None else int(rolling) * 4
        e.update(
            prior_quarter_net_cents=prior,
            quarter_change_cents=change,
            quarter_change_percent=percent,
        )
        e["gross_share_percent"] = pct(int(e["gross_revenue_cents"]), gross_total)
        e["core_share_percent"] = pct(int(e["core_cents"]), int(e["net_cents"]))
        e.update(_sm(e, fleet_first, fleet_second, half))
        _avgs(e, int(e["net_cents"]))
        e["reasons"] = _custreas(e)
    _dcm(fleet_months)
    for index, fm in enumerate(fleet_months):
        gross = {
            str(e["customer_code"]): int(e["months"][index]["gross_revenue_cents"]) for e in entries
        }
        top_code, top_share, hhi = _conc(gross)
        active = int(fm["active_customer_count"])
        fm["average_net_per_active_customer_cents"] = per(int(fm["net_cents"]), active)
        fm["active_customer_share_percent"] = pct(active, len(entries))
        fm.update(_top(sc.chosen_customer_name(top_code, wanted), top_share, hhi))
    top_gross, top_share, gross_hhi = _conc(
        {str(e["customer_code"]): int(e["gross_revenue_cents"]) for e in entries}
    )
    fleet_rolling = fleet_months[-1]["rolling_3m_net_cents"] if fleet_months else None
    t = report["totals"]
    t["top_customer"] = sc.chosen_customer_name(
        entries[0]["customer_code"] if entries else None, wanted
    )
    t.update(_top(sc.chosen_customer_name(top_gross, wanted), top_share, gross_hhi))
    t["latest_rolling_3m_net_cents"] = fleet_rolling
    t["annualised_run_rate_cents"] = None if fleet_rolling is None else int(fleet_rolling) * 4
    selected, truncated = sc.select_entries(
        entries, code_key="customer_code", wanted=wanted, limit=checked_limit
    )
    report.update(customers=selected, customer_count=len(selected), truncated=truncated)
    return report


revenue_trend_rows = _rows(
    "customer", "revenue_trend_report", entry_fields=("customer_code", "rank", "direction")
)
customer_revenue_trend = single_fn(revenue_trend_report, "customer", "customer_code")


class _KitMonth(sc.ChargeShareAccumulator):
    charge_kinds = KINDS


_kwalk = sc.money_walk_fn("net", ts.percent)
_ktrend = _mtrend("longest", "decimal", ts.percent)


def _kmr(segment: Mapping[str, Any], acc: _KitMonth) -> dict[str, Any]:
    row = {key: segment[key] for key in ("month", "month_start", "month_end", "complete")}
    row.update(
        gross_cents=acc.gross_cents, credits_cents=acc.credits_cents, net_cents=acc.net_cents
    )
    row["whole_kit_net_cents"] = acc.whole_kit_net_cents
    row["partial_net_cents"] = acc.net_cents - acc.whole_kit_net_cents
    row["whole_kit_share_percent"] = pct(acc.whole_kit_net_cents, acc.net_cents)
    row.update(charge_count=len(acc.charge_ids), rental_count=len(acc.rental_ids))
    row.update(whole_kit_rentals=len(acc.whole_rental_ids))
    row["partial_rentals"] = len(acc.rental_ids - acc.whole_rental_ids)
    row.update(sc.kind_fields(acc.by_kind, KINDS, "cents"))
    return row


def _kentry(
    kit: Mapping[str, Any],
    components: list[dict[str, Any]],
    monthly: dict[str, _KitMonth],
    segments: list[dict[str, Any]],
) -> dict[str, Any]:
    months = [_kmr(seg, monthly[str(seg["month"])]) for seg in segments]
    _kwalk(months)
    trend = _ktrend(months)
    sums = sc.month_sums(months, ("gross_cents", "credits_cents", "whole_kit_net_cents"))
    gross, credits, whole = sums["gross_cents"], sums["credits_cents"], sums["whole_kit_net_cents"]
    net = gross - credits
    ids = {
        name: set().union(*(getattr(acc, name) for acc in monthly.values()))
        for name in ("rental_ids", "whole_rental_ids", "charge_ids")
    }
    count = len(components)
    unrentable = any(c["status"] in ("retired", "lost") for c in components)
    flags = dict(empty=count == 0, has_unrentable_component=unrentable)
    flags["declining"] = trend["direction"] == "declining"
    flags["no_revenue"] = bool(count) and net <= 0
    flags["never_hired_whole"] = bool(count and ids["rental_ids"] and not ids["whole_rental_ids"])
    flags["mostly_partial"] = bool(count) and net - whole > whole and net > 0
    flags["silent_latest_month"] = bool(count and months and not months[-1]["charge_count"])
    e: dict[str, Any] = dict(kit_code=kit["code"], kit_name=kit["name"], rank=None)
    e.update(component_count=count, empty=count == 0, has_unrentable_component=unrentable)
    e.update(gross_revenue_cents=gross, credits_cents=credits, net_revenue_cents=net)
    e.update(whole_kit_net_cents=whole, partial_net_cents=net - whole)
    e["whole_kit_share_percent"] = pct(whole, net)
    e.update(charge_count=len(ids["charge_ids"]), rental_count=len(ids["rental_ids"]))
    e["whole_kit_rentals"] = len(ids["whole_rental_ids"])
    e["partial_rentals"] = len(ids["rental_ids"] - ids["whole_rental_ids"])
    e.update(flags=[name for name, applies in flags.items() if applies], months=months, **trend)
    e.update(sc.month_sums(months, (f"{kind}_cents" for kind in KINDS)))
    return e


_KIT_FLEET_KEYS: Keys = ("slope_cents_per_month", "direction", "mean_monthly_net_cents")
_KIT_FLEET_KEYS += ("momentum_cents", "volatility_cents", "peak_month", "trough_month")


def _ktot(entries: list[dict[str, Any]], fleet_months: list[dict[str, Any]]) -> dict[str, Any]:
    trend = _ktrend(fleet_months)
    fleet = sc.month_sums(
        fleet_months, ("gross_cents", "credits_cents", "net_cents", "unattributed_net_cents")
    )
    sums = sc.month_sums(
        entries,
        (
            "net_revenue_cents",
            "gross_revenue_cents",
            "credits_cents",
            "whole_kit_net_cents",
            "partial_net_cents",
        ),
    )
    t: dict[str, Any] = dict(
        kit_count=len(entries), empty_kit_count=sum(1 for e in entries if e["empty"])
    )
    t["component_slots"] = sum(int(e["component_count"]) for e in entries)
    t.update({f"{d}_count": sum(1 for e in entries if e["direction"] == d) for d in DIRS})
    t.update({f"window_{key}": fleet[key] for key in ("gross_cents", "credits_cents", "net_cents")})
    t["unattributed_net_cents"] = fleet["unattributed_net_cents"]
    t.update(
        kit_attributed_net_cents=sums["net_revenue_cents"],
        kit_gross_cents=sums["gross_revenue_cents"],
    )
    t.update(
        kit_credits_cents=sums["credits_cents"], whole_kit_net_cents=sums["whole_kit_net_cents"]
    )
    t["partial_net_cents"] = sums["partial_net_cents"]
    t.update({f"fleet_{key}": trend[key] for key in _KIT_FLEET_KEYS})
    t["whole_kit_share_percent"] = pct(t["whole_kit_net_cents"], t["kit_attributed_net_cents"])
    return t


@ts.trend_report("kit_code", "limit")
def kit_revenue_trend_report(call: ts.TrendCall) -> dict[str, Any]:
    """Ranked monthly kit revenue trend; read-only.

    Kits rank by net, then gross, then code; empty kits unranked
    last. ``limit`` caps the list only, ``kit_code`` narrows to one.
    """
    start, end, checked_limit = ts.checked_window(
        call.starts_at, call.ends_at, call.limit, moment_fn=ts.moment
    )
    start_text, end_text = format_instant(start), format_instant(end)
    segments = sc.scoped_month_segments(start, end, include_seconds=False)
    wanted = None if call.kit_code is None else require_code(call.kit_code, field="kit_code")
    kits, components, kits_of_asset = sc.checked_kit_components(call.store, wanted)
    kits = [kit for kit in kits if wanted is None or kit["code"] == wanted]
    kit_ids = {int(kit["id"]) for kit in kits}
    component_sets = {
        kit_id: {int(c["asset_id"]) for c in components[kit_id]} for kit_id in kit_ids
    }
    names = [str(segment["month"]) for segment in segments]
    monthly = {kit_id: {name: _KitMonth() for name in names} for kit_id in kit_ids}
    fleet = {name: _KitMonth() for name in names}
    for index, charge in enumerate(read_charges(call.store, start_text, end_text)):
        amount = charge.amount_cents
        fleet[charge.month].add_share(amount, amount, charge.kind, index, charge.rental_id, False)
        if not charge.lines:
            fleet[charge.month].unattributed_net_cents += amount
            continue
        share, remainder = ts.split_share(amount, len(charge.lines))
        line_assets = {line.asset_id for line in charge.lines}
        for position, line in enumerate(charge.lines):
            cents = share + (remainder if position == 0 else 0)
            for kit_id in kits_of_asset.get(line.asset_id, []):
                if kit_id in kit_ids:
                    whole = bool(component_sets[kit_id]) and component_sets[kit_id] <= line_assets
                    monthly[kit_id][charge.month].add_share(
                        amount, cents, charge.kind, index, charge.rental_id, whole
                    )
    entries = [
        _kentry(kit, components[int(kit["id"])], monthly[int(kit["id"])], segments) for kit in kits
    ]
    ranked = ts.rank_entries(
        [e for e in entries if not e["empty"]],
        lambda e: (-int(e["net_revenue_cents"]), -int(e["gross_revenue_cents"]), e["kit_code"]),
    )
    ordered = ranked + [e for e in entries if e["empty"]]
    fleet_months = [_kmr(seg, fleet[str(seg["month"])]) for seg in segments]
    for index, row in enumerate(fleet_months):
        kit_months = [e["months"][index] for e in entries]
        attributed = sum(int(m["net_cents"]) for m in kit_months)
        whole_net = sum(int(m["whole_kit_net_cents"]) for m in kit_months)
        row["unattributed_net_cents"] = fleet[names[index]].unattributed_net_cents
        row.update(
            kit_attributed_net_cents=attributed,
            active_kits=sum(1 for m in kit_months if m["charge_count"]),
        )
        row.update(whole_kit_net_cents=whole_net, partial_net_cents=attributed - whole_net)
        row["whole_kit_share_percent"] = pct(whole_net, attributed)
    _kwalk(fleet_months)
    shown = ordered[:checked_limit] if checked_limit is not None else ordered
    return dict(
        starts_at=start_text,
        ends_at=end_text,
        kits=shown,
        fleet_months=fleet_months,
        totals=_ktot(entries, fleet_months),
    )


kit_revenue_trend = sc.scoped_rate_single_fn(kit_revenue_trend_report, {}, pick=True)
_KIT_ROW_KEYS: Keys = ("month", "month_start", "month_end", "complete", "gross_cents")
_KIT_ROW_KEYS += ("credits_cents", "net_cents", "whole_kit_net_cents", "partial_net_cents")
_KIT_ROW_KEYS += ("whole_kit_share_percent",)
_KIT_ROW_KEYS += ("charge_count", "rental_count", "whole_kit_rentals", "partial_rentals")
_KIT_ROW_KEYS += ("cumulative_net_cents", "change_cents", "change_percent")
_KIT_ROW_KEYS += tuple(f"{kind}_cents" for kind in KINDS)
kit_revenue_trend_rows = _rows(
    "kit",
    "kit_revenue_trend_report",
    _KIT_ROW_KEYS,
    message="report must come from kit_revenue_trend_report",
    entry_fields=("kit_code",),
    required_period_keys=_KIT_ROW_KEYS,
)
