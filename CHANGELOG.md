# Changelog

## 0.32.1

- Every report reads the same owed figure, tax included, from one
  calculation; revenue and profit stay before tax. Invoice show,
  text and csv read the rate, terms, name and timezone frozen with
  the rental, and a different `--tax-percent` refuses naming the
  frozen rate.
- A damage claim settlement whose taxed answer does not mirror the
  damage refuses before any write, naming the answer that settles
  it; mixed taxed and untaxed damage settles as two claims.
- A cancelled refund cannot be retyped back into its month either;
  `--separate` records a genuinely separate refund.
- Money recorded after an invoice was issued is named item by item
  with its tax on the invoice page.
- The tax report names the frozen rates in a month when they
  differ, while its calculation stays at the one rate it states.
- One balance meaning everywhere: what a customer owes includes
  the tax each rental carries at the rate frozen at checkout, on
  its taxable lines only. Checkout from any door freezes the shop
  rate; a rental with no stored rate reads before tax, named so,
  and no surface adds tax a second time. The counter screen reads
  the same balance, so its tax is never added twice.
- A shop upgrading from the previous version keeps its tax: the
  upgrade freezes the stored shop tax rate, payment terms, name
  and timezone onto every rental that has none. With no shop
  settings stored, nothing is invented.
- A cancelled charge or corrected payment cannot be written back
  into its original month under other wording, another kind or an
  earlier day, whether or not the replacement names its rental;
  `--separate` records a genuinely separate operation, and the
  refusal gives both complete commands.
- Settling a damage claim states whether the settlement credit carries
  tax: `claim settle ID --taxed yes|no [--at TIME]`, required and never
  assumed, mirroring the damage charge it offsets. Untaxed damage
  compensation settled `--taxed no` no longer shrinks the tax base.
- Every report command runs: `report operator-activity` no longer
  collides with its own filter names, and a sweep test covers all
  report commands.
- Export refuses the live database and any existing file unless
  `--overwrite` is given for an ordinary file; a destination in a
  folder that does not exist refuses as `bad_destination` instead
  of crashing.
- The screen covers the whole rental day: return, turnaround,
  marking an asset ready for rent again, and renting it out, all
  from the day page.
- An issued invoice keeps the tax rate, payment terms and shop
  identity it was sent with, even after the shop settings change;
  issuing pins them, a preview pins nothing. The invoice page
  keeps the figures the invoice was issued with: money recorded
  after issue is named separately with today's balance due,
  instead of rewriting the sent document.
- Moving a booking keeps its cross-hire with it, and a move
  outside the supplier window refuses with nothing changed.
- A local time that does not exist, or happens twice, in the shop
  timezone refuses instead of being guessed; a time with an
  explicit offset is accepted as written.
- A shop that works by command alone can set itself up:
  `kitward shop set --name --timezone --currency --tax-percent
  --terms-days` and `kitward shop show`, through the same writer
  and rules as the screen, with no default value assumed.

## 0.32.0

Money

- A charge, payment, refund or deposit movement is dated by the day it
  happened and is refused when that day is after today. A scheduled
  delivery's fee keeps the trip's own day when the trip is past and is
  dated today when it is still to come.
- An invoice built with its original `--at` keeps the figures it was
  sent with: money recorded for a later moment is not on it. Without
  `--at` it shows the whole ledger, as before.
- A cancelled charge cannot be written back into its original month
  under other wording, another kind or an earlier day; the refusal
  gives the command that records the replacement on the cancellation
  day.
- An added charge records whether it carries tax. Tax rate and payment
  terms are never assumed: they read as not set until the shop states
  them.
- One deposit balance is read by refunds, checkout, swaps, reports and
  the counter screen; deposit kept against a balance leaves the held
  deposit, and a correction frees it again.
- A report narrowed to one customer no longer names another customer
  in its totals.

Counter work

- The browser screen covers a rental day: customers, bookings,
  checkout, return, payments and invoices, each shown before it is
  saved.
- New: partial returns, half-day and hourly rates, a damage waiver
  capped at the deposit, deposit instalments, counter sale of
  consumables, cross-hire, end-of-day cash drawer, keys and
  accessories, lost property, spare parts, trade account applications,
  a turnaround queue and barcode checkout.
- Booking files import with their problems named row by row; codes and
  serials that only look alike are refused.

Reports

- The monthly trend reports keep four metrics -- revenue, profit,
  utilization and damage. The other seventeen trend metrics
  (balance, booking, cancellation, charge, demand, deposit,
  discount, insurance, invoice, late, lifetime, maintenance,
  payment, profitability, tax, warranty and working-capital) are
  removed, because each topic already has an ordinary report;
  asking for a removed metric is refused by name with the four
  remaining metrics and that ordinary report. The four remaining
  metrics' figures are unchanged.

## 0.31.0

- Trend scaffolding is unified further: shared blank-month builder,
  checked-window prologue, and trend-rows flattening in the shared
  support module, with cohort and entry modules migrated onto them.
  Report output is unchanged.

## 0.30.0

- The report fleet's rounding and percent helpers are unified: support
  and reading modules re-export the shared implementations instead of
  carrying their own copies, so half-away-from-zero two-decimal
  presentation is defined once. Helpers with genuinely different
  semantics (exact-fraction percents, capped tier progress, floor-based
  working-capital rounding) keep their own implementations.

## 0.29.0

- Structural clean-up across the report fleet: every trend report now
  builds its reason flags through one shared helper, and the support
  modules share a single limit check instead of carrying their own
  copies. Validation wording for limits is uniform everywhere.
- The warranty and insurance trend seeders moved out of the test
  configuration into their own module, re-exported so existing tests
  are unchanged.

## 0.28.1

- Type-checking in the locked environment is clean again: the shared
  limit helper is exported explicitly where reports re-use it, the
  occupancy forecast imports the shared percent helper directly, and
  the optional Sentry SDK is declared to the type checker as an
  optional dependency.

## 0.28.0

- Helper unification across the report layer: per-module copies of
  the limit, moment, rounding and percent checks now import the
  shared `trend_support` versions, validation wording is consistent
  fleet-wide, and required time bounds refuse `None` and broken
  timezone objects with typed errors instead of defaulting or
  crashing.

## 0.27.0

- Shared trend support: the ten-year window cap and trend helpers
  now live in one `trend_support` module used by every report,
  replacing per-module copies; migration scripts split on complete
  statements so triggers and semicolon literals apply cleanly.

## 0.26.0

- Module-structure pass across the report and register layers:
  cohort, reading, entry, scoring and support helpers split out of
  the largest modules at their real seams, behaviour unchanged;
  booking parser groups and operator access enforcement separated;
  phonetic fixture code renamed.

## 0.25.0

- Discount, warranty and insurance trend reports; secret-manager
  resolution; property surveys, photos, documents, insurance,
  warranty, service-plan, rate-card, seasonal and credit suites;
  typed-refusal hardening across registers.

## 0.24.0

- Balance and invoice trend reports; compose secret wiring;
  property invoices and operators suites.

## 0.23.0

- Charge and deposit trend reports; property quotes, waitlist,
  and procurement suites; waitlist and procurement hardening.

## 0.22.0

- Payment trend reports; property maintenance, transfers,
  deliveries, and claims suites; deliveries hardening.

## 0.21.0

- Maintenance and payment trend reports; trend test dedup.
- Property bookings, ledger, and rentals suites.

## 0.20.0

- Damage and maintenance trend reports; analytics dispatch split.
- Bookings and ledger reviews; shared test helpers.

## 0.19.0

- Cancellation and late trend reports; booking trends; health
  metrics hardening; secret-manager wiring and healthcheck.
- Rentals, transfers, maintenance, and store reviews; test splits.

## 0.18.0

- Demand and booking trend reports per asset, customer, depot,
  kit, and category; category utilisation trend.
- Secret-file DSN loading for error tracking; store, maintenance,
  and transfers reviews; test file splits.

## 0.17.0

- Monthly revenue and profit trend reports per asset, customer,
  depot, kit, and category, plus depot utilisation trend.
- Bookings, ledger, rentals, and store reviews; billing/reports/
  operations guides current with exact scenarios.

## 0.16.0

- Revenue growth, asset lifecycle cost, customer wallet, depot
  staffing, maintenance budget, and monthly trend reports
  (utilisation, lifetime, depot revenue, kit utilisation,
  category demand).
- Store and ledger reviews; billing/reports/operations guides
  current with exact scenarios.
- Refactoring: CLI drivers and analytics dispatch split again.

## 0.15.0

- Discount effectiveness, customer service quality, fleet
  renewal, working capital trend, depot capacity utilisation,
  asset profitability trend, customer growth, and depot/kit/
  category profitability reports.
- Import review: CSV header errors typed, duplicate JSON keys
  refused, falsy asset status row error. Backup review: schema
  SQL shape verified, absurd paths/overwrite typed.
- Refactoring: report parser split; seeders split from conftest
  (581 to 194 lines); operations guide current.

## 0.14.0

- Price realization, customer payment risk, fleet availability,
  cost structure, depot growth, revenue forecast accuracy,
  customer concentration, maintenance effectiveness, booking
  quality and depot inventory reports.
- Operators review: absurd role/strict-mode/command inputs typed,
  ambiguous backup operator registry refused, exact active flag.
- Refactoring: report CLI drivers and analytics dispatch split;
  billing/reports guides current with exact scenarios.

## 0.13.0

- Capacity planning, customer acquisition, asset reliability,
  revenue quality, depot throughput, demand forecast, customer
  profitability trend, asset utilisation gap, cash conversion,
  depot load balance, seasonal demand, customer churn risk,
  asset idle ageing and margin analysis reports.
- Security model documentation and health contract tests;
  import/restore hardening (BOM, non-standard JSON, schema
  shape verification, lossless CSV apostrophes).
- Refactoring: CLI test drivers split from conftest; backup
  tests split from report IO tests; cross-report invariants.

## 0.12.0

- Price optimisation, retention cohorts, fleet mix, working
  capital, depot efficiency, rental profitability, asset
  turnover, customer value matrix, maintenance ROI and booking
  funnel reports.
- Hardening: transfer/delivery state rechecks (stale origin,
  out-on-rental, inactive depot, returned rental), quote and
  pricing absurd input caps.
- Refactoring: shared billing/report/operations test drivers.

## 0.11.0

- Occupancy forecast, customer lifetime, damage and late-return
  analytics, depot benchmark, revenue concentration, asset age
  profile, booking cancellations, kit utilization, payment
  behaviour, RFM customer segments, asset health index, demand
  patterns, profit waterfall and service compliance reports.
- Hardening: absurd input caps across ledger, invoices, rentals,
  bookings and upkeep; invoice terminal-escape injection; early
  checkout after an earlier return.
- Refactoring: source modules split under 470 lines; shared
  scenario test drivers.

## 0.10.0

- Revenue breakdown, customer churn, asset downtime, price
  elasticity, depot transfer suggestions, weekly cash flow, ROI
  ranking, seasonality, customer credit score and maintenance
  backlog reports.
- Hardening: absurd input caps across deliveries, claims, waitlist,
  pricing and quotes; delivery completion order; selection bounds.
- Refactoring: every source module at or under 490 lines; shared
  report seeders in the test suite.

## 0.9.0

- Depot scorecard, insurance claims, payment reminders, contract
  rates, asset month calendar, replacement planning, utilization
  trend, maintenance scheduling, deposit aging, customer
  profitability, asset condition, booking lead time, kit pricing,
  operator activity and asset location history.
- Hardening: invoice row forging and CSV formula injection, input
  caps across ledger/procurement/upkeep, fractional instants refused,
  typed export destination errors.
- Largest modules split at real seams; architecture invariants
  pinned by tests.

## 0.8.0

- Fuel purchases and consumption, post-rental surveys, depot opening
  hours with delivery warnings, transfer analytics, quote follow-up
  and conversion, condition photos, asset lifecycle timeline,
  customer loyalty tiers, maintenance forecast and revenue forecast.
- Hardening: log-line forging, health checks on broken databases,
  metrics exposition fallback, and early checkout can no longer steal
  an asset held by an earlier booking.
- Legal author name in package metadata; Sentry is an optional extra.

## 0.7.0

- Insurance register, shift handover snapshot, asset documents,
  customer groups, recorded rate changes, warranty claims, unread
  notification digest, delivery route sheets, depot budgets, fleet
  valuation history, kit completeness with substitutes, seasonal
  pricing, credit control holds, and maintenance cost analysis.
- Hardening: CSV formula-injection neutralisation, backup/restore
  schema and foreign-key verification, capped import size, and
  oversized/fractional input refusals across deliveries, claims,
  waitlist, recurring series and service plans.
- Refactors: split CLI dispatch and parser groups, later schema
  migrations, and shared audit-marker helpers.

## 0.6.0

- Operators registry with opt-in strict mode (roles, last-admin guard,
  admin-only restore), instalment payment plans, depreciation and fleet
  valuation, availability calendar, printable labels and handover
  sheets.
- Rental extensions, meter-reading history with fuel and anomaly
  detection (schema migration 8), depot stocktake and capacity,
  discount codes, customer rate cards, tax reporting, demand forecast,
  data retention, and an asset disposal workflow with separate
  proposer/approver.
- Structured logging (structlog), error-tracking hooks with optional
  Sentry forwarding, health checks, and Prometheus metrics exposition.
- Money-path hardening: writeoff/refund caps, checkout availability
  guard, fractional-window and oversized-input refusals across
  bookings and procurement.

## 0.5.0

- Preventive service plans with time/meter intervals and idempotent
  maintenance-order generation.
- CSV and table result rendering via `--format`.
- Full command documentation (111 commands, verified both directions).
- Refactors: shared reservation selection, split CLI dispatch, split
  vendors/receiving and import/export; every module under the size cap.
- Waitlist fixes for retired assets and sub-second windows.

## 0.4.0

- Damage claims, read-only quotes, deeper reports (aging, depot profit,
  statements, asset ROI), operational doctor checks, and invoices.
- Vendors and purchase orders with partial receiving into the fleet.
- Duplication gate in CI; property and failure-injection test suites;
  shared test seeding helpers; typed errors for corrupt databases.

## 0.3.0

- Delivery and collection logistics with fees and exact reversals
  (schema migration 3).
- Opt-in pricing rules: weekend uplift, long-rental and customer
  discounts, with exact-cent breakdowns.
- Recurring reservation series with atomic expansion and partial cancel.
- Dependency lockfile with locked CI installs; CLI parser and backup
  modules split under the size cap.

## 0.2.0

- Waitlist with FIFO promotion to draft reservations and customer
  notifications (schema migration 2).
- Structured logging configuration, `health` and `metrics` commands,
  `KITWARD_DB` support, Dockerfile and Compose setup.
- Operations and billing guides, importable example data, and tests that
  execute the documented quick start.
- Internal split of upkeep and rentals into focused modules.
- Fixed deposit refunds distorting customer balances: custody money no
  longer settles or un-settles charges.

## 0.1.0

- Initial release: depots, categories, assets, kits and customers;
  reservations with double-booking protection; checkout, return, deposits,
  late and damage charges; payments and balances; maintenance, inspections
  and inter-depot transfers; reports; CSV/JSON import and export; backup and
  restore; full audit trail.
