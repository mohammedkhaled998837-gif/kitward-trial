"""Field command dispatch: damage claims and delivery jobs.

Split from kitward.cli_commands at the field-operations seam;
re-exported there so kitward.cli keeps one import surface. No
business rules live here.
"""

from __future__ import annotations

import argparse

from kitward import claims, deliveries, route_planning
from kitward.cli_dispatch_report_support import Command, dispatch_commands
from kitward.cli_dispatch_report_support import Result as Result
from kitward.store import Store

_CLAIMS: dict[str, Command] = {
    "open": (claims.open_claim, "* @rental @asset @claimed insurer policy_ref note"),
    "assess": (claims.assess_claim, "* @id @assessed"),
    "approve": (claims.approve_claim, "* @id"),
    "reject": (claims.reject_claim, "* @id reason"),
    "show": (claims.get_claim, "@id"),
    "list": (claims.list_claims, "rental_id=rental status"),
    "*": (claims.claim_summary, ""),
}

_DELIVERIES: dict[str, Command] = {
    "schedule": (deliveries.schedule_delivery, "* @rental @kind @address @at fee_cents=fee note"),
    "dispatch": (deliveries.dispatch_delivery, "* @id"),
    "complete": (deliveries.complete_delivery, "* @id completed_at=at"),
    "fail": (deliveries.fail_delivery, "* @id reason"),
    "cancel": (deliveries.cancel_delivery, "* @id reason"),
    "list": (deliveries.list_deliveries, "rental_id=rental status on_date=on"),
    "*": (deliveries.delivery_manifest, "@date"),
}


def dispatch_claim(store: Store, actor: str, args: argparse.Namespace) -> Result:
    commands: dict[str, Command] = {
        **_CLAIMS,
        # --taxed yes|no is the mandatory explicit answer; the domain
        # takes the boolean it records on the settlement charge.
        "settle": (
            claims.settle_claim,
            lambda store, args: claims.settle_claim(
                store,
                actor,
                args.id,
                settled_at=args.at,
                taxable=args.taxed == "yes",
            ),
        ),
    }
    return dispatch_commands(store, actor, args, commands)


def dispatch_delivery(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action in {"route", "route-sheet"}:
        route = route_planning.route_for_day(store, args.date, depot_code=args.depot)
        if action == "route-sheet":
            return route_planning.render_route_sheet(route), 0
        return route, 0
    return dispatch_commands(store, actor, args, _DELIVERIES)
