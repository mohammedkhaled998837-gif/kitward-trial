"""Dispatch for warranty, billing, customer and contract commands.

Each function takes the open store, the actor, and the parsed arguments,
calls one domain function, and returns ``(result, exit_status)``. No
business rules live here; exit codes follow kitward.errors. The action
tables run through the shared dispatch_commands mechanism; a callable
spec is only for the commands whose arguments need real code (a JSON
file read first, a window tuple, a rows twin of a computed result).
"""

from __future__ import annotations

import argparse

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
from kitward.cli_dispatch_report_support import Command, dispatch_commands
from kitward.cli_dispatch_report_support import Result as Result
from kitward.store import Store

_WARRANTY_CLAIMS: dict[str, Command] = {
    "open": (warranty_claims.open_claim, "* @asset @description @claimed at"),
    "list": (warranty_claims.list_claims, "@asset status"),
    "resolve": (
        warranty_claims.resolve_claim,
        "* @id approved_cents=approved rejected note at",
    ),
    "*": (warranty_claims.claim_summary, "@asset", "open_claimed_cents"),
}


def dispatch_warranty_claim(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _WARRANTY_CLAIMS)


_SEASONAL: dict[str, Command] = {
    "validate": (
        seasonal_pricing.validate_seasonal_calendar,
        lambda _store, args: seasonal_pricing.validate_seasonal_calendar(
            _json_mapping_file(args.calendar_file)
        ),
    ),
    "preview": (seasonal_pricing.price_preview, "@customer @assets W +calendar_file"),
    "*": (
        seasonal_pricing.season_on,
        lambda _store, args: seasonal_pricing.season_on(
            _json_mapping_file(args.calendar_file), args.date
        ),
        lambda result: not result,
    ),
}


def dispatch_seasonal(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _SEASONAL)


_CREDIT_CONTROL: dict[str, Command] = {
    "apply-holds": (credit_control.apply_holds, "* @threshold_days as_of=at"),
    "*": (
        credit_control.credit_control_report,
        "as_of=at threshold_days",
        "recommended_holds",
    ),
}


def dispatch_credit_control(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _CREDIT_CONTROL)


_FUEL: dict[str, Command] = {
    "purchase": (
        fuel_tracking.record_purchase,
        "* @asset @millilitres @cost at supplier note",
    ),
    "purchases": (fuel_tracking.list_purchases, "@starts_at @ends_at asset_code=asset"),
    "*": (
        fuel_tracking.fuel_report,
        "@starts_at @ends_at asset_code=asset max_millilitres_per_hour=max_ml_per_hour",
        "anomaly_count",
    ),
}


def dispatch_fuel(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _FUEL)


_SURVEYS: dict[str, Command] = {
    "record": (customer_surveys.record_survey, "* @rental @score comment at"),
    "list": (customer_surveys.list_surveys, "customer_code=customer max_score"),
    "summary": (customer_surveys.survey_summary, "starts_at ends_at"),
    "*": (customer_surveys.low_score_followups, "threshold", "count"),
}


def dispatch_survey(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _SURVEYS)


_DEPOT_HOURS: dict[str, Command] = {
    "validate": (
        depot_hours.validate_hours,
        lambda _store, args: depot_hours.validate_hours(_json_mapping_file(args.hours_file)),
    ),
    "check": (depot_hours.check_open, "+hours_file @depot at", "!open"),
    "next": (
        depot_hours.next_opening,
        "+hours_file @depot at",
        lambda result: not (result["open"] or result["next_opening_at"]),
    ),
    "day": (depot_hours.day_schedule, "+hours_file @depot @date"),
    "status": (
        depot_hours.all_depot_statuses,
        "+hours_file at",
        lambda result: any(not row["open"] for row in result["depots"]),
    ),
    "*": (
        depot_hours.delivery_warnings,
        "+hours_file @date depot_code=depot closing_lead_minutes",
        "warning_count",
    ),
}


def dispatch_depot_hours(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _DEPOT_HOURS)


def dispatch_quote_followup(store: Store, actor: str, args: argparse.Namespace) -> Result:
    # The record spec captures the actor: its window is one tuple
    # argument, which the token spec cannot build.
    commands: dict[str, Command] = {
        "record": (
            quote_followup.record_quote_sent,
            lambda store, args: quote_followup.record_quote_sent(
                store,
                actor,
                args.customer,
                args.assets,
                (args.starts_at, args.ends_at),
                args.total,
                sent_at=args.sent_at,
                note=args.note,
                validity_hours=args.validity_hours,
            ),
        ),
        "list": (quote_followup.list_quotes, "customer_code=customer status"),
        "due": (
            quote_followup.followup_list,
            "due_after_hours customer_code=customer",
            "count",
        ),
        "lost": (quote_followup.mark_quote_lost, "* @id @reason"),
        "*": (quote_followup.conversion_summary, "customer_code=customer"),
    }
    return dispatch_commands(store, actor, args, commands)


_PHOTOS: dict[str, Command] = {
    "register": (
        asset_photos.register_photo,
        "* @asset @reference @kind at rental_id=rental note",
    ),
    "list": (asset_photos.list_photos, "@asset kind rental_id=rental"),
    "*": (asset_photos.missing_pairs, "rental_id=rental", "incomplete_rentals"),
}


def dispatch_photo(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _PHOTOS)


_CUSTOMER_TIERS: dict[str, Command] = {
    "validate": (
        customer_tiers.validate_tiers,
        lambda _store, args: customer_tiers.validate_tiers(_json_mapping_file(args.tiers_file)),
    ),
    "show": (customer_tiers.customer_tier, "+tiers_file @customer as_of=at"),
    "rows": (
        customer_tiers.tier_rows,
        lambda store, args: customer_tiers.tier_rows(
            customer_tiers.tier_report(
                store,
                _json_mapping_file(args.tiers_file),
                as_of=args.at,
                upgrade_threshold_percent=args.upgrade_threshold_percent,
            )
        ),
    ),
    "*": (customer_tiers.tier_report, "+tiers_file as_of=at upgrade_threshold_percent"),
}


def dispatch_customer_tier(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _CUSTOMER_TIERS)


_INSURANCE_CLAIMS: dict[str, Command] = {
    "file": (
        asset_insurance_claims.file_claim,
        "* @asset @description @claimed @incident_at filed_at reference",
    ),
    "list": (asset_insurance_claims.list_claims, "asset_code=asset status"),
    "settle": (
        asset_insurance_claims.settle_claim,
        "* @id approved_cents=approved rejected note at",
    ),
    "*": (
        asset_insurance_claims.claim_summary,
        "asset_code=asset",
        "open_claimed_cents",
    ),
}


def dispatch_insurance_claim(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _INSURANCE_CLAIMS)


_REMINDERS: dict[str, Command] = {
    "schedule": (
        payment_reminders.reminder_schedule,
        "as_of=at repeat_days",
        "totals.due_count",
    ),
    "record": (
        payment_reminders.record_reminder_sent,
        "* @customer at channel note repeat_days",
    ),
    "list": (payment_reminders.list_reminders, "customer_code=customer level"),
    "*": (payment_reminders.reminder_summary, "starts_at ends_at"),
}


def dispatch_payment_reminder(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _REMINDERS)


_CONTRACT_RATES: dict[str, Command] = {
    "record": (
        contract_rates.record_contract,
        "* @customer @category @starts_at @ends_at percent daily_rate_cents=daily_rate"
        " reference note",
    ),
    "list": (
        contract_rates.list_contracts,
        "customer_code=customer category_code=category as_of=at",
    ),
    "expiring": (
        contract_rates.expiring_contracts,
        "within_days as_of=at",
        "unrenewed_count",
    ),
    "*": (
        contract_rates.price_preview,
        "@customer @assets @starts_at @ends_at",
    ),
}


def dispatch_contract_rate(store: Store, actor: str, args: argparse.Namespace) -> Result:
    return dispatch_commands(store, actor, args, _CONTRACT_RATES)
