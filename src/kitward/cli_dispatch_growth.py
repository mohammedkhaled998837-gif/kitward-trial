"""Dispatch for warranty, billing, customer and contract commands.

Each function takes the open store, the actor, and the parsed arguments,
calls one domain function, and returns ``(result, exit_status)``. No
business rules live here; exit codes follow kitward.errors.
"""

from __future__ import annotations

import argparse
from typing import Any

from kitward import (
    asset_insurance_claims,
    asset_photos,
    contract_rates,
    credit_control,
    customer_surveys,
    customer_tiers,
    depot_hours,
    fuel_tracking,
    payment_reminders,
    quote_followup,
    seasonal_pricing,
    warranty_claims,
)
from kitward.cli_dispatch_ops import _json_mapping_file
from kitward.store import Store

Result = tuple[Any, int]


def dispatch_warranty_claim(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action == "open":
        return warranty_claims.open_claim(
            store, actor, args.asset, args.description, args.claimed, at=args.at
        ), 0
    if action == "list":
        return warranty_claims.list_claims(store, args.asset, status=args.status), 0
    if action == "resolve":
        return warranty_claims.resolve_claim(
            store,
            actor,
            args.id,
            approved_cents=args.approved,
            rejected=args.rejected,
            note=args.note,
            at=args.at,
        ), 0
    result = warranty_claims.claim_summary(store, args.asset)
    return result, 1 if result["open_claimed_cents"] else 0


def dispatch_seasonal(store: Store, _actor: str, args: argparse.Namespace) -> Result:
    calendar = _json_mapping_file(args.calendar_file)
    action: str = getattr(args, "action", "")
    if action == "validate":
        return seasonal_pricing.validate_seasonal_calendar(calendar), 0
    if action == "preview":
        return seasonal_pricing.price_preview(
            store, args.customer, args.assets, args.starts_at, args.ends_at, calendar
        ), 0
    result = seasonal_pricing.season_on(calendar, args.date)
    return result, 0 if result else 1


def dispatch_credit_control(store: Store, actor: str, args: argparse.Namespace) -> Result:
    if args.action == "apply-holds":
        return credit_control.apply_holds(store, actor, args.threshold_days, as_of=args.at), 0
    result = credit_control.credit_control_report(
        store, as_of=args.at, threshold_days=args.threshold_days
    )
    return result, 1 if result["recommended_holds"] else 0


def dispatch_fuel(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action == "purchase":
        return fuel_tracking.record_purchase(
            store,
            actor,
            args.asset,
            args.millilitres,
            args.cost,
            at=args.at,
            supplier=args.supplier,
            note=args.note,
        ), 0
    if action == "purchases":
        return fuel_tracking.list_purchases(
            store, args.starts_at, args.ends_at, asset_code=args.asset
        ), 0
    result = fuel_tracking.fuel_report(
        store,
        args.starts_at,
        args.ends_at,
        asset_code=args.asset,
        max_millilitres_per_hour=args.max_ml_per_hour,
    )
    return result, 1 if result["anomaly_count"] else 0


def dispatch_survey(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action == "record":
        return customer_surveys.record_survey(
            store, actor, args.rental, args.score, comment=args.comment, at=args.at
        ), 0
    if action == "list":
        return customer_surveys.list_surveys(
            store, customer_code=args.customer, max_score=args.max_score
        ), 0
    if action == "summary":
        return customer_surveys.survey_summary(
            store, starts_at=args.starts_at, ends_at=args.ends_at
        ), 0
    result = customer_surveys.low_score_followups(store, threshold=args.threshold)
    return result, 1 if result["count"] else 0


def dispatch_depot_hours(store: Store, _actor: str, args: argparse.Namespace) -> Result:
    hours = _json_mapping_file(args.hours_file)
    action: str = getattr(args, "action", "")
    if action == "validate":
        return depot_hours.validate_hours(hours), 0
    if action == "check":
        result = depot_hours.check_open(store, hours, args.depot, at=args.at)
        return result, 0 if result["open"] else 1
    if action == "next":
        result = depot_hours.next_opening(store, hours, args.depot, at=args.at)
        return result, 0 if result["open"] or result["next_opening_at"] else 1
    if action == "day":
        return depot_hours.day_schedule(store, hours, args.depot, args.date), 0
    if action == "status":
        result = depot_hours.all_depot_statuses(store, hours, at=args.at)
        closed = any(not row["open"] for row in result["depots"])
        return result, 1 if closed else 0
    result = depot_hours.delivery_warnings(
        store,
        hours,
        args.date,
        depot_code=args.depot,
        closing_lead_minutes=args.closing_lead_minutes,
    )
    return result, 1 if result["warning_count"] else 0


def dispatch_quote_followup(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action == "record":
        return quote_followup.record_quote_sent(
            store,
            actor,
            args.customer,
            args.assets,
            (args.starts_at, args.ends_at),
            args.total,
            sent_at=args.sent_at,
            note=args.note,
            validity_hours=args.validity_hours,
        ), 0
    if action == "list":
        return quote_followup.list_quotes(store, customer_code=args.customer, status=args.status), 0
    if action == "due":
        result = quote_followup.followup_list(
            store, due_after_hours=args.due_after_hours, customer_code=args.customer
        )
        return result, 1 if result["count"] else 0
    if action == "lost":
        return quote_followup.mark_quote_lost(store, actor, args.id, args.reason), 0
    return quote_followup.conversion_summary(store, customer_code=args.customer), 0


def dispatch_photo(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action == "register":
        return asset_photos.register_photo(
            store,
            actor,
            args.asset,
            args.reference,
            args.kind,
            at=args.at,
            rental_id=args.rental,
            note=args.note,
        ), 0
    if action == "list":
        return asset_photos.list_photos(store, args.asset, kind=args.kind, rental_id=args.rental), 0
    result = asset_photos.missing_pairs(store, rental_id=args.rental)
    return result, 1 if result["incomplete_rentals"] else 0


def dispatch_customer_tier(store: Store, _actor: str, args: argparse.Namespace) -> Result:
    tiers = _json_mapping_file(args.tiers_file)
    action: str = getattr(args, "action", "")
    if action == "validate":
        return customer_tiers.validate_tiers(tiers), 0
    if action == "show":
        return customer_tiers.customer_tier(store, tiers, args.customer, as_of=args.at), 0
    result = customer_tiers.tier_report(
        store,
        tiers,
        as_of=args.at,
        upgrade_threshold_percent=args.upgrade_threshold_percent,
    )
    if action == "rows":
        return customer_tiers.tier_rows(result), 0
    return result, 0


def dispatch_insurance_claim(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action == "file":
        return asset_insurance_claims.file_claim(
            store,
            actor,
            args.asset,
            args.description,
            args.claimed,
            args.incident_at,
            filed_at=args.filed_at,
            reference=args.reference,
        ), 0
    if action == "list":
        return asset_insurance_claims.list_claims(
            store, asset_code=args.asset, status=args.status
        ), 0
    if action == "settle":
        return asset_insurance_claims.settle_claim(
            store,
            actor,
            args.id,
            approved_cents=args.approved,
            rejected=args.rejected,
            note=args.note,
            at=args.at,
        ), 0
    result = asset_insurance_claims.claim_summary(store, asset_code=args.asset)
    return result, 1 if result["open_claimed_cents"] else 0


def dispatch_payment_reminder(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action == "schedule":
        result = payment_reminders.reminder_schedule(
            store, as_of=args.at, repeat_days=args.repeat_days
        )
        return result, 1 if result["totals"]["due_count"] else 0
    if action == "record":
        return payment_reminders.record_reminder_sent(
            store,
            actor,
            args.customer,
            at=args.at,
            channel=args.channel,
            note=args.note,
            repeat_days=args.repeat_days,
        ), 0
    if action == "list":
        return payment_reminders.list_reminders(
            store, customer_code=args.customer, level=args.level
        ), 0
    return payment_reminders.reminder_summary(
        store, starts_at=args.starts_at, ends_at=args.ends_at
    ), 0


def dispatch_contract_rate(store: Store, actor: str, args: argparse.Namespace) -> Result:
    action: str = getattr(args, "action", "")
    if action == "record":
        return contract_rates.record_contract(
            store,
            actor,
            args.customer,
            args.category,
            args.starts_at,
            args.ends_at,
            percent=args.percent,
            daily_rate_cents=args.daily_rate,
            reference=args.reference,
            note=args.note,
        ), 0
    if action == "list":
        return contract_rates.list_contracts(
            store,
            customer_code=args.customer,
            category_code=args.category,
            as_of=args.at,
        ), 0
    if action == "expiring":
        result = contract_rates.expiring_contracts(
            store, within_days=args.within_days, as_of=args.at
        )
        return result, 1 if result["unrenewed_count"] else 0
    return contract_rates.price_preview(
        store, args.customer, args.assets, args.starts_at, args.ends_at
    ), 0
