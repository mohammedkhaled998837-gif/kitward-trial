"""Meter-hours loading for the fuel report.

Split from kitward.fuel_tracking at the loading seam: reading meter
movement and fuel additions per asset over the window, with the
clock-anomaly check, while the report module keeps the purchase
register and the report assembly.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


def asset_hours(
    store: Store, start: datetime, end: datetime, asset_id: int | None
) -> dict[int, dict[str, Any]]:
    """Meter movement and fuel additions per asset over the window.

    Hours run from the opening meter -- the last reading before the
    window, or the starting point of the first reading inside it --
    to the last reading inside, exactly as the usage report counts
    them, so the two reports cannot disagree about hours.
    """
    readings = store.fetch_all(
        "SELECT meter_readings.*, assets.code AS asset_code, "
        "assets.status AS asset_status, depots.code AS depot_code "
        "FROM meter_readings JOIN assets ON assets.id = meter_readings.asset_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "WHERE meter_readings.recorded_at >= ? AND meter_readings.recorded_at < ? "
        "AND (? IS NULL OR meter_readings.asset_id = ?) "
        "ORDER BY meter_readings.asset_id, meter_readings.recorded_at, meter_readings.id",
        (format_instant(start), format_instant(end), asset_id, asset_id),
    )
    baselines = store.fetch_all(
        "SELECT asset_id, meter_hours, recorded_at FROM meter_readings "
        "WHERE recorded_at < ? AND (? IS NULL OR asset_id = ?) "
        "ORDER BY asset_id, recorded_at, id",
        (format_instant(start), asset_id, asset_id),
    )
    baseline_by_asset: dict[int, dict[str, Any]] = {}
    for baseline in baselines:
        baseline_by_asset[int(baseline["asset_id"])] = baseline
    by_asset: dict[int, dict[str, Any]] = {}
    for reading in readings:
        key = int(reading["asset_id"])
        entry = by_asset.setdefault(
            key,
            {
                "asset_code": reading["asset_code"],
                "asset_status": reading["asset_status"],
                "depot_code": reading["depot_code"],
                "readings": [],
            },
        )
        entry["readings"].append(reading)
    for key, entry in by_asset.items():
        rows: list[dict[str, Any]] = entry["readings"]
        opening_row = baseline_by_asset.get(key)
        opening = (
            int(opening_row["meter_hours"])
            if opening_row is not None
            else int(rows[0]["previous_meter_hours"])
        )
        entry["opening_meter_hours"] = opening
        entry["closing_meter_hours"] = int(rows[-1]["meter_hours"])
        entry["hours_used"] = int(rows[-1]["meter_hours"]) - opening
        entry["fuel_added_millilitres"] = sum(
            int(row["fuel_millilitres"]) for row in rows if row["fuel_millilitres"] is not None
        )
        entry["fuel_readings"] = sum(1 for row in rows if row["fuel_millilitres"] is not None)
        entry["readings_without_fuel_figure"] = sum(
            1 for row in rows if row["fuel_millilitres"] is None
        )
        entry["clock_anomalies"] = clock_anomalies(rows, opening_row)
        del entry["readings"]
    return by_asset


def clock_anomalies(
    readings: list[dict[str, Any]], baseline: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """Readings that gained more meter hours than the clock allowed."""
    flagged: list[dict[str, Any]] = []
    previous: dict[str, Any] | None = baseline
    for reading in readings:
        if previous is not None:
            elapsed = int(
                (
                    parse_instant(str(reading["recorded_at"]))
                    - parse_instant(str(previous["recorded_at"]))
                ).total_seconds()
            )
            if int(reading["delta_hours"]) * 3600 > elapsed:
                flagged.append(
                    {
                        "reading_id": int(reading["id"]),
                        "recorded_at": reading["recorded_at"],
                        "delta_hours": int(reading["delta_hours"]),
                        "elapsed_seconds": elapsed,
                    }
                )
        previous = reading
    return flagged
