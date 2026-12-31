"""The one trend page: ``/trend`` with a metric and a scope dropdown.

The trend reports behind ``report trend --metric M --scope S``
(and its ``--rows`` twin) are reachable here by choosing the metric,
the scope and the view: revenue, profit, utilization and damage by
asset, category, customer, depot or kit where that combination
exists, and ``utilization-weekly`` by category and by kit. The page
keeps no registry of its own: the dropdowns list
:data:`kitward.trend_registry.METRICS` and
:data:`kitward.trend_registry.SCOPES`, and the chosen pair runs
through :func:`kitward.trend_registry.run_trend`, so the page and the
command can never disagree about which combinations exist. A pair
with no report is refused by name, with the scopes that metric does
exist by; a removed metric is refused with the ordinary report for
its topic. Values are shown as the report returns them, so a
``*_cents`` field is integer cents, as named.

The page only reads. In strict operator mode it asks for the same
read permission the CLI asks for a report command (a viewer may read;
an unknown or deactivated actor may not), and outside strict mode it
behaves like the rest of the counter screen. Dates are shop-time days
from the shop setup, the to day included, as on the booking form;
without a shop setup the days are UTC and are labelled as such. The
weekly utilization report takes the to day as its ``--at`` day, with
the command's own default of 8 complete weeks, and the page says so.
"""

from __future__ import annotations

import html
from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from typing import Any, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kitward import operators_access, trend_registry
from kitward.errors import (
    ConflictError,
    EnvironmentError_,
    KitwardError,
    NotFoundError,
    StateError,
    ValidationError,
)
from kitward.store import Store
from kitward.trend_registry import TrendEntry

__all__ = ["render_trend_page"]

_STYLE = """
body { font-family: system-ui, sans-serif; margin: 2rem auto; max-width: 72rem;
  padding: 0 1rem; line-height: 1.45; }
label { display: inline-block; margin: .35rem 1rem .35rem 0; }
input, select { margin-left: .4rem; }
table { border-collapse: collapse; margin: .5rem 0; }
th, td { border: 1px solid #bbb; padding: .25rem .6rem; text-align: left; }
.error { background: #fbe7e7; padding: .6rem 1rem; }
.hint { color: #555; font-size: .9em; }
.scroll { overflow-x: auto; }
"""


def _title(entry: TrendEntry) -> str:
    """The heading for this report."""
    label = entry.metric.replace("-", " ").title()
    return f"{label} trend by {entry.scope}"


def _takes(entry: TrendEntry, option: str) -> bool:
    """Whether this report's registry spec takes the named option."""
    return option in entry.spec.split()


def _esc(value: object) -> str:
    """Escape any value for HTML text or a quoted attribute."""
    return html.escape("" if value is None else str(value), quote=True)


def _cell(value: Any) -> str:
    """One report value as shown: the report's own value, escaped."""
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return ", ".join(_cell(item) for item in value) if value else "-"
    if isinstance(value, dict):
        return "; ".join(f"{key}={_cell(item)}" for key, item in value.items())
    return str(value)


def _table(rows: list[dict[str, Any]]) -> str:
    """A list of report rows as one table, columns in first-seen order."""
    if not rows:
        return "<p>The report returned no rows for this window.</p>"
    columns: list[str] = []
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    head = "".join(f"<th>{_esc(column)}</th>" for column in columns)
    body = "".join(
        "<tr>" + "".join(f"<td>{_esc(_cell(row.get(column)))}</td>" for column in columns) + "</tr>"
        for row in rows
    )
    return f'<div class="scroll"><table><tr>{head}</tr>{body}</table></div>'


def _summary_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The report's scalar figures as field/value rows.

    Nested totals flatten with dotted field names; a list of entries
    (the ranked assets, the months) is named with its count here and
    shown in full in the rows view, never silently dropped.
    """
    rows: list[dict[str, Any]] = []

    def add(field: str, value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                add(f"{field}.{key}", item)
        elif isinstance(value, list) and value and isinstance(value[0], dict):
            rows.append({"field": field, "value": f"{len(value)} row(s)"})
        else:
            rows.append({"field": field, "value": value})

    for key, value in report.items():
        add(key, value)
    return rows


def _options(values: tuple[str, ...], selected: str, labels: Mapping[str, str]) -> str:
    return "".join(
        f'<option value="{_esc(value)}"{" selected" if value == selected else ""}>'
        f"{_esc(labels.get(value, value.replace('-', ' ').title()))}</option>"
        for value in values
    )


def _form(metric: str, scope: str, view: str, starts_on: str, ends_on: str) -> str:
    return (
        '<form method="get" action="/trend">'
        f'<label>Metric <select name="metric">'
        f"{_options(trend_registry.METRICS, metric, {})}</select></label>"
        f'<label>Scope <select name="scope">'
        f"{_options(trend_registry.SCOPES, scope, {})}</select></label>"
        f'<label>View <select name="view">'
        f"{_options(('report', 'rows'), view, {})}</select></label>"
        f'<label>From day <input type="date" name="starts_on" value="{_esc(starts_on)}" '
        "required></label>"
        f'<label>To day (included) <input type="date" name="ends_on" '
        f'value="{_esc(ends_on)}" required></label>'
        '<button type="submit">Show trend</button></form>'
    )


def _page(form: str, body: str = "", error: str = "") -> str:
    shown_error = f'<p class="error" role="alert">{_esc(error)}</p>' if error else ""
    return (
        "<!DOCTYPE html>"
        '<html lang="en"><head><meta charset="utf-8">'
        f"<title>Kitward trend reports</title><style>{_STYLE}</style></head><body>"
        "<h1>Trend reports</h1>"
        '<p><a href="/">Back to the rental day</a></p>'
        f"{shown_error}{form}{body}</body></html>"
    )


def _status(error: KitwardError) -> int:
    return {
        NotFoundError: 404,
        ConflictError: 409,
        StateError: 409,
        EnvironmentError_: 500,
    }.get(type(error), 400)


def _day(text: str, label: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValidationError(f"{label} is not a date: {text!r}", code="bad_date") from None


def _run(
    entry: TrendEntry,
    store: Store,
    starts_at: datetime,
    ends_at: datetime,
    *,
    view: str,
) -> tuple[dict[str, Any], list[dict[str, Any]] | None]:
    """Run the selected report through the registry, as its command does.

    The window is the from/to days; the ``--at`` report (weekly
    utilization) takes the to day, included, as its ``at``. Options
    the page does not offer (filters, limit, life years, weeks)
    keep the registry defaults, which are the command's defaults.
    """
    options: dict[str, Any] = {
        "starts_at": starts_at,
        "ends_at": ends_at,
        "at": ends_at,
    }
    report = cast(
        "dict[str, Any]",
        trend_registry.run_trend(store, entry.metric, entry.scope, rows=False, options=options),
    )
    if view != "rows":
        return report, None
    rows = cast(
        "list[dict[str, Any]]",
        trend_registry.run_trend(store, entry.metric, entry.scope, rows=True, options=options),
    )
    return report, rows


def render_trend_page(
    store: Store,
    *,
    actor: str,
    settings: Mapping[str, Any] | None,
    query: Mapping[str, str],
) -> tuple[int, str]:
    """Render ``/trend`` for one query; the form alone when unasked.

    A query naming a metric/scope pair with no report is refused by
    name, with the scopes that metric does exist by. Nothing here
    writes: the report functions are the read-only aggregations the
    CLI report command calls.
    """
    metric = query.get("metric", "revenue").strip().lower()
    scope = query.get("scope", "asset").strip().lower()
    view = query.get("view", "").strip().lower()
    if not view:
        # The rows twin as a plain choice: ?rows=0 means the report
        # view; the flat rows table is the default showing.
        view = "report" if query.get("rows", "").strip().lower() in ("0", "false", "no") else "rows"
    starts_on = query.get("starts_on", "").strip()
    ends_on = query.get("ends_on", "").strip()
    form = _form(metric, scope, view, starts_on, ends_on)
    try:
        if operators_access.strict_mode_enabled():
            # A read, so a viewer may look; strict mode still means
            # no anonymous access, exactly as for a report command.
            operators_access.require_operator(store, actor, write=False)
        if not query:
            hint = (
                '<p class="hint">Choose a metric and a scope, then the '
                "shop-time days to cover. The rows view is the flat "
                "table of <code>report trend --rows</code>; the "
                "report view is its summary figures.</p>"
            )
            return 200, _page(form, hint)
        if view not in ("report", "rows"):
            raise ValidationError(
                f"view {view!r} does not exist; choose report or rows", code="bad_view"
            )
        # The registry refuses a pair with no report by name; there
        # is no local list here to disagree with it.
        entry = trend_registry.entry_for(metric, scope)
        if not starts_on or not ends_on:
            raise ValidationError(
                "choose both the from day and the to day for the trend window",
                code="missing_window",
            )
        first, last = _day(starts_on, "from day"), _day(ends_on, "to day")
        if last < first:
            raise ValidationError(
                f"to day {ends_on} is before from day {starts_on}", code="bad_window"
            )
        tz_name = str(settings["timezone"]).strip() if settings else ""
        try:
            zone = ZoneInfo(tz_name) if tz_name else ZoneInfo("UTC")
        except (ZoneInfoNotFoundError, ValueError, KeyError):
            raise ValidationError(
                f"shop timezone {tz_name!r} is not readable, so the trend "
                "days cannot be placed; fix the shop setup first",
                code="bad_timezone",
            ) from None
        starts_at = datetime.combine(first, time.min, tzinfo=zone)
        ends_at = datetime.combine(last + timedelta(days=1), time.min, tzinfo=zone)
        report, rows = _run(entry, store, starts_at, ends_at, view=view)
    except KitwardError as error:
        return _status(error), _page(form, error=error.message)
    shown_zone = tz_name if tz_name else "UTC (shop timezone not set)"
    notes = [
        f"<p>Window: {_esc(starts_on)} to {_esc(ends_on)} shop time, "
        f"{_esc(shown_zone)}, to day included. Values are the report's "
        "own; <code>*_cents</code> fields are integer cents.</p>"
    ]
    if _takes(entry, "life_years"):
        notes.append("<p>Depreciation life 10 years, the report command's default.</p>")
    if entry.metric == "utilization-weekly":
        notes.append(
            "<p>Weekly utilization: the to day ends the 8 complete "
            "weeks shown, as in report trend --metric "
            "utilization-weekly; the from day does not narrow it.</p>"
        )
    body = (
        f"<h2>{_esc(_title(entry))}</h2>"
        + "".join(notes)
        + "<h3>Report</h3>"
        + _table(_summary_rows(report))
    )
    if rows is not None:
        body += "<h3>Rows</h3>" + _table(rows)
    return 200, _page(form, body)
