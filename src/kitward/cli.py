"""Command-line interface: parse, call one domain function, format.

No business rules live here. Exit codes follow kitward.errors: 0 answered,
1 negative or partial answer, 2 unusable input or environment. Domain
command dispatch lives in kitward.cli_commands; this module owns the
entry point, shared helpers, and infrastructure commands.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from kitward import (
    backup,
    bookings_import,
    doctor,
    importing,
    observability,
    operators,
    pricing,
    transfer_io,
)
from kitward.cli_commands import (
    dispatch_accessory,
    dispatch_cash_drawer,
    dispatch_claim,
    dispatch_consumable,
    dispatch_contract_rate,
    dispatch_credit_control,
    dispatch_customer_group,
    dispatch_customer_tier,
    dispatch_delivery,
    dispatch_deposit_plan,
    dispatch_depot_hours,
    dispatch_discount_code,
    dispatch_disposal,
    dispatch_document,
    dispatch_fuel,
    dispatch_handover,
    dispatch_insurance,
    dispatch_insurance_claim,
    dispatch_invoice,
    dispatch_label,
    dispatch_lost_property,
    dispatch_meter,
    dispatch_operator,
    dispatch_payment_plan,
    dispatch_payment_reminder,
    dispatch_photo,
    dispatch_procurement,
    dispatch_quote_followup,
    dispatch_rate_card,
    dispatch_registry,
    dispatch_rental,
    dispatch_report,
    dispatch_reservation,
    dispatch_retention,
    dispatch_seasonal,
    dispatch_service_plan,
    dispatch_stocktake,
    dispatch_survey,
    dispatch_turnaround,
    dispatch_upkeep,
    dispatch_waitlist,
    dispatch_warranty_claim,
)
from kitward.cli_dispatch_report_support import json_file
from kitward.cli_parser import build_parser
from kitward.errors import KitwardError, ValidationError
from kitward.render import render_csv, render_json, render_table, render_text
from kitward.scoped_trend_support import UTC as UTC
from kitward.store import Store


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _read_import_file(source: Path, kind: str) -> str:
    """Read an import file as UTF-8, naming the encoding when it is not.

    A spreadsheet saved in a legacy encoding (Windows-1256 for an
    Arabic export, say) is an ordinary clerk file, not a crash: the
    refusal says what to re-save it as, and nothing is imported.
    UTF-16 (Excel's "Unicode text") and UTF-32 are named as
    themselves, mark or no mark, instead of failing later as
    unknown single-letter fields.
    """
    try:
        raw = source.read_bytes()
    except OSError as exc:
        raise ValidationError(f"cannot read {kind} file {source}: {exc}", code="bad_file") from exc
    # A spreadsheet, PDF or legacy .xls sent by mistake is named
    # as what it is, not as an encoding problem.
    named = importing.named_binary_file(raw)
    if named is not None:
        raise ValidationError(
            f"{kind} file {source} is {named}, not CSV or JSON "
            "text; export the data as CSV and import it again; "
            "nothing was imported",
            code="bad_file",
        )
    for label, looks_like in (
        ("UTF-32", importing.looks_like_utf32),
        ("UTF-16", importing.looks_like_utf16),
    ):
        if looks_like(raw):
            raise ValidationError(
                f"{kind} file {source} looks like {label} text; re-save it as "
                "UTF-8 and import it again; nothing was imported",
                code="bad_encoding",
            )
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValidationError(
            f"{kind} file {source} is not UTF-8 text; if it was saved in another "
            "encoding such as Windows-1256, re-save it as UTF-8 and import it again; "
            "nothing was imported",
            code="bad_encoding",
        ) from None


def _json_list_file(path: str) -> list[Any]:
    result: list[Any] = json_file(path, list)
    return result


_WEEKDAY_NUMBERS = {
    "mon": 0,
    "monday": 0,
    "tue": 1,
    "tuesday": 1,
    "wed": 2,
    "wednesday": 2,
    "thu": 3,
    "thursday": 3,
    "fri": 4,
    "friday": 4,
    "sat": 5,
    "saturday": 5,
    "sun": 6,
    "sunday": 6,
}


def _weekend_days(text: str | None) -> tuple[int, ...] | None:
    if text is None:
        return None
    days: list[int] = []
    for part in text.split(","):
        name = part.strip().lower()
        if name not in _WEEKDAY_NUMBERS:
            raise ValidationError(
                f"--weekend-days {part.strip()!r} is not a weekday name such as fri or sat",
                code="bad_pricing_rule",
            )
        days.append(_WEEKDAY_NUMBERS[name])
    return tuple(days)


def _pricing_rule(args: argparse.Namespace) -> pricing.PricingRule | None:
    if all(
        value is None
        for value in (
            args.weekend_uplift_percent,
            args.weekend_days,
            args.weekend_timezone,
            args.long_rental_threshold_days,
            args.long_rental_discount_percent,
            args.customer_discount_percent,
        )
    ):
        return None
    if (args.long_rental_threshold_days is None) != (args.long_rental_discount_percent is None):
        raise ValidationError(
            "--long-rental-threshold-days and --long-rental-discount-percent go together",
            code="bad_pricing_rule",
        )
    if (args.weekend_days is None) != (args.weekend_timezone is None):
        raise ValidationError(
            "--weekend-days and --weekend-timezone go together: name the "
            "weekend days your shop keeps and your shop timezone",
            code="bad_pricing_rule",
        )
    return pricing.PricingRule(
        weekend_uplift_percent=args.weekend_uplift_percent or 0,
        long_rental_threshold_days=args.long_rental_threshold_days,
        long_rental_discount_percent=args.long_rental_discount_percent or 0,
        customer_discount_percent=args.customer_discount_percent or 0,
        weekend_days=_weekend_days(args.weekend_days),
        weekend_timezone=args.weekend_timezone,
    )


def _write_export(store: Store, destination: str, text: str, *, overwrite: bool) -> int:
    """Write an export file without destroying what it names.

    The destination is a path the clerk typed, so it can name the
    live database itself: writing the CSV there replaced the whole
    shop with the export and still exited 0. The live database and
    its sidecars are refused outright, as with backup; any other
    existing file is refused unless --overwrite makes replacing it
    deliberate, as with backup and restore beside it. The write
    lands through a temporary file in the same directory, so a
    failure mid-write never leaves a truncated file where the old
    export (or anything else) stood.
    """
    target = Path(destination)
    live = store.path.resolve()
    sidecars = {Path(f"{live}{suffix}") for suffix in ("-wal", "-shm", "-journal")}
    if target.resolve() in {live, *sidecars}:
        raise ValidationError(
            f"export destination {destination} is the live database file or "
            "one of its sidecars; choose a different file — nothing was written",
            code="bad_destination",
        )
    if target.is_dir():
        raise ValidationError(
            f"export destination {destination} is a directory; choose a file "
            "inside it — nothing was written",
            code="bad_destination",
        )
    if os.path.lexists(target) and not overwrite:
        raise ValidationError(
            f"export destination {destination} already exists; choose a new "
            "file, or pass --overwrite to replace it deliberately — "
            "nothing was written",
            code="destination_exists",
        )
    data = text.encode()
    temporary: str | None = None
    try:
        handle, temporary = tempfile.mkstemp(
            dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
        )
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(temporary, target)
    except OSError as exc:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)
        raise ValidationError(f"cannot write {destination}: {exc}", code="bad_destination") from exc
    return len(data)


def _dispatch(store: Store, args: argparse.Namespace) -> tuple[Any, int]:
    """Run one command; returns (result, exit_status)."""
    actor: str = args.actor
    command: str = args.command
    operators.check_cli_access(store, actor, command, getattr(args, "action", None))

    if command == "init":
        return {"database": str(store.path), "integrity": store.integrity_check()}, 0
    if command == "health":
        result = observability.health_check(store)
        return result, 0 if result["status"] == "ok" else 1
    if command == "metrics":
        if args.prometheus:
            return observability.metrics_prometheus(store), 0
        return observability.metrics(store), 0
    if command in {"depot", "category", "asset", "customer", "kit"}:
        return dispatch_registry(store, actor, args)
    if command in {"reservation", "availability"}:
        return dispatch_reservation(store, actor, args, now=_now, pricing_rule=_pricing_rule)
    if command == "bookings":
        text = _read_import_file(Path(args.file), "bookings")
        result = bookings_import.import_bookings_csv(
            store, actor, text, date_format=args.date_format, dry_run=args.dry_run
        )
        return result, 1 if result["errors"] or result.get("warnings") else 0
    if command == "rental":
        return dispatch_rental(store, actor, args, now=_now)
    if command in {"maintenance", "spare-part", "inspection", "transfer"}:
        return dispatch_upkeep(store, actor, args)
    if command in {"waitlist", "notification"}:
        return dispatch_waitlist(store, actor, args, now=_now)
    if command == "claim":
        return dispatch_claim(store, actor, args)
    if command == "delivery":
        return dispatch_delivery(store, actor, args)
    if command == "report":
        return dispatch_report(store, actor, args, now=_now)
    if command == "invoice":
        return dispatch_invoice(store, actor, args)
    if command in {"vendor", "purchase-order", "cross-hire"}:
        return dispatch_procurement(store, actor, args, json_list_file=_json_list_file)
    if command == "service-plan":
        return dispatch_service_plan(store, actor, args)
    if command == "payment-plan":
        return dispatch_payment_plan(store, actor, args, json_list_file=_json_list_file)
    if command == "deposit-plan":
        return dispatch_deposit_plan(store, actor, args)
    if command == "label":
        return dispatch_label(store, actor, args)
    if command == "operator":
        return dispatch_operator(store, actor, args)
    if command == "stocktake":
        return dispatch_stocktake(store, actor, args)
    if command == "consumable":
        return dispatch_consumable(store, actor, args)
    if command == "turnaround":
        return dispatch_turnaround(store, actor, args)
    if command == "discount-code":
        return dispatch_discount_code(store, actor, args)
    if command == "meter":
        return dispatch_meter(store, actor, args)
    if command == "retention":
        return dispatch_retention(store, actor, args)
    if command == "rate-card":
        return dispatch_rate_card(store, actor, args)
    if command == "disposal":
        return dispatch_disposal(store, actor, args)
    if command == "insurance":
        return dispatch_insurance(store, actor, args, now=_now)
    if command == "handover":
        return dispatch_handover(store, actor, args)
    if command == "cash-drawer":
        return dispatch_cash_drawer(store, actor, args)
    if command == "document":
        return dispatch_document(store, actor, args)
    if command == "accessory":
        return dispatch_accessory(store, actor, args)
    if command == "lost-property":
        return dispatch_lost_property(store, actor, args)
    if command == "customer-group":
        return dispatch_customer_group(store, actor, args)
    if command == "warranty-claim":
        return dispatch_warranty_claim(store, actor, args)
    if command == "seasonal":
        return dispatch_seasonal(store, actor, args)
    if command == "credit-control":
        return dispatch_credit_control(store, actor, args)
    if command == "fuel":
        return dispatch_fuel(store, actor, args)
    if command == "survey":
        return dispatch_survey(store, actor, args)
    if command == "depot-hours":
        return dispatch_depot_hours(store, actor, args)
    if command == "quote-followup":
        return dispatch_quote_followup(store, actor, args)
    if command == "photo":
        return dispatch_photo(store, actor, args)
    if command == "customer-tier":
        return dispatch_customer_tier(store, actor, args)
    if command == "insurance-claim":
        return dispatch_insurance_claim(store, actor, args)
    if command == "payment-reminder":
        return dispatch_payment_reminder(store, actor, args)
    if command == "contract-rate":
        return dispatch_contract_rate(store, actor, args)
    if command == "shop":
        # The screen's own writer, not a second copy: same required
        # values, same locked-setting refusals, same pinning of the
        # old rate and terms onto rentals already out.
        from kitward import webui
        from kitward.errors import StateError

        if args.action == "show":
            settings = webui.shop_settings(store)
            if settings is None:
                raise StateError(
                    "set up the shop first: name, timezone, currency, "
                    "tax percent and payment terms are all needed before trading",
                    code="shop_not_setup",
                )
            return settings, 0
        return (
            webui.save_shop_settings(
                store,
                actor,
                {
                    "name": args.name,
                    "timezone": args.timezone,
                    "currency": args.currency,
                    "tax_percent": args.tax_percent,
                    "terms_days": args.terms_days,
                },
            ),
            0,
        )
    if command == "doctor":
        result = doctor.doctor(store, now=args.at)
        return result, 0 if result["status"] == "ok" else 1
    if command == "export":
        text = (
            transfer_io.export_csv(store, args.table)
            if args.format == "csv"
            else transfer_io.export_json(store, args.table)
        )
        if args.out:
            written = _write_export(store, args.out, text, overwrite=args.overwrite)
            return {"table": args.table, "written": args.out, "bytes": written}, 0
        return text, 0
    if command == "import":
        source = Path(args.file)
        text = _read_import_file(source, "import")
        fmt = args.format or source.suffix.lstrip(".").lower()
        if fmt not in {"csv", "json"}:
            raise ValidationError(
                "import format must be csv or json; pass --format", code="bad_format"
            )
        import_rows = importing.parse_import_rows(text, fmt)
        result = importing.import_records(
            store,
            actor,
            args.table,
            [record for _number, record in import_rows],
            row_numbers=[number for number, _record in import_rows],
            dry_run=args.dry_run,
        )
        result = {**result, "dry_run": args.dry_run}
        # Partial import is a partial answer: exit 1, with every row
        # reported; a file with no data rows warns and exits 1 too.
        return result, 1 if result["errors"] or result.get("warnings") else 0
    if command == "backup":
        return backup.backup_database(store, args.destination, overwrite=args.overwrite), 0
    if command == "restore":
        return (backup.restore_database(args.source, args.destination, overwrite=args.overwrite), 0)
    if command == "audit":
        if args.limit <= 0:
            raise ValidationError("--limit must be positive", code="bad_limit")
        rows = store.fetch_all(
            "SELECT * FROM audit_log WHERE (? IS NULL OR entity = ?) "
            "AND (? IS NULL OR entity_id = ?) ORDER BY id DESC LIMIT ?",
            (args.entity, args.entity, args.id, args.id, args.limit),
        )
        return list(reversed(rows)), 0
    raise ValidationError(f"unknown command {command}", code="bad_command")  # pragma: no cover


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        # Validates log configuration early; domain code logs through
        # kitward.observability.get_logger when it has something to say.
        observability.configure_logging(args.log_level, args.log_format)
        observability.init_error_tracking()
        # Restore validates its source itself and must not create the target
        # database through Store.open first.
        if args.command == "restore":
            operators.check_restore_access(args.source, args.actor)
            result, status = (
                backup.restore_database(args.source, args.destination, overwrite=args.overwrite),
                0,
            )
        elif args.command == "web":
            # The screen opens the database per request, so the store is
            # opened here only for the strict-mode access check, then
            # closed before serving; the actor is recorded on its writes.
            with Store.open(args.db) as store:
                operators.check_cli_access(store, args.actor, "web")
            from kitward import webui

            return webui.serve(args.db, port=args.port, actor=args.actor)
        else:
            with Store.open(args.db) as store:
                result, status = _dispatch(store, args)
    except KitwardError as error:
        # Exit 1 is a negative answer, not an incident; track only
        # unusable input/environment failures. A typed refusal is the
        # answer the user asked for, so tracking stays quiet: hooks
        # and Sentry still receive it, but no ERROR log line or
        # traceback is printed ahead of the named refusal below.
        if error.exit_status >= 2:
            observability.capture_error(
                error,
                {"command": args.command, "action": getattr(args, "action", None)},
                quiet=True,
            )
        if args.json or args.output_format == "json":
            print(render_json(error.as_dict()), file=sys.stderr)
        else:
            print(f"error [{error.code}]: {error.message}", file=sys.stderr)
        return error.exit_status
    try:
        if isinstance(result, str):
            print(result, end="" if result.endswith("\n") else "\n")
        elif args.json or args.output_format == "json":
            print(render_json(result))
        elif args.output_format == "csv":
            print(render_csv(result), end="")
        elif args.output_format == "table":
            print(render_table(result))
        else:
            print(render_text(result))
    except KitwardError as error:
        print(f"error [{error.code}]: {error.message}", file=sys.stderr)
        return error.exit_status
    return status


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
