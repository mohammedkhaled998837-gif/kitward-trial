"""Booking command arguments: reservations, rentals and field operations.

Split from kitward.cli_parser at the booking-operations seam; registered
at the same position so command order and help are unchanged.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime
from functools import partial

from kitward.cli_parser_support import Option, add_command, add_group, add_options


def register_booking(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    _money: Callable[[str], int],
    _instant: Callable[[str], datetime],
) -> None:
    group = partial(add_group, sub)
    add = partial(add_command, instant=_instant, money=_money)

    # Pricing options shared by reservation create and quote, in order.
    pricing: tuple[Option, ...] = (
        ("weekend-uplift-percent", None),
        (
            "weekend-days",
            "help",
            "weekend days your shop keeps, e.g. fri,sat; with --weekend-timezone",
        ),
        ("weekend-timezone", "help", "your shop timezone, an IANA name such as Africa/Cairo"),
        ("long-rental-threshold-days", None),
        ("long-rental-discount-percent", None),
        ("customer-discount-percent", None),
    )
    lines: tuple[Option, ...] = ("asset[]:assets", "kit[]:kits")

    reservation = group("reservation", "bookings")
    add(
        reservation,
        "create",
        "customer!",
        "window",
        *lines,
        "note=",
        *pricing,
        (
            "damage-waiver-percent",
            None,
            "buy the damage waiver (LDW): this whole percent of the quoted "
            "rental, charged at checkout; accidental damage at return is "
            "then capped at the reservation deposit total",
        ),
    )
    series_shape: tuple[Option, ...] = (
        "instant!:from>starts_at",
        ("duration-hours", "required-int"),
        ("occurrences", "required-int"),
        ("interval-days", 7),
    )
    add(reservation, "series-preview", *series_shape)
    add(reservation, "series-create", "customer!", *series_shape, *lines, "note=")
    add(reservation, "series-cancel", "@ids:int+")
    add(
        reservation,
        "quote",
        "customer!",
        "window",
        *lines,
        *pricing,
        (
            "validity-hours",
            None,
            "validity period your shop states for this quote, in hours; "
            "no standard validity is supplied when omitted",
        ),
        "at",
    )
    for name in ("confirm", "cancel", "show"):
        add(reservation, name, "@id:int")
    add(reservation, "list", "status", "customer")
    add(reservation, "expire", "instant:now")

    bookings = group("bookings", "the day's bookings file")
    bookings_import = bookings.add_parser(
        "import", help="import bookings from an ordinary CSV file"
    )
    add_options(
        bookings_import,
        _instant,
        ("file", "required-help", "bookings CSV file"),
        (
            "date-format",
            "help",
            "date format in the file, for example %%d/%%m/%%Y (default YYYY-MM-DD)",
        ),
        ("dry-run", "flag-help", "check the file and write nothing"),
        money=_money,
    )

    availability = sub.add_parser("availability", help="assets free in a window")
    add_options(availability, _instant, "window", "depot", money=_money)

    rental = group("rental", "checkouts, returns and billing")
    add(
        rental,
        "checkout",
        "@reservation_id:int",
        "at",
        ("deposit-held", "money", 0),
        "pickup",
        "timezone",
    )
    add(
        rental,
        "return",
        "@id:int",
        "at",
        ("damage", "money", 0),
        ("cleaning", "money", 0),
        ("meter-hours", None),
        "note=",
    )
    add(rental, "scan", "@code")
    add(rental, "scan-checkout", "@code", "at", ("deposit-held", "money", 0), "pickup", "timezone")
    add(
        rental,
        "scan-return",
        "@code",
        "at",
        ("damage", "money", 0),
        ("cleaning", "money", 0),
        ("meter-hours", None),
        "note=",
    )
    add(
        rental,
        "return-partial",
        "@id:int",
        "asset[]!:assets",
        "at",
        ("damage", "money", 0),
        ("cleaning", "money", 0),
        "note=",
        ("timezone", "help", "IANA timezone the return time is shown in, e.g. Africa/Cairo"),
    )
    add(
        rental,
        "partial-returns",
        "@id:int",
        ("timezone", "help", "IANA timezone return times are shown in, e.g. Africa/Cairo"),
    )
    add(
        rental,
        "fuel-out",
        "@id:int",
        "asset!",
        ("level-percent", "required-int"),
        ("refill-price-per-percent", "required-money"),
    )
    add(
        rental,
        "fuel-in",
        "@id:int",
        "asset!",
        ("level-percent", "required-int"),
        "waive-reason=",
    )
    add(rental, "fuel-waive", "@id:int", "asset!", "reason!")
    add(rental, "fuel-list", "@id:int")
    add(rental, "show", "@id:int")
    add(rental, "list", "status", "instant:overdue-as-of")
    add(
        rental,
        "charge",
        "@id:int",
        ("kind", "choices", ["rental", "late", "damage", "cleaning", "delivery", "other"]),
        ("amount", "required-money"),
        "note=",
    )
    add(
        rental,
        "pay",
        "customer!",
        ("amount", "required-money"),
        ("kind", "choices", ["payment", "refund", "writeoff"], "payment"),
        ("rental", None),
        "method=",
        "note=",
    )
    add(rental, "refund-deposit", "@id:int", ("amount", "required-money"), "method=")
    handover = add(rental, "handover", "@id:int")
    for name in ("extend", "extend-quote"):
        extend = rental.add_parser(name)
        extend.add_argument("id", type=int)
        extend.add_argument("--to", required=True, dest="new_due_at", type=_instant)
    swap = rental.add_parser("swap")
    swap.add_argument("id", type=int)
    swap.add_argument("--from", required=True, dest="broken_asset", metavar="ASSET")
    swap.add_argument("--to", required=True, dest="replacement_asset", metavar="ASSET")
    swap.add_argument("--at", type=_instant)
    swap.add_argument("--deposit-delta", type=_money, default=0)
    swap.add_argument(
        "--charge-dearer",
        action="store_true",
        help="charge the rate increase when the replacement is dearer; "
        "without it the agreed price stays",
    )
    swap.add_argument("--note", default="")
    add_options(handover, _instant, ("width", 72), money=_money)

    maintenance = group("maintenance", "service blocks")
    add(maintenance, "schedule", "asset!", "kind!", "window", ("cost", "money", 0), "note=")
    add(maintenance, "start", "@id:int")
    add(maintenance, "complete", "@id:int", ("cost", "money", None), ("meter-at-service", None))
    add(maintenance, "cancel", "@id:int")
    add(maintenance, "list", "asset", "status")
    maintenance.add_parser("due")
    propose_shape: tuple[Option, ...] = (
        "@asset",
        ("duration-hours", "required-int"),
        "window",
        ("count", 3),
        ("buffer-hours", 0),
        ("workday-start", None),
        ("workday-end", None),
        ("exclude-order", None),
    )
    for name in ("propose", "propose-rows"):
        add(maintenance, name, *propose_shape)
    add(maintenance, "check", "@asset", "window", ("buffer-hours", 0), ("exclude-order", None))

    spare_part = group("spare-part", "workshop spare-parts stock")
    add(
        spare_part,
        "add",
        "code!",
        "name!",
        ("stock", 0),
        ("reorder-level", 0),
        ("unit-cost", "money", 0),
    )
    add(spare_part, "list", "flag:low")
    add(spare_part, "restock", "@code", ("quantity", "required-int"), ("unit-cost", "money", None))
    add(
        spare_part,
        "issue",
        ("order", "required-int"),
        "part!",
        ("quantity", "required-int"),
    )
    add(spare_part, "issues", ("order", "required-int"))

    inspection = group("inspection", "asset inspections")
    add(
        inspection,
        "record",
        "asset!",
        ("result", "choices", ["pass", "fail"]),
        ("damage", "money", 0),
        ("rental", None),
        "note=",
    )
    add(inspection, "list", "asset", ("rental", None))

    transfer = group("transfer", "inter-depot transfers")
    add(transfer, "plan", "asset!", "to-depot!", "window", "note=")
    for name in ("dispatch", "receive", "cancel"):
        add(transfer, name, "@id:int")
    add(transfer, "list", "asset", "status")

    wait = group("waitlist", "waitlist for booked-out assets")
    add(wait, "join", "customer!", "asset!", "window", "note=")
    add(wait, "leave", "@id:int")
    add(wait, "list", "asset", "status")
    add(wait, "promote", "instant:now")

    notification = group("notification", "customer notifications")
    add(notification, "list", "customer!", "flag:unread")
    add(notification, "read", "@id:int")
    for name in ("digest", "digest-text"):
        add(notification, name, "customer", "kind")
    add(notification, "mark-read", "@ids:int+")
