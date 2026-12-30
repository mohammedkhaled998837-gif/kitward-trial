"""Import the day's bookings from an ordinary spreadsheet file.

The rental counter arrives with a CSV export, not database columns:
``customer_code,asset_code,starts_on,ends_on`` with dates in the
clerk's own format when they say which one it is. The days are shop
days, read in the configured shop timezone exactly as the screen's
create/move forms read them, so an imported booking starts at shop
midnight; with no shop setup yet (command-line-only use) the days
read as UTC days, as they always have. Every row goes
through the real reservation services, so pricing and deposits come
from the asset, confirmation re-checks overlap, and a bad row is
reported with its spreadsheet row number (the header is row 1) while
the good rows around it still land. A row that repeats a booking
already on the books is reported and skipped, never double-booked,
so fixing the file and importing it again is safe.
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kitward import bookings
from kitward.errors import KitwardError, ValidationError
from kitward.importing_parse import MAX_IMPORT_ROWS, refuse_empty_row, refuse_lost_letters
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_actor, require_code

__all__ = ["import_bookings_csv"]

_COLUMNS = ("customer_code", "asset_code", "starts_on", "ends_on")
UTC = timezone.utc


def _parse_day(text: str, field: str, date_format: str | None) -> date:
    cleaned = text.strip()
    if not cleaned:
        raise ValidationError(f"{field} is required", code="missing_field")
    try:
        if date_format is None:
            return date.fromisoformat(cleaned)
        return datetime.strptime(cleaned, date_format).date()
    except ValueError:
        expected = date_format or "YYYY-MM-DD"
        raise ValidationError(
            f"{field} {cleaned!r} is not a date in the format {expected}",
            code="bad_date",
        ) from None


def _shop_zone(store: Store) -> tzinfo:
    """The configured shop timezone the file's days are read in.

    Setup lives in ``shop_settings`` (written by the screen, which
    validates the IANA name); until it exists there is no shop time
    to read days in, so command-line-only days stay UTC days. A
    stored name that no longer resolves is refused by name rather
    than silently read as some other zone.
    """
    row = store.fetch_one("SELECT timezone FROM shop_settings WHERE id = 1")
    if row is None:
        return UTC
    name = str(row["timezone"]).strip()
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise ValidationError(
            f"configured shop timezone {name!r} is not a known timezone; "
            "fix the shop setup before importing bookings",
            code="bad_timezone",
        ) from None


def _check_date_format(date_format: str | None) -> None:
    if date_format is None:
        return
    if not isinstance(date_format, str) or "%Y" not in date_format:
        # A format without a year would invent one; the clerk chooses
        # the format, so it must say the whole date.
        raise ValidationError(
            "date format must include the year, for example %d/%m/%Y",
            code="bad_date_format",
        )


def _read_rows(text: str) -> list[tuple[int, dict[str, str]]]:
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("bookings file is empty", code="bad_import")
    text = text.removeprefix("\ufeff")
    first_line = text.splitlines()[0] if text.splitlines() else ""
    # Excel in many locales exports semicolons; the header says which.
    delimiter = ";" if first_line.count(";") > first_line.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter, restval="")
    rows: list[tuple[int, dict[str, str]]] = []
    try:
        header = reader.fieldnames
        if not header:
            raise ValidationError("bookings file needs a header row", code="bad_import")
        names = [name.strip() for name in header]
        missing = [column for column in _COLUMNS if column not in names]
        if missing:
            raise ValidationError(
                f"bookings file is missing column(s): {', '.join(missing)}; "
                f"expected {', '.join(_COLUMNS)}",
                code="bad_import",
            )
        unknown = [name for name in names if name not in _COLUMNS]
        if unknown:
            raise ValidationError(
                f"bookings file has unknown column(s): {', '.join(unknown)}",
                code="bad_import",
            )
        if len(set(names)) != len(names):
            raise ValidationError("bookings header has duplicate columns", code="bad_import")
        for raw in reader:
            # line_num is the physical spreadsheet line just read, so
            # blank lines still count towards the row a clerk fixes.
            row_number = reader.line_num
            if None in raw:
                rows.append((row_number, {"__wide__": "1"}))
                continue
            record = {
                name: (value.strip() if isinstance(value, str) else "")
                for name, value in zip(names, (raw[key] for key in header), strict=True)
            }
            if len(rows) >= MAX_IMPORT_ROWS:
                raise ValidationError(
                    f"import has more than {MAX_IMPORT_ROWS} rows", code="too_many_rows"
                )
            rows.append((row_number, record))
    except csv.Error as exc:
        raise ValidationError(f"bookings file is not valid CSV: {exc}", code="bad_import") from exc
    return rows


def _book_one(
    store: Store,
    actor: str,
    record: dict[str, str],
    date_format: str | None,
    zone: tzinfo,
    seen: set[tuple[str, str, str, str]],
) -> dict[str, Any]:
    if "__wide__" in record:
        raise ValidationError("row has more values than the header", code="bad_row")
    refuse_empty_row(record)
    refuse_lost_letters(record)
    customer_code = require_code(record.get("customer_code", ""), field="customer_code")
    asset_code = require_code(record.get("asset_code", ""), field="asset_code")
    starts = _parse_day(record.get("starts_on", ""), "starts_on", date_format)
    ends = _parse_day(record.get("ends_on", ""), "ends_on", date_format)
    if ends <= starts:
        raise ValidationError("ends_on must be after starts_on", code="bad_window")
    starts_at = datetime.combine(starts, time.min, tzinfo=zone)
    # ends_on is the return-by day, inclusive: the asset is blocked
    # through that whole day and due back by its end, while hire is
    # charged for the days between the two dates (27th to 29th is
    # two days, returned any time on the 29th).
    ends_at = datetime.combine(ends + timedelta(days=1), time.min, tzinfo=zone)
    key = (customer_code, asset_code, format_instant(starts_at), format_instant(ends_at))
    if key in seen:
        raise ValidationError(
            f"booking for {customer_code} / {asset_code} on those dates appears twice in the file",
            code="duplicate_booking",
        )
    if store.fetch_one("SELECT id FROM customers WHERE code = ?", (customer_code,)) is None:
        raise ValidationError(f"no customer with code {customer_code!r}", code="unknown_customer")
    if store.fetch_one("SELECT id FROM assets WHERE code = ?", (asset_code,)) is None:
        raise ValidationError(f"no asset with code {asset_code!r}", code="unknown_asset")
    existing = store.fetch_one(
        "SELECT r.id FROM reservations AS r "
        "JOIN customers AS c ON c.id = r.customer_id "
        "JOIN reservation_lines AS rl ON rl.reservation_id = r.id "
        "JOIN assets AS a ON a.id = rl.asset_id "
        "WHERE c.code = ? AND a.code = ? AND r.starts_at = ? AND r.ends_at = ? "
        "AND r.status IN ('draft', 'confirmed', 'fulfilled')",
        key,
    )
    if existing is not None:
        raise ValidationError(
            f"booking for {customer_code} / {asset_code} on those dates "
            f"already exists as reservation {existing['id']}",
            code="duplicate_booking",
        )
    # One nested transaction per row: if confirmation finds a clash,
    # the draft created a moment earlier rolls back with it.
    with store.transaction():
        created = bookings.create_reservation(
            store,
            actor,
            customer_code,
            starts_at,
            ends_at,
            asset_codes=[asset_code],
            quoted_days=(ends - starts).days,
        )
        confirmed = bookings.confirm_reservation(store, actor, int(created["id"]))
    seen.add(key)
    return {
        "reservation_id": int(confirmed["id"]),
        "customer_code": customer_code,
        "asset_code": asset_code,
        "starts_on": starts.isoformat(),
        "ends_on": ends.isoformat(),
        "quoted_cents": int(confirmed["quoted_cents"]),
        "deposit_cents": int(confirmed["deposit_cents"]),
        "status": confirmed["status"],
    }


def import_bookings_csv(
    store: Store,
    actor: str,
    text: str,
    *,
    date_format: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Book every good row of a bookings CSV; report the rest by row.

    Dates are ISO ``YYYY-MM-DD`` unless ``date_format`` names the
    clerk's own format (for example ``%d/%m/%Y``); a format is never
    guessed. The days are shop days in the configured shop timezone
    (UTC days until the shop is set up), matching the screen.
    ``dry_run`` runs the same checks, overlap included, and
    writes nothing. Returns ``booked``, ``skipped``, ``errors`` (each
    with its spreadsheet ``row``), ``bookings`` and ``dry_run``.
    """
    actor = require_actor(actor)
    _check_date_format(date_format)
    zone = _shop_zone(store)
    rows = _read_rows(text)
    booked: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    with store.transaction() as conn:
        if dry_run:
            conn.execute("SAVEPOINT bookings_import_dry_run")
        for row_number, record in rows:
            try:
                booked.append(_book_one(store, actor, record, date_format, zone, seen))
            except KitwardError as exc:
                errors.append({"row": row_number, "code": exc.code, "message": exc.message})
        if dry_run:
            conn.execute("ROLLBACK TO bookings_import_dry_run")
            conn.execute("RELEASE bookings_import_dry_run")
    result: dict[str, Any] = {
        "booked": len(booked),
        "skipped": len(errors),
        "errors": errors,
        "bookings": booked,
        "dry_run": dry_run,
    }
    if not rows:
        result["warnings"] = ["nothing imported: the file has no data rows"]
    return result
