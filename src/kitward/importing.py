"""Import registry rows from exported CSV or JSON.

Import is deliberately forgiving per row and strict per field: each row
runs in its own savepoint inside one transaction, good rows commit, bad
rows are reported with their 1-based row number, and unknown fields are a
row error rather than silently dropped. The exported ``id`` is accepted
but not reused (the receiving database assigns its own), and an exported
``created_at`` is preserved when it is a valid instant.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from kitward.errors import KitwardError, ValidationError
from kitward.importing_fields import ASSET_STATUSES as _ASSET_STATUSES
from kitward.importing_fields import bounded_int as _bounded_int
from kitward.importing_fields import check_exported_id as _check_exported_id
from kitward.importing_fields import created_at as _created_at
from kitward.importing_fields import flag as _flag
from kitward.importing_fields import money_field as _money_field
from kitward.importing_fields import optional_int as _optional_int
from kitward.importing_fields import required as _required
from kitward.importing_parse import (
    MAX_IMPORT_ROWS,
    looks_like_utf16,
    looks_like_utf32,
    named_binary_file,
    parse_import_rows,
    parse_import_text,
    refuse_empty_row,
    refuse_lost_letters,
)
from kitward.pricing import RateBands
from kitward.store import Store
from kitward.transfer_io import EXPORTABLE
from kitward.validation import cleaned_identifier as _cleaned_identifier
from kitward.validation import optional_text, require_actor, require_code, require_text
from kitward.validation import refuse_hidden_identifier as _refuse_hidden_identifier
from kitward.validation import refuse_nameless_name as _refuse_nameless_name
from kitward.validation import serial_keys as _serial_keys

__all__ = [
    "IMPORTABLE",
    "MAX_IMPORT_ROWS",
    "import_records",
    "looks_like_utf16",
    "looks_like_utf32",
    "named_binary_file",
    "parse_import_rows",
    "parse_import_text",
]

IMPORTABLE: tuple[str, ...] = ("depots", "customers", "categories", "assets")

# Import accepts the exported shape for the registry tables, plus the
# natural decimal alias a clerk writes for each money column
# (``credit_limit`` 300.00 beside ``credit_limit_cents`` 30000).
_MONEY_ALIASES: dict[str, tuple[str, ...]] = {
    "depots": (),
    "customers": ("credit_limit",),
    "categories": (),
    "assets": ("daily_rate", "deposit", "replacement", "replacement_value"),
}
_IMPORT_FIELDS: dict[str, tuple[str, ...]] = {
    table: EXPORTABLE[table] + _MONEY_ALIASES[table] for table in IMPORTABLE
}

_EXISTING_CODES: dict[str, str] = {
    "depots": "SELECT code FROM depots",
    "customers": "SELECT code FROM customers",
    "categories": "SELECT code FROM categories",
    "assets": "SELECT code FROM assets",
}


def import_records(
    store: Store,
    actor: str,
    table: str,
    records: list[dict[str, Any]],
    *,
    row_numbers: list[int] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Import registry rows, committing good rows and reporting bad ones.

    Only depots, customers, categories and assets are importable; assets
    name their category and depot by ``category_code`` and ``depot_code``,
    which must already exist. Every row is validated with the same rules
    as the domain (codes, non-negative cents, required text), runs in its
    own savepoint, and either commits with an audit entry or appears in
    ``errors`` with its row number, a stable code and a message.
    ``row_numbers`` carries the spreadsheet numbers from
    :func:`parse_import_rows` so a reported row is the row in the
    file; without it rows count from 1. Duplicate codes, whether
    against the database or an earlier row in the same file, are row
    errors — including a code that differs from an existing one
    only by letter case, which would otherwise land as a second
    customer beside the first. An asset serial already carried by
    another asset (again, case aside) is a row error too; an empty
    serial is no serial and never collides. A code or serial
    carrying an invisible character (a zero-width space inside
    ``SN9-001``), a look-alike space (a non-breaking space in
    the same place), a Cyrillic or Greek letter that looks like
    a Latin letter or digit (a Cyrillic capital O, U+041E,
    inside ``SN11-001``), or repeated ordinary spaces is refused
    naming the character, so it cannot register the same plate
    twice, and a serial stored with one before that refusal
    still collides with its clean spelling.
    A name made only of invisible characters, or with no letter
    or digit at all (Arabic vowel marks alone, tatweel strokes
    alone), is refused as missing, naming what it is made of,
    rather than landing as a customer who shows as nobody. ``dry_run`` runs the
    same checks and writes nothing.
    """
    actor = require_actor(actor)
    if not isinstance(table, str) or table not in IMPORTABLE:
        # The rejected value is not rendered: it may be an integer with
        # thousands of digits, and formatting it must not crash the refusal.
        raise ValidationError(
            f"table cannot be imported; allowed: {', '.join(IMPORTABLE)}",
            code="not_importable",
        )
    if not isinstance(records, list):
        raise ValidationError("records must be a list of objects", code="bad_import")
    if len(records) > MAX_IMPORT_ROWS:
        raise ValidationError(f"import has more than {MAX_IMPORT_ROWS} rows", code="too_many_rows")

    if row_numbers is not None and len(row_numbers) != len(records):
        raise ValidationError("row_numbers must match records", code="bad_import")
    numbers = row_numbers if row_numbers is not None else list(range(1, len(records) + 1))
    imported = 0
    errors: list[dict[str, Any]] = []
    with store.transaction() as conn:
        if dry_run:
            conn.execute("SAVEPOINT import_dry_run")
        # Codes are matched case-insensitively, keeping the spelling
        # already stored so the refusal can name both.
        existing_codes = {
            str(row[0]).casefold(): str(row[0]) for row in conn.execute(_EXISTING_CODES[table])
        }
        existing_serials: dict[str, tuple[str, str]] = {}
        if table == "assets":
            for asset_code, serial in conn.execute(
                "SELECT code, serial FROM assets WHERE serial <> ''"
            ):
                for key in _serial_keys(str(serial)):
                    existing_serials.setdefault(key, (str(serial), str(asset_code)))
        category_ids = {
            str(row[1]): int(row[0]) for row in conn.execute("SELECT id, code FROM categories")
        }
        depot_ids = {
            str(row[1]): int(row[0]) for row in conn.execute("SELECT id, code FROM depots")
        }
        for row_number, record in zip(numbers, records, strict=True):
            conn.execute("SAVEPOINT import_row")
            try:
                if not isinstance(record, dict):
                    raise ValidationError("row must be an object", code="bad_row")
                code, new_id, serial = _import_row(
                    store,
                    actor,
                    table,
                    record,
                    existing_codes=existing_codes,
                    existing_serials=existing_serials,
                    category_ids=category_ids,
                    depot_ids=depot_ids,
                )
            except KitwardError as exc:
                conn.execute("ROLLBACK TO import_row")
                conn.execute("RELEASE import_row")
                errors.append({"row": row_number, "code": exc.code, "message": exc.message})
            except sqlite3.IntegrityError as exc:
                conn.execute("ROLLBACK TO import_row")
                conn.execute("RELEASE import_row")
                errors.append({"row": row_number, "code": "duplicate_code", "message": str(exc)})
            else:
                conn.execute("RELEASE import_row")
                existing_codes[code.casefold()] = code
                if serial:
                    for key in _serial_keys(serial):
                        existing_serials.setdefault(key, (serial, code))
                if table == "categories":
                    category_ids[code] = new_id
                if table == "depots":
                    depot_ids[code] = new_id
                imported += 1
        if dry_run:
            conn.execute("ROLLBACK TO import_dry_run")
            conn.execute("RELEASE import_dry_run")
    result: dict[str, Any] = {"imported": imported, "errors": errors}
    if not records:
        # A header-only file is not a successful import of nothing:
        # say so, so the clerk checks the file they meant to send.
        result["warnings"] = ["nothing imported: the file has no data rows"]
    return result


def _import_row(
    store: Store,
    actor: str,
    table: str,
    record: dict[str, Any],
    *,
    existing_codes: dict[str, str],
    existing_serials: dict[str, tuple[str, str]],
    category_ids: dict[str, int],
    depot_ids: dict[str, int],
) -> tuple[str, int, str]:
    refuse_empty_row(record)
    refuse_lost_letters(record)
    unknown = [key for key in record if key not in _IMPORT_FIELDS[table]]
    if unknown:
        # Field names are only rendered when they are short text; a
        # non-text key or a huge name must not crash or flood the report.
        names = sorted(key for key in unknown if isinstance(key, str) and len(key) <= 64)
        detail = f": {', '.join(names)}" if names else ""
        raise ValidationError(
            f"{table} import row has unknown fields{detail}", code="unknown_field"
        )
    _check_exported_id(record)
    raw_code = _required(record, "code")
    _refuse_hidden_identifier(raw_code, field="code", code="bad_code")
    code = require_code(raw_code)
    stored_code = existing_codes.get(code.casefold())
    if stored_code is not None:
        if stored_code != code:
            raise ValidationError(
                f"{table[:-1]} code {code!r} already exists as {stored_code!r}; "
                "codes that differ only by letter case are the same code",
                code="duplicate_code",
            )
        raise ValidationError(f"{table[:-1]} code {code!r} already exists", code="duplicate_code")
    raw_name = _required(record, "name")
    _refuse_nameless_name(raw_name)
    name = require_text(raw_name, field="name")
    created_at = _created_at(record)
    serial = ""
    conn = store.connection
    if table == "depots":
        cursor = conn.execute(
            "INSERT INTO depots(code, name, address, active, created_at) VALUES (?, ?, ?, ?, ?)",
            (
                code,
                name,
                optional_text(record.get("address"), field="address"),
                _flag(record.get("active"), field="active", default=True),
                created_at,
            ),
        )
        entity = "depot"
    elif table == "customers":
        cursor = conn.execute(
            "INSERT INTO customers(code, name, contact, credit_limit_cents, blocked, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                code,
                name,
                optional_text(record.get("contact"), field="contact"),
                _money_field(record, "credit_limit_cents", "credit_limit", required_field=True),
                _flag(record.get("blocked"), field="blocked", default=False),
                created_at,
            ),
        )
        entity = "customer"
    elif table == "categories":
        cursor = conn.execute(
            "INSERT INTO categories(code, name, created_at) VALUES (?, ?, ?)",
            (code, name, created_at),
        )
        entity = "category"
    else:
        raw_category = _required(record, "category_code")
        _refuse_hidden_identifier(raw_category, field="category_code", code="bad_code")
        category_code = require_code(raw_category, field="category_code")
        raw_depot = _required(record, "depot_code")
        _refuse_hidden_identifier(raw_depot, field="depot_code", code="bad_code")
        depot_code = require_code(raw_depot, field="depot_code")
        if category_code not in category_ids:
            raise ValidationError(
                f"no category with code {category_code!r}", code="unknown_category"
            )
        if depot_code not in depot_ids:
            raise ValidationError(f"no depot with code {depot_code!r}", code="unknown_depot")
        interval = record.get("service_interval_hours")
        if interval == "":
            interval = None
        # Only a missing status defaults; a present falsy value such
        # as 0 or False is a bad choice, not a silent "available".
        status = record.get("status")
        if status is None or status == "":
            status = "available"
        if status not in _ASSET_STATUSES:
            # The rejected value is not rendered: it may hold an integer
            # with thousands of digits.
            raise ValidationError(
                f"status must be one of {', '.join(_ASSET_STATUSES)}",
                code="bad_choice",
            )
        meter_hours = _bounded_int(
            _optional_int(record, "meter_hours"), field="meter_hours", minimum=0
        )
        last_service_meter = _bounded_int(
            _optional_int(record, "last_service_meter"),
            field="last_service_meter",
            minimum=0,
        )
        if last_service_meter > meter_hours:
            # The meter only advances and servicing records the reading
            # at service time, so a last-service reading ahead of the
            # meter is inconsistent state, not a serviced asset.
            raise ValidationError(
                "last_service_meter must not exceed meter_hours", code="bad_meter"
            )
        # The serial cap matches the registry, so import cannot
        # create an asset the registry itself would refuse.
        serial = optional_text(record.get("serial"), field="serial", max_length=120)
        _refuse_hidden_identifier(serial, field="serial", code="bad_serial")
        daily_rate_cents = _money_field(
            record, "daily_rate_cents", "daily_rate", required_field=True
        )
        deposit_cents = _money_field(record, "deposit_cents", "deposit", required_field=True)
        replacement_cents = _money_field(
            record,
            "replacement_cents",
            "replacement",
            "replacement_value",
            required_field=True,
        )
        interval_hours = (
            None
            if interval is None
            else _bounded_int(interval, field="service_interval_hours", minimum=1)
        )
        # Optional short-hire bands: absent or exported null means plain
        # daily; a present band is validated exactly as the registry does.

        def _band_money(cents_field: str, alias: str) -> int | None:
            # Export writes an absent band as an empty CSV cell, so an
            # empty string is absent too, not a missing amount.
            if record.get(cents_field) in (None, "") and record.get(alias) in (None, ""):
                return None
            return _money_field(record, cents_field, alias)

        bands = RateBands(
            hourly_rate_cents=_band_money("hourly_rate_cents", "hourly_rate"),
            half_day_rate_cents=_band_money("half_day_rate_cents", "half_day_rate"),
            minimum_hours=(
                None
                if record.get("minimum_hours") in (None, "")
                else _bounded_int(
                    _optional_int(record, "minimum_hours"),
                    field="minimum_hours",
                    minimum=1,
                )
            ),
        )
        for band in (bands.hourly_rate_cents, bands.half_day_rate_cents):
            if band is not None and band > daily_rate_cents:
                raise ValidationError(
                    "hourly/half-day rate must not exceed the daily rate",
                    code="bad_rate_band",
                )
        if serial:
            carried = existing_serials.get(_cleaned_identifier(serial).casefold())
            if carried is not None:
                stored_serial, owner_code = carried
                raise ValidationError(
                    f"serial {serial!r} already belongs to asset {owner_code!r} "
                    f"(stored as {stored_serial!r}); one serial is one machine — "
                    "check the plate, or leave the serial empty if it is unknown",
                    code="duplicate_serial",
                )
        cursor = conn.execute(
            "INSERT INTO assets(code, name, category_id, depot_id, serial, "
            "daily_rate_cents, deposit_cents, replacement_cents, meter_hours, "
            "service_interval_hours, last_service_meter, status, created_at, "
            "hourly_rate_cents, half_day_rate_cents, minimum_hours) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                code,
                name,
                category_ids[category_code],
                depot_ids[depot_code],
                serial,
                daily_rate_cents,
                deposit_cents,
                replacement_cents,
                meter_hours,
                interval_hours,
                last_service_meter,
                status,
                created_at,
                bands.hourly_rate_cents,
                bands.half_day_rate_cents,
                bands.minimum_hours,
            ),
        )
        entity = "asset"
    new_id = int(cursor.lastrowid or 0)
    store.audit(actor, "import", entity, new_id, f"imported {code}")
    return code, new_id, serial
