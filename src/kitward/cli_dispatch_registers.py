"""Register command dispatch: insurance, handover, documents, groups.

Split from kitward.cli_dispatch_backoffice at the registers seam;
re-exported there so kitward.cli_commands keeps one import surface.
No business rules live here.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime
from typing import Any

from kitward import (
    accessories,
    asset_documents,
    cash_drawer,
    customer_groups,
    insurance,
    lost_property,
    shift_handover,
)
from kitward.cli_dispatch_ops import _json_mapping_file
from kitward.cli_dispatch_report_support import Command, dispatch_commands
from kitward.store import Store

Now = Callable[[], datetime]
Result = tuple[Any, int]


def dispatch_insurance(store: Store, actor: str, args: argparse.Namespace, *, now: Now) -> Result:
    action: str = getattr(args, "action", "")
    if action == "record":
        return insurance.record_policy(
            store,
            actor,
            args.asset,
            args.insurer,
            args.policy_number,
            args.premium,
            args.starts_at,
            args.ends_at,
            args.excess,
        ), 0
    if action == "list":
        return insurance.list_policies(store, args.asset, as_of=args.as_of or now()), 0
    if action == "expiring":
        result = insurance.expiring_policies(store, args.as_of or now(), args.within_days)
        return result, 1 if result["policies"] else 0
    result = insurance.coverage_check(store, args.asset, at=args.at or now())
    return result, 0 if result["covered"] else 1


def dispatch_handover(store: Store, actor: str, args: argparse.Namespace) -> Result:
    if args.action == "record":
        result = shift_handover.record_handover(store, actor, args.at, note=args.note)
    else:
        result = shift_handover.handover_report(store, args.at)
    summary = result["summary"]
    return result, 1 if summary["overdue_rentals"] or summary["overdue_deliveries"] else 0


def dispatch_cash_drawer(store: Store, actor: str, args: argparse.Namespace) -> Result:
    del actor  # read-only: nothing is recorded, so nobody is attributed
    result = cash_drawer.reconcile_cash_drawer(
        store,
        day=args.date,
        tz=args.timezone or "local",
        opening_cents=args.opening,
        counts=cash_drawer.parse_count_specs(args.counts),
    )
    return result, 0 if result["balanced"] else 1


_DOCUMENTS: dict[str, Command] = {
    "register": (
        asset_documents.register_document,
        "* @asset @kind @title @reference expires_at",
    ),
    "list": (asset_documents.list_documents, "@asset kind current_only"),
    "expiring": (
        asset_documents.expiring_documents,
        "within_days",
        "expired_count",
    ),
    "*": (
        asset_documents.missing_required,
        lambda store, args: asset_documents.missing_required(
            store, _json_mapping_file(args.requirements_file)
        ),
        "assets_with_gaps",
    ),
}

_GROUPS: dict[str, Command] = {
    "assign": (customer_groups.assign_group, "* @customer @group"),
    "remove": (customer_groups.remove_group, "* @customer"),
    "show": (customer_groups.customer_group, "@customer"),
    "list": (customer_groups.list_groups, ""),
    "members": (customer_groups.group_members, "@group"),
    "balances": (customer_groups.group_balances, "@group"),
    "*": (
        customer_groups.group_credit_exposure,
        "@group group_limit_cents=group_limit",
        lambda result: result["over_group_limit"] or result["members_over_limit"],
    ),
}


def dispatch_document(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _DOCUMENTS)


def dispatch_customer_group(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _GROUPS)


def dispatch_accessory(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action == "define":
        return accessories.define_accessory(
            store,
            actor,
            name=args.name,
            asset_code=args.asset,
            category_code=args.category,
            quantity=args.quantity,
            missing_charge_cents=args.missing_charge,
        ), 0
    if action == "list":
        return accessories.list_accessories(
            store, asset_code=args.asset, category_code=args.category
        ), 0
    if action in {"issue", "return"}:
        move = accessories.issue_accessory if action == "issue" else accessories.return_accessory
        result = move(store, actor, args.rental, args.asset, args.name, args.quantity)
        return result, 0
    if action == "settle":
        result = accessories.settle_accessories(
            store, actor, args.rental, charge_missing=args.charge_missing
        )
        return result, 1 if result["warning"] else 0
    result = accessories.accessory_status(store, args.rental)
    return result, 1 if result["warning"] else 0


def dispatch_lost_property(store: Store, actor: str, args: argparse.Namespace) -> Result:
    if args.action == "record":
        return lost_property.record_item(
            store,
            actor,
            args.description,
            args.storage_location,
            rental_id=args.rental,
            asset_code=args.asset,
            customer_code=args.customer,
            found_at=args.found_at,
            hold_days=args.hold_days,
            timezone_name=args.timezone,
        ), 0
    if args.action == "list":
        return lost_property.list_items(
            store,
            query=args.query,
            status=args.status,
            rental_id=args.rental,
            asset_code=args.asset,
            customer_code=args.customer,
            timezone_name=args.timezone,
        ), 0
    if args.action == "show":
        return lost_property.show_item(store, args.id, timezone_name=args.timezone), 0
    if args.action == "return":
        return lost_property.return_item(
            store,
            actor,
            args.id,
            returned_to=args.returned_to,
            note=args.note,
            at=args.at,
            timezone_name=args.timezone,
        ), 0
    return lost_property.dispose_item(
        store,
        actor,
        args.id,
        approved_by=args.approved_by,
        disposition=args.disposition,
        note=args.note,
        at=args.at,
        timezone_name=args.timezone,
    ), 0
