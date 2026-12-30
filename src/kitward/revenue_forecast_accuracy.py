"""Revenue forecast accuracy: rolling-origin backtest of the forecast.

Read-only. :mod:`kitward.revenue_forecast` predicts each coming
week as committed bookings plus open quotes weighted by the
historical conversion yield. This report asks how well that method
would have done: for each of the last ``origins`` Monday origins it
reconstructs the forecast exactly as it stood at that origin, over
``horizon_weeks`` target weeks, and scores it against what actually
happened. Every origin is judged only on information available at
that origin, so the score carries no hindsight.

Reconstruction at an origin uses the audit trail, not today's
statuses. A booking is committed when its ``reservation.confirmed``
audit row is at or before the origin and no ``reservation.cancelled``
or ``reservation.expired`` row is; its stored ``quoted_cents`` is
the snapshot the forecast would have used. A quote is open when it
was sent at or before the origin and, judged at the origin, had not
converted (conversion confirmation after the origin does not count),
had not been marked lost, and had not expired. The yield weights
open quotes exactly as in the live forecast: booked cents of quotes
converted by the origin over sent cents of every quote resolved by
the origin, among quotes sent in the ``history_weeks`` complete
weeks before it. With no resolved quoted cents the expected open
contribution is zero rather than an invented rate. Reservations
with no confirm audit row at all (direct writes, some imports) are
invisible to reconstruction and counted beside the totals, never
guessed at; unreadable quote markers are counted the same way.

Actual revenue for a target week is the net of ``rental``-kind
charges, credits included, on rentals whose reservation starts in
that week, counting only charges recorded at or before ``as_of``
so a past ``as_of`` reproduces that day's judgement. That is the
same attribution the forecast uses -- quoted rental revenue in the
start week -- so a booking cancelled after the origin scores its
full quoted value as error, a walk-in booked after the origin
scores as a miss, and extension charges recorded as rental kind
push actual above quoted. Late, damage, cleaning and delivery
charges are not forecast and never enter actual; deposits are
custody. A target week holding a rental still out is provisional:
its actual may still grow.

Errors are actual less forecast, so a positive bias means the
method under-forecasts. MAPE averages absolute percentage error
over entries with positive actual only; entries at or below zero
actual are counted beside it, never divided by. The persistence
baseline forecasts each target week at the previous week's actual,
and the skill score is one less the ratio of mean absolute errors,
so a positive skill beats simply repeating last week. Percentages
are exact fractions at two decimals, half away from zero; bands
read the exact MAPE: ``excellent`` at most 10, ``good`` at most
20, ``fair`` at most 35, ``poor`` beyond, ``unrated`` when no
entry has positive actual.

Limits: quoted cents are read as stored today, so a quote edited
in place after the origin would leak; the audit trail is the
record, and bookings confirmed before audit keeping began cannot
be reconstructed. Treat the score as evidence about the method,
not a promise about next week.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward import quote_followup
from kitward.errors import ValidationError
from kitward.revenue_forecast_accuracy_cohort import WEEK as _WEEK
from kitward.revenue_forecast_accuracy_cohort import load as _load
from kitward.revenue_forecast_accuracy_cohort import quote_status_at as _quote_status_at
from kitward.revenue_forecast_accuracy_cohort import yield_at as _yield_at
from kitward.revenue_forecast_accuracy_scoring import BANDS as _BANDS
from kitward.revenue_forecast_accuracy_scoring import metrics as _metrics
from kitward.revenue_forecast_accuracy_scoring import rounded as _rounded
from kitward.revenue_forecast_accuracy_scoring import weighted as _weighted
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import moment as _moment
from kitward.validation import checked_range as _checked

__all__ = [
    "Instant",
    "forecast_accuracy_report",
    "forecast_accuracy_rows",
]

Instant = datetime | str


def forecast_accuracy_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    origins: int = 8,
    horizon_weeks: int = 4,
    history_weeks: int = 8,
    limit: int | None = None,
) -> dict[str, Any]:
    """Rolling-origin backtest of the revenue forecast. Read-only.

    Origins are the ``origins`` Mondays ending with the latest one
    whose whole ``horizon_weeks`` horizon is complete before the
    Monday of the ``as_of`` week. ``history_weeks`` complete weeks
    before each origin supply its conversion yield. ``limit`` caps
    the detail entries returned (chronological); totals and lead
    metrics always cover every entry. See the module docstring for
    reconstruction, actuals and metric definitions.
    """
    origin_count = _checked(origins, field="origins", low=1, high=52)
    horizon = _checked(horizon_weeks, field="horizon_weeks", low=1, high=12)
    history = _checked(history_weeks, field="history_weeks", low=1, high=52)
    cap = _checked_limit(limit)
    anchor = utc_now().replace(microsecond=0) if as_of is None else _moment(as_of, field="as_of")
    current_monday = (anchor - timedelta(days=anchor.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    last_origin = current_monday - horizon * _WEEK
    first_origin = last_origin - (origin_count - 1) * _WEEK
    range_start = first_origin - _WEEK
    range_end = last_origin + horizon * _WEEK

    reservations, actual_by_week = _load(store, range_start, range_end, anchor)
    log = quote_followup.list_quotes(store, as_of=anchor)
    quotes: list[dict[str, Any]] = log["quotes"]

    entries: list[dict[str, Any]] = []
    for index in range(origin_count):
        origin = first_origin + index * _WEEK
        yield_fraction = _yield_at(quotes, origin, history)
        committed: dict[int, list[int]] = {lead: [0, 0] for lead in range(1, horizon + 1)}
        for reservation in reservations:
            confirmed = reservation["confirmed_at"]
            if confirmed is None or confirmed > origin:
                continue
            cancelled = reservation["cancelled_at"]
            expired = reservation["expired_at"]
            if (cancelled is not None and cancelled <= origin) or (
                expired is not None and expired <= origin
            ):
                continue
            lead = (reservation["week"] - origin).days // 7 + 1
            if 1 <= lead <= horizon:
                committed[lead][0] += 1
                committed[lead][1] += int(reservation["quoted_cents"])
        open_quotes: dict[int, list[int]] = {lead: [0, 0] for lead in range(1, horizon + 1)}
        for quote in quotes:
            sent = parse_instant(str(quote["sent_at"]), field="sent_at")
            if sent > origin or _quote_status_at(quote, origin) != "open":
                continue
            starts = parse_instant(str(quote["starts_at"]), field="starts_at")
            week = (starts - timedelta(days=starts.weekday())).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            lead = (week - origin).days // 7 + 1
            if 1 <= lead <= horizon:
                open_quotes[lead][0] += 1
                open_quotes[lead][1] += int(quote["total_cents"])
        for lead in range(1, horizon + 1):
            target = origin + (lead - 1) * _WEEK
            expected = _weighted(open_quotes[lead][1], yield_fraction)
            forecast = committed[lead][1] + expected
            actual_bucket = actual_by_week.get(
                target, {"actual_cents": 0, "rentals": 0, "provisional": 0}
            )
            actual = int(actual_bucket["actual_cents"])
            baseline = int(actual_by_week.get(target - _WEEK, {"actual_cents": 0})["actual_cents"])
            error = actual - forecast
            entries.append(
                {
                    "origin": format_instant(origin),
                    "target_week_start": format_instant(target),
                    "target_week_end": format_instant(target + _WEEK),
                    "lead_weeks": lead,
                    "committed_count": committed[lead][0],
                    "committed_cents": committed[lead][1],
                    "open_quote_count": open_quotes[lead][0],
                    "open_quoted_cents": open_quotes[lead][1],
                    "yield_percent": (
                        None if yield_fraction is None else _rounded(yield_fraction * 100)
                    ),
                    "expected_open_cents": expected,
                    "forecast_cents": forecast,
                    "actual_cents": actual,
                    "actual_rentals": int(actual_bucket["rentals"]),
                    "provisional_rentals": int(actual_bucket["provisional"]),
                    "error_cents": error,
                    "absolute_error_cents": abs(error),
                    "ape_percent": (
                        None if actual <= 0 else _rounded(Fraction(abs(error) * 100, actual))
                    ),
                    "within_10_percent": (None if actual <= 0 else abs(error) * 10 <= actual),
                    "within_25_percent": (None if actual <= 0 else abs(error) * 4 <= actual),
                    "baseline_cents": baseline,
                }
            )

    by_lead = [
        {"lead_weeks": lead, **_metrics([e for e in entries if e["lead_weeks"] == lead])}
        for lead in range(1, horizon + 1)
    ]
    totals = _metrics(entries)
    totals["provisional_entries"] = sum(1 for e in entries if e["provisional_rentals"] > 0)
    totals["band_counts"] = {
        band: sum(1 for lead in by_lead if lead["band"] == band) for band in _BANDS
    }
    return {
        "as_of": format_instant(anchor),
        "origins": origin_count,
        "horizon_weeks": horizon,
        "history_weeks": history,
        "first_origin": format_instant(first_origin),
        "last_origin": format_instant(last_origin),
        "evaluated_weeks": len({e["target_week_start"] for e in entries}),
        "unreadable_quote_records": int(log["unreadable_records"]),
        "reservations_without_confirm_audit": sum(
            1
            for reservation in reservations
            if reservation["confirmed_at"] is None
            and first_origin <= reservation["week"] < range_end
        ),
        "totals": totals,
        "by_lead": by_lead,
        "entries": entries if cap is None else entries[:cap],
        "entries_total": len(entries),
    }


def forecast_accuracy_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a report to one row per origin and lead week.

    A mapping that did not come from :func:`forecast_accuracy_report`
    is refused rather than guessed at.
    """
    entries = report.get("entries") if isinstance(report, Mapping) else None
    if not isinstance(entries, list):
        raise ValidationError("report must come from forecast_accuracy_report", code="bad_report")
    keys = (
        "origin",
        "target_week_start",
        "lead_weeks",
        "committed_cents",
        "open_quoted_cents",
        "yield_percent",
        "expected_open_cents",
        "forecast_cents",
        "actual_cents",
        "error_cents",
        "absolute_error_cents",
        "ape_percent",
        "baseline_cents",
    )
    rows: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, Mapping) or any(key not in entry for key in keys):
            raise ValidationError(
                "report must come from forecast_accuracy_report", code="bad_report"
            )
        rows.append({key: entry[key] for key in keys})
    return rows
