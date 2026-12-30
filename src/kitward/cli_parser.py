"""Argument definitions for the command-line interface.

Every command, flag and help text lives here; kitward.cli only dispatches
the parsed namespace to one domain function and formats the result.
"""

from __future__ import annotations

import argparse
import os
from datetime import datetime
from functools import partial

from kitward import __version__
from kitward.cli_parser_booking import register_booking
from kitward.cli_parser_field import register_field
from kitward.cli_parser_ops import register_ops, register_system_ops
from kitward.cli_parser_registry import register_registry
from kitward.cli_parser_reports import register_report
from kitward.cli_parser_support import Option, add_command, add_group
from kitward.errors import KitwardError
from kitward.money import parse_money
from kitward.timeparse import parse_instant


def _money(text: str) -> int:
    try:
        return parse_money(text)
    except KitwardError as error:
        raise argparse.ArgumentTypeError(error.message) from error


def _instant(text: str) -> datetime:
    try:
        return parse_instant(text)
    except KitwardError as error:
        raise argparse.ArgumentTypeError(error.message) from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kitward",
        description="Equipment rental and lending operations.",
    )
    parser.add_argument(
        "--db",
        default=os.environ.get("KITWARD_DB", "kitward.db"),
        help="database file (default $KITWARD_DB or kitward.db)",
    )
    parser.add_argument("--log-level", default=None, help="log level (default $KITWARD_LOG_LEVEL)")
    parser.add_argument(
        "--log-format", default=None, help="log format: text or json (default $KITWARD_LOG_FORMAT)"
    )
    parser.add_argument("--actor", default="local", help="actor recorded in the audit trail")
    parser.add_argument("--json", action="store_true", help="machine-readable JSON output")
    parser.add_argument(
        "--format",
        choices=["text", "json", "csv", "table"],
        default="text",
        dest="output_format",
        help="result rendering format (default text; --json means json)",
    )
    parser.add_argument("--version", action="version", version=f"kitward {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create or migrate the database")
    sub.add_parser("health", help="database integrity, counts and operational warnings")
    metrics = sub.add_parser("metrics", help="status counts and money totals")
    metrics.add_argument("--prometheus", action="store_true", help="Prometheus text exposition")

    register_registry(sub, _money=_money, _instant=_instant)
    register_booking(sub, _money=_money, _instant=_instant)
    register_field(sub, _money=_money, _instant=_instant)
    register_report(sub, _instant=_instant)
    group = partial(add_group, sub)
    add = partial(add_command, instant=_instant, money=_money)
    invoice = group("invoice", "rental invoices")
    invoice_shape: tuple[Option, ...] = (
        "@rental:int",
        ("tax-percent", None, "your country's tax rate; no default, not set until entered"),
        "at",
        ("terms-days", None, "your payment terms in days; no default, not set until entered"),
    )
    for name in ("show", "text", "csv"):
        add(invoice, name, *invoice_shape)

    vendor = group("vendor", "suppliers")
    add(vendor, "create", "code!", "name!", "email=", ("lead-time-days", 0))
    add(vendor, "list", "flag:include-inactive")
    for name in ("show", "deactivate"):
        add(vendor, name, "@code")

    order = group("purchase-order", "purchase orders")
    add(
        order,
        "create",
        "vendor!",
        ("file", "required-help", "JSON list of order lines"),
        "instant:expected-at",
        "note=",
    )
    add(order, "place", "@id:int", "instant:ordered-at")
    add(order, "receive", "@id:int", "depot!", ("file", "required-help", "JSON list of receipts"))
    add(order, "cancel", "@id:int", "reason=")
    add(order, "show", "@id:int")
    add(order, "list", "vendor", "status")
    order.add_parser("summary")

    cross_hire = group("cross-hire", "supplier assets hired in for a booking")
    add(
        cross_hire,
        "create",
        "vendor!",
        ("reservation", "required-int"),
        "description!",
        "instant!:starts-at",
        "instant!:supplier-return-due",
        ("supplier-cost", "required-money"),
        ("customer-charge", "required-money"),
        "supplier-ref=",
        "note=",
    )
    add(cross_hire, "list", "status", "flag:overdue", "as-of")
    add(cross_hire, "show", "@id:int", "as-of")
    for name in ("receive", "return"):
        add(cross_hire, name, "@id:int", "at")
    add(cross_hire, "cancel", "@id:int", "reason=")

    service_plan = group("service-plan", "preventive service plans")
    add(
        service_plan,
        "create",
        "asset!",
        "name!",
        ("interval-days", "required-int"),
        ("interval-meter", None),
        "instant:last-done-at",
    )
    add(service_plan, "list", "asset", "flag:include-inactive")
    for name in ("show", "deactivate"):
        add(service_plan, name, "@id:int")
    for name in ("due", "generate"):
        add(service_plan, name, "as-of")

    register_ops(sub, _money=_money, _instant=_instant)
    register_system_ops(sub, _instant=_instant)

    return parser
