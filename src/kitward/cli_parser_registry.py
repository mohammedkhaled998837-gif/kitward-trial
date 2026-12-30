"""Registry command arguments: depots, categories, assets, customers, kits.

Split from kitward.cli_parser at the registry seam; registered at the
same position so command order and help are unchanged.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime
from functools import partial

from kitward.cli_parser_support import Option, add_command, add_group


def register_registry(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    _money: Callable[[str], int],
    _instant: Callable[[str], datetime],
) -> None:
    group = partial(add_group, sub)
    add = partial(add_command, instant=_instant, money=_money)

    depot = group("depot", "depots that hold assets")
    add(depot, "add", "code!", "name!", "address=")
    add(depot, "list", ("all", "flag-help", "include inactive"))
    for name in ("show", "activate", "deactivate"):
        add(depot, name, "@code")

    category = group("category", "asset categories")
    add(category, "add", "code!", "name!")
    category.add_parser("list")

    asset = group("asset", "rentable assets")
    add(
        asset,
        "add",
        "code!",
        "name!",
        "category!",
        "depot!",
        ("daily-rate", "required-money"),
        ("deposit", "required-money"),
        ("replacement", "required-money"),
        "serial=",
        ("meter-hours", 0),
        ("service-interval-hours", None),
        ("hourly-rate", "money", None),
        ("half-day-rate", "money", None),
        ("minimum-hours", None),
    )
    add(asset, "list", "depot", "category", "status")
    add(asset, "show", "@code")
    add(
        asset,
        "status",
        "@code",
        ("@status", "choices", ["available", "maintenance", "retired", "lost"]),
    )
    add(asset, "meter", "@code", "@meter_hours:int")
    add(asset, "rate", "@code", ("daily-rate", "required-money"), "reason!", "at")
    add(asset, "rate-history", "@code")
    add(asset, "rate-at", "@code", "instant!:at")
    for name in ("timeline", "timeline-rows"):
        add(asset, name, "@code", "window?", "kind[]?:kinds", "limit")
    for name in ("month-calendar", "month-grid"):
        add(asset, name, "@code", ("year", "required-int"), ("month", "required-int"))
    add(asset, "replacement", "@code", "at", ("life-years", 10), ("min-score", 60))
    add(
        asset,
        "condition",
        "@code",
        "at",
        ("window-days", 365),
        ("compare-days", 90),
        ("deterioration-threshold", 10),
    )
    for name in ("location-history", "location-history-rows"):
        add(asset, name, "@code", "at")
    add(asset, "location-at", "@code", "instant!:at")

    customer = group("customer", "customers")
    add(customer, "add", "code!", "name!", "contact=", ("credit-limit", "money", 0))
    customer.add_parser("list")
    for name in ("show", "block", "unblock", "balance"):
        add(customer, name, "@code")
    add(
        customer,
        "trade-apply",
        "@code",
        ("requested-limit", "required-money"),
        ("terms-days", "required-int"),
        "note=",
        "timezone",
    )
    add(
        customer,
        "trade-approve",
        "@code",
        ("credit-limit", "required-money"),
        ("terms-days", "required-int"),
        "timezone",
    )
    add(customer, "trade-reject", "@code", "reason!", "timezone")
    add(customer, "trade-show", "@code", "timezone")
    add(
        customer,
        "trade-list",
        ("status", "choices", ["submitted", "approved", "rejected"], None),
        "timezone",
    )
    add(
        customer,
        "pickup-add",
        "@code",
        "name!",
        ("id-kind", "choices", ["national_id", "passport", "driving_licence", "other"]),
        "id-expires!",
        "id-reference=",
    )
    add(customer, "pickup-list", "@code", "at", "timezone")
    add(customer, "pickup-remove", "@code", "name!")
    add(customer, "pickup-check", "@code", "name!", "at", "timezone")

    kit = group("kit", "bundles of assets booked together")
    add(kit, "create", "code!", "name!", "asset[]!:assets")
    kit.add_parser("list")
    add(kit, "show", "@code")
    add(kit, "packing-list", "@code", ("width", 72))
    add(kit, "status", "@code", "at")
    add(kit, "status-all", "at")
    bundle_shape: tuple[Option, ...] = (
        "window",
        ("bundle-percent", None),
        ("bundle-daily-rate", "money", None),
    )
    for name in ("price-preview", "price-rows"):
        add(kit, name, "@code", *bundle_shape)
    add(kit, "compare-bundles", "@codes+", *bundle_shape)
