"""Registry of the things a rental operation owns.

Depots hold assets, categories classify them and kits bundle assets that
travel together; the customers who rent them live in
:mod:`kitward.customers`. Every record is addressed by a short
human code that is unique within its kind; codes are never reused or
renamed, so a code printed on a label or quoted on an old invoice always
resolves to the same record.

Mutations run inside one write transaction together with their audit row:
either both land or neither does. Reads return plain dicts. Asset dicts
carry ``category_code`` and ``depot_code`` alongside the foreign keys so
callers rarely need a second lookup; kit dicts carry ``asset_codes``.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_report_support import asset_row
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.money import require_cents
from kitward.pricing import RateBands
from kitward.registry_places import (
    add_category,
    add_depot,
    get_category,
    get_depot,
    list_categories,
    list_depots,
    set_depot_active,
)
from kitward.registry_places import category_row as _category_row
from kitward.registry_places import check_duplicate as _check_duplicate
from kitward.registry_places import depot_row as _depot_row
from kitward.registry_places import now as _now
from kitward.registry_places import require_bool as _require_bool
from kitward.store import Store
from kitward.validation import (
    cleaned_identifier,
    optional_text,
    refuse_hidden_identifier,
    refuse_nameless_name,
    require_actor,
    require_choice,
    require_code,
    require_int,
    require_text,
    serial_keys,
)

__all__ = [
    "ASSET_STATUSES",
    "_check_duplicate",
    "_now",
    "_require_bool",
    "add_asset",
    "add_category",
    "add_depot",
    "create_kit",
    "get_asset",
    "get_category",
    "get_depot",
    "get_kit",
    "list_assets",
    "list_categories",
    "list_depots",
    "list_kits",
    "set_asset_status",
    "set_depot_active",
    "update_asset_meter",
]

ASSET_STATUSES: tuple[str, ...] = ("available", "maintenance", "retired", "lost")

# The lifecycle of an asset. Retirement is terminal: a retired asset stays
# on the books for history but can never come back. A lost asset may be
# found again, but it cannot be retired or serviced while it is missing.
_ASSET_TRANSITIONS: dict[str, frozenset[str]] = {
    "available": frozenset({"maintenance", "retired", "lost"}),
    "maintenance": frozenset({"available", "retired"}),
    "retired": frozenset(),
    "lost": frozenset({"available"}),
}

_ASSET_SELECT = (
    "SELECT assets.*, categories.code AS category_code, depots.code AS depot_code "
    "FROM assets "
    "JOIN categories ON categories.id = assets.category_id "
    "JOIN depots ON depots.id = assets.depot_id"
)


def _asset_row(store: Store, code: str) -> dict[str, Any]:
    return asset_row(store, code, _ASSET_SELECT + " WHERE assets.code = ?", field="asset code")


def _kit_dict(store: Store, row: dict[str, Any]) -> dict[str, Any]:
    items = store.fetch_all(
        "SELECT assets.code AS code FROM kit_items "
        "JOIN assets ON assets.id = kit_items.asset_id "
        "WHERE kit_items.kit_id = ? ORDER BY assets.code",
        (row["id"],),
    )
    return {**row, "asset_codes": [item["code"] for item in items]}


# --------------------------------------------------------------------------
# Assets
# --------------------------------------------------------------------------


def add_asset(
    store: Store,
    actor: str,
    code: str,
    name: str,
    category_code: str,
    depot_code: str,
    daily_rate_cents: int,
    deposit_cents: int,
    replacement_cents: int,
    serial: str = "",
    meter_hours: int = 0,
    service_interval_hours: int | None = None,
    hourly_rate_cents: int | None = None,
    half_day_rate_cents: int | None = None,
    minimum_hours: int | None = None,
) -> dict[str, Any]:
    """Register an asset at a depot. It starts available for rental.

    The opening meter reading doubles as the last-service reading: a used
    machine joining the fleet is assumed freshly serviced unless its meter
    is later advanced past the service interval. Optional short-hire rate
    bands (hourly, half-day, minimum hours) price part-day hires below
    the daily rate; unset bands keep plain daily pricing, and a band
    above the daily rate is refused as a likely typo.
    """
    actor = require_actor(actor)
    cleaned_code = require_code(code, field="asset code")
    # Manual entry shares the import name and serial checks: a name
    # with no letter or digit, or a serial carrying a hidden
    # character, a look-alike or repeated spaces, is refused by
    # name here exactly as an imported row is.
    refuse_nameless_name(name, field="asset name")
    cleaned_name = require_text(name, field="asset name")
    cleaned_serial = optional_text(serial, field="asset serial", max_length=120)
    refuse_hidden_identifier(cleaned_serial, field="serial", code="bad_serial")
    rate = require_cents(daily_rate_cents, field="daily rate", minimum=0)
    deposit = require_cents(deposit_cents, field="deposit", minimum=0)
    replacement = require_cents(replacement_cents, field="replacement value", minimum=0)
    meter = require_int(meter_hours, field="meter hours", minimum=0)
    interval = (
        None
        if service_interval_hours is None
        else require_int(service_interval_hours, field="service interval hours", minimum=1)
    )
    bands = RateBands(
        hourly_rate_cents=hourly_rate_cents,
        half_day_rate_cents=half_day_rate_cents,
        minimum_hours=minimum_hours,
    )
    for field, band in (
        ("hourly rate", bands.hourly_rate_cents),
        ("half-day rate", bands.half_day_rate_cents),
    ):
        if band is not None and band > rate:
            raise ValidationError(
                f"{field} must not exceed the daily rate; a short-hire band "
                "above the day price is a likely typo",
                code="bad_rate_band",
            )
    with store.transaction() as conn:
        category = _category_row(store, category_code)
        depot = _depot_row(store, depot_code)
        _check_duplicate(store, "SELECT id FROM assets WHERE code = ?", cleaned_code, "asset")
        if cleaned_serial:
            # One serial is one machine, case aside, as on import; a
            # serial stored with a hidden character before that
            # refusal still collides with its clean spelling.
            wanted = cleaned_identifier(cleaned_serial).casefold()
            for owner_code, stored_serial in conn.execute(
                "SELECT code, serial FROM assets WHERE serial <> ''"
            ):
                if wanted in serial_keys(str(stored_serial)):
                    raise ConflictError(
                        f"serial {cleaned_serial!r} already belongs to asset "
                        f"{owner_code!r} (stored as {stored_serial!r}); one serial "
                        "is one machine — check the plate, or leave the serial "
                        "empty if it is unknown",
                        code="duplicate_serial",
                    )
        cursor = conn.execute(
            "INSERT INTO assets(code, name, category_id, depot_id, serial, "
            "daily_rate_cents, deposit_cents, replacement_cents, meter_hours, "
            "service_interval_hours, last_service_meter, status, created_at, "
            "hourly_rate_cents, half_day_rate_cents, minimum_hours) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'available', ?, ?, ?, ?)",
            (
                cleaned_code,
                cleaned_name,
                category["id"],
                depot["id"],
                cleaned_serial,
                rate,
                deposit,
                replacement,
                meter,
                interval,
                meter,
                _now(),
                bands.hourly_rate_cents,
                bands.half_day_rate_cents,
                bands.minimum_hours,
            ),
        )
        store.audit(
            actor,
            "asset.create",
            "asset",
            cursor.lastrowid,
            f"{cleaned_code} at {depot['code']}",
        )
        return _asset_row(store, cleaned_code)


def get_asset(store: Store, code: str) -> dict[str, Any]:
    return _asset_row(store, code)


def list_assets(
    store: Store,
    depot_code: str | None = None,
    category_code: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """Assets ordered by code, optionally narrowed by depot, category, status.

    A depot or category filter naming a record that does not exist is an
    error rather than an empty list, so a mistyped code cannot masquerade
    as an empty depot.
    """
    clauses: list[str] = []
    params: list[Any] = []
    if depot_code is not None:
        depot = _depot_row(store, depot_code)
        clauses.append("assets.depot_id = ?")
        params.append(depot["id"])
    if category_code is not None:
        category = _category_row(store, category_code)
        clauses.append("assets.category_id = ?")
        params.append(category["id"])
    if status is not None:
        wanted = require_choice(status, ASSET_STATUSES, field="asset status")
        clauses.append("assets.status = ?")
        params.append(wanted)
    sql = _ASSET_SELECT
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY assets.code"
    return store.fetch_all(sql, tuple(params))


def set_asset_status(store: Store, actor: str, code: str, status: str) -> dict[str, Any]:
    """Move an asset through its lifecycle; illegal moves raise StateError."""
    actor = require_actor(actor)
    wanted = require_choice(status, ASSET_STATUSES, field="asset status")
    with store.transaction() as conn:
        asset = _asset_row(store, code)
        current = str(asset["status"])
        if wanted not in _ASSET_TRANSITIONS[current]:
            raise StateError(
                f"asset {asset['code']!r} cannot go from {current} to {wanted}",
                code="bad_transition",
            )
        conn.execute("UPDATE assets SET status = ? WHERE id = ?", (wanted, asset["id"]))
        store.audit(
            actor,
            "asset.status",
            "asset",
            int(asset["id"]),
            f"{asset['code']}: {current} -> {wanted}",
        )
        return _asset_row(store, str(asset["code"]))


def update_asset_meter(store: Store, actor: str, code: str, meter_hours: int) -> dict[str, Any]:
    """Record a meter reading. Readings never go backwards."""
    actor = require_actor(actor)
    reading = require_int(meter_hours, field="meter hours", minimum=0)
    with store.transaction() as conn:
        asset = _asset_row(store, code)
        current = int(asset["meter_hours"])
        if reading < current:
            raise ValidationError(
                f"meter for asset {asset['code']!r} already reads {current} hours, got {reading}",
                code="meter_backwards",
            )
        conn.execute("UPDATE assets SET meter_hours = ? WHERE id = ?", (reading, asset["id"]))
        store.audit(
            actor,
            "asset.meter",
            "asset",
            int(asset["id"]),
            f"{asset['code']}: {current} -> {reading} hours",
        )
        return _asset_row(store, str(asset["code"]))


# --------------------------------------------------------------------------
# Kits
# --------------------------------------------------------------------------


def create_kit(
    store: Store, actor: str, code: str, name: str, asset_codes: list[str]
) -> dict[str, Any]:
    """Bundle existing assets into a kit that is booked as one unit."""
    actor = require_actor(actor)
    cleaned_code = require_code(code, field="kit code")
    cleaned_name = require_text(name, field="kit name")
    if isinstance(asset_codes, str) or not isinstance(asset_codes, (list, tuple)):
        raise ValidationError("kit assets must be a list of asset codes", code="bad_kit_items")
    cleaned_assets = [require_code(item, field="asset code") for item in asset_codes]
    if not cleaned_assets:
        raise ValidationError("a kit needs at least one asset", code="empty_kit")
    if len(set(cleaned_assets)) != len(cleaned_assets):
        raise ValidationError("a kit cannot contain the same asset twice", code="duplicate_asset")
    with store.transaction() as conn:
        _check_duplicate(store, "SELECT id FROM kits WHERE code = ?", cleaned_code, "kit")
        assets = [_asset_row(store, item) for item in cleaned_assets]
        cursor = conn.execute(
            "INSERT INTO kits(code, name, created_at) VALUES (?, ?, ?)",
            (cleaned_code, cleaned_name, _now()),
        )
        kit_id = cursor.lastrowid
        for asset in assets:
            conn.execute(
                "INSERT INTO kit_items(kit_id, asset_id) VALUES (?, ?)",
                (kit_id, asset["id"]),
            )
        store.audit(
            actor,
            "kit.create",
            "kit",
            kit_id,
            f"{cleaned_code}: {', '.join(sorted(cleaned_assets))}",
        )
        return get_kit(store, cleaned_code)


def get_kit(store: Store, code: str) -> dict[str, Any]:
    cleaned = require_code(code, field="kit code")
    row = store.fetch_one("SELECT * FROM kits WHERE code = ?", (cleaned,))
    if row is None:
        raise NotFoundError(f"no kit with code {cleaned!r}", code="kit_not_found")
    return _kit_dict(store, row)


def list_kits(store: Store) -> list[dict[str, Any]]:
    """Kits ordered by code, each with its ``asset_codes``."""
    rows = store.fetch_all("SELECT * FROM kits ORDER BY code")
    return [_kit_dict(store, row) for row in rows]
