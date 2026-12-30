"""Commerce command dispatch: invoices, vendors, purchase orders, cross-hire.

Split from kitward.cli_dispatch_backoffice at the commerce seam;
re-exported there so kitward.cli_commands keeps one import surface.
No business rules live here.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from kitward import cross_hire, invoices, procurement, receiving, vendors
from kitward.cli_dispatch_report_support import Command, dispatch_commands
from kitward.store import Store

JsonListFile = Callable[[str], list[Any]]
Result = tuple[Any, int]

_VENDORS: dict[str, Command] = {
    "create": (
        vendors.create_vendor,
        "* @code @name contact_email=email lead_time_days",
    ),
    "list": (vendors.list_vendors, "include_inactive"),
    "show": (vendors.get_vendor, "@code"),
    "*": (vendors.deactivate_vendor, "* @code"),
}


def dispatch_invoice(store: Store, _actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    invoice = invoices.build_invoice(
        store,
        args.rental,
        tax_percent=args.tax_percent,
        issued_at=args.at,
        payment_terms_days=args.terms_days,
    )
    if action == "text":
        return invoices.render_invoice_text(invoice), 0
    if action == "csv":
        return invoices.render_invoice_csv(invoice), 0
    return invoice, 0


def dispatch_procurement(
    store: Store, actor: str, args: argparse.Namespace, *, json_list_file: JsonListFile
) -> Result:
    if args.command == "vendor":
        return dispatch_commands(store, actor, args, _VENDORS)
    if args.command == "cross-hire":
        cross_hires: dict[str, Command] = {
            "create": (
                cross_hire.create_cross_hire,
                "* vendor_code=vendor reservation_id=reservation description "
                "starts_at supplier_return_due_at=supplier_return_due "
                "supplier_cost_cents=supplier_cost customer_charge_cents=customer_charge "
                "supplier_ref note",
            ),
            "list": (cross_hire.list_cross_hires, "status overdue as_of"),
            "show": (cross_hire.get_cross_hire, "@id as_of"),
            "receive": (cross_hire.receive_cross_hire, "* @id at"),
            "return": (cross_hire.return_cross_hire, "* @id at"),
            "cancel": (cross_hire.cancel_cross_hire, "* @id reason"),
            "*": (cross_hire.list_cross_hires, "status overdue as_of"),
        }
        return dispatch_commands(store, actor, args, cross_hires)
    orders: dict[str, Command] = {
        "create": (
            procurement.create_purchase_order,
            lambda s, a: procurement.create_purchase_order(
                s,
                actor,
                a.vendor,
                json_list_file(a.file),
                expected_at=a.expected_at,
                note=a.note,
            ),
        ),
        "place": (procurement.place_purchase_order, "* @id @ordered_at"),
        "receive": (
            receiving.receive_purchase_order,
            lambda s, a: receiving.receive_purchase_order(
                s, actor, a.id, json_list_file(a.file), a.depot
            ),
        ),
        "cancel": (procurement.cancel_purchase_order, "* @id reason"),
        "show": (procurement.get_purchase_order, "@id"),
        "list": (procurement.list_purchase_orders, "vendor_code=vendor status"),
        "*": (procurement.purchase_order_summary, ""),
    }
    return dispatch_commands(store, actor, args, orders)
