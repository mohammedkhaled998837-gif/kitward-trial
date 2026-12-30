"""Shared support for the monthly trend reports."""

from __future__ import annotations

import inspect
import math
import re
from calendar import month_name, monthrange
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any, NamedTuple, Protocol, TypeVar

from kitward import markers
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store, registered_code
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import bounded_whole, require_code

Instant = datetime | str

MAX_LIMIT = 1000

MAX_WINDOW_DAYS = 3660

MONEY_DIRECTIONS = ("growing", "stable", "declining", "insufficient_data")

WORSENING_DIRECTIONS = (
    "strong_worsening",
    "worsening",
    "stable",
    "improving",
    "strong_improvement",
    "insufficient_data",
)

IMPROVING_DIRECTIONS = (
    "strong_worsening",
    "worsening",
    "stable",
    "improving",
    "strong_improving",
    "insufficient_data",
)

RISING_DIRECTIONS = (
    "strong_rising",
    "rising",
    "stable",
    "falling",
    "strong_falling",
    "insufficient_data",
)

BOOKING_DIRECTIONS = (
    "strong_growth",
    "growing",
    "stable",
    "declining",
    "strong_decline",
    "insufficient_data",
    "no_bookings",
)
DEMAND_DIRECTIONS = (
    "strong_growth",
    "growing",
    "stable",
    "declining",
    "strong_decline",
    "insufficient_data",
    "no_demand",
)
RETURN_DIRECTIONS = (*WORSENING_DIRECTIONS, "no_returns")

MONTH_NAMES = tuple(month_name[1:])


class TrendCall(NamedTuple):
    """One trend report call: the store, its window and the keyword
    options that report accepts, each at the report's own default."""

    store: Store
    starts_at: Instant
    ends_at: Instant
    depot_code: str | None = None
    category_code: str | None = None
    customer_code: str | None = None
    kit_code: str | None = None
    asset_code: str | None = None
    limit: int | None = None
    tax_percent: int = 0
    life_years: int = 10


# Keyword option -> (annotation as written, default). One table for
# every trend report signature; a report names only its own options,
# in its own order, and the generated function carries exactly those.
_TREND_OPTION_SPECS: dict[str, tuple[str, Any]] = {
    "depot_code": ("str | None", None),
    "category_code": ("str | None", None),
    "customer_code": ("str | None", None),
    "kit_code": ("str | None", None),
    "asset_code": ("str | None", None),
    "limit": ("int | None", None),
    "tax_percent": ("int", 0),
    "life_years": ("int", 10),
}


def trend_report(
    *options: str,
) -> Callable[[Callable[[TrendCall], dict[str, Any]]], Callable[..., dict[str, Any]]]:
    """Generate one trend report from its spec: the keyword ``options``
    it accepts, in order. The decorated body keeps the report's name
    and docstring and reads one :class:`TrendCall`; the generated
    function keeps the written signature (store, window, then those
    options keyword-only at their defaults)."""

    def decorate(impl: Callable[[TrendCall], dict[str, Any]]) -> Callable[..., dict[str, Any]]:
        name = impl.__name__

        def report(
            store: Store, starts_at: Instant, ends_at: Instant, **given: Any
        ) -> dict[str, Any]:
            for key in given:
                if key not in options:
                    raise TypeError(f"{name}() got an unexpected keyword argument {key!r}")
            return impl(TrendCall(store, starts_at, ends_at, **given))

        parameters = [
            inspect.Parameter("store", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation="Store"),
            inspect.Parameter(
                "starts_at", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation="Instant"
            ),
            inspect.Parameter(
                "ends_at", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation="Instant"
            ),
        ]
        annotations: dict[str, Any] = {
            "store": "Store",
            "starts_at": "Instant",
            "ends_at": "Instant",
        }
        for option in options:
            annotation, default = _TREND_OPTION_SPECS[option]
            parameters.append(
                inspect.Parameter(
                    option,
                    inspect.Parameter.KEYWORD_ONLY,
                    default=default,
                    annotation=annotation,
                )
            )
            annotations[option] = annotation
        annotations["return"] = "dict[str, Any]"
        report.__name__ = name
        report.__qualname__ = name
        report.__module__ = impl.__module__
        report.__doc__ = impl.__doc__
        report.__annotations__ = annotations
        report.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
            parameters, return_annotation="dict[str, Any]"
        )
        return report

    return decorate


def full_month_seconds(year: int, month: int) -> int:
    """Seconds in the whole calendar month (UTC, so no clock shifts)."""
    return monthrange(year, month)[1] * 86400


def category_depot_filters(
    store: Store, category_code: str | None, depot_code: str | None
) -> tuple[str | None, str | None]:
    """Optional category/depot filters, each named code checked to exist."""
    category, depot = known_filter_codes(
        store,
        ((category_code, "category_code", "category"), (depot_code, "depot_code", "depot")),
    )
    return category, depot


def checked_asset_codes(asset_codes: Sequence[str]) -> list[str]:
    """One preview selection: a bounded, non-empty list of asset codes."""
    if isinstance(asset_codes, (str, bytes)) or not isinstance(asset_codes, Sequence):
        raise ValidationError("asset_codes must be a list of codes, not one code", code="bad_code")
    if len(asset_codes) > MAX_LIMIT:
        raise ValidationError(
            f"a preview names at most {MAX_LIMIT} assets, got {len(asset_codes)}",
            code="selection_too_large",
        )
    codes = [require_code(code, field="asset_code") for code in asset_codes]
    if not codes:
        raise ValidationError("a preview needs at least one asset", code="empty_selection")
    return codes


def known_code(store: Store, table: str, code: str | None, *, field: str) -> str | None:
    """An optional filter code that must name an existing row."""
    if code is None:
        return None
    return registered_code(
        store,
        table,
        code,
        field=field,
        message="{field} {code} does not exist",
        error_code=f"{field}_not_found",
    )


def maintenance_reasons(
    entry: Mapping[str, Any],
    *,
    head_extra: list[str] | None = None,
    no_orders_extra: list[str] | None = None,
    no_orders_tail: bool = True,
    checks_before_single: list[tuple[bool, str]] | None = None,
    checks_extra: list[tuple[bool, str]] | None = None,
    empty_flag: bool = True,
    tail_extra: list[str] | None = None,
) -> list[str]:
    """Deterministic flags beside one scope's maintenance figures.

    The shared checks read direction, cancellation share, severe
    downtime and single-asset concentration; each scope adds its own
    head, no-orders, check and tail flags in place.
    """
    direction = str(entry["direction"])
    reasons = list(head_extra or [])
    if direction == "no_orders":
        reasons += ["no_orders", *(no_orders_extra or [])]
        if not no_orders_tail:
            return reasons
    else:
        resolved = int(entry["resolved"])
        checks = [
            (direction in ("strong_worsening", "worsening"), "cost_worsening"),
            (direction in ("strong_improvement", "improving"), "cost_improving"),
            (direction == "no_done_cost", "no_done_cost"),
            (resolved >= 4 and int(entry["cancelled"]) * 4 >= resolved, "high_cancellation"),
            (int(entry["max_downtime_seconds"]) >= 14 * 86_400, "severe_downtime"),
            *(checks_before_single or []),
            (int(entry["assets"]) == 1 and int(entry["orders"]) >= 4, "single_asset"),
            *(checks_extra or []),
        ]
        reasons += flags(checks)
    if int(entry["open_overdue"]) > 0:
        reasons.append("open_overdue")
    if empty_flag and entry["empty"]:
        reasons.append("empty")
    reasons.extend(tail_extra or [])
    return reasons


def moment(value: Instant, *, field: str) -> datetime:
    """One whole-second aware instant; fractional text refused first."""
    return markers.checked_moment(
        value,
        field=field,
        none="must be an instant",
        dot="must not carry fractional seconds",
        offsetless="must carry a UTC offset",
        broken="refuse",
    )


def guarded_moment(
    value: Instant | None, *, field: str, offset_check: str | None = None
) -> datetime:
    """Whole-second instant; dot fractions refused before the parser.

    ``offset_check`` keeps each caller's historical refusal wording:
    ``"explicit"`` for a naive datetime, ``"real"`` for a tzinfo whose
    offset is missing. ``None`` values fall through to stored_moment.
    """
    naive = offsetless = None
    if offset_check == "explicit":
        naive = offsetless = "must carry an explicit offset"
    elif offset_check == "real":
        offsetless = "must carry a real offset"
    return markers.checked_moment(
        value,
        field=field,
        dot="must not carry fractional seconds",
        naive=naive,
        offsetless=offsetless,
    )


def required_moment(value: Instant, *, field: str) -> datetime:
    """A required window bound, whole seconds only.

    ``None`` refuses rather than defaulting to now, and comma
    fractions are the same whole-second violation as dot fractions
    (which the shared guard refuses), so neither truncates silently.
    """
    if value is None:
        raise ValidationError(f"{field} must be an ISO-8601 instant", code="bad_time")
    if isinstance(value, str) and "," in (value.partition("T")[2] or value.partition(" ")[2]):
        raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
    return markers.stored_moment(value, field=field)


def as_of_moment(value: Instant | None) -> datetime:
    """The as-of instant; fractional text refused, never truncated."""
    return markers.evaluation_instant(value)


class MomentFn(Protocol):
    """A moment check: one instant, named by its field."""

    def __call__(self, value: Instant, *, field: str) -> datetime: ...


def moment_fn(offset_check: str) -> MomentFn:
    """A reading's moment check with its historical offset wording."""

    def moment(value: Instant, *, field: str) -> datetime:
        return guarded_moment(value, field=field, offset_check=offset_check)

    return moment


_FRACTIONAL = re.compile(r"\.\d")
_FRACTIONAL_TIME = re.compile(r"[Tt ]\d{2}:\d{2}:\d{2}\.\d+")


def aware_moment(
    value: Instant,
    *,
    field: str,
    utc: bool = True,
    fractional_message: str | None = None,
    offset_message: str | None = None,
    fractional_time_only: bool = False,
) -> datetime:
    """An aware whole-second instant; fractional seconds refused.

    Callers whose historical refusal wording differs pass it in; the
    check itself lives here once.
    """
    fractional = fractional_message or f"{field} must not carry fractional seconds"
    if isinstance(value, str):
        if (_FRACTIONAL_TIME if fractional_time_only else _FRACTIONAL).search(value):
            raise ValidationError(fractional, code="bad_time")
        return parse_instant(value, field=field)
    if isinstance(value, datetime):
        # Offset-less tzinfo is naive in effect; refuse, never localise.
        if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
            raise ValidationError(
                offset_message or f"{field} needs an explicit offset", code="bad_time"
            )
        if value.microsecond:
            raise ValidationError(fractional, code="bad_time")
        return value.astimezone(timezone.utc) if utc else value
    raise ValidationError(f"{field} must be an ISO-8601 instant", code="bad_time")


def month_second_segments(starts: datetime, ends: datetime) -> list[tuple[int, int, int]]:
    """Split ``[starts, ends)`` at UTC month starts: (year, month, secs)."""
    segments: list[tuple[int, int, int]] = []
    cursor = starts
    while cursor < ends:
        if cursor.month == 12:
            boundary = cursor.replace(year=cursor.year + 1, month=1, day=1)
        else:
            boundary = cursor.replace(month=cursor.month + 1, day=1)
        boundary = boundary.replace(hour=0, minute=0, second=0)
        segment_end = min(boundary, ends)
        segments.append((cursor.year, cursor.month, int((segment_end - cursor).total_seconds())))
        cursor = segment_end
    return segments


def growth_band(current: int, prior: int) -> str:
    """Movement band against the prior window: new/lost, then floors."""
    if prior <= 0:
        return "new" if current > 0 else "dormant"
    if current <= 0:
        return "lost"
    growth = Fraction(current - prior, prior)
    if growth >= Fraction(1, 2):
        return "surging"
    if growth >= Fraction(1, 10):
        return "growing"
    if growth > Fraction(-1, 10):
        return "steady"
    if growth > Fraction(-1, 2):
        return "shrinking"
    return "collapsing"


def demand_cohort(
    rows: list[dict[str, Any]],
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    code_key: str,
    seen_values: tuple[Callable[[dict[str, Any]], Any], ...] = (
        lambda row: int(row["reservation_id"]),
    ),
) -> tuple[dict[str, list[int]], list[dict[str, list[set[Any]]]], list[set[int]]]:
    """Demand seconds and distinct seen values per code-month.

    Each reservation line is clipped to the window and split at UTC
    month boundaries; seconds land in the month they fall in, every
    ``seen_values`` extractor's value is recorded per code-month,
    and reservation ids are also recorded fleet-wide per month.
    """
    count = len(month_index)
    seconds: dict[str, list[int]] = {}
    seen: list[dict[str, list[set[Any]]]] = [{} for _ in seen_values]
    fleet_seen: list[set[int]] = [set() for _ in range(count)]
    for row in rows:
        clipped_start = max(parse_instant(str(row["starts_at"])), starts)
        clipped_end = min(parse_instant(str(row["ends_at"])), ends)
        if clipped_start >= clipped_end:
            continue
        code = str(row[code_key])
        per_month = seconds.setdefault(code, [0] * count)
        per_seen = [seen_map.setdefault(code, [set() for _ in range(count)]) for seen_map in seen]
        values = [extract(row) for extract in seen_values]
        for year, month, segment in month_second_segments(clipped_start, clipped_end):
            position = month_index[(year, month)]
            per_month[position] += segment
            for seen_list, value in zip(per_seen, values, strict=True):
                seen_list[position].add(value)
            fleet_seen[position].add(int(row["reservation_id"]))
    return seconds, seen, fleet_seen


def demand_query(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    code_expr: str,
    code_key: str,
    filters: tuple[tuple[str, str | None], ...],
) -> tuple[dict[str, list[int]], dict[str, list[set[int]]], list[set[int]]]:
    """Gross demand seconds and distinct reservations per code-month.

    One set-based query for every scoped demand report: confirmed and
    fulfilled lines overlapping the half-open window, the code read
    from ``code_expr`` and each filter column matched when its value
    is given. Aggregation is order-free, so the one join order here
    serves every scope.
    """
    where = "".join(f"AND (? IS NULL OR {column} = ?) " for column, _ in filters)
    rows = store.fetch_all(
        f"SELECT reservations.id AS reservation_id, {code_expr} AS {code_key}, "  # noqa: S608
        "reservations.starts_at AS starts_at, reservations.ends_at AS ends_at "
        "FROM reservation_lines AS lines "
        "JOIN reservations ON reservations.id = lines.reservation_id "
        "JOIN assets ON assets.id = lines.asset_id "
        "JOIN categories ON categories.id = assets.category_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "WHERE reservations.status IN ('confirmed', 'fulfilled') "
        "AND reservations.starts_at < ? AND reservations.ends_at > ? " + where,
        (
            format_instant(ends),
            format_instant(starts),
            *(value for _, value in filters for value in (value, value)),
        ),
    )
    seconds, seen, fleet_seen = demand_cohort(rows, starts, ends, month_index, code_key)
    return seconds, seen[0], fleet_seen


def booking_cohort(
    store: Store,
    condition: str,
    params: tuple[Any, ...],
    queries: tuple[str, str, str],
    entry: Callable[[Any, dict[int, list[Any]], set[int], dict[int, Any]], dict[str, Any]],
) -> list[dict[str, Any]]:
    """Bookings with lines, confirmation audit and money, shaped by entry.

    ``queries`` is the report's own (reservations, lines, money) SQL:
    the reservations query carries ``{condition}``, a fixed literal
    chosen by the report module, and the lines and money queries
    carry ``{marks}`` for the reservation ids. Every value travels
    as a bound parameter.
    """
    reservations_sql, lines_sql, money_sql = queries
    reservations = store.fetch_all(reservations_sql.format(condition=condition), params)
    if not reservations:
        return []
    ids = [int(row["id"]) for row in reservations]
    marks = ", ".join("?" for _ in ids)
    lines = store.fetch_all(lines_sql.format(marks=marks), tuple(ids))
    audits = store.fetch_all(
        "SELECT entity_id FROM audit_log WHERE entity = 'reservation' "  # noqa: S608
        f"AND action = 'reservation.confirmed' AND entity_id IN ({marks})",
        tuple(ids),
    )
    money = store.fetch_all(money_sql.format(marks=marks), tuple(ids))
    lines_by: dict[int, list[Any]] = {}
    for line in lines:
        lines_by.setdefault(int(line["reservation_id"]), []).append(line)
    confirmed = {int(row["entity_id"]) for row in audits}
    money_by = {int(row["reservation_id"]): row for row in money}
    return [entry(row, lines_by, confirmed, money_by) for row in reservations]


def profit_band(net: int, profit: int) -> str:
    """Margin band for a category: no revenue, loss, then margin floors."""
    if net <= 0:
        return "no_revenue"
    if profit < 0:
        return "loss_making"
    margin = Fraction(profit * 100, net)
    if margin >= 40:
        return "strong"
    if margin >= 20:
        return "healthy"
    return "thin"


def require_window_cap(start: datetime, end: datetime) -> None:
    """A report window of at most ten years; longer refused typed."""
    if end - start > timedelta(days=MAX_WINDOW_DAYS):
        raise ValidationError(f"window must not exceed {MAX_WINDOW_DAYS} days", code="bad_window")


def trailing_streak(values: Sequence[int], rising: bool) -> int:
    """Consecutive rises (or falls) ending at the last value."""
    total = 0
    for index in range(len(values) - 1, 0, -1):
        if values[index] == values[index - 1] or (values[index] > values[index - 1]) != rising:
            break
        total += 1
    return total


def depot_filter(store: Store, depot_code: str | None) -> str | None:
    """Cleaned depot code for an optional filter, refused if unknown."""
    if depot_code is None:
        return None
    return registered_code(store, "depots", depot_code, field="depot_code")


def depot_single_fn(
    report_fn: Callable[..., dict[str, Any]],
    rows_key: str,
    envelope: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
    *,
    registered: bool = False,
    message: str = "no depot with code {code!r}",
    validate: Callable[[Any], None] | None = None,
) -> Callable[..., dict[str, Any]]:
    """One depot's row out of a fleet report, keeping its fleet rank.

    An unknown code is ``depot_not_found``, never a zero-filled row.
    ``registered`` refuses an unregistered depot before the report
    runs; otherwise the report's own rows decide, so an
    ``unattributed`` row answers only when the report carries it.
    """

    def single(
        store: Store, depot_code: str, starts_at: Instant, ends_at: Instant, **kwargs: Any
    ) -> dict[str, Any]:
        if validate is not None:
            validate(depot_code)
        code = require_code(depot_code, field="depot_code")
        if registered and store.fetch_one("SELECT id FROM depots WHERE code = ?", (code,)) is None:
            raise NotFoundError(message.format(code=code), code="depot_not_found")
        report = report_fn(store, starts_at, ends_at, **kwargs)
        for entry in report[rows_key]:
            if entry["depot_code"] == code:
                return envelope(report, entry)
        raise NotFoundError(message.format(code=code), code="depot_not_found")

    return single


def ordered_window(
    starts_at: Instant,
    ends_at: Instant,
    moment_fn: Callable[..., datetime],
) -> tuple[datetime, datetime]:
    """Parse a report window with its own parser; end must follow start."""
    start = moment_fn(starts_at, field="starts_at")
    end = moment_fn(ends_at, field="ends_at")
    if end <= start:
        raise ValidationError("ends_at must be after starts_at", code="bad_window")
    return start, end


def month_windows(
    start: datetime, end: datetime, *, zero_microseconds: bool = False
) -> Iterator[tuple[datetime, datetime, datetime, datetime, bool]]:
    """Months intersecting ``[start, end)``: month start, next month
    start, the clipped bounds, and whether the month is complete."""
    cursor = start.replace(
        day=1, hour=0, minute=0, second=0, microsecond=0 if zero_microseconds else start.microsecond
    )
    while cursor < end:
        following = (
            cursor.replace(year=cursor.year + 1, month=1)
            if cursor.month == 12
            else cursor.replace(month=cursor.month + 1)
        )
        yield (
            cursor,
            following,
            max(cursor, start),
            min(following, end),
            (cursor >= start and following <= end),
        )
        cursor = following


def clipped_months(
    start: datetime, end: datetime, *, max_months: int, limit_message: str
) -> list[tuple[str, datetime, datetime]]:
    """UTC calendar months intersecting ``[start, end)``, clipped."""
    result: list[tuple[str, datetime, datetime]] = []
    for cursor, _following, low, high, _complete in month_windows(
        start, end, zero_microseconds=True
    ):
        result.append((f"{cursor.year:04d}-{cursor.month:02d}", low, high))
        if len(result) > max_months:
            raise ValidationError(limit_message, code="bad_window")
    return result


def checked_limit(limit: int | None) -> int | None:
    """A row cap, refused without rendering an absurd value."""
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT
    ):
        raise ValidationError(f"limit must be 1 to {MAX_LIMIT}", code="bad_int")
    return limit


def checked_window(
    starts_at: Instant,
    ends_at: Instant,
    limit: int | None = None,
    *,
    moment_fn: Callable[..., datetime] = moment,
) -> tuple[datetime, datetime, int | None]:
    """A checked report window: instants, order, cap, then row limit."""
    start, end = ordered_window(starts_at, ends_at, moment_fn)
    require_window_cap(start, end)
    return start, end, checked_limit(limit)


def rounded(value: Fraction) -> float:
    """An exact fraction presented to two decimals, half away from zero."""
    scaled = abs(value) * 100
    units = (scaled.numerator * 2 + scaled.denominator) // (2 * scaled.denominator)
    return (-units if value < 0 else units) / 100  # half away from zero


def rounded_places(value: Fraction, places: str = "0.01") -> float:
    """An exact rational presented half-up at the given places."""
    return float(
        (Decimal(value.numerator) / Decimal(value.denominator)).quantize(
            Decimal(places), ROUND_HALF_UP
        )
    )


def two_decimals(value: Fraction) -> float:
    scaled = value * 100
    floor = scaled.numerator // scaled.denominator
    if scaled - floor >= Fraction(1, 2):
        floor += 1
    return floor / 100


def fraction_percent(part: Fraction, total: Fraction) -> float | None:
    return None if total <= 0 else rounded(part * 100 / total)


def floor_percent(part: int, total: int) -> float | None:
    return None if total <= 0 else two_decimals(Fraction(part * 100, total))


def checked_int_between(value: int, *, field: str, minimum: int, maximum: int) -> int:
    return bounded_whole(
        value,
        field=field,
        minimum=minimum,
        maximum=maximum,
        type_message=f"{field} must be an integer",
    )


def rounded_cents(value: Fraction) -> int:
    """An exact rational cent figure rounded half away from zero."""
    if value >= 0:
        return (2 * value.numerator + value.denominator) // (2 * value.denominator)
    return -rounded_cents(-value)


def ratio(numerator: int, denominator: int, places: str = "0.01") -> float | None:
    """Numerator over denominator rounded half-up; ``None`` over no base."""
    if denominator <= 0:
        return None
    value = Decimal(numerator) / Decimal(denominator)
    return float(value.quantize(Decimal(places), rounding=ROUND_HALF_UP))


def grouped_entries(
    entries: list[dict[str, Any]],
    key: str,
    summary: Callable[[list[dict[str, Any]]], dict[str, Any]],
) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        name = entry[key] if entry[key] is not None else "unattributed"
        groups.setdefault(str(name), []).append(entry)
    return [{key: name, **summary(groups[name])} for name in sorted(groups)]


def slope_values(series: list[Fraction]) -> Fraction:
    """Least-squares slope against index 0..n-1; zero if n < 2."""
    count = len(series)
    if count < 2:
        return Fraction(0)
    mean_x = Fraction(count - 1, 2)
    mean_y = sum(series, Fraction(0)) / count
    numerator = sum(
        ((Fraction(index) - mean_x) * (value - mean_y) for index, value in enumerate(series)),
        Fraction(0),
    )
    denominator = sum(
        ((Fraction(index) - mean_x) ** 2 for index in range(count)),
        Fraction(0),
    )
    return numerator / denominator


def discount_band(list_cents: int, discount_cents: int) -> str:
    """Discount depth band by share of list price."""
    if list_cents <= 0:
        return "no_list"
    if discount_cents < 0:
        return "premium"
    if discount_cents == 0:
        return "none"
    depth = Fraction(discount_cents * 100, list_cents)
    for ceiling, name in ((10, "shallow"), (25, "standard"), (50, "deep")):
        if depth <= ceiling:
            return name
    return "extreme"


def median_fraction(values: list[Fraction]) -> Fraction | None:
    """Exact median of fractions; ``None`` when there are none."""
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def median_values(values: list[int]) -> float | None:
    """Median of whole numbers; ``None`` when there are none."""
    exact = median_fraction([Fraction(value) for value in values])
    return None if exact is None else float(exact)


def ceil_fraction(value: Fraction) -> int:
    """Exact ceiling of a fraction."""
    return -(-value.numerator // value.denominator)


def peak_concurrent(intervals: list[tuple[datetime, datetime]]) -> int:
    """Most intervals covering one instant; touching never overlaps."""
    events = [(start, 1) for start, _ in intervals] + [(end, -1) for _, end in intervals]
    running = highest = 0
    for _, delta in sorted(events, key=lambda event: (event[0], event[1])):
        running += delta
        highest = max(highest, running)
    return highest


def seconds_stats(values: list[int], *, mean_days: bool = False) -> dict[str, Any]:
    """Count/total/min/max/mean/median/p90 of whole-second spans."""
    if not values:
        keys = ["min_seconds", "max_seconds", "mean_seconds"]
        if mean_days:
            keys.append("mean_days")
        keys += ["median_seconds", "p90_seconds"]
        return dict.fromkeys(keys, None) | {"count": 0, "total_seconds": 0}
    ordered, count, total = sorted(values), len(values), sum(values)
    middle = count // 2
    median = (
        float(ordered[middle])
        if count % 2
        else float(Fraction(ordered[middle - 1] + ordered[middle], 2))
    )
    rank = -(-9 * count // 10)  # nearest-rank ceil(0.9 * count)
    result: dict[str, Any] = dict(count=count, total_seconds=total, min_seconds=ordered[0])
    result.update(max_seconds=ordered[-1], mean_seconds=ratio(total, count))
    if mean_days:
        result.update(mean_days=ratio(total, count * 86_400))
    result.update(median_seconds=median, p90_seconds=ordered[rank - 1])
    return result


def merged_seconds(intervals: list[tuple[datetime, datetime]]) -> int:
    """Seconds covered by intervals, overlaps counted once."""
    total = 0
    current: tuple[datetime, datetime] | None = None
    for start, finish in sorted(intervals):
        if current is not None and start <= current[1]:
            current = (current[0], max(current[1], finish))
        else:
            if current is not None:
                total += int((current[1] - current[0]).total_seconds())
            current = (start, finish)
    if current is not None:
        total += int((current[1] - current[0]).total_seconds())
    return total


def percent(part: int, total: int) -> float | None:
    """``part`` as a percentage of ``total``; ``None`` if not positive."""
    return None if total <= 0 else rounded(Fraction(part * 100, total))


def change_percent(change: int, previous: int) -> float | None:
    return percent(change, abs(previous))  # None from zero: no finite percent


def per_count(amount: int, count: int) -> float | None:
    """``amount`` averaged over ``count``; ``None`` when there are none."""
    return None if not count else rounded(Fraction(amount, count))


def trailing_3m_average(seen: list[int]) -> float | None:
    """Mean of the last three monthly figures, once three are seen."""
    return rounded(Fraction(sum(seen[-3:]), 3)) if len(seen) >= 3 else None


def rates_fn(*specs: str) -> Callable[[dict[str, Any], int], dict[str, Any]]:
    """A report's month rates from ``name=numerator/denominator`` specs.

    ``@`` is the decorated value, ``-key`` negates a month figure, and
    a ``#key`` denominator averages per count instead of a percent.
    """
    parsed: list[tuple[str, str, str]] = []
    for spec in specs:
        name, _, ratio = spec.partition("=")
        numerator, denominator = ratio.split("/")
        parsed.append((name, numerator, denominator))

    def figure(part: str, month: dict[str, Any], value: int) -> int:
        return (
            value if part == "@" else -int(month[part[1:]]) if part[0] == "-" else int(month[part])
        )

    def rates(month: dict[str, Any], value: int) -> dict[str, Any]:
        return {
            name: per_count(figure(num, month, value), int(month[den[1:]]))
            if den.startswith("#")
            else percent(figure(num, month, value), figure(den, month, value))
            for name, num, den in parsed
        }

    return rates


def seconds_days(seconds: int, places: str = "0.0001") -> float:
    """A span of seconds presented in days at the given places."""
    return rounded_places(Fraction(seconds, 86400), places)


def per_day(seconds: int, count: int, places: str = "0.0001") -> float | None:
    """Mean days per item; ``None`` when there are none."""
    if not count:
        return None
    return rounded_places(Fraction(seconds, count * 86400), places)


def daily_rate(count: int, exposure_seconds: int) -> float:
    """Events per exposed day, to four places."""
    return rounded_places(Fraction(count * 86400, exposure_seconds), "0.0001")


def exposure_share(seconds: int, exposure_seconds: int) -> float:
    """Seconds as a share of the exposure, to four places."""
    return rounded_places(Fraction(seconds, exposure_seconds), "0.0001")


def union_count(groups: Iterable[Iterable[Any]]) -> int:
    """How many distinct members the groups hold between them."""
    return len(set().union(*groups))


def month_customers(months: Iterable[Mapping[str, Any]]) -> int:
    """Distinct customers across an asset's months."""
    return union_count(month["customers"] for month in months)


def month_max(months: Iterable[Mapping[str, Any]], key: str) -> int:
    """The largest monthly figure under ``key``."""
    return max(int(month[key]) for month in months)


def month_ints(month: Mapping[str, Any], keys: str | Iterable[str]) -> dict[str, int]:
    """The named monthly figures as ints, in the order named."""
    names = keys.split() if isinstance(keys, str) else keys
    return {key: int(month[key]) for key in names}


def proportional_allocate(
    amount: int, weights: list[int], *, zero_remainder: str, negative: str
) -> list[int]:
    """Largest-remainder split by weight, exact to the cent. With no
    positive weight the even remainder spreads one each to the
    earliest lines (``spread``) or all to the first (``first``);
    ``abs`` splits a negative magnitude then reapplies the sign,
    ``floor`` floors signed shares and tops up largest fractions."""
    total_weight = sum(weights)
    if total_weight <= 0:
        if zero_remainder == "spread":
            share, remainder = divmod(amount, len(weights))
            return [share + (1 if index < remainder else 0) for index in range(len(weights))]
        share = abs(amount) // len(weights)
        share = -share if amount < 0 else share
        remainder = amount - share * len(weights)
        return [share + (remainder if index == 0 else 0) for index in range(len(weights))]
    if negative == "abs" and amount < 0:
        return [
            -part
            for part in proportional_allocate(
                -amount, weights, zero_remainder=zero_remainder, negative=negative
            )
        ]
    exact = [Fraction(amount * weight, total_weight) for weight in weights]
    parts = [value.numerator // value.denominator for value in exact]
    leftover = amount - sum(parts)
    order = sorted(range(len(weights)), key=lambda i: (-(exact[i] - parts[i]), i))
    for index in order[:leftover]:
        parts[index] += 1
    return parts


def month_segments(
    start: datetime,
    end: datetime,
    *,
    bounds: bool = False,
    keys: tuple[str, str] = ("starts_at", "ends_at"),
    include_seconds: bool = False,
    whole_month: bool = False,
) -> list[dict[str, Any]]:
    """UTC month segments intersecting the half-open window; ``bounds``
    also carries the clipped ``_start``/``_end`` instants some reports
    read back. ``keys`` names the clipped bounds in the segment."""
    segments: list[dict[str, Any]] = []
    cursor = start.replace(day=1, hour=0, minute=0, second=0)
    if whole_month:
        cursor = cursor.replace(microsecond=0)
    while cursor < end:
        following = (
            cursor.replace(year=cursor.year + 1, month=1)
            if cursor.month == 12
            else cursor.replace(month=cursor.month + 1)
        )
        low, high = max(cursor, start), min(following, end)
        segment: dict[str, Any] = {"month": cursor.strftime("%Y-%m")}
        segment[keys[0]] = format_instant(low)
        segment[keys[1]] = format_instant(high)
        segment["complete"] = cursor >= start and following <= end
        if include_seconds:
            segment["seconds"] = int((high - low).total_seconds())
        if bounds:
            segment.update(_start=low, _end=high)
        segments.append(segment)
        cursor = following
    return segments


def blank_month(
    segment: Mapping[str, Any] | None = None,
    zero_keys: Iterable[str] = (),
    set_keys: Iterable[str] = (),
) -> dict[str, Any]:
    """A zeroed month cell: segment head, zero counters, empty sets."""
    month: dict[str, Any] = {}
    if segment is not None:
        month.update(month=segment["month"], complete=segment["complete"])
    month.update(dict.fromkeys(zero_keys, 0))
    month.update({key: set() for key in set_keys})
    return month


def blank_month_fn(
    sum_keys: Iterable[str],
    extra_keys: Iterable[str] = (),
    set_keys: Iterable[str] = (),
    head: Callable[[], dict[str, Any]] | None = None,
    tail: Callable[[], dict[str, Any]] | None = None,
) -> Callable[..., dict[str, Any]]:
    """A report's blank month: optional head and tail cells around its
    sum keys, extra zero counters and empty sets, fresh on every call.
    Keys may ride space-separated; the segment head is optional."""
    zero_keys = tuple(k for item in (*sum_keys, *extra_keys) for k in item.split())
    sets = tuple(set_keys)
    return lambda segment=None: {
        **(head() if head else {}),
        **blank_month(segment, zero_keys, sets),
        **(tail() if tail else {}),
    }


def grouped_rows(rows: Iterable[Mapping[str, Any]], key: str) -> dict[int, list[Any]]:
    """Cohort rows grouped by integer id, group and row order kept."""
    grouped: dict[int, list[Any]] = {}
    for row in rows:
        grouped.setdefault(int(row[key]), []).append(row)
    return grouped


def grouped_cohort_head(
    lines: Sequence[Mapping[str, Any]],
    month_index: Mapping[tuple[int, int], int],
    moment_field: str,
    amount_field: str | None = None,
) -> tuple[Mapping[str, Any], datetime, int, int, int]:
    """One grouped cohort's head: first line, its moment and month
    position, and the even per-line share of its amount (remainder on
    the first line), or zero share when no amount is split."""
    first = lines[0]
    moment = parse_instant(str(first[moment_field]))
    position = month_index[(moment.year, moment.month)]
    share, remainder = (
        divmod(int(first[amount_field]), len(lines)) if amount_field is not None else (0, 0)
    )
    return first, moment, position, share, remainder


def cohort_months(
    per_asset: dict[str, list[dict[str, Any]]],
    row: Mapping[str, Any],
    count: int,
    blank: Callable[[], dict[str, Any]],
) -> list[dict[str, Any]]:
    """One asset's cohort months, blank-filled on first sight."""
    return per_asset.setdefault(str(row["asset_code"]), [blank() for _ in range(count)])


def cohort_month(
    per_asset: dict[str, list[dict[str, Any]]],
    row: Mapping[str, Any],
    count: int,
    blank: Callable[[], dict[str, Any]],
    position: int,
) -> dict[str, Any]:
    """One asset's cohort month cell at ``position``."""
    return cohort_months(per_asset, row, count, blank)[position]


def flags(checks: list[tuple[bool, str]]) -> list[str]:
    """Reason flags whose check applies, in the order given."""
    return [reason for applies, reason in checks if applies]


def growth_reasons(
    entry: Mapping[str, Any], growing: str, declining: str, *extra: tuple[bool, str]
) -> list[str]:
    """Direction, share-shift and momentum flags for a rate series,
    then the report's own checks, then volatility and sparseness."""
    direction = str(entry["direction"])
    shift = entry["_exact_share_shift"]
    momentum = entry["recent_momentum_percent"]
    coefficient = entry["coefficient_of_variation_percent"]
    return flags(
        [
            (direction in ("strong_growth", "growing"), growing),
            (direction in ("strong_decline", "declining"), declining),
            (shift is not None and shift >= 5, "share_gaining"),
            (shift is not None and shift <= -5, "share_losing"),
            (momentum is not None and momentum >= 50, "recent_surge"),
            (momentum is not None and momentum <= -50, "recent_drop"),
            *extra,
            (coefficient is not None and coefficient >= 100, "volatile"),
            (int(entry["active_months"]) * 2 < int(entry["months_touched"]), "sparse"),
        ]
    )


def rate_reasons(entry: Mapping[str, Any], empty: str, *checks: tuple[bool, str]) -> list[str]:
    """Worsening/improving head then the report's own checks; ``empty``
    alone when the direction says nothing happened at all."""
    direction = str(entry["direction"])
    if direction == empty:
        return [empty]
    return flags(
        [
            (direction in ("strong_worsening", "worsening"), "rate_worsening"),
            (direction in ("strong_improvement", "improving"), "rate_improving"),
            *checks,
        ]
    )


def status_tail(entry: Mapping[str, Any], *checks: tuple[bool, str]) -> list[str]:
    """Tail flags, then the asset's own retired/lost status last."""
    return flags([*checks, (entry["status"] in ("retired", "lost"), str(entry["status"]))])


def rate_reasons_fn(
    empty: str,
    checks: Callable[[Mapping[str, Any]], Sequence[tuple[bool, str]]],
    tail: Callable[[Mapping[str, Any]], tuple[bool, str]] | None = None,
) -> Callable[[Mapping[str, Any]], list[str]]:
    """A rate report's flags: rate head, its checks, status tail."""
    return lambda entry: (
        rate_reasons(entry, empty, *checks(entry))
        + status_tail(entry, *((tail(entry),) if tail else ()))
    )


def after_retirement(entry: Mapping[str, Any], activity_key: str, flag: str) -> tuple[bool, str]:
    """Activity recorded against a retired or lost asset."""
    return (entry["status"] in ("retired", "lost") and bool(entry[activity_key]), flag)


def money_reason_head(
    entry: Mapping[str, Any], count_key: str, growing: str | None, declining: str, empty: str
) -> list[tuple[bool, str]]:
    """Direction, empty-count and single-month head; ``None`` growing omits it."""
    return [
        *([(entry["direction"] == "growing", growing)] if growing else []),
        (entry["direction"] == "declining", declining),
        (not entry[count_key], empty),
        (bool(entry[count_key]) and entry["active_month_count"] == 1, "single_active_month"),
    ]


def money_reasons(
    entry: Mapping[str, Any],
    head: tuple[str, str | None, str, str],
    after_flag: str,
    *checks: tuple[bool, str],
    after_key: str | None = None,
) -> list[str]:
    """Money reason flags: shared head, report checks, retirement tail."""
    count_key, growing, declining, empty = head
    return flags(
        [
            *money_reason_head(entry, count_key, growing, declining, empty),
            *checks,
            after_retirement(entry, after_key or count_key, after_flag),
        ]
    )


def category_money_reasons(
    entry: Mapping[str, Any],
    head: tuple[str, str, str, str],
    *checks: tuple[bool, str],
) -> list[str]:
    """Category money flags: shared head, report checks, empty tail."""
    return flags(
        [
            *money_reason_head(entry, *head),
            *checks,
            (not entry["registered_asset_count"], "empty_category"),
        ]
    )


def money_reasons_fn(
    head: tuple[str, str | None, str, str],
    checks: Callable[[Mapping[str, Any]], Sequence[tuple[bool, str]]],
    after_flag: str | None = None,
    *,
    after_key: str | None = None,
) -> Callable[[Mapping[str, Any]], list[str]]:
    """A report's money flags; no retirement flag means category."""
    return lambda entry: (
        money_reasons(entry, head, after_flag, *checks(entry), after_key=after_key)
        if after_flag
        else category_money_reasons(entry, head, *checks(entry))  # type: ignore[arg-type]
    )


def banded_direction(
    slope: Fraction | None,
    active_months: int,
    total: int,
    *,
    empty: str,
    rising: tuple[str, str],
    falling: tuple[str, str],
    min_months: int = 3,
) -> str:
    """Direction name for a slope in points per month, banded at 5 and 1.

    ``empty`` when nothing happened at all, ``insufficient_data`` below
    ``min_months`` active months or without a slope; the strong band
    name comes first in each pair.
    """
    if total <= 0:
        return empty
    if active_months < min_months or slope is None:
        return "insufficient_data"
    for threshold, name in ((5, rising[0]), (1, rising[1])):
        if slope >= threshold:
            return name
    for threshold, name in ((-5, falling[0]), (-1, falling[1])):
        if slope <= threshold:
            return name
    return "stable"


def growth_direction(
    slope: Fraction, mean_rate: Fraction, months: int, total: int, *, empty: str
) -> str:
    """Direction for a rate series, banded at a twentieth and a hundredth
    of the mean rate; ``empty`` when nothing happened at all."""
    if total <= 0:
        return empty
    if months < 3:
        return "insufficient_data"
    for divisor, name in ((20, "strong_growth"), (100, "growing")):
        if slope >= mean_rate / divisor:
            return name
    for divisor, name in ((20, "strong_decline"), (100, "declining")):
        if slope <= -mean_rate / divisor:
            return name
    return "stable"


def returns_direction(slope: Fraction, returned_months: int, returns: int) -> str:
    """Direction for a per-return rate: worsening up, improving down."""
    return banded_direction(
        slope,
        returned_months,
        returns,
        empty="no_returns",
        rising=("strong_worsening", "worsening"),
        falling=("strong_improvement", "improving"),
    )


def pooled_percent(
    months: list[dict[str, Any]],
    positions: list[int],
    numerator_keys: Sequence[str],
    denominator_key: str,
) -> Fraction | None:
    """Numerator over denominator pooled across positions, percent."""
    denominator = sum(int(months[p][denominator_key]) for p in positions)
    if not positions or denominator <= 0:
        return None
    numerator = sum(int(months[p][key]) for p in positions for key in numerator_keys)
    return Fraction(numerator * 100, denominator)


def rate_series_tail(
    months: list[dict[str, Any]],
    labels: list[str],
    points: list[tuple[int, Fraction]],
    slope: Fraction,
    pooled: Callable[[list[int]], Fraction | None],
    *,
    numerator: int,
    denominator: int,
) -> dict[str, Any]:
    """Halves, momentum, extremes and exact figures for a rate series.

    ``points`` are the active months' (position, rate percent) pairs and
    ``pooled`` reads a pooled rate over month positions; key order
    matches the rate trend reports that share this tail.
    """
    half = len(months) // 2
    first = pooled(list(range(half))) if half else None
    second = pooled(list(range(len(months) - half, len(months)))) if half else None
    momentum = None
    if len(months) >= 6:
        recent = pooled(list(range(len(months) - 3, len(months))))
        prior = pooled(list(range(len(months) - 6, len(months) - 3)))
        if recent is not None and prior is not None:
            momentum = rounded(recent - prior)
    peak = trough = None
    if points:
        peak = max(points, key=lambda point: (point[1], -point[0]))[0]
        trough = min(points, key=lambda point: (point[1], point[0]))[0]
    return dict(
        first_half_rate_percent=rounded(first) if first is not None else None,
        second_half_rate_percent=rounded(second) if second is not None else None,
        half_rate_change_points=(
            rounded(second - first) if first is not None and second is not None else None
        ),
        recent_momentum_points=momentum,
        peak_month=labels[peak] if peak is not None else None,
        peak_rate_percent=rounded(dict(points)[peak]) if peak is not None else None,
        trough_month=labels[trough] if trough is not None else None,
        trough_rate_percent=rounded(dict(points)[trough]) if trough is not None else None,
        _exact_slope=slope if len(points) >= 3 else None,
        _exact_rate=Fraction(numerator * 100, denominator) if denominator else None,
    )


def rate_slope(points: list[tuple[int, Fraction]]) -> tuple[Fraction, Fraction]:
    """Exact least-squares slope/intercept of rate against month index."""
    mean_x = Fraction(sum(x for x, _ in points), len(points))
    mean_y = sum((y for _, y in points), Fraction(0)) / len(points)
    numerator = sum((Fraction(x) - mean_x) * (y - mean_y) for x, y in points)
    denominator = sum((Fraction(x) - mean_x) ** 2 for x, _ in points)
    result = numerator / denominator if denominator else Fraction(0)
    return result, mean_y - result * mean_x


def rate_series_trend(
    months: list[dict[str, Any]],
    labels: list[str],
    *,
    numerator_keys: Sequence[str],
    denominator_key: str,
    names: Sequence[str],
    direction_fn: Callable[[Fraction, int, int], str],
    extra: Callable[[int, int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Monthly rate series head and tail under the report's own keys."""
    denominator = sum(int(month[denominator_key]) for month in months)
    counts = [sum(int(month[key]) for key in numerator_keys) for month in months]
    numerator = sum(counts)
    points = [
        (pos, Fraction(count * 100, int(month[denominator_key])))
        for pos, (month, count) in enumerate(zip(months, counts, strict=True))
        if int(month[denominator_key]) > 0
    ]
    slope, intercept = rate_slope(points) if len(points) >= 2 else (Fraction(0), Fraction(0))
    best_active = best_silent = active = silent = 0
    for count in counts:
        active, silent = (active + 1, 0) if count > 0 else (0, silent + 1)
        best_active, best_silent = max(best_active, active), max(best_silent, silent)
    result: dict[str, Any] = {
        names[0]: denominator,
        names[1]: numerator,
        **(extra(denominator, numerator) if extra is not None else {}),
        names[2]: percent(numerator, denominator),
        names[3]: len(points),
        names[4]: sum(1 for count in counts if count > 0),
        names[5]: best_active,
        names[6]: best_silent,
        "slope_points_per_month": rounded(slope) if len(points) >= 2 else None,
        "intercept_percent": rounded(intercept) if len(points) >= 2 else None,
        "direction": direction_fn(slope, len(points), denominator),
    }
    result.update(
        rate_series_tail(
            months,
            labels,
            points,
            slope,
            lambda positions: pooled_percent(months, positions, numerator_keys, denominator_key),
            numerator=numerator,
            denominator=denominator,
        )
    )
    return result


def pooled_rate_fn(
    numerator_keys: Sequence[str], denominator_key: str
) -> Callable[[list[dict[str, Any]], list[int]], Fraction | None]:
    """A report's pooled rate: numerator over denominator, percent."""
    return lambda months, positions: pooled_percent(
        months, positions, numerator_keys, denominator_key
    )


def rate_series_trend_fn(
    *,
    numerator_keys: Sequence[str],
    denominator_key: str,
    names: str,
    direction_fn: Callable[[Fraction, int, int], str],
    extra: Callable[[int, int], dict[str, Any]] | None = None,
) -> Callable[[list[dict[str, Any]], list[str]], dict[str, Any]]:
    """A report's rate trend under its seven space-separated keys."""
    return lambda months, labels: rate_series_trend(
        months,
        labels,
        numerator_keys=numerator_keys,
        denominator_key=denominator_key,
        names=names.split(),
        direction_fn=direction_fn,
        extra=extra,
    )


def require_filter(store: Store, code: str | None, *, field: str) -> str | None:
    """A depot/category filter that must name a real register row."""
    if code is None:
        return None
    wanted = require_code(code, field=field)
    query = (
        "SELECT code FROM depots WHERE code = ?"
        if field == "depot"
        else "SELECT code FROM categories WHERE code = ?"
    )
    row = store.fetch_one(query, (wanted,))
    if row is None:
        raise NotFoundError(f"{field} {wanted!r} does not exist", code=f"{field}_not_found")
    return wanted


def trend_rows(
    report: Mapping[str, Any],
    *,
    entries_key: str,
    code_key: str,
    marker_key: str,
    source: str,
    extra_keys: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """One row per entry-month; foreign mappings refused ``bad_report``.

    ``extra_keys`` ride between rank and direction, in order.
    """
    entries = report.get(entries_key) if isinstance(report, Mapping) else None
    if not isinstance(entries, list) or not all(
        isinstance(entry, Mapping)
        and code_key in entry
        and isinstance(entry.get("months"), list)
        and all(
            isinstance(month, Mapping) and "month" in month and marker_key in month
            for month in entry["months"]
        )
        for entry in entries
    ):
        raise ValidationError(f"report did not come from {source}", code="bad_report")
    return [
        dict(
            **{code_key: entry[code_key]},
            rank=entry.get("rank"),
            **{key: entry.get(key) for key in extra_keys},
            direction=entry.get("direction"),
            **dict(month),
        )
        for entry in entries
        for month in entry["months"]
    ]


_ASSET_VALUE_COLUMNS = ("daily_rate_cents", "deposit_cents", "replacement_cents")


def scoped_assets(
    store: Store, depot: str | None, category: str | None, value_column: str
) -> list[dict[str, Any]]:
    """Register assets in depot/category scope, ordered by code.

    ``value_column`` is the one money column the calling report reads;
    it is checked against the register columns, never interpolated raw.
    """
    if value_column not in _ASSET_VALUE_COLUMNS:
        raise ValidationError(f"unknown asset column {value_column!r}", code="bad_column")
    assets = store.fetch_all(
        "SELECT a.id, a.code, a.name, a.status, a.daily_rate_cents, "
        "a.deposit_cents, a.replacement_cents, "
        "d.code AS depot_code, c.code AS category_code FROM assets a "
        "JOIN depots d ON d.id = a.depot_id JOIN categories c ON c.id = a.category_id "
        "ORDER BY a.code"
    )
    return [
        asset
        for asset in assets
        if (depot is None or str(asset["depot_code"]) == depot)
        and (category is None or str(asset["category_code"]) == category)
    ]


class AssetTrendScope(NamedTuple):
    """The checked window and register scope one asset trend reads."""

    start: datetime
    end: datetime
    checked_limit: int | None
    depot: str | None
    category: str | None
    start_text: str
    end_text: str
    segments: list[dict[str, Any]]
    scoped: list[dict[str, Any]]
    scope_ids: set[int]
    extra: Any = None


def asset_trend_scope(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None,
    category_code: str | None,
    limit: int | None,
    value_column: str,
    moment_fn: Callable[..., datetime] = moment,
    extra_check: Callable[[], Any] | None = None,
) -> AssetTrendScope:
    """Window, filters and scoped register for one per-asset trend.

    Refusal order is the one the reports have always used: instants,
    window order and cap, the report's own extra check (a tax rate,
    say), the row limit, then depot and category filters.
    """
    start = moment_fn(starts_at, field="starts_at")
    end = moment_fn(ends_at, field="ends_at")
    if end <= start:
        raise ValidationError("ends_at must be after starts_at", code="bad_window")
    require_window_cap(start, end)
    extra = extra_check() if extra_check is not None else None
    checked = checked_limit(limit)
    depot = require_filter(store, depot_code, field="depot")
    category = require_filter(store, category_code, field="category")
    scoped = scoped_assets(store, depot, category, value_column)
    return AssetTrendScope(
        start=start,
        end=end,
        checked_limit=checked,
        depot=depot,
        category=category,
        start_text=format_instant(start),
        end_text=format_instant(end),
        segments=month_segments(start, end),
        scoped=scoped,
        scope_ids={int(asset["id"]) for asset in scoped},
        extra=extra,
    )


def asset_months(
    monthly: Mapping[tuple[Any, str], Mapping[str, Any]],
    key: Any,
    segments: list[dict[str, Any]],
    blank_month: Callable[[Mapping[str, Any]], dict[str, Any]],
) -> list[dict[str, Any]]:
    """One asset's month cells, zero-filled where nothing happened."""
    return [dict(monthly.get((key, str(s["month"]))) or blank_month(s)) for s in segments]


def finish_asset_report(
    scope: AssetTrendScope,
    fleet_months: list[dict[str, Any]],
    ranked: list[dict[str, Any]],
    totals: dict[str, Any],
    **head: Any,
) -> dict[str, Any]:
    """The report dict every per-asset trend returns, limit applied.

    ``head`` carries a report's own keys (a tax rate) in their place
    after the window bounds.
    """
    selected, truncated = capped(ranked, scope.checked_limit)
    return dict(
        starts_at=scope.start_text,
        ends_at=scope.end_text,
        **head,
        depot_code=scope.depot,
        category_code=scope.category,
        months=scope.segments,
        fleet_months=fleet_months,
        assets=selected,
        asset_count=len(selected),
        truncated=truncated,
        totals=totals,
    )


def asset_entry_head(
    asset: Mapping[str, Any],
    value_column: str,
    months: list[dict[str, Any]],
    *,
    entry_key: str | None = None,
) -> dict[str, Any]:
    """The register head every per-asset trend entry starts with."""
    return dict(
        asset_code=str(asset["code"]),
        name=str(asset["name"]),
        status=str(asset["status"]),
        depot_code=str(asset["depot_code"]),
        category_code=str(asset["category_code"]),
        **{entry_key or value_column: int(asset[value_column])},
        months=months,
    )


def asset_entries(
    scope: AssetTrendScope,
    monthly: Mapping[tuple[Any, str], Mapping[str, Any]],
    blank_month: Callable[[Mapping[str, Any]], dict[str, Any]],
    sum_keys: Iterable[str],
    value_column: str,
    *,
    entry_key: str | None = None,
    key_field: str = "id",
    extra: Callable[
        [Mapping[str, Any], Any, list[dict[str, Any]]],
        tuple[Mapping[str, Any], Mapping[str, Any]],
    ]
    | None = None,
) -> list[dict[str, Any]]:
    """Scoped asset entries: register head, report figures, month sums.

    ``extra`` returns the report's own figures before and after the
    summed month keys, so each entry keeps its established key order.
    Monthly cells are keyed by asset id unless ``key_field`` names the
    register field the cohort used instead.
    """
    keys = tuple(sum_keys)
    entries: list[dict[str, Any]] = []
    for asset in scope.scoped:
        key = int(asset[key_field]) if key_field == "id" else str(asset[key_field])
        months = asset_months(monthly, key, scope.segments, blank_month)
        before, after = extra(asset, key, months) if extra is not None else ({}, {})
        entries.append(
            dict(
                **asset_entry_head(asset, value_column, months, entry_key=entry_key),
                **before,
                **{name: sum(int(month[name]) for month in months) for name in keys},
                **after,
            )
        )
    return entries


def asset_totals(
    entries: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    fleet: list[dict[str, Any]],
    sum_keys: Iterable[str],
    *,
    active_key: str,
    direction_counts: Mapping[str, int],
    before: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
    outside: Mapping[str, Any] | None = None,
    window: Mapping[str, Any] | None = None,
    window_keys: Iterable[str] | None = None,
    unattributed: bool = True,
) -> dict[str, Any]:
    """Totals every per-asset trend reports, in established key order.

    ``before`` and ``after`` carry the report's own figures in their
    places around the fleet, out-of-scope and window sums.
    """
    keys = tuple(sum_keys)
    totals: dict[str, Any] = dict(
        asset_count=len(entries),
        month_count=len(segments),
        active_asset_count=sum(1 for entry in entries if entry[active_key]),
        **(before or {}),
        **fleet_totals(fleet, keys, unattributed_keys=keys if unattributed else None),
    )
    if outside is not None:
        totals.update(prefixed_totals(outside, keys, "out_of_scope_"))
    if window is not None:
        totals.update(
            prefixed_totals(window, tuple(window_keys) if window_keys else keys, "window_")
        )
    totals.update(after or {})
    totals["direction_counts"] = direction_counts
    return totals


def finish_money_asset_report(
    scope: AssetTrendScope,
    entries: list[dict[str, Any]],
    fleet_months: list[dict[str, Any]],
    sum_keys: Iterable[str],
    *,
    rank_keys: tuple[str, str],
    active_key: str,
    directions: Iterable[str],
    before: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
    outside: Mapping[str, Any] | None = None,
    window: Mapping[str, Any] | None = None,
    window_keys: Iterable[str] | None = None,
    unattributed: bool = True,
    totals_hook: Callable[[dict[str, Any]], None] | None = None,
    **head: Any,
) -> dict[str, Any]:
    """Rank, total and finish a money asset trend in established order.

    Entries rank by the two ``rank_keys`` descending, then asset code;
    ``before``/``after``/``head`` carry the report's own figures.
    """
    first, second = rank_keys
    ranked = rank_entries(
        entries, lambda e: (-int(e[first]), -int(e[second]), str(e["asset_code"]))
    )
    totals = asset_totals(
        entries,
        scope.segments,
        fleet_months,
        sum_keys,
        active_key=active_key,
        direction_counts=direction_counts(entries, directions),
        before=before,
        after=after,
        outside=outside,
        window=window,
        window_keys=window_keys,
        unattributed=unattributed,
    )
    if totals_hook is not None:
        totals_hook(totals)
    return finish_asset_report(scope, fleet_months, ranked, totals, **head)


def register_filter_code(
    store: Store, value: str | None, *, field: str, table: str, code: str
) -> str | None:
    """A depot/category filter code, checked against the register."""
    if value is None:
        return None
    checked = require_code(value, field=field)
    if table == "depots":
        found = store.fetch_one("SELECT id FROM depots WHERE code = ?", (checked,))
    elif table == "assets":
        found = store.fetch_one("SELECT id FROM assets WHERE code = ?", (checked,))
    else:
        found = store.fetch_one("SELECT id FROM categories WHERE code = ?", (checked,))
    if found is None:
        raise NotFoundError(f"no {field.removesuffix('_code')} with code {checked!r}", code=code)
    return checked


def rate_assets(store: Store, depot: str | None, category: str | None) -> list[dict[str, Any]]:
    """Registered assets in scope, with current depot/category/status."""
    rows = store.fetch_all(
        "SELECT assets.code AS code, assets.name AS name, assets.status AS status, "
        "depots.code AS depot_code, categories.code AS category_code "
        "FROM assets "
        "JOIN depots ON depots.id = assets.depot_id "
        "JOIN categories ON categories.id = assets.category_id "
        "WHERE (? IS NULL OR depots.code = ?) "
        "AND (? IS NULL OR categories.code = ?) "
        "ORDER BY assets.code",
        (depot, depot, category, category),
    )
    keys = ("name", "status", "depot_code", "category_code")
    return [
        {"asset_code": str(row["code"]), **{key: str(row[key]) for key in keys}} for row in rows
    ]


class RateTrendScope(NamedTuple):
    """The checked window and register filters one rate trend reads."""

    starts: datetime
    ends: datetime
    depot: str | None
    category: str | None
    cap: int | None
    segments: list[tuple[int, int, int]]
    month_index: dict[tuple[int, int], int]
    exposure: list[int]
    labels: list[str]


RateScaffoldResult = tuple[
    RateTrendScope,
    list[dict[str, Any]],
    dict[str, list[dict[str, Any]]],
    list[dict[str, Any]],
    dict[str, Any],
    Any,
]


def rate_trend_scope(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None,
    category_code: str | None,
    limit: int | None,
    moment_fn: Callable[..., datetime],
    require_window_fn: Callable[[datetime, datetime], None],
    month_segments_fn: Callable[[datetime, datetime], list[tuple[int, int, int]]],
) -> RateTrendScope:
    """Window, filters and month exposure for one per-asset rate trend.

    Refusal order is the one these reports have always used: instants,
    window order and cap, depot and category filters, then row limit.
    """
    starts = moment_fn(starts_at, field="starts_at")
    ends = moment_fn(ends_at, field="ends_at")
    require_window_fn(starts, ends)
    require_window_cap(starts, ends)
    depot = register_filter_code(
        store, depot_code, field="depot_code", table="depots", code="depot_not_found"
    )
    category = register_filter_code(
        store, category_code, field="category_code", table="categories", code="category_not_found"
    )
    cap = checked_limit(limit)
    segments = month_segments_fn(starts, ends)
    return RateTrendScope(
        starts=starts,
        ends=ends,
        depot=depot,
        category=category,
        cap=cap,
        segments=segments,
        month_index={(year, month): pos for pos, (year, month, _) in enumerate(segments)},
        exposure=[seconds for _, _, seconds in segments],
        labels=[f"{year:04d}-{month:02d}" for year, month, _ in segments],
    )


def rate_month_head(
    scope: RateTrendScope,
    pos: int,
    *,
    month_names: Sequence[str] = MONTH_NAMES,
    full_month_seconds: Callable[[int, int], int] = full_month_seconds,
) -> dict[str, Any]:
    """The calendar head every rate-trend fleet month starts with."""
    year, month, _ = scope.segments[pos]
    return dict(
        year=year,
        month=month,
        name=month_names[month - 1],
        label=scope.labels[pos],
        exposure_seconds=scope.exposure[pos],
        complete=scope.exposure[pos] == full_month_seconds(year, month),
    )


def complete_month_count(
    scope: RateTrendScope,
    full_month_seconds: Callable[[int, int], int] = full_month_seconds,
) -> int:
    """How many touched months the window covers whole."""
    return sum(
        1
        for pos, (year, month, _) in enumerate(scope.segments)
        if scope.exposure[pos] == full_month_seconds(year, month)
    )


def slope_extreme(
    entries: list[dict[str, Any]],
    key: str,
    *,
    steepest: bool = False,
    segment_count: int | None = None,
) -> dict[str, Any] | None:
    """Fastest-rising (or steepest-falling) entry by exact slope."""
    rated = [
        entry
        for entry in entries
        if entry[key] is not None and (segment_count is None or segment_count >= 3)
    ]
    if not rated:
        return None
    if steepest:
        return min(rated, key=lambda entry: (entry[key], int(entry["rank"])))
    return max(rated, key=lambda entry: (entry[key], -int(entry["rank"])))


def rate_extreme(entries: list[dict[str, Any]], count_key: str) -> dict[str, Any] | None:
    """Highest exact-rate entry, count then rank breaking ties."""
    rated = [entry for entry in entries if entry["_exact_rate"] is not None]
    if not rated:
        return None
    return max(
        rated, key=lambda entry: (entry["_exact_rate"], int(entry[count_key]), -int(entry["rank"]))
    )


def drop_exact(entries: list[dict[str, Any]], *keys: str) -> None:
    """Remove the exact-figure keys a report never publishes."""
    for entry in entries:
        for key in keys:
            del entry[key]


def scoped_cohort(
    assets: list[dict[str, Any]], cohort: dict[str, list[dict[str, Any]]]
) -> dict[str, list[dict[str, Any]]]:
    """Cohort months for in-scope assets only, by asset code."""
    in_scope = {str(asset["asset_code"]) for asset in assets}
    return {code: months for code, months in cohort.items() if code in in_scope}


def merged_fleet_months(
    cohort: dict[str, list[dict[str, Any]]],
    segment_count: int,
    blank: Callable[[], dict[str, Any]],
    *,
    max_key: str | None = None,
    set_keys: tuple[str, ...] = ("customers",),
    counter_keys: tuple[str, ...] = (),
    skip_keys: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """Fleet months summed over cohort assets.

    Plain figures add; ``set_keys`` union, ``counter_keys`` add per
    name, ``max_key`` keeps the largest, ``skip_keys`` never merge.
    """
    fleet_months = [blank() for _ in range(segment_count)]
    for months in cohort.values():
        for pos, month in enumerate(months):
            for key, value in month.items():
                if key in set_keys:
                    fleet_months[pos][key] |= value
                elif key in counter_keys:
                    counter: dict[str, int] = fleet_months[pos][key]
                    for name, count in value.items():
                        counter[name] = counter.get(name, 0) + count
                elif key == max_key:
                    fleet_months[pos][key] = max(int(fleet_months[pos][key]), int(value))
                elif key not in skip_keys:
                    fleet_months[pos][key] += value
    return fleet_months


def rate_report_scaffold(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    depot_code: str | None,
    category_code: str | None,
    limit: int | None,
    moment_fn: Callable[..., datetime],
    require_window_fn: Callable[[datetime, datetime], None],
    month_segments_fn: Callable[[datetime, datetime], list[tuple[int, int, int]]],
    cohort_fn: Callable[[RateTrendScope], dict[str, list[dict[str, Any]]]],
    blank_month: Callable[[], dict[str, Any]],
    trend_fn: Callable[[list[dict[str, Any]], list[str]], dict[str, Any]] | None = None,
    extra_fn: Callable[[RateTrendScope], Any] | None = None,
    fleet_trend_fn: Callable[[RateTrendScope, list[dict[str, Any]]], dict[str, Any]] | None = None,
    **fleet_kwargs: Any,
) -> RateScaffoldResult:
    """Scope, assets, cohort, fleet months/trend and extra for a rate report.

    Order matches the hand-built heads: scope refusals, registered
    assets, the cohort narrowed to them, the report's extra lookup
    (open items at window end), then fleet months and their trend.
    Maintenance fleet months drop the merged ``intervals`` key.
    """
    scope = rate_trend_scope(
        store,
        starts_at,
        ends_at,
        depot_code=depot_code,
        category_code=category_code,
        limit=limit,
        moment_fn=moment_fn,
        require_window_fn=require_window_fn,
        month_segments_fn=month_segments_fn,
    )
    assets = rate_assets(store, scope.depot, scope.category)
    cohort = scoped_cohort(assets, cohort_fn(scope))
    extra = extra_fn(scope) if extra_fn is not None else None
    fleet_months = merged_fleet_months(cohort, len(scope.segments), blank_month, **fleet_kwargs)
    for month in fleet_months:
        month.pop("intervals", None)
    if fleet_trend_fn is not None:
        fleet_trend = fleet_trend_fn(scope, fleet_months)
    elif trend_fn is not None:
        fleet_trend = trend_fn(fleet_months, scope.labels)
    else:
        fleet_trend = {}
    return scope, assets, cohort, fleet_months, fleet_trend, extra


def rate_scaffold_fn(
    cohort_fn: Callable[[Store, RateTrendScope], dict[str, list[dict[str, Any]]]],
    blank_month: Callable[[], dict[str, Any]],
    trend_fn: Callable[[list[dict[str, Any]], list[str]], dict[str, Any]] | None = None,
    *,
    moment_fn: Callable[..., datetime],
    require_window_fn: Callable[[datetime, datetime], None],
    month_segments_fn: Callable[[datetime, datetime], list[tuple[int, int, int]]],
    extra_fn: Callable[[Store, RateTrendScope], Any] | None = None,
    fleet_trend_fn: Callable[[RateTrendScope, list[dict[str, Any]]], dict[str, Any]] | None = None,
    **fleet_kwargs: Any,
) -> Callable[[Store, Instant, Instant, str | None, str | None, int | None], RateScaffoldResult]:
    """Bind one rate report's cohort, blank month and trend readers.

    The bound scaffold takes only the store, window and filters each
    report call carries; cohort and extra readers receive the store
    beside the scope, in the order ``rate_report_scaffold`` runs them.
    """
    return lambda store, starts_at, ends_at, depot_code, category_code, limit: rate_report_scaffold(
        store,
        starts_at,
        ends_at,
        depot_code,
        category_code,
        limit,
        moment_fn,
        require_window_fn,
        month_segments_fn,
        lambda scope: cohort_fn(store, scope),
        blank_month,
        trend_fn,
        extra_fn=(lambda scope: extra_fn(store, scope)) if extra_fn is not None else None,
        fleet_trend_fn=fleet_trend_fn,
        **fleet_kwargs,
    )


def rate_extremes(
    entries: list[dict[str, Any]],
    directions: tuple[str, ...],
    count_key: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, int]]:
    """Fastest-worsening, highest-rate and direction counts.

    Exact slope/rate keys are dropped once read, as reports never
    publish them.
    """
    fastest = slope_extreme(entries, "_exact_slope")
    worst = rate_extreme(entries, count_key)
    counts = direction_counts(entries, directions)
    drop_exact(entries, "_exact_slope", "_exact_rate")
    return fastest, worst, counts


def rate_totals_tail(
    scope: RateTrendScope,
    assets: list[dict[str, Any]],
    entries: list[dict[str, Any]],
    fleet_trend: dict[str, Any],
    extremes: tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, int]],
    count_key: str,
    assets_with_key: str,
    full_month_seconds: Callable[[int, int], int] = full_month_seconds,
) -> dict[str, Any]:
    """The totals tail every worsening-rate asset trend ends with.

    Months touched, complete months, fleet size, how many assets carry
    the counted event at all, then the fleet direction and slope, the
    direction counts, and the fastest-worsening and highest-rate asset
    codes (``None`` when no asset qualifies), in that order.
    ``extremes`` is the ``rate_extremes`` triple.
    """
    fastest, worst, direction_counts = extremes
    return {
        "months_touched": len(scope.segments),
        "complete_months": complete_month_count(scope, full_month_seconds),
        "assets": len(assets),
        assets_with_key: sum(1 for e in entries if int(e[count_key]) > 0),
        "fleet_direction": fleet_trend["direction"],
        "fleet_slope_points_per_month": fleet_trend["slope_points_per_month"],
        "direction_counts": direction_counts,
        "fastest_worsening_asset": str(fastest["asset_code"]) if fastest else None,
        "highest_rate_asset": str(worst["asset_code"]) if worst else None,
    }


def finish_rate_report(
    scope: RateTrendScope,
    months: list[dict[str, Any]],
    entries: list[dict[str, Any]],
    totals: dict[str, Any],
    **head: Any,
) -> dict[str, Any]:
    """The report dict every per-asset rate trend returns, cap applied.

    ``head`` carries a report's own keys (a grace period) in their
    place after the depot/category filters.
    """
    return dict(
        starts_at=format_instant(scope.starts),
        ends_at=format_instant(scope.ends),
        depot_code=scope.depot,
        category_code=scope.category,
        **head,
        months=months,
        assets=entries[: scope.cap] if scope.cap is not None else entries,
        totals=totals,
    )


def single_rate_asset(
    report_fn: Callable[..., dict[str, Any]],
    store: Store,
    asset_code: str,
    starts_at: Instant,
    ends_at: Instant,
    fleet_key: str,
    total_key: str,
) -> dict[str, Any]:
    """One asset's rate trend, keeping its fleet rank."""
    code = require_code(asset_code, field="asset_code")
    if store.fetch_one("SELECT id FROM assets WHERE code = ?", (code,)) is None:
        raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    report = report_fn(store, starts_at, ends_at)
    for entry in report["assets"]:
        if entry["asset_code"] == code:
            return dict(
                starts_at=report["starts_at"],
                ends_at=report["ends_at"],
                **{fleet_key: report["totals"][total_key]},
                **entry,
            )
    raise AssertionError("registered asset missing from its own report")


def rate_trend_rows(
    report: Mapping[str, Any],
    *,
    source: str,
    month_keys: Iterable[str],
    customers: bool = True,
    asset_first: bool = False,
) -> list[dict[str, Any]]:
    """Flat asset-by-month rows; foreign mappings refused ``bad_report``.

    ``asset_first`` puts asset_code ahead of depot/category/status/rank,
    the column order the booking and demand rows have always used.
    """
    assets = report.get("assets") if isinstance(report, Mapping) else None
    if not isinstance(assets, list):
        raise ValidationError(f"report is not an {source} report", code="bad_report")
    keys = tuple(month_keys)
    rows: list[dict[str, Any]] = []
    for entry in assets:
        if (
            not isinstance(entry, Mapping)
            or "asset_code" not in entry
            or "direction" not in entry
            or not isinstance(entry.get("months"), list)
        ):
            raise ValidationError(f"report is not an {source} report", code="bad_report")
        for month in entry["months"]:
            if not isinstance(month, Mapping) or "label" not in month:
                raise ValidationError(f"report is not an {source} report", code="bad_report")
            head = ("depot_code", "category_code", "status", "rank")
            if asset_first:
                row = {"asset_code": entry["asset_code"]}
                row.update({key: entry.get(key) for key in head})
                row.update(direction=entry["direction"])
            else:
                row = {key: entry.get(key) for key in head}
                row.update(asset_code=entry["asset_code"], direction=entry["direction"])
            row.update(label=month["label"])
            if customers:
                row.update(customers=month.get("customers"))
            row.update({key: month.get(key) for key in keys})
            rows.append(row)
    return rows


def rate_flat_rows_fn(
    name: str,
    *key_groups: str | Iterable[str],
    customers: bool = True,
    asset_first: bool = False,
) -> Callable[[Mapping[str, Any]], list[dict[str, Any]]]:
    """One asset rate report's flat rows function, with its month keys."""
    keys = tuple(
        key for group in key_groups for key in (group.split() if isinstance(group, str) else group)
    )

    def rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
        return rate_trend_rows(
            report,
            source=f"asset {name} trend",
            month_keys=keys,
            customers=customers,
            asset_first=asset_first,
        )

    rows.__name__ = f"asset_{name}_trend_rows"
    rows.__doc__ = "Flat asset-by-month rows for CSV/table rendering."
    return rows


def fleet_months(
    entries: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    blank_month: Callable[[Mapping[str, Any]], dict[str, Any]],
    sum_keys: Iterable[str],
    *,
    active_key: str,
    rental_counts: Mapping[str, Any] | None = None,
    count_key: str = "rental_count",
    extra_sum_keys: Iterable[str] = (),
    unattributed: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Scope months: summed keys, active assets, rentals, unattributed.

    Key order matches the hand-built fleet months these replace:
    summed keys, rental count, unattributed keys, active count.
    """
    keys = tuple(sum_keys)
    fleet: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        month = blank_month(segment)
        for key in keys:
            month[key] = sum(int(entry["months"][index][key]) for entry in entries)
        for key in extra_sum_keys:
            month[key] = sum(int(entry["months"][index][key]) for entry in entries)
        if rental_counts is not None:
            month[count_key] = len(rental_counts[str(segment["month"])])
        if unattributed is not None:
            stray = unattributed[str(segment["month"])]
            month.update({f"unattributed_{key}": int(stray[key]) for key in keys})
        month["active_asset_count"] = sum(
            1 for entry in entries if entry["months"][index][active_key]
        )
        fleet.append(month)
    return fleet


def asset_report_scaffold(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None,
    category_code: str | None,
    limit: int | None,
    value_column: str,
    aggregates: Callable[..., dict[str, Any]],
    blank_month: Callable[[Mapping[str, Any]], dict[str, Any]],
    sum_keys: Iterable[str],
    active_key: str,
    moment_fn: Callable[..., datetime] = moment,
    extra_check: Callable[[], Any] | None = None,
    entry_key: str | None = None,
    key_field: str = "id",
    rental_counts_key: str | None = "scope_rentals_by_month",
    count_key: str = "rental_count",
    extra_sum_keys: Iterable[str] = (),
    unattributed_key: str | None = "unattributed",
    extra_factory: Callable[..., tuple[Mapping[str, Any], Mapping[str, Any]]] | None = None,
    aggregate_extra: bool = False,
    datetime_code_aggregates: bool = False,
) -> tuple[AssetTrendScope, dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Scope, cohort data, entries and fleet months for one asset trend.

    The order is the one every report used by hand: scope refusals
    first, then the cohort aggregate over the scope, entries from its
    monthly cells, and fleet months carrying the cohort's unattributed
    figures where it has them. ``extra_factory`` builds the per-entry
    extra figures from the cohort data once it exists. A cohort keyed
    by asset code instead of id reads the window as datetimes and the
    scope as codes with ``datetime_code_aggregates``.
    """
    scope = asset_trend_scope(
        store,
        starts_at,
        ends_at,
        depot_code=depot_code,
        category_code=category_code,
        limit=limit,
        value_column=value_column,
        moment_fn=moment_fn,
        extra_check=extra_check,
    )
    args: tuple[Any, ...]
    if datetime_code_aggregates:
        args = (
            store,
            CohortMoments(scope.start, scope.end, scope.segments),
            {str(asset["code"]) for asset in scope.scoped},
        )
    else:
        args = (
            store,
            CohortWindow(scope.start_text, scope.end_text, scope.segments),
            scope.scope_ids,
        )
    data = aggregates(*args, scope.extra) if aggregate_extra else aggregates(*args)
    entries = asset_entries(
        scope,
        data["monthly"],
        blank_month,
        sum_keys,
        value_column,
        entry_key=entry_key,
        key_field=key_field,
        extra=(
            (lambda asset, key, months: extra_factory(data, asset, key, months))
            if extra_factory is not None
            else None
        ),
    )
    fleet = fleet_months(
        entries,
        scope.segments,
        blank_month,
        sum_keys,
        active_key=active_key,
        rental_counts=data[rental_counts_key] if rental_counts_key else None,
        count_key=count_key,
        extra_sum_keys=extra_sum_keys,
        unattributed=data[unattributed_key] if unattributed_key else None,
    )
    return scope, data, entries, fleet


def asset_scaffold_fn(
    value_column: str,
    aggregates: Callable[..., dict[str, Any]],
    blank_month: Callable[[Mapping[str, Any]], dict[str, Any]],
    sum_keys: Iterable[str],
    active_key: str,
    extra_factory: Callable[..., tuple[Mapping[str, Any], Mapping[str, Any]]] | None = None,
    **options: Any,
) -> Callable[..., Any]:
    """Bind one report's cohort pieces to :func:`asset_report_scaffold`;
    the reader takes store, window, filters and an optional check."""

    def scaffold(
        store: Store,
        starts_at: Instant,
        ends_at: Instant,
        depot_code: str | None,
        category_code: str | None,
        limit: int | None,
        extra_check: Callable[[], Any] | None = None,
    ) -> Any:
        return asset_report_scaffold(store, starts_at, ends_at, depot_code=depot_code,
            category_code=category_code, limit=limit, value_column=value_column,
            aggregates=aggregates, blank_month=blank_month, sum_keys=sum_keys,
            active_key=active_key, extra_check=extra_check,
            extra_factory=extra_factory, **options)  # fmt: skip

    return scaffold


def trend_extra_fn(
    *,
    count_key: str = "rental_count",
    count_source: str = "asset_rentals",
    opening_key: str | None = None,
    methods: bool = False,
    kinds: Iterable[str] = (),
    kind_cents_from: int = 0,
    kind_counts: bool = False,
) -> Callable[..., tuple[dict[str, Any], dict[str, Any]]]:
    """Per-entry extra figures for one asset money trend.

    The distinct-rental count every report carries, plus whichever of
    an opening balance, sorted payment methods, or per-kind totals
    (cents, and optionally charge counts) that report shows. Kind
    cents may start past the first kind when it is already a total.
    """
    kind_names = tuple(kinds)

    def extra(
        data: dict[str, Any], _asset: Any, asset_id: Any, _months: Any
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        head: dict[str, Any] = {count_key: len(data[count_source].get(asset_id, set()))}
        if opening_key is not None:
            head[opening_key] = int(data["opening"].get(asset_id, 0))
        if methods:
            head["methods"] = dict(sorted(data["methods"].get(asset_id, {}).items()))
        tail: dict[str, Any] = {}
        if kind_names:
            asset_kinds = data["kinds"].get(asset_id, dict.fromkeys(kind_names, 0))
            tail.update(
                {f"{kind}_cents": asset_kinds[kind] for kind in kind_names[kind_cents_from:]}
            )
            if kind_counts:
                asset_counts = data["kind_counts"].get(asset_id, dict.fromkeys(kind_names, 0))
                tail.update({f"{kind}_charge_count": asset_counts[kind] for kind in kind_names})
        return head, tail

    return extra


def rank_entries(
    entries: list[dict[str, Any]], key: Callable[[dict[str, Any]], Any]
) -> list[dict[str, Any]]:
    """Entries in rank order, each stamped with its 1-based rank."""
    ranked = sorted(entries, key=key)
    for position, entry in enumerate(ranked, start=1):
        entry["rank"] = position
    return ranked


def rate_entries(
    assets: Iterable[Mapping[str, Any]],
    cohort: Mapping[str, list[dict[str, Any]]],
    segments: list[dict[str, Any]],
    blank_month: Callable[[], dict[str, Any]],
    build: Callable[[Mapping[str, Any], str, list[dict[str, Any]]], dict[str, Any]],
    reasons: Callable[[Mapping[str, Any]], list[str]],
    key: Callable[[dict[str, Any]], Any],
) -> list[dict[str, Any]]:
    """Ranked rate entries: each asset's cohort months or blanks, built,
    reasoned, then ranked by ``key``."""
    entries = []
    for asset in assets:
        code = str(asset["asset_code"])
        months = cohort.get(code, [blank_month() for _ in segments])
        entry = build(asset, code, months)
        entry["reasons"] = reasons(entry)
        entries.append(entry)
    return rank_entries(entries, key)


def month_sums(months: Iterable[Mapping[str, Any]], keys: Iterable[str]) -> dict[str, int]:
    """Exact integer totals for ``keys`` over months or entries."""
    months = list(months)
    return {key: sum(int(month[key]) for month in months) for key in keys}


def direction_counts(
    entries: Iterable[Mapping[str, Any]], directions: Iterable[str]
) -> dict[str, int]:
    """How many entries carry each direction, in direction order."""
    entries = list(entries)
    return {name: sum(1 for entry in entries if entry["direction"] == name) for name in directions}


def filtered_by_scope(
    entries: list[dict[str, Any]],
    customer: str | None,
    depot: str | None,
    category: str | None,
) -> list[dict[str, Any]]:
    """Entries narrowed by each named scope code, in scope order."""
    for key, wanted in (
        ("customer_code", customer),
        ("depot_code", depot),
        ("category_code", category),
    ):
        if wanted is not None:
            entries = [entry for entry in entries if entry[key] == wanted]
    return entries


def capped(ranked: list[dict[str, Any]], limit: int | None) -> tuple[list[dict[str, Any]], bool]:
    """The listed entries and whether the limit cut the list."""
    truncated = limit is not None and len(ranked) > limit
    return (ranked[:limit] if truncated else ranked), truncated


def single_asset(report: Mapping[str, Any], wanted: str, **head: Any) -> dict[str, Any]:
    """One asset's entry at fleet rank, with fleet months and totals."""
    for entry in report["assets"]:
        if entry["asset_code"] == wanted:
            return dict(
                **head,
                asset=entry,
                fleet_months=report["fleet_months"],
                totals=report["totals"],
            )
    raise NotFoundError(f"asset {wanted!r} does not exist", code="asset_not_found")


def asset_trend_single(
    report_fn: Callable[..., dict[str, Any]],
    store: Store,
    asset_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    head_keys: Iterable[str] = (),
    **report_kwargs: Any,
) -> dict[str, Any]:
    """Run one asset trend report and return the named asset at rank."""
    wanted = require_code(asset_code, field="asset_code")
    report = report_fn(store, starts_at, ends_at, **report_kwargs)
    head = {key: report[key] for key in ("starts_at", "ends_at", *head_keys)}
    return single_asset(report, wanted, **head)


def named_single(
    single: Callable[..., dict[str, Any]], report_fn: Callable[..., dict[str, Any]], doc: str
) -> Callable[..., dict[str, Any]]:
    """Name and document a bound one-entry reader after its report."""
    single.__name__ = report_fn.__name__.removesuffix("_report")
    single.__doc__ = doc
    return single


def option_single_fn(
    runner: Callable[..., dict[str, Any]],
    report_fn: Callable[..., dict[str, Any]],
    *,
    option: tuple[str, int] | None,
    doc: str,
    depot: bool = False,
) -> Callable[..., dict[str, Any]]:
    """One-entry reader bound to its report; ``option`` is the report's
    single keyword (name, default), echoed in the head beside the entry.
    ``depot`` also allows the depot filter through to the runner."""

    def single(
        store: Store, code: str, starts_at: Instant, ends_at: Instant, **options: Any
    ) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        if depot:
            extra["depot_code"] = options.pop("depot_code", None)
        if option is None:
            if options:
                raise TypeError(f"unexpected keyword {next(iter(options))!r}")
            return runner(report_fn, store, code, starts_at, ends_at, **extra)
        name, default = option
        value = options.pop(name, default)
        if options:
            raise TypeError(f"unexpected keyword {next(iter(options))!r}")
        return runner(
            report_fn,
            store,
            code,
            starts_at,
            ends_at,
            **extra,
            head_keys=(name,),
            **{name: value},
        )

    return named_single(single, report_fn, doc)


def asset_trend_single_fn(
    report_fn: Callable[..., dict[str, Any]], option: tuple[str, int] | None = None
) -> Callable[..., dict[str, Any]]:
    """One-asset reader bound to its report; ``option`` is the report's
    single keyword (name, default), echoed in the head beside the entry."""
    return option_single_fn(
        asset_trend_single,
        report_fn,
        option=option,
        doc="One asset's entry at fleet rank, with fleet months and totals.",
    )


def rate_asset_single_fn(
    report_fn: Callable[..., dict[str, Any]], fleet_key: str, total_key: str
) -> Callable[..., dict[str, Any]]:
    """One-asset rate reader bound to its report and fleet total."""

    def single(
        store: Store, asset_code: str, starts_at: Instant, ends_at: Instant
    ) -> dict[str, Any]:
        return single_rate_asset(
            report_fn, store, asset_code, starts_at, ends_at, fleet_key, total_key
        )

    return named_single(single, report_fn, "One asset's rate trend, keeping its fleet rank.")


def asset_trend_rows(
    report: Mapping[str, Any],
    *,
    marker_key: str,
    source: str,
    extra_keys: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """One row per asset-month; foreign mappings refused ``bad_report``."""
    return trend_rows(
        report,
        entries_key="assets",
        code_key="asset_code",
        marker_key=marker_key,
        source=source,
        extra_keys=extra_keys,
    )


def report_entry(
    report: Mapping[str, Any],
    list_key: str,
    code_key: str,
    code: str,
    header: Sequence[str | tuple[str, tuple[str, ...]]] = (),
    *,
    wrap_key: str | None = None,
    missing: Exception,
) -> dict[str, Any]:
    """One report entry by code, header keys first, rank kept.

    ``header`` names report keys copied ahead of the entry (a pair
    reads a nested path, for fleet totals); ``wrap_key`` nests the
    entry under that key instead of spreading it. An absent code
    raises the caller's own ``missing`` refusal.
    """
    for entry in report[list_key]:
        if entry[code_key] == code:
            head: dict[str, Any] = {}
            for item in header:
                if isinstance(item, str):
                    head[item] = report[item]
                else:
                    value: Any = report
                    for step in item[1]:
                        value = value[step]
                    head[item[0]] = value
            if wrap_key is not None:
                return {**head, wrap_key: entry}
            return {**head, **entry}
    raise missing


def report_rows(
    report: Mapping[str, Any],
    list_key: str,
    message: str,
    required_keys: str | Sequence[str] = (),
    keys: str | Sequence[str] | None = None,
    *,
    get: bool = False,
    join_key: str | None = None,
    join: Iterable[str] = (),
    join_str: bool = False,
    drop: Iterable[str] = (),
    required_list: str | None = None,
) -> list[dict[str, Any]]:
    """Flat rows from a report's entry list, foreign mappings refused.

    Every entry must be a mapping carrying ``required_keys`` (and a
    list at ``required_list`` when named) or the whole report refuses
    ``bad_report`` with the caller's ``message``. Rows copy the entry
    whole minus ``drop``, or project ``keys`` in order (``get`` reads
    absent keys as ``None``); each ``join`` key (or the single
    ``join_key``) then joins that entry list into one comma cell,
    stringified and defaulting to empty when ``join_str``. Key lists
    may be space-separated strings.
    """
    required = required_keys.split() if isinstance(required_keys, str) else required_keys
    names = keys.split() if isinstance(keys, str) else keys
    entries = report.get(list_key) if isinstance(report, Mapping) else None
    if not isinstance(entries, list) or any(
        not isinstance(entry, Mapping)
        or any(key not in entry for key in required)
        or (required_list is not None and not isinstance(entry.get(required_list), list))
        for entry in entries
    ):
        raise ValidationError(message, code="bad_report")
    dropped = set(drop)
    joined = tuple(join) + ((join_key,) if join_key is not None else ())
    rows: list[dict[str, Any]] = []
    for entry in entries:
        if names is None:
            row = {key: value for key, value in entry.items() if key not in dropped}
        elif get:
            row = {key: entry.get(key) for key in names}
        else:
            row = {key: entry[key] for key in names}
        for key in joined:
            values = entry.get(key, []) if join_str else entry[key]
            row[key] = ",".join(str(v) if join_str else v for v in values)
        rows.append(row)
    return rows


def single_reservation(
    store: Store,
    reservation_id: int,
    cohort: Callable[..., list[dict[str, Any]]],
    present: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    """One reservation's cohort entry; absurd ids and unknown refused."""
    if (
        isinstance(reservation_id, bool)
        or not isinstance(reservation_id, int)
        or not 1 <= reservation_id <= 2**63 - 1
    ):
        raise ValidationError("reservation_id must be a positive integer", code="bad_int")
    entries = cohort(store, "r.id = ?", (reservation_id,))
    if not entries:
        raise NotFoundError(
            f"reservation {reservation_id} does not exist", code="reservation_not_found"
        )
    return present(entries[0])


def _rows_fn(
    rows: Callable[..., list[dict[str, Any]]], source: str, doc: str, **options: Any
) -> Callable[[Mapping[str, Any]], list[dict[str, Any]]]:
    def trend_rows_fn(report: Mapping[str, Any]) -> list[dict[str, Any]]:
        return rows(report, source=source, **options)

    trend_rows_fn.__name__ = source.removesuffix("_report") + "_rows"
    trend_rows_fn.__doc__ = doc
    return trend_rows_fn


def asset_trend_rows_fn(
    marker_key: str, source: str, extra_keys: Iterable[str] = ()
) -> Callable[[Mapping[str, Any]], list[dict[str, Any]]]:
    """One asset report's rows function, with its marker and source."""
    return _rows_fn(
        asset_trend_rows,
        source,
        "One row per asset-month; foreign mappings refused ``bad_report``.",
        marker_key=marker_key,
        extra_keys=extra_keys,
    )


def category_trend_rows_fn(
    marker_key: str, source: str
) -> Callable[[Mapping[str, Any]], list[dict[str, Any]]]:
    """One category report's rows function, with its marker and source."""
    return _rows_fn(
        trend_rows,
        source,
        "One row per category-month; foreign mappings refused ``bad_report``.",
        entries_key="categories",
        code_key="category_code",
        marker_key=marker_key,
    )


def series_trend_fn(**options: Any) -> Callable[[list[dict[str, Any]]], dict[str, Any]]:
    """A report's trend reading: the shared series fit with its keys."""

    def trend(months: list[dict[str, Any]]) -> dict[str, Any]:
        return series_trend(months, **options)

    return trend


def series_trend(
    months: list[dict[str, Any]],
    *,
    value_key: str,
    count_key: str,
    label: str,
    annualised: bool = True,
    annualised_key: str | None = None,
    active_keys: tuple[str, ...] = (),
    up_label: str = "growing",
    streaks: bool = True,
    intercept_key: bool = True,
    active_bounds: bool = True,
) -> dict[str, Any]:
    """Slope, direction, momentum, volatility and streaks for a series.

    Least-squares fit of the monthly ``value_key`` totals, exact
    fractions at two decimals; direction beyond 5%/month of mean
    absolute value, fewer than two active months (``count_key``)
    ``insufficient_data``, momentum compares halves. Result keys carry
    ``label`` where the value is named. ``annualised=False`` drops the
    run-rate key for balances, where annualising means nothing.
    """
    values = [int(month[value_key]) for month in months]
    count = len(values)
    active = [m for m in months if any(m[key] for key in (count_key, *active_keys))]
    mean = Fraction(sum(values), count)
    mean_absolute = Fraction(sum(abs(value) for value in values), count)
    slope: Fraction | None = None
    intercept: Fraction | None = None
    if count >= 2:
        mean_index = Fraction(count - 1, 2)
        terms = ((Fraction(i) - mean_index) * (Fraction(v) - mean) for i, v in enumerate(values))
        numerator = sum(terms, Fraction(0))
        denominator = sum(((Fraction(i) - mean_index) ** 2 for i in range(count)), Fraction(0))
        slope = numerator / denominator
        intercept = mean - slope * mean_index
    if len(active) < 2 or slope is None:
        direction = "insufficient_data"
    elif slope > mean_absolute / 20:
        direction = up_label
    elif slope < -mean_absolute / 20:
        direction = "declining"
    else:
        direction = "stable"
    half = count // 2
    first_half, second_half = sum(values[:half]), sum(values[half:])
    momentum = second_half - first_half if half else None
    variance = sum((Fraction(value) - mean) ** 2 for value in values) / count
    volatility = round(math.sqrt(float(variance)), 2)
    coefficient = round(volatility * 100 / float(mean), 2) if mean > 0 else None

    def streak(rising: bool) -> int:
        return trailing_streak(values, rising)

    peak = max(months, key=lambda month: int(month[value_key])) if active else None
    trough = min(months, key=lambda month: int(month[value_key])) if active else None
    fitted = dict(
        active_month_count=len(active),
        direction=direction,
        **(
            {
                "first_active_month": active[0]["month"] if active else None,
                "last_active_month": active[-1]["month"] if active else None,
            }
            if active_bounds
            else {}
        ),
        **{f"mean_monthly_{label}_cents": rounded(mean)},
        **(
            {(annualised_key or f"annualised_{label}_run_rate_cents"): rounded(mean * 12)}
            if annualised
            else {}
        ),
        slope_cents_per_month=None if slope is None else rounded(slope),
        **(
            {"intercept_cents": None if intercept is None else rounded(intercept)}
            if intercept_key
            else {}
        ),
        first_half_month_count=half,
        second_half_month_count=count - half,
        **{f"first_half_{label}_cents": first_half if half else None},
        **{f"second_half_{label}_cents": second_half},
        momentum_cents=momentum,
        momentum_percent=None if momentum is None else change_percent(momentum, first_half),
        volatility_cents=volatility,
        coefficient_of_variation_percent=coefficient,
        peak_month=None if peak is None else peak["month"],
        **{f"peak_{label}_cents": None if peak is None else int(peak[value_key])},
        trough_month=None if trough is None else trough["month"],
        **{f"trough_{label}_cents": None if trough is None else int(trough[value_key])},
        **(
            {"growth_streak_months": streak(True), "decline_streak_months": streak(False)}
            if streaks
            else {}
        ),
    )
    return fitted


def decorate_series(
    months: list[dict[str, Any]],
    *,
    value_key: str,
    label: str,
    scope: list[int] | None,
    extra: Callable[[dict[str, Any], int], dict[str, Any]] | None = None,
    extra_after_trailing: bool = False,
    before: Callable[[int, dict[str, Any]], None] | None = None,
) -> None:
    """Cumulative, change, trailing average and scope share per month.

    ``extra`` supplies the report's own rates for a month and its
    value, placed before the trailing average unless
    ``extra_after_trailing``; ``before`` runs first each month for
    figures the rates read. Key order matches the hand-written
    decorations these replace, share last.
    """
    cumulative = 0
    seen: list[int] = []
    previous: int | None = None
    for index, month in enumerate(months):
        if before is not None:
            before(index, month)
        value = int(month[value_key])
        seen.append(value)
        cumulative += value
        rates = extra(month, value) if extra is not None else {}
        month.update(
            **{f"cumulative_{label}_cents": cumulative},
            change_cents=None if previous is None else value - previous,
            change_percent=(
                None if previous is None else change_percent(value - previous, previous)
            ),
            **({} if extra_after_trailing else rates),
            **{f"trailing_3m_average_{label}_cents": trailing_3m_average(seen)},
            **(rates if extra_after_trailing else {}),
        )
        if scope is not None:
            month[f"share_of_scope_{label}_percent"] = percent(value, scope[index])
        previous = value


def decorate_series_fn(
    value_key: str,
    label: str,
    extra: Callable[[dict[str, Any], int], dict[str, Any]] | None = None,
    *,
    extra_after_trailing: bool = False,
) -> Callable[[list[dict[str, Any]], list[int] | None], None]:
    """A report's month decoration: the shared walk with its keys."""

    def decorate(months: list[dict[str, Any]], scope: list[int] | None) -> None:
        decorate_series(
            months,
            value_key=value_key,
            label=label,
            scope=scope,
            extra=extra,
            extra_after_trailing=extra_after_trailing,
        )

    return decorate


def cumulative_change_walk(
    months: list[dict[str, Any]],
    *,
    value_key: str,
    cumulative_key: str,
    tail: Callable[[int, dict[str, Any], int], dict[str, Any]] = lambda index, month, value: {},
    change_percent_fn: Callable[[int, int], float | None] | None = None,
) -> None:
    """Cumulative total and month change per month, then the tail.

    ``tail`` supplies the report's own figures for a month from its
    index, the month and its value, placed after ``change_percent``
    in the order the tail returns them.
    """
    cumulative = 0
    previous: int | None = None
    for index, month in enumerate(months):
        value = int(month[value_key])
        cumulative += value
        month[cumulative_key] = cumulative
        month["change_cents"] = None if previous is None else value - previous
        month["change_percent"] = (
            None
            if previous is None
            else (change_percent_fn or change_percent)(value - previous, previous)
        )
        month.update(tail(index, month, value))
        previous = value


def finish_money_entries(
    entries: list[dict[str, Any]],
    fleet_months: list[dict[str, Any]],
    value_key: str,
    decorate: Callable[[list[dict[str, Any]], list[int] | None], None],
    trend: Callable[[list[dict[str, Any]]], dict[str, Any]],
    reasons: Callable[[Mapping[str, Any]], list[str]],
    finish: Callable[[dict[str, Any], int], None],
) -> None:
    """Decorate money entries in report order, then the fleet months.

    ``finish`` adds the report's figures from the entry and scope
    total, before reasons close the entry.
    """
    scope = [int(fleet[value_key]) for fleet in fleet_months]
    grand = sum(scope)
    for entry in entries:
        decorate(entry["months"], scope)
        entry.update(trend(entry["months"]))
        finish(entry, grand)
        entry["reasons"] = reasons(entry)
    decorate(fleet_months, None)


def derived_finish_fn(
    *rows: tuple[str, str, str, str | None],
) -> Callable[[dict[str, Any], int], None]:
    """A money report's derived entry figures from its row table.

    Each row is ``(output, kind, numerator, denominator)`` with kind
    ``"%"`` for a percent or ``"/"`` for a per-count mean; numerator
    and denominator name entry figures, and a ``None`` denominator is
    the scope total ``finish`` receives. Rows apply in table order.
    """

    def finish(entry: dict[str, Any], grand: int) -> None:
        for output, kind, numerator, denominator in rows:
            part = int(entry[numerator])
            whole = grand if denominator is None else int(entry[denominator])
            entry[output] = percent(part, whole) if kind == "%" else per_count(part, whole)

    return finish


def finish_derived_money_report(
    scaffold: tuple[AssetTrendScope, Mapping[str, Any], list[dict[str, Any]], list[dict[str, Any]]],
    sum_keys: Iterable[str],
    value_key: str,
    reading: tuple[Callable[..., None], Callable[..., dict[str, Any]], Callable[..., list[str]]],
    derived: Iterable[tuple[str, str, str, str | None]],
    *,
    rank_keys: tuple[str, str],
    active_key: str,
    before: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
    window_keys: Iterable[str] | None = None,
    **head: Any,
) -> dict[str, Any]:
    """Derived entry figures, then the money report, in scaffold order."""
    scope, data, entries, fleet_months = scaffold
    decorate, trend, reasons = reading
    finish_money_entries(
        entries, fleet_months, value_key, decorate, trend, reasons, derived_finish_fn(*derived)
    )
    return finish_money_asset_report(
        scope,
        entries,
        fleet_months,
        sum_keys,
        rank_keys=rank_keys,
        active_key=active_key,
        directions=MONEY_DIRECTIONS,
        before=before,
        after=after,
        outside=data["outside"],
        window=data["window"],
        window_keys=window_keys,
        **head,
    )


def derived_money_report_fn(
    scaffold: Callable[..., Any],
    sum_keys: Iterable[str],
    value_key: str,
    reading: tuple[Callable[..., None], Callable[..., dict[str, Any]], Callable[..., list[str]]],
    derived: Iterable[tuple[str, str, str, str | None]],
    *,
    rank_keys: tuple[str, str],
    active_key: str,
    after: Callable[[Mapping[str, Any], list[dict[str, Any]]], Mapping[str, Any]] | None = None,
    window_keys: Iterable[str] | None = None,
    tax_check: Callable[[int], int] | None = None,
) -> Callable[..., dict[str, Any]]:
    """Bind one derived money report's scaffold and finish spec; the
    reader takes store, window and filters, plus the tax rate when the
    report models one. ``after`` totals are read before decoration, as
    each report built them inline."""

    def report(
        store: Store,
        starts_at: Instant,
        ends_at: Instant,
        depot_code: str | None,
        category_code: str | None,
        limit: int | None,
        tax_percent: int = 0,
    ) -> dict[str, Any]:
        extra_check = None if tax_check is None else lambda: tax_check(tax_percent)
        loaded = scaffold(store, starts_at, ends_at, depot_code, category_code, limit,
            extra_check=extra_check)  # fmt: skip
        scope, data, entries, _fleet_months = loaded
        head: dict[str, Any] = {}
        before = None
        if tax_check is not None:
            before = dict(tax_percent=scope.extra)
            head["tax_percent"] = scope.extra
        return finish_derived_money_report(
            loaded,
            sum_keys,
            value_key,
            reading,
            derived,
            rank_keys=rank_keys,
            active_key=active_key,
            before=before,
            after=None if after is None else after(data, entries),
            window_keys=window_keys,
            **head,
        )

    return report


def split_share(amount_cents: int, line_count: int) -> tuple[int, int]:
    """Per-line share and sign-carrying remainder, truncating to zero."""
    share = abs(amount_cents) // line_count
    share = -share if amount_cents < 0 else share
    return share, amount_cents - share * line_count


def add_revenue_share(month: dict[str, Any], share: int) -> None:
    """Gross/credits/net revenue and incidence for one charge share."""
    if share > 0:
        month["gross_revenue_cents"] += share
    elif share < 0:
        month["credits_cents"] += -share
    month["net_revenue_cents"] += share
    month["charge_count"] += 1


def reservation_lines(
    store: Store, reservations_sql: str, params: tuple[str, ...]
) -> dict[int, list[int]]:
    """Lines of the reservations a subquery names, depot then asset order.

    The order decides which line carries the split remainder, so every
    cohort reads its lines this one way; only the subquery naming the
    reservations in play differs per report. The subquery is a literal
    from the calling cohort, never user text; values stay bound.
    """
    lines: dict[int, list[int]] = {}
    for row in store.fetch_all(
        "SELECT rl.reservation_id, rl.asset_id FROM reservation_lines rl "  # noqa: S608
        "JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id "
        f"WHERE rl.reservation_id IN ({reservations_sql}) "
        "ORDER BY rl.reservation_id, d.code, a.code",
        params,
    ):
        lines.setdefault(int(row["reservation_id"]), []).append(int(row["asset_id"]))
    return lines


def charge_lines(store: Store, start_text: str, end_text: str) -> dict[int, list[int]]:
    """Reservation lines for window charges, depot then asset code order."""
    return reservation_lines(
        store,
        "SELECT rt.reservation_id FROM charges ch "
        "JOIN rentals rt ON rt.id = ch.rental_id "
        "WHERE ch.created_at >= ? AND ch.created_at < ?",
        (start_text, end_text),
    )


def window_charges(
    store: Store, start_text: str, end_text: str, *, with_customer: bool = False
) -> list[dict[str, Any]]:
    """Window charges in id order, each with its UTC month."""
    if with_customer:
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
    return store.fetch_all(
        """
        SELECT ch.rental_id, rt.reservation_id, ch.kind, ch.amount_cents,
               substr(ch.created_at, 1, 7) AS month
        FROM charges ch JOIN rentals rt ON rt.id = ch.rental_id
        WHERE ch.created_at >= ? AND ch.created_at < ? ORDER BY ch.id
        """,
        (start_text, end_text),
    )


def segments_by_month(
    segments: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Window segments keyed by their month label, in window order."""
    return {str(segment["month"]): segment for segment in segments}


def unattributed_months(
    blank: Mapping[str, dict[str, Any]],
    blank_month: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """One blank cell per window month for line-less events."""
    return {month: blank_month(segment) for month, segment in blank.items()}


def month_sets(blank: Mapping[str, Any]) -> dict[str, set[int]]:
    """One empty id set per window month, each its own set."""
    return {month: set() for month in blank}


class CohortState(NamedTuple):
    """Fresh loading state for one asset trend cohort."""

    blank: dict[str, dict[str, Any]]
    monthly: dict[tuple[int, str], dict[str, Any]]
    rentals_seen: dict[tuple[int, str], set[int]]
    customers_seen: dict[tuple[int, str], set[int]]
    asset_rentals: dict[int, set[int]]
    scope_rentals_by_month: dict[str, set[int]]
    unattributed: dict[str, dict[str, Any]]
    stray_rentals: dict[str, set[int]]
    stray_customers: dict[str, set[int]]
    outside: dict[str, Any]
    window: dict[str, Any]

    def cell(
        self,
        asset_id: int,
        month: str,
        blank_month: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> dict[str, Any]:
        """The asset's month cell, created blank on first sight."""
        return self.monthly.setdefault((asset_id, month), blank_month(self.blank[month]))

    def track_seen(
        self,
        asset_id: int,
        month: str,
        *,
        rental_id: int | None = None,
        customer_id: int | None = None,
        monthly_rental: bool = True,
        asset_rental: bool = True,
        scope_rental: bool = True,
    ) -> None:
        """Distinct rental/customer sightings for one in-scope share.

        A report whose rental figure is a reservation, or whose scope
        sighting is recorded elsewhere, turns that slot off; the sets
        a report does use fill exactly as its hand-written adds did.
        """
        if rental_id is not None:
            if monthly_rental:
                self.rentals_seen.setdefault((asset_id, month), set()).add(rental_id)
            if asset_rental:
                self.asset_rentals.setdefault(asset_id, set()).add(rental_id)
            if scope_rental:
                self.scope_rentals_by_month[month].add(rental_id)
        if customer_id is not None:
            self.customers_seen.setdefault((asset_id, month), set()).add(customer_id)


def cohort_state(
    segments: list[dict[str, Any]],
    blank_month: Callable[[dict[str, Any]], dict[str, Any]],
    sum_keys: Iterable[str],
) -> CohortState:
    """The cohort loading state, every container fresh; slots a report
    does not use simply stay empty."""
    blank = segments_by_month(segments)
    return CohortState(
        blank,
        {},
        {},
        {},
        {},
        month_sets(blank),
        unattributed_months(blank, blank_month),
        month_sets(blank),
        month_sets(blank),
        dict.fromkeys(sum_keys, 0),
        dict.fromkeys(sum_keys, 0),
    )


def stamp_seen_counts(
    monthly: dict[tuple[int, str], dict[str, Any]],
    unattributed: dict[str, dict[str, Any]],
    *,
    rentals_seen: Mapping[tuple[int, str], Any],
    stray_rentals: Mapping[str, Any],
    customers_seen: Mapping[tuple[int, str], Any] | None = None,
    stray_customers: Mapping[str, Any] | None = None,
) -> None:
    """Distinct rental/customer counts onto month and stray cells."""
    for key, seen in rentals_seen.items():
        monthly[key]["rental_count"] = len(seen)
    if customers_seen is not None:
        for key, seen in customers_seen.items():
            monthly[key]["customer_count"] = len(seen)
    for month, cell in unattributed.items():
        cell["rental_count"] = len(stray_rentals[month])
        if stray_customers is not None:
            cell["customer_count"] = len(stray_customers[month])


class SplitAggregate:
    """Split window events across rental lines into month cells.

    One attribution body for the charge-like cohorts: the whole event
    to the window bucket, line-less events to unattributed, shares
    outside the scope beside, and in-scope shares to per-asset month
    cells with distinct rental/customer tracking and kind totals.
    ``apply`` is the cohort's own share rule; ``extra`` sees each
    in-scope part after the shared bookkeeping. A ``scope_ids`` of
    ``None`` scopes every asset in.
    """

    def __init__(
        self,
        segments: list[dict[str, Any]],
        blank_month: Callable[[Mapping[str, Any]], dict[str, Any]],
        sum_keys: Iterable[str],
        *,
        scope_ids: set[int] | None = None,
        track_customers: bool = False,
        kind_keys: Iterable[str] = (),
        count_kinds: bool = False,
        cellular_buckets: bool = False,
    ) -> None:
        self.blank = {str(segment["month"]): segment for segment in segments}
        self._blank_month = blank_month
        self.sum_keys = tuple(sum_keys)
        self.scope_ids = scope_ids
        self.track_customers = track_customers
        self.kind_keys = tuple(kind_keys)
        self.count_kinds = count_kinds
        self.cellular_buckets = cellular_buckets
        self.monthly: dict[tuple[int, str], dict[str, Any]] = {}
        self.kinds: dict[int, dict[str, int]] = {}
        self.kind_counts: dict[int, dict[str, int]] = {}
        self.rentals_seen: dict[tuple[int, str], set[int]] = {}
        self.customers_seen: dict[tuple[int, str], set[int]] = {}
        self.asset_rentals: dict[int, set[int]] = {}
        self.scope_rentals_by_month: dict[str, set[int]] = {month: set() for month in self.blank}
        self.unattributed = {month: blank_month(segment) for month, segment in self.blank.items()}
        self.stray_rentals: dict[str, set[int]] = {month: set() for month in self.blank}
        self.stray_customers: dict[str, set[int]] = {month: set() for month in self.blank}
        self.outside = dict.fromkeys(self.sum_keys, 0)
        self.window = dict.fromkeys(self.sum_keys, 0)
        self.window_rentals: set[int] = set()
        # With cellular buckets, out-of-scope shares floor in their own
        # asset-month cells and line-less events in rental-month cells,
        # folded into the buckets only by ``fold_cells``.
        self.outside_cells: dict[tuple[int, str], dict[str, Any]] = {}
        self.stray_cells: dict[tuple[int, str], dict[str, Any]] = {}

    def cell(self, asset_id: int, month: str) -> dict[str, Any]:
        """The in-scope month cell for one asset, created blank once."""
        return self.monthly.setdefault((asset_id, month), self._blank_month(self.blank[month]))

    def attribute(
        self,
        *,
        month: str,
        amount: int,
        lines: Sequence[int],
        apply: Callable[[dict[str, Any], int], None],
        rental_id: int | None,
        customer_id: int | None = None,
        kind: str | None = None,
        extra: Callable[[int, int], None] | None = None,
        to_window: bool = True,
    ) -> None:
        """Attribute one event: window, unattributed, outside, cells."""
        if rental_id is not None:
            self.window_rentals.add(rental_id)
        if to_window:
            apply(self.window, amount)
        if not lines:
            if self.cellular_buckets and rental_id is not None:
                cell = self.stray_cells.setdefault(
                    (rental_id, month), self._blank_month(self.blank[month])
                )
                apply(cell, amount)
            else:
                apply(self.unattributed[month], amount)
            if rental_id is not None:
                self.stray_rentals[month].add(rental_id)
            if self.track_customers and customer_id is not None:
                self.stray_customers[month].add(customer_id)
            return
        share, remainder = split_share(amount, len(lines))
        for index, asset_id in enumerate(lines):
            part = share + (remainder if index == 0 else 0)
            if self.scope_ids is not None and asset_id not in self.scope_ids:
                if self.cellular_buckets:
                    cell = self.outside_cells.setdefault(
                        (asset_id, month), self._blank_month(self.blank[month])
                    )
                    apply(cell, part)
                else:
                    apply(self.outside, part)
                continue
            apply(self.cell(asset_id, month), part)
            if rental_id is not None:
                self.rentals_seen.setdefault((asset_id, month), set()).add(rental_id)
                self.asset_rentals.setdefault(asset_id, set()).add(rental_id)
                self.scope_rentals_by_month[month].add(rental_id)
            if self.track_customers and customer_id is not None:
                self.customers_seen.setdefault((asset_id, month), set()).add(customer_id)
            if kind is not None and self.kind_keys:
                self.kinds.setdefault(asset_id, dict.fromkeys(self.kind_keys, 0))[kind] += part
                if self.count_kinds:
                    counts = self.kind_counts.setdefault(asset_id, dict.fromkeys(self.kind_keys, 0))
                    counts[kind] += 1
            if extra is not None:
                extra(asset_id, part)

    def feed_charges(
        self,
        store: Store,
        start_text: str,
        end_text: str,
        apply: Callable[[dict[str, Any], str, int], None],
        *,
        to_window: bool = True,
        on_charge: Callable[[dict[str, Any]], None] | None = None,
    ) -> int:
        """Attribute every window charge through its rental's lines.

        ``apply`` is the cohort's share rule, seeing the charge kind;
        ``on_charge`` sees each charge row first, for side tallies.
        Customers ride along exactly when this aggregate tracks them.
        """
        lines_by_reservation = charge_lines(store, start_text, end_text)
        charges = window_charges(store, start_text, end_text, with_customer=self.track_customers)
        for charge in charges:
            if on_charge is not None:
                on_charge(charge)
            kind = str(charge["kind"])

            def apply_kind(cell: dict[str, Any], part: int, kind: str = kind) -> None:
                apply(cell, kind, part)

            self.attribute(
                month=str(charge["month"]),
                amount=int(charge["amount_cents"]),
                lines=lines_by_reservation.get(int(charge["reservation_id"]), []),
                apply=apply_kind,
                rental_id=int(charge["rental_id"]),
                customer_id=int(charge["customer_id"]) if self.track_customers else None,
                kind=kind,
                to_window=to_window,
            )
        return len(charges)

    def fold_cells(self) -> None:
        """Fold cellular stray/outside cells into their buckets."""
        for (_rental_id, month), cell in self.stray_cells.items():
            for key in self.sum_keys:
                self.unattributed[month][key] += int(cell[key])
        self.outside = {
            key: sum(int(cell[key]) for cell in self.outside_cells.values())
            for key in self.sum_keys
        }

    def finish(self) -> None:
        """Stamp distinct rental/customer counts onto the cells."""
        stamp_seen_counts(
            self.monthly,
            self.unattributed,
            rentals_seen=self.rentals_seen,
            stray_rentals=self.stray_rentals,
            customers_seen=self.customers_seen if self.track_customers else None,
            stray_customers=self.stray_customers if self.track_customers else None,
        )

    def result(self, *attrs: str, **extra: Any) -> dict[str, Any]:
        """The cohort result dict: named split parts, then reconciliation."""
        data: dict[str, Any] = {"monthly": self.monthly}
        data.update({name: getattr(self, name) for name in attrs})
        data.update(extra)
        data.update(
            asset_rentals=self.asset_rentals,
            scope_rentals_by_month=self.scope_rentals_by_month,
            unattributed=self.unattributed,
            outside=self.outside,
            window=self.window,
            window_rental_count=len(self.window_rentals),
        )
        return data


def charge_aggregates_fn(
    blank_month: Callable[[Mapping[str, Any]], dict[str, Any]],
    sum_keys: Iterable[str],
    kinds: Iterable[str],
    add_share: Callable[..., None],
    *result_keys: str,
    track_customers: bool = False,
    count_kinds: bool = False,
    ignore_kind: bool = False,
) -> Callable[..., dict[str, Any]]:
    """Bind one charge cohort's split aggregate into its ``aggregates``."""

    def aggregates(store: Store, cohort: CohortWindow, scope_ids: set[int]) -> dict[str, Any]:
        start_text, end_text, segments = cohort
        split = SplitAggregate(
            segments,
            blank_month,
            sum_keys,
            scope_ids=scope_ids,
            track_customers=track_customers,
            kind_keys=kinds,
            count_kinds=count_kinds,
        )
        apply = (lambda cell, _kind, part: add_share(cell, part)) if ignore_kind else add_share
        split.feed_charges(store, start_text, end_text, apply)
        split.finish()
        return split.result(*result_keys)

    return aggregates


def fleet_totals(
    fleet_months: Iterable[Mapping[str, Any]],
    sum_keys: Iterable[str],
    *,
    unattributed_keys: Iterable[str] | None = None,
) -> dict[str, int]:
    """Scope totals over fleet months, then unattributed totals."""
    months = list(fleet_months)
    keys = tuple(sum_keys)
    totals = {key: sum(int(month[key]) for month in months) for key in keys}
    if unattributed_keys is not None:
        totals.update(
            {
                f"unattributed_{key}": sum(int(month[f"unattributed_{key}"]) for month in months)
                for key in unattributed_keys
            }
        )
    return totals


def prefixed_totals(
    source: Mapping[str, Any], sum_keys: Iterable[str], prefix: str
) -> dict[str, Any]:
    """One bucket's figures under a prefix, in sum-key order."""
    return {f"{prefix}{key}": source[key] for key in sum_keys}


UTILIZATION_BANDS = ("high", "healthy", "moderate", "low", "idle", "unrated")
UTILIZATION_DIRECTIONS = ("improving", "stable", "declining", "insufficient_data")
UTILIZATION_SPLIT_KEYS = ("exposure", "booked", "maintenance", "transfer", "idle")

Interval = tuple[datetime, datetime]


def utilization_percent(part: int, whole: int) -> Fraction | None:
    return None if whole <= 0 else Fraction(part * 100, whole)


def shown_percent(value: Fraction | None) -> float | None:
    return rounded(value) if value is not None else None


def merged_intervals(intervals: list[Interval]) -> list[Interval]:
    result: list[Interval] = []
    for start, end in sorted(intervals):
        if result and start <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result


def clipped_intervals(intervals: list[Interval], start: datetime, end: datetime) -> list[Interval]:
    pieces = [(max(s, start), min(e, end)) for s, e in intervals]
    return merged_intervals([(s, e) for s, e in pieces if e > s])


def interval_seconds(intervals: list[Interval]) -> int:
    return sum(int((end - start).total_seconds()) for start, end in intervals)


def subtract_intervals(intervals: list[Interval], blockers: list[Interval]) -> list[Interval]:
    """The parts of ``intervals`` not covered by merged ``blockers``."""
    pieces: list[Interval] = []
    for start, end in intervals:
        cursor = start
        for block_start, block_end in blockers:
            if block_end > cursor and block_start < end:
                if block_start > cursor:
                    pieces.append((cursor, min(block_start, end)))
                cursor = max(cursor, block_end)
            if cursor >= end:
                break
        if cursor < end:
            pieces.append((cursor, end))
    return pieces


def calendar_months(start: datetime, end: datetime) -> list[tuple[str, datetime, datetime, bool]]:
    """Calendar months touched by the window, clipped, oldest first."""
    rows = []
    cursor = start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while cursor < end:
        following = cursor.replace(
            year=cursor.year + (cursor.month == 12), month=cursor.month % 12 + 1
        )
        segment_start, segment_end = max(start, cursor), min(end, following)
        complete = segment_start == cursor and segment_end == following
        rows.append((f"{cursor.year:04d}-{cursor.month:02d}", segment_start, segment_end, complete))
        cursor = following
    return rows


class CohortWindow(NamedTuple):
    """One cohort aggregate's window: formatted bounds, month segments.

    Every trend cohort reads the same triple; it is stated here once
    and each ``aggregates`` takes it as one value beside its scope.
    """

    start_text: str
    end_text: str
    segments: list[dict[str, Any]]


class CohortMoments(NamedTuple):
    """The cohort window as instants, for cohorts keyed by moment."""

    start: datetime
    end: datetime
    segments: list[dict[str, Any]]


def utilization_month_rows(
    months: list[tuple[str, datetime, datetime, bool]],
    fleet_buckets: list[dict[str, Any]],
    buckets_for: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """One scope's utilisation month rows, deltas against the prior exposed month."""
    rows: list[dict[str, Any]] = []
    previous: Fraction | None = None
    for index, (label, segment_start, segment_end, complete) in enumerate(months):
        bucket = buckets_for[index]
        percent = utilization_percent(bucket["booked_seconds"], bucket["exposure_seconds"])
        delta = percent - previous if percent is not None and previous is not None else None
        if percent is not None:
            previous = percent
        rows.append(
            {
                "month": label,
                "segment_start": format_instant(segment_start),
                "segment_end": format_instant(segment_end),
                "complete": complete,
                **bucket,
                "utilization_percent": shown_percent(percent),
                "delta_percentage_points": shown_percent(delta),
                "share_of_fleet_booked_percent": shown_percent(
                    utilization_percent(
                        bucket["booked_seconds"], fleet_buckets[index]["booked_seconds"]
                    )
                ),
            }
        )
    return rows


def utilization_entries(
    register: list[dict[str, Any]],
    months: list[tuple[str, datetime, datetime, bool]],
    fleet_buckets: list[dict[str, Any]],
    buckets: dict[str, list[dict[str, Any]]],
    asset_counts: dict[str, int],
    *,
    head: Callable[[Mapping[str, Any], str], dict[str, Any]],
    extra_checks: Callable[[Mapping[str, Any], str], tuple[tuple[str, bool], ...]],
) -> tuple[list[dict[str, Any]], dict[str, Fraction | None]]:
    """One entry per register row with its utilisation trend reading.

    ``head`` states the scope's own leading fields (code, name, counts)
    and ``extra_checks`` its own reason flags, in place; every figure
    after the head is read the same way for each scope. Returns the
    entries in register order and each code's exact overall percent.
    """
    entries: list[dict[str, Any]] = []
    exact: dict[str, Fraction | None] = {}
    for row in register:
        code = str(row["code"])
        rows = utilization_month_rows(months, fleet_buckets, buckets[code])
        totals = {
            f"{k}_seconds": sum(i[f"{k}_seconds"] for i in rows) for k in UTILIZATION_SPLIT_KEYS
        }
        overall = utilization_percent(totals["booked_seconds"], totals["exposure_seconds"])
        exact[code] = overall
        percents = [
            (index, percent)
            for index, item in enumerate(rows)
            if (percent := utilization_percent(item["booked_seconds"], item["exposure_seconds"]))
            is not None
        ]
        slope = series_slope(percents)
        direction = (
            "insufficient_data"
            if slope is None
            else "stable"
            if abs(slope) <= Fraction(1, 2)
            else "improving"
            if slope > 0
            else "declining"
        )
        half = len(months) // 2

        def _util(part: list[dict[str, Any]]) -> Fraction | None:
            return utilization_percent(
                sum(i["booked_seconds"] for i in part), sum(i["exposure_seconds"] for i in part)
            )

        first, second = (_util(rows[:half]), _util(rows[half:])) if half else (None, None)
        momentum = second - first if first is not None and second is not None else None
        idle_months = sum(1 for i in rows if i["exposure_seconds"] > 0 and not i["booked_seconds"])
        streak = longest = 0
        for item in rows:
            streak = (
                streak + 1 if item["exposure_seconds"] > 0 and not item["booked_seconds"] else 0
            )
            longest = max(longest, streak)
        checks = (
            ("declining", direction == "declining"),
            ("never_booked", totals["exposure_seconds"] > 0 and not totals["booked_seconds"]),
            ("mostly_idle", bool(idle_months) and idle_months * 2 >= len(percents)),
            ("maintenance_heavy", totals["maintenance_seconds"] > totals["booked_seconds"]),
            *extra_checks(row, code),
            ("no_rentable_assets", asset_counts[code] == 0),
        )
        peak = max(percents, key=lambda item: item[1]) if percents else None
        trough = min(percents, key=lambda item: item[1]) if percents else None
        entries.append(
            {
                **head(row, code),
                **totals,
                "utilization_percent": shown_percent(overall),
                "first_month_percent": shown_percent(percents[0][1]) if percents else None,
                "last_month_percent": shown_percent(percents[-1][1]) if percents else None,
                "change_percentage_points": (
                    shown_percent(percents[-1][1] - percents[0][1]) if len(percents) > 1 else None
                ),
                "slope_percentage_points_per_month": shown_percent(slope),
                "momentum_percentage_points": shown_percent(momentum),
                "direction": direction,
                "band": utilization_band(overall, totals["booked_seconds"]),
                "peak_month": months[peak[0]][0] if peak else None,
                "trough_month": months[trough[0]][0] if trough else None,
                "active_months": sum(1 for i in rows if i["booked_seconds"] > 0),
                "idle_months": idle_months,
                "longest_idle_streak_months": longest,
                "reasons": [name for name, flagged in checks if flagged],
                "months": rows,
            }
        )
    return entries, exact


def utilization_intervals(
    store: Store, start: datetime, end: datetime
) -> tuple[dict[int, list[Interval]], dict[int, list[Interval]], dict[int, list[Interval]]]:
    """Booked, maintenance and transfer intervals overlapping the window.

    One set-based read per kind, grouped by asset id in row order:
    confirmed/fulfilled reservation lines, done/in-progress
    maintenance orders and received/in-transit transfers.
    """
    bounds = (format_instant(end), format_instant(start))

    def intervals(query: str) -> dict[int, list[Interval]]:
        grouped: dict[int, list[Interval]] = {}
        for row in store.fetch_all(query, bounds):
            grouped.setdefault(int(row["asset_id"]), []).append(
                (parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"])))
            )
        return grouped

    booked = intervals(
        "SELECT rl.asset_id AS asset_id, r.starts_at AS starts_at, r.ends_at AS ends_at "
        "FROM reservation_lines rl JOIN reservations r ON r.id = rl.reservation_id "
        "WHERE r.status IN ('confirmed', 'fulfilled') AND r.starts_at < ? AND r.ends_at > ?"
    )
    maintenance = intervals(
        "SELECT asset_id, starts_at, ends_at FROM maintenance_orders "
        "WHERE status IN ('done', 'in_progress') AND starts_at < ? AND ends_at > ?"
    )
    transfers = intervals(
        "SELECT asset_id, starts_at, ends_at FROM transfers "
        "WHERE status IN ('received', 'in_transit') AND starts_at < ? AND ends_at > ?"
    )
    return booked, maintenance, transfers


def utilization_cohort_load(
    store: Store,
    start: datetime,
    end: datetime,
    months: list[tuple[str, datetime, datetime, bool]],
    *,
    register_query: str,
    group_field: str,
    filter_field: str,
    filter_value: str | None,
    rentable: tuple[str, ...],
    blank_month: Callable[[], dict[str, Any]],
    seen_field: str | None = None,
) -> tuple[
    list[dict[str, Any]],
    dict[str, list[dict[str, Any]]],
    list[dict[str, Any]],
    dict[str, int],
    dict[str, set[str]],
    int,
    int,
    int,
]:
    """Accumulate group-month and fleet-month utilisation buckets; read-only.

    The spec names the register read, the asset field each asset groups
    under, the asset field the optional filter narrows on, and optionally
    a second asset field whose seen values collect per group. Booked,
    maintenance and transfer intervals split each scoped asset's exact
    exposure in that priority order; assets registered at or after the
    window end, and non-rentable assets, are excluded and counted.
    """
    register = store.fetch_all(register_query)
    asset_rows = store.fetch_all(
        "SELECT a.id AS asset_id, a.status AS status, a.created_at AS created_at, "
        "d.code AS depot_code, c.code AS category_code FROM assets a "
        "JOIN depots d ON d.id = a.depot_id JOIN categories c ON c.id = a.category_id "
        "ORDER BY a.code"
    )

    booked_raw, maintenance, transfers = utilization_intervals(store, start, end)
    codes = [str(row["code"]) for row in register]
    buckets = {code: [blank_month() for _ in months] for code in codes}
    fleet_buckets = [blank_month() for _ in months]
    asset_counts = dict.fromkeys(codes, 0)
    seen: dict[str, set[str]] = {code: set() for code in codes}
    excluded_retired = excluded_future = scoped_assets = 0
    for asset in asset_rows:
        created = parse_instant(str(asset["created_at"]))
        if created >= end:
            excluded_future += 1
            continue
        if asset["status"] not in rentable:
            excluded_retired += 1
            continue
        if filter_value is not None and asset[filter_field] != filter_value:
            continue
        scoped_assets += 1
        asset_id, group = int(asset["asset_id"]), str(asset[group_field])
        asset_counts[group] += 1
        if seen_field is not None:
            seen[group].add(str(asset[seen_field]))
        exposure_start = max(start, created)
        booked = merged_intervals(booked_raw.get(asset_id, []))
        for index, (_, segment_start, segment_end, _) in enumerate(months):
            span_start = max(segment_start, exposure_start)
            exposure = max(0, int((segment_end - span_start).total_seconds()))
            if not exposure:
                continue
            booked_pieces = clipped_intervals(booked, span_start, segment_end)
            maintenance_pieces = subtract_intervals(
                clipped_intervals(maintenance.get(asset_id, []), span_start, segment_end),
                booked_pieces,
            )
            transfer_pieces = subtract_intervals(
                clipped_intervals(transfers.get(asset_id, []), span_start, segment_end),
                merged_intervals(booked_pieces + maintenance_pieces),
            )
            split = {
                "exposure": exposure,
                "booked": interval_seconds(booked_pieces),
                "maintenance": interval_seconds(maintenance_pieces),
                "transfer": interval_seconds(transfer_pieces),
            }
            split["idle"] = exposure - split["booked"] - split["maintenance"] - split["transfer"]
            lines = sum(
                1 for s, e in booked_raw.get(asset_id, []) if s < segment_end and e > span_start
            )
            for bucket in (buckets[group][index], fleet_buckets[index]):
                for key, value in split.items():
                    bucket[f"{key}_seconds"] += value
                bucket["asset_count"] += 1
                bucket["active_assets"] += 1 if split["booked"] else 0
                bucket["idle_assets"] += 0 if split["booked"] else 1
                bucket["reservation_lines"] += lines
    return (
        register,
        buckets,
        fleet_buckets,
        asset_counts,
        seen,
        excluded_retired,
        excluded_future,
        scoped_assets,
    )


def series_slope(series: list[tuple[int, Fraction]]) -> Fraction | None:
    """Least-squares slope against month index; None under two points."""
    if len(series) < 2:
        return None
    count = len(series)
    sum_x = sum(index for index, _ in series)
    sum_y = sum((value for _, value in series), Fraction(0))
    sum_xy = sum((index * value for index, value in series), Fraction(0))
    sum_xx = sum(index * index for index, _ in series)
    return (count * sum_xy - sum_x * sum_y) / (count * sum_xx - sum_x * sum_x)


def peak_trough(values: Sequence[int | Fraction], active: bool) -> tuple[int | None, int | None]:
    """Earliest peak and trough positions, or (None, None) when inactive."""
    if not active or not values:
        return None, None
    peak = max(range(len(values)), key=lambda pos: (values[pos], -pos))
    trough = min(range(len(values)), key=lambda pos: (values[pos], pos))
    return peak, trough


def utilization_band(percent_value: Fraction | None, booked: int) -> str:
    if percent_value is None or booked == 0:
        return "unrated" if percent_value is None else "idle"
    for floor, name in ((70, "high"), (50, "healthy"), (30, "moderate")):
        if percent_value >= floor:
            return name
    return "low"


def checked_int(value: int, *, field: str, minimum: int, maximum: int) -> int:
    """Bounded whole number, refused without rendering absurd values."""
    return bounded_whole(value, field=field, minimum=minimum, maximum=maximum)


def exact_percent(part: int, total: int) -> Fraction | None:
    """``part`` as an exact percentage of ``total``; ``None`` if not positive."""
    return None if total <= 0 else Fraction(part * 100, total)


def threshold_band(
    score: Fraction, floors: tuple[tuple[Fraction | int, str], ...], fallback: str
) -> str:
    """First band whose floor the score reaches, else the fallback."""
    for floor, name in floors:
        if score >= floor:
            return name
    return fallback


_BucketT = TypeVar("_BucketT")


def bucket_in(table: dict[Any, _BucketT], key: Any, factory: Callable[[], _BucketT]) -> _BucketT:
    """The bucket stored under ``key``, created on first use."""
    found = table.get(key)
    if found is None:
        found = table[key] = factory()
    return found


def none_last_key(
    value: Fraction | None, code: str, *, sign: int = 1, net: int | None = None
) -> tuple[Any, ...]:
    """Ranking key: scored entries first, unscored (None) last."""
    scored = Fraction(0) if value is None else sign * value
    flag = 1 if value is None else 0
    if net is None:
        return (flag, scored, code)
    return (flag, scored, -net, code)


def invoice_entry_fields(entry: dict[str, Any], grand_total: int, share_key: str) -> None:
    """Share, collection, balance and average beside an invoice entry."""
    total = int(entry["total_cents"])
    entry[share_key] = percent(total, grand_total)
    entry["collection_rate_percent"] = percent(int(entry["payments_applied_cents"]), total)
    entry["balance_share_percent"] = percent(int(entry["balance_due_cents"]), total)
    entry["average_invoice_total_cents"] = per_count(total, int(entry["invoice_count"]))


def tax_entry_fields(entry: dict[str, Any], grand_tax: int, share_key: str) -> None:
    """Share, effective rate and per-unit tax beside a tax entry."""
    tax = int(entry["tax_cents"])
    entry[share_key] = percent(tax, grand_tax)
    entry["effective_tax_rate_percent"] = percent(tax, int(entry["taxable_base_cents"]))
    entry["tax_share_of_charges_percent"] = percent(tax, int(entry["charges_total_cents"]))
    entry["average_tax_per_taxable_charge_cents"] = per_count(
        tax, int(entry["taxable_charge_count"])
    )
    entry["tax_per_rental_cents"] = per_count(tax, int(entry["rental_count"]))


def known_filter_codes(
    store: Store, specs: Sequence[tuple[str | None, str, str]]
) -> tuple[str | None, ...]:
    """Optional register filters: cleaned, each named code checked.

    ``specs`` is (raw code, field, label) in the caller's refusal
    order; the table is the label's plural, a fixed name.
    """
    cleaned = tuple(
        require_code(code, field=field) if code is not None else None
        for code, field, _label in specs
    )
    for code, (_raw, _field, label) in zip(cleaned, specs, strict=True):
        table = "categories" if label == "category" else f"{label}s"
        if (
            code is not None
            and store.fetch_one(
                f"SELECT id FROM {table} WHERE code = ?",  # noqa: S608
                (code,),
            )
            is None
        ):
            raise NotFoundError(f"no {label} with code {code!r}", code=f"{label}_not_found")
    return cleaned


def reservation_cohort(
    store: Store,
    condition: str,
    params: tuple[Any, ...],
    *,
    reservations_sql: str,
    lines_sql: str,
    money_sql: str,
    entry: Callable[[Any, dict[int, list[Any]], set[int], dict[int, Any]], dict[str, Any]],
) -> list[dict[str, Any]]:
    """Bookings with lines, confirmation audit and money, four queries.

    The caller's fixed SQL templates carry ``{condition}`` and
    ``{marks}``; every value travels as a bound parameter.
    """
    reservations = store.fetch_all(reservations_sql.format(condition=condition), params)
    if not reservations:
        return []
    ids = [int(row["id"]) for row in reservations]
    marks = ", ".join("?" for _ in ids)
    lines = store.fetch_all(lines_sql.format(marks=marks), tuple(ids))
    audits = store.fetch_all(
        "SELECT entity_id FROM audit_log WHERE entity = 'reservation' "  # noqa: S608
        f"AND action = 'reservation.confirmed' AND entity_id IN ({marks})",
        tuple(ids),
    )
    money = store.fetch_all(money_sql.format(marks=marks), tuple(ids))
    lines_by: dict[int, list[Any]] = {}
    for line in lines:
        lines_by.setdefault(int(line["reservation_id"]), []).append(line)
    confirmed = {int(row["entity_id"]) for row in audits}
    money_by = {int(row["reservation_id"]): row for row in money}
    return [entry(row, lines_by, confirmed, money_by) for row in reservations]


def single_entry(
    raw_code: str,
    *,
    field: str,
    report: Callable[[], dict[str, Any]],
    list_key: str,
    code_key: str,
    header: Sequence[str | tuple[str, tuple[str, ...]]] = (),
    wrap_key: str | None = None,
    missing: Callable[[str], Exception],
) -> dict[str, Any]:
    """One entry from its fleet report: code checked, rank kept.

    The report is built only after the code is cleaned, exactly as
    each single reader did by hand; an absent code raises the
    caller's own ``missing`` refusal for the cleaned code.
    """
    code = require_code(raw_code, field=field)
    return report_entry(
        report(),
        list_key,
        code_key,
        code,
        header,
        wrap_key=wrap_key,
        missing=missing(code),
    )
