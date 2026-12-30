"""Operational command dispatch for the CLI.

Payment plans, labels, stocktake, discount codes, meter readings,
retention, rate cards, asset disposal, and operators. Each function
takes the open store, the actor, and the parsed arguments, calls one
domain function, and returns ``(result, exit_status)``. No business
rules live here; exit codes follow kitward.errors. Helpers owned by
kitward.cli (JSON file loading) are passed in so this module never
imports the CLI entry point.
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
from kitward.errors import ValidationError
from kitward.store import Store

JsonListFile = Callable[[str], list[Any]]
Result = tuple[Any, int]


def dispatch_payment_plan(
    store: Store, actor: str, args: argparse.Namespace, *, json_list_file: JsonListFile
) -> Result:
    action: str = getattr(args, "action", "")
    if action == "create":
        return payment_plans.create_plan(
            store,
            actor,
            args.customer,
            args.instalments,
            args.first_due,
            interval_days=args.interval_days,
            note=args.note,
        ), 0
    if action == "pay":
        return payment_plans.record_instalment(
            store, actor, args.customer, args.amount, method=args.method, note=args.note
        ), 0
    schedule = _schedule_from_file(args.schedule, json_list_file)
    result = payment_plans.plan_status(store, args.customer, schedule, as_of=args.as_of)
    return result, 1 if result["status"] == "in_arrears" else 0


def dispatch_deposit_plan(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action == "create":
        return deposit_instalments.create_plan(
            store,
            actor,
            args.reservation_id,
            args.instalments,
            args.first_due,
            interval_days=args.interval_days,
            total_cents=args.total,
            note=args.note,
        ), 0
    if action == "pay":
        return deposit_instalments.record_payment(
            store,
            actor,
            args.reservation_id,
            args.amount,
            method=args.method,
            note=args.note,
            paid_at=args.at,
        ), 0
    if action == "settle":
        return deposit_instalments.settle_cancelled_plan(
            store,
            actor,
            args.reservation_id,
            args.amount,
            method=args.method,
            note=args.note,
        ), 0
    result = deposit_instalments.plan_status(
        store, args.reservation_id, as_of=args.as_of, timezone_name=args.timezone
    )
    return result, 1 if result["status"] == "in_arrears" else 0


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


def dispatch_label(store: Store, _actor: str, args: argparse.Namespace) -> Result:
    if args.action == "asset":
        return labels.asset_label(store, args.code, width=args.width), 0
    return labels.label_sheet(
        store,
        args.codes or None,
        depot_code=args.depot,
        labels_per_page=args.per_page,
        width=args.width,
    ), 0


def _json_mapping_file(path: str) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError(f"cannot read {path}: {exc}", code="bad_file") from exc
    if not isinstance(data, dict):
        raise ValidationError(f"{path} must contain a JSON object", code="bad_file")
    return data


def dispatch_stocktake(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action == "fleet":
        result = stocktake.fleet_stocktake(store, _json_mapping_file(args.file))
        return result, 0 if result["clean"] and result["complete"] else 1
    if action == "record":
        result = stocktake.record_stocktake(store, actor, args.depot, args.codes)
    else:
        result = stocktake.stocktake(store, args.depot, args.codes)
    return result, 0 if result["clean"] else 1


def dispatch_consumable(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action == "add":
        return consumables.add_consumable(
            store,
            actor,
            args.code,
            args.name,
            price_cents=args.price,
            stock_qty=args.stock,
            unit=args.unit or "each",
        ), 0
    if action == "list":
        return consumables.list_consumables(store, include_inactive=args.include_inactive), 0
    if action == "show":
        return consumables.show_consumable(store, args.code), 0
    if action == "restock":
        return consumables.restock(store, actor, args.code, args.quantity), 0
    if action == "sell":
        return consumables.sell_consumable(
            store,
            actor,
            args.code,
            args.quantity,
            settlement=args.settlement,
            customer_code=args.customer,
            rental_id=args.rental,
            method=args.method,
            note=args.note,
        ), 0
    return consumables.list_sales(
        store, code=args.code, customer_code=args.customer, limit=args.limit
    ), 0


def dispatch_turnaround(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action == "list":
        return turnaround.list_turnaround(
            store, depot_code=args.depot, timezone_name=args.timezone or "UTC"
        ), 0
    if action == "queue":
        return turnaround.queue_asset(store, actor, args.asset, at=args.at, note=args.note), 0
    return turnaround.mark_ready(store, actor, args.asset, at=args.at, note=args.note), 0


def dispatch_discount_code(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action == "usage":
        return discount_codes.list_usage(
            store, code=args.code, customer_code=args.customer, limit=args.limit
        ), 0
    codes = _json_mapping_file(args.codes_file)
    if action == "validate":
        return discount_codes.validate_codes(codes), 0
    if action == "preview":
        return discount_codes.preview_discount(codes, args.code, args.quoted, now=args.at), 0
    return discount_codes.apply_discount(
        store, actor, args.customer, codes, args.code, args.quoted, now=args.at
    ), 0


def dispatch_meter(store: Store, actor: str, args: argparse.Namespace) -> Result:
    if args.action == "record":
        return meter_log.record_reading(
            store,
            actor,
            args.asset,
            args.hours,
            at=args.at,
            note=args.note,
            fuel_millilitres=args.fuel_millilitres,
            source=args.source,
        ), 0
    return meter_log.list_readings(
        store, args.asset, starts_at=args.starts_at, ends_at=args.ends_at, limit=args.limit
    ), 0


def dispatch_retention(store: Store, actor: str, args: argparse.Namespace) -> Result:
    if args.action == "report":
        return retention.retention_report(store, args.cutoff), 0
    return retention.purge_notifications(store, actor, args.before), 0


def dispatch_rate_card(store: Store, _actor: str, args: argparse.Namespace) -> Result:
    card = _json_mapping_file(args.card_file)
    if args.action == "validate":
        return rate_cards.validate_rate_card(card), 0
    return rate_cards.price_preview(
        store, args.customer, args.assets, args.starts_at, args.ends_at, card
    ), 0


def dispatch_disposal(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action == "propose":
        return asset_disposal.propose_disposal(
            store,
            actor,
            args.asset,
            args.reason,
            args.expected_proceeds,
            method=args.method,
            life_years=args.life_years,
            salvage_percent=args.salvage_percent,
            as_of=args.at,
        ), 0
    if action == "approve":
        return asset_disposal.approve_disposal(store, actor, args.asset, as_of=args.at), 0
    if action == "reject":
        return asset_disposal.reject_disposal(
            store, actor, args.asset, args.reason, as_of=args.at
        ), 0
    if action == "sell":
        return asset_disposal.record_sale(
            store, actor, args.asset, args.proceeds, buyer=args.buyer, as_of=args.at
        ), 0
    if action == "write-off":
        return asset_disposal.write_off_disposal(store, actor, args.asset, as_of=args.at), 0
    return asset_disposal.disposal_status(store, args.asset), 0


def dispatch_operator(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action == "create":
        return operators.create_operator(store, actor, args.code, args.name, role=args.role), 0
    if action == "list":
        return operators.list_operators(store, include_inactive=args.include_inactive), 0
    if action == "show":
        return operators.get_operator(store, args.code), 0
    return operators.deactivate_operator(store, actor, args.code), 0
