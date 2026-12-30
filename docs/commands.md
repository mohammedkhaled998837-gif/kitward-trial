# Command reference

Global options come before the command:

```sh
kitward --db kitward.db --actor sam --json <command> ...
```

- `--db PATH` — database file (default `$KITWARD_DB`, else `kitward.db`),
  created owner-only.
- `--actor NAME` — recorded in the audit trail for every mutation
  (default `local`). Attribution, not authentication; see `SECURITY.md`.
- `--json` — machine-readable output. Errors are JSON on stderr too.
- `--log-level LEVEL`, `--log-format text|json` — structured logging to
  stderr (defaults from `$KITWARD_LOG_LEVEL` / `$KITWARD_LOG_FORMAT`).
- `--version` — print the version and exit.

Amounts are plain decimals (`25`, `25.5`, `25.50`); fractional cents are
refused. Times are ISO-8601 with an explicit offset
(`2026-01-05T09:00:00Z`); naive times are refused. Exit codes: 0 answered,
1 negative or partial answer, 2 unusable input or environment.

## Setup, health and registry

- `init` — create or migrate the database.
- `health` — integrity, foreign-key and schema checks with entity counts
  and operational warnings; exits 1 when the status is not `ok`.
- `metrics` — asset, reservation and rental counts by status, plus charge,
  payment, balance and deposit-held totals.
- `doctor [--at TIME]` — one read-only sweep for things needing operator
  attention (overdue rentals, maintenance due, balances over credit
  limits, blocked customers with future bookings, promotable waitlist
  entries, deposits still held after return, stale deliveries and more).
  Exits 1 when any check warns or is critical.
- `web [--port PORT]` — the counter screen on 127.0.0.1 only (default
  port 8767): one page over the same database and the same rules as the
  commands, worked top to bottom. Leave it running while you work;
  stop it with Ctrl-C.
- `depot add --code MAIN --name "Main depot" [--address ...]`
- `depot list [--all]`, `depot show CODE`, `depot activate CODE`,
  `depot deactivate CODE`
- `category add --code TOOLS --name "Power tools"`, `category list`
- `asset add --code DRILL-1 --name "Rotary drill" --category TOOLS
  --depot MAIN --daily-rate 25.00 --deposit 100.00 --replacement 450.00
  [--serial ...] [--meter-hours N] [--service-interval-hours N]`
- `asset list [--depot CODE] [--category CODE] [--status STATUS]`
- `asset show CODE`
- `asset status CODE available|maintenance|retired|lost`
- `asset meter CODE HOURS` — meter readings never go backwards.
- `asset rate CODE --daily-rate MONEY --reason "..." [--at TIME]` —
  recorded rate change; existing reservations keep their rates.
- `asset rate-history CODE` — exits 1 when history has drifted.
- `asset rate-at CODE --at TIME`
- `asset timeline CODE [--from TIME] [--to TIME] [--kind KIND ...]
  [--limit N]` — full lifecycle timeline.
- `asset timeline-rows CODE [--from TIME] [--to TIME]
  [--kind KIND ...] [--limit N]`
- `asset month-calendar CODE --year YYYY --month M`
- `asset month-grid CODE --year YYYY --month M` — printable grid.
- `asset replacement CODE [--at TIME] [--life-years N]
  [--min-score N]` — exits 1 for a replacement candidate.
- `asset condition CODE [--at TIME] [--window-days N]
  [--compare-days N] [--deterioration-threshold N]` — exits 1 when
  deteriorating.
- `asset location-history CODE [--at TIME]` — exits 1 when the
  transfer chain is inconsistent.
- `asset location-history-rows CODE [--at TIME]`
- `asset location-at CODE --at TIME`
- `customer add --code CUST-1 --name "..." [--contact ...]
  [--credit-limit 500.00]`
- `customer list`, `customer show CODE`, `customer block CODE`,
  `customer unblock CODE`
- `customer balance CODE`
- `customer trade-apply CODE --requested-limit MONEY --terms-days N
  [--note ...] [--timezone ZONE]` — submit a trade account (credit)
  application; one waiting application per customer.
- `customer trade-approve CODE --credit-limit MONEY --terms-days N
  [--timezone ZONE]` — approve it; the limit becomes the customer's
  credit limit.
- `customer trade-reject CODE --reason "..." [--timezone ZONE]`
- `customer trade-show CODE [--timezone ZONE]`,
  `customer trade-list [--status submitted|approved|rejected]
  [--timezone ZONE]` — latest application / all applications, times
  shown in the given or shop timezone.
- `kit create --code KIT-1 --name "..." --asset A --asset B`
- `kit list`, `kit show CODE`
- `kit packing-list CODE [--width N]` — printable checklist.
- `kit status CODE [--at TIME]` — completeness and substitutes;
  exits 1 when incomplete.
- `kit status-all [--at TIME]`
- `kit price-preview CODE --from TIME --to TIME
  (--bundle-percent N | --bundle-daily-rate MONEY)` — exits 1 when
  incomplete.
- `kit price-rows CODE --from TIME --to TIME
  (--bundle-percent N | --bundle-daily-rate MONEY)`
- `kit compare-bundles CODE... --from TIME --to TIME
  (--bundle-percent N | --bundle-daily-rate MONEY)`
- `label asset CODE [--width N]` — printable asset label.
- `label sheet [CODE ...] [--depot CODE] [--per-page N] [--width N]`

## Bookings

- `reservation quote --customer CUST-1 --from TIME --to TIME
  [--asset CODE ...] [--kit CODE ...] [--at TIME]
  [--validity-hours N]` plus the pricing-rule
  flags below — prices the window and reports per-asset availability
  without writing anything. A quote is valid for the period your shop
  states when sending it; enter that period with `--validity-hours`.
  Kitward supplies no standard validity: with no period entered,
  `valid_until` reads as not set. The quote holds nothing. Exits 1 when the window is priced but
  not currently bookable.
- `reservation create --customer CUST-1 --from TIME --to TIME
  [--asset CODE ...] [--kit CODE ...] [--note ...]` — creates a draft with
  rates and deposits snapshotted onto its lines.
- Pricing-rule flags, accepted by both `reservation quote` and
  `reservation create`: `--weekend-uplift-percent N` (0–200, added for
  each billable day starting on the weekend days your shop names with
  `--weekend-days fri,sat` in your shop's timezone named with
  `--weekend-timezone Africa/Cairo`; Kitward does not assume Saturday
  and Sunday, and does not judge the weekend in UTC unless your shop
  is on UTC — limitation: with no weekend named, uplift still prices
  Saturday and Sunday in UTC and the quote says so in
  `weekend_definition`, so shops whose weekend or timezone differs
  will price the wrong days until they name theirs),
  `--long-rental-threshold-days N` with `--long-rental-discount-percent N`
  (0–90, the two must be given together), and
  `--customer-discount-percent N` (0–90, applied after the long-rental
  discount). Rules are per quote, never stored policy, and never touch
  the deposit.
- `reservation confirm ID` — refuses double bookings, maintenance blocks,
  transfer windows, unavailable assets and blocked customers.
- `bookings import --file bookings.csv [--date-format %d/%m/%Y] [--dry-run]`
  — import the day's bookings from an ordinary CSV file with columns
  `customer_code,asset_code,starts_on,ends_on`. Dates are `YYYY-MM-DD`
  unless `--date-format` names the file's own format. Each good row
  becomes a confirmed reservation priced from the asset; a missing
  customer or asset, a duplicate booking and an overlap are reported
  by spreadsheet row number and skipped, and the command exits 1.
  `--dry-run` checks the file and writes nothing. Semicolon files
  from Excel are accepted.
- `reservation cancel ID`, `reservation show ID`
- `reservation list [--status STATUS] [--customer CODE]`
- `reservation expire [--now TIME]` — expires drafts and confirmed bookings
  whose window has ended.
- `reservation series-preview --from TIME --duration-hours N
  --occurrences N [--interval-days N]` — the windows a recurring series
  would draft, without writing anything.
- `reservation series-create --customer CUST-1 --from TIME
  --duration-hours N --occurrences N [--interval-days N]
  [--asset CODE ...] [--kit CODE ...] [--note ...]` — drafts one
  reservation per occurrence, all-or-nothing: if any occurrence is
  refused, none are created. Each draft is confirmed individually.
- `reservation series-cancel ID [ID ...]` — cancels each id that can still
  be cancelled and reports a per-id outcome; exits 1 when any id was
  skipped (already fulfilled, expired, cancelled or unknown).
- `availability --from TIME --to TIME [--depot CODE]`

Rental days bill in whole days with a two-hour grace on the last day.

## Waitlist and notifications

- `waitlist join --customer CUST-1 --asset DRILL-1 --from TIME --to TIME
  [--note ...]` — queues for that exact asset and window; holds nothing.
- `waitlist list [--asset CODE] [--status STATUS]`
- `waitlist leave ID` — only a waiting entry can leave.
- `waitlist promote [--now TIME]` — promotion sweep in join order: entries
  whose window is still ahead and whose asset is free become draft
  reservations with a customer notification; entries whose window has
  ended expire, also with a notification. A blocked entry never blocks
  the queue behind it, and a promoted draft still has to be confirmed.
- `notification list --customer CUST-1 [--unread]`
- `notification read ID`
- `notification digest [--customer CODE] [--kind KIND]` — unread
  grouped by customer and kind; exits 1 while any are unread.
- `notification digest-text [--customer CODE] [--kind KIND]`
- `notification mark-read ID...`

## Rentals and billing

- `rental checkout RESERVATION_ID [--at TIME] [--deposit-held 100.00]`
- `rental return ID [--at TIME] [--damage 10.00] [--cleaning 5.00]
  [--meter-hours N] [--note ...]` — late days bill at the daily rate after
  the same two-hour grace.
- `rental show ID` — statement: lines, charges, payments, balance, deposit.
- `rental handover ID [--width N]` — printable handover sheet.
- `rental extend ID --to TIME` — extend an out rental; extra billable
  days are priced under the reservation's stored pricing rule.
- `rental extend-quote ID --to TIME` — priced extension showing days,
  discount and amount, and the damage-waiver terms for extension days;
  exits 1 when blocked by a conflict.
- `rental swap ID --from ASSET --to ASSET [--at TIME]
  [--deposit-delta 25.00] [--charge-dearer] [--note ...]` — replace a
  broken asset on an out rental with a same-category replacement for
  the remaining window. The remaining days are repriced under the
  reservation's pricing rule (discounts and weekend uplift included):
  a cheaper replacement credits the difference, and a dearer one
  charges nothing and keeps the agreed price unless `--charge-dearer`
  is given explicitly. `--deposit-delta` is deposit custody actually taken
  (positive) or handed back (negative) at the swap, never guessed. The
  broken asset goes into maintenance on a breakdown order.
- `rental list [--status out|returned] [--overdue-as-of TIME]`
- `rental charge ID --kind rental|late|damage|cleaning|delivery|other
  --amount 10.00 [--note ...]` — negative amounts are explicit adjustments.
- `rental pay --customer CODE --amount 50.00
  [--kind payment|refund|writeoff] [--rental ID] [--method ...] [--note ...]`
- `rental refund-deposit ID --amount 100.00 [--method ...]` — after return,
  never more than the deposit held.
- `invoice show RENTAL_ID [--tax-percent N] [--at TIME] [--terms-days N]` —
  the invoice document for a rental: charge lines grouped by kind, tax on
  a positive subtotal only, payments applied, balance due, and the deposit
  custody section kept separate. Tax percent and payment terms have no
  default: until your shop enters its country's tax rate with
  `--tax-percent` and its own terms with `--terms-days`, both show as not
  set and no tax figure is presented as your rate. Building an invoice
  writes nothing; the
  number is `INV-<issued year>-<rental id>`, so a rebuild after new
  charges is a revised document under the same number.
- `invoice text RENTAL_ID [--tax-percent N] [--at TIME] [--terms-days N]` —
  the same invoice as aligned plain text.
- `invoice csv RENTAL_ID [--tax-percent N] [--at TIME] [--terms-days N]` —
  the same invoice as CSV rows with exact cents.

## Delivery and collection

Jobs are scheduled against a rental that is out: a delivery no later than
the due instant, a collection at or after checkout with no upper bound.
One active job of each kind per rental. A positive `--fee` is charged to
the rental at scheduling and reversed exactly if the job fails or is
cancelled. Completing a collection does not return the rental.

- `delivery schedule --rental ID --kind delivery|collection
  --address "..." --at TIME [--fee 20.00] [--note ...]`
- `delivery dispatch ID` — `scheduled` to `en_route`.
- `delivery complete ID [--at TIME]`
- `delivery fail ID [--reason ...]`, `delivery cancel ID [--reason ...]` —
  cancel only before dispatch; both reverse any fee charged.
- `delivery list [--rental ID] [--status STATUS] [--on YYYY-MM-DD]`
- `delivery manifest YYYY-MM-DD` — one UTC day's run sheet: jobs, counts
  and fees by status, and the net fees excluding reversed jobs.
- `delivery route --date YYYY-MM-DD [--depot CODE]` — stops grouped by
  customer and address in diary order.
- `delivery route-sheet --date YYYY-MM-DD [--depot CODE]` — printable
  route sheet.

## Damage claims

A claim follows damage to one asset on one rental from `open` through
`assessed` and `approved` to `settled`, or to `rejected` from `open` or
`assessed`. Only one claim per rental and asset may be open or assessed at
a time. Settling posts the assessed amount back to the rental as a
negative `damage` adjustment — the insurer covers that part — exactly
once.

- `claim open --rental ID --asset CODE --claimed 250.00
  [--insurer ...] [--policy-ref ...] [--note ...]`
- `claim assess ID --assessed 200.00`
- `claim approve ID`
- `claim reject ID [--reason ...]`
- `claim settle ID [--at TIME]`
- `claim show ID`
- `claim list [--rental ID] [--status STATUS]`
- `claim summary` — counts and claimed/assessed/settled totals by status.

## Upkeep

- `maintenance schedule --asset CODE --kind service --from TIME --to TIME
  [--cost 40.00] [--note ...]` — blocks bookings for the window.
- `maintenance start ID`
- `maintenance complete ID [--cost 46.50] [--meter-at-service N]`
- `maintenance cancel ID`
- `maintenance list [--asset CODE] [--status STATUS]`
- `maintenance due` — assets at or past their service interval.
- `maintenance propose ASSET_CODE --duration-hours N --from TIME
  --to TIME [--count N] [--buffer-hours N] [--workday-start H
  --workday-end H] [--exclude-order ID]` — exits 1 when fewer windows
  than requested fit.
- `maintenance propose-rows ASSET_CODE --duration-hours N --from TIME
  --to TIME [--count N] [--buffer-hours N] [--workday-start H
  --workday-end H] [--exclude-order ID]`
- `maintenance check ASSET_CODE --from TIME --to TIME
  [--buffer-hours N] [--exclude-order ID]` — exits 1 when not free.
- `inspection record --asset CODE --result pass|fail [--damage 10.00]
  [--rental ID] [--note ...]` — a fail takes the asset out of service.
- `inspection list [--asset CODE] [--rental ID]`
- `transfer plan --asset CODE --to-depot CODE --from TIME --to TIME
  [--note ...]`
- `transfer dispatch ID`, `transfer receive ID`, `transfer cancel ID` —
  receiving moves the asset's depot.
- `transfer list [--asset CODE] [--status STATUS]`
- `service-plan create --asset CODE --name "..." --interval-days N
  [--interval-meter N] [--last-done-at TIME]` — preventive upkeep every N
  days and, optionally, every N meter hours, whichever comes first.
- `service-plan list [--asset CODE] [--include-inactive]`
- `service-plan show ID`, `service-plan deactivate ID`
- `service-plan due [--as-of TIME]` — plans whose interval has elapsed.
- `service-plan generate [--as-of TIME]` — books a one-day maintenance
  window per due plan and resets its clock only when an order is
  actually created, so re-running generates nothing twice. Plans that
  clash or are already covered are skipped and reported, clock untouched.

## Procurement

Vendors supply new assets through purchase orders. An order moves
`draft` to `placed` to `partially_received` to `received`, and can be
cancelled only before any goods arrive. Receiving creates real assets,
`available` at the receiving depot in each line's category.

- `vendor create --code ACME --name "Acme Plant" [--email ...]
  [--lead-time-days N]`
- `vendor list [--include-inactive]`, `vendor show CODE`
- `vendor deactivate CODE` — placed orders stay receivable; new orders
  for an inactive vendor are refused.
- `purchase-order create --vendor ACME --file lines.json
  [--expected-at TIME] [--note ...]` — `lines.json` is a JSON list of
  objects with `category_code`, `description`, `quantity` and
  `unit_cost_cents` (integer cents). A draft commits nothing.
- `purchase-order place ID [--ordered-at TIME]` — the expected date
  defaults to the ordered date plus the vendor's lead time.
- `purchase-order receive ID --depot MAIN --file receipts.json` —
  `receipts.json` is a JSON list of objects with `line_id`, `quantity`,
  `asset_codes` (one new code per unit), `daily_rate_cents` and
  `deposit_cents`, plus optional `replacement_cents` (defaults to the
  line's unit cost) and `name` (defaults to the line description).
  Over-receipt and duplicate asset codes refuse the whole receipt.
- `purchase-order cancel ID [--reason ...]`
- `purchase-order show ID`
- `purchase-order list [--vendor CODE] [--status STATUS]`
- `purchase-order summary` — counts and committed spend by status and
  vendor; drafts and cancelled orders commit nothing.

## Reports

- `report utilization --from TIME --to TIME`
- `report revenue --from TIME --to TIME` — total, by kind, by depot.
- `report depot-profit --from TIME --to TIME` — revenue per depot minus
  completed maintenance cost, with delivery-fee reversals shown.
- `report balances [--outstanding]`
- `report aging [--as-of TIME]` — positive balances aged into current,
  1–30, 31–60, 61–90 and over-90-day buckets by rental due date.
- `report statement CUSTOMER_CODE [--from TIME] [--to TIME]` — chronological
  charges, settlements and deposit custody lines with a running balance.
- `report overdue [--as-of TIME]`
- `report history ASSET_CODE`
- `report asset-roi ASSET_CODE` — lifetime rental, late and damage revenue
  against maintenance cost and replacement value, with payback percent.
- `report depreciation ASSET_CODE --method straight_line|declining_balance
  --life-years N --salvage-percent N [--as-of TIME]` — monthly schedule.
- `report book-value ASSET_CODE --method straight_line|declining_balance
  --life-years N --salvage-percent N [--as-of TIME]`
- `report fleet-valuation --method straight_line|declining_balance
  --life-years N --salvage-percent N [--as-of TIME]`
- `report calendar ASSET_CODE --from TIME --to TIME` — merged busy blocks
  and free gaps.
- `report occupancy DEPOT_CODE --from TIME --to TIME` — per-day occupancy.
- `report fleet-calendar --from TIME --to TIME`
- `report tax --from TIME --to TIME --tax-percent N` — modelled tax
  summary with monthly breakdown.
- `report tax-rows --from TIME --to TIME --tax-percent N` — flat rows
  for CSV export.
- `report usage ASSET_CODE --from TIME --to TIME
  [--anomaly-threshold-hours N]` — meter hours, fuel and anomalies;
  exits 1 when anomalies are flagged.
- `report forecast [--as-of TIME] [--trailing-weeks N]
  [--horizon-weeks N] [--category CODE]` — demand forecast per
  category; exits 1 when any category faces shortage.
- `report capacity --limits-file FILE` — depot capacity by category,
  current and projected with live transfers; exits 1 when over.
- `report capacity-rows --limits-file FILE` — flat capacity rows.
- `report revenue-by-category --from TIME --to TIME`
- `report revenue-by-category-rows --from TIME --to TIME`
- `report churn [--at TIME] [--at-risk-days N] [--churned-days N]`
- `report churn-rows [--at TIME] [--at-risk-days N]
  [--churned-days N]`
- `report downtime --from TIME --to TIME [--asset CODE]
  [--depot CODE] [--category CODE]`
- `report downtime-rows --from TIME --to TIME [--asset CODE]
  [--depot CODE] [--category CODE]`
- `report elasticity [--at TIME] [--window-days N] [--asset CODE]
  [--category CODE] [--limit N]`
- `report elasticity-rows [--at TIME] [--window-days N]
  [--asset CODE] [--category CODE] [--limit N]`
- `report transfer-suggestions [--at TIME] [--within-days N]
  [--limits-file FILE]` — exits 1 when moves are suggested.
- `report transfer-suggestion-rows [--at TIME] [--within-days N]
  [--limits-file FILE]`
- `report cash-flow --from TIME --to TIME [--customer CODE]` —
  exits 1 when net cash is negative.
- `report cash-flow-rows --from TIME --to TIME [--customer CODE]`
- `report roi-ranking [--at TIME] [--depot CODE] [--category CODE]
  [--limit N]`
- `report roi-ranking-rows [--at TIME] [--depot CODE]
  [--category CODE] [--limit N]`
- `report seasonality --from TIME --to TIME [--category CODE]
  [--depot CODE]`
- `report seasonality-rows --from TIME --to TIME [--category CODE]
  [--depot CODE]`
- `report credit-score [--at TIME] [--payment-terms-days N]`
- `report credit-score-rows [--at TIME] [--payment-terms-days N]`
- `report maintenance-backlog [--at TIME] [--asset CODE]
  [--depot CODE] [--category CODE] [--kind KIND] [--limit N]`
- `report maintenance-backlog-rows [--at TIME] [--asset CODE]
  [--depot CODE] [--category CODE] [--kind KIND] [--limit N]`
- `report occupancy-forecast [--at TIME] [--horizon-weeks N]
  [--depot CODE] [--category CODE]`
- `report occupancy-forecast-rows [--at TIME] [--horizon-weeks N]
  [--depot CODE] [--category CODE]`
- `report customer-lifetime [--at TIME] [--customer CODE]
  [--limit N]`
- `report customer-lifetime-rows [--at TIME] [--customer CODE]
  [--limit N]`
- `report damage-analytics --from TIME --to TIME [--depot CODE]
  [--category CODE] [--limit N]`
- `report damage-analytics-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report late-returns --from TIME --to TIME [--customer CODE]
  [--depot CODE] [--category CODE] [--limit N]`
- `report late-return-rows --from TIME --to TIME [--customer CODE]
  [--depot CODE] [--category CODE] [--limit N]`
- `report depot-benchmark --from TIME --to TIME [--limit N]`
- `report depot-benchmark-rows --from TIME --to TIME [--limit N]`
- `report revenue-concentration --from TIME --to TIME [--limit N]`
- `report revenue-concentration-rows --from TIME --to TIME
  [--limit N]`
- `report asset-age-profile [--at TIME] [--depot CODE]
  [--category CODE] [--life-years N] [--limit N]`
- `report asset-age-profile-rows [--at TIME] [--depot CODE]
  [--category CODE] [--life-years N] [--limit N]`
- `report booking-cancellations --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE]`
- `report booking-cancellation-rows --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE]`
- `report kit-utilization --from TIME --to TIME [--kit CODE]
  [--limit N]`
- `report kit-utilization-rows --from TIME --to TIME [--kit CODE]
  [--limit N]`
- `report payment-behaviour --from TIME --to TIME [--customer CODE]
  [--limit N]`
- `report payment-behaviour-rows --from TIME --to TIME
  [--customer CODE] [--limit N]`
- `report customer-segments [--at TIME] [--limit N]`
- `report customer-segment-rows [--at TIME] [--limit N]`
- `report asset-health [--at TIME] [--window-days N]
  [--life-years N] [--depot CODE] [--category CODE] [--limit N]`
- `report asset-health-rows [--at TIME] [--window-days N]
  [--life-years N] [--depot CODE] [--category CODE] [--limit N]`
- `report demand-patterns --from TIME --to TIME [--category CODE]
  [--depot CODE]`
- `report demand-pattern-rows --from TIME --to TIME
  [--category CODE] [--depot CODE]`
- `report profit-waterfall --from TIME --to TIME`
- `report profit-waterfall-rows --from TIME --to TIME`
- `report service-compliance [--at TIME] [--grace-days N]
  [--depot CODE] [--category CODE] [--limit N]`
- `report service-compliance-rows [--at TIME] [--grace-days N]
  [--depot CODE] [--category CODE] [--limit N]`
- `report price-optimization [--at TIME] [--window-days N]
  [--elasticity-window-days N] [--max-change-percent N]
  [--depot CODE] [--category CODE] [--limit N]`
- `report price-optimization-rows [--at TIME] [--window-days N]
  [--elasticity-window-days N] [--max-change-percent N]
  [--depot CODE] [--category CODE] [--limit N]`
- `report customer-retention [--at TIME] [--limit N]`
- `report customer-retention-rows [--at TIME] [--limit N]`
- `report fleet-mix --from TIME --to TIME [--depot CODE]
  [--target-utilization-percent N] [--limit N]`
- `report fleet-mix-rows --from TIME --to TIME [--depot CODE]
  [--target-utilization-percent N] [--limit N]`
- `report working-capital [--at TIME] [--trailing-days N]
  [--months N] [--limit N]`
- `report working-capital-rows [--at TIME] [--trailing-days N]
  [--months N] [--limit N]`
- `report depot-efficiency --from TIME --to TIME [--limit N]`
- `report depot-efficiency-rows --from TIME --to TIME [--limit N]`
- `report rental-profitability --from TIME --to TIME
  [--life-years N] [--customer CODE] [--depot CODE]
  [--status STATUS] [--limit N]`
- `report rental-profitability-rows --from TIME --to TIME
  [--life-years N] [--customer CODE] [--depot CODE]
  [--status STATUS] [--limit N]`
- `report asset-turnover --from TIME --to TIME [--depot CODE]
  [--category CODE] [--limit N]`
- `report asset-turnover-rows --from TIME --to TIME [--depot CODE]
  [--category CODE] [--limit N]`
- `report customer-value-matrix [--at TIME] [--limit N]`
- `report customer-value-matrix-rows [--at TIME] [--limit N]`
- `report maintenance-roi --from TIME --to TIME [--depot CODE]
  [--category CODE] [--limit N]`
- `report maintenance-roi-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report booking-funnel --from TIME --to TIME [--customer CODE]
  [--depot CODE] [--category CODE] [--limit N]`
- `report booking-funnel-rows --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report capacity-planning [--at TIME] [--horizon-weeks N]
  [--depot CODE] [--category CODE] [--limit N]`
- `report capacity-planning-rows [--at TIME] [--horizon-weeks N]
  [--depot CODE] [--category CODE] [--limit N]`
- `report customer-acquisition [--at TIME] [--limit N]`
- `report customer-acquisition-rows [--at TIME] [--limit N]`
- `report asset-reliability --from TIME --to TIME [--depot CODE]
  [--category CODE] [--limit N]`
- `report asset-reliability-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report revenue-quality --from TIME --to TIME [--at TIME]
  [--customer CODE] [--limit N]`
- `report revenue-quality-rows --from TIME --to TIME [--at TIME]
  [--customer CODE] [--limit N]`
- `report depot-throughput --from TIME --to TIME [--depot CODE]
  [--limit N]`
- `report depot-throughput-rows --from TIME --to TIME
  [--depot CODE] [--limit N]`
- `report demand-forecast [--at TIME] [--history-days N]
  [--horizon-days N] [--alpha-percent N] [--beta-percent N]
  [--category CODE] [--depot CODE] [--limit N]`
- `report demand-forecast-rows [--at TIME] [--history-days N]
  [--horizon-days N] [--alpha-percent N] [--beta-percent N]
  [--category CODE] [--depot CODE] [--limit N]`
- `report customer-profitability-trend --from TIME --to TIME
  [--customer CODE] [--limit N]`
- `report customer-profitability-trend-rows --from TIME --to TIME
  [--customer CODE] [--limit N]`
- `report asset-utilization-gap --from TIME --to TIME
  [--target-utilization-percent N] [--depot CODE]
  [--category CODE] [--limit N]`
- `report asset-utilization-gap-rows --from TIME --to TIME
  [--target-utilization-percent N] [--depot CODE]
  [--category CODE] [--limit N]`
- `report cash-conversion --from TIME --to TIME [--limit N]`
- `report cash-conversion-rows --from TIME --to TIME [--limit N]`
- `report depot-load-balance --from TIME --to TIME
  [--category CODE] [--limit N]`
- `report depot-load-balance-rows --from TIME --to TIME
  [--category CODE] [--limit N]`
- `report seasonal-demand --from TIME --to TIME [--category CODE]
  [--depot CODE] [--limit N]`
- `report seasonal-demand-rows --from TIME --to TIME
  [--category CODE] [--depot CODE] [--limit N]`
- `report customer-churn-risk [--at TIME] [--window-days N]
  [--limit N]`
- `report customer-churn-risk-rows [--at TIME] [--window-days N]
  [--limit N]`
- `report asset-ageing [--at TIME] [--stale-days N] [--depot CODE]
  [--category CODE] [--limit N]`
- `report asset-ageing-rows [--at TIME] [--stale-days N]
  [--depot CODE] [--category CODE] [--limit N]`
- `report margin-analysis --from TIME --to TIME
  [--target-margin-percent N] [--limit N]` — enter your own target
  margin; Kitward supplies none, so without the flag the target
  fields read as not set.
- `report margin-analysis-rows --from TIME --to TIME
  [--target-margin-percent N] [--limit N]`
- `report price-realization --from TIME --to TIME [--customer CODE]
  [--depot CODE] [--category CODE] [--limit N]`
- `report price-realization-rows --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report customer-payment-risk [--at TIME] [--limit N]`
- `report customer-payment-risk-rows [--at TIME] [--limit N]`
- `report fleet-availability [--at TIME] [--depot CODE]
  [--category CODE] [--limit N]`
- `report fleet-availability-rows [--at TIME] [--depot CODE]
  [--category CODE] [--limit N]`
- `report cost-structure --from TIME --to TIME [--limit N]`
- `report cost-structure-rows --from TIME --to TIME [--limit N]`
- `report depot-growth --from TIME --to TIME [--limit N]`
- `report depot-growth-rows --from TIME --to TIME [--limit N]`
- `report revenue-forecast-accuracy [--at TIME] [--horizon-weeks N]
  [--limit N]`
- `report revenue-forecast-accuracy-rows [--at TIME]
  [--horizon-weeks N] [--limit N]`
- `report customer-concentration --from TIME --to TIME [--limit N]`
- `report customer-concentration-rows --from TIME --to TIME
  [--limit N]`
- `report maintenance-effectiveness --from TIME --to TIME
  [--repeat-window-days N] [--depot CODE] [--category CODE]
  [--limit N]`
- `report maintenance-effectiveness-rows --from TIME --to TIME
  [--repeat-window-days N] [--depot CODE] [--category CODE]
  [--limit N]`
- `report booking-quality --from TIME --to TIME [--customer CODE]
  [--depot CODE] [--category CODE] [--limit N]`
- `report booking-quality-rows --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report depot-inventory [--at TIME] [--depot CODE]
  [--category CODE] [--limit N]`
- `report depot-inventory-rows [--at TIME] [--depot CODE]
  [--category CODE] [--limit N]`
- `report discount-effectiveness --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report discount-effectiveness-rows --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report customer-service-quality --from TIME --to TIME [--limit N]`
- `report customer-service-quality-rows --from TIME --to TIME
  [--limit N]`
- `report fleet-renewal [--at TIME] [--life-years N]
  [--horizon-years N] [--depot CODE] [--category CODE] [--limit N]`
- `report fleet-renewal-rows [--at TIME] [--life-years N]
  [--horizon-years N] [--depot CODE] [--category CODE] [--limit N]`
- `report working-capital-trend [--at TIME] [--months N] [--limit N]`
- `report working-capital-trend-rows [--at TIME] [--months N]
  [--limit N]`
- `report depot-capacity-utilization --from TIME --to TIME
  --limits-file FILE [--depot CODE] [--category CODE] [--limit N]`
- `report depot-capacity-utilization-rows --from TIME --to TIME
  --limits-file FILE [--depot CODE] [--category CODE] [--limit N]`
- `report asset-profitability-trend --from TIME --to TIME [--limit N]`
- `report asset-profitability-trend-rows --from TIME --to TIME
  [--limit N]`
- `report customer-growth --from TIME --to TIME [--limit N]`
- `report customer-growth-rows --from TIME --to TIME [--limit N]`
- `report depot-profitability --from TIME --to TIME
  [--life-years N] [--limit N]`
- `report depot-profitability-rows --from TIME --to TIME
  [--life-years N] [--limit N]`
- `report kit-profitability --from TIME --to TIME [--life-years N]
  [--kit CODE] [--limit N]`
- `report kit-profitability-rows --from TIME --to TIME
  [--life-years N] [--kit CODE] [--limit N]`
- `report category-profitability --from TIME --to TIME
  [--life-years N] [--limit N]`
- `report category-profitability-rows --from TIME --to TIME
  [--life-years N] [--limit N]`
- `report revenue-growth --from TIME --to TIME [--limit N]`
- `report revenue-growth-rows --from TIME --to TIME [--limit N]`
- `report asset-lifecycle-cost [--at TIME] [--life-years N]
  [--depot CODE] [--category CODE] [--limit N]`
- `report asset-lifecycle-cost-rows [--at TIME] [--life-years N]
  [--depot CODE] [--category CODE] [--limit N]`
- `report customer-wallet [--at TIME] [--limit N]`
- `report customer-wallet-rows [--at TIME] [--limit N]`
- `report depot-staffing --from TIME --to TIME [--depot CODE]
  [--limit N]`
- `report depot-staffing-rows --from TIME --to TIME [--depot CODE]
  [--limit N]`
- `report maintenance-budget --budgets-file FILE --from TIME
  --to TIME [--at TIME] [--limit N]`
- `report maintenance-budget-rows --budgets-file FILE --from TIME
  --to TIME [--at TIME] [--limit N]`
- `report asset-utilization-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report asset-utilization-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report customer-lifetime-trend --from TIME --to TIME
  [--customer CODE] [--limit N]`
- `report customer-lifetime-trend-rows --from TIME --to TIME
  [--customer CODE] [--limit N]`
- `report depot-revenue-trend --from TIME --to TIME [--depot CODE]
  [--limit N]`
- `report depot-revenue-trend-rows --from TIME --to TIME
  [--depot CODE] [--limit N]`
- `report kit-utilization-trend [--at TIME] [--kit CODE] [--limit N]`
- `report kit-utilization-trend-rows [--at TIME] [--kit CODE]
  [--limit N]`
- `report category-demand-trend --from TIME --to TIME [--depot CODE]
  [--limit N]`
- `report category-demand-trend-rows --from TIME --to TIME
  [--depot CODE] [--limit N]`
- `report asset-revenue-trend --from TIME --to TIME [--depot CODE]
  [--category CODE] [--limit N]`
- `report asset-revenue-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report customer-revenue-trend --from TIME --to TIME
  [--customer CODE] [--limit N]`
- `report customer-revenue-trend-rows --from TIME --to TIME
  [--customer CODE] [--limit N]`
- `report depot-utilization-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report depot-utilization-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report kit-revenue-trend --from TIME --to TIME [--kit CODE]
  [--limit N]`
- `report kit-revenue-trend-rows --from TIME --to TIME [--kit CODE]
  [--limit N]`
- `report category-revenue-trend --from TIME --to TIME
  [--category CODE] [--limit N]`
- `report category-revenue-trend-rows --from TIME --to TIME
  [--category CODE] [--limit N]`
- `report asset-profit-trend --from TIME --to TIME
  [--life-years N] [--depot CODE] [--category CODE] [--limit N]`
- `report asset-profit-trend-rows --from TIME --to TIME
  [--life-years N] [--depot CODE] [--category CODE] [--limit N]`
- `report customer-profit-trend --from TIME --to TIME
  [--life-years N] [--customer CODE] [--limit N]`
- `report customer-profit-trend-rows --from TIME --to TIME
  [--life-years N] [--customer CODE] [--limit N]`
- `report depot-profit-trend --from TIME --to TIME [--depot CODE]
  [--limit N]`
- `report depot-profit-trend-rows --from TIME --to TIME
  [--depot CODE] [--limit N]`
- `report kit-profit-trend --from TIME --to TIME [--life-years N]
  [--kit CODE] [--limit N]`
- `report kit-profit-trend-rows --from TIME --to TIME
  [--life-years N] [--kit CODE] [--limit N]`
- `report category-profit-trend --from TIME --to TIME
  [--life-years N] [--category CODE] [--limit N]`
- `report category-profit-trend-rows --from TIME --to TIME
  [--life-years N] [--category CODE] [--limit N]`
- `report asset-demand-trend --from TIME --to TIME [--depot CODE]
  [--category CODE] [--limit N]`
- `report asset-demand-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report customer-demand-trend --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report customer-demand-trend-rows --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report depot-demand-trend --from TIME --to TIME
  [--category CODE] [--limit N]`
- `report depot-demand-trend-rows --from TIME --to TIME
  [--category CODE] [--limit N]`
- `report kit-demand-trend --from TIME --to TIME [--kit CODE]
  [--limit N]`
- `report kit-demand-trend-rows --from TIME --to TIME [--kit CODE]
  [--limit N]`
- `report category-utilization-trend --from TIME --to TIME
  [--category CODE] [--depot CODE] [--limit N]`
- `report category-utilization-trend-rows --from TIME --to TIME
  [--category CODE] [--depot CODE] [--limit N]`
- `report asset-booking-trend --from TIME --to TIME [--depot CODE]
  [--category CODE] [--limit N]`
- `report asset-booking-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report customer-booking-trend --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report customer-booking-trend-rows --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report depot-booking-trend --from TIME --to TIME
  [--category CODE] [--limit N]`
- `report depot-booking-trend-rows --from TIME --to TIME
  [--category CODE] [--limit N]`
- `report kit-booking-trend --from TIME --to TIME [--kit CODE]
  [--limit N]`
- `report kit-booking-trend-rows --from TIME --to TIME [--kit CODE]
  [--limit N]`
- `report category-booking-trend --from TIME --to TIME
  [--depot CODE] [--limit N]`
- `report category-booking-trend-rows --from TIME --to TIME
  [--depot CODE] [--limit N]`
- `report asset-cancellation-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report asset-cancellation-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report customer-cancellation-trend --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report customer-cancellation-trend-rows --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report depot-cancellation-trend --from TIME --to TIME
  [--category CODE] [--limit N]`
- `report depot-cancellation-trend-rows --from TIME --to TIME
  [--category CODE] [--limit N]`
- `report kit-cancellation-trend --from TIME --to TIME [--kit CODE]
  [--limit N]`
- `report kit-cancellation-trend-rows --from TIME --to TIME
  [--kit CODE] [--limit N]`
- `report category-cancellation-trend --from TIME --to TIME
  [--depot CODE] [--limit N]`
- `report category-cancellation-trend-rows --from TIME --to TIME
  [--depot CODE] [--limit N]`
- `report asset-late-trend --from TIME --to TIME [--depot CODE]
  [--category CODE] [--limit N]`
- `report asset-late-trend-rows --from TIME --to TIME [--depot CODE]
  [--category CODE] [--limit N]`
- `report customer-late-trend --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report customer-late-trend-rows --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report depot-late-trend --from TIME --to TIME
  [--category CODE] [--limit N]`
- `report depot-late-trend-rows --from TIME --to TIME
  [--category CODE] [--limit N]`
- `report kit-late-trend --from TIME --to TIME [--kit CODE]
  [--limit N]`
- `report kit-late-trend-rows --from TIME --to TIME [--kit CODE]
  [--limit N]`
- `report category-late-trend --from TIME --to TIME
  [--depot CODE] [--limit N]`
- `report category-late-trend-rows --from TIME --to TIME
  [--depot CODE] [--limit N]`
- `report asset-damage-trend --from TIME --to TIME [--depot CODE]
  [--category CODE] [--limit N]`
- `report asset-damage-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report customer-damage-trend --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report customer-damage-trend-rows --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report depot-damage-trend --from TIME --to TIME
  [--category CODE] [--limit N]`
- `report depot-damage-trend-rows --from TIME --to TIME
  [--category CODE] [--limit N]`
- `report kit-damage-trend --from TIME --to TIME [--kit CODE]
  [--limit N]`
- `report kit-damage-trend-rows --from TIME --to TIME [--kit CODE]
  [--limit N]`
- `report category-damage-trend --from TIME --to TIME
  [--depot CODE] [--limit N]`
- `report category-damage-trend-rows --from TIME --to TIME
  [--depot CODE] [--limit N]`
- `report asset-maintenance-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report asset-maintenance-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report depot-maintenance-trend --from TIME --to TIME
  [--category CODE] [--limit N]`
- `report depot-maintenance-trend-rows --from TIME --to TIME
  [--category CODE] [--limit N]`
- `report customer-maintenance-trend --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report customer-maintenance-trend-rows --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report kit-maintenance-trend --from TIME --to TIME [--kit CODE]
  [--limit N]`
- `report kit-maintenance-trend-rows --from TIME --to TIME
  [--kit CODE] [--limit N]`
- `report category-maintenance-trend --from TIME --to TIME
  [--depot CODE] [--limit N]`
- `report category-maintenance-trend-rows --from TIME --to TIME
  [--depot CODE] [--limit N]`
- `report asset-payment-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report asset-payment-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report customer-payment-trend --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report customer-payment-trend-rows --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report depot-payment-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report depot-payment-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report category-payment-trend --from TIME --to TIME
  [--category CODE] [--depot CODE] [--limit N]`
- `report category-payment-trend-rows --from TIME --to TIME
  [--category CODE] [--depot CODE] [--limit N]`
- `report kit-payment-trend --from TIME --to TIME [--kit CODE]
  [--limit N]`
- `report kit-payment-trend-rows --from TIME --to TIME [--kit CODE]
  [--limit N]`
- `report asset-charge-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report asset-charge-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report customer-charge-trend --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report customer-charge-trend-rows --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report kit-charge-trend --from TIME --to TIME
  [--kit CODE] [--limit N]`
- `report kit-charge-trend-rows --from TIME --to TIME
  [--kit CODE] [--limit N]`
- `report depot-charge-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report depot-charge-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report category-charge-trend --from TIME --to TIME
  [--category CODE] [--depot CODE] [--limit N]`
- `report category-charge-trend-rows --from TIME --to TIME
  [--category CODE] [--depot CODE] [--limit N]`
- `report depot-deposit-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report depot-deposit-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report customer-deposit-trend --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report customer-deposit-trend-rows --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report asset-deposit-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report asset-deposit-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report category-deposit-trend --from TIME --to TIME
  [--category CODE] [--depot CODE] [--limit N]`
- `report category-deposit-trend-rows --from TIME --to TIME
  [--category CODE] [--depot CODE] [--limit N]`
- `report customer-balance-trend --from TIME --to TIME
  [--customer CODE] [--limit N]`
- `report customer-balance-trend-rows --from TIME --to TIME
  [--customer CODE] [--limit N]`
- `report kit-deposit-trend --from TIME --to TIME
  [--kit CODE] [--limit N]`
- `report kit-deposit-trend-rows --from TIME --to TIME
  [--kit CODE] [--limit N]`
- `report asset-balance-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report asset-balance-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report depot-balance-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report depot-balance-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report kit-balance-trend --from TIME --to TIME
  [--kit CODE] [--limit N]`
- `report kit-balance-trend-rows --from TIME --to TIME
  [--kit CODE] [--limit N]`
- `report category-balance-trend --from TIME --to TIME
  [--category CODE] [--depot CODE] [--limit N]`
- `report category-balance-trend-rows --from TIME --to TIME
  [--category CODE] [--depot CODE] [--limit N]`
- `report asset-invoice-trend --from TIME --to TIME
  [--tax-percent N] [--depot CODE] [--category CODE] [--limit N]`
- `report asset-invoice-trend-rows --from TIME --to TIME
  [--tax-percent N] [--depot CODE] [--category CODE] [--limit N]`
- `report customer-invoice-trend --from TIME --to TIME
  [--tax-percent N] [--customer CODE] [--depot CODE]
  [--category CODE] [--limit N]`
- `report customer-invoice-trend-rows --from TIME --to TIME
  [--tax-percent N] [--customer CODE] [--depot CODE]
  [--category CODE] [--limit N]`
- `report category-invoice-trend --from TIME --to TIME
  [--tax-percent N] [--category CODE] [--depot CODE] [--limit N]`
- `report category-invoice-trend-rows --from TIME --to TIME
  [--tax-percent N] [--category CODE] [--depot CODE] [--limit N]`
- `report depot-invoice-trend --from TIME --to TIME
  [--tax-percent N] [--depot CODE] [--category CODE] [--limit N]`
- `report depot-invoice-trend-rows --from TIME --to TIME
  [--tax-percent N] [--depot CODE] [--category CODE] [--limit N]`
- `report kit-invoice-trend --from TIME --to TIME
  [--tax-percent N] [--kit CODE] [--limit N]`
- `report kit-invoice-trend-rows --from TIME --to TIME
  [--tax-percent N] [--kit CODE] [--limit N]`
- `report customer-tax-trend --from TIME --to TIME
  [--tax-percent N] [--customer CODE] [--depot CODE]
  [--category CODE] [--limit N]`
- `report customer-tax-trend-rows --from TIME --to TIME
  [--tax-percent N] [--customer CODE] [--depot CODE]
  [--category CODE] [--limit N]`
- `report asset-tax-trend --from TIME --to TIME
  [--tax-percent N] [--depot CODE] [--category CODE] [--limit N]`
- `report asset-tax-trend-rows --from TIME --to TIME
  [--tax-percent N] [--depot CODE] [--category CODE] [--limit N]`
- `report category-tax-trend --from TIME --to TIME
  [--tax-percent N] [--category CODE] [--depot CODE] [--limit N]`
- `report category-tax-trend-rows --from TIME --to TIME
  [--tax-percent N] [--category CODE] [--depot CODE] [--limit N]`
- `report depot-tax-trend --from TIME --to TIME
  [--tax-percent N] [--depot CODE] [--category CODE] [--limit N]`
- `report depot-tax-trend-rows --from TIME --to TIME
  [--tax-percent N] [--depot CODE] [--category CODE] [--limit N]`
- `report kit-tax-trend --from TIME --to TIME
  [--tax-percent N] [--kit CODE] [--limit N]`
- `report kit-tax-trend-rows --from TIME --to TIME
  [--tax-percent N] [--kit CODE] [--limit N]`
- `report customer-discount-trend --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report customer-discount-trend-rows --from TIME --to TIME
  [--customer CODE] [--depot CODE] [--category CODE] [--limit N]`
- `report depot-discount-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report depot-discount-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report asset-discount-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report asset-discount-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report category-discount-trend --from TIME --to TIME
  [--category CODE] [--depot CODE] [--limit N]`
- `report category-discount-trend-rows --from TIME --to TIME
  [--category CODE] [--depot CODE] [--limit N]`
- `report kit-discount-trend --from TIME --to TIME
  [--kit CODE] [--limit N]`
- `report kit-discount-trend-rows --from TIME --to TIME
  [--kit CODE] [--limit N]`
- `report asset-warranty-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report asset-warranty-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report depot-warranty-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report depot-warranty-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report kit-warranty-trend --from TIME --to TIME
  [--kit CODE] [--limit N]`
- `report kit-warranty-trend-rows --from TIME --to TIME
  [--kit CODE] [--limit N]`
- `report category-warranty-trend --from TIME --to TIME
  [--category CODE] [--depot CODE] [--limit N]`
- `report category-warranty-trend-rows --from TIME --to TIME
  [--category CODE] [--depot CODE] [--limit N]`
- `report asset-insurance-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report asset-insurance-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report depot-insurance-trend --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report depot-insurance-trend-rows --from TIME --to TIME
  [--depot CODE] [--category CODE] [--limit N]`
- `report kit-insurance-trend --from TIME --to TIME
  [--kit CODE] [--limit N]`
- `report kit-insurance-trend-rows --from TIME --to TIME
  [--kit CODE] [--limit N]`
- `report booking-lead-time --from TIME --to TIME [--customer CODE]
  [--limit N]`
- `report booking-lead-time-rows --from TIME --to TIME
  [--customer CODE] [--limit N]`
- `report operator-activity [--from TIME] [--to TIME] [--actor NAME]
  [--action ACTION] [--entity ENTITY]`
- `report operator-activity-rows [--from TIME] [--to TIME]
  [--actor NAME] [--action ACTION] [--entity ENTITY]`
- `report condition [--at TIME] [--window-days N] [--compare-days N]
  [--deterioration-threshold N]` — exits 1 when assets deteriorate.
- `report condition-rows [--at TIME] [--window-days N]
  [--compare-days N] [--deterioration-threshold N]`
- `report deterioration [--at TIME] [--window-days N]
  [--compare-days N] [--deterioration-threshold N]`
- `report deposit-aging [--at TIME] [--customer CODE]` — exits 1
  while refunds are awaiting.
- `report deposit-aging-rows [--at TIME] [--customer CODE]`
- `report unrefunded-deposits [--at TIME] [--min-days N]
  [--customer CODE]` — exits 1 when any are listed.
- `report customer-profitability --from TIME --to TIME
  [--customer CODE] [--limit N]`
- `report customer-profitability-rows --from TIME --to TIME
  [--customer CODE] [--limit N]`
- `report utilization-trend [--at TIME] [--weeks N] [--category CODE]
  [--idle-threshold-percent N]`
- `report utilization-trend-rows [--at TIME] [--weeks N]
  [--category CODE] [--idle-threshold-percent N]`
- `report replacement [--at TIME] [--life-years N] [--min-score N]` —
  exits 1 when candidates exist.
- `report replacement-rows [--at TIME] [--life-years N]
  [--min-score N]`
- `report depot-scorecard --from TIME --to TIME`
- `report depot-scorecard-rows --from TIME --to TIME`
- `report maintenance-forecast [--at TIME] [--within-days N]
  [--trend-window-days N] [--asset CODE]` — exits 1 when work is due.
- `report maintenance-forecast-rows [--at TIME] [--within-days N]
  [--trend-window-days N] [--asset CODE]`
- `report revenue-forecast [--at TIME] [--horizon-weeks N]
  [--history-weeks N]`
- `report revenue-forecast-rows [--at TIME] [--horizon-weeks N]
  [--history-weeks N]`
- `report transfers [--from TIME --to TIME] [--at TIME]
  [--from-depot CODE] [--to-depot CODE]` — exits 1 on overdue moves.
- `report transfer-pairs [--from TIME --to TIME] [--at TIME]
  [--from-depot CODE] [--to-depot CODE]`
- `report maintenance-costs --from TIME --to TIME [--asset CODE]
  [--category CODE] [--repeat-window-days N]` — exits 1 on repeat
  failures.
- `report maintenance-cost-rows --from TIME --to TIME [--asset CODE]
  [--category CODE] [--repeat-window-days N]`
- `report budget --year YYYY --month M --budgets-file FILE` — depot
  spend against budget; exits 1 when over.
- `report budget-rows --year YYYY --month M --budgets-file FILE`
- `report valuation-history --method straight_line|declining_balance
  --life-years N --salvage-percent N --from TIME --to TIME
  --step-days N` — fleet book value over time.
- `report disposals [--from TIME] [--to TIME]` — completed disposals
  with proceeds, book value and gain/loss.

## Operators

- `operator create --code CODE --name "..." [--role admin|operator|viewer]`
- `operator list [--include-inactive]`, `operator show CODE`,
  `operator deactivate CODE` — with `KITWARD_REQUIRE_OPERATOR=1`, the
  `--actor` must be a registered active operator; viewers are read-only
  and operator administration is admin-only.

## Payment plans

- `payment-plan create --customer CODE --instalments N --first-due TIME
  [--interval-days N] [--note "..."]` — schedule for the current balance;
  keep the returned schedule.
- `payment-plan pay --customer CODE --amount MONEY [--method "..."]`
- `payment-plan status --customer CODE --schedule FILE [--as-of TIME]` —
  exits 1 when in arrears.

## Stocktake, discount codes and meters

- `stocktake show DEPOT_CODE [ASSET_CODE ...]` — compare seen assets
  with the depot register; exits 1 on discrepancies.
- `stocktake record DEPOT_CODE [ASSET_CODE ...]` — same, recorded in
  the audit trail.
- `stocktake fleet --file counts.json` — JSON mapping of depot code to
  seen asset codes; exits 1 unless clean and complete.
- `turnaround list [--depot CODE] [--timezone IANA]` — equipment back
  from rental but not yet cleaned/inspected, oldest first; queued time
  is also shown in the named timezone. Queued assets cannot be
  confirmed into a booking or checked out.
- `turnaround queue ASSET_CODE [--at TIME] [--note "..."]` — put an
  available asset into turnaround by hand.
- `turnaround ready ASSET_CODE [--at TIME] [--note "..."]` — mark a
  queued asset ready for rent again; recorded in the audit trail.
- `discount-code validate --codes-file FILE` — validate a JSON code
  registry.
- `discount-code preview CODE --codes-file FILE --quoted MONEY
  [--at TIME]` — price a code without recording use.
- `discount-code apply CODE --customer CODE --codes-file FILE
  --quoted MONEY [--at TIME]` — record one use.
- `discount-code usage [--code CODE] [--customer CODE] [--limit N]`
- `meter record --asset CODE --hours N [--at TIME]
  [--fuel-millilitres N] [--source manual|return|service|fuel|other]
  [--note "..."]` — append a meter reading.
- `meter list [--asset CODE] [--from TIME] [--to TIME] [--limit N]`
- `retention report --cutoff TIME` — archive candidates by category.
- `retention purge-notifications --before TIME` — delete notifications
  created and read before the cutoff (at least 30 days old).
- `rate-card validate --card-file FILE` — validate a JSON rate card.
- `rate-card preview --customer CODE --assets CODE... --from TIME
  --to TIME --card-file FILE` — card pricing versus standard.

## Asset disposal

- `disposal propose ASSET_CODE --reason "..." --expected-proceeds MONEY
  [--method straight_line|declining_balance] [--life-years N]
  [--salvage-percent N] [--at TIME]` — retired/lost assets only.
- `disposal approve ASSET_CODE [--at TIME]` — approver differs from
  proposer.
- `disposal reject ASSET_CODE [--reason "..."] [--at TIME]`
- `disposal sell ASSET_CODE --proceeds MONEY [--buyer "..."] [--at TIME]`
- `disposal write-off ASSET_CODE [--at TIME]`
- `disposal status ASSET_CODE`

## Insurance

- `insurance record ASSET_CODE --insurer "..." --policy-number "..."
  --premium MONEY --from TIME --to TIME --excess MONEY` — overlapping
  policies for one asset are refused.
- `insurance list [--asset CODE] [--as-of TIME]`
- `insurance expiring [--as-of TIME] --within-days N` — exits 1 when
  any policy expires within the horizon.
- `insurance coverage ASSET_CODE [--at TIME]` — exits 1 when uncovered.

## Handover and documents

- `handover show [--at TIME]` — shift snapshot; exits 1 when rentals
  or deliveries are overdue.
- `handover record [--at TIME] [--note "..."]` — record the snapshot
  in the audit trail.
- `document register ASSET_CODE --kind KIND --title "..."
  --reference REF [--expires-at TIME]`
- `document list [ASSET_CODE] [--kind KIND] [--current-only]`
- `document expiring [--within-days N]` — exits 1 when any current
  document is already expired.
- `document missing --requirements-file FILE` — JSON mapping of
  category code to required kinds; exits 1 on gaps.

## Customer groups

- `customer-group assign CUSTOMER_CODE GROUP_CODE`
- `customer-group remove CUSTOMER_CODE`
- `customer-group show CUSTOMER_CODE`, `customer-group list`
- `customer-group members GROUP_CODE`
- `customer-group balances GROUP_CODE`
- `customer-group exposure GROUP_CODE [--group-limit MONEY]` — exits 1
  when over the group limit or any member is over their own limit.

## Warranty claims

- `warranty-claim open ASSET_CODE --description "..." --claimed MONEY
  [--at TIME]` — requires a current unexpired warranty document.
- `warranty-claim list [--asset CODE] [--status open|approved|rejected]`
- `warranty-claim resolve ID (--approved MONEY | --rejected)
  [--note "..."] [--at TIME]`
- `warranty-claim summary [--asset CODE]` — exits 1 while claims are
  open.

## Seasonal pricing

- `seasonal validate --calendar-file FILE`
- `seasonal preview CUSTOMER_CODE ASSET_CODE... --from TIME --to TIME
  --calendar-file FILE`
- `seasonal on YYYY-MM-DD --calendar-file FILE` — exits 1 when no
  season covers the date.

## Credit control

- `credit-control report [--at TIME] [--threshold-days N]` — exits 1
  when holds are recommended.
- `credit-control apply-holds [--at TIME] [--threshold-days N]`

## Fuel, surveys and depot hours

- `fuel purchase ASSET_CODE --millilitres N --cost MONEY [--at TIME]
  [--supplier "..."] [--note "..."]`
- `fuel purchases --from TIME --to TIME [--asset CODE]`
- `fuel report --from TIME --to TIME [--asset CODE]
  [--max-ml-per-hour N]` — exits 1 on anomalies.
- `survey record RENTAL_ID --score N [--comment "..."] [--at TIME]`
- `survey list [--customer CODE] [--max-score N]`
- `survey summary [--from TIME] [--to TIME]`
- `survey followups [--threshold N]` — exits 1 when any are waiting.
- `depot-hours validate --hours-file FILE`
- `depot-hours check DEPOT_CODE [--at TIME] --hours-file FILE` —
  exits 1 when closed.
- `depot-hours next DEPOT_CODE [--at TIME] --hours-file FILE`
- `depot-hours day DEPOT_CODE YYYY-MM-DD --hours-file FILE`
- `depot-hours status [--at TIME] --hours-file FILE`
- `depot-hours delivery-warnings YYYY-MM-DD [--depot CODE]
  [--closing-lead-minutes N] --hours-file FILE` — exits 1 on warnings.

## Quote follow-up

- `quote-followup record CUSTOMER_CODE ASSET_CODE... --from TIME
  --to TIME --total MONEY [--sent-at TIME] [--validity-hours N]
  [--note "..."]` — `--validity-hours` is the period your shop stated
  when sending; omitted, validity reads as not set.
- `quote-followup list [--customer CODE]
  [--status open|converted|lost|expired]`
- `quote-followup due [--customer CODE] [--due-after-hours N]` —
  exits 1 when quotes are due a chase.
- `quote-followup lost ID --reason "..."`
- `quote-followup summary [--customer CODE]`

## Condition photos

- `photo register ASSET_CODE --kind checkout|return|inspection
  --reference REF [--rental ID] [--at TIME] [--note "..."]`
- `photo list [ASSET_CODE] [--kind KIND] [--rental ID]`
- `photo missing [--rental ID]` — exits 1 when pairs are incomplete.

## Loyalty tiers

- `customer-tier validate --tiers-file FILE`
- `customer-tier report --tiers-file FILE [--at TIME]
  [--upgrade-threshold-percent N]`
- `customer-tier rows --tiers-file FILE [--at TIME]
  [--upgrade-threshold-percent N]`
- `customer-tier show CUSTOMER_CODE --tiers-file FILE [--at TIME]`

## Insurance claims

- `insurance-claim file ASSET_CODE --description "..." --claimed MONEY
  --incident-at TIME [--filed-at TIME] [--reference REF]`
- `insurance-claim list [--asset CODE] [--status open|settled|rejected]`
- `insurance-claim settle ID (--approved MONEY | --rejected)
  [--note "..."] [--at TIME]`
- `insurance-claim summary [--asset CODE]` — exits 1 while claims are
  open.

## Payment reminders

- `payment-reminder schedule [--at TIME] [--repeat-days N]` — exits 1
  when reminders are due.
- `payment-reminder record CUSTOMER_CODE [--at TIME]
  [--channel email|phone|letter|sms|in_person] [--note "..."]
  [--repeat-days N]`
- `payment-reminder list [--customer CODE] [--level N]`
- `payment-reminder summary [--from TIME] [--to TIME]`

## Contract rates

- `contract-rate record CUSTOMER_CODE CATEGORY_CODE --from TIME
  --to TIME (--percent N | --daily-rate MONEY) [--reference REF]
  [--note "..."]`
- `contract-rate list [--customer CODE] [--category CODE] [--at TIME]`
- `contract-rate expiring [--within-days N] [--at TIME]` — exits 1
  when contracts are unrenewed.
- `contract-rate preview CUSTOMER_CODE ASSET_CODE... --from TIME
  --to TIME`

## Data movement

- `export TABLE [--format csv|json] [--out FILE]` — tables: depots,
  customers, categories, assets, kits, reservations, rentals, charges,
  payments, maintenance_orders, inspections, transfers, audit_log,
  waitlist_entries, notifications.
- `import TABLE FILE [--format csv|json] [--dry-run]` — depots, customers,
  categories and assets only. Good rows commit; bad rows are reported by
  spreadsheet row number (the header is row 1) with an error code and
  the command exits 1. `--dry-run` checks the file and writes nothing.
- `backup DESTINATION [--overwrite]` — verified, owner-only copy.
- `restore SOURCE DESTINATION [--overwrite]` — validates before writing.
- `audit list [--entity NAME] [--id N] [--limit N]`

## Counter registers

- `accessory define` — define keys/accessories for an asset or category.
- `accessory issue` / `accessory return` — mark an accessory issued or
  returned against a rental.
- `accessory status` — checklist for a rental; `accessory list` — the
  register; `accessory settle` — settle a missing accessory.
- `cash-drawer reconcile` — count the drawer against the day's recorded
  cash movements.
- `lost-property record` / `lost-property list` / `lost-property show` —
  record and inspect found property.
- `lost-property return` — return it to its owner;
  `lost-property dispose` — dispose after the hold period with a named
  approval.
- `rental scan CODE` — what this machine is and what is booked next.
- `rental scan-checkout CODE [--pickup NAME]` / `rental scan-return CODE` —
  check out or return by barcode; `--pickup` names the authorized pickup
  person collecting, as on `rental checkout`.
- `rental return-partial ID --asset CODE` — return some lines of a
  rental; `rental partial-returns ID` — list them.
- `consumable add` / `consumable list` / `consumable show` /
  `consumable restock` — consumables register and stock.
- `consumable sell` — sell a consumable for cash or on account;
  `consumable sales` — list sales.
- `cross-hire create` / `cross-hire list` / `cross-hire show` — hire from
  another supplier against a reservation.
- `cross-hire receive` / `cross-hire return` / `cross-hire cancel` — its
  lifecycle.
- `deposit-plan create` / `deposit-plan pay` / `deposit-plan show` —
  deposit instalment plan for a reservation. `deposit-plan settle` —
  hand back on-account money after cancellation, capped at what was paid.
- `rental fuel-out ID` / `rental fuel-in ID` — fuel level leaving and
  returning; `rental fuel-waive ID` — waive the charge with a reason;
  `rental fuel-list ID` — the records.
- `spare-part add` / `spare-part list` / `spare-part restock` — spare
  parts register; `spare-part issue` — issue to a maintenance order;
  `spare-part issues` — list issues.
- `customer pickup-add CODE` / `customer pickup-list CODE` /
  `customer pickup-remove CODE` / `customer pickup-check CODE` —
  authorized pickup register and gate check.
