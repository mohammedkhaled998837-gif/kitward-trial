"""One depot trend report shape, bound by a small spec.

The depot balance, charge, deposit, discount, insurance and warranty
trends all open the same way -- window checks, filter checks, depot
register, cohort aggregates, one entry per depot, fleet months -- and
close with the same envelope. The profit and revenue trends share the
allocation shape below them, and invoice and tax the scoped-money one.
Each report supplies only what differs:
how its cohort loads, how one entry is shaped, and how entries are
decorated, ranked and totalled. Refusal order is the reports' own:
the window first, then the depot filter (in the window for the money
reports, as a register filter for insurance and warranty), then the
category, then the register and the unknown-depot refusal.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_revenue_trend import _require_filter
from kitward.category_demand_trend import _checked_limit
from kitward.depot_booking_trend_entry import fleet_shapes as _fleet_shapes
from kitward.errors import NotFoundError, ValidationError
from kitward.scoped_trend_support import cohort_fleet_months as _cohort_fleet_months
from kitward.scoped_trend_support import complete_flags as _complete_flags
from kitward.scoped_trend_support import depot_register as _depot_register
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import filled_month
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import kind_fields as _kind_fields
from kitward.scoped_trend_support import kind_totals as _kind_totals
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import month_head as _month_head
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import require_category_code as _require_category_code
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_money_single as _money_single
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_report as _scoped_report
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import select_entries as _select_entries
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import CohortWindow as _CohortWindow
from kitward.trend_support import Instant as Instant
from kitward.validation import require_code

# (store, window, category) -> (cohort data, entry extra)
Load = Callable[[Store, tuple[Any, ...], "str | None"], tuple[dict[str, Any], Any]]
# (register row, entity id, months, cohort data, entry extra) -> entry
Entry = Callable[
    [Mapping[str, Any], Any, list[dict[str, Any]], dict[str, Any], Any], dict[str, Any]
]
# (entries, fleet months, cohort data, segments) -> (ranked, totals)
Finish = Callable[
    [list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]],
    tuple[list[dict[str, Any]], dict[str, Any]],
]


def depot_trend_report_fn(
    *,
    name: str,
    doc: str,
    blank_month: Callable[..., dict[str, Any]],
    sum_keys: tuple[str, ...],
    count_keys: tuple[str, ...],
    fleet_kwargs: Mapping[str, Any] | None = None,
    load: Load,
    entry: Entry,
    finish: Finish,
    rows_key: str,
    defaults: tuple[str, ...] = (),
    id_key: str = "id",
    depot_filter: bool = False,
    money_single: bool = False,
    rows_fn: Callable[..., Any] | None = None,
) -> tuple[Callable[..., dict[str, Any]], Callable[..., dict[str, Any]], Callable[..., Any]]:
    """Bind one depot trend report, its single reader and its rows.

    ``depot_filter`` reports (insurance, warranty) check the depot as
    a register filter after the window; the money reports check it
    inside the window and refuse an unknown depot by name.
    """
    fleet_months_fn = _scoped_fleet_months_fn(
        blank_month, sum_keys, "depot", count_keys, **(fleet_kwargs or {})
    )

    def report(
        store: Store,
        starts_at: Instant,
        ends_at: Instant,
        *,
        depot_code: str | None = None,
        category_code: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        if depot_filter:
            win = _report_window(starts_at, ends_at, limit, moment_fn=_checked_moment)
            wanted = _require_filter(store, depot_code, field="depot")
        else:
            win = _report_window(
                starts_at, ends_at, limit, depot_code, field="depot_code", moment_fn=_checked_moment
            )
            wanted = win[3]
        category = _require_filter(store, category_code, field="category")
        depots = _depot_register(store, "asset_count")
        if not depot_filter:
            _require_known_code(
                depots, wanted, message=f"depot {wanted!r} does not exist", code="depot_not_found"
            )
        segments = win[6]
        data, extra = load(store, win, category)
        entries = [
            entry(row, entity_id, months, data, extra)
            for row, entity_id, months in _entity_month_rows(
                depots, data, segments, blank_month, defaults, id_key=id_key
            )
        ]
        fleet_months = fleet_months_fn(entries, data, segments)
        ranked, totals = finish(entries, fleet_months, data, segments)
        return _trend_report(
            ranked,
            "depot",
            win,
            fleet_months,
            totals,
            head=dict(depot_code=wanted, category_code=category),
            wanted=wanted if depot_filter else None,
        )

    report.__name__ = name
    report.__qualname__ = name
    report.__doc__ = doc
    if money_single:

        def single(
            store: Store, depot_code: str, starts_at: Instant, ends_at: Instant
        ) -> dict[str, Any]:
            """One depot's entry at fleet rank, with fleet months and totals."""
            return _money_single(report, store, starts_at, ends_at, depot_code)

    else:
        single = _scoped_single_fn(report, "depot", "depot_code")
    rows = rows_fn if rows_fn is not None else _scoped_money_rows_fn("depot", rows_key, name)
    return report, single, rows


# Rate reports (cancellation, damage, late, maintenance): the same
# opening -- rate window, category check, limit, cohort, fleet
# months, depot register, entries, exact finish -- and the same
# envelope; each report supplies its cohort, entries, month row and
# totals. Context keys for the totals callback: entries, cohort,
# fleet_trend, depots, shapes, segments, complete, direction_counts,
# fastest, worst.
RateContext = dict[str, Any]


def depot_rate_report_fn(
    *,
    name: str,
    doc: str,
    blank: Callable[[], dict[str, Any]],
    cohort_fn: Callable[..., dict[str, Any]],
    extra_fn: Callable[..., Any] | None,
    fleet_kwargs: Mapping[str, Any],
    trend_fn: Callable[..., dict[str, Any]],
    entries_fn: Callable[..., list[dict[str, Any]]],
    event_key: str | None,
    directions: Any,
    head_extra: Mapping[str, Any],
    month_fn: Callable[..., dict[str, Any]],
    totals_fn: Callable[[RateContext], dict[str, Any]],
    single_map: Mapping[str, str],
    rows_message: str,
    rows_keys: tuple[str, ...],
    slope_key: str = "_exact_slope",
) -> tuple[Callable[..., dict[str, Any]], Callable[..., dict[str, Any]], Callable[..., Any]]:
    """Bind one depot rate-trend report, its single reader and rows."""

    def report(
        store: Store,
        starts_at: Instant,
        ends_at: Instant,
        *,
        category_code: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
        category = require_code(category_code, field="category_code") if category_code else None
        _require_category_code(store, category)
        cap = _checked_limit(limit)
        cohort = cohort_fn(store, starts, ends, category, month_index)
        extra = extra_fn(store, ends, category) if extra_fn is not None else None
        fleet_months = _cohort_fleet_months(
            blank,
            cohort.values(),
            [{"year": y, "month": m, "seconds": s} for y, m, s in segments],
            **fleet_kwargs,
        )
        fleet_trend = trend_fn(fleet_months, labels)
        depots = _depot_register(store, "fleet")
        shapes = _fleet_shapes(
            depots,
            unattributed="unattributed" in cohort
            or (isinstance(extra, Mapping) and "unattributed" in extra),
        )
        entries = entries_fn(
            depots, shapes, cohort, extra, labels, fleet_trend, fleet_months, segments
        )
        if event_key is None:
            fastest, worst = _finish_exact(entries, slope_key=slope_key)
        else:
            fastest, worst = _finish_exact(
                entries,
                slope_key=slope_key,
                rate_key="_exact_rate",
                event_key=event_key,
                eligible=lambda e: e["depot_code"] != "unattributed",
            )
        direction_counts = _direction_counts(entries, directions)
        complete = _complete_flags(segments)
        return {
            "starts_at": format_instant(starts),
            "ends_at": format_instant(ends),
            "category_code": category,
            **head_extra,
            "months": [
                {
                    **_month_head(year, month, labels, exposure, pos, complete[pos]),
                    **month_fn(pos, fleet_months[pos]),
                }
                for pos, (year, month, _) in enumerate(segments)
            ],
            "depots": _select_entries(entries, code_key="depot_code", wanted=None, limit=cap)[0],
            "totals": totals_fn(
                dict(
                    entries=entries,
                    cohort=cohort,
                    fleet_trend=fleet_trend,
                    depots=depots,
                    shapes=shapes,
                    segments=segments,
                    complete=complete,
                    direction_counts=direction_counts,
                    fastest=fastest,
                    worst=worst,
                )
            ),
        }

    report.__name__ = name
    report.__qualname__ = name
    report.__doc__ = doc
    single = _rate_single_fn(report, dict(single_map), head=("category_code",), pick=True)
    rows = _scoped_rows_fn("depot", rows_message, rows_keys)
    return report, single, rows


def rate_totals_tail(
    ctx: RateContext,
    *,
    with_key: str,
    with_count: int,
    unattributed_key: str | None,
    unattributed_value: Any,
    slope_name: str,
    highest_name: str,
    highest_value: Any,
    active_from_shapes: bool = False,
) -> dict[str, Any]:
    """The shared closing totals of a depot rate report, in order."""
    depots, shapes, fastest = ctx["depots"], ctx["shapes"], ctx["fastest"]
    tail: dict[str, Any] = dict(
        months_touched=len(ctx["segments"]),
        complete_months=sum(ctx["complete"]),
        depots=len(depots),
        active_depots=sum(1 for row in (shapes if active_from_shapes else depots) if row["active"]),
        **{with_key: with_count},
    )
    if unattributed_key is not None:
        tail[unattributed_key] = unattributed_value
    tail.update(
        fleet_direction=ctx["fleet_trend"]["direction"],
        **{slope_name: ctx["fleet_trend"][slope_name.removeprefix("fleet_")]},
        direction_counts=ctx["direction_counts"],
        fastest_worsening_depot=str(fastest["depot_code"]) if fastest else None,
        **{highest_name: highest_value},
    )
    return tail


# Allocation reports (profit, revenue): charges split across rental
# lines into per-depot monthly buckets, an unattributed row when a
# charge has no lines, share-of-fleet and half-window movement on the
# headline figure. Each report supplies its allocations, blank month,
# keys and the extra month/entry/fleet fields, in its own key order.
def depot_allocation_report_fn(
    *,
    name: str,
    doc: str,
    moment: Callable[..., Any],
    checked_limit: Callable[..., Any],
    month_segments: Callable[..., Any],
    percent: Callable[..., Any],
    allocations: Callable[..., Any],
    blank_month: Callable[..., dict[str, Any]],
    fill_keys: tuple[str, ...],
    entry_sum_keys: tuple[str, ...],
    totals_sum_keys: tuple[str, ...],
    kinds: tuple[str, ...],
    unattributed: str,
    walk: Callable[..., Any],
    trend: Callable[..., Any],
    reasons: Callable[..., Any],
    directions: Any,
    headline_key: str,
    share_key: str,
    entry_share_key: str,
    first_half_key: str,
    second_half_key: str,
    month_extra: Callable[[dict[str, Any], dict[str, Any]], None],
    entry_before_share: Callable[[dict[str, Any]], None] | None = None,
    entry_after_halves: Callable[[dict[str, Any]], None] | None = None,
    fleet_extra: Callable[[dict[str, Any]], None] | None = None,
    active_month: Callable[[Mapping[str, Any]], Any],
    active_entry: Callable[[Mapping[str, Any]], Any],
    rank_key: Callable[[Mapping[str, Any]], Any],
    unattributed_total_key: str,
    top_skip_unattributed: bool = False,
    rows_options: Mapping[str, Any],
) -> tuple[Callable[..., dict[str, Any]], Callable[..., dict[str, Any]], Callable[..., Any]]:
    """Bind one depot allocation-trend report, its single reader and rows."""

    def report(
        store: Store,
        starts_at: Instant,
        ends_at: Instant,
        *,
        depot_code: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        start, end = moment(starts_at, field="starts_at"), moment(ends_at, field="ends_at")
        if end <= start or end - start > timedelta(days=3660):
            raise ValidationError("window must be positive and within ten years", code="bad_window")
        checked = checked_limit(limit)
        wanted = None if depot_code is None else require_code(depot_code, field="depot_code")
        start_text, end_text = format_instant(start), format_instant(end)
        segments = month_segments(start, end)
        depots = store.fetch_all("SELECT code, name, active FROM depots ORDER BY code")
        monthly, fleet = allocations(store, start_text, end_text)
        has_unattributed = any(code == unattributed for code, _ in monthly)
        if wanted is not None and not (
            any(str(row["code"]) == wanted for row in depots)
            or (wanted == unattributed and has_unattributed)
        ):
            raise NotFoundError(f"depot {wanted!r} does not exist", code="depot_not_found")

        def filled(segment: Mapping[str, Any], bucket: dict[str, Any] | None) -> dict[str, Any]:
            return filled_month(blank_month, fill_keys, segment, bucket)

        fleet_months = [filled(segment, fleet.get(str(segment["month"]))) for segment in segments]
        roster = [(str(r["code"]), str(r["name"]), bool(r["active"])) for r in depots]
        if has_unattributed:
            roster.append((unattributed, "Unattributed", False))
        entries: list[dict[str, Any]] = []
        for code, entry_name, active in roster:
            months: list[dict[str, Any]] = []
            kind_totals = {kind: 0 for kind in kinds}
            charge_ids: set[int] = set()
            rental_ids: set[int] = set()
            for segment in segments:
                bucket = monthly.get((code, str(segment["month"])))
                if bucket is not None:
                    for kind in kinds:
                        kind_totals[kind] += int(bucket[f"{kind}_cents"])
                    charge_ids |= bucket["charge_ids"]
                    rental_ids |= bucket["rental_ids"]
                months.append(filled(segment, bucket))
            entries.append(
                {
                    "depot_code": code,
                    "name": entry_name,
                    "active": active,
                    "months": months,
                    **_month_sums(months, entry_sum_keys),
                    "charge_count": len(charge_ids),
                    "rental_count": len(rental_ids),
                    **_kind_fields(kind_totals, kinds, "cents"),
                }
            )

        total_headline = sum(int(entry[headline_key]) for entry in entries)
        half = len(segments) // 2
        fleet_first = sum(int(m[headline_key]) for m in fleet_months[:half])
        fleet_second = sum(int(m[headline_key]) for m in fleet_months[half:])
        for entry in entries:
            walk(entry["months"])
            for index, month in enumerate(entry["months"]):
                month[share_key] = percent(
                    int(month[headline_key]), int(fleet_months[index][headline_key])
                )
                month_extra(month, fleet_months[index])
            entry.update(trend(entry["months"]))
            if entry_before_share is not None:
                entry_before_share(entry)
            entry[entry_share_key] = percent(int(entry[headline_key]), total_headline)
            first_share = percent(int(entry[first_half_key] or 0), fleet_first)
            second_share = percent(int(entry[second_half_key]), fleet_second)
            entry["first_half_share_percent"] = first_share if half else None
            entry["second_half_share_percent"] = second_share
            entry["share_change_points"] = (
                None
                if not half or first_share is None or second_share is None
                else round(second_share - first_share, 2)
            )
            if entry_after_halves is not None:
                entry_after_halves(entry)
            entry["reasons"] = reasons(entry)

        walk(fleet_months)
        for index, fleet_month in enumerate(fleet_months):
            if fleet_extra is not None:
                fleet_extra(fleet_month)
            fleet_month["active_depot_count"] = sum(
                1
                for entry in entries
                if entry["depot_code"] != unattributed and active_month(entry["months"][index])
            )

        ranked = _rank_entries(entries, rank_key)
        totals = {
            "depot_count": len(depots),
            "entry_count": len(entries),
            "active_depot_count": sum(
                1 for e in entries if e["depot_code"] != unattributed and active_entry(e)
            ),
            "month_count": len(segments),
            **_month_sums(fleet_months, totals_sum_keys),
            **_kind_totals(entries, kinds, "cents"),
            unattributed_total_key: sum(
                int(e[headline_key]) for e in entries if e["depot_code"] == unattributed
            ),
            "direction_counts": _direction_counts(entries, directions),
            "top_depot": (
                next((e["depot_code"] for e in ranked if e["depot_code"] != unattributed), None)
                if top_skip_unattributed
                else ranked[0]["depot_code"]
                if ranked
                else None
            ),
        }
        return _scoped_report(
            ranked,
            code_key="depot_code",
            wanted=wanted,
            limit=checked,
            window=(start_text, end_text),
            months=(segments, fleet_months),
            totals=totals,
        )

    report.__name__ = name
    report.__qualname__ = name
    report.__doc__ = doc
    single = _scoped_single_fn(report, "depot", "depot_code")
    rows = _scoped_rows_fn("depot", f"report did not come from {name}", **dict(rows_options))
    return report, single, rows


def decorate_money_entries(
    entries: list[dict[str, Any]],
    fleet_months: list[dict[str, Any]],
    *,
    scope_key: str,
    decorate: Callable[..., Any],
    trend: Callable[..., Any],
    entry_fields: Callable[[dict[str, Any], int], None],
    reasons: Callable[..., Any],
) -> None:
    """Decorate money-trend months and entries against the fleet scope."""
    scope_totals = [int(fleet[scope_key]) for fleet in fleet_months]
    grand_total = sum(scope_totals)
    for entry in entries:
        decorate(entry["months"], scope_totals)
        entry.update(trend(entry["months"]))
        entry_fields(entry, grand_total)
        entry["reasons"] = reasons(entry)
    decorate(fleet_months, None)


# Scoped-money reports (invoice, tax): window, tax, filters, register,
# aggregates, one entry per depot, fleet months, decorated entries and
# the scoped envelope. Each report supplies its window refusal order,
# aggregates, entry shape, entry fields and totals.
MoneyContext = dict[str, Any]


def depot_money_trend_fn(
    *,
    name: str,
    doc: str,
    window_fn: Callable[[Instant, Instant], tuple[Any, Any]],
    checked_tax: Callable[..., Any],
    checked_limit: Callable[..., Any],
    month_segments: Callable[..., Any],
    require_filter: Callable[..., Any],
    aggregates: Callable[..., dict[str, Any]],
    blank_month: Callable[..., dict[str, Any]],
    defaults: tuple[str, ...] = (),
    entry_fn: Callable[..., dict[str, Any]],
    fleet_months_fn: Callable[..., list[dict[str, Any]]],
    scope_key: str,
    decorate: Callable[..., Any],
    trend: Callable[..., Any],
    entry_fields: Callable[[dict[str, Any], int], None],
    reasons: Callable[..., Any],
    rank_key: Callable[[Mapping[str, Any]], Any],
    totals_fn: Callable[[MoneyContext], dict[str, Any]],
    rows_key: str,
) -> tuple[Callable[..., dict[str, Any]], Callable[..., dict[str, Any]], Callable[..., Any]]:
    """Bind one depot scoped-money trend report, its single reader and rows."""

    def report(
        store: Store,
        starts_at: Instant,
        ends_at: Instant,
        *,
        tax_percent: int = 0,
        depot_code: str | None = None,
        category_code: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        start, end = window_fn(starts_at, ends_at)
        checked_tax_value = checked_tax(tax_percent)
        checked = checked_limit(limit)
        wanted = None if depot_code is None else require_code(depot_code, field="depot_code")
        category = require_filter(store, category_code, field="category")
        start_text, end_text = format_instant(start), format_instant(end)
        segments = month_segments(start, end)
        depots = _depot_register(store, "asset_count")
        _require_known_code(
            depots, wanted, message=f"depot {wanted!r} does not exist", code="depot_not_found"
        )
        data = aggregates(
            store, _CohortWindow(start_text, end_text, segments), category, checked_tax_value
        )
        entries = [
            entry_fn(depot, depot_id, months, data)
            for depot, depot_id, months in _entity_month_rows(
                depots, data, segments, blank_month, defaults
            )
        ]
        fleet_months = fleet_months_fn(entries, data, segments)
        decorate_money_entries(
            entries,
            fleet_months,
            scope_key=scope_key,
            decorate=decorate,
            trend=trend,
            entry_fields=entry_fields,
            reasons=reasons,
        )
        ranked = _rank_entries(entries, rank_key)
        totals = totals_fn(
            dict(
                entries=entries,
                ranked=ranked,
                segments=segments,
                fleet_months=fleet_months,
                data=data,
                checked_tax=checked_tax_value,
                direction_counts=_money_direction_counts(entries),
            )
        )
        return _scoped_report(
            ranked,
            code_key="depot_code",
            wanted=wanted,
            limit=checked,
            window=(start_text, end_text),
            months=(segments, fleet_months),
            totals=totals,
            head=dict(tax_percent=checked_tax_value, depot_code=wanted, category_code=category),
        )

    report.__name__ = name
    report.__qualname__ = name
    report.__doc__ = doc
    single = _scoped_single_fn(report, "depot", "depot_code", extra_keys=("tax_percent",))
    rows = _scoped_money_rows_fn("depot", rows_key, name)
    return report, single, rows
