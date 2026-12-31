"""Later append-only schema migrations (6 onwards).

Split from kitward.store so neither module grows past the size cap;
kitward.store concatenates these after the founding migrations.
Never edit a shipped migration; add the next number here instead.
"""

from __future__ import annotations

LATER_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        6,
        """
        CREATE TABLE service_plans (
            id INTEGER PRIMARY KEY,
            asset_id INTEGER NOT NULL REFERENCES assets(id),
            name TEXT NOT NULL,
            interval_days INTEGER NOT NULL CHECK (interval_days > 0),
            interval_meter INTEGER CHECK (interval_meter IS NULL OR interval_meter > 0),
            last_done_at TEXT NOT NULL,
            last_meter INTEGER NOT NULL DEFAULT 0 CHECK (last_meter >= 0),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX idx_service_plans_active_name
            ON service_plans(asset_id, name) WHERE active = 1;
        CREATE INDEX idx_service_plans_asset ON service_plans(asset_id, active);
        CREATE INDEX idx_service_plans_due ON service_plans(active, last_done_at);
        """,
    ),
    (
        7,
        """
        CREATE TABLE operators (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'operator'
                CHECK (role IN ('admin', 'operator', 'viewer')),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_operators_active_role ON operators(active, role, code);
        """,
    ),
    (
        8,
        """
        CREATE TABLE meter_readings (
            id INTEGER PRIMARY KEY,
            asset_id INTEGER NOT NULL REFERENCES assets(id),
            meter_hours INTEGER NOT NULL CHECK (meter_hours >= 0),
            previous_meter_hours INTEGER NOT NULL CHECK (previous_meter_hours >= 0),
            delta_hours INTEGER NOT NULL CHECK (delta_hours >= 0),
            fuel_millilitres INTEGER CHECK (
                fuel_millilitres IS NULL OR fuel_millilitres >= 0
            ),
            source TEXT NOT NULL DEFAULT 'manual'
                CHECK (source IN ('manual', 'return', 'service', 'fuel', 'other')),
            note TEXT NOT NULL DEFAULT '',
            recorded_by TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (meter_hours >= previous_meter_hours),
            CHECK (delta_hours = meter_hours - previous_meter_hours)
        );
        CREATE INDEX idx_meter_readings_asset_time
            ON meter_readings(asset_id, recorded_at, id);
        CREATE INDEX idx_meter_readings_recorded
            ON meter_readings(recorded_at, id);
        """,
    ),
    (
        9,
        """
        CREATE TABLE IF NOT EXISTS shop_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            name TEXT NOT NULL,
            timezone TEXT NOT NULL,
            currency TEXT NOT NULL,
            tax_percent INTEGER NOT NULL,
            terms_days INTEGER NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS import_files (
            id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL,
            sha256 TEXT NOT NULL UNIQUE,
            reference TEXT,
            created_count INTEGER NOT NULL,
            actor TEXT NOT NULL,
            imported_at TEXT NOT NULL
        );
        """,
    ),
    (
        10,
        """
        CREATE TABLE IF NOT EXISTS rental_tax (
            rental_id INTEGER PRIMARY KEY REFERENCES rentals(id),
            tax_percent INTEGER NOT NULL CHECK (tax_percent BETWEEN 0 AND 100),
            frozen_at TEXT NOT NULL
        );
        """,
    ),
    (
        11,
        """
        CREATE TABLE rental_line_returns (
            id INTEGER PRIMARY KEY,
            rental_id INTEGER NOT NULL REFERENCES rentals(id),
            asset_id INTEGER NOT NULL REFERENCES assets(id),
            returned_at TEXT NOT NULL,
            late_days INTEGER NOT NULL DEFAULT 0 CHECK (late_days >= 0),
            late_cents INTEGER NOT NULL DEFAULT 0 CHECK (late_cents >= 0),
            damage_cents INTEGER NOT NULL DEFAULT 0 CHECK (damage_cents >= 0),
            cleaning_cents INTEGER NOT NULL DEFAULT 0 CHECK (cleaning_cents >= 0),
            deposit_releasable_cents INTEGER NOT NULL DEFAULT 0
                CHECK (deposit_releasable_cents >= 0),
            note TEXT NOT NULL DEFAULT '',
            recorded_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (rental_id, asset_id)
        );
        CREATE INDEX idx_rental_line_returns_rental
            ON rental_line_returns(rental_id, returned_at, id);
        CREATE INDEX idx_rental_line_returns_asset
            ON rental_line_returns(asset_id, returned_at, id);
        """,
    ),
    (
        12,
        """
        ALTER TABLE reservations ADD COLUMN damage_waiver_percent
            INTEGER NOT NULL DEFAULT 0
            CHECK (damage_waiver_percent BETWEEN 0 AND 100);
        ALTER TABLE reservations ADD COLUMN damage_waiver_cents
            INTEGER NOT NULL DEFAULT 0 CHECK (damage_waiver_cents >= 0);
        ALTER TABLE reservations ADD COLUMN damage_waiver_cap_cents
            INTEGER NOT NULL DEFAULT 0 CHECK (damage_waiver_cap_cents >= 0);
        """,
    ),
    (
        13,
        """
        CREATE TABLE consumables (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            unit TEXT NOT NULL DEFAULT 'each',
            price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
            stock_qty INTEGER NOT NULL DEFAULT 0 CHECK (stock_qty >= 0),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL
        );
        CREATE TABLE consumable_sales (
            id INTEGER PRIMARY KEY,
            consumable_id INTEGER NOT NULL REFERENCES consumables(id),
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0),
            total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
            settlement TEXT NOT NULL CHECK (settlement IN ('cash', 'account')),
            customer_id INTEGER REFERENCES customers(id),
            rental_id INTEGER REFERENCES rentals(id),
            charge_id INTEGER REFERENCES charges(id),
            method TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (total_cents = quantity * unit_price_cents),
            CHECK (settlement = 'cash' OR customer_id IS NOT NULL)
        );
        CREATE INDEX idx_consumable_sales_item
            ON consumable_sales(consumable_id, created_at, id);
        CREATE INDEX idx_consumable_sales_customer
            ON consumable_sales(customer_id, settlement, id);
        """,
    ),
    (
        14,
        """
        CREATE TABLE cross_hires (
            id INTEGER PRIMARY KEY,
            vendor_id INTEGER NOT NULL REFERENCES vendors(id),
            reservation_id INTEGER NOT NULL REFERENCES reservations(id),
            description TEXT NOT NULL,
            supplier_ref TEXT NOT NULL DEFAULT '',
            starts_at TEXT NOT NULL,
            supplier_return_due_at TEXT NOT NULL,
            returned_to_supplier_at TEXT,
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'on_hire', 'returned', 'cancelled')),
            supplier_cost_cents INTEGER NOT NULL CHECK (supplier_cost_cents >= 0),
            customer_charge_cents INTEGER NOT NULL CHECK (customer_charge_cents >= 0),
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (supplier_return_due_at > starts_at)
        );
        CREATE INDEX idx_cross_hires_due
            ON cross_hires(status, supplier_return_due_at, id);
        CREATE INDEX idx_cross_hires_reservation ON cross_hires(reservation_id, id);
        CREATE INDEX idx_cross_hires_vendor ON cross_hires(vendor_id, status, id);
        """,
    ),
    (
        15,
        """
        ALTER TABLE assets ADD COLUMN hourly_rate_cents INTEGER
            CHECK (hourly_rate_cents IS NULL OR hourly_rate_cents > 0);
        ALTER TABLE assets ADD COLUMN half_day_rate_cents INTEGER
            CHECK (half_day_rate_cents IS NULL OR half_day_rate_cents > 0);
        ALTER TABLE assets ADD COLUMN minimum_hours INTEGER
            CHECK (minimum_hours IS NULL OR minimum_hours BETWEEN 1 AND 24);
        ALTER TABLE reservation_lines ADD COLUMN hourly_rate_cents INTEGER
            CHECK (hourly_rate_cents IS NULL OR hourly_rate_cents > 0);
        ALTER TABLE reservation_lines ADD COLUMN half_day_rate_cents INTEGER
            CHECK (half_day_rate_cents IS NULL OR half_day_rate_cents > 0);
        ALTER TABLE reservation_lines ADD COLUMN minimum_hours INTEGER
            CHECK (minimum_hours IS NULL OR minimum_hours BETWEEN 1 AND 24);
        """,
    ),
    (
        16,
        """
        CREATE TABLE deposit_instalment_plans (
            id INTEGER PRIMARY KEY,
            reservation_id INTEGER NOT NULL UNIQUE REFERENCES reservations(id),
            total_cents INTEGER NOT NULL CHECK (total_cents > 0),
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE deposit_instalments (
            id INTEGER PRIMARY KEY,
            plan_id INTEGER NOT NULL REFERENCES deposit_instalment_plans(id),
            number INTEGER NOT NULL CHECK (number > 0),
            due_at TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            UNIQUE (plan_id, number)
        );
        CREATE TABLE deposit_instalment_payments (
            id INTEGER PRIMARY KEY,
            plan_id INTEGER NOT NULL REFERENCES deposit_instalment_plans(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            paid_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_deposit_instalment_payments_plan
            ON deposit_instalment_payments(plan_id, id);
        """,
    ),
    (
        17,
        """
        CREATE TABLE rental_swaps (
            id INTEGER PRIMARY KEY,
            rental_id INTEGER NOT NULL REFERENCES rentals(id),
            broken_asset_id INTEGER NOT NULL REFERENCES assets(id),
            replacement_asset_id INTEGER NOT NULL REFERENCES assets(id),
            swapped_at TEXT NOT NULL,
            remaining_days INTEGER NOT NULL CHECK (remaining_days >= 0),
            old_daily_rate_cents INTEGER NOT NULL CHECK (old_daily_rate_cents >= 0),
            new_daily_rate_cents INTEGER NOT NULL CHECK (new_daily_rate_cents >= 0),
            rate_adjustment_cents INTEGER NOT NULL,
            deposit_required_delta_cents INTEGER NOT NULL,
            deposit_delta_cents INTEGER NOT NULL,
            maintenance_order_id INTEGER NOT NULL REFERENCES maintenance_orders(id),
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (broken_asset_id <> replacement_asset_id)
        );
        CREATE INDEX idx_rental_swaps_rental ON rental_swaps(rental_id, id);
        CREATE INDEX idx_rental_swaps_broken ON rental_swaps(broken_asset_id, swapped_at);
        CREATE INDEX idx_rental_swaps_replacement
            ON rental_swaps(replacement_asset_id, swapped_at);
        """,
    ),
    (
        18,
        """
        CREATE TABLE turnaround_queue (
            id INTEGER PRIMARY KEY,
            asset_id INTEGER NOT NULL REFERENCES assets(id),
            rental_id INTEGER REFERENCES rentals(id),
            queued_at TEXT NOT NULL,
            ready_at TEXT,
            ready_by TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            CHECK (ready_at IS NULL OR ready_at >= queued_at)
        );
        CREATE UNIQUE INDEX idx_turnaround_open_asset
            ON turnaround_queue(asset_id) WHERE ready_at IS NULL;
        CREATE INDEX idx_turnaround_open_queued
            ON turnaround_queue(ready_at, queued_at, id);
        """,
    ),
    (
        19,
        """
        CREATE TABLE rental_fuel_levels (
            id INTEGER PRIMARY KEY,
            rental_id INTEGER NOT NULL REFERENCES rentals(id),
            asset_id INTEGER NOT NULL REFERENCES assets(id),
            checkout_level_percent INTEGER NOT NULL
                CHECK (checkout_level_percent BETWEEN 0 AND 100),
            return_level_percent INTEGER
                CHECK (return_level_percent IS NULL
                       OR return_level_percent BETWEEN 0 AND 100),
            refill_price_cents_per_percent INTEGER NOT NULL
                CHECK (refill_price_cents_per_percent >= 0),
            charge_id INTEGER REFERENCES charges(id),
            waived_reason TEXT NOT NULL DEFAULT '',
            recorded_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            returned_at TEXT,
            UNIQUE (rental_id, asset_id)
        );
        CREATE INDEX idx_rental_fuel_levels_rental
            ON rental_fuel_levels(rental_id, asset_id);
        """,
    ),
    (
        20,
        """
        CREATE TABLE spare_parts (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            stock INTEGER NOT NULL DEFAULT 0 CHECK (stock >= 0),
            reorder_level INTEGER NOT NULL DEFAULT 0 CHECK (reorder_level >= 0),
            unit_cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (unit_cost_cents >= 0),
            created_at TEXT NOT NULL
        );
        CREATE TABLE spare_part_issues (
            id INTEGER PRIMARY KEY,
            maintenance_order_id INTEGER NOT NULL REFERENCES maintenance_orders(id),
            spare_part_id INTEGER NOT NULL REFERENCES spare_parts(id),
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            unit_cost_cents INTEGER NOT NULL CHECK (unit_cost_cents >= 0),
            total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
            issued_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_spare_part_issues_order
            ON spare_part_issues(maintenance_order_id, id);
        CREATE INDEX idx_spare_part_issues_part
            ON spare_part_issues(spare_part_id, id);
        """,
    ),
    (
        21,
        """
        CREATE TABLE trade_account_applications (
            id INTEGER PRIMARY KEY,
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            status TEXT NOT NULL DEFAULT 'submitted'
                CHECK (status IN ('submitted', 'approved', 'rejected')),
            requested_limit_cents INTEGER NOT NULL CHECK (requested_limit_cents > 0),
            approved_limit_cents INTEGER
                CHECK (approved_limit_cents IS NULL OR approved_limit_cents > 0),
            requested_terms_days INTEGER NOT NULL
                CHECK (requested_terms_days BETWEEN 1 AND 365),
            approved_terms_days INTEGER
                CHECK (approved_terms_days IS NULL
                       OR approved_terms_days BETWEEN 1 AND 365),
            note TEXT NOT NULL DEFAULT '',
            decision_reason TEXT NOT NULL DEFAULT '',
            applied_at TEXT NOT NULL,
            decided_at TEXT,
            decided_by TEXT NOT NULL DEFAULT ''
        );
        CREATE UNIQUE INDEX idx_trade_applications_one_submitted
            ON trade_account_applications(customer_id) WHERE status = 'submitted';
        CREATE INDEX idx_trade_applications_status
            ON trade_account_applications(status, id);
        """,
    ),
    (
        22,
        """
        ALTER TABLE reservations ADD COLUMN pricing_weekend_uplift_percent
            INTEGER NOT NULL DEFAULT 0
            CHECK (pricing_weekend_uplift_percent BETWEEN 0 AND 200);
        ALTER TABLE reservations ADD COLUMN pricing_long_threshold_days INTEGER
            CHECK (pricing_long_threshold_days IS NULL
                   OR pricing_long_threshold_days >= 2);
        ALTER TABLE reservations ADD COLUMN pricing_long_discount_percent
            INTEGER NOT NULL DEFAULT 0
            CHECK (pricing_long_discount_percent BETWEEN 0 AND 90);
        ALTER TABLE reservations ADD COLUMN pricing_customer_discount_percent
            INTEGER NOT NULL DEFAULT 0
            CHECK (pricing_customer_discount_percent BETWEEN 0 AND 90);
        ALTER TABLE reservations ADD COLUMN pricing_weekend_days TEXT;
        ALTER TABLE reservations ADD COLUMN pricing_weekend_timezone TEXT;
        """,
    ),
    (
        23,
        """
        ALTER TABLE charges ADD COLUMN taxable INTEGER
            CHECK (taxable IN (0, 1));
        """,
    ),
    (
        24,
        """
        CREATE TABLE IF NOT EXISTS rental_terms (
            rental_id INTEGER PRIMARY KEY REFERENCES rentals(id),
            terms_days INTEGER NOT NULL CHECK (terms_days BETWEEN 0 AND 365),
            frozen_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS rental_identity (
            rental_id INTEGER PRIMARY KEY REFERENCES rentals(id),
            shop_name TEXT NOT NULL, timezone TEXT NOT NULL,
            frozen_at TEXT NOT NULL
        );
        INSERT OR IGNORE INTO rental_tax(rental_id, tax_percent, frozen_at)
            SELECT r.id, s.tax_percent, s.updated_at
            FROM rentals r CROSS JOIN shop_settings s;
        INSERT OR IGNORE INTO rental_terms(rental_id, terms_days, frozen_at)
            SELECT r.id, s.terms_days, s.updated_at
            FROM rentals r CROSS JOIN shop_settings s;
        INSERT OR IGNORE INTO rental_identity(
            rental_id, shop_name, timezone, frozen_at)
            SELECT r.id, s.name, s.timezone, s.updated_at
            FROM rentals r CROSS JOIN shop_settings s;
        """,
    ),
    (
        25,
        """
        CREATE TABLE IF NOT EXISTS rental_invoice_issued (
            rental_id INTEGER PRIMARY KEY REFERENCES rentals(id),
            issued_at TEXT NOT NULL
        );
        """,
    ),
)
