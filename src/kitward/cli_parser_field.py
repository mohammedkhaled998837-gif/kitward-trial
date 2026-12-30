"""Field command arguments: damage claims and delivery jobs.

Split from kitward.cli_parser at the field-operations seam; registered
at the same position so command order and help are unchanged.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime
from functools import partial

from kitward.cli_parser_support import add_command, add_group


def register_field(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    _money: Callable[[str], int],
    _instant: Callable[[str], datetime],
) -> None:
    group = partial(add_group, sub)
    add = partial(add_command, instant=_instant, money=_money)

    claim = group("claim", "damage claims")
    add(
        claim,
        "open",
        ("rental", "required-int"),
        "asset!",
        ("claimed", "required-money"),
        "insurer=",
        "policy-ref=",
        "note=",
    )
    add(claim, "assess", "@id:int", ("assessed", "required-money"))
    add(claim, "approve", "@id:int")
    add(claim, "reject", "@id:int", "reason=")
    add(claim, "settle", "@id:int", "at")
    add(claim, "show", "@id:int")
    add(claim, "list", ("rental", None), "status")
    claim.add_parser("summary")

    delivery = group("delivery", "delivery and collection jobs")
    add(
        delivery,
        "schedule",
        ("rental", "required-int"),
        ("kind", "choices", ["delivery", "collection"]),
        "address!",
        "instant!:at",
        ("fee", "money", 0),
        "note=",
    )
    add(delivery, "dispatch", "@id:int")
    add(delivery, "complete", "@id:int", "at")
    for name in ("fail", "cancel"):
        add(delivery, name, "@id:int", "reason=")
    add(delivery, "list", ("rental", None), "status", ("on", "help", "UTC date, YYYY-MM-DD"))
    manifest = delivery.add_parser("manifest")
    manifest.add_argument("date", help="UTC date, YYYY-MM-DD")
    for name in ("route", "route-sheet"):
        add(delivery, name, ("date", "required-help", "UTC date, YYYY-MM-DD"), "depot")
