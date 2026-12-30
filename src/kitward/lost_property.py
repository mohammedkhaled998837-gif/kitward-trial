"""Lost-property register: things left behind in returned equipment.

A glove in the cab, a phone in the toolbox, keys in the seat pocket:
each find is one audit marker (action :data:`RECORDED_ACTION`, JSON
detail carrying the description, where it is stored, and the rental,
asset and customer it came back with when those are known), and its
life after that -- handed back to its owner, or disposed of once the
hold period has passed and a named person approved it -- is further
markers on the same item. There is no table and nothing is ever
deleted: a disposed item stays in the register with who approved it,
so the record survives exactly as long as the audit trail does.

Times are stored as UTC instants and shown in the user's timezone:
an explicit ``timezone_name`` wins, then the shop timezone from the
screen settings, then the machine's local zone, and the zone used is
named in every result. A marker that cannot be read back is a read
error, never an empty register: "nothing found" and "cannot read"
must not look alike when someone is asking after their property.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kitward.errors import EnvironmentError_, NotFoundError, StateError, ValidationError
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import optional_text, require_actor, require_int, require_text

RECORDED_ACTION = "lost_property.recorded"
RETURNED_ACTION = "lost_property.returned"
DISPOSED_ACTION = "lost_property.disposed"
STATUSES = ("held", "returned", "disposed")
DEFAULT_HOLD_DAYS = 90

__all__ = [
    "DEFAULT_HOLD_DAYS",
    "DISPOSED_ACTION",
    "RECORDED_ACTION",
    "RETURNED_ACTION",
    "STATUSES",
    "dispose_item",
    "list_items",
    "record_item",
    "return_item",
    "show_item",
]


def _read_failed(what: str) -> EnvironmentError_:
    return EnvironmentError_(
        f"lost property register could not be read ({what}); this is not an empty register",
        code="lost_property_read_failed",
    )


def _fetch_all(store: Store, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    try:
        return store.fetch_all(sql, params)
    except sqlite3.Error as exc:
        raise _read_failed(str(exc)) from exc


def _fetch_one(store: Store, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    rows = _fetch_all(store, sql, params)
    return rows[0] if rows else None


def _zone(store: Store, timezone_name: str | None) -> tuple[tzinfo, str]:
    """The display zone: explicit, else shop settings, else local."""
    if timezone_name is not None:
        name = require_text(timezone_name, field="timezone", max_length=100)
        if name == "local":
            local = datetime.now().astimezone().tzinfo
            return (local if local is not None else timezone.utc), "local"
        try:
            return ZoneInfo(name), name
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValidationError(
                f"timezone must be an IANA name such as Africa/Cairo, got {name!r}",
                code="bad_timezone",
            ) from exc
    table = _fetch_one(
        store,
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'shop_settings'",
    )
    if table is not None:
        row = _fetch_one(store, "SELECT timezone FROM shop_settings WHERE id = 1")
        if row is not None and row["timezone"]:
            name = str(row["timezone"])
            try:
                return ZoneInfo(name), name
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise _read_failed(f"shop timezone {name!r} is unreadable") from exc
    local = datetime.now().astimezone().tzinfo
    return (local if local is not None else timezone.utc), "local"


def _local(moment: datetime, zone: tzinfo, name: str) -> str:
    return moment.astimezone(zone).strftime("%Y-%m-%d %H:%M") + f" {name}"


def _moment(value: datetime | str | None, *, field: str) -> datetime:
    if value is None:
        return utc_now().replace(microsecond=0)
    if isinstance(value, str):
        return parse_instant(value, field=field)
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValidationError(
            f"{field} needs an explicit offset, for example 2027-01-05T09:00:00+02:00",
            code="bad_time",
        )
    return value.astimezone(timezone.utc).replace(microsecond=0)


def _detail(row: dict[str, Any]) -> dict[str, Any]:
    try:
        detail = json.loads(str(row["detail"]))
    except json.JSONDecodeError as exc:
        raise _read_failed(f"marker {row['id']} detail is not readable") from exc
    if not isinstance(detail, dict):
        raise _read_failed(f"marker {row['id']} detail is not an object")
    return detail


def _text_field(detail: dict[str, Any], field: str, marker_id: Any) -> str:
    value = detail.get(field)
    if not isinstance(value, str) or not value.strip():
        raise _read_failed(f"marker {marker_id} has no readable {field}")
    return value


def _instant_field(detail: dict[str, Any], field: str, marker_id: Any) -> datetime:
    value = detail.get(field)
    if not isinstance(value, str):
        raise _read_failed(f"marker {marker_id} has no readable {field}")
    try:
        return parse_instant(value, field=field)
    except ValidationError as exc:
        raise _read_failed(f"marker {marker_id} has an unreadable {field}") from exc


def _items(store: Store) -> list[dict[str, Any]]:
    """Every item oldest first, state resolved from its markers."""
    rows = _fetch_all(
        store,
        "SELECT id, actor, action, entity_id, detail, created_at FROM audit_log "
        "WHERE entity = 'lost_property' ORDER BY id",
    )
    items: dict[int, dict[str, Any]] = {}
    for row in rows:
        action = str(row["action"])
        item_id = row["entity_id"]
        if not isinstance(item_id, int):
            raise _read_failed(f"marker {row['id']} has no item id")
        detail = _detail(row)
        if action == RECORDED_ACTION:
            if item_id in items:
                raise _read_failed(f"item {item_id} was recorded twice")
            rental_id = detail.get("rental_id")
            if rental_id is not None and not isinstance(rental_id, int):
                raise _read_failed(f"marker {row['id']} has an unreadable rental_id")
            items[item_id] = {
                "id": item_id,
                "description": _text_field(detail, "description", row["id"]),
                "storage_location": _text_field(detail, "storage_location", row["id"]),
                "rental_id": rental_id,
                "asset_code": detail.get("asset_code"),
                "customer_code": detail.get("customer_code"),
                "found_at": _instant_field(detail, "found_at", row["id"]),
                "hold_until": _instant_field(detail, "hold_until", row["id"]),
                "status": "held",
                "recorded_by": row["actor"],
                "resolved_at": None,
                "returned_to": None,
                "approved_by": None,
                "disposition": None,
                "note": "",
            }
            for field in ("asset_code", "customer_code"):
                value = items[item_id][field]
                if value is not None and not isinstance(value, str):
                    raise _read_failed(f"marker {row['id']} has an unreadable {field}")
        elif action in (RETURNED_ACTION, DISPOSED_ACTION):
            item = items.get(item_id)
            if item is None:
                raise _read_failed(f"marker {row['id']} resolves unknown item {item_id}")
            if item["status"] != "held":
                raise _read_failed(f"item {item_id} was resolved twice")
            item["status"] = "returned" if action == RETURNED_ACTION else "disposed"
            item["resolved_at"] = _instant_field(detail, "at", row["id"])
            item["note"] = str(detail.get("note") or "")
            if action == RETURNED_ACTION:
                item["returned_to"] = _text_field(detail, "returned_to", row["id"])
            else:
                item["approved_by"] = _text_field(detail, "approved_by", row["id"])
                item["disposition"] = _text_field(detail, "disposition", row["id"])
        else:
            raise _read_failed(f"marker {row['id']} has unknown action {action!r}")
    return [items[item_id] for item_id in sorted(items)]


def _shown(item: dict[str, Any], zone: tzinfo, zone_name: str) -> dict[str, Any]:
    resolved = item["resolved_at"]
    return {
        "id": item["id"],
        "description": item["description"],
        "storage_location": item["storage_location"],
        "status": item["status"],
        "rental_id": item["rental_id"],
        "asset_code": item["asset_code"],
        "customer_code": item["customer_code"],
        "found_at": format_instant(item["found_at"]),
        "found_at_local": _local(item["found_at"], zone, zone_name),
        "hold_until": format_instant(item["hold_until"]),
        "hold_until_local": _local(item["hold_until"], zone, zone_name),
        "timezone": zone_name,
        "recorded_by": item["recorded_by"],
        "resolved_at": format_instant(resolved) if resolved is not None else None,
        "resolved_at_local": _local(resolved, zone, zone_name) if resolved is not None else None,
        "returned_to": item["returned_to"],
        "approved_by": item["approved_by"],
        "disposition": item["disposition"],
        "note": item["note"],
    }


def _rental(store: Store, rental_id: int) -> dict[str, Any]:
    row = _fetch_one(
        store,
        "SELECT r.id, c.code AS customer_code FROM rentals r "
        "JOIN reservations v ON v.id = r.reservation_id "
        "JOIN customers c ON c.id = v.customer_id WHERE r.id = ?",
        (rental_id,),
    )
    if row is None:
        raise NotFoundError(f"rental {rental_id} does not exist", code="rental_not_found")
    return row


def _asset_code(store: Store, asset_code: str) -> str:
    code = require_text(asset_code, field="asset", max_length=64)
    row = _fetch_one(store, "SELECT code FROM assets WHERE code = ?", (code,))
    if row is None:
        raise NotFoundError(f"asset {code} does not exist", code="asset_not_found")
    return str(row["code"])


def _customer_code(store: Store, customer_code: str) -> str:
    code = require_text(customer_code, field="customer", max_length=64)
    row = _fetch_one(store, "SELECT code FROM customers WHERE code = ?", (code,))
    if row is None:
        raise NotFoundError(f"customer {code} does not exist", code="customer_not_found")
    return str(row["code"])


def record_item(
    store: Store,
    actor: str,
    description: str,
    storage_location: str,
    *,
    rental_id: int | None = None,
    asset_code: str | None = None,
    customer_code: str | None = None,
    found_at: datetime | str | None = None,
    hold_days: int = DEFAULT_HOLD_DAYS,
    timezone_name: str | None = None,
) -> dict[str, Any]:
    """Record one found item as held, linked to rental/asset/customer.

    The rental, when named, must exist and decides the customer; a
    named asset must be one of that rental's lines, so a find is never
    filed against equipment it did not come back in.
    """
    actor = require_actor(actor)
    description = require_text(description, field="description", max_length=500)
    storage_location = require_text(storage_location, field="storage_location", max_length=200)
    hold_days = require_int(hold_days, field="hold_days", minimum=0, maximum=3650)
    if rental_id is not None:
        rental_id = require_int(rental_id, field="rental_id", minimum=1)
    found = _moment(found_at, field="found_at")
    zone, zone_name = _zone(store, timezone_name)
    with store.transaction():
        customer: str | None = None
        if rental_id is not None:
            customer = str(_rental(store, rental_id)["customer_code"])
        if customer_code is not None:
            named = _customer_code(store, customer_code)
            if customer is not None and named != customer:
                raise ValidationError(
                    f"rental {rental_id} belongs to customer {customer}, not {named}",
                    code="customer_mismatch",
                )
            customer = named
        asset: str | None = None
        if asset_code is not None:
            asset = _asset_code(store, asset_code)
            if rental_id is not None:
                line = _fetch_one(
                    store,
                    "SELECT a.code FROM reservation_lines l "
                    "JOIN rentals r ON r.reservation_id = l.reservation_id "
                    "JOIN assets a ON a.id = l.asset_id "
                    "WHERE r.id = ? AND a.code = ?",
                    (rental_id, asset),
                )
                if line is None:
                    raise ValidationError(
                        f"asset {asset} was not on rental {rental_id}",
                        code="asset_not_on_rental",
                    )
        row = _fetch_one(
            store,
            "SELECT COALESCE(MAX(entity_id), 0) + 1 AS next_id FROM audit_log "
            "WHERE entity = 'lost_property'",
        )
        item_id = int(row["next_id"]) if row is not None else 1
        detail = json.dumps(
            {
                "description": description,
                "storage_location": storage_location,
                "rental_id": rental_id,
                "asset_code": asset,
                "customer_code": customer,
                "found_at": format_instant(found),
                "hold_until": format_instant(found + timedelta(days=hold_days)),
                "hold_days": hold_days,
            },
            sort_keys=True,
        )
        store.audit(actor, RECORDED_ACTION, "lost_property", item_id, detail)
        item = next(entry for entry in _items(store) if entry["id"] == item_id)
    return _shown(item, zone, zone_name)


def list_items(
    store: Store,
    *,
    query: str | None = None,
    status: str | None = None,
    rental_id: int | None = None,
    asset_code: str | None = None,
    customer_code: str | None = None,
    timezone_name: str | None = None,
) -> list[dict[str, Any]]:
    """Items oldest first; search text matches description and links.

    A named rental, asset or customer that does not exist is an
    error, not an empty list. An empty list means the register was
    read and nothing matched.
    """
    if status is not None and status not in STATUSES:
        raise ValidationError(
            f"status must be one of {', '.join(STATUSES)}, got {status!r}", code="bad_choice"
        )
    if rental_id is not None:
        rental_id = require_int(rental_id, field="rental_id", minimum=1)
        _rental(store, rental_id)
    asset = _asset_code(store, asset_code) if asset_code is not None else None
    customer = _customer_code(store, customer_code) if customer_code is not None else None
    zone, zone_name = _zone(store, timezone_name)
    items = _items(store)
    if status is not None:
        items = [item for item in items if item["status"] == status]
    if rental_id is not None:
        items = [item for item in items if item["rental_id"] == rental_id]
    if asset is not None:
        items = [item for item in items if item["asset_code"] == asset]
    if customer is not None:
        items = [item for item in items if item["customer_code"] == customer]
    if query is not None and query.strip():
        needle = query.strip().casefold()
        items = [
            item
            for item in items
            if needle
            in " ".join(
                str(item[field] or "")
                for field in (
                    "id",
                    "description",
                    "storage_location",
                    "asset_code",
                    "customer_code",
                    "status",
                )
            ).casefold()
        ]
    return [_shown(item, zone, zone_name) for item in items]


def show_item(store: Store, item_id: int, *, timezone_name: str | None = None) -> dict[str, Any]:
    item_id = require_int(item_id, field="item_id", minimum=1)
    zone, zone_name = _zone(store, timezone_name)
    for item in _items(store):
        if item["id"] == item_id:
            return _shown(item, zone, zone_name)
    raise NotFoundError(f"lost property item {item_id} does not exist", code="item_not_found")


def _resolve(
    store: Store,
    actor: str,
    item_id: int,
    action: str,
    fields: dict[str, str],
    at: datetime | str | None,
    timezone_name: str | None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    item_id = require_int(item_id, field="item_id", minimum=1)
    moment = _moment(at, field="at")
    zone, zone_name = _zone(store, timezone_name)
    with store.transaction():
        matches = [item for item in _items(store) if item["id"] == item_id]
        if not matches:
            raise NotFoundError(
                f"lost property item {item_id} does not exist", code="item_not_found"
            )
        item = matches[0]
        if item["status"] != "held":
            raise StateError(
                f"lost property item {item_id} is already {item['status']}",
                code="item_resolved",
            )
        if moment < item["found_at"]:
            raise ValidationError(
                "resolution time is before the item was found", code="before_found"
            )
        if action == DISPOSED_ACTION and moment < item["hold_until"]:
            raise StateError(
                f"lost property item {item_id} is held until "
                f"{_local(item['hold_until'], zone, zone_name)}; "
                "disposal before then is refused",
                code="hold_not_expired",
            )
        detail = json.dumps({"at": format_instant(moment), **fields}, sort_keys=True)
        store.audit(actor, action, "lost_property", item_id, detail)
        resolved = next(entry for entry in _items(store) if entry["id"] == item_id)
    return _shown(resolved, zone, zone_name)


def return_item(
    store: Store,
    actor: str,
    item_id: int,
    *,
    returned_to: str,
    note: str = "",
    at: datetime | str | None = None,
    timezone_name: str | None = None,
) -> dict[str, Any]:
    """Hand a held item back to its owner; the record stays."""
    return _resolve(
        store,
        actor,
        item_id,
        RETURNED_ACTION,
        {
            "returned_to": require_text(returned_to, field="returned_to", max_length=200),
            "note": optional_text(note, field="note"),
        },
        at,
        timezone_name,
    )


def dispose_item(
    store: Store,
    actor: str,
    item_id: int,
    *,
    approved_by: str,
    disposition: str,
    note: str = "",
    at: datetime | str | None = None,
    timezone_name: str | None = None,
) -> dict[str, Any]:
    """Dispose of a held item after its hold period, with approval.

    Both conditions are required: the hold must have run out and a
    named approver must be recorded with what was done. The record
    itself is never deleted.
    """
    return _resolve(
        store,
        actor,
        item_id,
        DISPOSED_ACTION,
        {
            "approved_by": require_text(approved_by, field="approved_by", max_length=200),
            "disposition": require_text(disposition, field="disposition", max_length=200),
            "note": optional_text(note, field="note"),
        },
        at,
        timezone_name,
    )
