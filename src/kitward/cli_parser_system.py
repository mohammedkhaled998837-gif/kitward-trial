"""System command groups for the command-line interface.

Split from kitward.cli_parser_ops at the system seam: doctor, export,
import, backup, restore and audit. Re-exported from
kitward.cli_parser_ops, and kitward.cli_parser.build_parser registers
these in place, so command order and behaviour are unchanged.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime

from kitward.cli_parser_support import Option, add_options

# SQLite binds signed 64-bit integers only; a larger Python int reaches
# the driver as a raw OverflowError, so audit filters are range-checked
# while parsing, before any value is converted or rendered.
_SQLITE_INT_MIN = -(2**63)
_SQLITE_INT_MAX = 2**63 - 1


def _sqlite_int(text: str) -> int:
    stripped = text.strip()
    body = stripped[1:] if stripped[:1] in {"+", "-"} else stripped
    digits = body.replace("_", "")
    if digits.isascii() and digits.isdigit() and len(digits.lstrip("0")) > 19:
        raise argparse.ArgumentTypeError("value out of range")
    try:
        value = int(text)
    except ValueError:
        if digits.isdigit():
            raise argparse.ArgumentTypeError("value out of range") from None
        raise argparse.ArgumentTypeError("expected an integer") from None
    if not _SQLITE_INT_MIN <= value <= _SQLITE_INT_MAX:
        raise argparse.ArgumentTypeError("value out of range")
    return value


def register_system_ops(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    _instant: Callable[[str], datetime],
) -> None:
    def add(name: str, help_text: str, *options: Option) -> None:
        add_options(sub.add_parser(name, help=help_text), _instant, *options)

    add("doctor", "operational health checks", "at")
    add(
        "export",
        "export a table as CSV or JSON",
        "@table",
        ("format", "choices", ["csv", "json"], "json"),
        ("out", "help", "write to this file instead of stdout"),
    )
    add(
        "import",
        "import depots/customers/categories/assets",
        "@table",
        "@file",
        ("format", "choices", ["csv", "json"], None),
        ("dry-run", "flag-help", "check the file and write nothing"),
    )
    add("backup", "verified database backup", "@destination", "flag:overwrite")
    add("restore", "restore a verified backup", "@source", "@destination", "flag:overwrite")
    add("web", "counter screen on 127.0.0.1", ("port", 8767))

    audit = sub.add_parser("audit", help="audit trail").add_subparsers(dest="action", required=True)
    listing = audit.add_parser("list")
    listing.add_argument("--entity")
    listing.add_argument("--id", type=_sqlite_int, default=None)
    listing.add_argument("--limit", type=_sqlite_int, default=100)
