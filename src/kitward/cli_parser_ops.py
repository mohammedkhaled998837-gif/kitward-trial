"""Operational command groups for the command-line interface.

Split from kitward.cli_parser at the operations seam: payment plans,
labels, operators, stocktake, discount codes, meter readings, retention,
rate cards, disposal, insurance, handover, documents and customer
groups. The growth groups live in kitward.cli_parser_growth and are
registered from here at the position they occupied; the system and
data-movement groups live in kitward.cli_parser_system and are
re-exported here. kitward.cli_parser.build_parser registers these in
place, so command order and behaviour are unchanged.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime
from functools import partial

from kitward.cli_parser_growth import register_growth_ops
from kitward.cli_parser_support import add_command, add_group
from kitward.cli_parser_system import register_system_ops as register_system_ops


def register_ops(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    _money: Callable[[str], int],
    _instant: Callable[[str], datetime],
) -> None:
    group = partial(add_group, sub)
    add = partial(add_command, instant=_instant, money=_money)

    payment_plan = group("payment-plan", "instalment plans")
    add(
        payment_plan,
        "create",
        "customer!",
        ("instalments", "required-int"),
        "instant!:first-due",
        ("interval-days", 30),
        "note=",
    )
    add(payment_plan, "pay", "customer!", ("amount", "required-money"), "method=", "note=")
    add(
        payment_plan,
        "status",
        "customer!",
        ("schedule", "required-help", "JSON schedule or plan file"),
        "as-of",
    )

    deposit_plan = group("deposit-plan", "deposit instalments before checkout")
    add(
        deposit_plan,
        "create",
        "@reservation_id:int",
        ("instalments", "required-int"),
        "instant!:first-due",
        ("interval-days", 30),
        ("total", "money", None),
        "note=",
    )
    add(
        deposit_plan,
        "pay",
        "@reservation_id:int",
        ("amount", "required-money"),
        "method=",
        "note=",
        "at",
    )
    add(
        deposit_plan,
        "settle",
        "@reservation_id:int",
        ("amount", "required-money"),
        "method=",
        "note=",
    )
    add(
        deposit_plan,
        "show",
        "@reservation_id:int",
        "as-of",
        ("timezone", "help", "your timezone, an IANA name such as Africa/Cairo"),
    )

    label = group("label", "printable asset labels")
    add(label, "asset", "@code", ("width", 42))
    add(label, "sheet", "@codes*", "depot", ("per-page", 6), ("width", 42))

    operator = group("operator", "registered operators")
    add(
        operator,
        "create",
        "code!",
        "name!",
        ("role", "choices", ["admin", "operator", "viewer"], "operator"),
    )
    add(operator, "list", "flag:include-inactive")
    for name in ("show", "deactivate"):
        add(operator, name, "@code")

    stocktake = group("stocktake", "depot asset counts")
    for name in ("show", "record"):
        add(stocktake, name, "@depot", "@codes*")
    add(
        stocktake,
        "fleet",
        ("file", "required-help", "JSON mapping depot code to seen codes"),
    )

    consumable = group("consumable", "counter sale of stocked consumables")
    add(
        consumable,
        "add",
        "code!",
        "name!",
        ("price", "required-money"),
        ("stock", 0),
        ("unit", "help", "unit sold, such as each or litre (default each)"),
    )
    add(consumable, "list", "flag:include-inactive")
    add(consumable, "show", "@code")
    add(consumable, "restock", "@code", ("quantity", "required-int"))
    add(
        consumable,
        "sell",
        "@code",
        ("quantity", 1),
        ("settlement", "choices", ["cash", "account"], "cash"),
        "customer",
        ("rental", None),
        "method=",
        "note=",
    )
    add(consumable, "sales", "code", "customer", ("limit", 100))
    turnaround = group("turnaround", "returned equipment awaiting cleaning/inspection")
    add(turnaround, "list", "depot", "timezone")
    add(turnaround, "queue", "@asset", "at", "note=")
    add(turnaround, "ready", "@asset", "at", "note=")

    discount = group("discount-code", "discount codes")
    add(discount, "validate", ("codes-file", "required"))
    add(
        discount,
        "preview",
        "@code",
        ("codes-file", "required"),
        ("quoted", "required-money"),
        "at",
    )
    add(
        discount,
        "apply",
        "@code",
        "customer!",
        ("codes-file", "required"),
        ("quoted", "required-money"),
        "at",
    )
    add(discount, "usage", "code", "customer", ("limit", 100))

    meter = group("meter", "asset meter readings")
    add(
        meter,
        "record",
        "asset!",
        ("hours", "required-int"),
        "at",
        ("fuel-millilitres", None),
        ("source", "choices", ["manual", "return", "service", "fuel", "other"], "manual"),
        "note=",
    )
    add(meter, "list", "asset", "window?", ("limit", 500))

    retention = group("retention", "data retention")
    add(retention, "report", "instant!:cutoff")
    add(retention, "purge-notifications", "instant!:before")

    rate_card = group("rate-card", "customer rate cards")
    add(rate_card, "validate", ("card-file", "required"))
    add(rate_card, "preview", "customer!", "assets+!", "window", ("card-file", "required"))

    disposal = group("disposal", "asset disposal workflow")
    add(
        disposal,
        "propose",
        "@asset",
        "reason!",
        ("expected-proceeds", "required-money"),
        ("method", "choices", ["straight_line", "declining_balance"], "straight_line"),
        ("life-years", 5),
        ("salvage-percent", 10),
        "at",
    )
    for name in ("approve", "write-off"):
        add(disposal, name, "@asset", "at")
    add(disposal, "status", "@asset")
    add(disposal, "reject", "@asset", "reason=", "at")
    add(disposal, "sell", "@asset", ("proceeds", "required-money"), "buyer=", "at")

    insurance = group("insurance", "asset insurance register")
    add(
        insurance,
        "record",
        "@asset",
        "insurer!",
        "policy-number!",
        ("premium", "required-money"),
        "window",
        ("excess", "required-money"),
    )
    add(insurance, "list", "asset", "as-of")
    add(insurance, "expiring", "as-of", ("within-days", "required-int"))
    add(insurance, "coverage", "@asset", "at")

    handover = group("handover", "shift handover snapshot")
    add(handover, "show", "at")
    add(handover, "record", "at", "note=")

    cash_drawer = group("cash-drawer", "end-of-day cash drawer reconciliation")
    add(
        cash_drawer,
        "reconcile",
        "date",
        "timezone",
        ("opening", "money", 0),
        "count[]:counts",
    )

    document = group("document", "asset documents register")
    add(
        document,
        "register",
        "@asset",
        (
            "kind",
            "choices",
            [
                "certificate",
                "manual",
                "warranty",
                "insurance",
                "registration",
                "service_record",
                "other",
            ],
        ),
        "title!",
        "reference!",
        "instant:expires-at",
    )
    add(document, "list", "@asset?", "kind", "flag:current-only")
    add(document, "expiring", ("within-days", 30))
    add(document, "missing", ("requirements-file", "required"))

    accessory = group("accessory", "keys and accessories register")
    add(
        accessory,
        "define",
        "asset",
        "category",
        "name!",
        ("quantity", 1),
        ("missing-charge", "money", 0),
    )
    add(accessory, "list", "asset", "category")
    for name in ("issue", "return"):
        add(accessory, name, "@rental:int", "asset!", "name!", ("quantity", 1))
    add(accessory, "status", "@rental:int")
    add(accessory, "settle", "@rental:int", "flag:charge-missing")
    lost_property = group("lost-property", "lost property register")
    add(
        lost_property,
        "record",
        "description!",
        ("storage-location", "required"),
        ("rental", None, "rental id the item came back with"),
        "asset",
        "customer",
        "instant:found-at",
        ("hold-days", 90),
        "timezone",
    )
    add(
        lost_property,
        "list",
        "query",
        ("status", "choices", ["held", "returned", "disposed"], None),
        ("rental", None, "rental id filter"),
        "asset",
        "customer",
        "timezone",
    )
    add(lost_property, "show", "@id:int", "timezone")
    add(
        lost_property,
        "return",
        "@id:int",
        ("returned-to", "required"),
        "note=",
        "at",
        "timezone",
    )
    add(
        lost_property,
        "dispose",
        "@id:int",
        ("approved-by", "required"),
        "disposition!",
        "note=",
        "at",
        "timezone",
    )

    group_actions = group("customer-group", "customer groups")
    add(group_actions, "assign", "@customer", "@group")
    for name in ("remove", "show"):
        add(group_actions, name, "@customer")
    group_actions.add_parser("list")
    for name in ("members", "balances"):
        add(group_actions, name, "@group")
    add(group_actions, "exposure", "@group", ("group-limit", "money", None))

    register_growth_ops(sub, _money=_money, _instant=_instant)
