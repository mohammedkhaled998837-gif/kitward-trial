"""Monthly booked-utilization trend per asset.

Distinct from the weekly category trend: is this machine hired more or less as
the months pass, and where did the rest of its time go? The half-open window
splits at UTC calendar month boundaries, so a straddling hire contributes its
clipped part to each month and an endpoint touch counts in neither; partly
covered months are flagged ``complete: False`` and use the covered part only.
Exposure runs from the later of window start and registration, so a mid-window
purchase is not charged idle time before it existed; assets registered at or
after the end are excluded and counted. Retired/lost assets leave the fleet
figures (no status history is kept) and are counted; a single lookup still
answers, rank ``None``. Each asset-month splits exactly into booked,
maintenance, transfer and idle seconds. Booked is merged confirmed/fulfilled
lines; maintenance is done/in-progress orders, transfer received/in-transit
transfers, as in the downtime report; scheduled/planned records are counted
beside the figures. Overlaps attribute booked, then maintenance, then
transfer, so utilisation never exceeds 100%. Drafts/cancellations/expiries
contribute nothing; reservation_lines counts overlapping lines as recorded,
even where seconds merge. Change is in exact percentage points: month delta,
last-minus-first change, least-squares slope per month, and second-half minus
first-half momentum. Direction reads the exact slope (beyond half a point a
month improving/declining, inside it stable, under two exposed months
``insufficient_data``). Percentages round half-up to two decimals for reporting
only; depot/category are current values. Read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from fractions import Fraction
from typing import Any

from kitward.asset_utilization_trend2_cohort import load as _load
from kitward.asset_utilization_trend2_entry import asset_entry as _asset_entry
from kitward.asset_utilization_trend2_reading import UTC, Instant
from kitward.asset_utilization_trend2_reading import moment as _moment
from kitward.asset_utilization_trend2_reading import sums as _sums
from kitward.asset_utilization_trend2_reading import utilization as _utilization
from kitward.errors import NotFoundError, ValidationError
from kitward.scoped_trend_support import require_registered_code as _require
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import MAX_WINDOW_DAYS
from kitward.trend_support import UTILIZATION_BANDS as _BANDS
from kitward.trend_support import UTILIZATION_DIRECTIONS as _DIRECTIONS
from kitward.trend_support import calendar_months as _months
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import shown_percent as _shown
from kitward.trend_support import utilization_percent as _percent
from kitward.validation import require_code

__all__ = ["UTC", "Instant"]


def _build(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    start = _moment(starts_at, field="starts_at")
    end = _moment(ends_at, field="ends_at")
    if end <= start or end - start > timedelta(days=MAX_WINDOW_DAYS):
        raise ValidationError("window must be positive and within ten years", code="bad_window")
    cap = _checked_limit(limit)
    depot_filter = _require(store, "depots", depot_code, field="depot_code") if depot_code else None
    category_filter = (
        _require(store, "categories", category_code, field="category_code")
        if category_code
        else None
    )
    months = _months(start, end)
    cohort = _load(store, start, end)
    asset_rows = cohort.asset_rows
    booked_raw = cohort.booked_raw
    maintenance = cohort.maintenance
    transfers = cohort.transfers
    scheduled = cohort.scheduled
    planned = cohort.planned

    entries: list[dict[str, Any]] = []
    exact: dict[str, Fraction | None] = {}
    excluded_retired = excluded_future = 0
    for asset in asset_rows:
        asset_id = int(asset["asset_id"])
        built = _asset_entry(
            asset,
            months,
            start,
            end,
            booked_raw.get(asset_id, []),
            maintenance.get(asset_id, []),
            transfers.get(asset_id, []),
            scheduled.get(asset_id, 0),
            planned.get(asset_id, 0),
        )
        if built is None:
            excluded_future += 1
            continue
        entry, overall = built
        if not entry["rentable"]:
            excluded_retired += 1
        exact[str(asset["code"])] = overall
        entries.append(entry)

    scope = [
        e
        for e in entries
        if e["rentable"]
        and (depot_filter is None or e["depot_code"] == depot_filter)
        and (category_filter is None or e["category_code"] == category_filter)
    ]
    scope.sort(
        key=lambda entry: (
            exact[entry["asset_code"]] is None,
            -(exact[entry["asset_code"]] or Fraction(0)),
            -entry["booked_seconds"],
            entry["asset_code"],
        )
    )
    for rank, entry in enumerate(scope, start=1):
        entry["rank"] = rank
    for entry in entries:
        entry.setdefault("rank", None)

    fleet_months: list[dict[str, Any]] = []
    previous_fleet: Fraction | None = None
    for index, (label, segment_start, segment_end, complete) in enumerate(months):
        rows = [entry["months"][index] for entry in scope]
        sums = _sums(rows)
        percent = _percent(sums["booked_seconds"], sums["exposure_seconds"])
        delta = (
            percent - previous_fleet if percent is not None and previous_fleet is not None else None
        )
        if percent is not None:
            previous_fleet = percent
        fleet: dict[str, Any] = {"month": label}
        fleet.update(segment_start=format_instant(segment_start))
        fleet.update(segment_end=format_instant(segment_end), complete=complete)
        fleet.update(asset_count=sum(1 for row in rows if row["exposure_seconds"] > 0))
        fleet.update(sums)
        fleet.update(utilization_percent=_shown(percent))
        fleet.update(delta_percentage_points=_shown(delta))
        fleet.update(active_assets=sum(1 for row in rows if row["booked_seconds"] > 0))
        idle_assets = sum(
            1 for row in rows if row["exposure_seconds"] > 0 and row["booked_seconds"] == 0
        )
        fleet.update(idle_assets=idle_assets)
        fleet.update(reservation_lines=sum(row["reservation_lines"] for row in rows))
        fleet_months.append(fleet)

    def rollup(key: str, table: str, only: str | None) -> list[dict[str, Any]]:
        codes = (
            [only]
            if only
            else [
                str(row["code"])
                for row in store.fetch_all(f"SELECT code FROM {table} ORDER BY code")  # noqa: S608
            ]
        )
        rows = []
        for code in codes:
            members = [entry for entry in scope if entry[key] == code]
            sums = _sums(members)
            monthly = [
                _utilization(_sums([e["months"][i] for e in members])) for i in range(len(months))
            ]
            row: dict[str, Any] = {key: code, "asset_count": len(members)}
            row.update(sums)
            row.update(utilization_percent=_utilization(sums))
            row.update(monthly_utilization_percent=monthly)
            rows.append(row)
        return rows

    totals = _sums(scope)
    band_counts = {name: sum(1 for e in scope if e["band"] == name) for name in _BANDS}
    direction_counts = {n: sum(1 for e in scope if e["direction"] == n) for n in _DIRECTIONS}
    summary: dict[str, Any] = {"asset_count": len(scope)}
    summary.update(excluded_retired_or_lost=excluded_retired)
    summary.update(excluded_not_in_service=excluded_future, month_count=len(months))
    summary.update(totals)
    summary.update(utilization_percent=_utilization(totals))
    summary.update(band_counts=band_counts, direction_counts=direction_counts)
    summary.update(best_asset=scope[0]["asset_code"] if scope else None)
    summary.update(worst_asset=scope[-1]["asset_code"] if scope else None)
    report: dict[str, Any] = {"starts_at": format_instant(start), "ends_at": format_instant(end)}
    report.update(depot_code=depot_filter, category_code=category_filter)
    report.update(assets=scope[:cap] if cap is not None else scope)
    report.update(fleet_months=fleet_months)
    report.update(by_depot=rollup("depot_code", "depots", depot_filter))
    report.update(by_category=rollup("category_code", "categories", category_filter))
    report.update(totals=summary)
    return report, entries


def monthly_utilization_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked monthly utilisation per asset; read-only, ``limit`` caps the list only."""
    report, _ = _build(
        store, starts_at, ends_at, depot_code=depot_code, category_code=category_code, limit=limit
    )
    return report


def asset_monthly_utilization(
    store: Store, asset_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One asset's trend at fleet rank; retired/lost rank ``None``, future ``bad_time``."""
    code = require_code(asset_code, field="asset_code")
    report, entries = _build(store, starts_at, ends_at)
    for entry in entries:
        if entry["asset_code"] == code:
            return {**entry, "starts_at": report["starts_at"], "ends_at": report["ends_at"]}
    row = store.fetch_one("SELECT created_at FROM assets WHERE code = ?", (code,))
    if row is None:
        raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    raise ValidationError("asset was not in service in the window", code="bad_time")


def monthly_utilization_trend_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten to one row per asset-month for CSV/table rendering."""
    assets = report.get("assets") if isinstance(report, Mapping) else None
    if not isinstance(assets, list):
        raise ValidationError("report must come from the monthly trend", code="bad_report")
    rows: list[dict[str, Any]] = []
    for entry in assets:
        if not isinstance(entry, Mapping) or "asset_code" not in entry:
            raise ValidationError("report must come from the monthly trend", code="bad_report")
        months = entry.get("months")
        if not isinstance(months, list):
            raise ValidationError("report must come from the monthly trend", code="bad_report")
        for month in months:
            if not isinstance(month, Mapping) or "month" not in month:
                raise ValidationError("report must come from the monthly trend", code="bad_report")
            row: dict[str, Any] = {"asset_code": entry["asset_code"]}
            row.update(depot_code=entry.get("depot_code"))
            row.update(category_code=entry.get("category_code"))
            row.update(month)
            rows.append(row)
    return rows
