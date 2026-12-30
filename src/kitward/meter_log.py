"""Asset meter-reading history, fuel log and usage reporting.

``assets.meter_hours`` is the fleet's current reading; this module keeps
the history behind it. Every recorded reading stores the meter it replaced
(``previous_meter_hours``) and the difference (``delta_hours``), so usage
between two observations is exact integer hours rather than something a
report has to reconstruct. Fuel added at the same visit is logged in whole
millilitres alongside the reading; ``None`` means no fuel figure was
recorded, which is different from recording that none was added.

Readings never go backwards, in value or in time: a reading below the
asset's current meter (or below the latest logged reading, should the two
ever disagree) is refused, and so is one timestamped before the latest
logged reading, because either would make the history contradict itself.
An unchanged reading is welcome -- it is how a fuel-only visit is logged.

Other paths can still advance ``assets.meter_hours`` without a history row
(a rental return, a completed service, the registry meter update). The
next logged reading takes that advanced figure as its starting point, so
its delta covers only the hours since, and no usage is double-counted.

Usage reporting credits a reading's whole delta to the window containing
the reading, opening from the last reading before the window when there is
one. Per-rental attribution is therefore an approximation, documented on
:func:`usage_report`: readings are rarely taken at checkout and return, so
the window's hours are shared between overlapping rentals in proportion
to how long each held the asset inside the window.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.blocks import asset_by_code, require_serviceable
from kitward.errors import ValidationError
from kitward.meter_log_checks import MAX_FUEL_MILLILITRES, MAX_METER_HOURS, READING_SOURCES
from kitward.meter_log_checks import READING_SELECT as _READING_SELECT
from kitward.meter_log_checks import checked_bound as _checked_bound
from kitward.meter_log_checks import checked_instant as _checked_instant
from kitward.meter_log_checks import latest_reading as _latest_reading
from kitward.meter_log_checks import reading_row as _reading_row
from kitward.meter_log_usage import anomalies as _anomalies
from kitward.meter_log_usage import attribute_to_rentals as _attribute_to_rentals
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, parse_instant, require_window
from kitward.validation import optional_text, require_actor, require_choice, require_int

__all__ = [
    "MAX_FUEL_MILLILITRES",
    "MAX_METER_HOURS",
    "READING_SOURCES",
    "list_readings",
    "record_reading",
    "usage_report",
]


def record_reading(
    store: Store,
    actor: str,
    asset_code: str,
    meter_hours: int,
    at: datetime | None = None,
    note: str = "",
    *,
    fuel_millilitres: int | None = None,
    source: str = "manual",
) -> dict[str, Any]:
    """Log one meter reading and advance the asset's current meter.

    ``at`` defaults to now and must not precede the latest logged reading
    for the asset. ``fuel_millilitres`` records fuel added at the same
    visit; leave it ``None`` when no fuel figure was taken. Retired and
    lost assets take no readings. The history row, the asset update and
    the audit row land in one transaction or not at all.

    The returned row carries ``previous_meter_hours``, ``delta_hours`` and
    the asset's ``asset_meter_hours`` after the update.
    """
    actor = require_actor(actor)
    reading = require_int(meter_hours, field="meter_hours", minimum=0, maximum=MAX_METER_HOURS)
    fuel = (
        None
        if fuel_millilitres is None
        else require_int(
            fuel_millilitres,
            field="fuel_millilitres",
            minimum=0,
            maximum=MAX_FUEL_MILLILITRES,
        )
    )
    cleaned_source = require_choice(source, READING_SOURCES, field="source")
    if note is None:  # an explicit None is not the "" default; refuse it
        raise ValidationError("note must be text", code="bad_text")
    cleaned_note = optional_text(note, field="note")
    recorded_at = _checked_instant(at, field="at")
    with store.transaction() as conn:
        asset = asset_by_code(store, asset_code)
        require_serviceable(asset, "have meter readings recorded")
        latest = _latest_reading(store, int(asset["id"]))
        previous = int(asset["meter_hours"])
        if latest is not None:
            previous = max(previous, int(latest["meter_hours"]))
            if recorded_at < parse_instant(str(latest["recorded_at"])):
                raise ValidationError(
                    f"reading for asset {asset['code']!r} at "
                    f"{format_instant(recorded_at)} precedes the latest logged "
                    f"reading at {latest['recorded_at']}",
                    code="meter_reading_out_of_order",
                )
        if reading < previous:
            raise ValidationError(
                f"meter for asset {asset['code']!r} already reads {previous} "
                f"hours, got {reading}; meters do not go backwards",
                code="meter_backwards",
            )
        cursor = conn.execute(
            "INSERT INTO meter_readings"
            "(asset_id, meter_hours, previous_meter_hours, delta_hours, "
            "fuel_millilitres, source, note, recorded_by, recorded_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                asset["id"],
                reading,
                previous,
                reading - previous,
                fuel,
                cleaned_source,
                cleaned_note,
                actor,
                format_instant(recorded_at),
                format_instant(utc_now()),
            ),
        )
        conn.execute("UPDATE assets SET meter_hours = ? WHERE id = ?", (reading, asset["id"]))
        store.audit(
            actor,
            "meter_reading.record",
            "meter_reading",
            int(cursor.lastrowid or 0),
            f"asset {asset['code']}: {previous} -> {reading} hours"
            + (f", fuel {fuel} ml" if fuel is not None else ""),
        )
        return _reading_row(store, int(cursor.lastrowid or 0))


def list_readings(
    store: Store,
    asset_code: str | None = None,
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
    *,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Logged readings in chronological order, optionally narrowed.

    The window is half-open, ``[starts_at, ends_at)``, matching booking
    windows: a reading exactly at ``ends_at`` belongs to the next window.
    An unknown asset code is an error rather than an empty list, so a
    mistyped code cannot masquerade as an asset with no history.
    """
    limit = require_int(limit, field="limit", minimum=1, maximum=10_000)
    start = _checked_bound(starts_at, field="starts_at")
    end = _checked_bound(ends_at, field="ends_at")
    if start is not None and end is not None:
        require_window(start, end, field="reading window")
    asset_id = int(asset_by_code(store, asset_code)["id"]) if asset_code is not None else None
    return store.fetch_all(
        _READING_SELECT + " WHERE (? IS NULL OR meter_readings.asset_id = ?) "
        "AND (? IS NULL OR meter_readings.recorded_at >= ?) "
        "AND (? IS NULL OR meter_readings.recorded_at < ?) "
        "ORDER BY meter_readings.recorded_at, meter_readings.id LIMIT ?",
        (
            asset_id,
            asset_id,
            format_instant(start) if start is not None else None,
            format_instant(start) if start is not None else None,
            format_instant(end) if end is not None else None,
            format_instant(end) if end is not None else None,
            limit,
        ),
    )


def usage_report(
    store: Store,
    asset_code: str,
    starts_at: datetime,
    ends_at: datetime,
    *,
    anomaly_threshold_hours: int = 100,
) -> dict[str, Any]:
    """Meter hours and fuel for one asset over ``[starts_at, ends_at)``.

    ``hours_used`` runs from the opening meter -- the last reading before
    the window, or the starting point of the first reading inside it when
    there is no earlier one -- to the last reading inside the window. A
    window with no readings reports zero hours rather than guessing from
    the asset's current meter, which may have moved after the window.

    ``rentals`` attributes those hours approximately (see the module
    docstring): proportionally to each overlapping rental's time holding
    the asset inside the window, whole hours summing exactly, with any
    remainder in ``unattributed_hours``. ``anomalies`` flags readings
    whose jump exceeds ``anomaly_threshold_hours`` or the clock time since
    the previous reading. Fuel totals cover readings inside the window;
    ``fuel_millilitres_per_hour`` is ``None`` when no hours were used.
    """
    threshold = require_int(anomaly_threshold_hours, field="anomaly_threshold_hours", minimum=0)
    start = _checked_instant(starts_at, field="starts_at")
    end = _checked_instant(ends_at, field="ends_at")
    require_window(start, end, field="usage window")
    asset = asset_by_code(store, asset_code)
    asset_id = int(asset["id"])
    baseline = store.fetch_one(
        "SELECT * FROM meter_readings WHERE asset_id = ? AND recorded_at < ? "
        "ORDER BY recorded_at DESC, id DESC LIMIT 1",
        (asset_id, format_instant(start)),
    )
    readings = list_readings(store, str(asset["code"]), start, end, limit=10_000)
    if readings:
        opening = (
            int(baseline["meter_hours"])
            if baseline is not None
            else int(readings[0]["previous_meter_hours"])
        )
        closing = int(readings[-1]["meter_hours"])
    else:
        opening = (
            int(baseline["meter_hours"]) if baseline is not None else int(asset["meter_hours"])
        )
        closing = opening
    hours_used = closing - opening
    fuel_total = sum(
        int(reading["fuel_millilitres"])
        for reading in readings
        if reading["fuel_millilitres"] is not None
    )
    fuel_readings = sum(1 for reading in readings if reading["fuel_millilitres"] is not None)
    rentals, unattributed = _attribute_to_rentals(store, asset_id, start, end, hours_used)
    return {
        "asset_code": asset["code"],
        "asset_status": asset["status"],
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "opening_meter_hours": opening,
        "closing_meter_hours": closing,
        "hours_used": hours_used,
        "readings": len(readings),
        "fuel_millilitres": fuel_total,
        "fuel_readings": fuel_readings,
        "fuel_millilitres_per_hour": (
            round(fuel_total / hours_used, 2) if hours_used > 0 else None
        ),
        "anomaly_threshold_hours": threshold,
        "anomalies": _anomalies(readings, baseline, threshold),
        "rentals": rentals,
        "unattributed_hours": unattributed,
    }
