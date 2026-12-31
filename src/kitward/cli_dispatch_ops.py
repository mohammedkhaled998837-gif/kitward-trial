"""Operational command dispatch for the CLI.

Payment plans, labels, stocktake, discount codes, meter readings,
retention, rate cards, asset disposal, and operators. Each function
takes the open store, the actor, and the parsed arguments, calls one
domain function, and returns ``(result, exit_status)``. No business
rules live here; exit codes follow kitward.errors. Helpers owned by
kitward.cli (JSON file loading) are passed in so this module never
imports the CLI entry point. The action tables run through the
shared dispatch_commands mechanism; a callable spec is only for the
commands whose arguments need real code (a JSON file read first, an
``or`` default the token spec cannot express).
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kitward import (
    asset_disposal,
    consumables,
    deposit_instalments,
    discount_codes,
    labels,
    meter_log,
    operators,
    payment_plans,
    rate_cards,
    retention,
    stocktake,
    turnaround,
)
from kitward.cli_dispatch_report_support import Command, dispatch_commands, json_file
from kitward.cli_dispatch_report_support import Result as Result
from kitward.errors import ValidationError
from kitward.store import Store

JsonListFile = Callable[[str], list[Any]]


def _in_arrears(result: Any) -> bool:
    return bool(result["status"] == "in_arrears")


def dispatch_payment_plan(
    store: Store, actor: str, args: argparse.Namespace, *, json_list_file: JsonListFile
) -> Result:
    commands: dict[str, Command] = {
        "create": (
            payment_plans.create_plan,
            "* @customer @instalments @first_due interval_days note",
        ),
        "pay": (payment_plans.record_instalment, "* @customer @amount method note"),
        "*": (
            payment_plans.plan_status,
            lambda store, args: payment_plans.plan_status(
                store,
                args.customer,
                _schedule_from_file(args.schedule, json_list_file),
                as_of=args.as_of,
            ),
            _in_arrears,
        ),
    }
    return dispatch_commands(store, actor, args, commands)


_DEPOSIT_PLANS: dict[str, Command] = {
    "create": (
        deposit_instalments.create_plan,
        "* @reservation_id @instalments @first_due interval_days total_cents=total note",
    ),
    "pay": (
        deposit_instalments.record_payment,
        "* @reservation_id @amount method note paid_at=at",
    ),
    "settle": (
        deposit_instalments.settle_cancelled_plan,
        "* @reservation_id @amount method note",
    ),
    "*": (
        deposit_instalments.plan_status,
        "@reservation_id as_of timezone_name=timezone",
        _in_arrears,
    ),
}


def dispatch_deposit_plan(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _DEPOSIT_PLANS)


def _schedule_from_file(path: str, json_list_file: JsonListFile) -> list[Any]:
    try:
        return json_list_file(path)
    except ValidationError:
        pass
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError(f"cannot read schedule {path}: {exc}", code="bad_file") from exc
    if isinstance(data, dict) and isinstance(data.get("schedule"), list):
        schedule: list[Any] = data["schedule"]
        return schedule
    raise ValidationError(f"{path} must contain a schedule list or plan", code="bad_file")


_LABELS: dict[str, Command] = {
    "asset": (labels.asset_label, "@code width"),
    "*": (
        labels.label_sheet,
        "asset_codes=codes|None depot_code=depot labels_per_page=per_page width",
    ),
}


def dispatch_label(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _LABELS)


def _json_mapping_file(path: str) -> dict[str, Any]:
    result: dict[str, Any] = json_file(path, dict)
    return result


_STOCKTAKE: dict[str, Command] = {
    "fleet": (
        stocktake.fleet_stocktake,
        "+file",
        lambda result: not (result["clean"] and result["complete"]),
    ),
    "record": (stocktake.record_stocktake, "* @depot @codes", "!clean"),
    "*": (stocktake.stocktake, "@depot @codes", "!clean"),
}


def dispatch_stocktake(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _STOCKTAKE)


_CONSUMABLES: dict[str, Command] = {
    "add": (
        consumables.add_consumable,
        "* @code @name price_cents=price stock_qty=stock unit|each",
    ),
    "list": (consumables.list_consumables, "include_inactive"),
    "show": (consumables.show_consumable, "@code"),
    "restock": (consumables.restock, "* @code @quantity"),
    "sell": (
        consumables.sell_consumable,
        "* @code @quantity settlement customer_code=customer rental_id=rental method note",
    ),
    "*": (
        consumables.list_sales,
        "code customer_code=customer limit",
    ),
}


def dispatch_consumable(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _CONSUMABLES)


_TURNAROUND: dict[str, Command] = {
    "list": (
        turnaround.list_turnaround,
        "depot_code=depot timezone_name=timezone|UTC",
    ),
    "queue": (turnaround.queue_asset, "* @asset at note"),
    "*": (turnaround.mark_ready, "* @asset at note"),
}


def dispatch_turnaround(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _TURNAROUND)


# Usage reads no codes file; the other actions read it first.
_DISCOUNT_CODES: dict[str, Command] = {
    "usage": (
        discount_codes.list_usage,
        "code customer_code=customer limit",
    ),
    "validate": (
        discount_codes.validate_codes,
        lambda _store, args: discount_codes.validate_codes(_json_mapping_file(args.codes_file)),
    ),
    "preview": (
        discount_codes.preview_discount,
        lambda _store, args: discount_codes.preview_discount(
            _json_mapping_file(args.codes_file), args.code, args.quoted, now=args.at
        ),
    ),
    "*": (
        discount_codes.apply_discount,
        "* @customer +codes_file @code @quoted now=at",
    ),
}


def dispatch_discount_code(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _DISCOUNT_CODES)


_METER: dict[str, Command] = {
    "record": (
        meter_log.record_reading,
        "* @asset @hours at note fuel_millilitres source",
    ),
    "*": (meter_log.list_readings, "@asset starts_at ends_at limit"),
}


def dispatch_meter(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _METER)


_RETENTION: dict[str, Command] = {
    "report": (retention.retention_report, "@cutoff"),
    "*": (retention.purge_notifications, "* @before"),
}


def dispatch_retention(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _RETENTION)


_RATE_CARDS: dict[str, Command] = {
    "validate": (
        rate_cards.validate_rate_card,
        lambda _store, args: rate_cards.validate_rate_card(_json_mapping_file(args.card_file)),
    ),
    "*": (rate_cards.price_preview, "@customer @assets W +card_file"),
}


def dispatch_rate_card(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _RATE_CARDS)


_DISPOSAL: dict[str, Command] = {
    "propose": (
        asset_disposal.propose_disposal,
        "* @asset @reason @expected_proceeds method life_years salvage_percent as_of=at",
    ),
    "approve": (asset_disposal.approve_disposal, "* @asset as_of=at"),
    "reject": (asset_disposal.reject_disposal, "* @asset @reason as_of=at"),
    "sell": (asset_disposal.record_sale, "* @asset @proceeds buyer as_of=at"),
    "write-off": (asset_disposal.write_off_disposal, "* @asset as_of=at"),
    "*": (asset_disposal.disposal_status, "@asset"),
}


def dispatch_disposal(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _DISPOSAL)


_OPERATORS: dict[str, Command] = {
    "create": (operators.create_operator, "* @code @name role"),
    "list": (operators.list_operators, "include_inactive"),
    "show": (operators.get_operator, "@code"),
    "*": (operators.deactivate_operator, "* @code"),
}


def dispatch_operator(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _OPERATORS)
