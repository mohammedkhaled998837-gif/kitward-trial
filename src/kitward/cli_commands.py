"""Domain command dispatch for the CLI.

Each function takes the open store, the actor, and the parsed arguments,
calls one domain function, and returns ``(result, exit_status)``. No
business rules live here; exit codes follow kitward.errors. Helpers owned
by kitward.cli (the clock, pricing-rule parsing, JSON file loading) are
passed in so this module never imports the CLI entry point. Operational
dispatchers (payment plans, labels, stocktake, discount codes, meters,
retention, rate cards, disposal, operators) live in
kitward.cli_dispatch_ops and are re-exported here, as is waitlist
dispatch from kitward.cli_dispatch_waitlist, as is registry dispatch
from kitward.cli_dispatch_registry. The action tables run through
the shared dispatch_commands mechanism; a callable spec is only for
the commands whose arguments need real code (the pricing rule, a
rows twin of a computed result); the clock is a spec token. The maintenance proposal
rows twin, whose exit status comes from the unflattened result,
stays explicit below its table.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from kitward import (
    bookings,
    extensions,
    fuel_levels,
    inspections,
    labels,
    ledger,
    maintenance,
    maintenance_scheduling,
    partial_returns,
    quotes,
    recurring,
    rental_swap,
    rentals,
    scan,
    spare_parts,
    transfers,
)
from kitward.cli_dispatch_backoffice import dispatch_accessory as dispatch_accessory
from kitward.cli_dispatch_backoffice import dispatch_cash_drawer as dispatch_cash_drawer
from kitward.cli_dispatch_backoffice import dispatch_customer_group as dispatch_customer_group
from kitward.cli_dispatch_backoffice import dispatch_document as dispatch_document
from kitward.cli_dispatch_backoffice import dispatch_handover as dispatch_handover
from kitward.cli_dispatch_backoffice import dispatch_insurance as dispatch_insurance
from kitward.cli_dispatch_backoffice import dispatch_invoice as dispatch_invoice
from kitward.cli_dispatch_backoffice import dispatch_lost_property as dispatch_lost_property
from kitward.cli_dispatch_backoffice import dispatch_procurement as dispatch_procurement
from kitward.cli_dispatch_backoffice import dispatch_report as dispatch_report
from kitward.cli_dispatch_backoffice import dispatch_service_plan as dispatch_service_plan
from kitward.cli_dispatch_field import dispatch_claim as dispatch_claim
from kitward.cli_dispatch_field import dispatch_delivery as dispatch_delivery
from kitward.cli_dispatch_growth import dispatch_contract_rate as dispatch_contract_rate
from kitward.cli_dispatch_growth import dispatch_credit_control as dispatch_credit_control
from kitward.cli_dispatch_growth import dispatch_customer_tier as dispatch_customer_tier
from kitward.cli_dispatch_growth import dispatch_depot_hours as dispatch_depot_hours
from kitward.cli_dispatch_growth import dispatch_fuel as dispatch_fuel
from kitward.cli_dispatch_growth import dispatch_insurance_claim as dispatch_insurance_claim
from kitward.cli_dispatch_growth import dispatch_payment_reminder as dispatch_payment_reminder
from kitward.cli_dispatch_growth import dispatch_photo as dispatch_photo
from kitward.cli_dispatch_growth import dispatch_quote_followup as dispatch_quote_followup
from kitward.cli_dispatch_growth import dispatch_seasonal as dispatch_seasonal
from kitward.cli_dispatch_growth import dispatch_survey as dispatch_survey
from kitward.cli_dispatch_growth import dispatch_warranty_claim as dispatch_warranty_claim
from kitward.cli_dispatch_ops import dispatch_consumable as dispatch_consumable
from kitward.cli_dispatch_ops import dispatch_deposit_plan as dispatch_deposit_plan
from kitward.cli_dispatch_ops import dispatch_discount_code as dispatch_discount_code
from kitward.cli_dispatch_ops import dispatch_disposal as dispatch_disposal
from kitward.cli_dispatch_ops import dispatch_label as dispatch_label
from kitward.cli_dispatch_ops import dispatch_meter as dispatch_meter
from kitward.cli_dispatch_ops import dispatch_operator as dispatch_operator
from kitward.cli_dispatch_ops import dispatch_payment_plan as dispatch_payment_plan
from kitward.cli_dispatch_ops import dispatch_rate_card as dispatch_rate_card
from kitward.cli_dispatch_ops import dispatch_retention as dispatch_retention
from kitward.cli_dispatch_ops import dispatch_stocktake as dispatch_stocktake
from kitward.cli_dispatch_ops import dispatch_turnaround as dispatch_turnaround
from kitward.cli_dispatch_registry import dispatch_registry as dispatch_registry
from kitward.cli_dispatch_report_support import Command, dispatch_commands
from kitward.cli_dispatch_report_support import Now as Now
from kitward.cli_dispatch_report_support import Result as Result
from kitward.cli_dispatch_waitlist import dispatch_waitlist as dispatch_waitlist
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant

PricingRule = Callable[[argparse.Namespace], Any]
JsonListFile = Callable[[str], list[Any]]


def dispatch_reservation(
    store: Store, actor: str, args: argparse.Namespace, *, now: Now, pricing_rule: PricingRule
) -> Result:
    if args.command == "availability":
        return bookings.find_available_assets(
            store, args.starts_at, args.ends_at, depot_code=args.depot
        ), 0
    commands: dict[str, Command] = {
        "quote": (
            quotes.quote_reservation,
            lambda store, args: quotes.quote_reservation(
                store,
                args.customer,
                args.starts_at,
                args.ends_at,
                asset_codes=args.assets,
                kit_codes=args.kits,
                pricing_rule=pricing_rule(args),
                now=args.at,
                validity_hours=args.validity_hours,
            ),
            "!bookable",
        ),
        "create": (
            bookings.create_reservation,
            lambda store, args: bookings.create_reservation(
                store,
                actor,
                args.customer,
                args.starts_at,
                args.ends_at,
                asset_codes=args.assets,
                kit_codes=args.kits,
                note=args.note,
                pricing_rule=pricing_rule(args),
                damage_waiver_percent=args.damage_waiver_percent,
            ),
        ),
        "series-preview": (
            recurring.series_preview,
            lambda _store, args: [
                {
                    "occurrence": index,
                    "starts_at": format_instant(start),
                    "ends_at": format_instant(end),
                }
                for index, (start, end) in enumerate(
                    recurring.series_preview(
                        args.starts_at, args.duration_hours, args.occurrences, args.interval_days
                    )
                )
            ],
        ),
        "series-create": (
            recurring.expand_series,
            "* @customer @assets @kits @starts_at @duration_hours @occurrences interval_days note",
        ),
        "series-cancel": (
            recurring.cancel_series,
            "* @ids",
            lambda outcomes: any(outcome["outcome"] == "skipped" for outcome in outcomes),
        ),
        "confirm": (bookings.confirm_reservation, "* @id"),
        "cancel": (bookings.cancel_reservation, "* @id"),
        "show": (bookings.get_reservation, "@id"),
        "list": (bookings.list_reservations, "status customer_code=customer"),
        "*": (
            bookings.expire_reservations,
            lambda store, args: {
                "expired": bookings.expire_reservations(store, actor, args.now or now())
            },
        ),
    }
    return dispatch_commands(store, actor, args, commands)


def dispatch_rental(store: Store, actor: str, args: argparse.Namespace, *, now: Now) -> Result:
    checkout_tail = (
        "~at deposit_held_cents=deposit_held pickup_name=pickup "
        "pickup_timezone=timezone deposit_method"
    )
    return_tail = "~at damage_cents=damage cleaning_cents=cleaning meter_hours note"
    commands: dict[str, Command] = {
        "checkout": (rentals.checkout, f"* @reservation_id {checkout_tail}"),
        "return": (rentals.return_rental, f"* @id {return_tail}"),
        "scan": (scan.scan_status, "@code"),
        "scan-checkout": (scan.scan_checkout, f"* @code {checkout_tail}"),
        "scan-return": (scan.scan_return, f"* @code {return_tail}"),
        "return-partial": (
            partial_returns.partial_return,
            "* @id @assets ~at damage_cents=damage cleaning_cents=cleaning "
            "note display_timezone=timezone",
        ),
        "partial-returns": (
            partial_returns.list_partial_returns,
            "@id display_timezone=timezone",
        ),
        "fuel-out": (
            fuel_levels.record_fuel_out,
            "* @id @asset @level_percent @refill_price_per_percent",
        ),
        "fuel-in": (
            fuel_levels.record_fuel_in,
            "* @id @asset @level_percent waive_reason",
        ),
        "fuel-waive": (fuel_levels.waive_fuel_charge, "* @id @asset @reason"),
        "fuel-list": (fuel_levels.list_fuel_levels, "@id"),
        "show": (ledger.rental_statement, "@id"),
        "list": (rentals.list_rentals, "status overdue_as_of"),
        "charge": (
            ledger.add_charge,
            lambda store, args: ledger.add_charge(
                store,
                actor,
                args.id,
                args.kind,
                args.amount,
                note=args.note,
                event_at=args.at,
                taxable=args.taxed == "yes",
                separate=args.separate,
            ),
        ),
        "pay": (
            ledger.record_payment,
            "* @customer @amount kind rental_id=rental method note event_at=at separate",
        ),
        "handover": (labels.rental_handover_sheet, "@id width"),
        "extend": (extensions.extend_rental, "* @id @new_due_at"),
        "extend-quote": (extensions.quote_extension, "@id @new_due_at", "!available"),
        "swap": (
            rental_swap.swap_asset,
            "* @id @broken_asset @replacement_asset ~at "
            "deposit_delta_cents=deposit_delta note charge_dearer",
        ),
        "*": (ledger.refund_deposit, "* @id @amount method"),
    }
    return dispatch_commands(store, actor, args, commands, now=now)


_MAINTENANCE: dict[str, Command] = {
    "schedule": (
        maintenance.schedule_maintenance,
        "* @asset @kind @starts_at @ends_at cost_cents=cost note",
    ),
    "start": (maintenance.start_maintenance, "* @id"),
    "complete": (
        maintenance.complete_maintenance,
        "* @id cost_cents=cost meter_at_service",
    ),
    "cancel": (maintenance.cancel_maintenance, "* @id"),
    "list": (maintenance.list_maintenance, "asset_code=asset status"),
    "check": (
        maintenance_scheduling.check_maintenance_window,
        "@asset @starts_at @ends_at buffer_hours exclude_order_id=exclude_order",
        "!free",
    ),
    "*": (maintenance.maintenance_due, ""),
}

_SPARE_PARTS: dict[str, Command] = {
    "add": (
        spare_parts.add_spare_part,
        "* @code @name stock reorder_level unit_cost_cents=unit_cost",
    ),
    "list": (spare_parts.list_spare_parts, "low_only=low"),
    "restock": (
        spare_parts.restock_spare_part,
        "* @code @quantity unit_cost_cents=unit_cost",
    ),
    "issue": (spare_parts.issue_spare_part, "* @order @part @quantity"),
    "*": (spare_parts.list_spare_part_issues, "@order"),
}

_INSPECTIONS: dict[str, Command] = {
    "record": (
        inspections.record_inspection,
        "* @asset @result damage_cents=damage note rental_id=rental",
    ),
    "*": (inspections.list_inspections, "asset_code=asset rental_id=rental"),
}

_TRANSFERS: dict[str, Command] = {
    "plan": (
        transfers.plan_transfer,
        "* @asset @to_depot @starts_at @ends_at note",
    ),
    "dispatch": (transfers.dispatch_transfer, "* @id"),
    "receive": (transfers.receive_transfer, "* @id"),
    "cancel": (transfers.cancel_transfer, "* @id"),
    "*": (transfers.list_transfers, "asset_code=asset status"),
}

_UPKEEP: dict[str, dict[str, Command]] = {
    "maintenance": _MAINTENANCE,
    "spare-part": _SPARE_PARTS,
    "inspection": _INSPECTIONS,
    "transfer": _TRANSFERS,
}


def dispatch_upkeep(store: Store, actor: str, args: argparse.Namespace) -> Result:
    command: str = args.command
    action: str = getattr(args, "action", "")
    if command == "maintenance" and action in {"propose", "propose-rows"}:
        result = maintenance_scheduling.propose_maintenance_windows(
            store,
            args.asset,
            duration_hours=args.duration_hours,
            earliest=args.starts_at,
            latest=args.ends_at,
            count=args.count,
            buffer_hours=args.buffer_hours,
            workday_start_hour=args.workday_start,
            workday_end_hour=args.workday_end,
            exclude_order_id=args.exclude_order,
        )
        status = 1 if result["proposal_count"] < result["requested_count"] else 0
        if action == "propose-rows":
            return maintenance_scheduling.proposal_rows(result), status
        return result, status
    commands = _UPKEEP.get(command)
    if commands is None:
        raise ValidationError(f"unknown command {command}", code="bad_command")  # pragma: no cover
    return dispatch_commands(store, actor, args, commands)
