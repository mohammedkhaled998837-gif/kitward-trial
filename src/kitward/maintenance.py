"""Maintenance orders and the service-due report.

A maintenance window is refused when it overlaps a live booking, another
live maintenance order, or a live transfer; that blocking rule lives in
:mod:`kitward.blocks`. Asset status side effects are deliberately narrow:
starting maintenance puts the asset into ``maintenance``, and completing or
cancelling the last in-progress order returns it to ``available``. Retired
and lost assets are never resurrected by maintenance activity.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.blocks import asset_by_code, check_window_free, require_serviceable, window_text
from kitward.errors import StateError, ValidationError
from kitward.maintenance_support import checked_cost as _checked_cost
from kitward.maintenance_support import checked_id as _checked_id
from kitward.maintenance_support import maintenance_row as _maintenance_row
from kitward.maintenance_support import release_asset_if_idle as _release_asset_if_idle
from kitward.maintenance_support import require_asset_present as _require_asset_present
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import optional_text, require_actor, require_text

MAINTENANCE_STATUSES = ("scheduled", "in_progress", "done", "cancelled")


def schedule_maintenance(
    store: Store,
    actor: str,
    asset_code: str,
    kind: str,
    starts_at: datetime,
    ends_at: datetime,
    cost_cents: int = 0,
    note: str = "",
) -> dict[str, Any]:
    """Book a maintenance window for an asset, refusing any overlap."""
    actor = require_actor(actor)
    kind = require_text(kind, field="kind", max_length=80)
    cost_cents = _checked_cost(cost_cents)
    note = optional_text(note, field="note")
    for field, moment in (("starts_at", starts_at), ("ends_at", ends_at)):
        if isinstance(moment, datetime) and moment.microsecond:
            raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
        if (
            isinstance(moment, datetime)
            and moment.tzinfo is not None
            and moment.utcoffset() is None
        ):
            # A tzinfo naming no offset is naive in effect; converting it
            # would read the window in the host's local zone.
            raise ValidationError(f"{field} must carry a UTC offset", code="bad_time")
    start_text, end_text = window_text(starts_at, ends_at)
    with store.transaction():
        asset = asset_by_code(store, asset_code)
        require_serviceable(asset, "be scheduled for maintenance")
        check_window_free(
            store,
            asset,
            start_text,
            end_text,
            error_code="maintenance_conflict",
            what="maintenance",
        )
        cursor = store.connection.execute(
            "INSERT INTO maintenance_orders"
            "(asset_id, kind, starts_at, ends_at, status, cost_cents, note, created_at) "
            "VALUES (?, ?, ?, ?, 'scheduled', ?, ?, ?)",
            (
                asset["id"],
                kind,
                start_text,
                end_text,
                cost_cents,
                note,
                format_instant(utc_now()),
            ),
        )
        order_id = int(cursor.lastrowid or 0)
        store.audit(
            actor,
            "maintenance.schedule",
            "maintenance_order",
            order_id,
            f"asset {asset['code']} {kind} {start_text} to {end_text}",
        )
        return _maintenance_row(store, order_id)


def start_maintenance(store: Store, actor: str, order_id: int) -> dict[str, Any]:
    """Move a scheduled order to in progress and take the asset off hire."""
    actor = require_actor(actor)
    order_id = _checked_id(order_id)
    with store.transaction():
        order = _maintenance_row(store, order_id)
        if order["status"] != "scheduled":
            raise StateError(
                f"maintenance order {order_id} is {order['status']}, not scheduled",
                code="bad_transition",
            )
        asset = store.fetch_one("SELECT * FROM assets WHERE id = ?", (order["asset_id"],))
        assert asset is not None  # foreign key guarantees the asset exists
        require_serviceable(asset, "go into maintenance")
        _require_asset_present(store, int(asset["id"]), str(asset["code"]))
        store.connection.execute(
            "UPDATE maintenance_orders SET status = 'in_progress' WHERE id = ?", (order_id,)
        )
        store.connection.execute(
            "UPDATE assets SET status = 'maintenance' WHERE id = ?", (asset["id"],)
        )
        store.audit(
            actor,
            "maintenance.start",
            "maintenance_order",
            order_id,
            f"asset {asset['code']}",
        )
        return _maintenance_row(store, order_id)


def complete_maintenance(
    store: Store,
    actor: str,
    order_id: int,
    cost_cents: int | None = None,
    meter_at_service: int | None = None,
) -> dict[str, Any]:
    """Finish an order, stamp the service meter and free the asset.

    Without ``meter_at_service`` the service is stamped at the asset's current
    meter reading. A reading below the current meter is refused: meters do
    not run backwards, so it can only be a recording mistake.
    """
    actor = require_actor(actor)
    order_id = _checked_id(order_id)
    if cost_cents is not None:
        cost_cents = _checked_cost(cost_cents)
    if meter_at_service is not None:
        if isinstance(meter_at_service, bool) or not isinstance(meter_at_service, int):
            raise ValidationError("meter_at_service must be a whole number", code="bad_int")
        if not 0 <= meter_at_service <= 2**63 - 1:
            raise ValidationError("meter_at_service is out of range", code="bad_int")
    with store.transaction():
        order = _maintenance_row(store, order_id)
        if order["status"] not in ("scheduled", "in_progress"):
            raise StateError(
                f"maintenance order {order_id} is {order['status']} and cannot be completed",
                code="bad_transition",
            )
        asset = store.fetch_one("SELECT * FROM assets WHERE id = ?", (order["asset_id"],))
        assert asset is not None  # foreign key guarantees the asset exists
        _require_asset_present(store, int(asset["id"]), str(asset["code"]))
        current_meter = int(asset["meter_hours"])
        if meter_at_service is not None and meter_at_service < current_meter:
            raise ValidationError(
                f"meter_at_service {meter_at_service} is below the current meter "
                f"reading {current_meter} for asset {asset['code']}",
                code="meter_regression",
            )
        effective_meter = current_meter if meter_at_service is None else meter_at_service
        final_cost = int(order["cost_cents"]) if cost_cents is None else cost_cents
        parts = store.fetch_one(
            "SELECT COALESCE(SUM(total_cents), 0) AS total FROM spare_part_issues "
            "WHERE maintenance_order_id = ?",
            (order_id,),
        )
        parts_cents = int(parts["total"]) if parts else 0
        if final_cost < parts_cents:
            raise ValidationError(
                f"maintenance order {order_id} has {parts_cents} cents of spare "
                f"parts issued; closing cost {final_cost} is below the parts "
                "already spent",
                code="cost_below_parts",
            )
        store.connection.execute(
            "UPDATE maintenance_orders SET status = 'done', cost_cents = ?, "
            "meter_at_service = ? WHERE id = ?",
            (final_cost, effective_meter, order_id),
        )
        store.connection.execute(
            "UPDATE assets SET last_service_meter = ?, meter_hours = ? WHERE id = ?",
            (effective_meter, max(current_meter, effective_meter), asset["id"]),
        )
        _release_asset_if_idle(store, int(asset["id"]))
        store.audit(
            actor,
            "maintenance.complete",
            "maintenance_order",
            order_id,
            f"asset {asset['code']} cost {final_cost} meter {effective_meter}",
        )
        return _maintenance_row(store, order_id)


def cancel_maintenance(store: Store, actor: str, order_id: int) -> dict[str, Any]:
    """Cancel a scheduled or in-progress order, freeing the asset if held."""
    actor = require_actor(actor)
    order_id = _checked_id(order_id)
    with store.transaction():
        order = _maintenance_row(store, order_id)
        if order["status"] not in ("scheduled", "in_progress"):
            raise StateError(
                f"maintenance order {order_id} is {order['status']} and cannot be cancelled",
                code="bad_transition",
            )
        was_in_progress = order["status"] == "in_progress"
        store.connection.execute(
            "UPDATE maintenance_orders SET status = 'cancelled' WHERE id = ?", (order_id,)
        )
        if was_in_progress:
            _release_asset_if_idle(store, int(order["asset_id"]))
        store.audit(
            actor,
            "maintenance.cancel",
            "maintenance_order",
            order_id,
            f"asset {order['asset_code']}",
        )
        return _maintenance_row(store, order_id)


def list_maintenance(
    store: Store, asset_code: str | None = None, status: str | None = None
) -> list[dict[str, Any]]:
    """Maintenance orders, earliest window first, optionally filtered."""
    asset_id = asset_by_code(store, asset_code)["id"] if asset_code is not None else None
    if status is not None and status not in MAINTENANCE_STATUSES:
        # Hand-checked so an absurd value is never rendered into the error.
        raise ValidationError(
            f"status must be one of {', '.join(MAINTENANCE_STATUSES)}", code="bad_choice"
        )
    return store.fetch_all(
        "SELECT m.*, a.code AS asset_code FROM maintenance_orders m "
        "JOIN assets a ON a.id = m.asset_id "
        "WHERE (? IS NULL OR m.asset_id = ?) AND (? IS NULL OR m.status = ?) "
        "ORDER BY m.starts_at, m.id",
        (asset_id, asset_id, status, status),
    )


def maintenance_due(store: Store) -> list[dict[str, Any]]:
    """Assets whose service interval has elapsed, most overdue first.

    An asset is due when the hours run since its last service reach its
    interval; ``hours_remaining`` is zero exactly at the interval and negative
    beyond it. Assets without an interval, and retired or lost assets, are
    never due.
    """
    rows = store.fetch_all(
        "SELECT a.id AS asset_id, a.code AS asset_code, a.name AS name, "
        "a.status AS status, d.code AS depot_code, a.meter_hours AS meter_hours, "
        "a.last_service_meter AS last_service_meter, "
        "a.service_interval_hours AS service_interval_hours "
        "FROM assets a JOIN depots d ON d.id = a.depot_id "
        "WHERE a.service_interval_hours IS NOT NULL "
        "AND a.status NOT IN ('retired', 'lost') "
        "AND a.meter_hours - a.last_service_meter >= a.service_interval_hours"
    )
    due: list[dict[str, Any]] = []
    for row in rows:
        since = int(row["meter_hours"]) - int(row["last_service_meter"])
        due.append(
            {
                **row,
                "hours_since_service": since,
                "hours_remaining": int(row["service_interval_hours"]) - since,
            }
        )
    due.sort(key=lambda item: (item["hours_remaining"], item["asset_code"]))
    return due
