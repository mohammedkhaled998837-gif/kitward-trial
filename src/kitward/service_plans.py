"""Preventive service plans: recurring upkeep driven by time or meter.

A plan says "this asset needs <name> every N days, and optionally every M
meter hours, whichever comes first". The clock starts at ``last_done_at`` /
``last_meter``; a plan is due when either interval has fully elapsed, with
the boundary itself counting as due, mirroring :func:`maintenance_due`.

Generating orders is the commitment point. ``generate_due_orders`` books a
one-day maintenance window per due plan through
:func:`kitward.maintenance.schedule_maintenance` (so the usual overlap and
serviceability rules apply) and only then resets the plan clock to the
generation instant and the asset's current meter. Because the clock moves
only when an order is actually created, generation is idempotent for a
given ``as_of``: a second call finds nothing due. Cancelling a generated
order does not rewind the plan; the next interval runs from generation.

A due plan is skipped, with its clock untouched so a later run retries it,
when an open (scheduled or in-progress) maintenance order of the same kind
already covers the asset -- generated orders carry the plan name as their
kind, so a manually booked order of that kind counts as covering too --
when the asset is retired or lost, or when the service window clashes with
a booking, another order, or a transfer. Skips are reported per plan and
never block other plans in the same run.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward.blocks import asset_by_code, require_serviceable
from kitward.errors import ConflictError, StateError, ValidationError
from kitward.maintenance import schedule_maintenance
from kitward.markers import stored_moment
from kitward.service_plans_support import checked_plan_id as _checked_plan_id
from kitward.service_plans_support import due_entry as _due_entry
from kitward.service_plans_support import open_covering_order as _open_covering_order
from kitward.service_plans_support import plan_row as _plan_row
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import require_actor, require_int, require_text

# Each generated order books one full day on the lift. Several plans due for
# the same asset in one run are laid out on consecutive days so they do not
# clash with each other.
SERVICE_WINDOW = timedelta(days=1)


def _checked_instant(value: datetime | None, *, field: str) -> datetime:
    if value is None:
        return utc_now()
    if not isinstance(value, datetime):
        # Text is not accepted here, and the value is never rendered:
        # an absurd magnitude must refuse typed, not crash on formatting.
        raise ValidationError(f"{field} must be a timezone-aware datetime", code="bad_time")
    # stored_moment refuses offset-less/broken/wide tzinfo, fractional
    # seconds and unrepresentable instants typed, instead of reading an
    # offset-less wall time as local or crashing raw.
    return stored_moment(value, field=field)


def create_plan(
    store: Store,
    actor: str,
    asset_code: str,
    name: str,
    interval_days: int,
    interval_meter: int | None = None,
    last_done_at: datetime | None = None,
) -> dict[str, Any]:
    """Start a preventive plan for an asset.

    The clock starts at ``last_done_at`` (default: now) and at the asset's
    current meter reading, so a meter interval counts running hours from
    creation even when the last service is recorded in the past. One active
    plan per name per asset: the name becomes the generated order's kind,
    which is how generation recognises covering orders.
    """
    actor = require_actor(actor)
    name = require_text(name, field="name", max_length=80)
    interval_days = require_int(interval_days, field="interval_days", minimum=1, maximum=3650)
    if interval_meter is not None:
        interval_meter = require_int(
            interval_meter, field="interval_meter", minimum=1, maximum=2**63 - 1
        )
    done_at = _checked_instant(last_done_at, field="last_done_at")
    with store.transaction() as conn:
        asset = asset_by_code(store, asset_code)
        require_serviceable(asset, "have a service plan")
        duplicate = store.fetch_one(
            "SELECT id FROM service_plans WHERE asset_id = ? AND name = ? AND active = 1",
            (asset["id"], name),
        )
        if duplicate is not None:
            raise ConflictError(
                f"asset {asset['code']} already has an active service plan named {name!r}",
                code="duplicate_plan",
            )
        cursor = conn.execute(
            "INSERT INTO service_plans"
            "(asset_id, name, interval_days, interval_meter, last_done_at, "
            "last_meter, active, created_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
            (
                asset["id"],
                name,
                interval_days,
                interval_meter,
                format_instant(done_at),
                int(asset["meter_hours"]),
                format_instant(utc_now()),
            ),
        )
        plan_id = int(cursor.lastrowid or 0)
        store.audit(
            actor,
            "service_plan.create",
            "service_plan",
            plan_id,
            f"asset {asset['code']} {name} every {interval_days} days"
            + (f" or {interval_meter} meter hours" if interval_meter is not None else ""),
        )
        return _plan_row(store, plan_id)


def get_plan(store: Store, plan_id: int) -> dict[str, Any]:
    """One plan by id, with its asset's code, status and meter."""
    return _plan_row(store, _checked_plan_id(plan_id))


def list_plans(
    store: Store, asset_code: str | None = None, active_only: bool = True
) -> list[dict[str, Any]]:
    """Plans in creation order, optionally for one asset, active by default."""
    if not isinstance(active_only, bool):
        raise ValidationError("active_only must be true or false", code="bad_bool")
    asset_id = asset_by_code(store, asset_code)["id"] if asset_code is not None else None
    return store.fetch_all(
        "SELECT p.*, a.code AS asset_code, a.status AS asset_status, "
        "a.meter_hours AS meter_hours FROM service_plans p "
        "JOIN assets a ON a.id = p.asset_id "
        "WHERE (? IS NULL OR p.asset_id = ?) AND (? = 0 OR p.active = 1) "
        "ORDER BY p.id",
        (asset_id, asset_id, 1 if active_only else 0),
    )


def deactivate_plan(store: Store, actor: str, plan_id: int) -> dict[str, Any]:
    """Retire a plan; it stops coming due and its name may be reused.

    Deactivating an already inactive plan is a no-op with no second audit
    row. Orders already generated from the plan are untouched.
    """
    actor = require_actor(actor)
    plan_id = _checked_plan_id(plan_id)
    with store.transaction() as conn:
        plan = _plan_row(store, plan_id)
        if not plan["active"]:
            return plan
        conn.execute("UPDATE service_plans SET active = 0 WHERE id = ?", (plan_id,))
        store.audit(
            actor,
            "service_plan.deactivate",
            "service_plan",
            plan_id,
            f"asset {plan['asset_code']} {plan['name']}",
        )
        return _plan_row(store, plan_id)


def due_plans(store: Store, as_of: datetime | None = None) -> list[dict[str, Any]]:
    """Active plans whose time or meter interval has elapsed at ``as_of``.

    Each row carries ``due_at`` (when the time interval elapsed, or
    ``None`` when that instant is past the last representable one and
    only the meter is due),
    ``reasons`` (``time`` and/or ``meter``), whole ``days_overdue`` and
    ``meter_overdue`` hours past the respective interval, zero for an
    interval that has not elapsed. Plans on retired or lost assets are
    still listed, with ``asset_status`` saying so, because the plan itself
    needs attention; generation skips them. Most overdue by time first,
    then by meter, then asset code and plan id for a stable order.
    """
    moment = _checked_instant(as_of, field="as_of")
    due = []
    for plan in list_plans(store):
        entry = _due_entry(plan, moment)
        if entry is not None:
            due.append(entry)
    due.sort(
        key=lambda item: (
            -int(item["days_overdue"]),
            -int(item["meter_overdue"]),
            str(item["asset_code"]),
            int(item["id"]),
        )
    )
    return due


def generate_due_orders(store: Store, actor: str, as_of: datetime | None = None) -> dict[str, Any]:
    """Book maintenance orders for every plan due at ``as_of``.

    Returns ``{"as_of", "generated", "skipped"}``. Generated rows are the
    maintenance orders with ``plan_id`` and ``reasons`` attached; skipped
    rows carry the plan, a stable ``reason`` code and a human ``detail``.
    Each plan runs under its own savepoint inside one transaction, so a
    plan that cannot be booked leaves no partial writes and does not stop
    the others, while the run as a whole still commits atomically.
    """
    actor = require_actor(actor)
    moment = _checked_instant(as_of, field="as_of")
    generated: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    booked_for_asset: dict[int, int] = {}
    with store.transaction() as conn:
        for plan in due_plans(store, moment):
            skip = {
                "plan_id": int(plan["id"]),
                "asset_code": plan["asset_code"],
                "name": plan["name"],
            }
            covering = _open_covering_order(store, plan)
            if covering is not None:
                skipped.append(
                    {
                        **skip,
                        "reason": "open_order_exists",
                        "detail": (
                            f"{covering['status']} maintenance order {covering['id']} "
                            f"already covers {plan['name']!r}"
                        ),
                    }
                )
                continue
            offset = booked_for_asset.get(int(plan["asset_id"]), 0)
            try:
                starts_at = moment + offset * SERVICE_WINDOW
                ends_at = starts_at + SERVICE_WINDOW
            except OverflowError:
                skipped.append(
                    {
                        **skip,
                        "reason": "bad_window",
                        "detail": "service window runs past the last representable instant",
                    }
                )
                continue
            conn.execute("SAVEPOINT service_plan_generate")
            try:
                order = schedule_maintenance(
                    store,
                    actor,
                    str(plan["asset_code"]),
                    str(plan["name"]),
                    starts_at,
                    ends_at,
                    note=(f"service plan {plan['id']} due by {' and '.join(plan['reasons'])}"),
                )
                asset = asset_by_code(store, str(plan["asset_code"]))
                conn.execute(
                    "UPDATE service_plans SET last_done_at = ?, last_meter = ? WHERE id = ?",
                    (format_instant(moment), int(asset["meter_hours"]), plan["id"]),
                )
                store.audit(
                    actor,
                    "service_plan.generate",
                    "service_plan",
                    int(plan["id"]),
                    f"asset {plan['asset_code']} order {order['id']} "
                    f"due by {' and '.join(plan['reasons'])}",
                )
            except (ConflictError, StateError) as exc:
                conn.execute("ROLLBACK TO SAVEPOINT service_plan_generate")
                conn.execute("RELEASE SAVEPOINT service_plan_generate")
                skipped.append({**skip, "reason": exc.code, "detail": exc.message})
                continue
            conn.execute("RELEASE SAVEPOINT service_plan_generate")
            booked_for_asset[int(plan["asset_id"])] = offset + 1
            generated.append({**order, "plan_id": int(plan["id"]), "reasons": plan["reasons"]})
    return {"as_of": format_instant(moment), "generated": generated, "skipped": skipped}
