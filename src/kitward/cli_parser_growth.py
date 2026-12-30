"""Growth command groups for the command-line interface.

Split from kitward.cli_parser_ops at the growth seam: warranty claims,
seasonal pricing, credit control, fuel, surveys, depot hours, quote
follow-up, photos, customer tiers, insurance claims, payment reminders
and contract rates — the groups dispatched by
kitward.cli_dispatch_growth. kitward.cli_parser_ops.register_ops
registers these at the position they occupied, so command order and
behaviour are unchanged.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime
from functools import partial

from kitward.cli_parser_support import Option, add_command, add_group


def register_growth_ops(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    _money: Callable[[str], int],
    _instant: Callable[[str], datetime],
) -> None:
    group = partial(add_group, sub)
    add = partial(add_command, instant=_instant, money=_money)

    # Claim shapes shared by warranty and insurance claims.
    resolve_shape: tuple[Option, ...] = (
        "@id:int",
        ("approved", "money", None),
        "flag:rejected",
        "note=",
        "at",
    )

    warranty = group("warranty-claim", "warranty claims")
    add(warranty, "open", "@asset", "description!", ("claimed", "required-money"), "at")
    add(warranty, "list", "asset", ("status", "choices", ["open", "approved", "rejected"], None))
    add(warranty, "resolve", *resolve_shape)
    add(warranty, "summary", "asset")

    seasonal = group("seasonal", "seasonal pricing calendar")
    add(seasonal, "validate", ("calendar-file", "required"))
    add(seasonal, "preview", "@customer", "@assets+", "window", ("calendar-file", "required"))
    add(seasonal, "on", "@date", ("calendar-file", "required"))

    credit = group("credit-control", "credit holds")
    for name in ("report", "apply-holds"):
        add(credit, name, "at", ("threshold-days", 30))

    fuel = group("fuel", "fuel purchases and consumption")
    add(
        fuel,
        "purchase",
        "@asset",
        ("millilitres", "required-int"),
        ("cost", "required-money"),
        "at",
        "supplier=",
        "note=",
    )
    add(fuel, "purchases", "window", "asset")
    add(fuel, "report", "window", "asset", ("max-ml-per-hour", None))

    survey = group("survey", "post-rental surveys")
    add(survey, "record", "@rental:int", ("score", "required-int"), "comment=", "at")
    add(survey, "list", "customer", ("max-score", None))
    add(survey, "summary", "window?")
    add(survey, "followups", ("threshold", 2))

    hours = group("depot-hours", "depot opening hours")
    add(hours, "validate", ("hours-file", "required"))
    for name in ("check", "next"):
        add(hours, name, "@depot", "at", ("hours-file", "required"))
    add(hours, "day", "@depot", "@date", ("hours-file", "required"))
    add(hours, "status", "at", ("hours-file", "required"))
    add(
        hours,
        "delivery-warnings",
        "@date",
        "depot",
        ("closing-lead-minutes", 60),
        ("hours-file", "required"),
    )

    followup = group("quote-followup", "quote conversion log")
    add(
        followup,
        "record",
        "@customer",
        "@assets+",
        "window",
        ("total", "required-money"),
        "instant:sent-at",
        (
            "validity-hours",
            None,
            "validity period your shop stated when sending, in hours; "
            "no standard validity is supplied when omitted",
        ),
        "note=",
    )
    add(
        followup,
        "list",
        "customer",
        ("status", "choices", ["open", "converted", "lost", "expired"], None),
    )
    add(followup, "due", "customer", ("due-after-hours", 24))
    add(followup, "lost", "@id:int", "reason!")
    add(followup, "summary", "customer")

    photo = group("photo", "condition photos")
    photo_kinds = ["checkout", "return", "inspection"]
    add(
        photo,
        "register",
        "@asset",
        ("kind", "choices", photo_kinds),
        "reference!",
        ("rental", None),
        "at",
        "note=",
    )
    add(photo, "list", "@asset?", ("kind", "choices", photo_kinds, None), ("rental", None))
    add(photo, "missing", ("rental", None))

    tier = group("customer-tier", "loyalty tiers")
    add(tier, "validate", ("tiers-file", "required"))
    for name in ("report", "rows"):
        add(tier, name, ("tiers-file", "required"), "at", ("upgrade-threshold-percent", 80))
    add(tier, "show", "@customer", ("tiers-file", "required"), "at")

    claim = group("insurance-claim", "insurance claims")
    add(
        claim,
        "file",
        "@asset",
        "description!",
        ("claimed", "required-money"),
        "instant!:incident-at",
        "instant:filed-at",
        "reference=",
    )
    add(claim, "list", "asset", ("status", "choices", ["open", "settled", "rejected"], None))
    add(claim, "settle", *resolve_shape)
    add(claim, "summary", "asset")

    reminder = group("payment-reminder", "payment reminders")
    add(reminder, "schedule", "at", ("repeat-days", 14))
    add(
        reminder,
        "record",
        "@customer",
        "at",
        ("channel", "choices", ["email", "phone", "letter", "sms", "in_person"], "email"),
        "note=",
        ("repeat-days", 14),
    )
    add(reminder, "list", "customer", ("level", None))
    add(reminder, "summary", "window?")

    contract = group("contract-rate", "contract rates")
    add(
        contract,
        "record",
        "@customer",
        "@category",
        "window",
        ("percent", None),
        ("daily-rate", "money", None),
        "reference=",
        "note=",
    )
    add(contract, "list", "customer", "category", "at")
    add(contract, "expiring", ("within-days", 30), "at")
    add(contract, "preview", "@customer", "@assets+", "window")
