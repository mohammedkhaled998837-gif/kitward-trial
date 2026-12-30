# Architecture

Kitward is a single-file-database command-line tool for equipment rental
operations. It is layered so that each rule has exactly one home and a
change to a rule touches one module:

```
kitward.cli                 entry point, global options, infrastructure
kitward.cli_parser          commands, flags and help text (argparse only)
kitward.cli_parser_registry registry command groups for the parser
kitward.cli_parser_ops      operational command groups for the parser
kitward.cli_parser_growth   growth command groups for the parser
kitward.cli_parser_reports  the report command group for the parser
kitward.cli_commands        domain dispatch: parse result -> one call
kitward.cli_dispatch_registry registry dispatch (depots, assets, kits, ...)
kitward.cli_dispatch_ops    operational dispatch (plans, labels, ...)
kitward.cli_dispatch_backoffice  reports, invoices, procurement dispatch
kitward.cli_dispatch_report_core core report dispatch
kitward.cli_dispatch_growth warranty, billing, customer, contract dispatch
kitward.render              text / table / JSON / CSV formatting
        |
        v
domain modules              registry, customers, bookings, rentals,
                            ledger, deliveries, claims, invoices,
                            maintenance, inspections, transfers,
                            service_plans, waitlist, quotes, recurring,
                            vendors, procurement, receiving, reports,
                            ledger_reports, asset_reports,
                            calendar_report, depreciation, labels,
                            payment_plans, operators, doctor, and the
                            registers and reports in the module map
        |
        v
shared domain helpers       selection, blocks, notifications, markers
pure rules                  pricing, money, timeparse, validation, errors
        |
        v
kitward.store               SQLite file, transactions, audit log
kitward.schema_migrations   append-only migrations from version 6 on
data movement               transfer_io (export), importing, backup
operations                  observability (logging, error tracking),
                            secrets (secret-manager resolution),
                            health_metrics (health checks, metrics)
```

Dependencies point downwards. The CLI layers contain no business rules:
they parse, call one domain function, and format its return value or its
typed error. Domain modules never import the CLI. Pure rules never touch
the database. `store` knows nothing about rentals; it owns the file,
the schema and the transaction boundary. Cross-domain calls go through
the owning module's functions (for example `claims` and `deliveries`
post charges through `ledger.insert_charge`, and `service_plans` books
work through `maintenance.schedule_maintenance`) rather than reaching
into another module's tables.

## Module map

Every module under `src/kitward/`, grouped by layer. This list is the
whole package; if a module is not named here it does not exist.

### Command line

| Module | Owns |
| --- | --- |
| `cli` | `main()`, global options handling, logging setup, `init`/`health`/`metrics`/`doctor`, export/import/backup/restore/audit dispatch, exit-status and error rendering |
| `cli_parser` | Argument definitions for the core commands; money and instant arguments are converted (and refused) here |
| `cli_parser_registry` | Argument definitions for the registry command groups (depot, category, asset, customer, kit), registered from `cli_parser` at the same position |
| `cli_parser_ops` | Argument definitions for the operational command groups (plans, labels, operators, stocktake, registers and similar) |
| `cli_parser_growth` | Argument definitions for the growth command groups (warranty claims, seasonal pricing, credit control, fuel, surveys, depot hours, quote follow-up, photos, tiers, insurance claims, payment reminders, contract rates), registered from `cli_parser_ops` at the same position |
| `cli_parser_reports` | Argument definitions for the whole `report` command group, registered from `cli_parser` at the same position |
| `cli_commands` | Dispatch for the core command groups, each returning `(result, exit_status)`; re-exports the split dispatchers so `cli` keeps one import surface |
| `cli_dispatch_registry` | Dispatch for the registry groups: depots, categories, assets, customers and kits |
| `cli_dispatch_ops` | Dispatch for the operational groups: payment plans, labels, stocktake, discount codes, meter readings, retention, rate cards, disposal, operators |
| `cli_dispatch_backoffice` | Dispatch for reports, invoices, procurement and service plans |
| `cli_dispatch_report_core` | Dispatch for the core report actions, called from `cli_dispatch_backoffice` first |
| `cli_dispatch_growth` | Dispatch for warranty claims, seasonal pricing, credit control, fuel, surveys, depot hours, quote follow-up, photos, tiers, insurance claims, payment reminders and contract rates |
| `render` | Formatting only: `render_text`, `render_table`, `render_json`, `render_csv`; no derivations; CSV text cells are neutralised against spreadsheet formula injection |
| `csv_rows` | One CSV row written identically on every Python; neutral ground shared by domain CSV producers and the CLI renderer |
| `webui` | Local counter screen server over the same services as the CLI |
| `webui_pages` | Counter screen page rendering |
| `cash_drawer` | End-of-day cash drawer reconciliation against recorded cash movements |

### Domain

| Module | Owns |
| --- | --- |
| `registry` | Depots, categories, assets, kits; asset status lifecycle and meter readings |
| `registry_places` | Registry places: depots and categories |
| `customers` | Customer accounts: registration, blocking, credit limits |
| `trade_accounts` | Trade account applications: submitted/approved/rejected, approval writes the customer's credit limit |
| `customers` | Customer accounts: registration, editing, blocking, credit limits |
| `authorized_pickup` | Authorized pickup persons per customer: identity kind/expiry register and the checkout gate |
| `customer_groups` | Related customer accounts rolled up for group balances and credit exposure (audit markers, no table) |
| `customer_groups_membership` | Customer group membership markers and member loading |
| `customer_tiers` | Loyalty tiers from completed rentals and lifetime spend against caller-held thresholds; upgrade candidates |
| `customer_tiers_definitions` | Customer tiers definitions |
| `customer_profitability` | Per-customer billed revenue, credits and recorded discounts over a window, ranked; discounts reported beside net, never subtracted twice |
| `customer_profitability_cohort` | Customer profitability cohort |
| `bookings` | Reservation drafts, confirmation conflict checks, cancellation, expiry, availability |
| `bookings_import` | Spreadsheet booking import through the reservation services |
| `booking_checks` | Reservation boundary checks and the stored-reservation reader |
| `booking_lifecycle` | Reservation confirmation, cancellation and expiry transitions |
| `quotes` | Pricing and availability for a window without writing anything; quote comparison |
| `quotes_availability` | Quotes availability |
| `recurring` | Reservation series expanded into ordinary drafts, all-or-nothing |
| `waitlist` | Queue for an asset window, promotion sweeps, expiry |
| `waitlist_promotion` | Promotion and expiry mechanics for the waitlist sweep |
| `waitlist_checks` | Waitlist checks |
| `rentals` | Checkout and return; late, damage and cleaning charges at return |
| `partial_returns` | Returning some lines of a multi-asset rental; proportional late charges and deposit release |
| `private_file` | Owner-only file creation for the database and its sidecars |
| `damage_waiver` | Paid damage waiver (LDW): fee percent of the quote, damage at return capped at the deposit total |
| `rentals_availability` | Rentals availability |
| `rentals_checks` | Rental boundary checks |
| `scan` | Barcode/serial scan entry: resolves a label code or serial to one asset, then checkout/return through `rentals` |
| `fuel_levels` | Fuel/charge level out and in per rental asset; missing percent points charge at the snapshotted refill price, waivable only with a reason |
| `extensions` | Extending a rental that is out: cumulative extra days at snapshotted rates, conflicts re-checked under the write lock |
| `extensions_conflicts` | Extension window conflicts |
| `rental_swap` | Mid-rental asset swap: remaining-days rate adjustment, explicit deposit custody delta, broken asset to breakdown maintenance |
| `ledger` | Charges, payments, balances, rental statements, deposit refunds; write-off and refund caps |
| `ledger_rows` | Ledger row layer: checked values, single-row charge/payment inserts, balance sums |
| `credit_control` | Over-limit and overdue customers, recommended credit holds and applying them |
| `payment_reminders` | Who is due a payment chase and at what escalation level, from receivables aging; sends recorded as audit markers |
| `payment_reminders_markers` | Sent-reminder markers and escalation levels |
| `payment_reminders_schedule` | Payment reminders schedule |
| `deposit_aging` | Deposit custody still held and for how long; the unrefunded-after-return action list |
| `deposit_aging_support` | Deposit aging support |
| `deliveries` | Delivery and collection jobs against a rental that is out, with fees and exact reversals |
| `deliveries_checks` | Delivery input checks and row loading |
| `deliveries_lifecycle` | Delivery lifecycle transitions |
| `route_planning` | One day's delivery route sheet: stops grouped by customer and address in diary order |
| `claims` | Damage claims from `open` to insurer settlement through the ledger |
| `claims_support` | Claims support |
| `claims_queries` | Claim read queries: lookup, listing, by-status summary |
| `invoices` | Invoice documents derived from the ledger (text and CSV); building one writes nothing |
| `invoices_render` | Invoice rendering |
| `maintenance` | Maintenance orders and the service-due report |
| `maintenance_support` | Maintenance order support helpers |
| `spare_parts` | Spare-parts stock with reorder level, issued to maintenance orders at exact-cent cost (migration 11) |
| `maintenance_costs` | Maintenance cost, downtime, repeat failures and cost against rental revenue per asset and category |
| `maintenance_costs_support` | Maintenance costs support |
| `maintenance_forecast` | Upcoming preventive services from service plans and the meter trend, with estimated cost from history or an explicit unknown |
| `maintenance_forecast_support` | Maintenance forecast support |
| `maintenance_scheduling` | Feasible maintenance windows that avoid live holds, and exact conflict checks for a proposed window |
| `maintenance_scheduling_support` | Maintenance scheduling support |
| `inspections` | Pass/fail asset inspections, optionally linked to a rental |
| `transfers` | Inter-depot asset transfers; only receiving moves the asset |
| `asset_transfers_report` | Transfer analytics: depot-pair moves, in-transit aging, overdue moves |
| `asset_transfers_report_sections` | Asset transfers report sections |
| `depot_hours` | Depot opening hours from a caller-held weekly schedule with dated exceptions |
| `depot_hours_schedule` | Parsing and validation of caller-held depot opening schedules into typed intervals |
| `depot_hours_status` | Depot hours status |
| `service_plans` | Preventive upkeep by elapsed days and/or meter hours; idempotent order generation |
| `service_plans_support` | Service plans support |
| `meter_log` | Meter-reading history, fuel log and usage reporting with anomaly flags (migration 8) |
| `meter_log_checks` | Meter log checks |
| `meter_log_usage` | Meter log usage |
| `fuel_tracking` | Fuel purchases and consumption per asset, priced against the meter log (audit markers) |
| `vendors` | Suppliers that purchase orders are placed against |
| `procurement` | Purchase orders: draft, place, cancel, list, summary |
| `procurement_checks` | Purchase-order boundary checks |
| `procurement_queries` | Purchase-order read queries |
| `receiving` | Goods receipt: delivered units become real fleet assets |
| `cross_hire` | Supplier assets hired in for a booking; never fleet (migration 11) |
| `reports` | Utilization, revenue, depot profit, customer balances, overdue rentals |
| `reports_support` | Shared report support |
| `reports_money` | Revenue and depot profit reports |
| `ledger_reports` | Receivables aging and customer statements |
| `asset_reports` | Per-asset event history and lifetime return on investment |
| `calendar_report` | Per-asset availability calendars: the holds that block a window, and the free gaps between them |
| `calendar_report_holds` | Calendar hold loading and interval merging |
| `forecast` | Demand forecast per category from confirmed reservation history |
| `booking_lead_time` | How far ahead hires are made and what cancels, by creation window |
| `booking_lead_time_support` | Booking lead time support |
| `booking_lead_time_cohort` | Booking lead time cohort |
| `revenue_forecast` | Committed bookings plus open quotes weighted by the historical conversion yield, in weekly buckets |
| `asset_utilization_trend` | Weekly booked-utilization trend per category with idle assets; overlaps merged so use never exceeds 100% |
| `asset_utilization_trend_support` | Asset utilization trend support |
| `asset_utilization_trend_cohort` | Asset utilization trend cohort |
| `depot_performance` | Depot scorecard composing utilization, depot profit, surveys and overdue rate; reconciles with the source reports |
| `tax_reports` | Period tax summary over the ledger; modelled, never posted |
| `budget` | Depot monthly budgets against maintenance and procurement spend; budgets are caller-supplied |
| `budget_spend` | Budget spend |
| `depreciation` | Asset depreciation schedules and fleet valuation over the register; read-only, no schema of its own |
| `asset_valuation_history` | Fleet book value sampled over time from the depreciation model |
| `asset_disposal` | Disposal of retired/lost assets: propose, approve by a second actor, sell or write off (audit markers) |
| `asset_disposal_report` | Asset disposal report |
| `asset_replacement` | Replacement planning from age, upkeep-cost ratio and downtime; candidates and their budget |
| `asset_replacement_scoring` | Asset replacement scoring |
| `asset_lifecycle` | One asset's chronological timeline across tables and marker registers, in deterministic order |
| `asset_lifecycle_events` | Lifecycle event collection |
| `asset_reservations_calendar` | Per-asset month calendar grid: booked, maintenance, transfer and free days from the same holds as `calendar_report` |
| `asset_photos` | Condition photo register for checkout, return and inspection, with missing-pair reporting (audit markers) |
| `asset_photos_markers` | Photo marker reading |
| `asset_condition` | Asset condition score from inspections, damage and photo evidence |
| `asset_condition_scoring` | Exact asset-condition scoring |
| `asset_condition_cohort` | Asset condition evidence loading |
| `asset_location_history` | Where an asset has been and where it is, derived from the registers that move it |
| `stocktake` | Counted assets against the register per depot, with recorded evidence |
| `consumables` | Counter sale of stocked consumables: cash, or on a customer/rental account counted once in the balance |
| `turnaround` | Returned-equipment turnaround queue: queued on return, blocks booking confirmation and checkout until marked ready, with audit history |
| `depot_capacity` | Depot capacity by category against caller-supplied limits, current and projected |
| `kit_availability` | Kit completeness at an instant, with substitute suggestions for missing components |
| `kit_pricing` | Kit bundle pricing preview against the component sum |
| `kit_pricing_support` | Kit pricing support |
| `kit_pricing_blockers` | Kit pricing blockers |
| `labels` | Printable plain-text asset labels, packing lists and handover sheets; writes nothing |
| `labels_support` | Label rendering support |
| `labels_sheets` | Kit packing list and rental handover sheet |
| `payment_plans` | Instalment schedules for an outstanding balance, re-derived from marker payments in the ledger |
| `deposit_balance` | The one deposit balance: held, custody out, applied, releasable share of returned lines and refundable now, plus the checkout counter-due figure |
| `deposit_instalments` | Deposit paid in instalments before checkout: stored plan and payments on account, converted to deposit held at checkout, which is refused while the plan is short |
| `payment_plans_schedule` | Payment plans schedule |
| `discount_codes` | Discount codes against a caller-supplied registry; use counted from audit markers |
| `discount_codes_usage` | Discount code usage |
| `discount_codes_definitions` | Discount codes definitions |
| `rate_cards` | Negotiated customer/category daily rates from a caller-supplied card |
| `rate_cards_definitions` | Rate cards definitions |
| `seasonal_pricing` | Dated seasonal percent adjustments from a caller-supplied calendar |
| `seasonal_calendar` | Seasonal calendar |
| `contract_rates` | Long-term customer/category contract rates: record, list, expiring warnings and price preview (audit markers) |
| `contract_rates_register` | Contract rates register |
| `contract_records` | Reading contract-rate markers back with re-validation; corrupt records counted, never guessed |
| `accessories` | Keys/accessories register: expected per asset/category, issued/returned per rental, missing settle charge (audit markers) |
| `asset_documents` | Asset paperwork register: certificates, manuals, warranties and expiry (audit markers) |
| `lost_property` | Lost-property register: finds in returned equipment, held/returned/disposed (audit markers) |
| `asset_documents_markers` | Asset document marker reading |
| `asset_documents_compliance` | Asset documents compliance |
| `insurance` | Asset insurance policies and coverage checks (audit markers) |
| `insurance_records` | Insurance policy records |
| `asset_insurance_claims` | Insurance claims judged against the policy covering the incident instant, settled net of the snapshotted excess (audit markers) |
| `insurance_claim_records` | Reading insurance claim markers back into claim records with re-validation |
| `warranty_claims` | Claims against an asset's current warranty document (audit markers) |
| `warranty_claims_markers` | Warranty claim marker reading |
| `price_history` | Recorded daily-rate changes and rate reconstruction (audit markers) |
| `price_history_markers` | Rate-change marker reading |
| `shift_handover` | One snapshot of everything the next operator owns; recording it audits the counts |
| `shift_handover_sections` | Shift handover section loaders |
| `notification_digest` | Every unread notification grouped by customer and kind, with batch mark-read |
| `customer_surveys` | Post-rental satisfaction surveys, one per returned rental (audit markers) |
| `customer_surveys_records` | Customer surveys records |
| `quote_followup` | Sent-quote log: which quotes converted and which need chasing (audit markers) |
| `quote_followup_checks` | Quote followup checks |
| `revenue_by_category` | Revenue by category, depot, month and kind, reconciling with the revenue report |
| `revenue_by_category_support` | Revenue by category support |
| `revenue_by_category_cohort` | Revenue by category cohort |
| `customer_churn` | Churn and at-risk bands from rental recency |
| `customer_churn_entry` | Customer churn entry |
| `asset_downtime` | Downtime by cause with exact attribution |
| `asset_downtime_attribution` | Downtime attribution |
| `price_elasticity` | Rate-change impact on utilisation and revenue |
| `price_elasticity_measure` | Elasticity window measurement |
| `depot_transfer_suggestions` | Fleet rebalance suggestions from demand and capacity |
| `depot_transfer_suggestions_allocation` | Depot transfer suggestions allocation |
| `cash_flow` | Weekly cash in and out beside billing |
| `cash_flow_support` | Cash flow support |
| `asset_roi_ranking` | Payback ranking with projections |
| `asset_roi_ranking_scoring` | Payback scoring |
| `seasonality` | Month and weekday seasonality indices |
| `seasonality_loading` | Seasonality bucket loading |
| `customer_credit_score` | Payment-behaviour credit scores |
| `credit_score_allocation` | Credit score settlement allocation |
| `credit_score_scoring` | Credit score scoring |
| `maintenance_backlog` | Open maintenance backlog aging and priority |
| `maintenance_backlog_support` | Maintenance backlog support |
| `maintenance_backlog_entries` | Maintenance backlog entries |
| `cli_dispatch_field` | Claim and delivery command dispatch |
| `cli_parser_field` | Claim and delivery parser groups |
| `cli_parser_booking` | Booking parser groups |
| `cli_dispatch_commerce` | Invoice and procurement command dispatch |
| `cli_dispatch_registers` | Insurance, handover, document and group dispatch |
| `asset_location_data` | Location-history data loading |
| `asset_location_timeline` | Location timeline construction |
| `asset_location_timeline_checks` | Location timeline consistency checks |
| `elasticity_data` | Elasticity data loading |
| `transfer_suggestions_data` | Transfer-suggestion fleet and demand loading |
| `downtime_data` | Downtime event loading |
| `backlog_rollups` | Backlog rollup aggregation |
| `credit_score_data` | Credit-score obligation and settlement loading |
| `occupancy_forecast` | Committed occupancy forecast by depot and category |
| `occupancy_forecast_cohort` | Occupancy forecast cohort |
| `customer_lifetime` | Customer lifetime value |
| `customer_lifetime_entry` | Customer lifetime entry |
| `damage_analytics` | Damage analytics by asset and customer |
| `damage_analytics_support` | Damage analytics support |
| `damage_analytics_cohort` | Damage analytics cohort |
| `late_return_analytics` | Late-return analytics |
| `late_return_analytics_support` | Late-return analytics support |
| `depot_benchmark` | Ranked depot benchmark |
| `depot_benchmark_entry` | Depot benchmark entry |
| `revenue_concentration` | Revenue concentration and HHI |
| `revenue_concentration_support` | Revenue concentration support |
| `asset_age_profile` | Fleet age profile |
| `asset_age_profile_support` | Fleet age profile support |
| `asset_report_support` | Shared per-asset report building blocks |
| `booking_cancellation` | Cancellation analytics |
| `booking_cancellation_cohort` | Cancellation cohort |
| `booking_cancellation_support` | Cancellation support |
| `kit_utilization` | Kit utilization |
| `kit_utilization_entry` | Kit utilization entry |
| `kit_utilization_support` | Kit utilization support |
| `payment_behaviour` | Payment behaviour analytics |
| `damage_data` | Damage analytics data loading |
| `occupancy_forecast_week` | Occupancy week accumulation |
| `fuel_tracking_data` | Fuel purchase register loading |
| `fuel_tracking_hours` | Fuel meter-hours loading |
| `fuel_tracking_report` | Fuel tracking report |
| `cli_parser_system` | System parser groups |
| `late_return_analytics_data` | Late-return cohort loading |
| `depot_benchmark_scoring` | Benchmark scoring components |
| `maintenance_costs_data` | Maintenance-cost loaders |
| `customer_lifetime_data` | Lifetime customer rows |
| `booking_conflicts` | Booking conflict checks |
| `disposal_records` | Disposal marker records |
| `cli_dispatch_service_plans` | Service-plan command dispatch |
| `cli_dispatch_report_analytics` | Analytics report dispatch |
| `cli_dispatch_report_analytics2` | Analytics dispatch, second half |
| `cli_dispatch_waitlist` | Waitlist command dispatch |
| `customer_segments` | RFM customer segments |
| `customer_segments_support` | Customer segments support |
| `asset_health_index` | Asset health index |
| `asset_health_index_components` | Asset health index components |
| `asset_health_index_cohort` | Asset health index cohort |
| `demand_patterns` | Demand patterns by hour and weekday |
| `demand_patterns_cohort` | Demand pattern cohort loading |
| `demand_patterns_support` | Demand patterns support |
| `profit_waterfall` | Profit waterfall |
| `profit_waterfall_data` | Profit waterfall data |
| `profit_waterfall_support` | Profit waterfall support |
| `service_compliance` | Service-plan compliance |
| `service_compliance_judging` | Service compliance plan judging |
| `service_compliance_rollup` | Service compliance rollup |
| `payment_behaviour_data` | Payment behaviour data loading |
| `payment_behaviour_support` | Payment behaviour support |
| `operator_commands` | Operator command classification |
| `operator_report_commands` | Operator report command classification |
| `operator_report_trend_commands` | Operator report trend command classification |
| `price_optimization` | Price optimisation suggestions |
| `price_optimization_entries` | Price optimisation entries |
| `customer_retention` | Retention cohorts |
| `customer_retention_curves` | Customer retention curves |
| `fleet_mix` | Fleet mix optimisation |
| `fleet_mix_support` | Fleet mix support |
| `working_capital` | Working capital |
| `working_capital_position` | Working capital position |
| `working_capital_support` | Working capital support |
| `depot_efficiency` | Depot efficiency ranking |
| `depot_efficiency_data` | Depot efficiency capital and throughput loading |
| `depot_efficiency_support` | Depot efficiency support |
| `rental_profitability` | Rental profitability |
| `rental_profitability_cohort` | Rental profitability cohort loading |
| `rental_profitability_entry` | Rental profitability entry |
| `asset_turnover` | Asset capital turnover |
| `asset_turnover_support` | Asset turnover support |
| `asset_turnover_cohort` | Asset turnover cohort |
| `customer_value_matrix` | Customer value matrix |
| `customer_value_matrix_history` | Customer value matrix history |
| `customer_value_matrix_support` | Customer value matrix support |
| `customer_value_matrix_entry` | Customer value matrix entry |
| `maintenance_roi` | Maintenance return on investment |
| `maintenance_roi_scoring` | Maintenance ROI scoring |
| `maintenance_roi_cohort` | Maintenance ROI cohort |
| `booking_funnel` | Booking conversion funnel |
| `booking_funnel_cohort` | Booking funnel cohort loading |
| `capacity_planning` | Weekly capacity planning |
| `capacity_planning_support` | Capacity planning support |
| `capacity_planning_loading` | Capacity planning loading |
| `customer_acquisition` | Customer acquisition analysis |
| `customer_acquisition_cohort` | Customer acquisition cohort loading |
| `customer_acquisition_support` | Customer acquisition support |
| `asset_reliability` | Asset reliability |
| `asset_reliability_scoring` | Asset reliability scoring |
| `asset_reliability_cohort` | Asset reliability cohort |
| `revenue_quality` | Revenue quality |
| `revenue_quality_cohort` | Revenue quality cohort |
| `revenue_quality_support` | Revenue quality support |
| `depot_throughput` | Depot throughput ranking |
| `depot_throughput_counts` | Depot throughput counts |
| `depot_throughput_row` | Depot throughput row shaping |
| `demand_forecast` | Daily demand forecast |
| `demand_forecast_model` | Daily demand forecast model |
| `demand_forecast_entry` | Daily demand forecast entry |
| `customer_profitability_trend` | Customer profitability trend |
| `customer_profitability_trend_reading` | Customer profitability trend reading |
| `customer_profitability_trend_cohort` | Customer profitability trend cohort |
| `customer_profitability_trend_entry` | Customer profitability trend entry |
| `asset_utilization_gap` | Asset utilisation gap |
| `asset_utilization_gap_support` | Asset utilisation gap support |
| `asset_utilization_gap_loading` | Asset utilisation gap loading |
| `cash_conversion` | Cash conversion cycle |
| `cash_conversion_data` | Cash conversion data |
| `depot_load_balance` | Depot load balance |
| `depot_load_balance_scoring` | Depot load balance scoring |
| `depot_load_balance_cohort` | Depot load balance cohort |
| `seasonal_demand` | Seasonal demand profile |
| `seasonal_demand_profile` | Seasonal demand profile computation |
| `seasonal_demand_cohort` | Seasonal demand cohort |
| `customer_churn_risk` | Customer churn risk |
| `customer_churn_risk_history` | Customer churn risk history |
| `customer_churn_risk_scoring` | Customer churn risk scoring |
| `asset_ageing` | Asset idle ageing |
| `asset_ageing_entries` | Asset ageing entries |
| `margin_analysis` | Margin analysis |
| `margin_analysis_figures` | Margin analysis figures |
| `margin_analysis_segments` | Margin analysis segments |
| `price_realization` | Price realization |
| `price_realization_figures` | Price realization figures |
| `price_realization_cohort` | Price realization cohort |
| `customer_payment_risk` | Customer payment risk |
| `customer_payment_risk_ledger` | Customer payment risk ledger |
| `customer_payment_risk_scoring` | Customer payment risk scoring |
| `fleet_availability` | Fleet availability |
| `fleet_availability_blocks` | Fleet availability blocks |
| `cost_structure` | Cost structure |
| `cost_structure_support` | Cost structure support |
| `cost_structure_sections` | Cost structure sections |
| `depot_growth` | Depot growth |
| `depot_growth_data` | Depot growth data |
| `depot_growth_support` | Depot growth support |
| `revenue_forecast_accuracy` | Forecast accuracy |
| `revenue_forecast_accuracy_scoring` | Forecast accuracy scoring |
| `revenue_forecast_accuracy_cohort` | Forecast accuracy cohort |
| `customer_concentration` | Customer concentration |
| `customer_concentration_exposure` | Customer concentration exposure loading |
| `customer_concentration_support` | Customer concentration support |
| `customer_concentration_scoring` | Customer concentration scoring |
| `maintenance_effectiveness` | Maintenance effectiveness |
| `maintenance_effectiveness_scoring` | Maintenance effectiveness scoring |
| `maintenance_effectiveness_cohort` | Maintenance effectiveness cohort |
| `booking_quality` | Booking quality |
| `booking_quality_cohort` | Booking quality cohort |
| `depot_inventory` | Depot inventory |
| `depot_inventory_support` | Depot inventory support |
| `depot_inventory_positions` | Depot inventory positions |
| `discount_effectiveness` | Discount effectiveness |
| `discount_effectiveness_scoring` | Discount effectiveness scoring |
| `discount_effectiveness_cohort` | Discount effectiveness cohort |
| `customer_service_quality` | Customer service quality |
| `customer_service_quality_cohort` | Customer service quality cohort |
| `customer_service_quality_scoring` | Customer service quality scoring |
| `fleet_renewal` | Fleet renewal |
| `fleet_renewal_support` | Fleet renewal support |
| `working_capital_trend` | Working capital trend |
| `working_capital_trend_support` | Working capital trend support |
| `working_capital_trend_cohort` | Working capital trend cohort |
| `depot_capacity_utilization` | Depot capacity utilization |
| `depot_capacity_utilization_pools` | Depot capacity utilization pools |
| `depot_capacity_limits` | Depot capacity limits |
| `cli_parser_reports2` | Report parser, second part |
| `cli_parser_reports2_tail` | Report parser, second part tail |
| `cli_parser_reports3` | Report parser, third part |
| `cli_parser_reports3_tail` | Report parser, third part tail |
| `cli_parser_reports4` | Report parser, fourth part |
| `cli_parser_support` | Shared argument shapes for the CLI report parsers |
| `cli_dispatch_report_support` | Shared mechanics for paired report dispatch: the report and its rows twin |
| `asset_profitability_trend` | Asset profitability trend |
| `asset_profitability_trend_cohort` | Asset profitability trend cohort |
| `asset_profitability_trend_support` | Asset profitability trend support |
| `customer_growth` | Customer growth |
| `depot_profitability` | Depot profitability |
| `depot_profitability_data` | Depot profitability raw window figures |
| `kit_profitability` | Kit profitability |
| `kit_profitability_entries` | Kit profitability entries |
| `kit_profitability_cohort` | Kit profitability cohort |
| `category_profitability` | Category profitability |
| `category_profitability_cohort` | Category profitability cohort |
| `category_profitability_entry` | Category profitability entry |
| `revenue_growth` | Revenue growth |
| `asset_lifecycle_cost` | Asset lifecycle cost |
| `asset_lifecycle_cost_entry` | Asset lifecycle cost entry |
| `asset_lifecycle_cost_cohort` | Asset lifecycle cost cohort |
| `customer_wallet` | Customer wallet |
| `customer_wallet_cohort` | Customer wallet cohort |
| `depot_staffing` | Depot staffing |
| `depot_staffing_demand` | Depot staffing demand |
| `depot_staffing_entry` | Depot staffing entry |
| `maintenance_budget` | Maintenance budget |
| `maintenance_budget_lines` | Maintenance budget lines |
| `maintenance_budget_cohort` | Maintenance budget cohort |
| `asset_utilization_trend2` | Monthly utilization trend |
| `asset_utilization_trend2_reading` | Monthly utilization trend reading |
| `asset_utilization_trend2_cohort` | Monthly utilization trend cohort |
| `asset_utilization_trend2_entry` | Monthly utilization trend entry |
| `customer_lifetime_trend` | Customer lifetime trend |
| `customer_lifetime_trend_cohort` | Customer lifetime trend cohort |
| `customer_lifetime_trend_support` | Customer lifetime trend support |
| `depot_revenue_trend` | Depot revenue trend |
| `depot_revenue_trend_cohort` | Depot revenue trend cohort |
| `depot_revenue_trend_support` | Depot revenue trend support |
| `depot_revenue_trend_reading` | Depot revenue trend reading |
| `kit_utilization_trend` | Kit utilization trend |
| `kit_utilization_trend_entry` | Kit utilization trend entry |
| `kit_utilization_trend_support` | Kit utilization trend support |
| `category_demand_trend` | Category demand trend |
| `category_demand_trend_reading` | Category demand trend reading |
| `category_demand_trend_cohort` | Category demand trend cohort |
| `cli_dispatch_report_analytics3` | Analytics dispatch, third half |
| `asset_revenue_trend` | Asset revenue trend |
| `asset_revenue_trend_cohort` | Asset revenue trend cohort |
| `scoped_trend_support` | Shared report scaffolding for the customer, depot and kit trend reports |
| `trend_support` | Shared support for the monthly trend reports |
| `category_trend_support` | Shared scaffolding for per-category trend reports |
| `asset_revenue_trend_reading` | Asset revenue trend reading |
| `customer_revenue_trend` | Customer revenue trend |
| `depot_utilization_trend` | Depot utilisation trend |
| `depot_utilization_trend_reading` | Depot utilisation trend reading |
| `depot_utilization_trend_cohort` | Depot utilisation trend cohort |
| `kit_revenue_trend` | Kit revenue trend |
| `kit_revenue_trend_reading` | Kit revenue trend reading |
| `kit_revenue_trend_cohort` | Kit revenue trend cohort |
| `category_revenue_trend` | Category revenue trend |
| `category_revenue_trend_cohort` | Category revenue trend cohort |
| `category_revenue_trend_support` | Category revenue trend support |
| `category_revenue_trend_reading` | Category revenue trend reading |
| `asset_profit_trend` | Asset profit trend |
| `asset_profit_trend_cohort` | Asset profit trend cohort |
| `asset_profit_trend_reading` | Asset profit trend reading |
| `customer_profit_trend` | Customer profit trend |
| `customer_profit_trend_cohort` | Customer profit trend cohort |
| `customer_profit_trend_support` | Customer profit trend support |
| `depot_profit_trend` | Depot profit trend |
| `depot_profit_trend_cohort` | Depot profit trend cohort |
| `depot_profit_trend_support` | Depot profit trend support |
| `depot_profit_trend_reading` | Depot profit trend reading |
| `kit_profit_trend` | Kit profit trend |
| `kit_profit_trend_reading` | Kit profit trend reading |
| `kit_profit_trend_entry` | Kit profit trend entry |
| `category_profit_trend` | Category profit trend |
| `category_profit_trend_reading` | Category profit trend reading |
| `asset_demand_trend` | Asset demand trend |
| `asset_demand_trend_cohort` | Asset demand trend cohort |
| `customer_demand_trend` | Customer demand trend |
| `customer_demand_trend_cohort` | Customer demand trend cohort |
| `customer_demand_trend_entry` | Customer demand trend entry |
| `depot_demand_trend` | Depot demand trend |
| `depot_demand_trend_reading` | Depot demand trend reading |
| `depot_demand_trend_cohort` | Depot demand trend cohort |
| `kit_demand_trend` | Kit demand trend |
| `kit_demand_trend_reading` | Kit demand trend reading |
| `kit_demand_trend_cohort` | Kit demand trend cohort |
| `category_utilization_trend` | Category utilisation trend |
| `category_utilization_trend_reading` | Category utilisation trend reading |
| `category_utilization_trend_cohort` | Category utilisation trend cohort |
| `cli_dispatch_report_analytics4` | Analytics dispatch, fourth half |
| `cli_dispatch_report_analytics5` | Analytics dispatch, fifth half |
| `cli_dispatch_report_analytics5_tail` | Analytics dispatch, fifth half tail |
| `cli_dispatch_report_analytics6` | Analytics dispatch, sixth half |
| `cli_dispatch_report_analytics7` | Analytics dispatch, seventh half |
| `asset_booking_trend` | Asset booking trend |
| `asset_booking_trend_cohort` | Asset booking trend cohort |
| `asset_booking_trend_reading` | Asset booking trend reading |
| `customer_booking_trend` | Customer booking trend |
| `customer_booking_trend_cohort` | Customer booking trend cohort |
| `customer_booking_trend_reading` | Customer booking trend reading |
| `depot_booking_trend` | Depot booking trend |
| `depot_booking_trend_reading` | Depot booking trend reading |
| `depot_booking_trend_cohort` | Depot booking trend cohort |
| `depot_booking_trend_entry` | Depot booking trend entry |
| `kit_booking_trend` | Kit booking trend |
| `kit_booking_trend_reading` | Kit booking trend reading |
| `kit_booking_trend_cohort` | Kit booking trend cohort |
| `category_booking_trend` | Category booking trend |
| `category_booking_trend_cohort` | Category booking trend cohort |
| `category_booking_trend_reading` | Category booking trend reading |
| `category_booking_trend_entry` | Category booking trend entry |
| `asset_cancellation_trend` | Asset cancellation trend |
| `asset_cancellation_trend_cohort` | Asset cancellation trend cohort |
| `asset_cancellation_trend_reading` | Asset cancellation trend reading |
| `customer_cancellation_trend` | Customer cancellation trend |
| `customer_cancellation_trend_reading` | Customer cancellation trend reading |
| `customer_cancellation_trend_entry` | Customer cancellation trend entry |
| `depot_cancellation_trend` | Depot cancellation trend |
| `depot_cancellation_trend_cohort` | Depot cancellation trend cohort |
| `depot_cancellation_trend_entry` | Depot cancellation trend entry |
| `kit_cancellation_trend` | Kit cancellation trend |
| `kit_cancellation_trend_cohort` | Kit cancellation trend cohort |
| `kit_cancellation_trend_entry` | Kit cancellation trend entry |
| `category_cancellation_trend` | Category cancellation trend |
| `category_cancellation_trend_cohort` | Category cancellation trend cohort |
| `asset_late_trend` | Asset late trend |
| `asset_late_trend_cohort` | Asset late trend cohort |
| `asset_late_trend_reading` | Asset late trend reading |
| `customer_late_trend` | Customer late trend |
| `customer_late_trend_reading` | Customer late trend reading |
| `customer_late_trend_entry` | Customer late trend entry |
| `depot_late_trend` | Depot late trend |
| `depot_late_trend_cohort` | Depot late trend cohort |
| `depot_late_trend_entry` | Depot late trend entry |
| `kit_late_trend` | Kit late trend |
| `kit_late_trend_cohort` | Kit late trend cohort |
| `kit_late_trend_entry` | Kit late trend entry |
| `category_late_trend` | Category late trend |
| `category_late_trend_cohort` | Category late trend cohort |
| `category_late_trend_entry` | Category late trend entry |
| `asset_damage_trend` | Asset damage trend |
| `asset_damage_trend_reading` | Asset damage trend reading |
| `asset_damage_trend_cohort` | Asset damage trend cohort |
| `customer_damage_trend` | Customer damage trend |
| `customer_damage_trend_cohort` | Customer damage trend cohort |
| `customer_damage_trend_entry` | Customer damage trend entry |
| `depot_damage_trend` | Depot damage trend |
| `depot_damage_trend_cohort` | Depot damage trend cohort |
| `depot_damage_trend_entry` | Depot damage trend entry |
| `kit_damage_trend` | Kit damage trend |
| `kit_damage_trend_cohort` | Kit damage trend cohort |
| `kit_damage_trend_entry` | Kit damage trend entry |
| `category_damage_trend` | Category damage trend |
| `category_damage_trend_cohort` | Category damage trend cohort |
| `category_damage_trend_entry` | Category damage trend entry |
| `asset_maintenance_trend` | Asset maintenance trend |
| `asset_maintenance_trend_cohort` | Asset maintenance trend cohort |
| `asset_maintenance_trend_reading` | Asset maintenance trend reading |
| `depot_maintenance_trend` | Depot maintenance trend |
| `depot_maintenance_trend_reading` | Depot maintenance trend reading layer |
| `customer_maintenance_trend` | Customer maintenance trend |
| `customer_maintenance_trend_cohort` | Customer maintenance trend cohort |
| `customer_maintenance_trend_entry` | Customer maintenance trend entry shaping |
| `kit_maintenance_trend` | Kit maintenance trend |
| `kit_maintenance_trend_cohort` | Kit maintenance trend cohort |
| `category_maintenance_trend` | Category maintenance trend |
| `category_maintenance_trend_cohort` | Category maintenance trend cohort |
| `asset_payment_trend` | Asset payment trend |
| `asset_payment_trend_cohort` | Asset payment trend cohort |
| `asset_payment_trend_reading` | Asset payment trend reading |
| `customer_payment_trend` | Customer payment trend |
| `customer_payment_trend_cohort` | Customer payment trend cohort |
| `depot_payment_trend` | Depot payment trend |
| `depot_payment_trend_cohort` | Depot payment trend cohort |
| `category_payment_trend` | Category payment trend |
| `category_payment_trend_cohort` | Category payment trend cohort |
| `kit_payment_trend` | Kit payment trend |
| `kit_payment_trend_cohort` | Kit payment trend cohort |
| `asset_charge_trend` | Asset charge trend |
| `asset_charge_trend_cohort` | Asset charge trend cohort |
| `asset_charge_trend_reading` | Asset charge trend reading |
| `customer_charge_trend` | Customer charge trend |
| `customer_charge_trend_cohort` | Customer charge trend cohort |
| `customer_charge_trend_reading` | Customer charge trend reading |
| `kit_charge_trend` | Kit charge trend |
| `kit_charge_trend_cohort` | Kit charge trend cohort |
| `depot_charge_trend` | Depot charge trend |
| `depot_charge_trend_cohort` | Depot charge trend cohort |
| `category_charge_trend` | Category charge trend |
| `category_charge_trend_cohort` | Category charge trend cohort |
| `depot_deposit_trend` | Depot deposit trend |
| `depot_deposit_trend_cohort` | Depot deposit trend cohort |
| `depot_deposit_trend_reading` | Depot deposit trend reading |
| `customer_deposit_trend` | Customer deposit trend |
| `customer_deposit_trend_cohort` | Customer deposit trend cohort |
| `customer_deposit_trend_reading` | Customer deposit trend reading |
| `asset_deposit_trend` | Asset deposit trend |
| `asset_deposit_trend_cohort` | Asset deposit trend cohort |
| `asset_deposit_trend_reading` | Asset deposit trend reading |
| `category_deposit_trend` | Category deposit trend |
| `category_deposit_trend_cohort` | Category deposit trend cohort |
| `customer_balance_trend` | Customer balance trend |
| `customer_balance_trend_cohort` | Customer balance trend cohort |
| `kit_deposit_trend` | Kit deposit trend |
| `kit_deposit_trend_cohort` | Kit deposit trend cohort |
| `asset_balance_trend` | Asset balance trend |
| `asset_balance_trend_cohort` | Asset balance trend cohort |
| `asset_balance_trend_reading` | Asset balance trend reading |
| `depot_balance_trend` | Depot balance trend |
| `depot_balance_trend_cohort` | Depot balance trend cohort |
| `kit_balance_trend` | Kit balance trend |
| `kit_balance_trend_cohort` | Kit balance trend cohort |
| `category_balance_trend` | Category balance trend |
| `category_balance_trend_cohort` | Category balance trend cohort |
| `asset_invoice_trend` | Asset invoice trend |
| `asset_invoice_trend_cohort` | Asset invoice trend cohort |
| `asset_invoice_trend_reading` | Asset invoice trend reading |
| `customer_invoice_trend` | Customer invoice trend |
| `customer_invoice_trend_cohort` | Customer invoice trend cohort |
| `category_invoice_trend` | Category invoice trend |
| `category_invoice_trend_cohort` | Category invoice trend cohort |
| `depot_invoice_trend` | Depot invoice trend |
| `depot_invoice_trend_cohort` | Depot invoice trend cohort |
| `kit_invoice_trend` | Kit invoice trend |
| `kit_invoice_trend_cohort` | Kit invoice trend cohort |
| `customer_tax_trend` | Customer tax trend |
| `customer_tax_trend_cohort` | Customer tax trend cohort |
| `customer_tax_trend_reading` | Customer tax trend reading |
| `asset_tax_trend` | Asset tax trend |
| `asset_tax_trend_cohort` | Asset tax trend cohort |
| `asset_tax_trend_reading` | Asset tax trend reading |
| `category_tax_trend` | Category tax trend |
| `category_tax_trend_cohort` | Category tax trend cohort |
| `depot_tax_trend` | Depot tax trend |
| `depot_tax_trend_cohort` | Depot tax trend cohort |
| `kit_tax_trend` | Kit tax trend |
| `kit_tax_trend_cohort` | Kit tax trend cohort |
| `customer_discount_trend` | Customer discount trend |
| `customer_discount_trend_cohort` | Customer discount trend cohort |
| `customer_discount_trend_reading` | Customer discount trend reading |
| `depot_discount_trend` | Depot discount trend |
| `depot_discount_trend_cohort` | Depot discount trend cohort |
| `depot_discount_trend_reading` | Depot discount trend reading |
| `asset_discount_trend` | Asset discount trend |
| `asset_discount_trend_cohort` | Asset discount trend cohort |
| `asset_discount_trend_reading` | Asset discount trend reading |
| `category_discount_trend` | Category discount trend |
| `category_discount_trend_cohort` | Category discount trend cohort |
| `kit_discount_trend` | Kit discount trend |
| `kit_discount_trend_cohort` | Kit discount trend cohort |
| `asset_warranty_trend` | Asset warranty trend |
| `asset_warranty_trend_cohort` | Asset warranty trend cohort |
| `depot_warranty_trend` | Depot warranty trend |
| `kit_warranty_trend` | Kit warranty trend |
| `kit_warranty_trend_cohort` | Kit warranty trend cohort |
| `category_warranty_trend` | Category warranty trend |
| `asset_insurance_trend` | Asset insurance trend |
| `asset_insurance_trend_cohort` | Asset insurance trend cohort |
| `asset_insurance_trend_reading` | Asset insurance trend reading |
| `depot_insurance_trend` | Depot insurance trend |
| `depot_insurance_trend_cohort` | Depot insurance trend cohort |
| `kit_insurance_trend` | Kit insurance trend |
| `kit_insurance_trend_cohort` | Kit insurance trend cohort |
| `quote_matching` | Reading the sent-quote log and deriving conversion state; one reservation converts at most one quote |
| `retention` | Archive candidates by age and the one safe purge (read notifications past a floor) |
| `operators` | Registered actor identities and roles (`admin`/`operator`/`viewer`); enforcement is opt-in at CLI dispatch |
| `operators_access` | Strict-mode access enforcement for registered operators |
| `operator_activity` | Who did what, counted from the audit log by actor and action |
| `operator_activity_breakdown` | Operator activity breakdown |
| `doctor` | One read-only operational sweep: overdue rentals, maintenance due, credit-limit breaches, stale deliveries and similar warnings |

### Shared helpers and pure rules

| Module | Owns |
| --- | --- |
| `selection` | The one definition of a reservation selection: window, customer, kit expansion, duplicate refusal, blocking-status constants |
| `blocks` | The one window-blocking rule shared by maintenance, inspections and transfers |
| `notifications` | The customer notification inbox other features write into |
| `markers` | Shared helpers for audit-marker registers: instant validation, storable cents, asset lookup, JSON detail parsing and marker writes |
| `pricing` | Billable days with the two-hour grace, quotes, pricing rules, late charges |
| `money` | Integer-cent amounts; exact parsing and formatting, percentages, even splits |
| `timeparse` | UTC ISO-8601 instants with second precision; naive input refused; half-open overlap |
| `validation` | Small shared validators; every failure is a typed `ValidationError` |
| `errors` | Typed errors with stable codes and the exit-status contract |

### Persistence, data movement, operations

| Module | Owns |
| --- | --- |
| `store` | The SQLite file: owner-only creation, WAL, foreign keys, founding migrations, `BEGIN IMMEDIATE` transactions, audit log, integrity check |
| `private_file` | Owner-only file creation (mode 0600, tightened through the open descriptor where the platform allows) before the database writes into it |
| `schema_migrations` | Append-only migrations from version 6 on, concatenated after the founding set by `store` |
| `transfer_io` | Export of allowlisted tables as CSV or JSON; CSV text cells neutralised against formula injection |
| `importing` | Import of depots, customers, categories and assets, row by row under savepoints, with a row cap |
| `bookings_import` | Import of the day's bookings from a spreadsheet file through the real reservation services; a repeated booking is reported and skipped, never double-booked |
| `webui` | The local counter screen server (127.0.0.1 only, per-process form token, foreign Host/Origin refused); dispatches every form to the same domain services as the CLI and owns the explicit shop setup |
| `webui_pages` | Rendering of the one-page rental day (setup, import preview, booking creation, state-appropriate reservation actions, balances, backup/restore); writes nothing itself |
| `importing_parse` | Import text parsing |
| `importing_fields` | Import field validation |
| `backup` | Verified backup and restore through the SQLite backup API; restore checks schema contiguity, expected tables and foreign keys |
| `observability` | Structured logging (structlog) and error-tracking hooks with optional Sentry forwarding; the only reader of the `KITWARD_LOG_*` / `KITWARD_SENTRY_DSN` environment; re-exports health and metrics |
| `observability_render` | Log field sanitising and rendering |
| `observability_errors` | Observability errors |
| `secrets` | Secret resolution through an operator-managed secret manager: OS keyring (optional `secrets` extra), mounted secret-file directory, or environment (`<NAME>_FILE` or plain); redacted `SecretValue`, typed `bad_secret` errors, a configured-but-unusable backend never falls back silently |
| `health_metrics` | `health_check` (degrades, never crashes, on a broken database) and `metrics` with Prometheus exposition; money follows the ledger |
| `health_metrics_checks` | The health-check layer behind `health_metrics`: guarded integrity, foreign-key, schema, file-permission and journal-mode checks |
| `__init__` | Package docstring and `__version__` only |

## Data model

One SQLite database holds everything. Instants are stored as UTC
ISO-8601 text with second precision (`2026-02-02T09:00:00Z`), money as
integer cents in `*_cents` columns, and statuses as checked text.
Foreign keys are enforced on every connection. Registry records
(depots, categories, assets, customers, kits, vendors) are addressed by
a short human `code` that is unique within its kind and never reused or
renamed; operational records (reservations, rentals, deliveries,
claims, purchase orders, service plans) are addressed by integer id.

The schema grows by append-only migrations: versions 1-5 in `store`,
versions 6 on in `schema_migrations`, concatenated into
`store.MIGRATIONS` and applied in order, each in its own transaction
and recorded in `schema_migrations`. A shipped migration is never
edited; a schema change is the next number, added in
`schema_migrations`. Opening a database whose schema is newer than the
code, or whose migration sequence has a gap, is refused with a typed
environment error instead of guessing.

| Migration | Tables added |
| --- | --- |
| 1 | `depots`, `customers`, `categories`, `assets`, `kits`, `kit_items`, `reservations`, `reservation_lines`, `rentals`, `charges`, `payments`, `maintenance_orders`, `inspections`, `transfers`, `audit_log` |
| 2 | `waitlist_entries`, `notifications` |
| 3 | `deliveries` |
| 4 | `claims` |
| 5 | `vendors`, `purchase_orders`, `purchase_order_lines` |
| 6 | `service_plans` |
| 7 | `operators` |
| 8 | `meter_readings` |
| 11 | `cross_hires` |

Relationships that carry rules:

- A reservation has one customer and one `reservation_lines` row per
  asset; each line snapshots the asset's daily rate and deposit at
  draft time. A rental belongs to exactly one reservation
  (`rentals.reservation_id` is unique).
- Charges and payments hang off a rental; payments also name the
  customer, so unallocated settlements are representable. Charge kinds
  are `rental`, `late`, `damage`, `cleaning`, `delivery`, `other`;
  payment kinds are `payment`, `deposit`, `refund`, `writeoff`.
- Deliveries and claims belong to a rental (a claim also names the
  asset). Maintenance orders, inspections, transfers and service plans
  belong to an asset. A purchase order belongs to a vendor and has
  lines per category; receiving a line creates assets, it does not
  create a second stock record.
- `audit_log` records actor, action, entity, entity id, a human detail
  string and the instant, inside the same transaction as the change.

State machines are enforced in the domain modules and mirrored by
`CHECK` constraints: reservations move `draft -> confirmed ->
fulfilled`, or to `cancelled`/`expired`; rentals are `out` then
`returned`; assets move `available -> maintenance/retired/lost`,
`maintenance -> available/retired`, `lost -> available`, and `retired`
is terminal. Claims, deliveries, maintenance orders, transfers,
waitlist entries and purchase orders follow the lifecycles documented
in `docs/commands.md`. An illegal transition is a typed state error,
never a silent no-op (the few deliberate idempotent operations, such
as deactivating an already inactive vendor or plan, say so in their
docstrings and write no second audit row).

There is deliberately no table for quotes, recurring series, invoices
or payment plans. A quote is a pure answer, a series is ordinary draft
reservations created atomically, an invoice is a document derived
from the ledger, and a payment plan is a computed schedule whose
progress is re-derived from its marker payments; persisting any of
them would create a second source of truth that could disagree with
the ledger. Calendars, depreciation schedules and labels are likewise
derived views over the register and the booking tables.

Two further shapes recur. **Audit-marker registers** keep their state
as `audit_log` rows with a JSON `detail`, written through `markers`:
customer groups, asset documents, insurance policies and claims,
warranty claims, rate changes, asset disposal, condition photos,
contract rates, fuel purchases, surveys, the sent-quote log and
payment-reminder sends. The latest marker wins where
the register is a current-state view; history stays in the trail.
A marker that cannot be parsed (only possible through direct database
writes) is reported as unreadable or corrupt and transitions refuse
rather than guess. **Caller-held definitions** keep policy outside
the database entirely: discount codes, rate cards, seasonal calendars,
depot capacity limits, depot budgets, depot opening hours and loyalty
tier thresholds are mappings passed on every
call, validated strictly (unknown fields, overlaps and duplicates
refused), so nothing records which definition priced a past preview
unless the caller folds it into a booking. Both shapes are documented
in their modules, including what they cannot prove.

## Invariants

- **No double booking.** An asset cannot be on two overlapping
  confirmed or fulfilled reservations, nor be booked over a live
  maintenance window or transfer window; scheduling maintenance or a
  transfer over a live booking is refused by the same rule
  (`blocks`, `selection`). Windows are half-open: one ending at 09:00
  and another starting at 09:00 do not clash. Drafts and waitlist
  entries hold nothing; confirmation re-checks every clash inside the
  write transaction, so two competing drafts resolve to exactly one
  winner.
- **Snapshotted prices.** Rates and deposits are copied onto
  reservation lines when the draft is created, and the quoted total is
  authoritative at checkout. Later price changes, and pricing rules
  applied to other quotes, never rewrite an existing booking. Pricing
  rules (weekend uplift, long-rental and customer discounts) are
  per-quote inputs, never stored policy, and never touch the deposit.
- **Exact money.** All amounts are integer cents. Text amounts parse
  through `Decimal`; fractional cents, thousands separators, exponent
  notation and blank strings are refused rather than rounded or
  guessed. Percentages round half away from zero, per documented step,
  and splits across reservation lines or depots always sum back to the
  original charge to the cent. A single stored amount is capped
  (`ledger.MAX_AMOUNT_CENTS`) so sums cannot overflow SQLite integers;
  oversized amounts and ids are typed refusals, never raw crashes.
- **Deposits are custody, not revenue.** A deposit held is excluded
  from charges, balances and statement payment totals; a deposit
  refund returns custody money and likewise never settles what the
  customer owes. Only payments, write-offs and ordinary refunds move
  a balance. A deposit refund never exceeds the deposit still held,
  an ordinary refund never exceeds the net cash received, and a
  write-off never exceeds what is owed, so none of them can
  manufacture credit from nothing. The deposit-refund marker cannot
  be forged through the general payment path.
- **Credit and blocking are checked at the counter.** A blocked
  customer cannot confirm a booking or check out, even if the draft
  predates the block. When a credit limit is set, checkout is refused
  if the projected balance (current balance plus quote minus deposit
  held) would exceed it. A limit of zero means no limit.
- **Whole days, one grace rule.** Rental and late time bill in whole
  days with a two-hour grace on the final day, from `pricing` only, so
  quotes, checkout and late charges cannot disagree about what a day
  is. A late day costs one daily rate per asset on the rental.
- **One transaction per multi-row write.** Every mutation runs inside
  a single `BEGIN IMMEDIATE` transaction; nested domain calls join the
  outer transaction instead of committing early, so check-then-write
  rules re-read state under the write lock and a failure anywhere
  rolls the whole operation back, audit rows included. The deliberate
  exceptions are partial by design and say so: import applies each
  row under its own savepoint (good rows commit, bad rows are
  reported by number), series cancellation and service-plan
  generation report a per-item outcome, and each of those items is
  itself atomic.
- **Exactly-once money side effects.** A delivery fee is charged once
  at scheduling and reversed exactly once if the job fails or is
  cancelled; a settled claim posts its insurer credit exactly once
  because `settled` is terminal; service-plan generation resets a
  plan's clock only when an order is actually created, so re-running
  it generates nothing twice.
- **Read-only means read-only.** Quotes, invoices, reports, `health`,
  `metrics` and `doctor` write nothing: no rows, no audit entries, no
  sweeps. A promotable waitlist entry is reported by `doctor`, not
  promoted; invoice tax is shown on the document, not posted to the
  ledger.
- **Meters never go backwards**, and a failed inspection takes an
  asset out of service while a later pass does not by itself return
  it. Retired and lost assets are never resurrected by inspections,
  waitlist promotion or service-plan generation.
- **No silent repair.** Unknown fields in imports and quote requests,
  naive times, fractional-second instants (storage is second
  precision, so they are refused rather than truncated), duplicate
  asset selections and over-receipts are refused with typed errors.
  Nothing is clamped, defaulted or skipped without being reported.
  Batch inputs are capped (import rows, selection size, cancel and
  mark-read batches) and refused up front, before anything is written.

## Errors and exit codes

Every deliberate failure is a `KitwardError` subclass carrying a stable
machine-readable `code` (for example `booking_conflict`,
`customer_blocked`, `credit_limit`, `duplicate_code`, `bad_window`,
`db_open`) and a human message. Codes are part of the interface;
messages may improve, codes do not change meaning.

| Exit status | Meaning | Error classes |
| --- | --- | --- |
| 0 | Answered, or the operation completed | — |
| 1 | Negative or partial answer: not found, conflict, illegal state, a priced-but-unbookable quote, a partial import or series cancellation, `doctor`/`health` warnings | `NotFoundError`, `ConflictError`, `StateError` |
| 2 | Unusable input or environment: bad values, unknown fields, an unparseable file, a database that cannot be opened or migrated | `ValidationError`, `EnvironmentError_` |

With `--json` (or `--format json`) results are JSON on stdout and
errors are JSON on stderr as `{"error", "message", "exit_status"}`;
otherwise errors print as `error [code]: message` on stderr. Argument
conversion failures (bad money, naive times) are argparse errors and
also exit 2. A corrupt or read-only database file surfaces as the
typed `db_open` environment error, never as a traceback.

## Security boundary

Kitward is a local tool: it opens the one SQLite file named by `--db`
and listens on no network port. It sends data nowhere unless the
operator explicitly configures error tracking, in which case only
captured error payloads go to Sentry, using the one secret Kitward
reads — a DSN supplied directly or, preferably, resolved through a
secret manager (OS keyring, mounted secret-file directory, or a
secret-manager mounted file named by `KITWARD_SENTRY_DSN_FILE`,
validated owner-only before it is read; a configured-but-broken
backend fails closed instead of falling back). The database file itself is the
security boundary; `docs/security.md` states the full threat model,
the secret-delivery contract and the rotation procedure.

- The database is created owner-only (`0600`) before SQLite writes
  anything into it, and backups and restores keep the same
  permissions. Backup copies through the SQLite backup API into a
  temporary owner-only file, verifies the copy (integrity and
  foreign keys), and only then publishes it; restore validates
  integrity, foreign keys, a contiguous migration sequence and the
  presence of every table those migrations create before the
  destination is touched, and neither overwrites an existing file
  unless explicitly told to. Symlink destinations are resolved before
  comparison, so a backup cannot be pointed at the live database.
- The `--actor` name recorded in `audit_log` is attribution, not
  authentication: anyone who can run the command can pass any actor
  name, so the audit trail answers "what was recorded as happening",
  not "who proved they did it". Registered operators give actor codes
  a role, and setting `KITWARD_REQUIRE_OPERATOR=1` makes CLI dispatch
  refuse unregistered actors and read-only roles on write commands;
  that is a guardrail against accidents, still not authentication,
  because the actor name itself is self-asserted. Protect the file
  with filesystem permissions and treat anyone with write access to
  it as an operator.
- No payment credentials are stored. Payment rows hold kind, amount, a
  free-text method label and a note. Amounts, codes and text fields
  are validated on the way in, and all SQL is parameterised; the only
  dynamic SQL is over allowlisted table and column names in export.
- Exports contain exactly the allowlisted columns of the table asked
  for, which for customers includes names, contact details and
  balances. Review an export before sharing it. Text cells that a
  spreadsheet would execute as a formula are prefixed with an
  apostrophe on CSV export and rendering, and import removes exactly
  that prefix again. Imports are validated field by field, unknown
  fields are refused and the row count is capped, so a file cannot
  smuggle in columns the domain does not accept or hold the write
  transaction open without bound.

See `SECURITY.md` for the short version and `docs/runbook.md` for
backup, restore and day-to-day operation.

## Build, CI and release

There is no deployment pipeline, deliberately: Kitward is a local
CLI, so nothing is published from CI and there is no service to roll
out. The operator builds the artefact they run — the wheel/sdist
(`uv build`) or the Docker image — from a checkout they control. What
CI (`.github/workflows/ci.yml`) proves on every push and pull request
is that such a build would be sound:

- **Declared ranges, locked inputs.** `pyproject.toml` declares each
  direct dependency as its tested compatible range — one runtime
  dependency (`structlog>=26.1,<27`) plus the optional `sentry`
  (`sentry-sdk>=3.1,<4`) and `secrets` (`keyring>=25.7,<26`) extras,
  each imported only when its feature is configured — so installing
  the package does not force one exact version into an operator's
  environment. The exact resolved set is pinned in `uv.lock`:
  dependencies install with `uv sync --locked` (the installer itself
  is pinned), so CI tests the exact versions recorded there, and
  `pip-audit` fails the build on a known-vulnerable locked version.
  Dependabot proposes weekly updates for the Python dependencies, the
  Dockerfile base image and the workflow actions; merging one still
  requires the full gate, and widening a declared range is a
  deliberate change made only after the new version passes it.
- **Pinned actions, least privilege.** Workflow actions are pinned
  by full commit SHA with the version as a comment, so a moved tag
  cannot change what CI executes; the workflow token is
  `contents: read` and checkout does not persist credentials. Jobs
  carry timeouts, and a newer push cancels a superseded run of the
  same ref.
- **Gates.** Ruff lint and format, the filtered-duplication ceiling,
  `mypy --strict`, and the test suite with its coverage floor across
  Linux, macOS and Windows on Python 3.10–3.12.
- **Package smoke test.** The sdist and wheel are built, the wheel
  is installed into a clean environment away from the source tree,
  and the installed console script must answer `--version`, `init`
  and `health` — the artefact, not just the checkout, is verified.

A release is a version bump in `pyproject.toml` and
`src/kitward/__init__.py`, a `CHANGELOG.md` entry and a tag, made by
the maintainer; the tag is the record, and distribution to operators
happens outside this repository's automation.
