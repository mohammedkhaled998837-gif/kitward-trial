"""Shared report scaffolding for the scoped monthly trend reports.

The customer, depot and kit trend reports differ in what they measure
and how each event is attributed, but the report mechanics around the
measurement are the same: zero-filled entry months read from a cohort
mapping, fleet months summed across entries, ranking with the rank
written back onto each entry, selecting one registered code at its
fleet rank under a row cap, and the one-entry reading of a finished
report. Those mechanics live here once; each report keeps its own
attribution, decoration, reasons and totals.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from functools import partial
from itertools import pairwise
from typing import TYPE_CHECKING, Any, Literal, TypeVar

from kitward import markers
from kitward.errors import NotFoundError, ValidationError
from kitward.store import registered_code
from kitward.timeparse import format_instant, parse_instant, require_window
from kitward.trend_support import MONTH_NAMES as MONTH_NAMES
from kitward.trend_support import aware_moment as _moment
from kitward.trend_support import (
    change_percent,
    checked_window,
    cumulative_change_walk,
    month_segments,
    percent,
    require_window_cap,
    rounded,
    rounded_places,
    trailing_streak,
    trend_rows,
)
from kitward.trend_support import depot_filter as depot_filter
from kitward.trend_support import direction_counts as direction_counts
from kitward.trend_support import merged_intervals as merged_intervals
from kitward.trend_support import month_ints as month_ints
from kitward.trend_support import month_second_segments as _rate_month_segments
from kitward.trend_support import ordered_window as ordered_window
from kitward.trend_support import rank_entries as rank_entries
from kitward.validation import require_code

if TYPE_CHECKING:
    from kitward.store import Store

require_registered_code = registered_code

Entry = dict[str, Any]
Month = dict[str, Any]
Segment = Mapping[str, Any]
GroupKey = TypeVar("GroupKey", bound=Hashable)
Interval = tuple[datetime, datetime]

UTC = timezone.utc
_FRACTIONAL = re.compile(r"\.\d")


def _full_month_seconds(year: int, month: int) -> int:
    start = datetime(year, month, 1, tzinfo=UTC)
    finish = (
        datetime(year + 1, 1, 1, tzinfo=UTC)
        if month == 12
        else datetime(year, month + 1, 1, tzinfo=UTC)
    )
    return int((finish - start).total_seconds())


def per_unit(total: int, count: int) -> float | None:
    """Rounded mean per unit, or None when there are no units."""
    return rounded(Fraction(total, count)) if count else None


def charge_entry_fields(
    entry: dict[str, Any], total_extras: int, *, share_key: str, per_component: bool = False
) -> None:
    """Derived charge figures every scoped charge trend states, in order."""
    gross, net = int(entry["gross_charges_cents"]), int(entry["net_charges_cents"])
    extras = int(entry["extras_cents"])
    entry[share_key] = percent(extras, total_extras)
    entry["credit_rate_percent"] = percent(int(entry["credits_cents"]), gross)
    entry["extras_share_of_net_percent"] = percent(extras, net)
    entry["rental_share_of_net_percent"] = percent(int(entry["rental_cents"]), net)
    rentals, charges = int(entry["rental_count"]), int(entry["charge_count"])
    entry["net_per_rental_cents"] = per_unit(net, rentals)
    entry["extras_per_rental_cents"] = per_unit(extras, rentals)
    entry["net_per_charge_cents"] = per_unit(net, charges)
    entry["charges_per_rental"] = per_unit(charges, rentals)
    if per_component:
        entry["extras_per_component_cents"] = per_unit(extras, int(entry["components"]))


def interval_seconds(intervals: list[Interval]) -> int:
    return sum(int((end - start).total_seconds()) for start, end in intervals)


BlankMonth = Callable[[Segment], Month]
FleetFill = Callable[[Month, int, Segment], None]


def report_window(
    starts_at: datetime | str,
    ends_at: datetime | str,
    limit: int | None,
    code: str | None = None,
    *,
    field: str | None = None,
    moment_fn: Callable[..., datetime] | None = None,
) -> tuple[datetime, datetime, int | None, str | None, str, str, list[Month]]:
    """A report's opening checks, in refusal order.

    The window is checked first (instants, order, ten-year cap, row
    limit), then the optional scope code's shape; the formatted
    bounds and month segments follow for the aggregates. ``field``
    names the code in its refusal and is required with a code.
    """
    if moment_fn is None:
        start, end, checked_limit = checked_window(starts_at, ends_at, limit)
    else:
        start, end, checked_limit = checked_window(starts_at, ends_at, limit, moment_fn=moment_fn)
    wanted = None if code is None else require_code(code, field=field or "code")
    return (
        start,
        end,
        checked_limit,
        wanted,
        format_instant(start),
        format_instant(end),
        month_segments(start, end),
    )


def rate_window(
    starts_at: datetime | str,
    ends_at: datetime | str,
    *,
    moment_fn: Callable[..., datetime] | None = None,
) -> tuple[
    datetime, datetime, list[tuple[int, int, int]], dict[tuple[int, int], int], list[int], list[str]
]:
    """A rate report's window checks and its calendar months.

    Whole-second instants, order and the ten-year cap refuse in that
    order, exactly as each rate report checked them by hand; the
    month segments, index, exposure seconds and labels follow. Scope
    codes and the row limit stay with the caller, whose refusal order
    for those differs by scope. ``moment_fn`` keeps a report on its
    historical instant parser where that differed.
    """
    parse = _moment if moment_fn is None else moment_fn
    starts = parse(starts_at, field="starts_at")
    ends = parse(ends_at, field="ends_at")
    require_window(starts, ends)
    require_window_cap(starts, ends)
    segments = _rate_month_segments(starts, ends)
    month_index, exposure, labels = month_window(segments)
    return starts, ends, segments, month_index, exposure, labels


def kit_entry_head(kit: Mapping[str, Any], members: Sequence[Mapping[str, Any]]) -> Entry:
    """Shared opening fields of a kit trend entry, in report order."""
    return dict(
        kit_code=str(kit["code"]),
        name=str(kit["name"]),
        components=len(members),
        component_codes=[str(member["asset_code"]) for member in members],
        empty=not members,
        unrentable_components=sum(
            1 for member in members if str(member["status"]) in ("retired", "lost")
        ),
    )


def kit_entry_fn(
    *,
    sum_keys: Sequence[str],
    pre_ints: Sequence[tuple[str, str]] = (),
    counts: Sequence[tuple[str, str]] = (),
    whole: tuple[str, str] | None = None,
    mid_ints: Sequence[tuple[str, str]] = (),
    methods: bool = False,
    kinds: tuple[Sequence[str], int] | None = None,
) -> Callable[..., Entry]:
    """One kit trend entry builder; each report passes its field spec.

    Field order is the historical one: head, pre-counts, months, set
    counts, whole/partial sums, opening or method fields, month sums,
    then per-kind charge fields where the report has them.
    """

    def entry(
        kit: Mapping[str, Any],
        kit_id: Any,
        months: list[Entry],
        data: Entry,
        components: Mapping[Any, Sequence[Mapping[str, Any]]],
        _extra: Any,
    ) -> Entry:
        built = dict(kit_entry_head(kit, components[kit_id]))
        for out_key, data_key in pre_ints:
            built[out_key] = int(data[data_key].get(kit_id, 0))
        built["months"] = months
        for out_key, data_key in counts:
            built[out_key] = len(data[data_key].get(kit_id, set()))
        if whole is not None:
            for key in whole:
                built[key] = sum(int(month[key]) for month in months)
        for out_key, data_key in mid_ints:
            built[out_key] = int(data[data_key].get(kit_id, 0))
        if methods:
            built["methods"] = dict(sorted(data["methods"].get(kit_id, {}).items()))
        built.update(month_sums(months, sum_keys))
        if kinds is not None:
            kind_names, cents_from = kinds
            built.update(
                kind_fields(
                    data["kinds"].get(kit_id, dict.fromkeys(kind_names, 0)),
                    kind_names[cents_from:],
                    "cents",
                )
            )
            built.update(
                kind_fields(
                    data["kind_counts"].get(kit_id, dict.fromkeys(kind_names, 0)),
                    kind_names,
                    "charge_count",
                )
            )
        return built

    return entry


def revenue_reasons_fn(
    empty_label: str, empty_check: Callable[[Mapping[str, Any]], bool]
) -> Callable[[Mapping[str, Any]], list[str]]:
    """Deterministic flags beside revenue figures, never instead of them;
    only the empty-scope flag differs between category and depot."""

    def reasons(entry: Mapping[str, Any]) -> list[str]:
        gross, net = int(entry["gross_revenue_cents"]), int(entry["net_cents"])
        share_change = entry["share_change_points"]
        coefficient = entry["coefficient_of_variation_percent"]
        checks = (
            ("declining", entry["direction"] == "declining"),
            ("negative_net", net < 0),
            ("no_revenue", not entry["charge_count"]),
            ("credits_high", gross > 0 and int(entry["credits_cents"]) * 10 > gross),
            ("friction_high", net > 0 and int(entry["friction_cents"]) * 4 > net),
            ("share_falling", share_change is not None and share_change < -5),
            ("volatile", coefficient is not None and coefficient > 50),
            (empty_label, empty_check(entry)),
        )
        return [name for name, flagged in checks if flagged]

    return reasons


def rate_reasons_fn(
    *,
    kit: bool,
    checks: Callable[[Mapping[str, Any], str], Iterable[tuple[bool, str]]],
    tail_key: str,
    tail_label: str,
    depot: bool = False,
) -> Callable[[Mapping[str, Any]], list[str]]:
    """Deterministic flags beside a late/damage rate entry.

    A category with no assets is ``empty`` inside the no-returns flag;
    a kit's empty and unrentable flags always ride at the end, after
    the still-open tail flag both scopes share. A depot's inactive
    flag rides at the head and its no-rentable flag inside no-returns.
    """

    def reasons(entry: Mapping[str, Any]) -> list[str]:
        direction = str(entry["direction"])
        flags: list[str] = []
        if depot and not entry["active"]:
            flags.append("inactive_depot")
        if direction == "no_returns":
            flags.append("no_returns")
            if depot and int(entry["rentable_assets"]) == 0:
                flags.append("no_rentable_assets")
            elif not kit and not depot and int(entry["assets"]) == 0:
                flags.append("empty")
        else:
            flags += [name for applies, name in checks(entry, direction) if applies]
        if int(entry[tail_key]) > 0:
            flags.append(tail_label)
        if kit:
            if entry["empty"]:
                flags.append("empty")
            if int(entry["unrentable_components"]) > 0:
                flags.append("unrentable_component")
        return flags

    return reasons


def depot_register(store: Store, counts: Literal["asset_count", "fleet"]) -> list[Entry]:
    """Depots in code order with their registered asset counts.

    ``asset_count`` rows carry the depot id beside the count for the
    money reports; ``fleet`` rows split the count into fleet and
    rentable assets for the rate reports.
    """
    if counts == "asset_count":
        return store.fetch_all(
            "SELECT d.id, d.code, d.name, d.active, "
            "(SELECT COUNT(*) FROM assets a WHERE a.depot_id = d.id) AS asset_count "
            "FROM depots d ORDER BY d.code"
        )
    return store.fetch_all(
        "SELECT depots.code AS code, depots.name AS name, depots.active AS active, "
        "COUNT(assets.id) AS fleet_assets, "
        "COALESCE(SUM(CASE WHEN assets.status NOT IN ('retired', 'lost') "
        "THEN 1 ELSE 0 END), 0) AS rentable_assets "
        "FROM depots LEFT JOIN assets ON assets.depot_id = depots.id "
        "GROUP BY depots.id ORDER BY depots.code"
    )


def category_register(store: Store) -> list[Entry]:
    """Categories in code order with asset and depot counts."""
    return store.fetch_all(
        """
        SELECT c.id, c.code, c.name,
               (SELECT COUNT(*) FROM assets a WHERE a.category_id = c.id) AS asset_count,
               (SELECT COUNT(DISTINCT a.depot_id) FROM assets a
                WHERE a.category_id = c.id) AS depot_count
        FROM categories c ORDER BY c.code
        """
    )


def category_entry_head(category: Mapping[str, Any]) -> Entry:
    """Shared opening fields of a category trend entry, in report order."""
    return dict(
        category_code=str(category["code"]),
        name=str(category["name"]),
        registered_asset_count=int(category["asset_count"]),
        registered_depot_count=int(category["depot_count"]),
    )


def kit_register(store: Store, kit_code: str | None) -> tuple[list[Entry], set[int]]:
    """Kits in code order, narrowed to one known code when named."""
    kits = store.fetch_all("SELECT id, code, name FROM kits ORDER BY code")
    if kit_code is not None:
        wanted = require_code(kit_code, field="kit_code")
        kits = [row for row in kits if row["code"] == wanted]
        if not kits:
            raise NotFoundError(f"no kit with code {wanted!r}", code="kit_not_found")
    return kits, {int(row["id"]) for row in kits}


def checked_kit_components(
    store: Store, wanted: str | None
) -> tuple[list[Any], dict[int, list[dict[str, Any]]], dict[int, list[int]]]:
    """Kits, components and kits per asset; refuse an unknown kit filter."""
    kits = store.fetch_all("SELECT id, code, name FROM kits ORDER BY code")
    require_known_code(kits, wanted, message=f"no kit with code {wanted!r}", code="kit_not_found")
    components: dict[int, list[dict[str, Any]]] = {int(row["id"]): [] for row in kits}
    kits_of_asset: dict[int, list[int]] = {}
    for row in store.fetch_all(
        "SELECT ki.kit_id AS kit_id, a.id AS asset_id, a.code AS asset_code, "
        "a.status AS status FROM kit_items ki JOIN assets a ON a.id = ki.asset_id "
        "ORDER BY ki.kit_id, a.code"
    ):
        kit_id, asset_id = int(row["kit_id"]), int(row["asset_id"])
        if kit_id in components:
            components[kit_id].append(dict(row))
            kits_of_asset.setdefault(asset_id, []).append(kit_id)
    return kits, components, kits_of_asset


def depot_entry_head(depot: Mapping[str, Any]) -> Entry:
    """Shared opening fields of a depot trend entry, in report order."""
    return dict(
        depot_code=str(depot["code"]),
        name=str(depot["name"]),
        active=bool(depot["active"]),
    )


def customer_entry_head(customer: Mapping[str, Any]) -> Entry:
    """Shared opening fields of a customer trend entry, in report order."""
    return dict(
        customer_code=str(customer["code"]),
        name=str(customer["name"]),
        blocked=bool(customer["blocked"]),
    )


def month_window(
    segments: Sequence[tuple[int, int, int]],
) -> tuple[dict[tuple[int, int], int], list[int], list[str]]:
    """Month index, exposure seconds and labels for calendar segments."""
    return (
        {(year, month): pos for pos, (year, month, _) in enumerate(segments)},
        [seconds for _, _, seconds in segments],
        [f"{year:04d}-{month:02d}" for year, month, _ in segments],
    )


def complete_flags(segments: Sequence[tuple[int, int, int]]) -> list[bool]:
    """Which calendar segments cover their whole month, in order."""
    return [seconds == _full_month_seconds(year, month) for year, month, seconds in segments]


def entry_months(
    monthly: Mapping[tuple[Hashable, str], Month],
    entity_id: Hashable,
    segments: Sequence[Segment],
    blank_month: BlankMonth,
    defaults: Iterable[str] = (),
) -> list[Month]:
    """One entity's months in segment order, zero-filled where silent.

    Cohort cells are copied so decoration never writes back into the
    cohort mapping; ``defaults`` names counters a cell may not carry
    yet, filled with zero only where absent.
    """
    months: list[Month] = []
    for segment in segments:
        month = dict(monthly.get((entity_id, str(segment["month"]))) or blank_month(segment))
        for key in defaults:
            month.setdefault(key, 0)
        months.append(month)
    return months


def entity_month_rows(
    entities: Iterable[Mapping[str, Any]],
    data: Mapping[str, Any],
    segments: Sequence[Segment],
    blank_month: BlankMonth,
    defaults: Iterable[str] = (),
    *,
    id_key: str = "id",
) -> list[tuple[Mapping[str, Any], Any, list[Month]]]:
    """Each entity with its id and zero-filled months, in register order.

    The id is an integer unless ``id_key`` names the code, kept as text.
    """
    monthly: Mapping[tuple[Hashable, str], Month] = data["monthly"]
    rows = []
    for entity in entities:
        entity_id = int(entity[id_key]) if id_key == "id" else str(entity[id_key])
        months = entry_months(monthly, entity_id, segments, blank_month, defaults)
        rows.append((entity, entity_id, months))
    return rows


def scoped_single_fn(
    report_fn: Callable[..., dict[str, Any]],
    scope: str,
    code_key: str,
    extra_keys: Iterable[str] = (),
    entries_key: str | None = None,
) -> Callable[..., dict[str, Any]]:
    """Bind a report's one-entry reader: entry at fleet rank + fleet totals.

    ``entries_key`` names the report's entry list when it is not the
    scope with an ``s`` (categories, say).
    """

    def single(
        store: Store, code: str, starts_at: Any, ends_at: Any, **options: Any
    ) -> dict[str, Any]:
        report = report_fn(store, starts_at, ends_at, **{code_key: code}, **options)
        return single_entry(
            report,
            entries_key=entries_key or f"{scope}s",
            entry_key=scope,
            extra_keys=extra_keys,
        )

    return single


def month_sums(months: Iterable[Mapping[str, Any]], keys: Iterable[str]) -> dict[str, int]:
    """Each named counter summed over the months, as plain integers."""
    rows = list(months)
    return {key: sum(int(month[key]) for month in rows) for key in keys}


def kind_fields(values: Mapping[str, Any], kinds: Iterable[str], suffix: str) -> dict[str, Any]:
    """Per-kind figures spread as ``{kind}_{suffix}`` fields, in kind order."""
    return {f"{kind}_{suffix}": values[kind] for kind in kinds}


def kind_totals(
    entries: Iterable[Mapping[str, Any]], kinds: Iterable[str], suffix: str
) -> dict[str, int]:
    """Per-kind figures summed over the entries, as ``{kind}_{suffix}``."""
    return month_sums(entries, (f"{kind}_{suffix}" for kind in kinds))


def totals_sums(
    fleet_months: Sequence[Mapping[str, Any]],
    keys: Iterable[str],
    *,
    prefixes: Iterable[str] = (),
    prefix_keys: Iterable[str] | None = None,
    between: Mapping[str, Any] | None = None,
    outside: Mapping[str, Any] | None = None,
    window: Mapping[str, Any] | None = None,
    window_keys: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Fleet, beside, between, out-of-scope and window sums, in order.

    ``prefix_keys``/``window_keys`` override the fleet counters for
    the beside and whole-window readings where they differ.
    """
    named = tuple(keys)
    beside = named if prefix_keys is None else tuple(prefix_keys)
    whole = named if window_keys is None else tuple(window_keys)
    return {
        **month_sums(fleet_months, named),
        **{
            f"{prefix}_{key}": sum(int(month[f"{prefix}_{key}"]) for month in fleet_months)
            for prefix in prefixes
            for key in beside
        },
        **(between or {}),
        **({f"out_of_scope_{key}": outside[key] for key in named} if outside else {}),
        **({f"window_{key}": window[key] for key in whole} if window else {}),
    }


def totals_head(
    scope: str,
    entries: Sequence[Entry],
    segments: Sequence[Segment],
    *active_keys: str,
    ranked: Sequence[Entry] | None = None,
    top_key: str | None = None,
    empty: bool = False,
    middle: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Totals head scoped money reports open with, in key order: scope and
    month counts, ``middle`` figures, active count, top code, empty kits."""
    active = sum(1 for entry in entries if any(entry[key] for key in active_keys))
    head: dict[str, Any] = {f"{scope}_count": len(entries), "month_count": len(segments)}
    head.update(middle or {})
    head[f"active_{scope}_count"] = active
    if top_key is not None:
        head[f"top_{scope}"] = ranked[0][f"{scope}_code"] if ranked and ranked[0][top_key] else None
    if empty:
        head["empty_kits"] = sum(1 for entry in entries if entry["empty"])
    return head


def fleet_months(
    entries: Sequence[Entry],
    segments: Sequence[Segment],
    blank_month: BlankMonth,
    sum_keys: Iterable[str],
    fill: FleetFill | None = None,
) -> list[Month]:
    """Fleet months: the named counters summed across every entry.

    ``fill`` adds the report's own fleet-only figures (distinct
    rentals, active counts, unattributed beside-totals) to each fleet
    month after the sums, in segment order.
    """
    keys = tuple(sum_keys)
    fleet: list[Month] = []
    for index, segment in enumerate(segments):
        month = blank_month(segment)
        for key in keys:
            month[key] = sum(int(entry["months"][index][key]) for entry in entries)
        if fill is not None:
            fill(month, index, segment)
        fleet.append(month)
    return fleet


def active_entry_count(entries: Sequence[Entry], index: int, *keys: str) -> int:
    """Entries whose month carries any of the named counters."""
    return sum(1 for entry in entries if any(entry["months"][index][key] for key in keys))


def scope_month_count(data: Mapping[str, Any], field: str, segment: Segment) -> int:
    """Distinct scope members recorded for the segment's month."""
    return len(data[field][str(segment["month"])])


def fill_unattributed_sums(
    fleet: Month,
    data: Mapping[str, Any],
    segment: Segment,
    sum_keys: Iterable[str],
) -> None:
    """Write the unattributed beside-totals onto a fleet month."""
    stray = data["unattributed"][str(segment["month"])]
    fleet.update({f"unattributed_{key}": int(stray[key]) for key in sum_keys})


def fill_beside_sums(
    fleet: Month,
    beside: Mapping[str, Any],
    segment: Segment,
    prefixes: Iterable[str],
    sum_keys: Iterable[str],
    extra_keys: Iterable[str] = (),
) -> None:
    """Write each beside prefix's sums, then its extra counters."""
    keys = tuple(sum_keys)
    extras = tuple(extra_keys)
    for prefix in prefixes:
        month = beside[prefix][str(segment["month"])]
        fleet.update({f"{prefix}_{key}": int(month[key]) for key in keys})
        for key in extras:
            fleet[f"{prefix}_{key}"] = int(month[key])


def beside_distinct_count(distinct: Mapping[str, Any], segment: Segment, key: str) -> int:
    """One distinct beside counter for the segment's month."""
    return int(distinct[str(segment["month"])][key])


def fleet_filler(
    entries: Sequence[Entry],
    data: Mapping[str, Any],
    *,
    active: tuple[str, tuple[str, ...]] | None = None,
    scope_counts: Iterable[tuple[str, str]] = (),
    entry_sum_keys: Iterable[str] = (),
    unattributed_keys: Iterable[str] | None = None,
    beside: Mapping[str, Any] | None = None,
    beside_counts: Iterable[str] = (),
    beside_prefixes: Iterable[str] = (),
    beside_sum_keys: Iterable[str] = (),
    beside_extra_keys: Iterable[str] = (),
    beside_after_counts: Iterable[str] = (),
    pop: tuple[str, str] | None = None,
    active_first: bool = False,
    exclude_entry: tuple[str, str] | None = None,
) -> FleetFill:
    """The fleet-month filler a money trend report declares, in key order.

    Reports name their distinct scope counters, beside totals and the
    active-entry counter; the writing order is the one every report
    already used, so fleet month keys keep their places.
    """
    scopes = tuple(scope_counts)
    entry_sums = tuple(entry_sum_keys)
    beside_count_keys = tuple(beside_counts)
    prefixes = tuple(beside_prefixes)
    beside_sums = tuple(beside_sum_keys)
    beside_extras = tuple(beside_extra_keys)
    after_counts = tuple(beside_after_counts)
    unattributed = None if unattributed_keys is None else tuple(unattributed_keys)

    def fill(fleet: Month, index: int, segment: Segment) -> None:
        def write_active() -> None:
            if active is None:
                return
            out_key, counters = active
            if exclude_entry is None:
                fleet[out_key] = active_entry_count(entries, index, *counters)
            else:
                code_key, excluded = exclude_entry
                fleet[out_key] = sum(
                    1
                    for entry in entries
                    if entry[code_key] != excluded
                    and any(entry["months"][index][key] for key in counters)
                )

        if pop is not None:
            fleet[pop[0]] = fleet.pop(pop[1])
        if active_first:
            write_active()
        for out_key, field in scopes:
            fleet[out_key] = scope_month_count(data, field, segment)
        if beside is not None:
            for key in beside_count_keys:
                fleet[key] = beside_distinct_count(beside["distinct"], segment, key)
        for key in entry_sums:
            fleet[key] = sum(int(entry["months"][index][key]) for entry in entries)
        if unattributed is not None:
            fill_unattributed_sums(fleet, data, segment, unattributed)
        if beside is not None and prefixes:
            fill_beside_sums(fleet, beside, segment, prefixes, beside_sums, beside_extras)
            for key in after_counts:
                fleet[key] = beside_distinct_count(beside["distinct"], segment, key)
        if not active_first:
            write_active()

    return fill


def scoped_fleet_months(
    entries: Sequence[Entry],
    data: Mapping[str, Any],
    segments: Sequence[Segment],
    blank_month: BlankMonth,
    sum_keys: Iterable[str],
    **filler: Any,
) -> list[Month]:
    """Fleet months with the report's declared filler applied: the
    ``fleet_filler`` options pass through by name, key order kept."""
    return fleet_months(
        entries, segments, blank_month, sum_keys, fleet_filler(entries, data, **filler)
    )


def scoped_fleet_months_fn(
    blank_month: BlankMonth,
    sum_keys: Iterable[str],
    scope: str,
    active_keys: Iterable[str] = (),
    bound_extra_keys: Iterable[str] = (),
    **filler: Any,
) -> Callable[..., list[Month]]:
    """Bind a money report's fleet-month filler once, by scope.

    The scope carries the filler every such report already declared:
    customer and depot reports count scope rentals (depot and category
    also sum their assets and fill unattributed sums), kit reports fill beside
    rental/customer counts over the sum keys, and ``active_keys`` names
    the counters behind ``active_<scope>_count``. A report whose
    filler differs states that option outright and it wins, as do
    call-time options; ``extra_sum_keys`` appends to the bound sum
    keys for reports whose extra keys are only known at call time.
    """
    bound_keys = tuple(sum_keys)
    defaults: dict[str, Any] = {}
    if scope in ("customer", "depot", "category"):
        defaults["scope_counts"] = (("rental_count", "scope_rentals_by_month"),)
    if scope in ("depot", "category"):
        defaults["entry_sum_keys"] = ("asset_count",)
        defaults["unattributed_keys"] = bound_keys
    if scope == "kit":
        defaults["beside_counts"] = ("rental_count", "customer_count")
        defaults["beside_sum_keys"] = bound_keys
    if active_keys:
        defaults["active"] = (f"active_{scope}_count", tuple(active_keys))
    bound_filler = {**defaults, **filler}
    bound_extra = tuple(bound_extra_keys)

    def fleet(
        entries: Sequence[Entry],
        data: Mapping[str, Any],
        segments: Sequence[Segment],
        extra_sum_keys: Iterable[str] = (),
        **overrides: Any,
    ) -> list[Month]:
        return scoped_fleet_months(
            entries,
            data,
            segments,
            blank_month,
            (*bound_keys, *bound_extra, *extra_sum_keys),
            **{**bound_filler, **overrides},
        )

    return fleet


def cohort_fleet_months(
    blank: Callable[[], Month],
    cohorts: Iterable[Sequence[Month]],
    segments: Sequence[Segment],
    union_keys: Iterable[str] = (),
    max_keys: Iterable[str] = (),
) -> list[Month]:
    """Fleet months folded from every cohort's months, in cohort order.

    Counters sum across cohorts; the named distinct-set keys union
    instead, and the named peak keys keep the largest cohort value.
    """
    unions, peaks = set(union_keys), set(max_keys)
    fleet = [blank() for _ in segments]
    for months in cohorts:
        for pos, month in enumerate(months):
            for key, value in month.items():
                if key in unions:
                    fleet[pos][key] |= value
                elif key in peaks:
                    fleet[pos][key] = max(int(fleet[pos][key]), int(value))
                else:
                    fleet[pos][key] += value
    return fleet


def scoped_code_filter(
    store: Store, code: str | None, *, table: str, field: str, error: str
) -> str | None:
    """One optional registered code, refused by name when unknown."""
    if code is None:
        return None
    wanted = require_code(code, field=field)
    queries = {
        "customers": "SELECT id FROM customers WHERE code = ?",
        "depots": "SELECT id FROM depots WHERE code = ?",
        "categories": "SELECT id FROM categories WHERE code = ?",
    }
    found = store.fetch_one(queries[table], (wanted,))
    if found is None:
        raise NotFoundError(f"no {field.removesuffix('_code')} with code {wanted!r}", code=error)
    return wanted


def customer_scope_filters(
    store: Store,
    customer_code: str | None,
    depot_code: str | None,
    category_code: str | None,
) -> tuple[str | None, str | None, str | None]:
    """The customer report's three scope codes, refused in that order."""
    return (
        scoped_code_filter(
            store,
            customer_code,
            table="customers",
            field="customer_code",
            error="customer_not_found",
        ),
        scoped_code_filter(
            store, depot_code, table="depots", field="depot_code", error="depot_not_found"
        ),
        scoped_code_filter(
            store,
            category_code,
            table="categories",
            field="category_code",
            error="category_not_found",
        ),
    )


def require_category_code(store: Store, category: str | None) -> None:
    """A stated category code must exist; absence narrows nothing."""
    if (
        category
        and store.fetch_one("SELECT id FROM categories WHERE code = ?", (category,)) is None
    ):
        raise NotFoundError(f"no category with code {category!r}", code="category_not_found")


def select_entries(
    ranked: Sequence[Entry],
    *,
    code_key: str,
    wanted: str | None,
    limit: int | None,
) -> tuple[list[Entry], bool]:
    """The wanted entry at fleet rank, or the ranked list under a cap.

    Returns the selected entries and whether the cap cut the list;
    fleet months and totals are the caller's and never narrow here.
    """
    selected = [entry for entry in ranked if wanted is None or entry[code_key] == wanted]
    truncated = limit is not None and len(selected) > limit
    if truncated:
        selected = selected[:limit]
    return selected, truncated


def month_head(
    year: int,
    month: int,
    labels: Sequence[str],
    exposure: Sequence[int],
    pos: int,
    complete: bool | None = None,
    with_exposure: bool = True,
) -> dict[str, Any]:
    """The shared head of one fleet month, keys in report order."""
    head = dict(
        year=year,
        month=month,
        name=MONTH_NAMES[month - 1],
        label=labels[pos],
    )
    if with_exposure:
        head["exposure_seconds"] = exposure[pos]
    head["complete"] = (
        exposure[pos] == _full_month_seconds(year, month) if complete is None else complete
    )
    return head


def scoped_report(
    ranked: Sequence[Entry],
    *,
    code_key: str,
    wanted: str | None,
    limit: int | None,
    window: tuple[str, str],
    months: tuple[Any, Any],
    totals: Any,
    head: Mapping[str, Any] | None = None,
    entries_key: str | None = None,
) -> dict[str, Any]:
    """The finished report envelope, keys in report order.

    ``window`` is the formatted start/end pair and ``months`` the
    segment/fleet-month pair. ``head`` carries the report's own
    settings (filters, a modelled tax rate) between the window and
    the months, in stated order; selection under the cap happens
    here so the entry count and the truncated flag always describe
    the listed entries, under the code key's plural name (stated
    outright where the plural is not the stem plus ``s``, as
    ``categories``; the count key always follows the stem).
    """
    selected, truncated = select_entries(ranked, code_key=code_key, wanted=wanted, limit=limit)
    stem = code_key.removesuffix("_code")
    entries_key = entries_key or f"{stem}s"
    return dict(
        starts_at=window[0],
        ends_at=window[1],
        **(head or {}),
        months=months[0],
        fleet_months=months[1],
        **{entries_key: selected, f"{stem}_count": len(selected)},
        truncated=truncated,
        totals=totals,
    )


def trend_report(
    ranked: Sequence[Entry],
    scope: str,
    win: tuple[Any, Any, int | None, str | None, str, str, Any],
    fleet_months: Any,
    totals: Any,
    head: Mapping[str, Any] | None = None,
    wanted: str | None = None,
) -> dict[str, Any]:
    """A scoped trend report's envelope from its report window.

    ``win`` is the ``report_window`` result: its checked limit,
    wanted code, formatted bounds and segments close the report
    under the scope's own code key. ``wanted`` overrides the
    window's code where the scope filter is checked separately.
    """
    return scoped_report(
        ranked,
        code_key=f"{scope}_code",
        wanted=win[3] if wanted is None else wanted,
        limit=win[2],
        window=(win[4], win[5]),
        months=(win[6], fleet_months),
        totals=totals,
        head=head,
    )


def renamed_series_trend(
    months: Iterable[Mapping[str, Any]],
    *,
    value_key: str,
    count_key: str,
    rename: str,
    series_trend: Callable[[list[Month]], dict[str, Any]],
) -> dict[str, Any]:
    """Shared series fit over one value/count pair, keys renamed out.

    The fit reads ``extras_cents`` and ``charge_count`` per month; a
    report whose value and activity count are exactly that shape
    adapts its months in and renames ``extras`` in the result keys.
    """
    adapted = [
        dict(month=month["month"], extras_cents=month[value_key], charge_count=month[count_key])
        for month in months
    ]
    return {key.replace("extras", rename): value for key, value in series_trend(adapted).items()}


def renamed_trend_fn(
    value_key: str,
    count_key: str,
    rename: str,
    series_trend: Callable[[list[Month]], dict[str, Any]],
) -> Callable[[list[Month]], dict[str, Any]]:
    """Bind one report's renamed series trend: value, count, rename."""

    def trend(months: list[Month]) -> dict[str, Any]:
        return renamed_series_trend(
            months,
            value_key=value_key,
            count_key=count_key,
            rename=rename,
            series_trend=series_trend,
        )

    return trend


Line = TypeVar("Line")


def split_parts(amount: int, lines: Sequence[Line]) -> Iterator[tuple[int, Line]]:
    """Even per-line parts of an amount, remainder to the first line.

    Truncates toward zero, so a negative amount's remainder carries
    its sign and the parts always sum back to the amount.
    """
    share = abs(amount) // len(lines)
    share = -share if amount < 0 else share
    remainder = amount - share * len(lines)
    for index, line in enumerate(lines):
        yield share + (remainder if index == 0 else 0), line


MONEY_DIRECTIONS = ("growing", "stable", "declining", "insufficient_data")

CHARGE_TREND_SUM_KEYS = (
    "gross_charges_cents",
    "credits_cents",
    "net_charges_cents",
    "rental_cents",
    "extras_cents",
    "charge_count",
    "positive_count",
    "negative_count",
    "zero_count",
)

MAINTENANCE_FLEET_KEYS = ("orders", "done", "cancelled", "done_cost_cents", "downtime_seconds")

MAINTENANCE_TOTAL_KEYS = (
    "scheduled",
    "in_progress",
    "done",
    "cancelled",
    "resolved",
    "open_orders",
    "open_cost_cents",
    "cancelled_cost_cents",
    "downtime_seconds",
    "open_overdue",
)

SEVERE_LATE_DAYS = 8


def money_direction_counts(entries: Iterable[Entry]) -> dict[str, int]:
    """Direction counts for a money trend, every direction named."""
    return direction_counts(entries, MONEY_DIRECTIONS)


def finish_exact(
    entries: list[Entry],
    *,
    slope_key: str,
    rate_key: str | None = None,
    event_key: str | None = None,
    eligible: Callable[[Entry], bool] | None = None,
    drop_keys: Iterable[str] = (),
) -> tuple[Entry | None, Entry | None]:
    """Fastest slope and steepest slope or worst rate, exact keys dropped.

    Ties keep the better fleet rank. ``eligible`` narrows both readings
    (a minimum month count, or excluding the unattributed row); the
    exact values never reach the finished report.
    """
    pool = [entry for entry in entries if eligible is None or eligible(entry)]
    rated = [entry for entry in pool if entry[slope_key] is not None]
    fastest = max(rated, key=lambda e: (e[slope_key], -int(e["rank"])), default=None)
    if rate_key is not None:
        booked = [entry for entry in pool if entry[rate_key] is not None]
        second = max(
            booked,
            key=lambda e: (e[rate_key], int(e[event_key or ""]), -int(e["rank"])),
            default=None,
        )
    else:
        second = min(rated, key=lambda e: (e[slope_key], int(e["rank"])), default=None)
    for entry in entries:
        for key in (slope_key, rate_key, *drop_keys):
            if key is not None:
                del entry[key]
    return fastest, second


def finish_exact_counts(
    entries: list[Entry],
    directions: Iterable[str],
    *,
    slope_key: str,
    rate_key: str | None = None,
    event_key: str | None = None,
    eligible: Callable[[Entry], bool] | None = None,
    drop_keys: Iterable[str] = (),
) -> tuple[Entry | None, Entry | None, dict[str, int]]:
    """``finish_exact`` beside the direction counts every report reads."""
    fastest, second = finish_exact(
        entries,
        slope_key=slope_key,
        rate_key=rate_key,
        event_key=event_key,
        eligible=eligible,
        drop_keys=drop_keys,
    )
    return fastest, second, direction_counts(entries, directions)


def require_known_code(
    rows: Iterable[Mapping[str, Any]],
    wanted: str | None,
    *,
    message: str,
    code: str,
    key: str = "code",
) -> None:
    """Refuse a filter naming no registered row, in the report's words."""
    if wanted is not None and not any(str(row[key]) == wanted for row in rows):
        raise NotFoundError(message, code=code)


def exact_rounded(value: Fraction, places: str = "0.01") -> float:
    """An exact fraction rounded half-up at the presentation edge."""
    return float(
        (Decimal(value.numerator) / Decimal(value.denominator)).quantize(
            Decimal(places), ROUND_HALF_UP
        )
    )


def exact_change_percent(new: Fraction, old: Fraction) -> float | None:
    """Percent change from a positive exact base, else no reading."""
    return exact_rounded((new - old) * 100 / old) if old > 0 else None


def exact_slope(rates: Sequence[Fraction]) -> tuple[Fraction, Fraction]:
    """Exact least-squares slope and intercept against month index."""
    mean_index = Fraction(len(rates) - 1, 2)
    mean_rate = sum(rates, Fraction(0)) / len(rates)
    numerator = sum(
        (Fraction(position) - mean_index) * (rate - mean_rate)
        for position, rate in enumerate(rates)
    )
    denominator = sum((Fraction(position) - mean_index) ** 2 for position in range(len(rates)))
    fitted = numerator / denominator if denominator else Fraction(0)
    return fitted, mean_rate - fitted * mean_index


def money_series_fit(
    values: Sequence[int], active_count: int, up_label: str = "growing"
) -> tuple[Fraction, Fraction, Fraction | None, Fraction | None, str]:
    """Mean, mean absolute, least-squares fit and direction of a series.

    Direction needs two active months; growing or declining means the
    monthly slope clears a twentieth of the mean absolute value. An
    empty series reads zero means and no fit.
    """
    count = len(values)
    mean = Fraction(sum(values), count) if count else Fraction(0)
    mean_absolute = Fraction(sum(abs(value) for value in values), count) if count else Fraction(0)
    slope = intercept = None
    if count >= 2:
        slope, intercept = exact_slope([Fraction(value) for value in values])
    if active_count < 2 or slope is None:
        direction = "insufficient_data"
    elif mean_absolute and slope * 20 > mean_absolute:
        direction = up_label
    elif mean_absolute and slope * 20 < -mean_absolute:
        direction = "declining"
    else:
        direction = "stable"
    return mean, mean_absolute, slope, intercept, direction


def money_month_series(
    months: Iterable[Mapping[str, Any]],
    value_key: str,
    scope_values: Sequence[int] | None = None,
) -> list[tuple[int, int, int | None, int | None, Fraction | None, int | None]]:
    """Per-month value, cumulative, change, previous, trailing, scope.

    ``change`` and ``previous`` are ``None`` in the first month; the
    trailing three-month average is an exact fraction from the third
    month on; ``scope`` is the matching scope total, or ``None``
    when the report has no scope series. Callers format and name the
    figures in their own key order.
    """
    rows: list[tuple[int, int, int | None, int | None, Fraction | None, int | None]] = []
    cumulative = 0
    seen: list[int] = []
    previous: int | None = None
    for index, month in enumerate(months):
        value = int(month[value_key])
        seen.append(value)
        cumulative += value
        trailing = Fraction(sum(seen[-3:]), 3) if len(seen) >= 3 else None
        scope = scope_values[index] if scope_values is not None else None
        change = None if previous is None else value - previous
        rows.append((value, cumulative, change, previous, trailing, scope))
        previous = value
    return rows


def money_month_decoration(
    months: list[Month],
    scope_values: Sequence[int] | None,
    stem: str,
    *,
    share_stem: str | None = None,
    share_value_key: str | None = None,
    share_always: bool = False,
) -> Iterator[tuple[Month, int]]:
    """Write the shared money decoration, yielding each month mid-write.

    Keys derive from ``stem``: ``{stem}_cents`` walked, cumulative,
    change, trailing average and scope share written around the yield
    so a caller adding its own rates in the loop body keeps the
    report's key order. The share is omitted without a scope series
    unless ``share_always`` writes it as ``None``; ``share_stem`` and
    ``share_value_key`` share a different figure than the walked one.
    """
    value_key = f"{stem}_cents"
    series = money_month_series(months, value_key, scope_values)
    for month, (value, cumulative, change, previous, trailing, scope) in zip(
        months, series, strict=True
    ):
        month[f"cumulative_{stem}_cents"] = cumulative
        month["change_cents"] = change
        month["change_percent"] = (
            None if change is None or previous is None else change_percent(change, previous)
        )
        yield month, value
        month[f"trailing_3m_average_{stem}_cents"] = None if trailing is None else rounded(trailing)
        if scope is not None or share_always:
            shared = int(month[share_value_key or value_key])
            month[f"share_of_scope_{share_stem or stem}_percent"] = (
                None if scope is None else percent(shared, scope)
            )


def money_decorate_fn(
    stem: str,
    rates: Sequence[tuple[str, str | None, str | None]],
    *,
    share_stem: str | None = None,
    share_value_key: str | None = None,
    share_always: bool = False,
) -> Callable[[list[Month], Sequence[int] | None], None]:
    """Month decorator: shared money decoration plus the report's rates.

    Each rate is ``(out_key, numerator_key, denominator_key)``; a
    ``None`` key reads the walked ``{stem}_cents`` value. Keys ending
    ``_percent`` take :func:`percent`, the rest :func:`per_unit`.
    Rates are written in the given order, between the change and the
    trailing average, exactly as a hand-written loop body would.
    """

    def decorate(months: list[Month], scope_values: Sequence[int] | None) -> None:
        for month, value in money_month_decoration(
            months,
            scope_values,
            stem,
            share_stem=share_stem,
            share_value_key=share_value_key,
            share_always=share_always,
        ):
            for out_key, numerator_key, denominator_key in rates:
                numerator = value if numerator_key is None else int(month[numerator_key])
                denominator = value if denominator_key is None else int(month[denominator_key])
                month[out_key] = (
                    percent(numerator, denominator)
                    if out_key.endswith("_percent")
                    else per_unit(numerator, denominator)
                )

    return decorate


def series_direction(
    slope_rate: Fraction,
    mean_rate: Fraction,
    months: int,
    total: int,
    *,
    empty_name: str,
) -> str:
    """Direction bands for an exposure-rated monthly series."""
    if total <= 0:
        return empty_name
    if months < 3:
        return "insufficient_data"
    if slope_rate >= mean_rate / 20:
        return "strong_growth"
    if slope_rate >= mean_rate / 100:
        return "growing"
    if slope_rate <= -mean_rate / 20:
        return "strong_decline"
    if slope_rate <= -mean_rate / 100:
        return "declining"
    return "stable"


def activity_streaks(values: Iterable[int]) -> tuple[int, int]:
    """Longest active and silent runs in a monthly count series."""
    best_active = best_silent = active = silent = 0
    for value in values:
        active, silent = (active + 1, 0) if value > 0 else (0, silent + 1)
        best_active, best_silent = max(best_active, active), max(best_silent, silent)
    return best_active, best_silent


def _half_positions(count: int) -> tuple[list[int], list[int]]:
    half = count // 2
    return list(range(half)), list(range(count - half, count))


def _share_over(
    values: Sequence[int], fleet: Sequence[int], positions: Sequence[int]
) -> Fraction | None:
    if sum(fleet[position] for position in positions) <= 0:
        return None
    return pooled_rate(list(fleet), list(values), list(positions))


def _volatility(rates: Sequence[Fraction]) -> tuple[float, float | None]:
    monthly_mean = sum(rates, Fraction(0)) / len(rates) if rates else Fraction(0)
    variance = (
        sum((rate - monthly_mean) ** 2 for rate in rates) / len(rates) if rates else Fraction(0)
    )
    volatility = math.sqrt(float(variance))
    coefficient = round(volatility * 100 / float(monthly_mean), 2) if monthly_mean > 0 else None
    return volatility, coefficient


def _peak_trough(
    rates: Sequence[Fraction], positions: Sequence[int]
) -> tuple[int | None, int | None]:
    if not positions:
        return None, None
    peak = max(positions, key=lambda position: (rates[position], -position))
    trough = min(positions, key=lambda position: (rates[position], position))
    return peak, trough


def demand_trend(
    demand: list[int],
    exposure: list[int],
    fleet_demand: list[int],
    labels: list[str],
    *,
    days_key: str,
) -> dict[str, Any]:
    """Slope, direction, halves, momentum and volatility for demand.

    Demand seconds over exposure seconds is the exposure core at
    scale one; only the presentation keys differ, in the same order
    the report has always emitted them.
    """
    core = exposure_trend_core(
        demand, exposure, fleet_demand, labels, scale=1, empty_name="no_demand"
    )
    total = core.pop("total")
    slope_rate = core.pop("slope_rate")
    return {
        "demand_seconds": total,
        days_key: exact_rounded(Fraction(total, 86400), "0.0001"),
        "mean_rate": core.pop("mean_rate"),
        "slope_rate_per_month": slope_rate,
        **core,
    }


def exposure_trend_core(
    counts: list[int],
    exposure: list[int],
    fleet: list[int],
    labels: list[str],
    *,
    scale: int,
    empty_name: str,
) -> dict[str, Any]:
    """Exact figures behind an exposure-rated booking series.

    The caller names the presentation keys; every figure here is the
    shared reading: slope, direction, halves, share shift, momentum,
    volatility, peak and trough, in exact arithmetic until rounded.
    """
    total = sum(counts)
    rates = [Fraction(count * scale, span) for count, span in zip(counts, exposure, strict=True)]
    mean_rate = Fraction(total * scale, sum(exposure)) if exposure else Fraction(0)
    fitted, intercept = exact_slope(rates) if rates else (Fraction(0), Fraction(0))
    half = len(counts) // 2
    first, second = _half_positions(len(counts))

    def rate_over(positions: list[int]) -> Fraction:
        span = sum(exposure[position] for position in positions)
        if not span:
            return Fraction(0)
        return Fraction(sum(counts[position] for position in positions) * scale, span)

    first_rate, second_rate = rate_over(first), rate_over(second)
    first_share = _share_over(counts, fleet, first)
    second_share = _share_over(counts, fleet, second)
    share_shift = (
        second_share - first_share if first_share is not None and second_share is not None else None
    )
    momentum = None
    if len(counts) >= 6:
        recent = rate_over(list(range(len(counts) - 3, len(counts))))
        prior = rate_over(list(range(len(counts) - 6, len(counts) - 3)))
        momentum = exact_change_percent(recent, prior)
    volatility, coefficient = _volatility(rates)
    peak, trough = _peak_trough(rates, list(range(len(rates))) if total > 0 else [])
    active_streak, silent_streak = activity_streaks(counts)
    return {
        "total": total,
        "mean_rate": exact_rounded(mean_rate, "0.0001"),
        "slope_rate": exact_rounded(fitted, "0.0001"),
        "intercept_rate": exact_rounded(intercept, "0.0001"),
        "slope_percent_of_mean": exact_rounded(fitted * 100 / mean_rate) if mean_rate > 0 else None,
        "direction": series_direction(fitted, mean_rate, len(counts), total, empty_name=empty_name),
        "active_months": sum(1 for count in counts if count > 0),
        "longest_active_streak": active_streak,
        "longest_silent_streak": silent_streak,
        "first_half_rate": exact_rounded(first_rate, "0.0001") if half else None,
        "second_half_rate": exact_rounded(second_rate, "0.0001") if half else None,
        "half_rate_change_percent": exact_change_percent(second_rate, first_rate) if half else None,
        "first_half_share_percent": exact_rounded(first_share) if first_share is not None else None,
        "second_half_share_percent": (
            exact_rounded(second_share) if second_share is not None else None
        ),
        "share_shift_points": exact_rounded(share_shift) if share_shift is not None else None,
        "recent_momentum_percent": momentum,
        "volatility_rate": round(volatility, 4),
        "coefficient_of_variation_percent": coefficient,
        "peak_month": labels[peak] if peak is not None else None,
        "peak_rate": exact_rounded(rates[peak], "0.0001") if peak is not None else None,
        "trough_month": labels[trough] if trough is not None else None,
        "trough_rate": exact_rounded(rates[trough], "0.0001") if trough is not None else None,
        "_exact_slope_share": fitted / mean_rate if mean_rate > 0 else None,
        "_exact_share_shift": share_shift,
    }


def maybe_rounded(value: Fraction | None) -> float | None:
    """An exact optional figure rounded only when it exists."""
    return exact_rounded(value) if value is not None else None


def pooled_rate(base: list[int], event: list[int], positions: list[int]) -> Fraction | None:
    """Event percent pooled over the named positions, if any base."""
    total = sum(base[position] for position in positions)
    if not positions or total == 0:
        return None
    return Fraction(sum(event[position] for position in positions) * 100, total)


def rate_direction(
    slope: Fraction,
    active_months: int,
    total_base: int,
    total_event: int,
    *,
    empty_base_name: str,
    empty_event_name: str,
) -> str:
    """Direction bands for a pooled event-rate series, in points."""
    if total_base == 0:
        return empty_base_name
    if total_event == 0:
        return empty_event_name
    if active_months < 3:
        return "insufficient_data"
    for bound, name in ((5, "strong_worsening"), (1, "worsening")):
        if slope >= bound:
            return name
    for bound, name in ((-5, "strong_improving"), (-1, "improving")):
        if slope <= bound:
            return name
    return "stable"


def pooled_rate_trend_core(
    base: list[int], event: list[int], fleet_event: list[int], labels: list[str]
) -> dict[str, Any]:
    """Exact figures behind a pooled monthly event-rate series.

    Slope runs over base months only, spaced by calendar position;
    halves and momentum pool event over base. The caller names the
    presentation keys and the direction words.
    """
    total_base, total_event = sum(base), sum(event)
    active = [position for position in range(len(base)) if base[position] > 0]
    rates = [Fraction(event[position] * 100, base[position]) for position in active]
    slope: Fraction = Fraction(0)
    intercept: Fraction = rates[0] if rates else Fraction(0)
    if len(active) >= 2:
        mean_pos = Fraction(sum(active), len(active))
        mean_rate = sum(rates, Fraction(0)) / len(rates)
        numerator = sum(
            (
                (Fraction(position) - mean_pos) * (rate - mean_rate)
                for position, rate in zip(active, rates, strict=True)
            ),
            Fraction(0),
        )
        denominator = sum(
            ((Fraction(position) - mean_pos) ** 2 for position in active), Fraction(0)
        )
        slope = numerator / denominator
        intercept = mean_rate - slope * mean_pos
    first, second = _half_positions(len(base))
    first_rate = pooled_rate(base, event, first)
    second_rate = pooled_rate(base, event, second)

    first_share = pooled_rate(fleet_event, event, first)
    second_share = pooled_rate(fleet_event, event, second)
    share_shift = (
        second_share - first_share if first_share is not None and second_share is not None else None
    )
    momentum = None
    if len(base) >= 6:
        recent = pooled_rate(base, event, list(range(len(base) - 3, len(base))))
        prior = pooled_rate(base, event, list(range(len(base) - 6, len(base) - 3)))
        if recent is not None and prior is not None:
            momentum = exact_rounded(recent - prior)
    volatility, coefficient = _volatility(rates)
    peak = trough = None
    if rates and total_event > 0:
        peak = max(
            active, key=lambda position: (Fraction(event[position], base[position]), -position)
        )
        trough = min(
            active, key=lambda position: (Fraction(event[position], base[position]), position)
        )
    active_streak, quiet_streak = activity_streaks(event)
    change = (
        second_rate - first_rate if first_rate is not None and second_rate is not None else None
    )
    return {
        "total_base": total_base,
        "total_event": total_event,
        "slope": slope,
        "active_months": len(active),
        "slope_points_per_month": exact_rounded(slope) if active else None,
        "intercept_percent": exact_rounded(intercept) if active else None,
        "event_months": sum(1 for count in event if count > 0),
        "longest_event_streak": active_streak,
        "longest_quiet_streak": quiet_streak,
        "first_half_rate_percent": maybe_rounded(first_rate),
        "second_half_rate_percent": maybe_rounded(second_rate),
        "half_rate_change_points": maybe_rounded(change),
        "first_half_share_percent": maybe_rounded(first_share),
        "second_half_share_percent": maybe_rounded(second_share),
        "share_shift_points": maybe_rounded(share_shift),
        "recent_momentum_points": momentum,
        "volatility_points": round(volatility, 2) if rates else None,
        "coefficient_of_variation_percent": coefficient,
        "peak_month": labels[peak] if peak is not None else None,
        "peak_position": peak,
        "trough_month": labels[trough] if trough is not None else None,
        "trough_position": trough,
        "_exact_slope": slope if len(active) >= 3 and total_event > 0 else None,
        "_exact_share_shift": share_shift,
    }


def series_direction_fn(empty_name: str) -> Callable[[Fraction, Fraction, int, int], str]:
    """Bind one report's empty-series word to ``series_direction``."""
    return partial(series_direction, empty_name=empty_name)


def rate_direction_fn(
    empty_base_name: str, empty_event_name: str
) -> Callable[[Fraction, int, int, int], str]:
    """Bind one report's empty words to ``rate_direction``."""
    return partial(
        rate_direction, empty_base_name=empty_base_name, empty_event_name=empty_event_name
    )


def pooled_rate_trend_fn(
    keys: str, empty_names: str
) -> Callable[[list[int], list[int], list[int], list[str]], dict[str, Any]]:
    """Bind one report's presentation keys to the pooled-rate reading.

    ``keys`` names base, event, kept, rate, active months, event
    months and the event streak, space-separated; ``empty_names``
    names the empty-base and empty-event direction words.
    """
    base_key, event_key, kept_key, rate_key, active_key, event_months_key, streak_key = keys.split()
    empty_base_name, empty_event_name = empty_names.split()

    def trend(
        base: list[int], event: list[int], fleet_event: list[int], labels: list[str]
    ) -> dict[str, Any]:
        """Slope, direction, halves, momentum and volatility for one series."""
        core = pooled_rate_trend_core(base, event, fleet_event, labels)
        peak, trough = core["peak_position"], core["trough_position"]
        return {
            base_key: core["total_base"],
            event_key: core["total_event"],
            kept_key: core["total_base"] - core["total_event"],
            rate_key: percent(core["total_event"], core["total_base"]),
            "slope_points_per_month": core["slope_points_per_month"],
            "intercept_percent": core["intercept_percent"],
            "direction": rate_direction(
                core["slope"],
                core["active_months"],
                core["total_base"],
                core["total_event"],
                empty_base_name=empty_base_name,
                empty_event_name=empty_event_name,
            ),
            active_key: core["active_months"],
            event_months_key: core["event_months"],
            streak_key: core["longest_event_streak"],
            "longest_quiet_streak": core["longest_quiet_streak"],
            "first_half_rate_percent": core["first_half_rate_percent"],
            "second_half_rate_percent": core["second_half_rate_percent"],
            "half_rate_change_points": core["half_rate_change_points"],
            "first_half_share_percent": core["first_half_share_percent"],
            "second_half_share_percent": core["second_half_share_percent"],
            "share_shift_points": core["share_shift_points"],
            "recent_momentum_points": core["recent_momentum_points"],
            "volatility_points": core["volatility_points"],
            "coefficient_of_variation_percent": core["coefficient_of_variation_percent"],
            "peak_month": core["peak_month"],
            "peak_rate_percent": percent(event[peak], base[peak]) if peak is not None else None,
            "trough_month": core["trough_month"],
            "trough_rate_percent": (
                percent(event[trough], base[trough]) if trough is not None else None
            ),
            "_exact_slope": core["_exact_slope"],
            "_exact_share_shift": core["_exact_share_shift"],
        }

    return trend


def money_trend_core(
    months: list[dict[str, Any]],
    *,
    value_key: str,
    active_months: list[dict[str, Any]],
    streak_mode: Literal["trailing", "longest"],
    volatility_mode: Literal["float", "decimal"],
    momentum_percent: Callable[[int, int], float | None],
) -> dict[str, Any]:
    """Exact figures behind a monthly money series.

    Depot reports read the trailing streak and float volatility; kit
    reports read the longest streak and decimal volatility. Those
    presentation choices stay explicit at the call site.
    """
    values = [int(month[value_key]) for month in months]
    count = len(values)
    mean = Fraction(sum(values), count) if count else Fraction(0)
    mean_absolute = Fraction(sum(abs(value) for value in values), count) if count else Fraction(0)
    slope: Fraction | None = None
    intercept: Fraction | None = None
    if count >= 2:
        slope, intercept = exact_slope([Fraction(value) for value in values])
    if len(active_months) < 2 or slope is None:
        direction = "insufficient_data"
    elif mean_absolute == 0 or abs(slope) <= mean_absolute / 20:
        direction = "stable"
    else:
        direction = "improving" if slope > 0 else "declining"
    half = count // 2
    first_half, second_half = sum(values[:half]), sum(values[half:])
    variance = (
        sum(((Fraction(value) - mean) ** 2 for value in values), Fraction(0)) / count
        if count
        else Fraction(0)
    )
    if volatility_mode == "decimal":
        volatility = float(
            (Decimal(variance.numerator) / Decimal(variance.denominator))
            .sqrt()
            .quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        )
    else:
        volatility = round(math.sqrt(float(variance)), 2)
    peak = max(months, key=lambda month: int(month[value_key])) if active_months else None
    trough = min(months, key=lambda month: int(month[value_key])) if active_months else None
    if streak_mode == "trailing":
        growth_streak = trailing_streak(values, True)
        decline_streak = trailing_streak(values, False)
    else:
        growth = decline = growth_streak = decline_streak = 0
        for earlier, later in pairwise(values):
            growth = growth + 1 if later > earlier else 0
            decline = decline + 1 if later < earlier else 0
            growth_streak = max(growth_streak, growth)
            decline_streak = max(decline_streak, decline)
    return {
        "active_month_count": len(active_months),
        "first_active_month": active_months[0]["month"] if active_months else None,
        "last_active_month": active_months[-1]["month"] if active_months else None,
        "mean": exact_rounded(mean),
        "slope_cents_per_month": None if slope is None else exact_rounded(slope),
        "intercept_cents": None if intercept is None else exact_rounded(intercept),
        "direction": direction,
        "half": half,
        "count": count,
        "first_half": first_half,
        "second_half": second_half,
        "momentum": second_half - first_half,
        "momentum_percent": momentum_percent(second_half - first_half, first_half),
        "volatility_cents": volatility,
        "coefficient_of_variation_percent": (
            round(volatility * 100 / float(mean), 2) if mean > 0 else None
        ),
        "peak_month": None if peak is None else peak["month"],
        "peak_value": None if peak is None else int(peak[value_key]),
        "trough_month": None if trough is None else trough["month"],
        "trough_value": None if trough is None else int(trough[value_key]),
        "growth_streak_months": growth_streak,
        "decline_streak_months": decline_streak,
        "positive_month_count": sum(1 for value in values if value > 0),
        "negative_month_count": sum(1 for value in values if value < 0),
    }


def money_trend_reading(
    months: list[dict[str, Any]],
    *,
    value_key: str,
    stem: str,
    active_months: list[dict[str, Any]],
    streak_mode: Literal["trailing", "longest"],
    volatility_mode: Literal["float", "decimal"],
    momentum_percent: Callable[[int, int], float | None],
    half_detail: bool = False,
    sign_counts: Literal["none", "head", "tail"] = "none",
) -> dict[str, Any]:
    """One money series reading: the core figures under report names.

    Depot readings carry the half month counts and coefficient of
    variation, with first-half and momentum figures ``None`` when the
    window has no first half (``half_detail``); kit readings omit
    those. Profitable/loss month counts sit at the head of the kit
    profit reading and the tail of the depot profit reading, so the
    position stays explicit at the call site.
    """
    core = money_trend_core(
        months,
        value_key=value_key,
        active_months=active_months,
        streak_mode=streak_mode,
        volatility_mode=volatility_mode,
        momentum_percent=momentum_percent,
    )
    half = core["half"]
    reading: dict[str, Any] = {"active_month_count": core["active_month_count"]}
    if sign_counts == "head":
        reading["profitable_month_count"] = core["positive_month_count"]
        reading["loss_month_count"] = core["negative_month_count"]
    reading.update(
        first_active_month=core["first_active_month"],
        last_active_month=core["last_active_month"],
        **{f"mean_monthly_{stem}_cents": core["mean"]},
        slope_cents_per_month=core["slope_cents_per_month"],
        intercept_cents=core["intercept_cents"],
        direction=core["direction"],
    )
    if half_detail:
        reading["first_half_month_count"] = half
        reading["second_half_month_count"] = core["count"] - half
    gated = half_detail and not half
    reading.update(
        **{
            f"first_half_{stem}_cents": None if gated else core["first_half"],
            f"second_half_{stem}_cents": core["second_half"],
        },
        momentum_cents=None if gated else core["momentum"],
        momentum_percent=None if gated else core["momentum_percent"],
        volatility_cents=core["volatility_cents"],
    )
    if half_detail:
        reading["coefficient_of_variation_percent"] = core["coefficient_of_variation_percent"]
    reading.update(
        peak_month=core["peak_month"],
        **{f"peak_{stem}_cents": core["peak_value"]},
        trough_month=core["trough_month"],
        **{f"trough_{stem}_cents": core["trough_value"]},
        growth_streak_months=core["growth_streak_months"],
        decline_streak_months=core["decline_streak_months"],
    )
    if sign_counts == "tail":
        reading["profitable_month_count"] = core["positive_month_count"]
        reading["loss_month_count"] = core["negative_month_count"]
    return reading


def money_walk(
    months: list[dict[str, Any]],
    *,
    value_key: str,
    cumulative_key: str,
    change_percent: Callable[[int, int], float | None],
) -> None:
    """Cumulative money and month-on-month change, in place."""
    cumulative_change_walk(
        months,
        value_key=value_key,
        cumulative_key=cumulative_key,
        change_percent_fn=change_percent,
    )


def money_trend_fn(
    stem: str,
    active_keys: str,
    *,
    streak_mode: Literal["trailing", "longest"],
    volatility_mode: Literal["float", "decimal"],
    momentum_percent: Callable[[int, int], float | None],
    half_detail: bool = False,
    sign_counts: Literal["none", "head", "tail"] = "none",
) -> Callable[[list[dict[str, Any]]], dict[str, Any]]:
    """Bind one report's money trend: stem, active-month keys, modes."""
    keys = active_keys.split()

    def trend(months: list[dict[str, Any]]) -> dict[str, Any]:
        return money_trend_reading(
            months,
            value_key=f"{stem}_cents",
            stem=stem,
            active_months=[month for month in months if any(month[key] for key in keys)],
            streak_mode=streak_mode,
            volatility_mode=volatility_mode,
            momentum_percent=momentum_percent,
            half_detail=half_detail,
            sign_counts=sign_counts,
        )

    return trend


def money_walk_fn(
    stem: str, change_percent: Callable[[int, int], float | None]
) -> Callable[[list[dict[str, Any]]], None]:
    """Bind one report's cumulative walk: stem and change percent."""

    def walk(months: list[dict[str, Any]]) -> None:
        money_walk(
            months,
            value_key=f"{stem}_cents",
            cumulative_key=f"cumulative_{stem}_cents",
            change_percent=change_percent,
        )

    return walk


def scoped_month_segments(
    start: datetime, end: datetime, *, include_seconds: bool
) -> list[dict[str, Any]]:
    """UTC month segments intersecting the half-open window."""
    return month_segments(
        start,
        end,
        keys=("month_start", "month_end"),
        include_seconds=include_seconds,
        whole_month=True,
    )


class ChargeShareAccumulator:
    """Running exact charge cents for one kit (or the fleet) in a month."""

    charge_kinds: tuple[str, ...] = ()

    def __init__(self) -> None:
        self.gross_cents = 0
        self.credits_cents = 0
        self.whole_kit_net_cents = 0
        self.unattributed_net_cents = 0
        self.by_kind: dict[str, int] = {kind: 0 for kind in self.charge_kinds}
        self.charge_ids: set[int] = set()
        self.rental_ids: set[int] = set()
        self.whole_rental_ids: set[int] = set()

    @property
    def net_cents(self) -> int:
        return self.gross_cents - self.credits_cents

    def add_share(
        self, amount: int, cents: int, kind: str, charge_id: int, rental_id: int, whole: bool
    ) -> None:
        if amount > 0:
            self.gross_cents += cents
        elif amount < 0:
            self.credits_cents += -cents
        self.by_kind[kind] += cents
        self.charge_ids.add(charge_id)
        self.rental_ids.add(rental_id)
        if whole:
            self.whole_kit_net_cents += cents
            self.whole_rental_ids.add(rental_id)


def maintenance_blank(statuses: Iterable[str]) -> dict[str, Any]:
    """One maintenance month bucket in the shared depot shape."""
    month: dict[str, Any] = {status: 0 for status in statuses}
    keys: tuple[str, ...] = ("orders", "done_cost_cents", "open_cost_cents")
    keys += ("cancelled_cost_cents", "downtime_seconds", "max_downtime_seconds")
    month.update({key: 0 for key in keys}, assets=set(), kinds=set())
    return month


def checked_maintenance_order(
    row: Mapping[str, Any], statuses: Sequence[str]
) -> tuple[str, int, datetime, datetime]:
    """Status, cost and window of one order, corrupt rows refused."""
    status = row["status"]
    if status not in statuses:
        raise ValidationError(
            f"maintenance status must be one of {', '.join(statuses)}",
            code="bad_status",
        )
    cost = row["cost_cents"]
    if isinstance(cost, bool) or not isinstance(cost, int) or cost < 0:
        raise ValidationError("maintenance cost_cents is corrupt", code="bad_maintenance")
    order_start = parse_instant(str(row["starts_at"]))
    order_end = parse_instant(str(row["ends_at"]))
    if order_end <= order_start:
        raise ValidationError("maintenance window is corrupt", code="bad_maintenance")
    return str(status), cost, order_start, order_end


def book_checked_maintenance_order(
    month: dict[str, Any],
    row: Mapping[str, Any],
    checked: tuple[str, int, datetime, datetime],
) -> None:
    """Book one already-checked order into a month bucket."""
    status, cost, order_start, order_end = checked
    month["orders"] += 1
    month[status] += 1
    month["assets"].add(str(row["asset_code"]))
    month["kinds"].add(str(row["kind"]))
    if status == "done":
        month["done_cost_cents"] += cost
    elif status in ("scheduled", "in_progress"):
        month["open_cost_cents"] += cost
    else:
        month["cancelled_cost_cents"] += cost
    if status != "cancelled":
        downtime = int((order_end - order_start).total_seconds())
        month["downtime_seconds"] += downtime
        month["max_downtime_seconds"] = max(int(month["max_downtime_seconds"]), downtime)


def book_maintenance_order(
    month: dict[str, Any], row: Mapping[str, Any], statuses: Sequence[str]
) -> None:
    """Check and book one order into a month bucket."""
    book_checked_maintenance_order(month, row, checked_maintenance_order(row, statuses))


def maintenance_month_entry(
    month: Mapping[str, Any],
    label: str,
    *,
    extra_keys: Iterable[str] = (),
    set_keys: Iterable[str] = ("assets", "kinds"),
    return_ratio: bool = False,
) -> dict[str, Any]:
    """One maintenance month as reported, sets counted."""
    keys: tuple[str, ...] = ("orders", "scheduled", "in_progress", "done", "cancelled")
    keys += ("done_cost_cents", "open_cost_cents", "cancelled_cost_cents")
    keys += ("downtime_seconds", "max_downtime_seconds", *extra_keys)
    entry: dict[str, Any] = {"label": label, **{key: int(month[key]) for key in keys}}
    done, cancelled = int(month["done"]), int(month["cancelled"])
    entry["completion_rate_percent"] = (
        exact_rounded(Fraction(done * 100, done + cancelled)) if done + cancelled > 0 else None
    )
    if return_ratio:
        returns = int(month["returns"])
        entry["done_cost_per_return_cents"] = (
            exact_rounded(Fraction(int(month["done_cost_cents"]), returns)) if returns else None
        )
    entry.update({key: len(month[key]) for key in set_keys})
    return entry


def record_open_overdue(entry: dict[str, int], ends: datetime, ends_at: Any) -> None:
    """Count one open order past its booked end at the window end."""
    overdue = int((ends - parse_instant(str(ends_at))).total_seconds())
    entry["open_overdue"] += 1
    entry["open_overdue_max_seconds"] = max(entry["open_overdue_max_seconds"], overdue)


def segment_bounds(
    segments: list[dict[str, Any]],
) -> tuple[dict[str, tuple[datetime, datetime]], dict[str, dict[str, Any]]]:
    """Month segments by label, with their parsed bounds."""
    bounds = {
        str(segment["month"]): (
            parse_instant(str(segment["starts_at"]), field="starts_at"),
            parse_instant(str(segment["ends_at"]), field="ends_at"),
        )
        for segment in segments
    }
    return bounds, {str(segment["month"]): segment for segment in segments}


def insurance_contributions(
    policy: Mapping[str, Any],
    start: datetime,
    end: datetime,
    bounds: Mapping[str, tuple[datetime, datetime]],
    by_month: Mapping[str, Any],
) -> tuple[list[tuple[str, str, int]], list[str], str | None]:
    """One policy's monthly contributions and covered months.

    Attribution (depot scope or kit owners) stays with the caller;
    the contribution arithmetic is the same either way.
    """
    policy_start: datetime = policy["_starts"]
    policy_end: datetime = policy["_ends"]
    contributions: list[tuple[str, str, int]] = []
    start_month = None
    if start <= policy_start < end:
        start_month = format_instant(policy_start)[:7]
        contributions.append((start_month, "policy_count", 1))
        contributions.append((start_month, "premium_cents", int(policy["premium_cents"])))
        contributions.append((start_month, "excess_cents", int(policy["excess_cents"])))
        if not int(policy["premium_cents"]):
            contributions.append((start_month, "zero_premium_count", 1))
    if start < policy_end <= end:
        end_month = format_instant(policy_end - timedelta(seconds=1))[:7]
        if end_month in by_month:
            contributions.append((end_month, "expiring_count", 1))
    covered_months: list[str] = []
    for month, (seg_start, seg_end) in bounds.items():
        overlap = int((min(policy_end, seg_end) - max(policy_start, seg_start)).total_seconds())
        if overlap > 0:
            contributions.append((month, "covered_seconds", overlap))
            covered_months.append(month)
    return contributions, covered_months, start_month


def finish_balance_entries(
    entries: list[dict[str, Any]],
    fleet_months: list[dict[str, Any]],
    decorate: Callable[[list[dict[str, Any]], int, list[int] | None], None],
    trend: Callable[[list[dict[str, Any]]], dict[str, Any]],
    reasons: Callable[[Mapping[str, Any]], list[str]],
    *,
    share_key: str = "share_of_scope_closing_balance_percent",
    extra_per_unit: Iterable[tuple[str, str]] = (),
) -> tuple[int, int]:
    """Decorate fleet then entries; closing, share, settlement, reasons.

    Fleet closing balances come first: each entry's share is read off
    them. ``share_key`` renames the share on months and entries alike;
    ``extra_per_unit`` adds closing-per-count figures beside per-rental.
    Returns ``(scope_opening, total_closing)``.
    """
    scope_opening = sum(int(entry["opening_balance_cents"]) for entry in entries)
    decorate(fleet_months, scope_opening, None)
    scope_closing = [int(fleet["closing_balance_cents"]) for fleet in fleet_months]
    total_closing = scope_closing[-1] if scope_closing else scope_opening
    for entry in entries:
        decorate(entry["months"], int(entry["opening_balance_cents"]), scope_closing)
        if share_key != "share_of_scope_closing_balance_percent":
            for month in entry["months"]:
                month[share_key] = month.pop("share_of_scope_closing_balance_percent")
        entry.update(trend(entry["months"]))
        closing = int(entry["opening_balance_cents"]) + int(entry["net_change_cents"])
        entry["closing_balance_cents"] = closing
        entry[share_key] = percent(closing, total_closing)
        settled = int(entry["payments_cents"]) + int(entry["writeoffs_cents"])
        entry["settlement_rate_percent"] = percent(
            settled - int(entry["refunds_cents"]), int(entry["charges_cents"])
        )
        entry["closing_balance_per_rental_cents"] = per_unit(closing, int(entry["rental_count"]))
        for out_key, count_key in extra_per_unit:
            entry[out_key] = per_unit(closing, int(entry[count_key]))
        entry["reasons"] = reasons(entry)
    return scope_opening, total_closing


def finish_seen_counts(
    cells: Mapping[Any, dict[str, Any]],
    seen: Mapping[str, Mapping[Any, set[Any]]],
) -> None:
    """Write distinct-seen counts onto finished monthly cells."""
    for key, cell in cells.items():
        for field, by_key in seen.items():
            cell[field] = len(by_key.get(key, set()))


def finish_nested_seen_counts(
    cells: Mapping[Any, dict[str, Any]],
    seen: Mapping[Any, Mapping[str, set[Any]]],
    names: Iterable[str],
) -> None:
    """Write per-cell nested seen counts (rental/customer/asset)."""
    names = tuple(names)
    for key, cell in cells.items():
        cell_seen = seen.get(key, {})
        for name in names:
            cell[f"{name}_count"] = len(cell_seen.get(name, set()))


def finish_beside_counts(
    beside: Mapping[str, Mapping[str, dict[str, Any]]],
    seen: Mapping[str, Mapping[str, Mapping[str, set[Any]]]],
) -> None:
    """Write distinct-seen counts onto each beside prefix's months."""
    for prefix, cells in beside.items():
        finish_seen_counts(cells, {field: by_prefix[prefix] for field, by_prefix in seen.items()})


BESIDE_PREFIXES = ("distinct", "unkitted", "unattributed")


def beside_months(
    blank: Mapping[str, dict[str, Any]], blank_month: BlankMonth
) -> dict[str, dict[str, dict[str, Any]]]:
    """Blank distinct/unkitted/unattributed months beside kit figures."""
    return {prefix: blank_month_cells(blank, blank_month) for prefix in BESIDE_PREFIXES}


def beside_seen(
    blank: Mapping[str, Any],
) -> tuple[dict[str, dict[str, set[int]]], dict[str, dict[str, set[int]]]]:
    """Empty beside rental/booking and customer seen-sets by month."""
    return (
        {prefix: month_seen_sets(blank) for prefix in BESIDE_PREFIXES},
        {prefix: month_seen_sets(blank) for prefix in BESIDE_PREFIXES},
    )


def depot_bucket(blank_month: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """One depot-month bucket: the asset trend's, plus lines and assets."""
    month = blank_month()
    month.update(lines=0, assets=set())
    return month


def grouped_rental_lines(
    store: Store, query: str, params: tuple[str, ...]
) -> dict[int, list[dict[str, Any]]]:
    """Rental lines grouped per rental, split order depot then asset."""
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in store.fetch_all(query, params):
        grouped.setdefault(int(row["rental_id"]), []).append(dict(row))
    return grouped


def _grouped_reservation_lines(
    rows: Iterable[Mapping[str, Any]], fields: tuple[str, ...]
) -> dict[int, list[tuple[Any, ...]]]:
    grouped: dict[int, list[tuple[Any, ...]]] = {}
    for row in rows:
        line = tuple(row[field] for field in fields)
        grouped.setdefault(int(row["reservation_id"]), []).append(line)
    return grouped


def _window_reservation_lines(
    store: Store,
    window: str,
    params: tuple[Any, ...],
    fields: tuple[str, ...],
) -> dict[int, list[tuple[Any, ...]]]:
    """Reservation lines for reservations picked by one window query.

    ``window`` is the fixed subquery naming the reservations whose
    rentals were charged, settled or returned in the window; the
    line selection, joins and split order are shared.
    """
    # window is one of the three fixed subqueries below.
    query = f"""
        SELECT rl.reservation_id, rl.asset_id, a.depot_id,
               d.code AS depot_code, c.code AS category_code
        FROM reservation_lines rl
        JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id
        JOIN categories c ON c.id = a.category_id
        WHERE rl.reservation_id IN ({window})
        ORDER BY rl.reservation_id, d.code, a.code
        """  # noqa: S608
    return _grouped_reservation_lines(store.fetch_all(query, params), fields)


def charge_reservation_lines(
    store: Store, start_text: str, end_text: str, fields: tuple[str, ...]
) -> dict[int, list[tuple[Any, ...]]]:
    """Reservation lines for rentals charged in the window, grouped."""
    return _window_reservation_lines(
        store,
        "SELECT rt.reservation_id FROM charges ch "
        "JOIN rentals rt ON rt.id = ch.rental_id "
        "WHERE ch.created_at >= ? AND ch.created_at < ?",
        (start_text, end_text),
        fields,
    )


def settlement_reservation_lines(
    store: Store, start_text: str, end_text: str, fields: tuple[str, ...]
) -> dict[int, list[tuple[Any, ...]]]:
    """Reservation lines for rentals settled in the window, grouped."""
    return _window_reservation_lines(
        store,
        "SELECT rt.reservation_id FROM payments p "
        "JOIN rentals rt ON rt.id = p.rental_id "
        "WHERE p.created_at >= ? AND p.created_at < ?",
        (start_text, end_text),
        fields,
    )


def settlement_rows(store: Store, start_text: str, end_text: str) -> list[dict[str, Any]]:
    """Settlements in the window with customer, rental, month."""
    return store.fetch_all(
        """
        SELECT p.customer_id, p.rental_id, rt.reservation_id, p.kind, p.amount_cents,
               p.method, p.note, substr(p.created_at, 1, 7) AS month
        FROM payments p LEFT JOIN rentals rt ON rt.id = p.rental_id
        WHERE p.created_at >= ? AND p.created_at < ? ORDER BY p.id
        """,
        (start_text, end_text),
    )


def settlement_walk(
    rows: Iterable[Mapping[str, Any]],
    lines_by_reservation: Mapping[int, Sequence[Any]],
    window: dict[str, int],
    window_rentals: set[int],
    *,
    signed: Callable[[str, str, int], tuple[str, int]],
    add_share: Callable[[dict[str, int], str, int], None],
) -> Iterator[tuple[Mapping[str, Any], str, str, int, Any, Sequence[Any]]]:
    """Settlement rows signed into the window, with their rental lines.

    Each row yields ``(row, month, column, amount, rental_id, lines)``;
    the window total and window rental set are updated on the way, and
    a settlement with no rental has no lines.
    """
    for row in rows:
        month = str(row["month"])
        column, amount = signed(str(row["kind"]), str(row["note"]), int(row["amount_cents"]))
        add_share(window, column, amount)
        rental_id = row["rental_id"]
        lines = (
            lines_by_reservation.get(int(row["reservation_id"]), [])
            if rental_id is not None
            else []
        )
        if rental_id is not None:
            window_rentals.add(int(rental_id))
        yield row, month, column, amount, rental_id, lines


def add_method_total(
    methods: dict[GroupKey, dict[str, int]],
    key: GroupKey,
    method: Any,
    column: str,
    amount: int,
) -> None:
    """Net cash by method for one group; non-cash columns ignored."""
    if column in ("payments_cents", "refunds_cents"):
        signed = amount if column == "payments_cents" else -amount
        by_method = methods.setdefault(key, {})
        by_method[str(method)] = by_method.get(str(method), 0) + signed


def returned_rentals(store: Store, start_text: str, end_text: str) -> list[dict[str, Any]]:
    """Rentals returned in the window with customer and deposit held."""
    return store.fetch_all(
        """
        SELECT rt.id, rt.reservation_id, rv.customer_id, rt.deposit_held_cents,
               substr(rt.returned_at, 1, 7) AS month
        FROM rentals rt JOIN reservations rv ON rv.id = rt.reservation_id
        WHERE rt.status = 'returned' AND rt.returned_at >= ? AND rt.returned_at < ?
        ORDER BY rt.id
        """,
        (start_text, end_text),
    )


def returned_reservation_lines(
    store: Store, start_text: str, end_text: str, fields: tuple[str, ...]
) -> dict[int, list[tuple[Any, ...]]]:
    """Reservation lines for rentals returned in the window, grouped."""
    return _window_reservation_lines(
        store,
        "SELECT reservation_id FROM rentals "
        "WHERE status = 'returned' AND returned_at >= ? AND returned_at < ?",
        (start_text, end_text),
        fields,
    )


def invoice_reservation_lines(
    store: Store, start_text: str, end_text: str, fields: tuple[str, ...]
) -> dict[int, list[tuple[Any, ...]]]:
    """Reservation lines for rentals invoiced or corrected in the window."""
    from kitward.asset_invoice_trend_cohort import INVOICE_RESERVATIONS_SQL

    return _window_reservation_lines(
        store,
        INVOICE_RESERVATIONS_SQL,
        (start_text, end_text) * 3,
        fields,
    )


def charge_rows(store: Store, start_text: str, end_text: str) -> list[dict[str, Any]]:
    """Charges in the window with rental, reservation, customer, month."""
    return store.fetch_all(
        """
        SELECT ch.rental_id, rt.reservation_id, rv.customer_id, ch.kind,
               ch.amount_cents, substr(ch.created_at, 1, 7) AS month
        FROM charges ch JOIN rentals rt ON rt.id = ch.rental_id
        JOIN reservations rv ON rv.id = rt.reservation_id
        WHERE ch.created_at >= ? AND ch.created_at < ? ORDER BY ch.id
        """,
        (start_text, end_text),
    )


def segments_by_month(segments: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Month segments keyed by their month label."""
    return {str(segment["month"]): segment for segment in segments}


def month_seen_sets(blank: Mapping[str, Any]) -> dict[str, set[int]]:
    """Empty distinct-seen set per month segment."""
    return {month: set() for month in blank}


def blank_month_cells(
    blank: Mapping[str, dict[str, Any]], blank_month: BlankMonth
) -> dict[str, dict[str, Any]]:
    """One blank cell per month segment, beside the scoped figures."""
    return {month: blank_month(segment) for month, segment in blank.items()}


def aggregate_setup(
    segments: list[dict[str, Any]],
) -> tuple[
    dict[str, dict[str, Any]],
    dict[tuple[Any, str], dict[str, Any]],
    dict[str, set[int]],
    set[int],
]:
    """Shared aggregate state: segments, monthly cells, scope/window rentals."""
    blank = segments_by_month(segments)
    return blank, {}, month_seen_sets(blank), set()


def scoped_blank_month(
    segment: Mapping[str, Any],
    sum_keys: Iterable[str],
    extra_keys: Iterable[str] = (),
    kind_keys: Iterable[str] = (),
) -> dict[str, Any]:
    """One zero-filled scoped month cell, keys in report order."""
    kinds = tuple(kind_keys)
    return {
        "month": segment["month"],
        "complete": segment["complete"],
        **dict.fromkeys((*sum_keys, *extra_keys), 0),
        **{f"{kind}_cents": 0 for kind in kinds},
        **{f"{kind}_charge_count": 0 for kind in kinds},
    }


def scoped_blank_month_fn(
    sum_keys: Iterable[str],
    extra_keys: Iterable[str] = (),
    kind_keys: Iterable[str] = (),
) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    """A report's blank-month builder with its keys bound once."""
    sums, extras, kinds = tuple(sum_keys), tuple(extra_keys), tuple(kind_keys)
    return lambda segment: scoped_blank_month(segment, sums, extras, kind_keys=kinds)


def blank_series_fn(keys: Iterable[str]) -> Callable[[int], dict[str, list[int]]]:
    """A report's blank monthly series builder with its keys bound once."""
    bound = tuple(keys)
    return lambda count: {key: [0] * count for key in bound}


def cohort_blank_fn(
    *parts: tuple[str, str | Iterable[str]] | tuple[str, str, Iterable[str]],
) -> Callable[[], dict[str, Any]]:
    """A cohort bucket builder from ordered key groups bound once.

    Each part is ``("zero"|"set"|"list"|"none", keys)`` or
    ``("counts", name, keys)`` for a nested zero-count mapping; keys
    may be one space-separated string. Groups land in the order
    given, so each report keeps its key order.
    """

    def keys_of(keys: str | Iterable[str]) -> tuple[str, ...]:
        return tuple(keys.split()) if isinstance(keys, str) else tuple(keys)

    bound: tuple[tuple[str, str | None, tuple[str, ...]], ...] = tuple(
        (part[0], None, keys_of(part[1]))
        if len(part) == 2
        else (part[0], part[1], keys_of(part[2]))
        for part in parts
    )

    fresh: dict[str, Callable[[], Any]] = {
        "zero": lambda: 0,
        "set": set,
        "list": list,
        "none": lambda: None,
    }

    def blank() -> dict[str, Any]:
        month: dict[str, Any] = {}
        for part in bound:
            if part[0] == "counts":
                month[str(part[1])] = dict.fromkeys(part[2], 0)
            else:
                make = fresh[part[0]]
                month.update({key: make() for key in part[2]})
        return month

    return blank


def money_head(
    entry: Mapping[str, Any],
    growing_name: str | None,
    declining_name: str | None,
    count_key: str | None,
    empty_name: str,
    *,
    empty_check: tuple[bool, str] | None = None,
    active: bool | None = None,
) -> tuple[tuple[bool, str], ...]:
    """Shared opening checks of a money trend's reasons, in order.

    Direction first (either name may be omitted where only one
    direction is flagged), then the empty check, then the
    single-active-month check; the caller splices its own checks
    after these. The empty and active readings default to the
    named counter; a report whose emptiness or activity is wider
    than one counter passes its own.
    """
    checks: list[tuple[bool, str]] = []
    if growing_name is not None:
        checks.append((entry["direction"] == "growing", growing_name))
    if declining_name is not None:
        checks.append((entry["direction"] == "declining", declining_name))
    checks.append(empty_check or (not entry[str(count_key)], empty_name))
    is_active = bool(entry[str(count_key)]) if active is None else active
    checks.append((is_active and entry["active_month_count"] == 1, "single_active_month"))
    return tuple(checks)


def money_reasons(
    entry: Mapping[str, Any],
    head_names: tuple[str | None, str | None, str | None, str],
    *extra: tuple[bool, str],
    empty_check: tuple[bool, str] | None = None,
    active: bool | None = None,
) -> list[str]:
    """A money trend's reason flags: shared head, then its own checks.

    ``head_names`` is (growing, declining, count key, empty) as in
    :func:`money_head`.
    """
    head = money_head(entry, *head_names, empty_check=empty_check, active=active)
    return [name for applies, name in (*head, *extra) if applies]


def _month_total(months: list[dict[str, Any]], key: str) -> int:
    return sum(int(month[key]) for month in months)


def _union_len(months: list[dict[str, Any]], key: str) -> int:
    return len(set().union(*(month[key] for month in months)))


def late_entry_fields(
    months: list[dict[str, Any]],
    trend: dict[str, Any],
    attributed_late: int,
    still_out: dict[str, Any],
    *,
    lines_first: bool,
    with_assets: bool,
) -> dict[str, Any]:
    """The shared late figures of one category/depot entry, in order."""
    late = int(trend["late"])
    expected = _month_total(months, "expected_cents")
    charged = _month_total(months, "charged_cents")
    fields: dict[str, Any] = {}
    if lines_first:
        fields["lines"] = _month_total(months, "lines")
    fields.update(
        within_grace=_month_total(months, "within_grace"),
        early=_month_total(months, "early"),
        on_time=_month_total(months, "on_time"),
        share_of_late_percent=percent(late, attributed_late),
        late_days=_month_total(months, "late_days"),
        late_seconds=_month_total(months, "late_seconds"),
        average_late_days=(
            rounded_places(Fraction(_month_total(months, "late_days"), late)) if late else None
        ),
        max_late_days=max(int(month["max_late_days"]) for month in months),
        expected_cents=expected,
        charged_cents=charged,
        variance_cents=charged - expected,
        customers=_union_len(months, "customers"),
    )
    if with_assets:
        fields["assets"] = _union_len(months, "assets")
        fields["lines"] = _month_total(months, "lines")
    fields.update(still_out)
    fields.update(trend)
    return fields


def late_entry_months(
    months: list[dict[str, Any]],
    labels: Sequence[str],
    *,
    lines_in_head: bool,
    with_assets: bool,
) -> list[dict[str, Any]]:
    """The shared per-month late rows of one category/depot entry."""
    head = (
        ("returns", "lines", "late", "within_grace", "early", "on_time")
        if lines_in_head
        else (
            "returns",
            "late",
            "within_grace",
            "early",
            "on_time",
        )
    )
    rows: list[dict[str, Any]] = []
    for pos, label in enumerate(labels):
        month = months[pos]
        row: dict[str, Any] = {"label": label, **month_ints(month, head)}
        row["late_rate_percent"] = percent(int(month["late"]), int(month["returns"]))
        row.update(
            month_ints(
                month,
                ("late_days", "late_seconds", "max_late_days", "expected_cents", "charged_cents"),
            )
        )
        row["customers"] = len(month["customers"])
        if with_assets:
            row["assets"] = len(month["assets"])
            row["lines"] = int(month["lines"])
        rows.append(row)
    return rows


def damage_entry_fields(
    months: list[dict[str, Any]],
    trend: dict[str, Any],
    attributed_damaged: int,
    attributed_net: int,
    open_damage: Mapping[str, Any],
    average_net_per_damaged: float | None,
    *,
    lines_first: bool,
    with_assets: bool,
) -> dict[str, Any]:
    """The shared damage figures of one category/depot entry, in order."""
    damaged = int(trend["damaged"])
    net = _month_total(months, "net_cents")
    fields: dict[str, Any] = {}
    if lines_first:
        fields["lines"] = _month_total(months, "lines")
    fields.update(
        charges=_month_total(months, "charges"),
        share_of_damaged_percent=percent(damaged, attributed_damaged),
        share_of_net_percent=percent(net, attributed_net) if attributed_net > 0 else None,
        gross_cents=_month_total(months, "gross_cents"),
        credits_cents=_month_total(months, "credits_cents"),
        net_cents=net,
        average_net_per_damaged_cents=average_net_per_damaged,
        average_net_per_return_cents=(
            rounded_places(Fraction(net, int(trend["returns"]))) if trend["returns"] else None
        ),
        max_net_cents=max(int(month["max_net_cents"]) for month in months),
        severe=_month_total(months, "severe"),
        customers=_union_len(months, "customers"),
    )
    if with_assets:
        fields["assets"] = _union_len(months, "assets")
        fields["lines"] = _month_total(months, "lines")
    fields.update(open_damage)
    fields.update(trend)
    return fields


def damage_entry_months(
    months: list[dict[str, Any]],
    labels: Sequence[str],
    *,
    lines_in_head: bool,
    with_assets: bool,
) -> list[dict[str, Any]]:
    """The shared per-month damage rows of one category/depot entry."""
    head = ("returns", "lines", "damaged") if lines_in_head else ("returns", "damaged")
    rows: list[dict[str, Any]] = []
    for pos, label in enumerate(labels):
        month = months[pos]
        row: dict[str, Any] = {"label": label, **month_ints(month, head)}
        row["clean"] = int(month["returns"]) - int(month["damaged"])
        row["damage_rate_percent"] = percent(int(month["damaged"]), int(month["returns"]))
        row.update(
            month_ints(
                month,
                ("charges", "gross_cents", "credits_cents", "net_cents", "max_net_cents", "severe"),
            )
        )
        row["customers"] = len(month["customers"])
        if with_assets:
            row["assets"] = len(month["assets"])
            row["lines"] = int(month["lines"])
        rows.append(row)
    return rows


def scoped_money_reasons_fn(
    head_names: tuple[str | None, str | None, str | None, str],
    *checks: Callable[[Mapping[str, Any]], tuple[bool, str]],
    empty_check: Callable[[Mapping[str, Any]], tuple[bool, str]] | None = None,
    active: Callable[[Mapping[str, Any]], bool] | None = None,
) -> Callable[[Mapping[str, Any]], list[str]]:
    """Bind a scoped money trend's head and checks into its reasons reader."""

    def reasons(entry: Mapping[str, Any]) -> list[str]:
        """Deterministic flags, in a fixed order, from exact figures."""
        return money_reasons(
            entry,
            head_names,
            *(check(entry) for check in checks),
            empty_check=empty_check(entry) if empty_check is not None else None,
            active=active(entry) if active is not None else None,
        )

    return reasons


def series_reason_flags(
    entry: Mapping[str, Any],
    *,
    growing_name: str,
    declining_name: str,
    before_sparse: Iterable[tuple[bool, str]] = (),
    after_sparse: Iterable[tuple[bool, str]] = (),
) -> list[str]:
    """Shared direction/share/momentum/volatility flags for a series."""
    direction_name = str(entry["direction"])
    shift = entry["_exact_share_shift"]
    momentum = entry["recent_momentum_percent"]
    coefficient = entry["coefficient_of_variation_percent"]
    checks = (
        (direction_name in ("strong_growth", "growing"), growing_name),
        (direction_name in ("strong_decline", "declining"), declining_name),
        (shift is not None and shift >= 5, "share_gaining"),
        (shift is not None and shift <= -5, "share_losing"),
        (momentum is not None and momentum >= 50, "recent_surge"),
        (momentum is not None and momentum <= -50, "recent_drop"),
        *before_sparse,
        (coefficient is not None and coefficient >= 100, "volatile"),
        (int(entry["active_months"]) * 2 < int(entry["months_touched"]), "sparse"),
        *after_sparse,
    )
    return [name for applies, name in checks if applies]


def rate_reason_tail(entry: Mapping[str, Any], months_key: str) -> tuple[tuple[bool, str], ...]:
    """Closing rate-reason checks; sparseness reads the named month counter."""
    shift = entry["_exact_share_shift"]
    momentum = entry["recent_momentum_points"]
    coefficient = entry["coefficient_of_variation_percent"]
    return (
        (shift is not None and shift >= 5, "share_gaining"),
        (shift is not None and shift <= -5, "share_losing"),
        (momentum is not None and momentum >= 10, "recent_surge"),
        (momentum is not None and momentum <= -10, "recent_drop"),
        (coefficient is not None and coefficient >= 100, "volatile"),
        (int(entry[months_key]) * 2 < int(entry["months_touched"]), "sparse"),
    )


def cancellation_reason_flags(
    entry: Mapping[str, Any], extra_check: tuple[bool, str] | None = None
) -> list[str]:
    """Shared cancellation flags; the caller adds its own last check."""
    direction = str(entry["direction"])
    if direction == "no_bookings":
        return ["no_bookings"]
    rate = entry["_exact_rate"]
    known = int(entry["notice_known"])
    checks = (
        (direction in ("strong_worsening", "worsening"), "rate_worsening"),
        (direction in ("strong_improvement", "improving"), "rate_improving"),
        (int(entry["lost"]) == 0, "no_cancellations"),
        (rate is not None and rate >= 25 and int(entry["bookings"]) >= 4, "high_cancellation"),
        (known > 0 and int(entry["short_notice"]) * 2 > known, "short_notice"),
        (int(entry["unknown_notice"]) > 0, "unknown_notice"),
        (int(entry["draft"]) > 0 and int(entry["lost"]) == 0, "drafts_only"),
        *((extra_check,) if extra_check is not None else ()),
    )
    return [name for applies, name in checks if applies]


def single_entry(
    report: Mapping[str, Any],
    *,
    entries_key: str,
    entry_key: str,
    extra_keys: Iterable[str] = (),
    entry: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """One entry at fleet rank, with the report's fleet months/totals.

    ``extra_keys`` names report-level settings (a modelled tax rate,
    say) carried between the window and the entry, in report order.
    """
    result: dict[str, Any] = {"starts_at": report["starts_at"], "ends_at": report["ends_at"]}
    result.update({key: report[key] for key in extra_keys})
    result[entry_key] = entry if entry is not None else report[entries_key][0]
    result["fleet_months"] = report["fleet_months"]
    result["totals"] = report["totals"]
    return result


def pick_entry(
    report: Mapping[str, Any],
    entries_key: str,
    code_key: str,
    code: str,
    *,
    message: str,
    error_code: str,
) -> Entry:
    """The entry for ``code`` at its fleet rank, or NotFoundError."""
    entries: Sequence[Entry] = report[entries_key]
    for entry in entries:
        if entry[code_key] == code:
            return entry
    raise NotFoundError(message, code=error_code)


def spread_entry(report: Mapping[str, Any], entry: Mapping[str, Any], **extra: Any) -> Entry:
    """One entry spread beside the window and report-level extras."""
    return dict(starts_at=report["starts_at"], ends_at=report["ends_at"], **extra, **entry)


def scoped_rate_single(
    report_fn: Callable[..., dict[str, Any]],
    store: Store,
    starts_at: Any,
    ends_at: Any,
    code: str,
    fleet: Mapping[str, str | None],
    *,
    kwargs: Mapping[str, Any] | None = None,
    head: Sequence[str] = (),
    pick: bool = False,
    exists: bool = False,
    raw: bool = False,
) -> Entry:
    """One scoped rate entry at fleet rank, spread beside fleet figures.

    ``fleet`` pairs name the spread key and the totals key it reads
    (``None`` reads the report itself). ``pick`` selects the entry by
    code from an unfiltered report; otherwise the report is already
    filtered to the one entry. ``exists`` refuses an unknown code
    before the report runs; ``raw`` leaves code checking to the
    report, exactly as the customer wrappers always did.
    """
    scope = report_fn.__name__.split("_")[0]
    checked = code if raw else require_code(code, field=f"{scope}_code")
    table = {"category": "categories", "customer": "customers", "depot": "depots", "kit": "kits"}[
        scope
    ]
    entries_key = "categories" if scope == "category" else f"{scope}s"
    if exists and store.fetch_one(f"SELECT id FROM {table} WHERE code = ?", (checked,)) is None:  # noqa: S608
        raise NotFoundError(f"no {scope} with code {checked!r}", code=f"{scope}_not_found")
    report = report_fn(
        store, starts_at, ends_at, **({f"{scope}_code": checked} if kwargs is None else kwargs)
    )
    entry = (
        pick_entry(
            report,
            entries_key,
            f"{scope}_code",
            checked,
            message=f"no {scope} with code {checked!r}",
            error_code=f"{scope}_not_found",
        )
        if pick
        else report[entries_key][0]
    )
    extra = {key: report[key] for key in head}
    extra.update(
        (out, report[out] if total is None else report["totals"][total])
        for out, total in fleet.items()
    )
    return spread_entry(report, entry, **extra)


def scoped_rate_single_fn(
    report_fn: Callable[..., dict[str, Any]],
    fleet: Mapping[str, str | None],
    *,
    head: Sequence[str] = (),
    pick: bool = False,
    exists: bool = False,
    raw: bool = False,
) -> Callable[..., Entry]:
    """Bind a rate report's one-entry reader, keeping its fleet rank.

    Options pass through to the report; a reader that does not pick
    from the fleet report is filtered to its own code, exactly as the
    hand-written wrappers did.
    """
    scope, _, stem = report_fn.__name__.partition("_")
    stem = stem.removesuffix("_report")

    def single(store: Store, code: str, starts_at: Any, ends_at: Any, **options: Any) -> Entry:
        kwargs = None if not pick and not options else options
        if not pick and options:
            kwargs = {f"{scope}_code": code, **options}
        return scoped_rate_single(
            report_fn,
            store,
            starts_at,
            ends_at,
            code,
            fleet,
            kwargs=kwargs,
            head=head,
            pick=pick,
            exists=exists,
            raw=raw,
        )

    single.__name__ = f"{scope}_{stem}"
    single.__qualname__ = single.__name__
    single.__doc__ = f"One {scope}'s {stem.removesuffix('_trend')} trend, keeping its fleet rank."
    return single


def scoped_money_single(
    report_fn: Callable[..., dict[str, Any]],
    store: Store,
    starts_at: Any,
    ends_at: Any,
    code: str,
    *,
    kwargs: Mapping[str, Any] | None = None,
    extra_keys: Sequence[str] = (),
) -> Entry:
    """One scoped money entry at fleet rank, with fleet months/totals."""
    scope = report_fn.__name__.split("_")[0]
    checked = require_code(code, field=f"{scope}_code")
    report = report_fn(store, starts_at, ends_at, **(kwargs or {}))
    entry = pick_entry(
        report,
        f"{scope}s",
        f"{scope}_code",
        checked,
        message=f"{scope} {checked!r} does not exist",
        error_code=f"{scope}_not_found",
    )
    return single_entry(
        report, entries_key=f"{scope}s", entry_key=scope, extra_keys=extra_keys, entry=entry
    )


def scoped_trend_rows(
    report: Mapping[str, Any],
    *,
    entries_key: str,
    message: str,
    entry_fields: Sequence[str],
    period_fields: Sequence[str] | None = None,
    periods_key: str = "months",
    required_entry_keys: Sequence[str] = (),
    required_period_keys: Sequence[str] = (),
    foreign_report_ok: bool = True,
) -> list[dict[str, Any]]:
    """Flatten scoped trend entries to one row per entry period.

    Entry fields keep their stated order. ``period_fields`` likewise
    names the period fields copied, in order; without it the whole
    period mapping is copied over the entry fields. Foreign reports
    are refused with the caller's own ``bad_report`` message.
    """
    if isinstance(report, Mapping):
        entries = report.get(entries_key)
    elif foreign_report_ok:
        entries = None
    else:
        entries = report.get(entries_key)
    if not isinstance(entries, list):
        raise ValidationError(message, code="bad_report")
    rows: list[dict[str, Any]] = []
    for entry in entries:
        periods = entry.get(periods_key) if isinstance(entry, Mapping) else None
        if (
            not isinstance(entry, Mapping)
            or any(key not in entry for key in required_entry_keys)
            or not isinstance(periods, list)
        ):
            raise ValidationError(message, code="bad_report")
        for period in periods:
            if not isinstance(period, Mapping) or any(
                key not in period for key in required_period_keys
            ):
                raise ValidationError(message, code="bad_report")
            row = {key: entry.get(key) for key in entry_fields}
            if period_fields is None:
                row.update(period)
            else:
                row.update({key: period.get(key) for key in period_fields})
            rows.append(row)
    return rows


def scoped_rows(
    report: Mapping[str, Any],
    scope: str,
    message: str,
    period_fields: Sequence[str] | None = None,
    *,
    entry_fields: Sequence[str] | None = None,
    required_entry_keys: Sequence[str] | None = None,
    required_period_keys: Sequence[str] = ("label",),
    periods_key: str = "months",
    foreign_report_ok: bool = True,
    entries_key: str | None = None,
) -> list[dict[str, Any]]:
    """Rows for one scoped report, keys derived from the scope name.

    The usual entry head is the scope code, rank and direction (a
    customer also carries blocked), and both code and direction are
    required; reports whose rows differ state their fields outright.
    """
    code_key = f"{scope}_code"
    if entry_fields is None:
        entry_fields = (
            (code_key, "blocked", "rank", "direction")
            if scope == "customer"
            else (code_key, "rank", "direction")
        )
    if required_entry_keys is None:
        required_entry_keys = (code_key, "direction")
    return scoped_trend_rows(
        report,
        entries_key=entries_key or f"{scope}s",
        message=message,
        entry_fields=entry_fields,
        period_fields=period_fields,
        periods_key=periods_key,
        required_entry_keys=required_entry_keys,
        required_period_keys=required_period_keys,
        foreign_report_ok=foreign_report_ok,
    )


def scoped_money_rows(
    report: Mapping[str, Any],
    scope: str,
    marker_key: str,
    source: str,
    entries_key: str | None = None,
) -> list[dict[str, Any]]:
    """Money-report rows; entry and code keys derived from the scope."""
    return trend_rows(
        report,
        entries_key=entries_key or f"{scope}s",
        code_key=f"{scope}_code",
        marker_key=marker_key,
        source=source,
    )


def scoped_rows_fn(
    scope: str,
    message: str,
    period_fields: Sequence[str] | None = None,
    **options: Any,
) -> Callable[[Mapping[str, Any]], list[dict[str, Any]]]:
    """Bind a scoped report's rows reader once, refusal wording kept."""

    def rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
        return scoped_rows(report, scope, message, period_fields, **options)

    return rows


def scoped_money_rows_fn(
    scope: str, marker_key: str, source: str, entries_key: str | None = None
) -> Callable[[Mapping[str, Any]], list[dict[str, Any]]]:
    """Bind a money report's rows reader once, keys derived from scope."""

    def rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
        return scoped_money_rows(report, scope, marker_key, source, entries_key)

    return rows


def scoped_moment(
    value: datetime | str,
    *,
    field: str,
    offset_name: str = "a real offset",
    type_name: str | None = None,
    guard_naive: bool = False,
) -> datetime:
    """One whole-second aware instant; fractional text refused first.

    Each report keeps its historical refusal wording: ``offset_name``
    names the missing offset, ``type_name`` (when given) refuses a
    non-instant before any helper can render it, and ``guard_naive``
    refuses a naive datetime here instead of in the stored-moment
    helper. Fractional text is refused before parsing, because the
    parser truncates fractions and could move a window boundary.
    """
    if type_name is not None and not isinstance(value, (str, datetime)):
        raise ValidationError(f"{field} must be {type_name}", code="bad_time")
    if isinstance(value, str) and "." in value:
        raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
    if (
        isinstance(value, datetime)
        and (guard_naive or value.tzinfo is not None)
        and value.utcoffset() is None
    ):
        raise ValidationError(f"{field} must carry {offset_name}", code="bad_time")
    return markers.stored_moment(value, field=field)


def peak_trough_months(
    months: list[dict[str, Any]], active: list[dict[str, Any]], value_key: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Peak and trough month rows by one value, or None when inactive."""
    if not active:
        return None, None
    return (
        max(months, key=lambda month: int(month[value_key])),
        min(months, key=lambda month: int(month[value_key])),
    )


REVENUE_GROUP = {
    "rental": "core_cents",
    "delivery": "core_cents",
    "late": "friction_cents",
    "damage": "friction_cents",
    "cleaning": "friction_cents",
    "other": "other_cents",
}
REVENUE_SUM_KEYS = (
    "gross_revenue_cents",
    "credits_cents",
    "net_cents",
    "core_cents",
    "friction_cents",
    "other_cents",
)


def revenue_allocations(
    store: Store, start_text: str, end_text: str, lines_query: str, code_key: str
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, dict[str, Any]]]:
    """Per-code and fleet monthly revenue aggregates.

    Two set-based queries, then the house split in memory: each
    charge splits evenly across its rental's reservation lines,
    truncating toward zero with the sign-carrying remainder on the
    first line in the query's order; a rental with no lines lands
    on the ``unattributed`` row. Positive shares are gross, negative
    shares credits; kinds group into core, friction and other beside
    the per-kind figures. Counts are distinct charge and rental ids
    allocated that month, a zero share still touched; fleet counts
    distinct overall. ``lines_query`` names the code each line
    belongs to as ``code_key``, ordered remainder-first.
    """
    from kitward.asset_report_support import CHARGE_KINDS, UNATTRIBUTED
    from kitward.trend_support import split_share

    charges = store.fetch_all(
        "SELECT c.id AS charge_id, c.rental_id AS rental_id, "
        "rt.reservation_id AS reservation_id, c.kind AS kind, "
        "c.amount_cents AS amount_cents, c.created_at AS created_at "
        "FROM charges c JOIN rentals rt ON rt.id = c.rental_id "
        "WHERE c.created_at >= ? AND c.created_at < ? ORDER BY c.created_at, c.id",
        (start_text, end_text),
    )
    lines_by_reservation: dict[int, list[str]] = {}
    if charges:
        for row in store.fetch_all(lines_query, (start_text, end_text)):
            lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(
                str(row[code_key])
            )

    def blank() -> dict[str, Any]:
        return {
            **dict.fromkeys(REVENUE_SUM_KEYS, 0),
            **{f"{kind}_cents": 0 for kind in CHARGE_KINDS},
            "charge_ids": set(),
            "rental_ids": set(),
        }

    def add(bucket: dict[str, Any], kind: str, cents: int, charge_id: int, rental_id: int) -> None:
        if cents > 0:
            bucket["gross_revenue_cents"] += cents
        elif cents < 0:
            bucket["credits_cents"] += -cents
        bucket["net_cents"] += cents
        bucket[REVENUE_GROUP[kind]] += cents
        if kind != "other":  # its group key already is ``other_cents``
            bucket[f"{kind}_cents"] += cents
        bucket["charge_ids"].add(charge_id)
        bucket["rental_ids"].add(rental_id)

    monthly: dict[tuple[str, str], dict[str, Any]] = {}
    fleet: dict[str, dict[str, Any]] = {}
    for charge in charges:
        charge_id, rental_id = int(charge["charge_id"]), int(charge["rental_id"])
        amount, kind = int(charge["amount_cents"]), str(charge["kind"])
        month = str(charge["created_at"])[:7]
        add(fleet.setdefault(month, blank()), kind, amount, charge_id, rental_id)
        lines = lines_by_reservation.get(int(charge["reservation_id"]), [])
        if lines:
            share, remainder = split_share(amount, len(lines))
            shares = [
                (code, share + (remainder if index == 0 else 0)) for index, code in enumerate(lines)
            ]
        else:
            shares = [(UNATTRIBUTED, amount)]
        for code, cents in shares:
            add(monthly.setdefault((code, month), blank()), kind, cents, charge_id, rental_id)
    return monthly, fleet


def category_lines_by_rental(
    store: Store,
    *,
    returned: bool,
    params: tuple[str, ...],
    extra_column: str = "",
    still_out_where: str,
) -> dict[int, list[dict[str, Any]]]:
    """Reservation lines for the returned cohort or the still-out list.

    One loader for the category trend reports: each binds its own
    extra line column and still-out condition, and lines land grouped
    by reservation in depot-then-asset order, the house split order.
    """
    if returned:
        where = (
            "WHERE lines.reservation_id IN (SELECT reservation_id FROM rentals "
            "WHERE status = 'returned' AND returned_at >= ? AND returned_at < ?)"
        )
    else:
        where = (
            "WHERE lines.reservation_id IN (SELECT reservation_id FROM rentals "  # noqa: S608
            f"WHERE status = 'out' AND {still_out_where})"
        )
    lines = store.fetch_all(
        "SELECT lines.reservation_id AS reservation_id, assets.code AS asset_code, "
        "categories.code AS category_code, depots.code AS depot_code" + extra_column + " "
        "FROM reservation_lines AS lines "
        "JOIN assets ON assets.id = lines.asset_id "
        "JOIN categories ON categories.id = assets.category_id "
        "JOIN depots ON depots.id = assets.depot_id " + where,
        params,
    )
    grouped: dict[int, list[dict[str, Any]]] = {}
    for line in lines:
        grouped.setdefault(int(line["reservation_id"]), []).append(line)
    for group in grouped.values():
        group.sort(key=lambda line: (str(line["depot_code"]), str(line["asset_code"])))
    return grouped


def profit_trend(
    months: list[dict[str, Any]],
    *,
    value_key: str,
    stem: str,
    active: Callable[[Mapping[str, Any]], bool],
    sign_counts: bool = False,
    streaks: bool = False,
) -> dict[str, Any]:
    """Slope, direction, momentum and volatility for one profit series."""
    values = [int(month[value_key]) for month in months]
    count = len(values)
    active_months = [month for month in months if active(month)]
    mean = Fraction(sum(values), count)
    _mean, _mean_absolute, slope, intercept, direction = money_series_fit(
        values, len(active_months), up_label="improving"
    )
    half = count // 2
    first_half, second_half = sum(values[:half]), sum(values[half:])
    momentum = second_half - first_half if half else None
    variance = sum((Fraction(value) - mean) ** 2 for value in values) / count
    volatility = round(math.sqrt(float(variance)), 2)
    coefficient = round(volatility * 100 / float(mean), 2) if mean > 0 else None
    peak, trough = peak_trough_months(months, active_months, value_key)
    reading: dict[str, Any] = {
        "active_month_count": len(active_months),
        "first_active_month": active_months[0]["month"] if active_months else None,
        "last_active_month": active_months[-1]["month"] if active_months else None,
    }
    if sign_counts:
        reading["profitable_month_count"] = sum(1 for value in values if value > 0)
        reading["loss_month_count"] = sum(1 for value in values if value < 0)
    reading.update(
        {
            f"mean_monthly_{stem}_cents": rounded(mean),
            "slope_cents_per_month": None if slope is None else rounded(slope),
            "intercept_cents": None if intercept is None else rounded(intercept),
            "direction": direction,
            "first_half_month_count": half,
            "second_half_month_count": count - half,
            f"first_half_{stem}_cents": first_half if half else None,
            f"second_half_{stem}_cents": second_half,
            "momentum_cents": momentum,
            "momentum_percent": None if momentum is None else change_percent(momentum, first_half),
            "volatility_cents": volatility,
            "coefficient_of_variation_percent": coefficient,
            "peak_month": None if peak is None else peak["month"],
            f"peak_{stem}_cents": None if peak is None else int(peak[value_key]),
            "trough_month": None if trough is None else trough["month"],
            f"trough_{stem}_cents": None if trough is None else int(trough[value_key]),
        }
    )
    if streaks:
        growth = decline = 0
        for index in range(count - 1, 0, -1):
            if values[index] > values[index - 1]:
                growth += 1
            else:
                break
        for index in range(count - 1, 0, -1):
            if values[index] < values[index - 1]:
                decline += 1
            else:
                break
        reading["growth_streak_months"] = growth
        reading["decline_streak_months"] = decline
    return reading


def closing_trend(
    months: list[dict[str, Any]], active_key: str, *, owed_counts: bool = False
) -> dict[str, Any]:
    """Slope and direction of month-end closing figures."""
    closings = [int(month["closing_cents"]) for month in months]
    count = len(closings)
    active = [month for month in months if month[active_key]]
    mean, _mean_absolute, slope, intercept, direction = money_series_fit(closings, len(active))
    half = count // 2
    first = Fraction(sum(closings[:half]), half) if half else None
    second = Fraction(sum(closings[half:]), count - half)
    momentum = None if first is None else second - first
    peak, trough = peak_trough_months(months, active, "closing_cents")
    reading = dict(
        active_month_count=len(active),
        direction=direction,
        mean_monthly_closing_cents=rounded(mean),
        slope_cents_per_month=None if slope is None else rounded(slope),
        intercept_cents=None if intercept is None else rounded(intercept),
        first_half_average_closing_cents=None if first is None else rounded(first),
        second_half_average_closing_cents=rounded(second),
        momentum_cents=None if momentum is None else rounded(momentum),
        momentum_percent=rounded(momentum * 100 / abs(first))
        if momentum is not None and first
        else None,
        peak_month=None if peak is None else peak["month"],
        peak_closing_cents=None if peak is None else int(peak["closing_cents"]),
        trough_month=None if trough is None else trough["month"],
        trough_closing_cents=None if trough is None else int(trough["closing_cents"]),
    )
    if owed_counts:
        reading["months_owed_count"] = sum(1 for value in closings if value > 0)
        reading["months_in_credit_count"] = sum(1 for value in closings if value < 0)
    return reading


def deposit_reasons(entry: Mapping[str, Any], *extra: tuple[bool, str]) -> list[str]:
    """Deterministic custody flags; ``extra`` rides after the shared checks."""
    taken, refunded = int(entry["taken_cents"]), int(entry["refunded_cents"])
    active = bool(entry["deposit_count"] or entry["refund_count"])
    return money_reasons(
        entry,
        ("custody_growing", "custody_shrinking", None, "no_deposits"),
        (refunded > taken and refunded > 0, "refunds_exceed_taken"),
        (taken > 0 and refunded * 2 > taken, "refund_heavy"),
        (taken > 0 and not refunded, "zero_refunds"),
        *extra,
        empty_check=(not active, "no_deposits"),
        active=active,
    )


def filled_month(
    blank: Callable[[Mapping[str, Any]], dict[str, Any]],
    sum_keys: Sequence[str],
    segment: Mapping[str, Any],
    bucket: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """One month row: blank, then the bucket's sums and seen counts."""
    month = blank(segment)
    if bucket is not None:
        for key in sum_keys:
            month[key] = int(bucket[key])
        month["charge_count"] = len(bucket["charge_ids"])
        month["rental_count"] = len(bucket["rental_ids"])
    return month
