"""Registry command dispatch: depots, categories, assets, customers, kits.

Split from kitward.cli_commands at the registry seam; re-exported
there so kitward.cli keeps one import surface. No business rules
live here.
"""

from __future__ import annotations

import argparse
from typing import Any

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
from kitward.errors import ValidationError
from kitward.store import Store

Result = tuple[Any, int]


def dispatch_registry(store: Store, actor: str, args: argparse.Namespace) -> Result:
    command: str = args.command
    action: str = getattr(args, "action", "")
    if command == "depot":
        if action == "add":
            return registry.add_depot(store, actor, args.code, args.name, args.address), 0
        if action == "list":
            return registry.list_depots(store, include_inactive=args.all), 0
        if action == "show":
            return registry.get_depot(store, args.code), 0
        return registry.set_depot_active(store, actor, args.code, action == "activate"), 0
    if command == "category":
        if action == "add":
            return registry.add_category(store, actor, args.code, args.name), 0
        return registry.list_categories(store), 0
    if command == "asset":
        if action == "add":
            return registry.add_asset(
                store,
                actor,
                args.code,
                args.name,
                args.category,
                args.depot,
                args.daily_rate,
                args.deposit,
                args.replacement,
                serial=args.serial,
                meter_hours=args.meter_hours,
                service_interval_hours=args.service_interval_hours,
                hourly_rate_cents=args.hourly_rate,
                half_day_rate_cents=args.half_day_rate,
                minimum_hours=args.minimum_hours,
            ), 0
        if action == "list":
            return registry.list_assets(
                store, depot_code=args.depot, category_code=args.category, status=args.status
            ), 0
        if action == "show":
            return registry.get_asset(store, args.code), 0
        if action == "status":
            return registry.set_asset_status(store, actor, args.code, args.status), 0
        if action == "rate":
            return price_history.record_rate_change(
                store, actor, args.code, args.daily_rate, args.reason, at=args.at
            ), 0
        if action == "rate-history":
            history = price_history.rate_history(store, args.code)
            return history, 0 if history["consistent"] else 1
        if action == "rate-at":
            return price_history.rate_at(store, args.code, args.at), 0
        if action in {"timeline", "timeline-rows"}:
            timeline = asset_lifecycle.asset_timeline(
                store,
                args.code,
                starts_at=args.starts_at,
                ends_at=args.ends_at,
                kinds=args.kinds,
                limit=args.limit,
            )
            if action == "timeline-rows":
                return asset_lifecycle.timeline_rows(timeline), 0
            return timeline, 0
        if action in {"month-calendar", "month-grid"}:
            calendar = asset_reservations_calendar.asset_month_calendar(
                store, args.code, args.year, args.month
            )
            if action == "month-grid":
                return asset_reservations_calendar.render_month_calendar(calendar), 0
            return calendar, 0
        if action == "replacement":
            result = asset_replacement.asset_replacement(
                store,
                args.code,
                as_of=args.at,
                life_years=args.life_years,
                min_score=args.min_score,
            )
            return result, 1 if result["candidate"] else 0
        if action == "condition":
            result = asset_condition.asset_condition(
                store,
                args.code,
                as_of=args.at,
                window_days=args.window_days,
                compare_days=args.compare_days,
                deterioration_threshold=args.deterioration_threshold,
            )
            return result, 1 if result["deteriorating"] else 0
        if action in {"location-history", "location-history-rows"}:
            history = asset_location_history.asset_location_history(store, args.code, as_of=args.at)
            status = 0 if history["chain_consistent"] else 1
            if action == "location-history-rows":
                return asset_location_history.location_rows(history), status
            return history, status
        if action == "location-at":
            return asset_location_history.location_at(store, args.code, args.at), 0
        return registry.update_asset_meter(store, actor, args.code, args.meter_hours), 0
    if command == "customer":
        if action == "add":
            return customers.add_customer(
                store,
                actor,
                args.code,
                args.name,
                contact=args.contact,
                credit_limit_cents=args.credit_limit,
            ), 0
        if action == "list":
            return customers.list_customers(store), 0
        if action == "show":
            return customers.get_customer(store, args.code), 0
        if action == "pickup-add":
            return authorized_pickup.add_pickup_person(
                store,
                actor,
                args.code,
                args.name,
                args.id_kind,
                args.id_expires,
                id_reference=args.id_reference,
            ), 0
        if action == "pickup-list":
            return authorized_pickup.list_pickup_persons(
                store, args.code, at=args.at, timezone=args.timezone
            ), 0
        if action == "pickup-remove":
            return authorized_pickup.remove_pickup_person(store, actor, args.code, args.name), 0
        if action == "pickup-check":
            result = authorized_pickup.check_pickup(
                store, args.code, args.name, at=args.at, timezone=args.timezone
            )
            return result, 0 if result["authorized"] else 1
        if action == "balance":
            cents = ledger.customer_balance_cents(store, args.code)
            return {"customer_code": args.code, "balance_cents": cents}, 0
        if action == "trade-apply":
            return trade_accounts.apply_trade_account(
                store,
                actor,
                args.code,
                args.requested_limit,
                args.terms_days,
                note=args.note,
                timezone=args.timezone,
            ), 0
        if action == "trade-approve":
            return trade_accounts.approve_trade_account(
                store,
                actor,
                args.code,
                args.credit_limit,
                args.terms_days,
                timezone=args.timezone,
            ), 0
        if action == "trade-reject":
            return trade_accounts.reject_trade_account(
                store, actor, args.code, args.reason, timezone=args.timezone
            ), 0
        if action == "trade-show":
            return trade_accounts.show_trade_account(store, args.code, timezone=args.timezone), 0
        if action == "trade-list":
            return trade_accounts.list_trade_accounts(
                store, status=args.status, timezone=args.timezone
            ), 0
        return customers.set_customer_blocked(store, actor, args.code, action == "block"), 0
    if command == "kit":
        if action == "create":
            return registry.create_kit(store, actor, args.code, args.name, args.assets), 0
        if action == "list":
            return registry.list_kits(store), 0
        if action == "packing-list":
            return labels.kit_packing_list(store, args.code, width=args.width), 0
        if action == "status":
            result = kit_availability.kit_status(store, args.code, at=args.at)
            return result, 0 if result["complete"] else 1
        if action == "status-all":
            result = kit_availability.all_kit_statuses(store, at=args.at)
            return result, 1 if result["incomplete"] else 0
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
        if action == "compare-bundles":
            result = kit_pricing.compare_kit_bundles(
                store,
                args.codes,
                args.starts_at,
                args.ends_at,
                bundle_percent=args.bundle_percent,
                bundle_daily_rate_cents=args.bundle_daily_rate,
            )
            return result, 1 if result["complete_count"] < result["kit_count"] else 0
        return registry.get_kit(store, args.code), 0
    raise ValidationError(f"unknown command {command}", code="bad_command")  # pragma: no cover
