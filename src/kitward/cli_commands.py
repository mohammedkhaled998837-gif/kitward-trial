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
from kitward.cli_dispatch_registry.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime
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
from kitward.cli_dispatch_waitlist import dispatch_waitlist as dispatch_waitlist
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant

Now = Callable[[], datetime]
PricingRule = Callable[[argparse.Namespace], Any]
JsonListFile = Callable[[str], list[Any]]
Result = tuple[Any, int]


def dispatch_reservation(
    store: Store, actor: str, args: argparse.Namespace, *, now: Now, pricing_rule: PricingRule
) -> Result:
    command: str = args.command
    action: str = getattr(args, "action", "")
    if command == "availability":
        return bookings.find_available_assets(
            store, args.starts_at, args.ends_at, depot_code=args.depot
        ), 0
    if action == "quote":
        result = quotes.quote_reservation(
            store,
            args.customer,
            args.starts_at,
            args.ends_at,
            asset_codes=args.assets,
            kit_codes=args.kits,
            pricing_rule=pricing_rule(args),
            now=args.at,
            validity_hours=args.validity_hours,
        )
        return result, 0 if result["bookable"] else 1
    if action == "create":
        return bookings.create_reservation(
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
        ), 0
    if action == "series-preview":
        windows = recurring.series_preview(
            args.starts_at, args.duration_hours, args.occurrences, args.interval_days
        )
        return [
            {
                "occurrence": index,
                "starts_at": format_instant(start),
                "ends_at": format_instant(end),
            }
            for index, (start, end) in enumerate(windows)
        ], 0
    if action == "series-create":
        return recurring.expand_series(
            store,
            actor,
            args.customer,
            args.assets,
            args.kits,
            args.starts_at,
            args.duration_hours,
            args.occurrences,
            interval_days=args.interval_days,
            note=args.note,
        ), 0
    if action == "series-cancel":
        outcomes = recurring.cancel_series(store, actor, args.ids)
        partial = any(outcome["outcome"] == "skipped" for outcome in outcomes)
        return outcomes, 1 if partial else 0
    if action == "confirm":
        return bookings.confirm_reservation(store, actor, args.id), 0
    if action == "cancel":
        return bookings.cancel_reservation(store, actor, args.id), 0
    if action == "show":
        return bookings.get_reservation(store, args.id), 0
    if action == "list":
        return bookings.list_reservations(store, status=args.status, customer_code=args.customer), 0
    expired = bookings.expire_reservations(store, actor, args.now or now())
    return {"expired": expired}, 0


def dispatch_rental(store: Store, actor: str, args: argparse.Namespace, *, now: Now) -> Result:
    action: str = getattr(args, "action", "")
    if action == "checkout":
        return rentals.checkout(
            store,
            actor,
            args.reservation_id,
            args.at or now(),
            deposit_held_cents=args.deposit_held,
            pickup_name=args.pickup,
            pickup_timezone=args.timezone,
        ), 0
    if action == "return":
        return rentals.return_rental(
            store,
            actor,
            args.id,
            args.at or now(),
            damage_cents=args.damage,
            cleaning_cents=args.cleaning,
            meter_hours=args.meter_hours,
            note=args.note,
        ), 0
    if action == "scan":
        return scan.scan_status(store, args.code), 0
    if action == "scan-checkout":
        return scan.scan_checkout(
            store,
            actor,
            args.code,
            args.at or now(),
            deposit_held_cents=args.deposit_held,
            pickup_name=args.pickup,
            pickup_timezone=args.timezone,
        ), 0
    if action == "scan-return":
        return scan.scan_return(
            store,
            actor,
            args.code,
            args.at or now(),
            damage_cents=args.damage,
            cleaning_cents=args.cleaning,
            meter_hours=args.meter_hours,
            note=args.note,
        ), 0
    if action == "return-partial":
        return partial_returns.partial_return(
            store,
            actor,
            args.id,
            args.assets,
            args.at or now(),
            damage_cents=args.damage,
            cleaning_cents=args.cleaning,
            note=args.note,
            display_timezone=args.timezone,
        ), 0
    if action == "partial-returns":
        return partial_returns.list_partial_returns(
            store, args.id, display_timezone=args.timezone
        ), 0
    if action == "fuel-out":
        return fuel_levels.record_fuel_out(
            store, actor, args.id, args.asset, args.level_percent, args.refill_price_per_percent
        ), 0
    if action == "fuel-in":
        return fuel_levels.record_fuel_in(
            store, actor, args.id, args.asset, args.level_percent, waive_reason=args.waive_reason
        ), 0
    if action == "fuel-waive":
        return fuel_levels.waive_fuel_charge(store, actor, args.id, args.asset, args.reason), 0
    if action == "fuel-list":
        return fuel_levels.list_fuel_levels(store, args.id), 0
    if action == "show":
        return ledger.rental_statement(store, args.id), 0
    if action == "list":
        return rentals.list_rentals(store, status=args.status, overdue_as_of=args.overdue_as_of), 0
    if action == "charge":
        return ledger.add_charge(store, actor, args.id, args.kind, args.amount, note=args.note), 0
    if action == "pay":
        return ledger.record_payment(
            store,
            actor,
            args.customer,
            args.amount,
            kind=args.kind,
            rental_id=args.rental,
            method=args.method,
            note=args.note,
        ), 0
    if action == "handover":
        return labels.rental_handover_sheet(store, args.id, width=args.width), 0
    if action == "extend":
        return extensions.extend_rental(store, actor, args.id, args.new_due_at), 0
    if action == "extend-quote":
        quote = extensions.quote_extension(store, args.id, args.new_due_at)
        return quote, 0 if quote["available"] else 1
    if action == "swap":
        return rental_swap.swap_asset(
            store,
            actor,
            args.id,
            args.broken_asset,
            args.replacement_asset,
            args.at or now(),
            deposit_delta_cents=args.deposit_delta,
            note=args.note,
            charge_dearer=args.charge_dearer,
        ), 0
    return ledger.refund_deposit(store, actor, args.id, args.amount, method=args.method), 0


def dispatch_upkeep(store: Store, actor: str, args: argparse.Namespace) -> Result:
    command: str = args.command
    action: str = getattr(args, "action", "")
    if command == "maintenance":
        if action == "schedule":
            return maintenance.schedule_maintenance(
                store,
                actor,
                args.asset,
                args.kind,
                args.starts_at,
                args.ends_at,
                cost_cents=args.cost,
                note=args.note,
            ), 0
        if action == "start":
            return maintenance.start_maintenance(store, actor, args.id), 0
        if action == "complete":
            return maintenance.complete_maintenance(
                store, actor, args.id, cost_cents=args.cost, meter_at_service=args.meter_at_service
            ), 0
        if action == "cancel":
            return maintenance.cancel_maintenance(store, actor, args.id), 0
        if action == "list":
            return maintenance.list_maintenance(store, asset_code=args.asset, status=args.status), 0
        if action in {"propose", "propose-rows"}:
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
        if action == "check":
            result = maintenance_scheduling.check_maintenance_window(
                store,
                args.asset,
                args.starts_at,
                args.ends_at,
                buffer_hours=args.buffer_hours,
                exclude_order_id=args.exclude_order,
            )
            return result, 0 if result["free"] else 1
        return maintenance.maintenance_due(store), 0
    if command == "spare-part":
        if action == "add":
            return spare_parts.add_spare_part(
                store,
                actor,
                args.code,
                args.name,
                stock=args.stock,
                reorder_level=args.reorder_level,
                unit_cost_cents=args.unit_cost,
            ), 0
        if action == "list":
            return spare_parts.list_spare_parts(store, low_only=args.low), 0
        if action == "restock":
            return spare_parts.restock_spare_part(
                store, actor, args.code, args.quantity, unit_cost_cents=args.unit_cost
            ), 0
        if action == "issue":
            return spare_parts.issue_spare_part(
                store, actor, args.order, args.part, args.quantity
            ), 0
        return spare_parts.list_spare_part_issues(store, args.order), 0
    if command == "inspection":
        if action == "record":
            return inspections.record_inspection(
                store,
                actor,
                args.asset,
                args.result,
                damage_cents=args.damage,
                note=args.note,
                rental_id=args.rental,
            ), 0
        return inspections.list_inspections(store, asset_code=args.asset, rental_id=args.rental), 0
    if command == "transfer":
        if action == "plan":
            return transfers.plan_transfer(
                store,
                actor,
                args.asset,
                args.to_depot,
                args.starts_at,
                args.ends_at,
                note=args.note,
            ), 0
        if action == "dispatch":
            return transfers.dispatch_transfer(store, actor, args.id), 0
        if action == "receive":
            return transfers.receive_transfer(store, actor, args.id), 0
        if action == "cancel":
            return transfers.cancel_transfer(store, actor, args.id), 0
        return transfers.list_transfers(store, asset_code=args.asset, status=args.status), 0
    raise ValidationError(f"unknown command {command}", code="bad_command")  # pragma: no cover
