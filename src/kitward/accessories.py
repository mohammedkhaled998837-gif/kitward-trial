"""Keys and accessories register: what goes out with a rental, what
comes back, and what is missing when it does not.

A generator leaves with two keys and a cable; a drill leaves with a
charger and a case. The expected set is defined per asset, or per
category for everything in it (an asset definition of the same name
overrides the category one; quantity 0 removes it). At checkout the
clerk marks each item issued against the rental, at return marks it
returned, and whatever is still outstanding after the rental returns
is named as missing, with an optional charge at the defined
per-item amount, posted exactly once.

Definitions and movements are audit markers (``accessory.defined`` on
the asset or category, ``accessory.issued`` / ``accessory.returned`` /
``accessory.settled`` on the rental), so there is no accessories
table. An unreadable marker is a read error, never an empty register:
a shop that cannot read its key log must not be told nothing is out.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from kitward.errors import ConflictError, EnvironmentError_, NotFoundError, ValidationError
from kitward.ledger_rows import insert_charge
from kitward.money import format_money, require_cents
from kitward.store import Store
from kitward.validation import require_actor, require_code, require_int, require_text

DEFINED_ACTION = "accessory.defined"
ISSUED_ACTION = "accessory.issued"
RETURNED_ACTION = "accessory.returned"
SETTLED_ACTION = "accessory.settled"
_ACTIONS = (DEFINED_ACTION, ISSUED_ACTION, RETURNED_ACTION, SETTLED_ACTION)


def _read_failed(detail: str) -> EnvironmentError_:
    return EnvironmentError_(
        f"accessories register could not be read: {detail}; this is not an empty register",
        code="accessory_read_failed",
    )


def _markers(store: Store) -> list[dict[str, Any]]:
    try:
        rows = store.fetch_all(
            "SELECT id, action, entity, entity_id, detail, created_at FROM audit_log "
            "WHERE action IN (?, ?, ?, ?) ORDER BY id",
            _ACTIONS,
        )
    except sqlite3.Error as exc:
        raise _read_failed(str(exc)) from exc
    markers: list[dict[str, Any]] = []
    for row in rows:
        try:
            detail = json.loads(str(row["detail"]))
        except (ValueError, TypeError) as exc:
            raise _read_failed(f"marker {row['id']} detail is not JSON") from exc
        if not isinstance(detail, dict):
            raise _read_failed(f"marker {row['id']} detail is not an object")
        markers.append({**row, "detail": detail})
    return markers


def _detail_text(marker: dict[str, Any], field: str) -> str:
    value = marker["detail"].get(field)
    if not isinstance(value, str) or not value.strip():
        raise _read_failed(f"marker {marker['id']} has no usable {field}")
    return value


def _detail_int(marker: dict[str, Any], field: str, *, minimum: int = 0) -> int:
    value = marker["detail"].get(field)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise _read_failed(f"marker {marker['id']} has no usable {field}")
    return value


def _definitions(markers: list[dict[str, Any]]) -> dict[tuple[str, int, str], dict[str, Any]]:
    """Current definition per (scope entity, scope id, name), latest wins."""
    current: dict[tuple[str, int, str], dict[str, Any]] = {}
    for marker in markers:
        if marker["action"] != DEFINED_ACTION:
            continue
        entity = str(marker["entity"])
        if entity not in {"asset", "category"} or not isinstance(marker["entity_id"], int):
            raise _read_failed(f"marker {marker['id']} has no usable scope")
        name = _detail_text(marker, "name")
        current[(entity, int(marker["entity_id"]), name.lower())] = {
            "scope_type": entity,
            "scope_id": int(marker["entity_id"]),
            "scope_code": _detail_text(marker, "scope_code"),
            "name": name,
            "quantity": _detail_int(marker, "quantity"),
            "missing_charge_cents": _detail_int(marker, "missing_charge_cents"),
        }
    return current


def _scope_row(store: Store, scope_type: str, code: str) -> dict[str, Any]:
    cleaned = require_code(code, field=f"{scope_type} code")
    sql = (
        "SELECT id, code FROM assets WHERE code = ?"
        if scope_type == "asset"
        else "SELECT id, code FROM categories WHERE code = ?"
    )
    try:
        row = store.fetch_one(sql, (cleaned,))
    except sqlite3.Error as exc:
        raise _read_failed(str(exc)) from exc
    if row is None:
        raise NotFoundError(f"no {scope_type} with code {cleaned!r}", code="not_found")
    return row


def _one_scope(
    asset_code: str | None, category_code: str | None
) -> tuple[str, str] | tuple[None, None]:
    if (asset_code is None) == (category_code is None):
        raise ValidationError("name exactly one of asset or category", code="bad_accessory_scope")
    if asset_code is not None:
        return "asset", asset_code
    assert category_code is not None
    return "category", category_code


def define_accessory(
    store: Store,
    actor: str,
    *,
    name: str,
    asset_code: str | None = None,
    category_code: str | None = None,
    quantity: int = 1,
    missing_charge_cents: int = 0,
) -> dict[str, Any]:
    """Define (or redefine) an expected key/accessory for an asset or
    a whole category. Quantity 0 removes the expectation. The missing
    charge is per item, in cents, and only ever posted by settle."""
    actor = require_actor(actor)
    scope_type, scope_code = _one_scope(asset_code, category_code)
    assert scope_type is not None and scope_code is not None
    cleaned_name = require_text(name, field="accessory name", max_length=100)
    quantity = require_int(quantity, field="quantity", minimum=0, maximum=1000)
    missing_charge_cents = require_cents(
        missing_charge_cents, field="missing_charge_cents", minimum=0
    )
    with store.transaction():
        scope = _scope_row(store, scope_type, scope_code)
        detail = json.dumps(
            {
                "scope_code": scope["code"],
                "name": cleaned_name,
                "quantity": quantity,
                "missing_charge_cents": missing_charge_cents,
            },
            sort_keys=True,
        )
        store.audit(actor, DEFINED_ACTION, scope_type, int(scope["id"]), detail)
    return {
        "scope_type": scope_type,
        "scope_code": scope["code"],
        "name": cleaned_name,
        "quantity": quantity,
        "missing_charge_cents": missing_charge_cents,
    }


def list_accessories(
    store: Store,
    *,
    asset_code: str | None = None,
    category_code: str | None = None,
) -> list[dict[str, Any]]:
    """Current expectations. For an asset, category definitions are
    inherited and asset definitions of the same name override them.
    An unknown asset or category is an error, not an empty list."""
    markers = _markers(store)
    definitions = _definitions(markers)
    if asset_code is None and category_code is None:
        rows = [d for d in definitions.values() if d["quantity"] > 0]
        return sorted(rows, key=lambda d: (d["scope_type"], d["scope_code"], d["name"].lower()))
    scope_type, scope_code = _one_scope(asset_code, category_code)
    assert scope_type is not None and scope_code is not None
    scope = _scope_row(store, scope_type, scope_code)
    if scope_type == "category":
        rows = [
            d
            for d in definitions.values()
            if d["scope_type"] == "category"
            and d["scope_id"] == int(scope["id"])
            and d["quantity"] > 0
        ]
        return sorted(rows, key=lambda d: d["name"].lower())
    asset = store.fetch_one(
        "SELECT id, code, category_id FROM assets WHERE id = ?", (int(scope["id"]),)
    )
    assert asset is not None
    merged: dict[str, dict[str, Any]] = {}
    for entity, scope_id in (("category", int(asset["category_id"])), ("asset", int(asset["id"]))):
        for (ent, sid, name_key), definition in definitions.items():
            if ent == entity and sid == scope_id:
                if definition["quantity"] > 0:
                    merged[name_key] = definition
                else:
                    merged.pop(name_key, None)
    return sorted(merged.values(), key=lambda d: d["name"].lower())


def _rental(store: Store, rental_id: int) -> dict[str, Any]:
    rental_id = require_int(rental_id, field="rental_id", minimum=1)
    try:
        row = store.fetch_one(
            "SELECT id, reservation_id, status, returned_at FROM rentals WHERE id = ?",
            (rental_id,),
        )
    except sqlite3.Error as exc:
        raise _read_failed(str(exc)) from exc
    if row is None:
        raise NotFoundError(f"no rental with id {rental_id}", code="not_found")
    return row


def _status(store: Store, rental_id: int) -> dict[str, Any]:
    rental = _rental(store, rental_id)
    markers = _markers(store)
    definitions = _definitions(markers)
    try:
        assets = store.fetch_all(
            "SELECT a.id, a.code, a.category_id FROM reservation_lines l "
            "JOIN assets a ON a.id = l.asset_id WHERE l.reservation_id = ? ORDER BY a.code",
            (int(rental["reservation_id"]),),
        )
    except sqlite3.Error as exc:
        raise _read_failed(str(exc)) from exc
    items: dict[tuple[str, str], dict[str, Any]] = {}
    for asset in assets:
        merged: dict[str, dict[str, Any]] = {}
        for entity, scope_id in (
            ("category", int(asset["category_id"])),
            ("asset", int(asset["id"])),
        ):
            for (ent, sid, name_key), definition in definitions.items():
                if ent == entity and sid == scope_id:
                    if definition["quantity"] > 0:
                        merged[name_key] = definition
                    else:
                        merged.pop(name_key, None)
        for name_key, definition in merged.items():
            items[(str(asset["code"]), name_key)] = {
                "asset_code": asset["code"],
                "name": definition["name"],
                "expected": definition["quantity"],
                "issued": 0,
                "returned": 0,
                "outstanding": 0,
                "missing_charge_cents": definition["missing_charge_cents"],
                "potential_charge_cents": 0,
            }
    settled = False
    charged_cents = 0
    for marker in markers:
        if marker["entity"] != "rental" or marker["entity_id"] != int(rental["id"]):
            continue
        if marker["action"] == SETTLED_ACTION:
            settled = True
            charged_cents = _detail_int(marker, "charged_cents")
            continue
        asset_code = _detail_text(marker, "asset_code")
        name = _detail_text(marker, "name")
        quantity = _detail_int(marker, "quantity", minimum=1)
        key = (asset_code, name.lower())
        item = items.get(key)
        if item is None:
            # Issued under a definition since removed: still out, still named.
            item = {
                "asset_code": asset_code,
                "name": name,
                "expected": 0,
                "issued": 0,
                "returned": 0,
                "outstanding": 0,
                "missing_charge_cents": _detail_int(marker, "missing_charge_cents"),
                "potential_charge_cents": 0,
            }
            items[key] = item
        if marker["action"] == ISSUED_ACTION:
            item["issued"] += quantity
            item["missing_charge_cents"] = _detail_int(marker, "missing_charge_cents")
        elif marker["action"] == RETURNED_ACTION:
            item["returned"] += quantity
    rows = sorted(items.values(), key=lambda i: (i["asset_code"], i["name"].lower()))
    outstanding_count = 0
    potential = 0
    for item in rows:
        item["outstanding"] = item["issued"] - item["returned"]
        item["potential_charge_cents"] = item["outstanding"] * item["missing_charge_cents"]
        outstanding_count += max(item["outstanding"], 0)
        potential += item["potential_charge_cents"]
    missing = [i for i in rows if i["outstanding"] > 0]
    warning = None
    if missing and rental["status"] == "returned" and not settled:
        names = ", ".join(f"{i['outstanding']} x {i['name']} ({i['asset_code']})" for i in missing)
        warning = (
            f"missing accessories: {names}; "
            f"potential charge {format_money(potential)} if settled with --charge-missing"
        )
    return {
        "rental_id": int(rental["id"]),
        "rental_status": rental["status"],
        "items": rows,
        "outstanding_count": outstanding_count,
        "potential_charge_cents": potential,
        "settled": settled,
        "charged_cents": charged_cents,
        "warning": warning,
    }


def accessory_status(store: Store, rental_id: int) -> dict[str, Any]:
    """Expected/issued/returned/outstanding per item for one rental.
    An unknown rental is an error, not an empty checklist."""
    return _status(store, rental_id)


def _move(
    store: Store,
    actor: str,
    rental_id: int,
    asset_code: str,
    name: str,
    quantity: int,
    *,
    action: str,
) -> dict[str, Any]:
    actor = require_actor(actor)
    quantity = require_int(quantity, field="quantity", minimum=1, maximum=1000)
    cleaned_name = require_text(name, field="accessory name", max_length=100)
    cleaned_asset = require_code(asset_code, field="asset code")
    with store.transaction():
        status = _status(store, rental_id)
        if status["settled"]:
            raise ConflictError(
                f"rental {rental_id} accessories are already settled",
                code="accessories_settled",
            )
        item = next(
            (
                i
                for i in status["items"]
                if i["asset_code"] == cleaned_asset and i["name"].lower() == cleaned_name.lower()
            ),
            None,
        )
        if item is None:
            raise NotFoundError(
                f"no accessory {cleaned_name!r} defined for asset {cleaned_asset} "
                f"on rental {rental_id}",
                code="accessory_not_defined",
            )
        if action == ISSUED_ACTION:
            if status["rental_status"] != "out":
                raise ConflictError(
                    f"rental {rental_id} is not out; accessories issue at checkout",
                    code="rental_not_out",
                )
            if item["issued"] + quantity > item["expected"]:
                raise ConflictError(
                    f"only {item['expected']} x {item['name']} expected for "
                    f"{cleaned_asset}; {item['issued']} already issued",
                    code="accessory_over_issue",
                )
        elif item["returned"] + quantity > item["issued"]:
            raise ConflictError(
                f"only {item['issued']} x {item['name']} issued for {cleaned_asset}; "
                f"{item['returned']} already returned",
                code="accessory_over_return",
            )
        detail = json.dumps(
            {
                "asset_code": cleaned_asset,
                "name": item["name"],
                "quantity": quantity,
                "missing_charge_cents": item["missing_charge_cents"],
            },
            sort_keys=True,
        )
        store.audit(actor, action, "rental", int(rental_id), detail)
        return _status(store, rental_id)


def issue_accessory(
    store: Store, actor: str, rental_id: int, asset_code: str, name: str, quantity: int = 1
) -> dict[str, Any]:
    """Mark keys/accessories as going out with an out rental."""
    return _move(store, actor, rental_id, asset_code, name, quantity, action=ISSUED_ACTION)


def return_accessory(
    store: Store, actor: str, rental_id: int, asset_code: str, name: str, quantity: int = 1
) -> dict[str, Any]:
    """Mark keys/accessories as back, before or after the rental returns."""
    return _move(store, actor, rental_id, asset_code, name, quantity, action=RETURNED_ACTION)


def settle_accessories(
    store: Store, actor: str, rental_id: int, *, charge_missing: bool = False
) -> dict[str, Any]:
    """Close the checklist after the rental returns.

    With items outstanding and no charge requested this only reports
    the warning and settles nothing, so a late key can still be marked
    returned. With ``charge_missing`` the defined per-item amounts are
    posted once as one ``other`` charge; settling again is refused, so
    the charge can never double.
    """
    actor = require_actor(actor)
    if not isinstance(charge_missing, bool):
        raise ValidationError("charge_missing must be true or false", code="bad_bool")
    with store.transaction():
        status = _status(store, rental_id)
        if status["settled"]:
            raise ConflictError(
                f"rental {rental_id} accessories are already settled",
                code="accessories_settled",
            )
        if status["rental_status"] != "returned":
            raise ConflictError(
                f"rental {rental_id} is still out; settle after it returns",
                code="rental_not_returned",
            )
        if status["outstanding_count"] > 0 and not charge_missing:
            return {**status, "charged_cents": 0, "charge_id": None}
        amount = int(status["potential_charge_cents"])
        charge_id: int | None = None
        if amount > 0:
            missing = [i for i in status["items"] if i["outstanding"] > 0]
            note = "missing accessories: " + ", ".join(
                f"{i['outstanding']} x {i['name']} ({i['asset_code']})" for i in missing
            )
            charge = insert_charge(store, int(rental_id), "other", amount, note)
            charge_id = int(charge["id"])
        detail = json.dumps({"charged_cents": amount, "charge_id": charge_id}, sort_keys=True)
        store.audit(actor, SETTLED_ACTION, "rental", int(rental_id), detail)
        settled = _status(store, rental_id)
        return {**settled, "charge_id": charge_id}
