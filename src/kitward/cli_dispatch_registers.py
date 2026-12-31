"""Register command dispatch: insurance, handover, documents, groups.

Split from kitward.cli_dispatch_backoffice at the registers seam;
re-exported there so kitward.cli_commands keeps one import surface.
No business rules live here. The action tables run through the
shared dispatch_commands mechanism; a callable spec is only for the
commands whose arguments need real code (a JSON file read first).
"""

from __future__ import annotations

import argparse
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
from kitward.cli_dispatch_report_support import Command, dispatch_commands
from kitward.cli_dispatch_report_support import Now as Now
from kitward.cli_dispatch_report_support import Result as Result
from kitward.store import Store

_INSURANCE: dict[str, Command] = {
    "record": (
        insurance.record_policy,
        "* @asset @insurer @policy_number @premium @starts_at @ends_at @excess",
    ),
    "list": (insurance.list_policies, "@asset as_of=~as_of"),
    "expiring": (insurance.expiring_policies, "~as_of @within_days", "policies"),
    "*": (insurance.coverage_check, "@asset at=~at", "!covered"),
}


def dispatch_insurance(store: Store, actor: str, args: argparse.Namespace, *, now: Now) -> Result:
    return dispatch_commands(store, actor, args, _INSURANCE, now=now)


def _handover_status(result: Any) -> bool:
    summary = result["summary"]
    return bool(summary["overdue_rentals"] or summary["overdue_deliveries"])


_HANDOVER: dict[str, Command] = {
    "record": (shift_handover.record_handover, "* @at note", _handover_status),
    "*": (shift_handover.handover_report, "@at", _handover_status),
}


def dispatch_handover(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _HANDOVER)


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
    "register": (asset_documents.register_document, "* @asset @kind @title @reference expires_at"),
    "list": (asset_documents.list_documents, "@asset kind current_only"),
    "expiring": (asset_documents.expiring_documents, "within_days", "expired_count"),
    "*": (
        asset_documents.missing_required,
        "+requirements_file",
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


_ACCESSORIES: dict[str, Command] = {
    "define": (
        accessories.define_accessory,
        "* name asset_code=asset category_code=category quantity"
        " missing_charge_cents=missing_charge",
    ),
    "list": (accessories.list_accessories, "asset_code=asset category_code=category"),
    "issue": (accessories.issue_accessory, "* @rental @asset @name @quantity"),
    "return": (accessories.return_accessory, "* @rental @asset @name @quantity"),
    "settle": (accessories.settle_accessories, "* @rental charge_missing", "warning"),
    "*": (accessories.accessory_status, "@rental", "warning"),
}


def dispatch_accessory(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _ACCESSORIES)


_LOST_PROPERTY: dict[str, Command] = {
    "record": (
        lost_property.record_item,
        "* @description @storage_location rental_id=rental asset_code=asset"
        " customer_code=customer found_at hold_days timezone_name=timezone",
    ),
    "list": (
        lost_property.list_items,
        "query status rental_id=rental asset_code=asset customer_code=customer"
        " timezone_name=timezone",
    ),
    "show": (lost_property.show_item, "@id timezone_name=timezone"),
    "return": (
        lost_property.return_item,
        "* @id returned_to note at timezone_name=timezone",
    ),
    "*": (
        lost_property.dispose_item,
        "* @id approved_by disposition note at timezone_name=timezone",
    ),
}


def dispatch_lost_property(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _LOST_PROPERTY)
