"""Revenue forecast: committed bookings plus weighted open quotes.

The forecast answers a planning question: how much rental revenue do
the coming weeks already hold, and how much more is the open quote
pipeline likely to add? It is read-only, and every figure can be
checked by hand from the weekly table it returns.

Weeks are calendar weeks in UTC, Monday 00:00 to the next Monday
00:00, half-open, exactly as in :mod:`kitward.forecast`. ``as_of`` is
floored to the Monday of its own week: that Monday starts the horizon
(so the first bucket is the week already under way) and ends the
history window, which is the ``history_weeks`` complete weeks before
it. Statuses are the stored snapshot; ``as_of`` aligns the weeks and
judges quote expiry, as in :mod:`kitward.quote_followup`.

Committed revenue is the ``quoted_cents`` of ``confirmed`` and
``fulfilled`` reservations, attributed whole to the week the hire
starts -- the week its rental charge is posted at checkout. A long
hire therefore lands in its start week, not spread over its window,
and the buckets sum to the pipeline total to the cent. Drafts hold
nothing and never count; cancelled and expired bookings released
their assets and never count. Committed hires that started before
the horizon and are still running are reported separately as
in-progress, and committed hires starting after the horizon as
outside it; neither is folded into a bucket it did not start in.
Deposits are custody money and are never revenue here.

Open quotes are the unconverted, unlost, unexpired entries in the
quote log whose window starts inside the horizon, bucketed by that
start week at their sent total. They are weighted by the historical
yield of resolved quotes sent during the history window: the booked
cents of converted quotes over the sent cents of every resolved
(converted, lost or expired) quote. The yield folds the conversion
rate and the renegotiation drift into one exact fraction, so an open
quote contributes ``sent * yield``, rounded half-up per bucket. It
is not capped at 100 percent: a history of booking above the sent
figure genuinely yields more than was quoted. Still-open historical
quotes are excluded from the yield -- they have not resolved yet --
and reported beside it. With no resolved quoted cents in history
there is no basis for a weight, so open quotes contribute zero
expected revenue rather than an invented rate; their sent total is
still shown, and ``conversion.basis`` says ``"none"``.

Limits: only recorded quotes are known, so unrecorded quotes and
draft reservations are invisible pipeline; late, damage, cleaning
and delivery charges are not forecast, only the quoted rental
total; a confirmed booking that later cancels still counts until
it does. Treat the result as a planning signal, not a promise.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from typing import Any

from kitward import quote_followup
from kitward.errors import ValidationError
from kitward.revenue_forecast_accuracy_scoring import weighted as _weighted
from kitward.store import Store, utc_now
from kitward.timeparse import aware_instant, format_instant, parse_instant
from kitward.trend_support import percent as _percent
from kitward.validation import require_int

Instant = datetime | str

UTC = timezone.utc
_WEEK = timedelta(days=7)


def _instant(value: Instant, *, field: str) -> datetime:
    return aware_instant(value, field=field, fractional="truncate")


def _conversion_history(
    quotes: list[dict[str, Any]], history_start: datetime, horizon_start: datetime
) -> tuple[dict[str, Any], Fraction | None]:
    """Resolved-quote yield from quotes sent inside the history window."""
    sent = [
        quote
        for quote in quotes
        if history_start <= parse_instant(str(quote["sent_at"]), field="sent_at") < horizon_start
    ]
    counts = {status: 0 for status in quote_followup.STATUSES}
    resolved_quoted = 0
    converted_quoted = 0
    booked = 0
    for quote in sent:
        status = str(quote["status"])
        counts[status] += 1
        if status != "open":
            resolved_quoted += int(quote["total_cents"])
        if status == "converted":
            converted_quoted += int(quote["total_cents"])
            booked += int(quote["conversion"]["booked_cents"])
    resolved = counts["converted"] + counts["lost"] + counts["expired"]
    yield_fraction = Fraction(booked, resolved_quoted) if resolved_quoted > 0 else None
    history = {
        "history_start": format_instant(history_start),
        "history_end": format_instant(horizon_start),
        "sent_count": len(sent),
        "sent_cents": sum(int(quote["total_cents"]) for quote in sent),
        "converted_count": counts["converted"],
        "lost_count": counts["lost"],
        "expired_count": counts["expired"],
        "open_count": counts["open"],
        "resolved_count": resolved,
        "resolved_quoted_cents": resolved_quoted,
        "converted_quoted_cents": converted_quoted,
        "booked_cents": booked,
        "difference_cents": booked - converted_quoted,
        "conversion_rate_percent": _percent(counts["converted"], resolved),
        "yield_percent": _percent(booked, resolved_quoted),
        "basis": "resolved_quotes" if yield_fraction is not None else "none",
    }
    return history, yield_fraction


def revenue_forecast(
    store: Store,
    *,
    as_of: Instant | None = None,
    horizon_weeks: int = 4,
    history_weeks: int = 8,
) -> dict[str, Any]:
    """Weekly committed and expected revenue over the horizon.

    ``horizon_weeks`` buckets (1 to 26) start at the Monday of the
    ``as_of`` week; ``history_weeks`` complete weeks before it (1 to
    52) supply the conversion yield that weights open quotes. See
    the module docstring for attribution and the yield definition.
    Read-only.
    """
    horizon = require_int(horizon_weeks, field="horizon_weeks", minimum=1, maximum=26)
    history_weeks = require_int(history_weeks, field="history_weeks", minimum=1, maximum=52)
    anchor = _instant(as_of, field="as_of") if as_of is not None else utc_now()
    horizon_start = (anchor - timedelta(days=anchor.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    horizon_end = horizon_start + horizon * _WEEK
    history_start = horizon_start - history_weeks * _WEEK
    week_starts = [horizon_start + index * _WEEK for index in range(horizon)]

    # One set-based pass over committed bookings from the horizon on;
    # bucketing by start week happens here, where the boundaries are
    # already known exactly. Starts past the horizon stay visible as
    # outside pipeline instead of being silently dropped.
    committed = [[0, 0] for _ in range(horizon)]  # per week [count, cents]
    outside_committed = [0, 0]
    for row in store.fetch_all(
        "SELECT starts_at, quoted_cents FROM reservations "
        "WHERE status IN ('confirmed', 'fulfilled') AND starts_at >= ? "
        "ORDER BY starts_at, id",
        (format_instant(horizon_start),),
    ):
        starts = parse_instant(str(row["starts_at"]), field="starts_at")
        cents = int(row["quoted_cents"])
        if starts >= horizon_end:
            outside_committed[0] += 1
            outside_committed[1] += cents
        else:
            index = (starts - horizon_start).days // 7
            committed[index][0] += 1
            committed[index][1] += cents
    in_progress = store.fetch_one(
        "SELECT COUNT(*) AS booking_count, COALESCE(SUM(quoted_cents), 0) AS quoted_cents "
        "FROM reservations WHERE status IN ('confirmed', 'fulfilled') "
        "AND starts_at < ? AND ends_at > ?",
        (format_instant(horizon_start), format_instant(horizon_start)),
    )

    log = quote_followup.list_quotes(store, as_of=anchor)
    quotes: list[dict[str, Any]] = log["quotes"]
    conversion, yield_fraction = _conversion_history(quotes, history_start, horizon_start)
    conversion["unreadable_records"] = int(log["unreadable_records"])

    open_quotes = [[0, 0] for _ in range(horizon)]  # per week [count, cents]
    outside_open = [0, 0]
    for quote in quotes:
        if quote["status"] != "open":
            continue
        starts = parse_instant(str(quote["starts_at"]), field="starts_at")
        cents = int(quote["total_cents"])
        if starts >= horizon_end:
            outside_open[0] += 1
            outside_open[1] += cents
        elif starts >= horizon_start:
            index = (starts - horizon_start).days // 7
            open_quotes[index][0] += 1
            open_quotes[index][1] += cents
        # An open quote cannot start before the horizon: expiry is the
        # earlier of validity end and window start, both judged at the
        # anchor, which is never before the horizon Monday.

    weeks: list[dict[str, Any]] = []
    cumulative = 0
    for index in range(horizon):
        expected = _weighted(open_quotes[index][1], yield_fraction)
        forecast_cents = committed[index][1] + expected
        cumulative += forecast_cents
        weeks.append(
            {
                "week_start": format_instant(week_starts[index]),
                "week_end": format_instant(week_starts[index] + _WEEK),
                "committed_count": committed[index][0],
                "committed_cents": committed[index][1],
                "open_quote_count": open_quotes[index][0],
                "open_quoted_cents": open_quotes[index][1],
                "expected_open_cents": expected,
                "forecast_cents": forecast_cents,
                "cumulative_forecast_cents": cumulative,
            }
        )

    totals = {
        "committed_count": sum(week["committed_count"] for week in weeks),
        "committed_cents": sum(week["committed_cents"] for week in weeks),
        "open_quote_count": sum(week["open_quote_count"] for week in weeks),
        "open_quoted_cents": sum(week["open_quoted_cents"] for week in weeks),
        "expected_open_cents": sum(week["expected_open_cents"] for week in weeks),
        "forecast_cents": cumulative,
        # Half-up to whole cents; it need not multiply back exactly.
        "average_weekly_forecast_cents": _weighted(cumulative, Fraction(1, horizon)),
    }
    return {
        "as_of": format_instant(anchor),
        "horizon_start": format_instant(horizon_start),
        "horizon_end": format_instant(horizon_end),
        "horizon_weeks": horizon,
        "history_weeks": history_weeks,
        "conversion": conversion,
        "weeks": weeks,
        "totals": totals,
        "in_progress": {
            "committed_count": int(in_progress["booking_count"]) if in_progress else 0,
            "committed_cents": int(in_progress["quoted_cents"]) if in_progress else 0,
        },
        "outside_horizon": {
            "committed_count": outside_committed[0],
            "committed_cents": outside_committed[1],
            "open_quote_count": outside_open[0],
            "open_quoted_cents": outside_open[1],
        },
    }


def revenue_forecast_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a forecast to one row per week for CSV or table output.

    A mapping that did not come from :func:`revenue_forecast` is
    refused rather than guessed at.
    """
    weeks = report.get("weeks") if isinstance(report, Mapping) else None
    if not isinstance(weeks, list):
        raise ValidationError("report must come from revenue_forecast", code="bad_report")
    keys = (
        "week_start",
        "week_end",
        "committed_count",
        "committed_cents",
        "open_quote_count",
        "open_quoted_cents",
        "expected_open_cents",
        "forecast_cents",
        "cumulative_forecast_cents",
    )
    rows: list[dict[str, Any]] = []
    for week in weeks:
        if not isinstance(week, Mapping) or any(key not in week for key in keys):
            raise ValidationError("report must come from revenue_forecast", code="bad_report")
        rows.append({key: week[key] for key in keys})
    return rows
