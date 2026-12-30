"""Service-plan command dispatch.

Split from kitward.cli_dispatch_backoffice at the service-plan seam;
re-exported there so kitward.cli_commands and kitward.cli keep one
import surface. No business rules live here.
"""

from __future__ import annotations

import argparse
from typing import Any

from kitward import service_plans
from kitward.cli_dispatch_report_support import Command, dispatch_commands
from kitward.store import Store

Result = tuple[Any, int]

_PLANS: dict[str, Command] = {
    "create": (
        service_plans.create_plan,
        "* @asset @name @interval_days interval_meter last_done_at",
    ),
    "list": (
        service_plans.list_plans,
        lambda store, args: service_plans.list_plans(
            store, asset_code=args.asset, active_only=not args.include_inactive
        ),
    ),
    "show": (service_plans.get_plan, "@id"),
    "deactivate": (service_plans.deactivate_plan, "* @id"),
    "due": (service_plans.due_plans, "as_of", lambda due: bool(due)),
    "*": (
        service_plans.generate_due_orders,
        "* as_of",
        "skipped",
    ),
}


def dispatch_service_plan(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _PLANS)
