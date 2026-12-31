"""Registry command dispatch: depots, categories, assets, customers, kits.

Split from kitward.cli_commands at the registry seam; re-exported
there so kitward.cli keeps one import surface. No business rules
live here. The action tables run through the shared
dispatch_commands mechanism; a callable spec is only for the
commands whose arguments need real code (a literal active/blocked
flag, a rows twin of a computed result, a balance dict). The two
rows twins whose exit status comes from the unflattened result
(location history, kit price) stay explicit below the tables.
"""

from __future__ import annotations

import argparse

from kitward import (
    asset_condition,
    asset_lifecycle,
    asset_location_history,
    asset_replacement,
    asset_reservations_calendar,
    authorized_pickup,
    customers,
    kit_availability,
    kit_pricing,
    labels,
    ledger,
    price_history,
    registry,
    trade_accounts,
)
from kitward.cli_dispatch_report_support import Command, dispatch_commands
from kitward.cli_dispatch_report_support import Result as Result
from kitward.errors import ValidationError
from kitward.store import Store

_DEPOTS: dict[str, Command] = {
    "add": (registry.add_depot, "* @code @name @address"),
    "list": (registry.list_depots, "include_inactive=all"),
    "show": (registry.get_depot, "@code"),
    "activate": (registry.set_depot_active, "* @code =True"),
    "*": (registry.set_depot_active, "* @code =False"),
}

_CATEGORIES: dict[str, Command] = {
    "add": (registry.add_category, "* @code @name"),
    "*": (registry.list_categories, ""),
}

_ASSETS: dict[str, Command] = {
    "add": (
        registry.add_asset,
        "* @code @name @category @depot @daily_rate @deposit @replacement serial meter_hours"
        " service_interval_hours hourly_rate_cents=hourly_rate"
        " half_day_rate_cents=half_day_rate minimum_hours",
    ),
    "list": (registry.list_assets, "depot_code=depot category_code=category status"),
    "show": (registry.get_asset, "@code"),
    "status": (registry.set_asset_status, "* @code @status"),
    "rate": (price_history.record_rate_change, "* @code @daily_rate @reason at"),
    "rate-history": (price_history.rate_history, "@code", "!consistent"),
    "rate-at": (price_history.rate_at, "@code @at"),
    "timeline": (
        asset_lifecycle.asset_timeline,
        "@code starts_at ends_at kinds limit",
    ),
    "timeline-rows": (
        asset_lifecycle.timeline_rows,
        lambda store, args: asset_lifecycle.timeline_rows(
            asset_lifecycle.asset_timeline(
                store,
                args.code,
                starts_at=args.starts_at,
                ends_at=args.ends_at,
                kinds=args.kinds,
                limit=args.limit,
            )
        ),
    ),
    "month-calendar": (
        asset_reservations_calendar.asset_month_calendar,
        "@code @year @month",
    ),
    "month-grid": (
        asset_reservations_calendar.render_month_calendar,
        lambda store, args: asset_reservations_calendar.render_month_calendar(
            asset_reservations_calendar.asset_month_calendar(
                store, args.code, args.year, args.month
            )
        ),
    ),
    "replacement": (
        asset_replacement.asset_replacement,
        "@code as_of=at life_years min_score",
        "candidate",
    ),
    "condition": (
        asset_condition.asset_condition,
        "@code as_of=at window_days compare_days deterioration_threshold",
        "deteriorating",
    ),
    "location-history": (
        asset_location_history.asset_location_history,
        "@code as_of=at",
        "!chain_consistent",
    ),
    "location-at": (asset_location_history.location_at, "@code @at"),
    "*": (registry.update_asset_meter, "* @code @meter_hours"),
}

_KITS: dict[str, Command] = {
    "create": (registry.create_kit, "* @code @name @assets"),
    "list": (registry.list_kits, ""),
    "packing-list": (labels.kit_packing_list, "@code width"),
    "status": (kit_availability.kit_status, "@code at", "!complete"),
    "status-all": (kit_availability.all_kit_statuses, "at", "incomplete"),
    "compare-bundles": (
        kit_pricing.compare_kit_bundles,
        "@codes @starts_at @ends_at bundle_percent bundle_daily_rate_cents=bundle_daily_rate",
        lambda result: result["complete_count"] < result["kit_count"],
    ),
    "*": (registry.get_kit, "@code"),
}


_CUSTOMERS: dict[str, Command] = {
    "add": (
        customers.add_customer,
        "* @code @name contact credit_limit_cents=credit_limit",
    ),
    "list": (customers.list_customers, ""),
    "show": (customers.get_customer, "@code"),
    "pickup-add": (
        authorized_pickup.add_pickup_person,
        "* @code @name @id_kind @id_expires id_reference",
    ),
    "pickup-list": (authorized_pickup.list_pickup_persons, "@code at timezone"),
    "pickup-remove": (authorized_pickup.remove_pickup_person, "* @code @name"),
    "pickup-check": (
        authorized_pickup.check_pickup,
        "@code @name at timezone",
        "!authorized",
    ),
    "balance": (
        ledger.customer_balance_cents,
        lambda store, args: {
            "customer_code": args.code,
            "balance_cents": ledger.customer_balance_cents(store, args.code),
        },
    ),
    "trade-apply": (
        trade_accounts.apply_trade_account,
        "* @code @requested_limit @terms_days note timezone",
    ),
    "trade-approve": (
        trade_accounts.approve_trade_account,
        "* @code @credit_limit @terms_days timezone",
    ),
    "trade-reject": (
        trade_accounts.reject_trade_account,
        "* @code @reason timezone",
    ),
    "trade-show": (trade_accounts.show_trade_account, "@code timezone"),
    "trade-list": (trade_accounts.list_trade_accounts, "status timezone"),
    "block": (customers.set_customer_blocked, "* @code =True"),
    "*": (customers.set_customer_blocked, "* @code =False"),
}


def dispatch_registry(store: Store, actor: str, args: argparse.Namespace) -> Result:
    command: str = args.command
    action: str = getattr(args, "action", "")
    if command == "depot":
        return dispatch_commands(store, actor, args, _DEPOTS)
    if command == "category":
        return dispatch_commands(store, actor, args, _CATEGORIES)
    if command == "asset":
        if action == "location-history-rows":
            history = asset_location_history.asset_location_history(store, args.code, as_of=args.at)
            status = 0 if history["chain_consistent"] else 1
            return asset_location_history.location_rows(history), status
        return dispatch_commands(store, actor, args, _ASSETS)
    if command == "customer":
        return dispatch_commands(store, actor, args, _CUSTOMERS)
    if command == "kit":
        if action in {"price-preview", "price-rows"}:
            result = kit_pricing.kit_price_preview(
                store,
                args.code,
                args.starts_at,
                args.ends_at,
                bundle_percent=args.bundle_percent,
                bundle_daily_rate_cents=args.bundle_daily_rate,
            )
            status = 0 if result["complete"] else 1
            if action == "price-rows":
                return kit_pricing.kit_price_rows(result), status
            return result, status
        return dispatch_commands(store, actor, args, _KITS)
    raise ValidationError(f"unknown command {command}", code="bad_command")  # pragma: no cover
