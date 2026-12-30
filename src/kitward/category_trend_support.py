"""Shared scaffolding for the per-category monthly trend reports."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, NamedTuple

from kitward.asset_report_support import depot_filter as category_depot_filter
from kitward.errors import NotFoundError, ValidationError
from kitward.scoped_trend_support import category_register as _category_register
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.scoped_trend_support import scoped_report as _scoped_report
from kitward.store import Store, registered_code
from kitward.timeparse import format_instant, require_window
from kitward.trend_support import CohortWindow as _CohortWindow
from kitward.trend_support import Instant as Instant
from kitward.trend_support import (
    checked_limit,
    direction_counts,
    month_segments,
    month_sums,
    named_single,
    option_single_fn,
    rank_entries,
    require_filter,
    require_window_cap,
)
from kitward.validation import require_code


@dataclass(frozen=True)
class CategoryTrendScope:
    """The checked window, filters and register one report reads."""

    start_text: str
    end_text: str
    segments: list[dict[str, Any]]
    categories: list[dict[str, Any]]
    wanted: str | None
    depot: str | None
    limit: int | None
    extra: Any = None


def checked_category_scope(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    category_code: str | None,
    depot_code: str | None,
    limit: int | None,
    moment_fn: Callable[..., datetime],
    before_limit: Callable[[], Any] | None = None,
) -> CategoryTrendScope:
    """Check a category report in its established refusal order.

    Instants and the window come first, then a report-specific value
    such as tax, the row limit, the category and depot filters, and
    finally whether the named category is registered.
    """
    start = moment_fn(starts_at, field="starts_at")
    end = moment_fn(ends_at, field="ends_at")
    if end <= start:
        raise ValidationError("ends_at must be after starts_at", code="bad_window")
    require_window_cap(start, end)
    extra = before_limit() if before_limit is not None else None
    checked = checked_limit(limit)
    wanted = None if category_code is None else require_code(category_code, field="category_code")
    depot = require_filter(store, depot_code, field="depot")
    segments = month_segments(start, end)
    categories = store.fetch_all(
        """
        SELECT c.id, c.code, c.name,
               (SELECT COUNT(*) FROM assets a WHERE a.category_id = c.id) AS asset_count,
               (SELECT COUNT(DISTINCT a.depot_id) FROM assets a
                WHERE a.category_id = c.id) AS depot_count
        FROM categories c ORDER BY c.code
        """
    )
    if wanted is not None and not any(str(row["code"]) == wanted for row in categories):
        raise NotFoundError(f"category {wanted!r} does not exist", code="category_not_found")
    return CategoryTrendScope(
        start_text=format_instant(start),
        end_text=format_instant(end),
        segments=segments,
        categories=categories,
        wanted=wanted,
        depot=depot,
        limit=checked,
        extra=extra,
    )


class CategoryExposureScope(NamedTuple):
    """The checked window and month exposure one report reads."""

    starts: datetime
    ends: datetime
    depot: str | None
    cap: int | None
    segments: list[tuple[int, int, int]]
    month_index: dict[tuple[int, int], int]
    exposure: list[int]
    labels: list[str]


def checked_category_exposure(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None,
    limit: int | None,
    moment_fn: Callable[..., datetime],
    segments_fn: Callable[[datetime, datetime], list[tuple[int, int, int]]],
    depot_fn: Callable[[Store, str | None], str | None] = category_depot_filter,
) -> CategoryExposureScope:
    """Check an exposure report in its established refusal order.

    Instants, the window and its cap come first, then the depot
    filter, then the row limit; months split at UTC month starts.
    """
    starts = moment_fn(starts_at, field="starts_at")
    ends = moment_fn(ends_at, field="ends_at")
    require_window(starts, ends)
    require_window_cap(starts, ends)
    depot = depot_fn(store, depot_code)
    cap = checked_limit(limit)
    segments = segments_fn(starts, ends)
    return CategoryExposureScope(
        starts=starts,
        ends=ends,
        depot=depot,
        cap=cap,
        segments=segments,
        month_index={(year, month): pos for pos, (year, month, _) in enumerate(segments)},
        exposure=[seconds for _, _, seconds in segments],
        labels=[f"{year:04d}-{month:02d}" for year, month, _ in segments],
    )


def registered_category_code(store: Store, category_code: str) -> str:
    """The named category, refused by name when it is not registered."""
    return registered_code(store, "categories", category_code, field="category_code")


def category_at_rank(report: Mapping[str, Any], code: str, **fleet: Any) -> dict[str, Any]:
    """One registered category's entry at fleet rank, fleet figures first."""
    for entry in report["categories"]:
        if entry["category_code"] == code:
            return dict(
                starts_at=report["starts_at"],
                ends_at=report["ends_at"],
                depot_code=report["depot_code"],
                **fleet,
                **entry,
            )
    raise AssertionError("registered category missing from its own report")


def category_trend_rows(
    report: Mapping[str, Any], name: str, keys: Iterable[str]
) -> list[dict[str, Any]]:
    """Flat category-by-month rows; foreign mappings refused ``bad_report``."""
    categories = report.get("categories") if isinstance(report, Mapping) else None
    if not isinstance(categories, list):
        raise ValidationError(f"report is not a category {name} trend report", code="bad_report")
    rows: list[dict[str, Any]] = []
    for entry in categories:
        if (
            not isinstance(entry, Mapping)
            or "category_code" not in entry
            or "direction" not in entry
            or not isinstance(entry.get("months"), list)
        ):
            raise ValidationError(
                f"report is not a category {name} trend report", code="bad_report"
            )
        for month in entry["months"]:
            if not isinstance(month, Mapping) or "label" not in month:
                raise ValidationError(
                    f"report is not a category {name} trend report", code="bad_report"
                )
            row = dict(category_code=entry["category_code"], rank=entry.get("rank"))
            row.update(direction=entry["direction"], label=month["label"])
            row.update({key: month.get(key) for key in keys})
            rows.append(row)
    return rows


def category_flat_rows_fn(
    name: str, keys: str
) -> Callable[[Mapping[str, Any]], list[dict[str, Any]]]:
    """One category report's flat rows function, with its name and keys."""

    def rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
        return category_trend_rows(report, name, keys.split())

    rows.__name__ = f"category_{name}_trend_rows"
    rows.__doc__ = "Flat category-by-month rows for CSV/table rendering."
    return rows


def category_months(
    monthly: Mapping[tuple[Any, str], Mapping[str, Any]],
    category_key: Any,
    segments: list[dict[str, Any]],
    blank_month: Callable[[Mapping[str, Any]], dict[str, Any]],
    *,
    asset_count_default: bool = False,
    defaults: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """One category's zero-filled months, copied from the aggregates."""
    months: list[dict[str, Any]] = []
    for segment in segments:
        month = dict(monthly.get((category_key, str(segment["month"]))) or blank_month(segment))
        if asset_count_default:
            month.setdefault("asset_count", 0)
        for key, value in (defaults or {}).items():
            month.setdefault(key, value)
        months.append(month)
    return months


def category_entry_head(category: Mapping[str, Any]) -> dict[str, Any]:
    """The register head every category entry starts with."""
    return dict(
        category_code=str(category["code"]),
        name=str(category["name"]),
        registered_asset_count=int(category["asset_count"]),
        registered_depot_count=int(category["depot_count"]),
    )


def category_entries(
    scope: CategoryTrendScope,
    monthly: Mapping[tuple[Any, str], Mapping[str, Any]],
    blank_month: Callable[[Mapping[str, Any]], dict[str, Any]],
    sum_keys: Iterable[str],
    *,
    asset_count_default: bool = False,
    extra: Callable[
        [Mapping[str, Any], int, list[dict[str, Any]]],
        tuple[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]],
    ]
    | None = None,
) -> list[dict[str, Any]]:
    """Registered category entries: head, report figures, month sums.

    ``extra`` returns figures before the months, before the summed
    month keys, and after them, preserving each entry's key order.
    """
    entries: list[dict[str, Any]] = []
    for category in scope.categories:
        category_id = int(category["id"])
        months = category_months(
            monthly,
            category_id,
            scope.segments,
            blank_month,
            asset_count_default=asset_count_default,
        )
        before_months, before_sums, after = (
            extra(category, category_id, months) if extra is not None else ({}, {}, {})
        )
        entries.append(
            dict(
                **category_entry_head(category),
                **before_months,
                months=months,
                **before_sums,
                **month_sums(months, sum_keys),
                **after,
            )
        )
    return entries


def category_totals(
    entries: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    ranked: list[dict[str, Any]],
    fleet_months: list[dict[str, Any]],
    sum_keys: Iterable[str],
    outside: Mapping[str, Any],
    window: Mapping[str, Any],
    *,
    active: Callable[[Mapping[str, Any]], bool],
    top_key: str,
    directions: Iterable[str],
    before: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
    unattributed: bool = True,
) -> dict[str, Any]:
    """Totals every per-category trend reports, in established order."""
    return dict(
        category_count=len(entries),
        month_count=len(segments),
        active_category_count=sum(1 for entry in entries if active(entry)),
        top_category=ranked[0]["category_code"] if ranked and ranked[0][top_key] else None,
        **(before or {}),
        **reconciliation_totals(fleet_months, sum_keys, outside, window, unattributed=unattributed),
        **(after or {}),
        direction_counts=direction_counts(entries, directions),
    )


def fleet_category_months(
    entries: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    blank_month: Callable[[Mapping[str, Any]], dict[str, Any]],
    sum_keys: Iterable[str],
    *,
    active: Callable[[Mapping[str, Any]], bool],
    counts: Callable[[int, Mapping[str, Any]], Mapping[str, Any]] | None = None,
    unattributed: Mapping[str, Mapping[str, Any]] | None = None,
    include: Callable[[Mapping[str, Any]], bool] | None = None,
    active_entry: Callable[[Mapping[str, Any], Mapping[str, Any]], bool] | None = None,
) -> list[dict[str, Any]]:
    """Scope months summed over categories, in the reports' key order.

    Summed keys come first, then the report's distinct counts, the
    unattributed cells, and the active-category count last.
    """
    keys = tuple(sum_keys)
    included = entries if include is None else [entry for entry in entries if include(entry)]
    fleet_months: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        fleet = blank_month(segment)
        for key in keys:
            fleet[key] = sum(int(entry["months"][index][key]) for entry in included)
        if counts is not None:
            fleet.update(counts(index, segment))
        if unattributed is not None:
            stray = unattributed[str(segment["month"])]
            fleet.update({f"unattributed_{key}": int(stray[key]) for key in keys})
        fleet["active_category_count"] = sum(
            1
            for entry in included
            if (
                active_entry(entry, entry["months"][index])
                if active_entry is not None
                else active(entry["months"][index])
            )
        )
        fleet_months.append(fleet)
    return fleet_months


def category_report_scaffold(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    category_code: str | None,
    depot_code: str | None,
    limit: int | None,
    moment_fn: Callable[..., datetime],
    aggregates: Callable[..., dict[str, Any]],
    blank_month: Callable[[Mapping[str, Any]], dict[str, Any]],
    sum_keys: Iterable[str],
    active: Callable[[Mapping[str, Any]], bool],
    extra_factory: Callable[..., Any],
    before_limit: Callable[[], Any] | None = None,
    aggregate_extra: bool = False,
    asset_count_default: bool = False,
    counts_factory: Callable[..., Any] | None = None,
) -> tuple[CategoryTrendScope, dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Scope, cohort data, entries and fleet months, in the order
    every category money report used by hand: scope refusals first
    (tax checked before the limit, appended to the aggregate when
    ``aggregate_extra``), entries, then fleet months with the
    unattributed figures. Default fleet counts are distinct scope
    rentals beside summed asset incidences."""

    scope = checked_category_scope(
        store,
        starts_at,
        ends_at,
        category_code=category_code,
        depot_code=depot_code,
        limit=limit,
        moment_fn=moment_fn,
        before_limit=before_limit,
    )
    args = (store, _CohortWindow(scope.start_text, scope.end_text, scope.segments), scope.depot)
    data = aggregates(*args, scope.extra) if aggregate_extra else aggregates(*args)
    entries = category_entries(
        scope,
        data["monthly"],
        blank_month,
        sum_keys,
        asset_count_default=asset_count_default,
        extra=lambda category, category_id, months: extra_factory(
            data, category, category_id, months
        ),
    )
    if counts_factory is not None:
        counts = counts_factory(data, entries)
    else:

        def counts(index: int, segment: Mapping[str, Any]) -> dict[str, Any]:
            rentals = data["scope_rentals_by_month"][str(segment["month"])]
            assets = sum(int(e["months"][index]["asset_count"]) for e in entries)
            return dict(rental_count=len(rentals), asset_count=assets)

    fleet = fleet_category_months(
        entries,
        scope.segments,
        blank_month,
        sum_keys,
        active=active,
        counts=counts,
        unattributed=data["unattributed"],
    )
    return scope, data, entries, fleet


def reconciliation_totals(
    fleet_months: list[dict[str, Any]],
    sum_keys: Iterable[str],
    outside: Mapping[str, Any],
    window: Mapping[str, Any],
    *,
    unattributed: bool = True,
) -> dict[str, Any]:
    """Scope, unattributed, out-of-scope and window totals, in order."""
    keys = tuple(sum_keys)
    return dict(
        **month_sums(fleet_months, keys),
        **(
            {
                f"unattributed_{key}": sum(
                    int(month[f"unattributed_{key}"]) for month in fleet_months
                )
                for key in keys
            }
            if unattributed
            else {}
        ),
        **{f"out_of_scope_{key}": outside[key] for key in keys},
        **{f"window_{key}": window[key] for key in keys},
    )


def finish_category_report(
    scope: CategoryTrendScope,
    ranked: list[dict[str, Any]],
    fleet_months: list[dict[str, Any]],
    totals: dict[str, Any],
    **head: Any,
) -> dict[str, Any]:
    """Select the wanted category, apply the cap and shape the report.

    ``head`` carries the report's own fields after the window, such as
    tax and the category/depot filters, in the caller's order.
    """
    selected = [
        entry for entry in ranked if scope.wanted is None or entry["category_code"] == scope.wanted
    ]
    truncated = scope.limit is not None and len(selected) > scope.limit
    if truncated:
        selected = selected[: scope.limit]
    return dict(
        starts_at=scope.start_text,
        ends_at=scope.end_text,
        **head,
        months=scope.segments,
        fleet_months=fleet_months,
        categories=selected,
        category_count=len(selected),
        truncated=truncated,
        totals=totals,
    )


def ranked_categories(
    entries: list[dict[str, Any]], key: Callable[[dict[str, Any]], Any]
) -> list[dict[str, Any]]:
    """Category entries in rank order, each stamped with its rank."""
    return rank_entries(entries, key)


def single_category(report: Mapping[str, Any], **head: Any) -> dict[str, Any]:
    """The one listed category at fleet rank, with fleet figures."""
    return dict(
        starts_at=report["starts_at"],
        ends_at=report["ends_at"],
        **head,
        category=report["categories"][0],
        fleet_months=report["fleet_months"],
        totals=report["totals"],
    )


def category_trend_single(
    report_fn: Callable[..., dict[str, Any]],
    store: Store,
    category_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    head_keys: Iterable[str] = (),
    **report_kwargs: Any,
) -> dict[str, Any]:
    """Run one category trend report for a named category at rank.

    Reports without a depot filter never see ``depot_code``: it is
    only passed when a depot was actually named.
    """
    if depot_code is not None:
        report_kwargs["depot_code"] = depot_code
    report = report_fn(store, starts_at, ends_at, **report_kwargs, category_code=category_code)
    return single_category(report, **{key: report[key] for key in head_keys})


def category_trend_single_fn(
    report_fn: Callable[..., dict[str, Any]],
    *,
    depot: bool = False,
    option: tuple[str, int] | None = None,
) -> Callable[..., dict[str, Any]]:
    """One-category reader bound to its report; ``depot`` allows the depot
    filter, ``option`` is the report's single keyword (name, default),
    echoed in the head beside the entry."""
    return option_single_fn(
        category_trend_single,
        report_fn,
        option=option,
        doc="One category's entry at fleet rank, with fleet months and totals.",
        depot=depot,
    )


def rate_category_single_fn(
    report_fn: Callable[..., dict[str, Any]],
    fleet_key: str,
    total_key: str,
    *extra: tuple[str, str],
) -> Callable[..., dict[str, Any]]:
    """One-category rate reader bound to its report and fleet total."""

    def single(
        store: Store,
        category_code: str,
        starts_at: Instant,
        ends_at: Instant,
        *,
        depot_code: str | None = None,
    ) -> dict[str, Any]:
        code = registered_category_code(store, category_code)
        report = report_fn(store, starts_at, ends_at, depot_code=depot_code)
        fleet = {fleet_key: report["totals"][total_key]}
        fleet.update({key: report["totals"][total] for key, total in extra})
        return category_at_rank(report, code, **fleet)

    return named_single(single, report_fn, "One category's rate trend, keeping its fleet rank.")


def category_code_lines(
    store: Store, starts: datetime, ends: datetime
) -> dict[int, list[dict[str, Any]]]:
    """Lines of reservations created in the window, grouped by reservation.

    Each line row carries its asset, category and depot codes; the
    caller sorts into house split order (depot code, then asset code).
    """
    lines = store.fetch_all(
        "SELECT lines.reservation_id AS reservation_id, assets.code AS asset_code, "
        "categories.code AS category_code, depots.code AS depot_code "
        "FROM reservation_lines AS lines "
        "JOIN assets ON assets.id = lines.asset_id "
        "JOIN categories ON categories.id = assets.category_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "WHERE lines.reservation_id IN "
        "(SELECT id FROM reservations WHERE created_at >= ? AND created_at < ?)",
        (format_instant(starts), format_instant(ends)),
    )
    grouped: dict[int, list[dict[str, Any]]] = {}
    for line in lines:
        grouped.setdefault(int(line["reservation_id"]), []).append(line)
    return grouped


def category_reservation_lines(
    store: Store, reservation_subquery: str, params: tuple[Any, ...]
) -> dict[int, list[tuple[int, int, str, str]]]:
    """Reservation lines for the subquery's reservations, grouped by
    reservation in house split order (depot code, then asset code);
    each line is (asset_id, category_id, depot_code, asset status).
    The subquery is an internal literal from the calling report,
    never user input; its values stay bound parameters."""
    grouped: dict[int, list[tuple[int, int, str, str]]] = {}
    for row in store.fetch_all(
        "SELECT rl.reservation_id, rl.asset_id, a.category_id, a.status, "  # noqa: S608
        "d.code AS depot_code FROM reservation_lines rl "
        "JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id "
        f"WHERE rl.reservation_id IN ({reservation_subquery}) "
        "ORDER BY rl.reservation_id, d.code, a.code",
        params,
    ):
        line = (
            int(row["asset_id"]),
            int(row["category_id"]),
            str(row["depot_code"]),
            str(row["status"]),
        )
        grouped.setdefault(int(row["reservation_id"]), []).append(line)
    return grouped


def stamp_category_seen(
    monthly: dict[tuple[int, str], dict[str, Any]],
    seen: dict[tuple[int, str], dict[str, set[int]]],
    unattributed: dict[str, dict[str, Any]],
    stray: dict[str, dict[str, set[int]]],
) -> None:
    """Distinct rental/customer/asset counts onto the monthly cells,
    and the line-less rental/customer counts onto unattributed."""
    for key, cell_seen in seen.items():
        for name in ("rental", "customer", "asset"):
            monthly[key][f"{name}_count"] = len(cell_seen[name])
    for month, month_stray in stray.items():
        unattributed[month]["rental_count"] = len(month_stray["rental"])
        unattributed[month]["customer_count"] = len(month_stray["customer"])


def category_money_open(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    category_code: str | None,
    depot_code: str | None,
    limit: int | None,
    aggregates: Callable[..., dict[str, Any]],
    moment_fn: Callable[..., datetime],
) -> tuple[
    int | None,
    str | None,
    str | None,
    str,
    str,
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, Any],
]:
    """One category money report's opening, in its refusal order.

    The window and code shape first, then the depot filter, the
    category register and whether the named category is registered;
    the report's own cohort aggregates load last. Each report keeps
    its measurement, decoration, reasons and totals.
    """
    _start, _end, checked_limit, wanted, start_text, end_text, segments = _report_window(
        starts_at, ends_at, limit, category_code, field="category_code", moment_fn=moment_fn
    )
    depot = require_filter(store, depot_code, field="depot")
    categories = _category_register(store)
    _require_known_code(
        categories, wanted, message=f"category {wanted!r} does not exist", code="category_not_found"
    )
    data = aggregates(store, _CohortWindow(start_text, end_text, segments), depot)
    return checked_limit, wanted, depot, start_text, end_text, segments, categories, data


def category_entry_months(
    monthly: Mapping[tuple[Any, str], dict[str, Any]],
    key: Any,
    segments: Iterable[Mapping[str, Any]],
    blank_month: Callable[[Mapping[str, Any]], dict[str, Any]],
) -> list[dict[str, Any]]:
    """One entry's zero-filled months, copied out of the cohort map."""
    return [
        dict(monthly.get((key, str(segment["month"]))) or blank_month(segment))
        for segment in segments
    ]


def category_money_close(
    ranked: list[dict[str, Any]],
    wanted: str | None,
    checked_limit: int | None,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    fleet_months: list[dict[str, Any]],
    totals: dict[str, Any],
    depot: str | None,
    head: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The finished category money report envelope, keys in order."""
    return _scoped_report(
        ranked,
        code_key="category_code",
        wanted=wanted,
        limit=checked_limit,
        window=(start_text, end_text),
        months=(segments, fleet_months),
        totals=totals,
        head=dict(category_code=wanted, depot_code=depot) if head is None else head,
        entries_key="categories",
    )
