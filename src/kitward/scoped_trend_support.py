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
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from itertools import pairwise, takewhile
from typing import TYPE_CHECKING, Any, Literal, TypeVar

from kitward import markers
from kitward.asset_report_support import RENTABLE, UNATTRIBUTED, WEEK, scoped_assets
from kitward.damage_analytics_support import SEVERITY_BANDS
from kitward.errors import NotFoundError, ValidationError
from kitward.kit_utilization_support import intersect
from kitward.ledger_rows import CHARGE_KINDS
from kitward.timeparse import format_instant, parse_instant, require_window
from kitward.trend.sources import read_charges, read_maintenance, read_payments
from kitward.trend_support import (
    MAX_WINDOW_DAYS,
    UTILIZATION_BANDS,
    UTILIZATION_DIRECTIONS,
    UTILIZATION_SPLIT_KEYS,
    blank_month_fn,
    change_percent,
    checked_limit,
    checked_window,
    clipped_intervals,
    cumulative_change_walk,
    flags,
    moment_fn,
    month_segments,
    percent,
    profit_band,
    rate_series_trend_fn,
    require_window_cap,
    returns_direction,
    rounded,
    rounded_cents,
    rounded_places,
    shown_percent,
    slope_values,
    threshold_band,
    trailing_streak,
    utilization_percent,
)
from kitward.trend_support import MONTH_NAMES as MONTH_NAMES
from kitward.trend_support import aware_moment as _moment
from kitward.trend_support import direction_counts as direction_counts
from kitward.trend_support import merged_intervals as merged_intervals
from kitward.trend_support import month_ints as month_ints
from kitward.trend_support import month_second_segments as _rate_month_segments
from kitward.trend_support import ordered_window as ordered_window
from kitward.trend_support import rank_entries as rank_entries
from kitward.trend_support import rate_reasons_fn as asset_rate_reasons_fn
from kitward.validation import require_code

if TYPE_CHECKING:
    from kitward.store import Store


Entry = dict[str, Any]
Month = dict[str, Any]
Segment = Mapping[str, Any]
Interval = tuple[datetime, datetime]

UTC = timezone.utc


def notice_seconds(starts_at: datetime, cancelled_at: Any) -> int | None:
    """Hire start less the cancellation instant; None when unrecorded."""
    if cancelled_at is None:
        return None
    return int((starts_at - parse_instant(str(cancelled_at))).total_seconds())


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


def chosen_customer_name(name: Any, wanted: str | None) -> Any:
    """A fleet customer name beside a chosen customer: the chosen
    customer's own name, or None when the name is another customer's.
    With no customer chosen the name stands as computed."""
    return name if wanted is None or name == wanted else None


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


def _volatility(rates: Sequence[Fraction]) -> tuple[float, float | None]:
    monthly_mean = sum(rates, Fraction(0)) / len(rates) if rates else Fraction(0)
    variance = (
        sum((rate - monthly_mean) ** 2 for rate in rates) / len(rates) if rates else Fraction(0)
    )
    volatility = math.sqrt(float(variance))
    coefficient = round(volatility * 100 / float(monthly_mean), 2) if monthly_mean > 0 else None
    return volatility, coefficient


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


def finish_seen_counts(
    cells: Mapping[Any, dict[str, Any]],
    seen: Mapping[str, Mapping[Any, set[Any]]],
) -> None:
    """Write distinct-seen counts onto finished monthly cells."""
    for key, cell in cells.items():
        for field, by_key in seen.items():
            cell[field] = len(by_key.get(key, set()))


def depot_bucket(blank_month: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """One depot-month bucket: the asset trend's, plus lines and assets."""
    month = blank_month()
    month.update(lines=0, assets=set())
    return month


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


def segments_by_month(segments: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Month segments keyed by their month label."""
    return {str(segment["month"]): segment for segment in segments}


def month_seen_sets(blank: Mapping[str, Any]) -> dict[str, set[int]]:
    """Empty distinct-seen set per month segment."""
    return {month: set() for month in blank}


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


def _month_total(months: list[dict[str, Any]], key: str) -> int:
    return sum(int(month[key]) for month in months)


def _union_len(months: list[dict[str, Any]], key: str) -> int:
    return len(set().union(*(month[key] for month in months)))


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


def fleet_shapes(depots: list[dict[str, Any]], *, unattributed: bool) -> list[dict[str, Any]]:
    """Register shapes for a depot rate report, plus the unattributed row."""
    shapes: list[dict[str, Any]] = [
        dict(
            **depot_entry_head(depot),
            fleet_assets=int(depot["fleet_assets"]),
            rentable_assets=int(depot["rentable_assets"]),
        )
        for depot in depots
    ]
    if unattributed:
        shapes.append(
            dict(
                depot_code="unattributed",
                name="Unattributed",
                active=True,
                fleet_assets=0,
                rentable_assets=0,
            )
        )
    return shapes


def entry_code(entry: Mapping[str, Any] | None, key: str) -> str | None:
    """One entry's code, or ``None`` when no entry qualifies."""
    return str(entry[key]) if entry else None


def rate_totals_tail(
    fleet_trend: Mapping[str, Any],
    *,
    slope_key: str,
    slope_name: str,
    direction_counts: dict[str, int],
    fastest: Mapping[str, Any] | None,
    steepest: Mapping[str, Any] | None,
    code_key: str,
    fastest_key: str,
    steepest_key: str,
) -> dict[str, Any]:
    """The fleet direction, slope and extremes every rate total ends with."""
    return dict(
        fleet_direction=fleet_trend["direction"],
        **{slope_name: fleet_trend[slope_key]},
        fleet_slope_percent_of_mean=fleet_trend["slope_percent_of_mean"],
        direction_counts=direction_counts,
        **{
            fastest_key: entry_code(fastest, code_key),
            steepest_key: entry_code(steepest, code_key),
        },
    )


# Profit metric assemblers: the entry, fleet and totals builders
# behind trend.metrics.profit, beside the booking ones above. The
# metric file keeps profit's fields, meanings and wiring; the
# assembly of its five scopes lives here.


def profit_keys(text: str) -> tuple[str, ...]:
    """Field names from one space-separated spec."""
    return tuple(text.split())


def profit_total(rows: list[Entry], key: str) -> int:
    """Sum one integer field across entries or months."""
    return sum(int(row[key]) for row in rows)


def profit_put(entry: Entry, keys: str, values: tuple[Any, ...]) -> None:
    """Write named fields onto an entry in spec order."""
    entry.update(zip(profit_keys(keys), values, strict=True))


def profit_revenue(cell: Entry, part: int) -> None:
    """Add one signed revenue share to a month cell."""
    if part > 0:
        cell["gross_revenue_cents"] += part
    elif part < 0:
        cell["credits_cents"] += -part
    cell["net_revenue_cents"] += part


def profit_ranked(entries: list[Entry], code_key: str, *keys: str) -> list[Entry]:
    """Rank entries by the named money fields, then code."""
    return rank_entries(entries, key=lambda e: (*(-int(e[key]) for key in keys), str(e[code_key])))


def profit_flags(checks: tuple[tuple[str, bool], ...]) -> list[str]:
    """The names of the checks that hit, in order."""
    return [name for name, hit in checks if hit]


def profit_walk(months: list[Entry], fleet: list[Entry] | None = None) -> None:
    """Cumulative profit walk with margin and fleet-share tails."""

    def tail(index: int, month: Entry, profit: int) -> Entry:
        figures: Entry = {"margin_percent": percent(profit, int(month["net_revenue_cents"]))}
        if "operating_profit_cents" in month:
            figures["operating_margin_percent"] = percent(
                int(month["operating_profit_cents"]), int(month["net_revenue_cents"])
            )
        if fleet is not None:
            figures["share_of_fleet_profit_percent"] = percent(
                profit, int(fleet[index]["profit_cents"])
            )
        return figures

    cumulative_change_walk(
        months, value_key="profit_cents", cumulative_key="cumulative_profit_cents", tail=tail
    )


def profit_events(
    store: Store,
    start_text: str,
    end_text: str,
    on_charge: Callable[..., None],
    on_writeoff: Callable[..., None],
    on_order: Callable[..., None],
) -> None:
    """Feed charges, write-offs and maintenance orders to handlers."""
    for index, charge in enumerate(read_charges(store, start_text, end_text)):
        on_charge(index, charge)
    for index, payment in enumerate(read_payments(store, start_text, end_text)):
        if payment.kind == "writeoff":
            on_writeoff(index, payment)
    for order in read_maintenance(store, start_text, end_text):
        if start_text <= order.starts_at < end_text:
            on_order(order)


def profit_fleet(
    entries: list[Entry],
    segments: list[Entry],
    blank: Callable[..., Entry],
    keys: tuple[str, ...],
) -> list[Entry]:
    """Fleet months summed across entries, one per segment."""
    fleet_months = []
    for index, segment in enumerate(segments):
        fleet_month = blank(segment)
        for key in keys:
            fleet_month[key] = sum(int(entry["months"][index][key]) for entry in entries)
        fleet_months.append(fleet_month)
    return fleet_months


def profit_finish(
    entries: list[Entry],
    fleet_months: list[Entry],
    trend: Callable[..., Entry],
    finish: Callable[[Entry], None],
) -> None:
    """Walk, trend and finish every entry against the fleet."""
    for entry in entries:
        profit_walk(entry["months"], fleet_months)
        entry.update(trend(entry["months"]))
        finish(entry)


def profit_depreciation(asset: Mapping[str, Any], segments: list[Entry], life: int) -> list[int]:
    """Modelled monthly depreciation cents for one asset."""
    if str(asset["status"]) not in RENTABLE:
        return [0] * len(segments)
    created = parse_instant(str(asset["created_at"]), field="created_at")
    replacement, life_seconds = int(asset["replacement_cents"]), life * 365 * 86400
    exact = [
        Fraction(
            replacement * max(0, int((s["_end"] - max(s["_start"], created)).total_seconds())),
            life_seconds,
        )
        for s in segments
    ]
    total_exact = sum(exact, Fraction(0))
    total = (total_exact.numerator * 2 + total_exact.denominator) // (2 * total_exact.denominator)
    cents = [value.numerator // value.denominator for value in exact]
    order = sorted(range(len(exact)), key=lambda i: (-(exact[i] - cents[i]), i))
    for index in order[: total - sum(cents)]:
        cents[index] += 1
    return cents


def profit_asset_cohort(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[Entry],
    blank: Callable[..., Entry],
) -> tuple[dict[tuple[int, str], Entry], dict[str, Entry], dict[str, set[int]]]:
    """Monthly asset cells from charges, write-offs and orders."""
    blank_by_month = {str(s["month"]): s for s in segments}
    monthly: dict[tuple[int, str], Entry] = {}
    unattributed = {month: blank(segment) for month, segment in blank_by_month.items()}
    rentals_seen: dict[tuple[int, str], set[int]] = {}
    stray_rentals: dict[str, set[int]] = {month: set() for month in blank_by_month}
    scope_rentals: dict[str, set[int]] = {month: set() for month in blank_by_month}

    def cell(asset_id: int, month: str) -> Entry:
        return monthly.setdefault((asset_id, month), blank(blank_by_month[month]))

    def on_charge(_index: int, charge: Any) -> None:
        scope_rentals[charge.month].add(charge.rental_id)
        if not charge.lines:
            stray_rentals[charge.month].add(charge.rental_id)
            targets = [(unattributed[charge.month], charge.amount_cents)]
        else:
            targets = [
                (cell(line.asset_id, charge.month), part)
                for part, line in split_parts(charge.amount_cents, charge.lines)
            ]
            for line in charge.lines:
                rentals_seen.setdefault((line.asset_id, charge.month), set()).add(charge.rental_id)
        for target, part in targets:
            profit_revenue(target, part)
            target["charge_count"] += 1

    def on_writeoff(_index: int, payment: Any) -> None:
        if not payment.lines:
            unattributed[payment.month]["writeoff_cents"] += payment.amount_cents
            unattributed[payment.month]["writeoff_count"] += 1
            return
        for part, line in split_parts(payment.amount_cents, payment.lines):
            target = cell(line.asset_id, payment.month)
            target["writeoff_cents"] += part
            target["writeoff_count"] += 1

    def on_order(order: Any) -> None:
        if order.status == "done":
            target = cell(order.asset_id, order.month)
            target["maintenance_cents"] += order.cost_cents
            target["maintenance_order_count"] += 1

    profit_events(store, start_text, end_text, on_charge, on_writeoff, on_order)
    for key, seen in rentals_seen.items():
        monthly[key]["rental_count"] = len(seen)
    for month, stray in unattributed.items():
        stray["rental_count"] = len(stray_rentals[month])
    return monthly, unattributed, scope_rentals


def profit_asset_entries(
    store: Store,
    segments: list[Entry],
    monthly: dict[tuple[int, str], Entry],
    life: int,
    blank: Callable[..., Entry],
    sum_keys: tuple[str, ...],
    depot: str | None,
    category: str | None,
) -> list[Entry]:
    """One profit entry per asset, depreciation modelled in."""
    entries: list[Entry] = []
    for asset in scoped_assets(
        store,
        "a.id, a.code, a.name, a.status, a.replacement_cents, "
        "a.created_at, d.code AS depot_code, c.code AS category_code",
    ):
        wear = profit_depreciation(asset, segments, life)
        months: list[Entry] = []
        for index, segment in enumerate(segments):
            found = monthly.get((int(asset["id"]), str(segment["month"])))
            month = blank(segment) if found is None else dict(found)
            month["depreciation_cents"] = wear[index]
            month["operating_profit_cents"] = (
                int(month["net_revenue_cents"])
                - int(month["maintenance_cents"])
                - int(month["writeoff_cents"])
            )
            month["profit_cents"] = int(month["operating_profit_cents"]) - wear[index]
            months.append(month)
        entry: Entry = {}
        profit_put(
            entry,
            "asset_code name status depot_code category_code replacement_cents",
            (
                str(asset["code"]),
                str(asset["name"]),
                str(asset["status"]),
                str(asset["depot_code"]),
                str(asset["category_code"]),
                int(asset["replacement_cents"]),
            ),
        )
        entry["depreciation_excluded"] = str(asset["status"]) not in RENTABLE
        entry["_in_scope"] = (depot is None or str(asset["depot_code"]) == depot) and (
            category is None or str(asset["category_code"]) == category
        )
        entry.update(months=months, **month_sums(months, sum_keys))
        entries.append(entry)
    return entries


def profit_asset_fleet_months(
    scope: list[Entry],
    outside: list[Entry],
    segments: list[Entry],
    blank: Callable[..., Entry],
    sum_keys: tuple[str, ...],
    stray_keys: tuple[str, ...],
    unattributed: dict[str, Entry],
    scope_rentals: dict[str, set[int]],
) -> list[Entry]:
    """Fleet months with out-of-scope and unattributed beside."""
    fleet_months = profit_fleet(scope, segments, blank, sum_keys)
    for index, segment in enumerate(segments):
        fleet = fleet_months[index]
        fleet.update(
            {
                f"out_of_scope_{key}": sum(int(e["months"][index][key]) for e in outside)
                for key in sum_keys
            }
        )
        stray = unattributed[str(segment["month"])]
        for key in stray_keys:
            fleet[f"unattributed_{key}"] = int(stray[key])
            fleet[key] += int(stray[key])
        fleet["operating_profit_cents"] = (
            int(fleet["net_revenue_cents"])
            - int(fleet["maintenance_cents"])
            - int(fleet["writeoff_cents"])
        )
        fleet["profit_cents"] = int(fleet["operating_profit_cents"]) - int(
            fleet["depreciation_cents"]
        )
        fleet["rental_count"] = len(scope_rentals[str(segment["month"])])
        fleet["active_asset_count"] = sum(
            1
            for entry in scope
            if any(
                entry["months"][index][k]
                for k in ("charge_count", "maintenance_order_count", "writeoff_count")
            )
        )
    profit_walk(fleet_months)
    return fleet_months


def profit_asset_finish(entry: Entry, total_profit: int) -> None:
    """Band, shares and reasons for one asset profit entry."""
    profit, net = int(entry["profit_cents"]), int(entry["net_revenue_cents"])
    entry.update(
        profit_share_percent=percent(profit, total_profit), margin_percent=percent(profit, net)
    )
    entry.update(
        operating_margin_percent=percent(int(entry["operating_profit_cents"]), net),
        return_on_replacement_percent=percent(profit, int(entry["replacement_cents"])),
    )
    entry["band"] = (
        "no_revenue"
        if int(entry["gross_revenue_cents"]) == 0 and net == 0
        else "profitable"
        if profit > 0
        else "break_even"
        if profit == 0
        else "loss_making"
    )
    entry["reasons"] = profit_flags(
        (("no_revenue", entry["band"] == "no_revenue"), ("loss_making", profit < 0))
    )
    entry["reasons"] += profit_flags(
        (
            ("depreciation_heavy", net > 0 and int(entry["depreciation_cents"]) > net),
            ("maintenance_heavy", net > 0 and int(entry["maintenance_cents"]) * 4 > net),
        )
    )
    entry["reasons"] += profit_flags(
        (
            ("writeoffs_present", int(entry["writeoff_cents"]) > 0),
            ("declining", entry["direction"] == "declining"),
        )
    )
    entry["reasons"] += profit_flags(
        (("idle_capital", int(entry["replacement_cents"]) > 0 and not entry["charge_count"]),)
    )


def profit_asset_totals(
    scope: list[Entry],
    segments: list[Entry],
    fleet_months: list[Entry],
    sum_keys: tuple[str, ...],
    stray_keys: tuple[str, ...],
    directions: tuple[str, ...],
) -> Entry:
    """Report totals for the asset profit trend."""
    totals: Entry = dict(asset_count=len(scope), month_count=len(segments))
    totals["active_asset_count"] = sum(
        1 for e in scope if e["charge_count"] or e["maintenance_order_count"] or e["writeoff_count"]
    )
    totals["depreciation_excluded_count"] = sum(1 for e in scope if e["depreciation_excluded"])
    totals.update(month_sums(fleet_months, sum_keys))
    totals["rental_count"] = profit_total(fleet_months, "rental_count")
    totals.update(month_sums(fleet_months, [f"unattributed_{k}" for k in stray_keys]))
    totals.update(month_sums(fleet_months, [f"out_of_scope_{k}" for k in sum_keys]))
    totals["direction_counts"] = direction_counts(scope, directions)
    return totals


def profit_category_active(month: Mapping[str, Any], active_keys: tuple[str, ...]) -> bool:
    """Whether a category month saw any money move."""
    return any(month[key] for key in active_keys)


def profit_category_entries(
    codes: list[str],
    segments: list[Entry],
    monthly_rows: list[dict[str, Entry]],
    names: dict[str, str],
    blank: Callable[..., Entry],
    sum_keys: tuple[str, ...],
) -> list[Entry]:
    """One profit entry per category from monthly segment rows."""
    entries: list[Entry] = []
    for code in codes:
        months: list[Entry] = []
        asset_count = capital_cents = 0
        for segment, rows in zip(segments, monthly_rows, strict=True):
            month = blank(segment)
            row = rows.get(code)
            if row is not None:
                for key in sum_keys:
                    month[key] = int(row[key])
                asset_count, capital_cents = int(row["asset_count"]), int(row["capital_cents"])
            month["margin_percent"] = percent(
                int(month["profit_cents"]), int(month["net_revenue_cents"])
            )
            month["band"] = profit_band(int(month["net_revenue_cents"]), int(month["profit_cents"]))
            months.append(month)
        entry: Entry = dict(category_code=code, name=names.get(code, "Unattributed"))
        entry.update(asset_count=asset_count, capital_cents=capital_cents, months=months)
        entry.update(month_sums(months, sum_keys))
        entry.update(
            margin_percent=percent(int(entry["profit_cents"]), int(entry["net_revenue_cents"])),
            band=profit_band(int(entry["net_revenue_cents"]), int(entry["profit_cents"])),
        )
        entries.append(entry)
    return entries


def profit_category_fleet_months(
    entries: list[Entry],
    segments: list[Entry],
    blank: Callable[..., Entry],
    sum_keys: tuple[str, ...],
    active_keys: tuple[str, ...],
) -> list[Entry]:
    """Fleet months for the category profit trend."""
    fleet_months = profit_fleet(entries, segments, blank, sum_keys)
    for index, fleet_month in enumerate(fleet_months):
        fleet_month["margin_percent"] = percent(
            int(fleet_month["profit_cents"]), int(fleet_month["net_revenue_cents"])
        )
        fleet_month["band"] = profit_band(
            int(fleet_month["net_revenue_cents"]), int(fleet_month["profit_cents"])
        )
        fleet_month["active_category_count"] = sum(
            1
            for entry in entries
            if entry["category_code"] != UNATTRIBUTED
            and profit_category_active(entry["months"][index], active_keys)
        )
    return fleet_months


def profit_category_finish(entry: Entry, total_profit: int, total_net: int) -> None:
    """Shares and reasons for one category profit entry."""
    net, profit = int(entry["net_revenue_cents"]), int(entry["profit_cents"])
    coefficient = entry["coefficient_of_variation_percent"]
    entry.update(
        profit_share_percent=percent(profit, total_profit),
        net_share_percent=percent(net, total_net),
    )
    entry["reasons"] = profit_flags(
        (
            ("declining", entry["direction"] == "declining"),
            ("loss_making", profit < 0),
            ("no_revenue", net <= 0),
        )
    )
    entry["reasons"] += profit_flags(
        (
            ("maintenance_heavy", net > 0 and int(entry["maintenance_cents"]) * 4 > net),
            ("depreciation_heavy", net > 0 and int(entry["depreciation_cents"]) > net),
        )
    )
    entry["reasons"] += profit_flags(
        (
            ("volatile", coefficient is not None and coefficient > 50),
            (
                "empty_category",
                not entry["asset_count"] and entry["category_code"] != UNATTRIBUTED,
            ),
        )
    )
    entry["reasons"] += profit_flags(
        (
            (
                "writeoffs_unattributed",
                entry["category_code"] == UNATTRIBUTED and bool(entry["writeoff_cents"]),
            ),
        )
    )


def profit_category_totals(
    entries: list[Entry],
    ranked: list[Entry],
    registered: set[str],
    segments: list[Entry],
    fleet_months: list[Entry],
    sum_keys: tuple[str, ...],
    total_profit: int,
    total_net: int,
    directions: tuple[str, ...],
) -> Entry:
    """Report totals for the category profit trend."""
    totals: Entry = dict(
        category_count=len(registered), entry_count=len(entries), month_count=len(segments)
    )
    totals.update(month_sums(fleet_months, sum_keys))
    totals.update(
        margin_percent=percent(total_profit, total_net),
        band=profit_band(total_net, total_profit),
        capital_cents=profit_total(entries, "capital_cents"),
    )
    totals["profitable_category_count"] = sum(
        1 for e in entries if e["category_code"] != UNATTRIBUTED and int(e["profit_cents"]) > 0
    )
    totals["loss_making_category_count"] = sum(
        1 for e in entries if e["category_code"] != UNATTRIBUTED and int(e["profit_cents"]) < 0
    )
    totals["unattributed_profit_cents"] = sum(
        int(e["profit_cents"]) for e in entries if e["category_code"] == UNATTRIBUTED
    )
    totals.update(
        direction_counts=direction_counts(entries, directions),
        top_category=ranked[0]["category_code"] if ranked else None,
    )
    return totals


def profit_customer_buckets(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[tuple[str, Any, Any, bool]],
    customers: list[Entry],
    life: int,
) -> tuple[dict[int, list[Entry]], dict[int, set[int]], dict[int, int]]:
    """Monthly customer buckets from charges, write-offs, hire wear."""
    month_index = {month: index for index, (month, *_rest) in enumerate(segments)}
    zero_keys = profit_keys(
        "gross_revenue_cents credits_cents net_revenue_cents writeoff_cents "
        "_hire_seconds charge_count rental_count"
    )
    buckets: dict[int, list[Entry]] = {
        int(row["id"]): [
            {
                "month": month,
                "complete": complete,
                "_depreciation": Fraction(0),
                **dict.fromkeys(zero_keys, 0),
            }
            for month, _low, _high, complete in segments
        ]
        for row in customers
    }
    rental_sets: dict[tuple[int, int], set[int]] = {}
    customer_rentals: dict[int, set[int]] = {}

    def on_charge(_index: int, charge: Any) -> None:
        index = month_index[charge.month]
        bucket = buckets[charge.customer_id][index]
        profit_revenue(bucket, charge.amount_cents)
        bucket["charge_count"] += 1
        rental_sets.setdefault((charge.customer_id, index), set()).add(charge.rental_id)
        customer_rentals.setdefault(charge.customer_id, set()).add(charge.rental_id)

    def on_writeoff(_index: int, payment: Any) -> None:
        buckets[payment.customer_id][month_index[payment.month]]["writeoff_cents"] += (
            payment.amount_cents
        )

    profit_events(store, start_text, end_text, on_charge, on_writeoff, lambda order: None)
    for (customer_id, index), seen in rental_sets.items():
        buckets[customer_id][index]["rental_count"] = len(seen)
    provisional: dict[int, int] = {}
    life_seconds = life * 365 * 86400
    for row in store.fetch_all(
        "SELECT res.customer_id AS customer_id, rt.checked_out_at, rt.due_at, "
        "rt.returned_at, COALESCE(SUM(a.replacement_cents), 0) AS replacement_cents "
        "FROM rentals rt JOIN reservations res ON res.id = rt.reservation_id "
        "LEFT JOIN reservation_lines line ON line.reservation_id = res.id "
        "LEFT JOIN assets a ON a.id = line.asset_id "
        "WHERE rt.checked_out_at < ? AND COALESCE(rt.returned_at, rt.due_at) > ? "
        "GROUP BY rt.id, res.customer_id, rt.checked_out_at, rt.due_at, rt.returned_at",
        (format_instant(segments[-1][2]), format_instant(segments[0][1])),
    ):
        customer_id = int(row["customer_id"])
        hire_start = parse_instant(str(row["checked_out_at"]), field="checked_out_at")
        hire_end = parse_instant(str(row["returned_at"] or row["due_at"]), field="returned_at")
        if row["returned_at"] is None:
            provisional[customer_id] = provisional.get(customer_id, 0) + 1
        replacement = int(row["replacement_cents"])
        for index, (_month, seg_start, seg_end, _complete) in enumerate(segments):
            seconds = int((min(hire_end, seg_end) - max(hire_start, seg_start)).total_seconds())
            if seconds <= 0:
                continue
            bucket = buckets[customer_id][index]
            bucket["_hire_seconds"] = int(bucket["_hire_seconds"]) + seconds
            bucket["_depreciation"] += Fraction(replacement * seconds, life_seconds)
    return buckets, customer_rentals, provisional


def profit_customer_entries(
    customers: list[Entry],
    buckets: dict[int, list[Entry]],
    customer_rentals: dict[int, set[int]],
    provisional: dict[int, int],
    segments: list[tuple[str, Any, Any, bool]],
    sum_keys: tuple[str, ...],
) -> list[Entry]:
    """Ranked customer profit entries with fleet share written in."""
    fleet_profit = (
        [
            sum(
                int(m["net_revenue_cents"])
                - int(m["writeoff_cents"])
                - rounded_cents(m["_depreciation"])
                for m in months
            )
            for months in zip(*buckets.values(), strict=True)
        ]
        if buckets
        else ([0] * len(segments))
    )
    entries: list[Entry] = []
    for customer in customers:
        customer_id = int(customer["id"])
        months = buckets[customer_id]
        cumulative, previous = 0, None
        for index, month in enumerate(months):
            depreciation = rounded_cents(month.pop("_depreciation"))
            hire_seconds = int(month.pop("_hire_seconds"))
            month["depreciation_cents"] = depreciation
            month["hire_days"] = rounded(Fraction(hire_seconds, 86400))
            month["direct_costs_cents"] = int(month["writeoff_cents"]) + depreciation
            month["profit_cents"] = int(month["net_revenue_cents"]) - month["direct_costs_cents"]
            profit = int(month["profit_cents"])
            cumulative += profit
            month["margin_percent"] = percent(profit, int(month["net_revenue_cents"]))
            month["cumulative_profit_cents"] = cumulative
            month["change_cents"] = None if previous is None else profit - previous
            month["change_percent"] = (
                None if previous is None else change_percent(profit - previous, previous)
            )
            month["share_of_fleet_profit_percent"] = percent(profit, fleet_profit[index])
            previous = profit
        entry: Entry = dict(customer_entry_head(customer))
        entry.update(
            months=months,
            rental_count=len(customer_rentals.get(customer_id, set())),
            provisional_rental_count=provisional.get(customer_id, 0),
        )
        entry.update(month_sums(months, sum_keys))
        entry["hire_days"] = rounded(
            sum((Fraction(str(m["hire_days"])) for m in months), Fraction(0))
        )
        entry.update(
            margin_percent=percent(int(entry["profit_cents"]), int(entry["net_revenue_cents"])),
            writeoff_rate_percent=percent(
                int(entry["writeoff_cents"]), int(entry["gross_revenue_cents"])
            ),
        )
        entry.update(
            profit_trend(
                months,
                value_key="profit_cents",
                stem="profit",
                sign_counts=True,
                active=lambda m: bool(
                    m["charge_count"] or m["writeoff_cents"] or m["depreciation_cents"]
                ),
            )
        )
        entry["reasons"] = profit_flags(
            (
                ("loss_making", entry["profit_cents"] < 0),
                ("profit_declining", entry["direction"] == "declining"),
            )
        )
        entry["reasons"] += profit_flags(
            (
                ("writeoff_present", bool(entry["writeoff_cents"])),
                ("provisional_rentals", bool(entry["provisional_rental_count"])),
            )
        )
        entry["reasons"] += profit_flags((("no_activity", not entry["active_month_count"]),))
        entries.append(entry)
    entries = profit_ranked(entries, "customer_code", "profit_cents", "net_revenue_cents")
    total_profit = profit_total(entries, "profit_cents")
    for entry in entries:
        entry["share_of_fleet_profit_percent"] = percent(int(entry["profit_cents"]), total_profit)
    return entries


def profit_customer_totals(entries: list[Entry], sum_keys: tuple[str, ...]) -> Entry:
    """Report totals for the customer profit trend."""
    totals: Entry = dict(
        customer_count=len(entries),
        active_customer_count=sum(1 for e in entries if e["active_month_count"]),
    )
    totals.update(
        profitable_customer_count=sum(1 for e in entries if e["profit_cents"] > 0),
        loss_making_customer_count=sum(1 for e in entries if e["profit_cents"] < 0),
    )
    totals.update(
        rental_count=profit_total(entries, "rental_count"),
        provisional_rental_count=profit_total(entries, "provisional_rental_count"),
    )
    totals["direction_counts"] = direction_counts(
        entries, ("improving", "stable", "declining", "insufficient_data")
    )
    totals.update(month_sums(entries, sum_keys))
    totals["margin_percent"] = percent(
        int(totals["profit_cents"]), int(totals["net_revenue_cents"])
    )
    return totals


def profit_depot_band(net: int, operating: int) -> str:
    """Operating-margin band: strong/healthy/thin/break-even/loss."""
    if net <= 0:
        return "no_revenue"
    margin = Fraction(operating, net)
    if margin > 0:
        return threshold_band(
            margin, ((Fraction(1, 4), "strong"), (Fraction(1, 10), "healthy")), "thin"
        )
    return "break_even" if margin == 0 else "loss_making"


def profit_depot_allocations(
    store: Store, start_text: str, end_text: str, bucket: Callable[[], Entry]
) -> tuple[dict[tuple[str, str], Entry], dict[str, Entry]]:
    """Depot and fleet monthly buckets for operating profit."""
    monthly: dict[tuple[str, str], Entry] = {}
    fleet: dict[str, Entry] = {}

    def pair(code: str, month: str) -> tuple[Entry, Entry]:
        return (
            monthly.setdefault((code, month), bucket()),
            fleet.setdefault(month, bucket()),
        )

    def add_charge(cell: Entry, kind: str, cents: int, cid: int, rid: int) -> None:
        cell["gross_revenue_cents" if cents > 0 else "credits_cents"] += abs(cents)
        cell["net_revenue_cents"] += cents
        cell[f"{kind}_cents"] += cents
        cell["charge_ids"].add(cid)
        cell["rental_ids"].add(rid)

    def on_charge(cid: int, charge: Any) -> None:
        add_charge(
            fleet.setdefault(charge.month, bucket()),
            charge.kind,
            charge.amount_cents,
            cid,
            charge.rental_id,
        )
        shares = (
            [
                (line.depot_code, part)
                for part, line in split_parts(charge.amount_cents, charge.lines)
            ]
            if charge.lines
            else [(UNATTRIBUTED, charge.amount_cents)]
        )
        for depot_code, cents in shares:
            add_charge(
                monthly.setdefault((depot_code, charge.month), bucket()),
                charge.kind,
                cents,
                cid,
                charge.rental_id,
            )

    def on_writeoff(_index: int, payment: Any) -> None:
        for cell in pair(UNATTRIBUTED, payment.month):
            cell["writeoff_cents"] += payment.amount_cents
            cell["writeoff_count"] += 1

    def on_order(order: Any) -> None:
        if order.status not in ("done", "scheduled", "in_progress"):
            return
        done = order.status == "done"
        cost_key = "maintenance_cents" if done else "committed_maintenance_cents"
        count_key = "maintenance_order_count" if done else "committed_maintenance_order_count"
        for cell in pair(order.depot_code, order.month):
            cell[cost_key] += order.cost_cents
            cell[count_key] += 1

    profit_events(store, start_text, end_text, on_charge, on_writeoff, on_order)
    for cell in [*monthly.values(), *fleet.values()]:
        cell["gross_profit_cents"] = cell["net_revenue_cents"] - cell["maintenance_cents"]
        cell["operating_profit_cents"] = cell["gross_profit_cents"] - cell["writeoff_cents"]
    return monthly, fleet


def profit_depot_blank_month(
    segment: Mapping[str, Any], sum_keys: tuple[str, ...], count_keys: tuple[str, ...]
) -> Entry:
    """Zero-filled depot profit month."""
    return dict(
        month=segment["month"],
        complete=segment["complete"],
        **dict.fromkeys(sum_keys, 0),
        **dict.fromkeys(count_keys, 0),
        charge_count=0,
        rental_count=0,
    )


def profit_depot_rates(entry: Entry) -> None:
    """Margin and share percents for a depot profit row."""
    net = int(entry["net_revenue_cents"])
    entry["operating_margin_percent"] = percent(int(entry["operating_profit_cents"]), net)
    entry["maintenance_share_percent"] = percent(int(entry["maintenance_cents"]), net)
    entry["credit_rate_percent"] = percent(
        int(entry["credits_cents"]), int(entry["gross_revenue_cents"])
    )


def profit_depot_reasons(entry: Mapping[str, Any]) -> list[str]:
    """Reason flags for one depot profit entry."""
    gross, net = int(entry["gross_revenue_cents"]), int(entry["net_revenue_cents"])
    share_change = entry["share_change_points"]
    coefficient = entry["coefficient_of_variation_percent"]
    reasons = profit_flags(
        (
            ("declining", entry["direction"] == "declining"),
            ("loss_making", int(entry["operating_profit_cents"]) < 0),
            ("no_revenue", not entry["charge_count"]),
        )
    )
    reasons += profit_flags(
        (
            ("credits_high", gross > 0 and int(entry["credits_cents"]) * 10 > gross),
            ("maintenance_high", net > 0 and int(entry["maintenance_cents"]) * 2 > net),
        )
    )
    reasons += profit_flags(
        (
            ("writeoffs_present", bool(entry["writeoff_count"])),
            ("share_falling", share_change is not None and share_change < -5),
        )
    )
    reasons += profit_flags(
        (
            ("volatile", coefficient is not None and coefficient > 50),
            ("inactive_depot", not entry["active"] and entry["depot_code"] != UNATTRIBUTED),
        )
    )
    return reasons


class ProfitKitMonth(ChargeShareAccumulator):
    """One kit's monthly profit accumulator."""

    charge_kinds = CHARGE_KINDS

    def __init__(self) -> None:
        super().__init__()
        self.maintenance_cents = 0
        self.maintenance_orders = 0
        self.writeoff_cents = 0
        self.writeoff_ids: set[int] = set()

    @property
    def active(self) -> bool:
        return bool(self.charge_ids or self.maintenance_orders or self.writeoff_ids)


profit_kit_walk = money_walk_fn("profit", percent)
profit_kit_trend = money_trend_fn(
    "profit",
    "active",
    streak_mode="longest",
    volatility_mode="decimal",
    momentum_percent=percent,
    sign_counts="head",
)


def profit_kit_month_row(
    segment: Mapping[str, Any], acc: ProfitKitMonth, depreciation: int
) -> Entry:
    """One kit profit month row from its accumulator."""
    direct = acc.maintenance_cents + depreciation + acc.writeoff_cents
    profit = acc.net_cents - direct
    row: Entry = {}
    profit_put(
        row,
        "month month_start month_end complete gross_cents credits_cents net_cents",
        (
            segment["month"],
            segment["month_start"],
            segment["month_end"],
            segment["complete"],
            acc.gross_cents,
            acc.credits_cents,
            acc.net_cents,
        ),
    )
    profit_put(
        row,
        "whole_kit_net_cents partial_net_cents whole_kit_share_percent maintenance_cents",
        (
            acc.whole_kit_net_cents,
            acc.net_cents - acc.whole_kit_net_cents,
            percent(acc.whole_kit_net_cents, acc.net_cents),
            acc.maintenance_cents,
        ),
    )
    profit_put(
        row,
        "maintenance_orders depreciation_cents writeoff_cents direct_costs_cents",
        (acc.maintenance_orders, depreciation, acc.writeoff_cents, direct),
    )
    profit_put(
        row,
        "profit_cents margin_percent charge_count rental_count whole_kit_rentals",
        (
            profit,
            percent(profit, acc.net_cents),
            len(acc.charge_ids),
            len(acc.rental_ids),
            len(acc.whole_rental_ids),
        ),
    )
    profit_put(
        row,
        "partial_rentals writeoff_count active",
        (len(acc.rental_ids - acc.whole_rental_ids), len(acc.writeoff_ids), acc.active),
    )
    for kind in CHARGE_KINDS:
        row[f"{kind}_cents"] = acc.by_kind[kind]
    return row


def profit_kit_entry(
    kit: Entry,
    components: list[Entry],
    monthly: dict[str, ProfitKitMonth],
    segments: list[Entry],
    window_seconds: int,
    life_years: int,
) -> Entry:
    """One kit profit entry with months, band and flags."""
    replacement = sum(int(component["replacement_cents"]) for component in components)
    months = [
        profit_kit_month_row(
            segment,
            monthly[str(segment["month"])],
            rounded_cents(
                Fraction(replacement * int(segment["seconds"]), life_years * 365 * 86400)
            ),
        )
        for segment in segments
    ]
    profit_kit_walk(months)
    reading = profit_kit_trend(months)
    gross, credits = profit_total(months, "gross_cents"), profit_total(months, "credits_cents")
    net, whole = gross - credits, profit_total(months, "whole_kit_net_cents")
    maintenance = profit_total(months, "maintenance_cents")
    depreciation, writeoff = (
        profit_total(months, "depreciation_cents"),
        profit_total(months, "writeoff_cents"),
    )
    direct = maintenance + depreciation + writeoff
    profit = net - direct
    rental_ids: set[int] = set()
    whole_rental_ids: set[int] = set()
    charge_ids: set[int] = set()
    for acc in monthly.values():
        rental_ids |= acc.rental_ids
        whole_rental_ids |= acc.whole_rental_ids
        charge_ids |= acc.charge_ids
    count = len(components)
    unrentable = any(c["status"] in ("retired", "lost") for c in components)
    per_day = Fraction(86400, window_seconds)
    entry: Entry = {}
    profit_put(
        entry,
        "kit_code kit_name rank component_count empty has_unrentable_component",
        (kit["code"], kit["name"], None, count, count == 0, unrentable),
    )
    profit_put(
        entry,
        "replacement_value_cents gross_revenue_cents credits_cents net_revenue_cents",
        (replacement, gross, credits, net),
    )
    profit_put(
        entry,
        "whole_kit_net_cents partial_net_cents whole_kit_share_percent maintenance_cents",
        (whole, net - whole, percent(whole, net), maintenance),
    )
    profit_put(
        entry,
        "maintenance_orders depreciation_cents writeoff_cents direct_costs_cents",
        (profit_total(months, "maintenance_orders"), depreciation, writeoff, direct),
    )
    profit_put(
        entry,
        "profit_cents margin_percent return_on_replacement_percent",
        (profit, percent(profit, net), percent(profit, replacement)),
    )
    profit_put(
        entry,
        "revenue_per_kit_day_cents profit_per_kit_day_cents charge_count rental_count",
        (
            None if not count else rounded(net * per_day),
            None if not count else rounded(profit * per_day),
            len(charge_ids),
            len(rental_ids),
        ),
    )
    profit_put(
        entry,
        "whole_kit_rentals partial_rentals band",
        (
            len(whole_rental_ids),
            len(rental_ids - whole_rental_ids),
            "empty"
            if not count
            else "profitable"
            if profit > 0
            else "break_even"
            if profit == 0
            else "loss_making",
        ),
    )
    entry["flags"] = profit_flags(
        (
            ("empty", count == 0),
            ("has_unrentable_component", unrentable),
            ("declining", reading["direction"] == "declining"),
        )
    )
    entry["flags"] += profit_flags(
        (
            ("loss_making", bool(count) and profit < 0),
            ("no_revenue", bool(count) and net <= 0),
            ("writeoff_present", bool(writeoff)),
        )
    )
    entry["flags"] += profit_flags(
        (
            ("never_hired_whole", bool(count and rental_ids and not whole_rental_ids)),
            ("mostly_partial", bool(count) and net - whole > whole and net > 0),
        )
    )
    entry["flags"] += profit_flags(
        (("silent_latest_month", bool(count and months and not months[-1]["active"])),)
    )
    entry.update(months=months, **reading)
    for kind in CHARGE_KINDS:
        entry[f"{kind}_cents"] = profit_total(months, f"{kind}_cents")
    return entry


def profit_kit_totals(entries: list[Entry], fleet_months: list[Entry]) -> Entry:
    """Report totals for the kit profit trend."""
    reading = profit_kit_trend(fleet_months)
    result: Entry = {}
    profit_put(
        result,
        "kit_count empty_kit_count component_slots",
        (
            len(entries),
            sum(1 for e in entries if e["empty"]),
            sum(int(e["component_count"]) for e in entries),
        ),
    )
    result.update(
        {
            f"{band}_count": sum(1 for e in entries if e["band"] == band)
            for band in ("profitable", "break_even", "loss_making")
        }
    )
    result.update(
        {
            f"{d}_count": sum(1 for e in entries if e["direction"] == d)
            for d in ("improving", "stable", "declining", "insufficient_data")
        }
    )
    profit_put(
        result,
        "window_gross_cents window_credits_cents window_net_cents",
        (
            profit_total(fleet_months, "gross_cents"),
            profit_total(fleet_months, "credits_cents"),
            profit_total(fleet_months, "net_cents"),
        ),
    )
    profit_put(
        result,
        "unattributed_net_cents fleet_slope_cents_per_month fleet_direction",
        (
            profit_total(fleet_months, "unattributed_net_cents"),
            reading["slope_cents_per_month"],
            reading["direction"],
        ),
    )
    profit_put(
        result,
        "fleet_mean_monthly_profit_cents fleet_momentum_cents fleet_volatility_cents",
        (
            reading["mean_monthly_profit_cents"],
            reading["momentum_cents"],
            reading["volatility_cents"],
        ),
    )
    profit_put(
        result,
        "fleet_peak_month fleet_trough_month",
        (reading["peak_month"], reading["trough_month"]),
    )
    for field in (
        "net_revenue",
        "gross_revenue",
        "credits",
        "whole_kit_net",
        "partial_net",
        "maintenance",
        "depreciation",
        "writeoff",
        "direct_costs",
        "profit",
    ):
        key = {
            "net_revenue": "kit_attributed_net_cents",
            "gross_revenue": "kit_gross_cents",
            "credits": "kit_credits_cents",
        }.get(
            field,
            f"kit_{field}_cents"
            if field in ("maintenance", "depreciation", "writeoff", "direct_costs", "profit")
            else f"{field}_cents",
        )
        result[key] = profit_total(entries, f"{field}_cents")
    attributed = result["kit_attributed_net_cents"]
    result["whole_kit_share_percent"] = percent(result["whole_kit_net_cents"], attributed)
    result["margin_percent"] = percent(result["kit_profit_cents"], attributed)
    return result


def profit_kit_components(
    store: Store, kit_ids: set[int]
) -> tuple[dict[int, list[Entry]], dict[int, list[int]], dict[int, set[int]]]:
    """Kit components, kits per asset, and component sets."""
    components_by_kit: dict[int, list[Entry]] = {kit_id: [] for kit_id in kit_ids}
    kits_by_asset: dict[int, list[int]] = {}
    for row in store.fetch_all(
        "SELECT ki.kit_id AS kit_id, a.id AS asset_id, a.status AS status, "
        "a.replacement_cents AS replacement_cents FROM kit_items ki "
        "JOIN assets a ON a.id = ki.asset_id ORDER BY ki.kit_id, a.code"
    ):
        kit_id = int(row["kit_id"])
        if kit_id in kit_ids:
            components_by_kit[kit_id].append(dict(row))
            kits_by_asset.setdefault(int(row["asset_id"]), []).append(kit_id)
    component_sets = {
        kit_id: {int(c["asset_id"]) for c in components}
        for kit_id, components in components_by_kit.items()
    }
    return components_by_kit, kits_by_asset, component_sets


def profit_kit_cohort(
    store: Store,
    start_text: str,
    end_text: str,
    month_names: list[str],
    kit_ids: set[int],
    kits_by_asset: dict[int, list[int]],
    component_sets: dict[int, set[int]],
) -> tuple[dict[int, dict[str, ProfitKitMonth]], dict[str, ProfitKitMonth], int, int, int]:
    """Monthly kit accumulators from charges, write-offs, orders."""
    monthly: dict[int, dict[str, ProfitKitMonth]] = {
        kit_id: {name: ProfitKitMonth() for name in month_names} for kit_id in kit_ids
    }
    fleet = {name: ProfitKitMonth() for name in month_names}
    window_writeoff = unlinked_writeoff = window_maintenance = 0

    def on_charge(charge_id: int, charge: Any) -> None:
        amount = charge.amount_cents
        fleet[charge.month].add_share(
            amount, amount, charge.kind, charge_id, charge.rental_id, False
        )
        if not charge.lines:
            fleet[charge.month].unattributed_net_cents += amount
            return
        line_assets = {line.asset_id for line in charge.lines}
        for cents, line in split_parts(amount, charge.lines):
            for kit_id in kits_by_asset.get(line.asset_id, []):
                whole = bool(component_sets[kit_id]) and component_sets[kit_id] <= line_assets
                monthly[kit_id][charge.month].add_share(
                    amount, cents, charge.kind, charge_id, charge.rental_id, whole
                )

    def on_writeoff(payment_id: int, payment: Any) -> None:
        nonlocal window_writeoff, unlinked_writeoff
        amount = payment.amount_cents
        window_writeoff += amount
        fleet[payment.month].writeoff_cents += amount
        fleet[payment.month].writeoff_ids.add(payment_id)
        if not payment.lines:
            unlinked_writeoff += amount
            return
        for cents, line in split_parts(amount, payment.lines):
            for kit_id in kits_by_asset.get(line.asset_id, []):
                acc = monthly[kit_id][payment.month]
                acc.writeoff_cents += cents
                acc.writeoff_ids.add(payment_id)

    def on_order(order: Any) -> None:
        nonlocal window_maintenance
        if order.status != "done":
            return
        window_maintenance += order.cost_cents
        fleet[order.month].maintenance_cents += order.cost_cents
        fleet[order.month].maintenance_orders += 1
        for kit_id in kits_by_asset.get(order.asset_id, []):
            acc = monthly[kit_id][order.month]
            acc.maintenance_cents += order.cost_cents
            acc.maintenance_orders += 1

    profit_events(store, start_text, end_text, on_charge, on_writeoff, on_order)
    return monthly, fleet, window_writeoff, unlinked_writeoff, window_maintenance


def profit_kit_fleet_months(
    entries: list[Entry],
    segments: list[Entry],
    fleet: dict[str, ProfitKitMonth],
) -> list[Entry]:
    """Fleet months for the kit profit trend, kit sums beside."""
    fleet_months = [profit_kit_month_row(s, fleet[str(s["month"])], 0) for s in segments]
    for index, (row, segment) in enumerate(zip(fleet_months, segments, strict=True)):
        kit_months = [entry["months"][index] for entry in entries]
        row["unattributed_net_cents"] = fleet[str(segment["month"])].unattributed_net_cents
        sums = month_sums(
            kit_months,
            profit_keys(
                "net_cents maintenance_cents depreciation_cents writeoff_cents profit_cents "
                "whole_kit_net_cents"
            ),
        )
        row["kit_attributed_net_cents"] = sums["net_cents"]
        for field in ("maintenance", "depreciation", "writeoff", "profit"):
            row[f"kit_{field}_cents"] = sums[f"{field}_cents"]
        row["active_kits"] = sum(1 for month in kit_months if month["active"])
        row["whole_kit_net_cents"] = sums["whole_kit_net_cents"]
        row["partial_net_cents"] = row["kit_attributed_net_cents"] - row["whole_kit_net_cents"]
        row["whole_kit_share_percent"] = percent(
            row["whole_kit_net_cents"], row["kit_attributed_net_cents"]
        )
        row["profit_cents"] = row["kit_profit_cents"]
        row["active"] = any(month["active"] for month in kit_months)
    profit_kit_walk(fleet_months)
    return fleet_months


# Damage metric assemblers: the cohort, entry and totals builders
# behind trend.metrics.damage, beside the booking and profit ones
# above. The metric file keeps damage's fields, meanings and
# wiring; the assembly of its five scopes lives here.

DAMAGE_SEVERE_NET_CENTS = 50000
DAMAGE_OPEN = {"open_damaged": 0, "open_net_cents": 0}
DamageTarget = tuple[Any, int, int, int, bool, Callable[[Entry], None] | None]
_DAMAGE_SUMS = (
    "(SELECT COALESCE(SUM(amount_cents), 0) FROM charges WHERE charges.rental_id"
    " = rentals.id AND charges.kind = 'damage' AND charges.amount_cents > 0) AS gross_cents,"
    " (SELECT COALESCE(SUM(amount_cents), 0) FROM charges WHERE charges.rental_id"
    " = rentals.id AND charges.kind = 'damage' AND charges.amount_cents < 0) AS credits_cents,"
    " (SELECT COUNT(*) FROM charges WHERE charges.rental_id = rentals.id"
    " AND charges.kind = 'damage') AS charges "
)


def damage_rate_trend_fn(
    event: str, names: str, clean: bool = False
) -> Callable[[list[Entry], list[str]], Entry]:
    return rate_series_trend_fn(
        numerator_keys=(event,),
        denominator_key="returns",
        names=names,
        direction_fn=returns_direction,
        extra=(lambda r, d: {"clean": r - d}) if clean else None,
    )


damage_trend_fn = damage_rate_trend_fn(
    "damaged",
    "returns damaged damage_rate_percent returned_months"
    " months_with_damage longest_damage_streak longest_clean_streak",
    True,
)
damage_kit_raw_trend = damage_rate_trend_fn(
    "late",
    "returns late late_rate_percent returned_months"
    " months_with_late longest_late_streak longest_clean_streak",
)
damage_asset_blank = blank_month_fn(
    ("max_net_cents returns damaged charges gross_cents credits_cents net_cents severe",),
    set_keys=("customers",),
)
damage_category_blank = cohort_blank_fn(
    ("set", "customers"),
    (
        "zero",
        "max_net_cents returns lines damaged charges gross_cents credits_cents net_cents severe",
    ),
)
damage_kit_blank = cohort_blank_fn(
    ("set", "customers"),
    ("zero", "max_net_cents"),
    ("list", "gross_shares"),
    ("zero", "returns whole whole_damaged damaged charges gross_cents credits_cents"),
    ("zero", "net_cents severe claims claimed_cents"),
)


def damage_total(rows: Sequence[Mapping[str, Any]], key: str) -> int:
    return sum(int(row[key]) for row in rows)


def damage_sums(rows: Sequence[Mapping[str, Any]], spec: str) -> dict[str, int]:
    return month_sums(rows, spec.split())


def damage_parts(amount: int, lines: Sequence[Any]) -> list[int]:
    return [part for part, _line in split_parts(amount, lines)] if lines else []


def damage_pick(spec: str, values: Mapping[str, Any]) -> Entry:
    """A report row in spec order: ``out:source`` pairs over values."""
    return {pair.split(":")[0]: values[pair.split(":")[1]] for pair in spec.split()}


def damage_prefixed(prefix: str, values: Mapping[str, Any]) -> Entry:
    return {f"{prefix}_{key}": value for key, value in values.items()}


def damage_keys(spec: str) -> tuple[str, ...]:
    return tuple(spec.split())


def damage_checks(
    entry: Mapping[str, Any], direction: str | None, kit: bool = False
) -> tuple[Any, ...]:
    """The damage flags every scope shares, in report order."""
    rate = entry["_exact_rate"]
    head = (
        ()
        if direction is None
        else (
            (direction in ("strong_worsening", "worsening"), "rate_worsening"),
            (direction in ("strong_improvement", "improving"), "rate_improving"),
        )
    )
    fully = (int(entry["gross_cents"]) > 0 and int(entry["net_cents"]) <= 0, "fully_credited")
    credits = (int(entry["credits_cents"]) < 0 and int(entry["net_cents"]) > 0, "credits_present")
    if kit:
        fully = (int(entry["gross_cents"]) > 0 and int(entry["net_cents"]) == 0, "fully_credited")
        credits = (int(entry["credits_cents"]) < 0, "credits_present")
    checks = (
        *head,
        (int(entry["damaged"]) == 0, "no_damage"),
        (rate is not None and rate >= 25 and int(entry["returns"]) >= 4, "high_damage_rate"),
        (int(entry["severe"]) > 0, "severe_damage"),
    )
    if kit:
        return (
            *checks,
            credits,
            fully,
            (int(entry["damaged"]) > 0 and int(entry["claims"]) == 0, "no_claims"),
            (int(entry["whole_returns"]) == 0, "never_whole"),
        )
    return (*checks, fully, credits)


damage_asset_reasons = asset_rate_reasons_fn(
    "no_returns",
    lambda e: damage_checks(e, None),
    tail=lambda e: (int(e["open_damaged"]) > 0, "open_damage"),
)
damage_category_reasons = rate_reasons_fn(
    kit=False,
    tail_key="open_damaged",
    tail_label="open_damage",
    checks=lambda e, d: damage_checks(e, d),
)
damage_kit_reasons = rate_reasons_fn(
    kit=True,
    tail_key="open_damaged",
    tail_label="open_damage",
    checks=lambda e, d: damage_checks(e, d, True),
)


def damage_load(store: Store, where: str, params: tuple[str, ...]) -> list[Entry]:
    """Rentals matching ``where``, damage sums and lines in split order."""
    rows = store.fetch_all(
        "SELECT rentals.id AS rental_id, reservations.customer_id AS customer_id,"
        " customers.code AS customer_code, rentals.returned_at AS returned_at,"
        " lines.asset_id AS asset_id, assets.code AS asset_code, depots.code AS depot_code,"
        " categories.code AS category_code, " + _DAMAGE_SUMS + "FROM rentals"
        " JOIN reservations ON reservations.id = rentals.reservation_id"
        " JOIN customers ON customers.id = reservations.customer_id"
        " LEFT JOIN reservation_lines AS lines ON lines.reservation_id = rentals.reservation_id"
        " LEFT JOIN assets ON assets.id = lines.asset_id"
        " LEFT JOIN depots ON depots.id = assets.depot_id"
        " LEFT JOIN categories ON categories.id = assets.category_id WHERE "
        + where
        + " ORDER BY rentals.id, depots.code, assets.code",
        params,
    )
    rentals: dict[int, Entry] = {}
    keys = "rental_id customer_id customer_code returned_at gross_cents credits_cents charges"
    for row in rows:
        rental = rentals.setdefault(
            int(row["rental_id"]), {**{k: row[k] for k in keys.split()}, "lines": []}
        )
        if row["asset_id"] is not None:
            rental["lines"].append(row)
    return list(rentals.values())


def damage_returned(store: Store, starts: datetime, ends: datetime) -> list[Entry]:
    return damage_load(
        store,
        "rentals.status = 'returned' AND rentals.returned_at >= ? AND rentals.returned_at < ?",
        (format_instant(starts), format_instant(ends)),
    )


def damage_still_out(store: Store, ends: datetime) -> list[Entry]:
    return damage_load(
        store, "rentals.status = 'out' AND rentals.checked_out_at < ?", (format_instant(ends),)
    )


def damage_claims(store: Store, starts: datetime, ends: datetime) -> list[Entry]:
    return store.fetch_all(
        "SELECT cl.rental_id, cl.asset_id, cl.claimed_cents, cl.assessed_cents, cl.status"
        " FROM claims cl JOIN rentals r ON r.id = cl.rental_id WHERE r.status = 'returned'"
        " AND r.returned_at >= ? AND r.returned_at < ?",
        (format_instant(starts), format_instant(ends)),
    )


def damage_position(rental: Entry, month_index: Mapping[tuple[int, int], int]) -> int:
    returned = parse_instant(str(rental["returned_at"]))
    return month_index[(returned.year, returned.month)]


def damage_kit_touched(
    rental: Entry, components: dict[Any, Any], kits_of: dict[Any, Any]
) -> dict[int, tuple[list[int], bool]]:
    asset_ids = [int(line["asset_id"]) for line in rental["lines"]]
    touched = {kit_id for asset_id in asset_ids for kit_id in kits_of.get(asset_id, [])}
    result = {}
    for kit_id in touched:
        members = {int(m["asset_id"]) for m in components[kit_id]}
        held = [i for i, asset_id in enumerate(asset_ids) if asset_id in members]
        result[kit_id] = (held, bool(members) and members <= set(asset_ids))
    return result


def damage_targets(
    rental: Entry,
    mode: str,
    depot: str | None,
    category: str | None,
    components: dict[Any, Any] | None,
    kits_of: dict[Any, Any] | None,
    side: Entry | None,
    month_index: Mapping[tuple[int, int], int],
) -> list[DamageTarget]:
    """Whose bucket one returned rental lands in, per scope mode."""
    lines = rental["lines"]
    gross, credits, charges = (
        int(rental["gross_cents"]),
        int(rental["credits_cents"]),
        int(rental["charges"]),
    )
    damaged = gross > 0
    gross_parts, credit_parts = damage_parts(gross, lines), damage_parts(credits, lines)
    if mode == "asset":
        return [
            (str(line["asset_code"]), gross_parts[i], credit_parts[i], charges, damaged, None)
            for i, line in enumerate(lines)
        ]
    if mode == "depot":
        if category is not None and (not lines or lines[0]["category_code"] != category):
            return []

        def extra(month: Entry) -> None:
            for line in lines:
                month["lines"] += 1
                month["assets"].add(str(line["asset_code"]))

        key = str(lines[0]["depot_code"]) if lines else "unattributed"
        return [(key, gross, credits, charges, damaged, extra)]
    if mode == "kit":
        touched = damage_kit_touched(rental, components or {}, kits_of or {})
        if not touched or side is None:
            return []
        position = damage_position(rental, month_index)
        side["positions"][int(rental["rental_id"])] = position
        side["distinct"][position] += 1
        side["distinct_damaged"][position] += 1 if damaged else 0
        result: list[DamageTarget] = []
        for kit_id, (held, whole) in touched.items():
            gross_share = sum(gross_parts[i] for i in held)
            credit_share = sum(credit_parts[i] for i in held)

            def kit_extra(month: Entry, whole: bool = whole, share: int = gross_share) -> None:
                month["whole"] += 1 if whole else 0
                if damaged:
                    month["whole_damaged"] += 1 if whole else 0
                    month["gross_shares"].append(share)

            result.append((kit_id, gross_share, credit_share, charges, damaged, kit_extra))
        return result
    matched = [line for line in lines if depot is None or line["depot_code"] == depot]
    if depot is not None and not matched:
        return []
    per_category: dict[str, list[int]] = {}
    for line, gross_part, credit_part in zip(lines, gross_parts, credit_parts, strict=True):
        if depot is not None and line["depot_code"] != depot:
            continue
        bucket = per_category.setdefault(str(line["category_code"]), [0, 0, 0])
        bucket[0] += 1
        bucket[1] += gross_part
        bucket[2] += credit_part

    def category_extra(count: int) -> Callable[[Entry], None]:
        return lambda month: month.__setitem__("lines", int(month["lines"]) + count)

    if lines:
        result = [
            (
                "_fleet",
                sum(v[1] for v in per_category.values()),
                sum(v[2] for v in per_category.values()),
                charges,
                damaged,
                category_extra(len(matched)),
            )
        ]
    else:
        result = [
            ("_fleet", gross, credits, charges, damaged, category_extra(0)),
            ("_unattributed", gross, credits, charges, damaged, category_extra(0)),
        ]
    return result + [
        (code, v[1], v[2], charges, damaged, category_extra(v[0]))
        for code, v in per_category.items()
    ]


def damage_collect(
    rentals: list[Entry],
    month_index: Mapping[tuple[int, int], int],
    blank: Callable[[], Entry],
    mode: str,
    depot: str | None = None,
    category: str | None = None,
    components: dict[Any, Any] | None = None,
    kits_of: dict[Any, Any] | None = None,
    side: Entry | None = None,
) -> dict[Any, list[Entry]]:
    """Fold returned rentals into per-key month buckets, one scope mode."""
    buckets: dict[Any, list[Entry]] = {}
    for rental in rentals:
        position = damage_position(rental, month_index)
        targets = damage_targets(
            rental, mode, depot, category, components, kits_of, side, month_index
        )
        for key, gross, credits, charges, damaged, extra in targets:
            month = buckets.setdefault(key, [blank() for _ in month_index])[position]
            if "customers" in month:
                month["customers"].add(int(rental["customer_id"]))
            for name, value in (
                ("returns", 1),
                ("damaged", 1 if damaged else 0),
                ("charges", charges),
                ("gross_cents", gross),
                ("credits_cents", credits),
                ("net_cents", gross + credits),
                ("severe", 1 if gross + credits >= DAMAGE_SEVERE_NET_CENTS else 0),
            ):
                month[name] += value
            month["max_net_cents"] = max(int(month["max_net_cents"]), gross + credits)
            if extra is not None:
                extra(month)
    return buckets


def damage_open_targets(
    rental: Entry,
    mode: str,
    depot: str | None,
    category: str | None,
    components: dict[Any, Any] | None,
    kits_of: dict[Any, Any] | None,
) -> list[tuple[Any, int]]:
    lines = rental["lines"]
    net = int(rental["gross_cents"]) + int(rental["credits_cents"])
    net_parts = damage_parts(net, lines)
    if mode == "asset":
        return [(str(line["asset_code"]), net_parts[i]) for i, line in enumerate(lines)]
    if mode == "depot":
        if category is not None and (not lines or lines[0]["category_code"] != category):
            return []
        return [(str(lines[0]["depot_code"]) if lines else "unattributed", net)]
    if mode == "kit":
        touched = damage_kit_touched(rental, components or {}, kits_of or {})
        return [(kit_id, sum(net_parts[i] for i in held)) for kit_id, (held, _w) in touched.items()]
    if depot is not None and not [line for line in lines if line["depot_code"] == depot]:
        return []
    result = [
        (str(line["category_code"]), part)
        for line, part in zip(lines, net_parts, strict=True)
        if depot is None or line["depot_code"] == depot
    ]
    return [("_fleet", sum(amount for _k, amount in result) if lines else net), *result]


def damage_open(
    rentals: list[Entry],
    mode: str,
    depot: str | None = None,
    category: str | None = None,
    components: dict[Any, Any] | None = None,
    kits_of: dict[Any, Any] | None = None,
) -> tuple[dict[Any, dict[str, int]], int]:
    """Open damage per key from still-out rentals, plus rentals counted."""
    result: dict[Any, dict[str, int]] = {}
    counted = 0
    for rental in rentals:
        if int(rental["gross_cents"]) <= 0:
            continue
        amounts: dict[Any, int] = {}
        for key, amount in damage_open_targets(rental, mode, depot, category, components, kits_of):
            amounts[key] = amounts.get(key, 0) + amount
        if not amounts:
            continue
        counted += 1
        for key, amount in amounts.items():
            entry = result.setdefault(key, dict(DAMAGE_OPEN))
            entry["open_damaged"] += 1
            entry["open_net_cents"] += amount
    return result, counted


def damage_entry(
    head: Entry,
    months: list[Entry],
    labels: Sequence[str],
    fleet_damaged: int,
    fleet_net: int,
    open_damage: Mapping[str, int],
    average: float | None,
    mode: str,
) -> Entry:
    entry = dict(head)
    entry.update(
        damage_entry_fields(
            months,
            damage_trend_fn(months, list(labels)),
            fleet_damaged,
            fleet_net,
            open_damage,
            average,
            lines_first=mode == "category",
            with_assets=mode == "depot",
        )
    )
    entry["months"] = damage_entry_months(
        months, labels, lines_in_head=mode == "category", with_assets=mode == "depot"
    )
    return entry


def damage_rank(entries: list[Entry], code_key: str) -> list[Entry]:
    return rank_entries(entries, lambda e: (-int(e["damaged"]), -int(e["net_cents"]), e[code_key]))


def damage_report(
    starts: datetime,
    ends: datetime,
    head: Entry,
    segments: Sequence[tuple[int, int, int]],
    labels: Sequence[str],
    exposure: Sequence[int],
    month_fn: Callable[[int], Entry],
    entries_key: str,
    entries: list[Entry],
    totals: Entry,
    with_exposure: bool = True,
) -> Entry:
    months = [
        {
            **month_head(y, m, labels, exposure, pos, with_exposure=with_exposure),
            **month_fn(pos),
        }
        for pos, (y, m, _s) in enumerate(segments)
    ]
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        **head,
        "months": months,
        entries_key: entries,
        "totals": totals,
    }


damage_customer_raw = pooled_rate_trend_fn(
    "returns late on_time late_rate_percent returned_months late_months longest_late_streak",
    "no_returns no_late_returns",
)
DAMAGE_CUSTOMER_RENAMES = {
    "late": "damaged",
    "on_time": "undamaged",
    "late_rate_percent": "damage_rate_percent",
    "late_months": "damage_months",
    "longest_late_streak": "longest_damage_streak",
}
DAMAGE_KIT_RENAMES = {
    "late": "damaged",
    "late_rate_percent": "damage_rate_percent",
    "months_with_late": "months_with_damage",
    "longest_late_streak": "longest_damage_streak",
}
damage_blank_series = blank_series_fn(
    damage_keys("returns damaged gross credits claims claimed assessed recovery")
)


def damage_renamed(trend: Entry, renames: Mapping[str, str]) -> Entry:
    return {renames.get(key, key): value for key, value in trend.items()}


def damage_customer_trend_fn(
    returns: list[int], damaged: list[int], fleet: list[int], labels: list[str]
) -> Entry:
    trend = damage_renamed(
        damage_customer_raw(returns, damaged, fleet, labels), DAMAGE_CUSTOMER_RENAMES
    )
    if trend["direction"] == "no_late_returns":
        trend["direction"] = "no_damage"
    return trend


def damage_kit_trend_fn(months: list[Entry], labels: list[str]) -> Entry:
    shim = [{"returns": month["returns"], "late": month["damaged"]} for month in months]
    return damage_renamed(damage_kit_raw_trend(shim, labels), DAMAGE_KIT_RENAMES)


def damage_customer_reasons(entry: Mapping[str, Any]) -> list[str]:
    direction = str(entry["direction"])
    if direction == "no_returns":
        return ["blocked_customer", "no_returns"] if entry["blocked"] else ["no_returns"]
    rate = entry["damage_rate_percent"]
    return flags(
        [
            (bool(entry["blocked"]), "blocked_customer"),
            (direction in ("strong_worsening", "worsening"), "damage_rate_rising"),
            (direction in ("strong_improving", "improving"), "damage_rate_falling"),
            (rate is not None and rate >= 30, "high_damage_rate"),
            (int(entry["damaged"]) >= 3, "repeat_damage"),
            (int(entry["max_gross_cents"] or 0) >= 200_000, "severe_damage"),
            (int(entry["damage_credits_cents"]) > 0, "credits_present"),
            (int(entry["damaged"]) > 0 and int(entry["claims"]) == 0, "no_claims"),
            *rate_reason_tail(entry, "returned_months"),
        ]
    )


def damage_customer_entries(
    customers: list[tuple[str, bool]],
    by_customer: dict[str, dict[str, list[int]]],
    gross_by: dict[str, list[int]],
    settled_by: dict[str, int],
    fleet_damaged: list[int],
    labels: list[str],
    count: int,
) -> list[Entry]:
    ranked: list[Entry] = []
    for code, blocked in customers:
        series = by_customer.get(code, damage_blank_series(count))
        trend = damage_customer_trend_fn(
            series["returns"], series["damaged"], fleet_damaged, labels
        )
        gross, credits = sum(series["gross"]), sum(series["credits"])
        amounts = sorted(gross_by.get(code, []))
        median: float | None = None
        if amounts:
            middle = len(amounts) // 2
            median = (
                float(amounts[middle])
                if len(amounts) % 2
                else float(Fraction(amounts[middle - 1] + amounts[middle], 2))
            )
        severity = {name: 0 for name, _low, _high in SEVERITY_BANDS}
        for amount in amounts:
            for name, low, high in SEVERITY_BANDS:
                if amount >= low and (high is None or amount < high):
                    severity[name] += 1
                    break
        values = {
            **trend,
            **{f"series_{k}": sum(v) for k, v in series.items()},
            "code": code,
            "blocked": blocked,
            "months_touched": count,
            "share": percent(int(trend["damaged"]), sum(fleet_damaged)),
            "gross": gross,
            "credits": credits,
            "net": gross - credits,
            "mean": (
                rounded_places(Fraction(gross, int(trend["damaged"]))) if trend["damaged"] else None
            ),
            "median": median,
            "max_gross": max(amounts) if amounts else None,
            "severity": severity,
            "settled": settled_by.get(code, 0),
            "recovery_pct": percent(sum(series["recovery"]), sum(series["claimed"])),
        }
        entry = damage_pick(
            "customer_code:code blocked:blocked months_touched:months_touched"
            " share_percent:share damage_gross_cents:gross damage_credits_cents:credits"
            " damage_net_cents:net mean_gross_cents:mean median_gross_cents:median"
            " max_gross_cents:max_gross severity:severity claims:series_claims"
            " claimed_cents:series_claimed assessed_cents:series_assessed"
            " settled_claims:settled recovery_cents:series_recovery"
            " recovery_percent:recovery_pct",
            values,
        )
        entry.update(trend)
        entry["months"] = [
            damage_pick(
                "label:label returns:returns damaged:damaged undamaged:undamaged"
                " damage_rate_percent:rate share_percent:share damage_gross_cents:gross"
                " damage_credits_cents:credits damage_net_cents:net claims:claims"
                " claimed_cents:claimed",
                {
                    **{k: v[pos] for k, v in series.items()},
                    "label": labels[pos],
                    "undamaged": series["returns"][pos] - series["damaged"][pos],
                    "rate": percent(series["damaged"][pos], series["returns"][pos]),
                    "share": percent(series["damaged"][pos], fleet_damaged[pos]),
                    "net": series["gross"][pos] - series["credits"][pos],
                },
            )
            for pos in range(count)
        ]
        entry["reasons"] = damage_customer_reasons(entry)
        ranked.append(entry)

    def rank_key(entry: Entry) -> tuple[int, Fraction, int, str]:
        rate = (
            Fraction(int(entry["damaged"]), int(entry["returns"]))
            if entry["returns"]
            else Fraction(-1)
        )
        return (
            -int(entry["damaged"]),
            -rate,
            -int(entry["damage_net_cents"]),
            str(entry["customer_code"]),
        )

    return rank_entries(ranked, rank_key)


def damage_depot_blank() -> Entry:
    return depot_bucket(damage_asset_blank)


def damage_depot_reasons(entry: Mapping[str, Any]) -> list[str]:
    direction = str(entry["direction"])
    flags = [] if entry["active"] else ["inactive_depot"]
    rentable = int(entry["rentable_assets"]) == 0 and entry["depot_code"] != "unattributed"
    if direction == "no_returns":
        flags.append("no_returns")
        if rentable:
            flags.append("no_rentable_assets")
    else:
        checks = (*damage_checks(entry, direction), (rentable, "no_rentable_assets"))
        flags += [name for applies, name in checks if applies]
    if int(entry["open_damaged"]) > 0:
        flags.append("open_damage")
    return flags


def damage_depot_entries(
    shapes: list[Entry],
    cohort: Mapping[str, list[Entry]],
    open_damage: Mapping[str, Entry],
    labels: list[str],
    fleet_damaged: int,
    fleet_net: int,
) -> list[Entry]:
    entries = []
    for shape in shapes:
        code = str(shape["depot_code"])
        months = cohort.get(code, [damage_depot_blank() for _ in labels])
        damaged, net = damage_total(months, "damaged"), damage_total(months, "net_cents")
        entry = damage_entry(
            {**shape, "months_touched": len(labels)},
            months,
            labels,
            fleet_damaged,
            fleet_net,
            open_damage.get(code, DAMAGE_OPEN),
            per_unit(net, damaged),
            "depot",
        )
        entry["reasons"] = damage_depot_reasons(entry)
        entries.append(entry)
    return damage_rank(entries, "depot_code")


def damage_depot_totals(ctx: Entry, rate_totals_tail_fn: Callable[..., Entry]) -> Entry:
    entries, cohort, trend, worst = ctx["entries"], ctx["cohort"], ctx["fleet_trend"], ctx["worst"]
    return {
        **damage_pick(
            "returns:returns damaged:damaged clean:clean damage_rate_percent:damage_rate_percent",
            trend,
        ),
        **damage_sums(
            entries,
            "charges gross_cents credits_cents net_cents severe open_damaged open_net_cents",
        ),
        **rate_totals_tail_fn(
            ctx,
            with_key="depots_with_damage",
            with_count=sum(
                1 for e in entries if int(e["damaged"]) > 0 and e["depot_code"] != "unattributed"
            ),
            unattributed_key="unattributed_returns",
            unattributed_value=damage_total(cohort["unattributed"], "returns")
            if "unattributed" in cohort
            else 0,
            slope_name="fleet_slope_points_per_month",
            highest_name="highest_rate_depot",
            highest_value=str(worst["depot_code"]) if worst else None,
        ),
    }


def damage_kit_entries(
    kits: list[Mapping[str, Any]],
    components: dict[int, list[Entry]],
    tallies: Mapping[int, list[Entry]],
    open_damage: Mapping[int, Mapping[str, Any]],
    labels: list[str],
    fleet_damaged: int,
) -> list[Entry]:
    entries = []
    for kit in kits:
        kit_id = int(kit["id"])
        months = tallies[kit_id]
        trend = damage_kit_trend_fn(months, labels)
        damaged, whole = int(trend["damaged"]), damage_total(months, "whole")
        amounts = [int(amount) for month in months for amount in month["gross_shares"]]
        gross = damage_total(months, "gross_cents")
        entry: Entry = {
            **kit_entry_head(kit, components[kit_id]),
            "months_touched": len(labels),
        }
        values = {
            **trend,
            **damage_sums(months, "charges credits_cents net_cents severe claims claimed_cents"),
            **open_damage[kit_id],
            "whole": whole,
            "partial_returns": int(trend["returns"]) - whole,
            "whole_damaged": damage_total(months, "whole_damaged"),
            "partial_damaged": damaged - damage_total(months, "whole_damaged"),
            "undamaged": int(trend["returns"]) - damaged,
            "share": percent(damaged, fleet_damaged),
            "gross": gross,
            "mean": per_unit(gross, damaged),
            "max_gross": max(amounts) if amounts else None,
            "max_net": max(int(month["max_net_cents"]) for month in months),
            "customers": len(set().union(*(month["customers"] for month in months))),
        }
        entry.update(
            damage_pick(
                "whole_returns:whole partial_returns:partial_returns"
                " whole_damaged:whole_damaged partial_damaged:partial_damaged"
                " undamaged:undamaged share_of_damaged_percent:share gross_cents:gross"
                " mean_gross_cents:mean max_gross_cents:max_gross max_net_cents:max_net"
                " charges:charges credits_cents:credits_cents net_cents:net_cents severe:severe"
                " claims:claims claimed_cents:claimed_cents customers:customers"
                " open_damaged:open_damaged open_net_cents:open_net_cents",
                values,
            )
        )
        entry.update(trend)
        entry["months"] = [
            {
                "label": labels[pos],
                **month_ints(
                    months[pos],
                    "returns whole damaged whole_damaged charges gross_cents"
                    " credits_cents net_cents severe claims claimed_cents",
                ),
                "partial": int(months[pos]["returns"]) - int(months[pos]["whole"]),
                "damage_rate_percent": percent(
                    int(months[pos]["damaged"]), int(months[pos]["returns"])
                ),
                "customers": len(months[pos]["customers"]),
            }
            for pos in range(len(labels))
        ]
        entry["reasons"] = damage_kit_reasons(entry)
        entries.append(entry)
    return damage_rank(entries, "kit_code")


def damage_category_entries(
    register: list[Entry],
    buckets: Mapping[str, list[Entry]],
    segments: Sequence[tuple[int, int, int]],
    labels: list[str],
    attributed_damaged: int,
    attributed_net: int,
    open_map: Mapping[str, Mapping[str, int]],
) -> list[Entry]:
    """Ranked category damage entries from the register."""
    entries = []
    for row in register:
        code = str(row["code"])
        months = buckets.get(code, [damage_category_blank() for _ in segments])
        damaged, net = damage_total(months, "damaged"), damage_total(months, "net_cents")
        head = {
            "category_code": code,
            "assets": int(row["assets"]),
            "rentable_assets": int(row["rentable"] or 0),
            "months_touched": len(segments),
        }
        average = rounded_places(Fraction(net, damaged)) if damaged else None
        entry = damage_entry(
            head,
            months,
            labels,
            attributed_damaged,
            attributed_net,
            open_map.get(code, DAMAGE_OPEN),
            average,
            "category",
        )
        entry["reasons"] = damage_category_reasons(entry)
        entries.append(entry)
    return damage_rank(entries, "category_code")


def damage_category_totals(
    entries: list[Entry],
    fleet: list[Entry],
    unattributed: list[Entry],
    fleet_open: Mapping[str, int],
    trend: Entry,
    attributed_damaged: int,
    attributed_net: int,
    segments: Sequence[tuple[int, int, int]],
    direction_counts: Entry,
    fastest: Entry | None,
    worst: Entry | None,
) -> Entry:
    """Report totals for the category damage trend."""
    values = {
        **trend,
        **damage_prefixed(
            "entry",
            damage_sums(
                entries,
                "returns charges gross_cents credits_cents severe open_damaged open_net_cents",
            ),
        ),
        **damage_prefixed(
            "fleet", damage_sums(fleet, "lines charges gross_cents credits_cents net_cents severe")
        ),
        **damage_prefixed("unatt", damage_sums(unattributed, "returns damaged net_cents")),
        **damage_prefixed("open", fleet_open),
        "attributed_damaged": attributed_damaged,
        "attributed_net": attributed_net,
        "months_touched": len(segments),
        "complete": sum(complete_flags(segments)),
        "categories": len(entries),
        "with_damage": sum(1 for e in entries if int(e["damaged"]) > 0),
        "direction_counts": direction_counts,
        "fastest": str(fastest["category_code"]) if fastest else None,
        "worst": str(worst["category_code"]) if worst else None,
    }
    return damage_pick(
        "returns:returns attributed_returns:entry_returns unattributed_returns:unatt_returns"
        " unattributed_damaged:unatt_damaged unattributed_net_cents:unatt_net_cents"
        " lines:fleet_lines damaged:damaged attributed_damaged:attributed_damaged clean:clean"
        " damage_rate_percent:damage_rate_percent charges:fleet_charges"
        " attributed_charges:entry_charges gross_cents:fleet_gross_cents"
        " gross_share_cents:entry_gross_cents credits_cents:fleet_credits_cents"
        " credits_share_cents:entry_credits_cents net_cents:fleet_net_cents"
        " net_share_cents:attributed_net severe:fleet_severe attributed_severe:entry_severe"
        " open_damaged:open_open_damaged attributed_open_damaged:entry_open_damaged"
        " open_net_cents:open_open_net_cents open_net_share_cents:entry_open_net_cents"
        " months_touched:months_touched complete_months:complete categories:categories"
        " categories_with_damage:with_damage fleet_direction:direction"
        " fleet_slope_points_per_month:slope_points_per_month"
        " direction_counts:direction_counts fastest_worsening_category:fastest"
        " highest_rate_category:worst",
        values,
    )


def damage_customer_cohort(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: Mapping[tuple[int, int], int],
    count: int,
    depot: str | None,
    category: str | None,
) -> tuple[dict[str, dict[str, list[int]]], dict[str, list[int]], dict[str, int], int]:
    """Per-customer monthly series from returned rentals and claims."""
    claims: dict[int, Entry] = {}
    for row in damage_claims(store, starts, ends):
        claim = claims.setdefault(
            int(row["rental_id"]),
            {"claims": 0, "claimed": 0, "assessed": 0, "settled": 0, "recovery": 0},
        )
        claim["claims"] += 1
        claim["claimed"] += int(row["claimed_cents"])
        claim["assessed"] += int(row["assessed_cents"] or 0)
        if row["status"] == "settled":
            claim["settled"] += 1
            claim["recovery"] += int(row["assessed_cents"] or 0)
    by_customer: dict[str, dict[str, list[int]]] = {}
    gross_by: dict[str, list[int]] = {}
    settled_by: dict[str, int] = {}
    unattributed = 0
    for rental in damage_returned(store, starts, ends):
        first = rental["lines"][0] if rental["lines"] else None
        if depot is not None and (first is None or first["depot_code"] != depot):
            continue
        if category is not None and (first is None or first["category_code"] != category):
            continue
        unattributed += 1 if first is None else 0
        pos, code = damage_position(rental, month_index), str(rental["customer_code"])
        series = by_customer.setdefault(code, damage_blank_series(count))
        claim, gross = claims.get(int(rental["rental_id"]), {}), int(rental["gross_cents"])
        series["returns"][pos] += 1
        series["gross"][pos] += gross
        series["credits"][pos] += -int(rental["credits_cents"])
        for key in ("claims", "claimed", "assessed", "recovery"):
            series[key][pos] += int(claim.get(key, 0))
        settled_by[code] = settled_by.get(code, 0) + int(claim.get("settled", 0))
        if gross > 0:
            series["damaged"][pos] += 1
            gross_by.setdefault(code, []).append(gross)
    return by_customer, gross_by, settled_by, unattributed


def damage_customer_totals(
    ranked: list[Entry],
    customers: list[tuple[str, bool]],
    fleet: dict[str, list[int]],
    settled_by: Mapping[str, int],
    unattributed: int,
    segments: Sequence[tuple[int, int, int]],
    trend: Entry,
    direction_counts: Entry,
    worsening: Entry | None,
    improving: Entry | None,
) -> Entry:
    """Report totals for the customer damage trend."""
    top = ranked[0] if ranked and int(ranked[0]["damaged"]) > 0 else None
    concentration = None
    if sum(fleet["damaged"]) > 0:
        squares = (Fraction(int(e["damaged"]) * 100, sum(fleet["damaged"])) ** 2 for e in ranked)
        concentration = rounded_places(sum(squares, Fraction(0)))
    values = {
        **{f"fleet_{k}": sum(v) for k, v in fleet.items()},
        "undamaged": sum(fleet["returns"]) - sum(fleet["damaged"]),
        "rate": percent(sum(fleet["damaged"]), sum(fleet["returns"])),
        "net": sum(fleet["gross"]) - sum(fleet["credits"]),
        "settled": sum(settled_by.values()),
        "unattributed": unattributed,
        "months_touched": len(segments),
        "complete": sum(complete_flags(segments)),
        "customers": len(customers),
        "with_returns": sum(1 for e in ranked if int(e["returns"]) > 0),
        "with_damage": sum(1 for e in ranked if int(e["damaged"]) > 0),
        "blocked_damage": sum(1 for e in ranked if e["blocked"] and int(e["damaged"]) > 0),
        "repeat": sum(1 for e in ranked if int(e["damaged"]) >= 3),
        "direction": trend["direction"],
        "slope": trend["slope_points_per_month"],
        "direction_counts": direction_counts,
        "worsening": str(worsening["customer_code"]) if worsening else None,
        "improving": str(improving["customer_code"]) if improving else None,
        "top": str(top["customer_code"]) if top else None,
        "top_share": top["share_percent"] if top else None,
        "hhi": concentration,
    }
    return damage_pick(
        "returns:fleet_returns damaged:fleet_damaged undamaged:undamaged"
        " damage_rate_percent:rate damage_gross_cents:fleet_gross"
        " damage_credits_cents:fleet_credits damage_net_cents:net claims:fleet_claims"
        " claimed_cents:fleet_claimed assessed_cents:fleet_assessed settled_claims:settled"
        " recovery_cents:fleet_recovery unattributed_returns:unattributed"
        " months_touched:months_touched complete_months:complete customers:customers"
        " customers_with_returns:with_returns customers_with_damage:with_damage"
        " blocked_customers_with_damage:blocked_damage repeat_damage_customers:repeat"
        " fleet_direction:direction fleet_slope_points_per_month:slope"
        " direction_counts:direction_counts fastest_worsening_customer:worsening"
        " most_improving_customer:improving top_damage_customer:top"
        " top_damage_share_percent:top_share damage_concentration_hhi:hhi",
        values,
    )


def damage_kit_cohort(
    store: Store,
    starts: datetime,
    ends: datetime,
    segments: Sequence[tuple[int, int, int]],
    month_index: Mapping[tuple[int, int], int],
    components: dict[int, list[Entry]],
    kits_of: dict[int, list[int]],
) -> tuple[dict[int, list[Entry]], Entry, dict[int, dict[str, Any]], int, list[Entry]]:
    """Kit tallies, side counts, open damage and fleet months."""
    side: dict[str, Any] = {
        "positions": {},
        "distinct": [0] * len(segments),
        "distinct_damaged": [0] * len(segments),
    }
    tallies: dict[int, list[Entry]] = damage_collect(
        damage_returned(store, starts, ends),
        month_index,
        damage_kit_blank,
        "kit",
        components=components,
        kits_of=kits_of,
        side=side,
    )
    for kit_id in components:
        tallies.setdefault(kit_id, [damage_kit_blank() for _ in segments])
    for row in damage_claims(store, starts, ends):
        if int(row["rental_id"]) not in side["positions"]:
            continue
        for kit_id in kits_of.get(int(row["asset_id"]), []):
            month = tallies[kit_id][int(side["positions"][int(row["rental_id"])])]
            month["claims"] += 1
            month["claimed_cents"] += int(row["claimed_cents"])
    open_map, distinct_open = damage_open(
        damage_still_out(store, ends), "kit", components=components, kits_of=kits_of
    )
    open_damage = {kit_id: open_map.get(kit_id, dict(DAMAGE_OPEN)) for kit_id in components}
    fleet = cohort_fleet_months(
        damage_kit_blank,
        tallies.values(),
        [{"year": y, "month": m, "seconds": s} for y, m, s in segments],
        union_keys=("customers",),
        max_keys=("max_net_cents",),
    )
    return tallies, side, open_damage, distinct_open, fleet


def damage_kit_totals(
    entries: list[Entry],
    trend: Entry,
    side: Entry,
    distinct_open: int,
    segments: Sequence[tuple[int, int, int]],
    direction_counts: Entry,
    fastest: Entry | None,
    worst: Entry | None,
) -> Entry:
    """Report totals for the kit damage trend."""
    values = {
        **trend,
        **damage_prefixed(
            "entry",
            damage_sums(
                entries,
                "charges gross_cents credits_cents net_cents severe claims claimed_cents"
                " open_damaged open_net_cents",
            ),
        ),
        "distinct_returns": sum(side["distinct"]),
        "distinct_damaged": sum(side["distinct_damaged"]),
        "undamaged": int(trend["returns"]) - int(trend["damaged"]),
        "distinct_open": distinct_open,
        "months_touched": len(segments),
        "complete": sum(complete_flags(segments)),
        "kits": len(entries),
        "with_damage": sum(1 for e in entries if int(e["damaged"]) > 0),
        "empty": sum(1 for e in entries if e["empty"]),
        "direction_counts": direction_counts,
        "fastest": str(fastest["kit_code"]) if fastest else None,
        "worst": str(worst["kit_code"]) if worst else None,
    }
    return damage_pick(
        "returns:returns distinct_returns:distinct_returns damaged:damaged"
        " distinct_damaged:distinct_damaged undamaged:undamaged"
        " damage_rate_percent:damage_rate_percent charges:entry_charges"
        " gross_cents:entry_gross_cents credits_cents:entry_credits_cents"
        " net_cents:entry_net_cents severe:entry_severe claims:entry_claims"
        " claimed_cents:entry_claimed_cents open_damaged:entry_open_damaged"
        " open_net_cents:entry_open_net_cents distinct_open_damaged:distinct_open"
        " months_touched:months_touched complete_months:complete kits:kits"
        " kits_with_damage:with_damage empty_kits:empty fleet_direction:direction"
        " fleet_slope_points_per_month:slope_points_per_month"
        " direction_counts:direction_counts fastest_worsening_kit:fastest"
        " highest_rate_kit:worst",
        values,
    )


# Utilization metric assemblers: the window, series, week and kit
# builders behind trend.metrics.utilization, beside the booking,
# profit and damage ones above. The metric file keeps
# utilization's fields, meanings and wiring.

UTILIZATION_SECONDS_PER_WEEK = 604800
utilization_moment = moment_fn("explicit")


def utilization_sums(rows: list[Entry]) -> dict[str, int]:
    return {
        f"{k}_seconds": sum(row[f"{k}_seconds"] for row in rows) for k in UTILIZATION_SPLIT_KEYS
    }


def utilization_total(rows: Any, key: str) -> int:
    return sum(int(row[key]) for row in rows)


def utilization_monthly_window(starts_at: Any, ends_at: Any, limit: int | None) -> Any:
    start, end = (
        utilization_moment(starts_at, field="starts_at"),
        utilization_moment(ends_at, field="ends_at"),
    )
    if end <= start or end - start > timedelta(days=MAX_WINDOW_DAYS):
        raise ValidationError("window must be positive and within ten years", code="bad_window")
    return start, end, checked_limit(limit)


def utilization_weekly_window(anchor: datetime, count: int, message: str) -> Any:
    try:
        end = (anchor - timedelta(days=anchor.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start = end - count * WEEK
    except OverflowError as exc:
        raise ValidationError(message, code="bad_time") from exc
    return start, end, [start + i * WEEK for i in range(count)]


def utilization_series(p: list[Fraction], single: bool = False) -> Any:
    if not p:
        return None, None, None, None, None, None, None
    exact = p[-1] - p[0] if len(p) > 1 or single else None
    slope = slope_values(p) if len(p) > 1 or single else None
    peak = max(range(len(p)), key=lambda i: p[i])
    trough = min(range(len(p)), key=lambda i: p[i])
    direction = None if exact is None else "up" if exact > 0 else "down" if exact < 0 else "flat"
    return (
        shown_percent(p[0]),
        shown_percent(p[-1]),
        shown_percent(exact),
        shown_percent(slope),
        direction,
        peak,
        trough,
    )


def utilization_ranked(entries: Any, x: dict[str, Fraction | None], k: str) -> Any:
    def key(e: Any) -> Any:
        return x[e[k]] is None, -(x[e[k]] or Fraction(0)), -e["booked_seconds"], e[k]

    return rank_entries(entries, key)


def utilization_week(
    ws: datetime, booked: int, cap: int, prev: Any, pcts: Any, kit: bool = False
) -> Any:
    p = utilization_percent(booked, cap)
    if p is not None:
        pcts.append(p)
    d = p - prev if p is not None and prev is not None else None
    keys = tuple(f"{'component_' if kit else ''}{k}_seconds" for k in ("booked", "capacity"))
    w: Entry = {
        "week_start": format_instant(ws),
        "week_end": format_instant(ws + WEEK),
        keys[0]: booked,
        keys[1]: cap,
    }
    w.update(utilization_percent=shown_percent(p), delta_percentage_points=shown_percent(d))
    w.update(direction=None if d is None else "up" if d > 0 else "down" if d < 0 else "flat")
    return w, p


def utilization_booked_lines(store: Store, start: datetime, end: datetime, ids: set[int]) -> Any:
    raw: dict[int, list[tuple[datetime, datetime]]] = {}
    lines: list[tuple[int, int, datetime, datetime]] = []
    query = (
        "SELECT rl.reservation_id, rl.asset_id, MAX(r.starts_at, ?) AS clipped_start, "
        "MIN(r.ends_at, ?) AS clipped_end FROM reservation_lines rl "
        "JOIN reservations r ON r.id = rl.reservation_id "
        "WHERE r.status IN ('confirmed', 'fulfilled') AND r.starts_at < ? AND r.ends_at > ? "
        "ORDER BY rl.asset_id, clipped_start, clipped_end"
    )
    bounds = (format_instant(start), format_instant(end))
    for row in store.fetch_all(query, (bounds[0], bounds[1], bounds[1], bounds[0])):
        asset_id = int(row["asset_id"])
        if asset_id in ids:
            clipped = (
                parse_instant(str(row["clipped_start"])),
                parse_instant(str(row["clipped_end"])),
            )
            raw.setdefault(asset_id, []).append(clipped)
            lines.append((int(row["reservation_id"]), asset_id, *clipped))
    return raw, lines


def utilization_totals(
    head: Entry, n: int, sums: Any, es: Any, best: Any, worst: Any, scope: str
) -> Entry:
    totals: Entry = {**head, "month_count": n, **sums}
    u = totals.update
    u(
        utilization_percent=shown_percent(
            utilization_percent(sums["booked_seconds"], sums["exposure_seconds"])
        )
    )
    u(band_counts={name: sum(e["band"] == name for e in es) for name in UTILIZATION_BANDS})
    u(
        direction_counts={
            name: sum(e["direction"] == name for e in es) for name in UTILIZATION_DIRECTIONS
        }
    )
    u(**{f"best_{scope}": best, f"worst_{scope}": worst})
    return totals


def utilization_kit_row(
    kit: Entry, components: Any, booked: Any, raw_lines: Any, starts: Any
) -> Entry:
    count = len(components)
    comp_ids = {int(c["asset_id"]) for c in components}
    week_rows: list[Entry] = []
    pcts: list[Fraction] = []
    whole_pcts: list[Fraction] = []
    prev = None
    for ws in starts:
        we = ws + WEEK
        stretches = [
            clipped_intervals(booked.get(int(c["asset_id"]), []), ws, we) for c in components
        ]
        comp_booked = sum(interval_seconds(s) for s in stretches)
        cap = count * UTILIZATION_SECONDS_PER_WEEK
        if count:
            whole_stretches = stretches[0]
            for s in stretches[1:]:
                whole_stretches = intersect(whole_stretches, s)
            whole_seconds = interval_seconds(whole_stretches)
            any_seconds = interval_seconds(merged_intervals([x for s in stretches for x in s]))
        else:
            whole_seconds = any_seconds = 0
        whole_percent = (
            utilization_percent(whole_seconds, UTILIZATION_SECONDS_PER_WEEK) if count else None
        )
        if whole_percent is not None:
            whole_pcts.append(whole_percent)
        reservations: dict[int, set[int]] = {}
        lines = 0
        for reservation_id, asset_id, line_start, line_end in raw_lines:
            if asset_id in comp_ids and line_start < we and line_end > ws:
                lines += 1
                reservations.setdefault(reservation_id, set()).add(asset_id)
        w, prev = utilization_week(ws, comp_booked, cap, prev, pcts, kit=True)
        u = w.update
        u(whole_kit_seconds=whole_seconds, whole_kit_percent=shown_percent(whole_percent))
        u(any_component_seconds=any_seconds, partial_seconds=any_seconds - whole_seconds)
        u(
            idle_seconds=UTILIZATION_SECONDS_PER_WEEK - any_seconds,
            active_components=sum(bool(s) for s in stretches),
        )
        u(reservation_lines=lines)
        u(whole_kit_reservations=sum(p == comp_ids for p in reservations.values()))
        u(partial_reservations=sum(p != comp_ids for p in reservations.values()) if comp_ids else 0)
        week_rows.append(w)
    total_booked = utilization_total(week_rows, "component_booked_seconds")
    total_cap = utilization_total(week_rows, "component_capacity_seconds")
    total_whole = utilization_total(week_rows, "whole_kit_seconds")
    total_partial = utilization_total(week_rows, "partial_seconds")
    total_any = utilization_total(week_rows, "any_component_seconds")
    slope = slope_values(pcts) if len(pcts) >= 2 else None
    band = "insufficient_data" if slope is None else "stable"
    if slope is not None and abs(slope) >= 1:
        band = "improving" if slope > 0 else "declining"
    first, last, change, _s, direction, peak, trough = utilization_series(pcts)
    _, _, whole_change, whole_slope, _, _, _ = utilization_series(whole_pcts)
    idle_weeks = [row["any_component_seconds"] == 0 for row in week_rows]
    longest_idle = activity_streaks(0 if idle else 1 for idle in idle_weeks)[1]
    current_idle = sum(1 for _ in takewhile(lambda idle: idle, reversed(idle_weeks)))
    has_unrentable = any(c["status"] in ("retired", "lost") for c in components)
    reasons = flags(
        [
            (count == 0, "empty"),
            (band == "declining", "declining"),
            (bool(count and week_rows[-1]["any_component_seconds"] == 0), "idle_latest_week"),
            (bool(count and total_whole == 0 and total_any > 0), "never_whole"),
            (total_partial > total_whole and total_any > 0, "mostly_partial"),
            (has_unrentable, "unrentable_component"),
        ]
    )
    e: Entry = {"kit_code": kit["code"], "kit_name": kit["name"], "rank": None}
    u = e.update
    u(component_count=count, empty=count == 0, has_unrentable_component=has_unrentable)
    u(component_booked_seconds=total_booked, component_capacity_seconds=total_cap)
    u(
        utilization_percent=shown_percent(utilization_percent(total_booked, total_cap)),
        whole_kit_seconds=total_whole,
    )
    u(
        whole_kit_percent=shown_percent(
            utilization_percent(total_whole, len(week_rows) * UTILIZATION_SECONDS_PER_WEEK)
        )
        if count
        else None
    )
    u(any_component_seconds=total_any, partial_seconds=total_partial)
    u(idle_seconds=utilization_total(week_rows, "idle_seconds"), first_week_percent=first)
    u(last_week_percent=last, change_percentage_points=change, direction=direction)
    u(slope_percentage_points_per_week=shown_percent(slope))
    u(whole_kit_change_percentage_points=whole_change, trend=band)
    u(whole_kit_slope_percentage_points_per_week=whole_slope)
    u(peak_week_start=format_instant(starts[peak]) if peak is not None else None)
    u(trough_week_start=format_instant(starts[trough]) if trough is not None else None)
    u(active_weeks=sum(row["any_component_seconds"] > 0 for row in week_rows))
    u(idle_weeks=sum(idle_weeks), longest_idle_streak_weeks=longest_idle)
    u(current_idle_streak_weeks=current_idle)
    u(whole_kit_reservations=utilization_total(week_rows, "whole_kit_reservations"))
    u(partial_reservations=utilization_total(week_rows, "partial_reservations"))
    u(reasons=reasons, weeks=week_rows, _s=slope)
    u(_u=utilization_percent(total_booked, total_cap) if count else None)
    return e


UTILIZATION_WEEKLY_KEYS = (
    "week_start",
    "week_end",
    "booked_seconds",
    "capacity_seconds",
    "utilization_percent",
    "delta_percentage_points",
    "direction",
    "active_assets",
    "reservation_lines",
)
UTILIZATION_KIT_KEYS = (
    "week_start",
    "week_end",
    "component_booked_seconds",
    "component_capacity_seconds",
    "utilization_percent",
    "delta_percentage_points",
    "direction",
    "whole_kit_seconds",
    "whole_kit_percent",
    "any_component_seconds",
    "partial_seconds",
    "idle_seconds",
    "active_components",
    "reservation_lines",
    "whole_kit_reservations",
    "partial_reservations",
)


def utilization_rows_fn(scope: str) -> Any:
    """Flat-rows reader for one utilization scope."""
    period_keys = (
        UTILIZATION_WEEKLY_KEYS
        if scope == "wc"
        else UTILIZATION_KIT_KEYS
        if scope == "kit"
        else None
    )
    entries_key = (
        "categories" if scope in ("wc", "category") else "assets" if scope == "asset" else None
    )
    periods_key = "weeks" if scope in ("wc", "kit") else "months"
    code = {"wc": "category_code", "kit": "kit_code"}.get(scope)
    name = "category" if scope == "wc" else scope
    special = {"wc": "utilization_trend", "kit": "kit_utilization_trend_report"}
    message = "report must come from " + special.get(scope, f"the {scope} trend")
    if scope == "asset":
        entry_fields: tuple[str, ...] = ("asset_code", "depot_code", "category_code")
        message = "report must come from the monthly trend"
    elif code:
        entry_fields = (code,)
    else:
        entry_fields = (f"{scope}_code", "rank", "direction", "band")
    kwargs: Entry = dict(entry_fields=entry_fields, entries_key=entries_key)
    kwargs.update(periods_key=periods_key, required_entry_keys=(entry_fields[0],))
    kwargs.update(required_period_keys=period_keys or ("month",))
    return scoped_rows_fn(name, message, period_keys, **kwargs)
