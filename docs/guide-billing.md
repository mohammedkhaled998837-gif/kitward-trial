# How billing works

Kitward's billing is built from three ideas that never mix: **charges** are
what a customer owes, **payments** are how charges get settled, and
**deposits** are the customer's money held in custody. Every amount is
stored as integer cents and typed as a plain decimal (`25`, `25.5`,
`25.50`); fractional cents are refused. This guide explains each rule and
then runs one rental through all of them with exact numbers.

## The daily rate and billable days

Each asset has a daily rate. A reservation quotes whole days for its
window, with a two-hour grace on the last day:

| Window length | Billable days |
| --- | --- |
| 2 hours | 1 |
| 24 hours | 1 |
| 26 hours | 1 |
| 26 hours and 1 second | 2 |
| 48 hours | 2 |
| 50 hours | 2 |
| 50 hours and 1 second | 3 |

The quoted rental amount is `days × (sum of the daily rates of every asset
on the reservation)`. A kit or a multi-asset reservation is simply the sum
of its lines; there is no kit discount built in, so price the assets
accordingly if you want one.

Rates and deposits are **snapshotted onto the reservation lines when the
draft is created**. Changing an asset's rate afterwards never rewrites a
quote you have already given. The quote becomes a charge — kind `rental`,
note "quoted rental" — at checkout, not at booking: a confirmed reservation
that is cancelled or expires never charges the customer anything.

### Pricing rules: weekend uplift and discounts

A single quote can opt in to adjustments with flags on
`reservation quote` and `reservation create`. They are per quote, never
stored pricing policy, and they never touch the deposit:

- `--weekend-uplift-percent N` (0–200) adds N% of the summed daily rates
  for each billable day that **starts** on the weekend days your shop
  names, in your shop's timezone: pass `--weekend-days fri,sat` with
  `--weekend-timezone Africa/Cairo` (your own days and IANA timezone).
  Kitward does not assume Saturday and Sunday, and does not judge the
  weekend in UTC unless your shop is on UTC. Limitation: with no
  weekend named, uplift still prices Saturday and Sunday in UTC and
  the quote says so in `weekend_definition`; shops whose weekend or
  timezone differs will price the wrong days until they name theirs.
  A hire starting Friday 09:00 for 26 hours bills one day starting
  Friday, so it earns no uplift even though it runs into Saturday; one
  second past the grace bills a second day starting Saturday, and that
  day is uplifted where Saturday is a named weekend day.
- `--long-rental-threshold-days N` together with
  `--long-rental-discount-percent N` (0–90) takes the discount off the
  subtotal, uplift included, when the hire bills at least the threshold
  number of days. The two flags must be given together.
- `--customer-discount-percent N` (0–90) then comes off what remains, so
  the discounts stack sequentially rather than adding up: 10% then 10%
  leaves 81% of the subtotal, not 80%.

Each step rounds half away from zero to whole cents, and the quote
reports the breakdown — base, weekend uplift, discount, rental total —
so the customer can see exactly how the number was reached. The ruled
total is what the draft stores and what checkout charges; the lines
still snapshot the plain daily rates, which is what late days bill at.

### Seasonal pricing

Peak-season pricing lives in a caller-held calendar file, like discount
codes: nothing is stored, so keep the file that priced a quote if you
need to explain it later.

```json
{"seasons": [{"name": "peak", "starts_on": "2026-07-01",
              "ends_on": "2026-08-01", "percent": 25}]}
```

```sh
kitward --db kitward.db seasonal validate --calendar-file seasons.json
kitward --db kitward.db seasonal on 2026-07-15 --calendar-file seasons.json
kitward --db kitward.db seasonal preview CUST-1 GEN-1 \
    --from 2026-06-29T09:00:00Z --to 2026-07-03T09:00:00Z \
    --calendar-file seasons.json
```

Each season is a half-open UTC date range with a whole-number percent
from −90 to 200, never zero; overlapping seasons are refused, because a
date carrying two percents would make price depend on list order. Each
billable day is judged by the UTC date its 24-hour block starts on, the
same convention as the weekend uplift, and rounding is per asset per
day. A generator at 100.00 a day hired 29 June to 3 July bills two
standard days and two peak days: 200.00 + 250.00 = **450.00** against a
400.00 standard total, with the 500.00 deposit untouched. Preview is
read-only and blocked customers are priced and flagged, not refused.
Folding the seasonal total into a booking is your step — a plain
reservation quotes standard rates — which is exactly what the quote
log below makes visible.

### Sending quotes and following them up

A quote you actually sent can be logged, chased, and matched against
the booking that followed:

```sh
kitward --db kitward.db --actor sam quote-followup record CUST-1 GEN-1 \
    --from 2026-06-29T09:00:00Z --to 2026-07-03T09:00:00Z \
    --total 450.00 --sent-at 2026-06-20T09:00:00Z
kitward --db kitward.db quote-followup due --due-after-hours 24
kitward --db kitward.db --actor sam quote-followup lost 2 \
    --reason "went with a competitor"
kitward --db kitward.db quote-followup summary --customer CUST-1
```

The sent total is your figure, recorded as given. A quote is valid
for the period your shop states when sending it; enter that period
with `--validity-hours` on `quote-followup record`. Kitward supplies
no standard validity: recorded without a period, `valid_until` reads
as not set and the quote expires only when its window starts. Conversion is derived, never declared: same customer,
identical window, exactly the quoted assets, and a confirmed
reservation (confirmed-then-cancelled still counts; a draft does not).
One booking converts at most one quote, earliest sent first. The
summary reports quoted, booked and the signed difference — the
seasonal quote above converting into a standard-rate booking shows
booked 400.00 against sent 450.00, a −50.00 difference — plus the
conversion rate over every readable quote sent. `due` lists open
quotes worth chasing, most urgent first, and exits 1 while any are
waiting; `lost` is terminal, and an expired quote may still be closed
out as lost. Only recorded quotes are known, and kits are named by
their member asset codes.

## Deposits: quoted, held, refunded

Each asset also has a deposit amount. The reservation's quoted deposit is
the plain sum of its lines' deposits, independent of hire length: two days
does not mean two deposits.

At checkout you record what you actually took with `--deposit-held`. It may
be the full quoted deposit, part of it, or nothing — Kitward records the
fact, it does not force your counter policy. The deposit held:

- is **not** a payment and does not reduce the customer's balance;
- is **not** revenue and never appears in the revenue report;
- does offset the credit-limit check at checkout (below), because that
  cash is already in your hand;
- comes back only through `rental refund-deposit`, only after the rental
  is returned, and never more in total than was held. Partial refunds are
  allowed, so you can hand back most of it while a damage claim is priced.

If you keep part of a deposit against money owed, that is two movements:
record the kept part as a payment (it settles charges), then refund the
rest. The worked example does exactly this. Do not use a general refund to
hand a deposit back — `rental pay --kind refund` is for returning money
that settled charges, and Kitward refuses to let it masquerade as a deposit
refund. A deposit refund is recorded as a refund payment, but it is
custody money going back to its owner, not a settlement movement: it is
excluded from `payments_cents` and from the balance formula below, exactly
like the deposit held was. Handing a deposit back therefore never changes
what the customer owes. The worked example shows the exact effect on the
statement numbers.

## Late returns

The due instant is the reservation's end. Returning within two hours after
it costs nothing extra. Past the grace, each started day bills one day at
the sum of the reservation lines' daily rates — the same price the customer
already saw per booked day, with no multiplier:

- due 09:00, returned 11:00 the same day: within grace, no late charge.
- due 09:00, returned 11:00:01: one late day.
- due Monday 09:00, returned Tuesday 10:00: one late day (25 hours late,
  minus the two-hour grace, is 23 hours — one started day).
- due Monday 09:00, returned Tuesday 12:00: two late days (27 hours late,
  minus grace, is 25 hours — a second day has started).

The late charge is added automatically by `rental return`, which reports
`late_days` and every charge it added.

## Extending a rental

A customer who needs the equipment longer can extend before the due
instant instead of drifting into late days:

```sh
kitward --db kitward.db rental extend-quote 7 --to 2026-01-10T09:00:00Z
kitward --db kitward.db rental extend 7 --to 2026-01-10T09:00:00Z
```

Extra days are cumulative: billable days from the reservation start to
the new due instant, minus billable days to the current due instant, at
the snapshotted line rates with the same two-hour grace. Extending a
whole-day booking by up to two hours is free, and chaining free
extensions cannot spend the grace twice. The extension is refused when
the added window clashes with a confirmed booking, maintenance, a
transfer, or another rental still out with the asset; the quote command
prices it anyway and exits 1 when blocked, so you can show the customer
the price and the problem. A successful extension moves both the
rental's due instant and the reservation's end, so availability checks
see the longer hold, and posts the extra days as a `rental` charge.

## Discount codes

Discount codes are defined by you in a JSON registry file and applied
against a quoted total:

```json
{"SAVE10": {"percent": 10, "min_spend_cents": 5000, "max_uses": 100},
 "FLAT25": {"fixed_cents": 2500, "expires_at": "2026-12-31T00:00:00Z"}}
```

```sh
kitward --db kitward.db discount-code validate --codes-file codes.json
kitward --db kitward.db discount-code preview SAVE10 \
    --codes-file codes.json --quoted 120.00
kitward --db kitward.db --actor sam discount-code apply SAVE10 \
    --customer CUST-1 --codes-file codes.json --quoted 120.00
kitward --db kitward.db discount-code usage --code SAVE10
```

Each code is either a percent (1–90, rounded half away from zero) or a
fixed amount (never more than the quote, so totals never go below
zero), with an optional minimum spend, validity window and global use
cap. Preview prices without recording anything; apply records one use
against the customer and enforces the cap. Definitions live in your
file, not the database: editing one changes terms going forward, past
uses keep the amounts actually given, and reusing a code's text for a
new campaign inherits its old uses — use fresh text per campaign.
Applying a code does not itself change a reservation; fold the
discounted total into the booking you create, and apply at commitment
time, because a use is spent even if the booking never happens.

## Damage, cleaning and other charges

`rental return --damage 15.00 --cleaning 5.00` adds charges of those kinds
at return; zero amounts add nothing. Charges can also be added at any time
with `rental charge`, for example delivery agreed after checkout or damage
found on the bench the next day:

```sh
kitward --db kitward.db --actor sam rental charge 7 \
    --kind delivery --amount 20.00 --note "Delivered to site cabin"
kitward --db kitward.db --actor sam rental charge 7 \
    --kind other --amount -10.00 --note "Goodwill: late delivery by us"
```

Kinds are `rental`, `late`, `damage`, `cleaning`, `delivery` and `other`.
A negative amount is an explicit adjustment — the way to correct or waive
part of a charge while leaving the original charge visible on the
statement. A zero charge is refused. Charges are never edited or deleted;
the statement shows the whole story.

## Credit limits

A customer's credit limit is checked once, at checkout, and only when it is
positive; a limit of 0 means no limit is enforced. The check is:

```text
current balance + this reservation's quoted amount − deposit held now
    must not exceed the credit limit
```

So a customer who already owes 400.00, is checking out a 150.00 hire and
hands over a 100.00 deposit projects to 450.00 and passes a 500.00 limit;
without the deposit they would project to 550.00 and checkout would be
refused with a `credit_limit` error, leaving the reservation confirmed so
you can take a payment or a larger deposit and try again. The limit does
not block creating or confirming reservations, and it is not re-checked
when late or damage charges land at return — it is a gate on handing over
equipment, not a cap on what a rental can eventually cost. Blocked
customers are a separate, harder gate: they cannot confirm bookings or
check out at all.

That gate can be passed honestly and still leave the customer over the
limit afterwards: the deposit in hand offsets the projection, but the
balance itself is the full quoted amount, and late or damage charges
land later unchecked. **Credit control** is the sweep that catches it:

```sh
kitward --db kitward.db credit-control report \
    --at 2026-04-04T09:00:00Z --threshold-days 30
kitward --db kitward.db --actor sam credit-control apply-holds \
    --at 2026-04-04T09:00:00Z --threshold-days 30
```

The report joins the balances, aging buckets and register limits
without recomputing any of them differently — deposit custody is shown
separately and never netted — and recommends a hold when a positive
limit is exceeded (`over_credit_limit`) or the oldest allocated debt
is strictly more than the threshold days past due
(`overdue_beyond_threshold`; exactly at the threshold does not
trigger). It exits 1 while holds are recommended. A 400.00 balance
against a 300.00 limit, 31 days past due, reports over by 100.00 with
both reasons. `apply-holds` recomputes inside one transaction, blocks
every recommended customer and audits each hold with its reasons and
figures; already-blocked qualifiers are reported and untouched, and a
second run holds nobody new. Paying down does **not** lift a hold —
unblocking stays a deliberate `customer unblock` once you are
satisfied, so a part-payment cannot quietly reopen the gate.

## Payments, refunds and writeoffs

Money movements against charges are recorded per customer, optionally tied
to one rental:

```sh
kitward --db kitward.db --actor sam rental pay --customer CUST-1 \
    --amount 60.00 --rental 7 --method card
kitward --db kitward.db --actor sam rental pay --customer CUST-1 \
    --amount 20.00 --kind refund --rental 7 --method card \
    --note "Charged twice at the counter"
kitward --db kitward.db --actor sam rental pay --customer CUST-1 \
    --amount 15.00 --kind writeoff --rental 7 \
    --note "Uncollectable, agreed by manager"
```

- `payment` (the default kind) settles charges and reduces the balance.
- `refund` returns money that settled charges — an overpayment, a double
  charge — and increases the balance again. It is not the deposit refund
  path.
- `writeoff` settles charges without money changing hands, for debt you
  have decided not to pursue. It reduces the balance exactly like a
  payment, but stays visibly a writeoff on the statement and in exports.

Amounts must be positive; the kind carries the direction. A payment naming
a rental that belongs to a different customer is refused. Kitward records
only kind, amount, a free-text method label and a note — never card numbers
or other payment credentials.

Two caps keep the ledger honest. A **writeoff** cannot exceed what the
customer currently owes — writing off more would manufacture credit out
of nothing, so it is refused with `writeoff_exceeds_balance`. An ordinary
**refund** cannot exceed the net cash actually received from the customer
(payments minus earlier refunds, deposits excluded), so a refund can
never hand out money that was never taken; that refusal is
`refund_exceeds_payments`. Single amounts are also capped at a storage
bound far above any real rental, so a mistyped extra run of zeros is a
typed refusal rather than a corrupt figure.

A customer's balance is always:

```text
all charges − payments − writeoffs + refunds
```

where refunds means ordinary refunds only: deposits held and deposit
refunds are both excluded, because custody money neither settles charges
when taken nor un-settles them when handed back. Pay the charges in full
and refund the deposit in full, and the balance is exactly 0.00.
`report balances` still shows the deposit held alongside the balance, so
you can see both the money owed and the money in the drawer at once.

A negative balance is credit in the customer's favour, for example after
paying for a hire that was then adjusted down.

## Payment plans

A customer who cannot settle at once can agree an instalment plan over
their current balance:

```sh
kitward --db kitward.db --actor sam payment-plan create \
    --customer CUST-1 --instalments 4 --first-due 2026-02-01T09:00:00Z \
    --interval-days 30
kitward --db kitward.db --actor sam payment-plan pay \
    --customer CUST-1 --amount 50.00 --method card
kitward --db kitward.db payment-plan status --customer CUST-1 \
    --schedule plan.json
```

Creating a plan splits the balance into equal instalments (remainder
cents to the earliest) and returns the schedule — keep it, because the
plan is a computed agreement, not a stored record. Payments made
through `payment-plan pay` are ordinary payments marked as instalments;
status compares what has been paid against what should have been paid
by now and exits 1 when the customer is in arrears. New charges after
the plan starts are not folded in automatically; agree a fresh plan over
the new balance if the picture changes.

## Statements and balances

Three views of the same ledger:

```sh
kitward --db kitward.db rental show 7
kitward --db kitward.db customer balance CUST-1
kitward --db kitward.db report balances
kitward --db kitward.db report balances --outstanding
```

`rental show` is the statement for one rental: its lines with snapshotted
rates, every charge, every payment, `charges_cents`, `payments_cents`
(settlements net of ordinary refunds; deposits and deposit refunds
excluded), `balance_cents` — exactly
charges minus payments for that rental — plus the deposit held and how much
of it has been refunded. `customer balance` is the single number across
all of a customer's rentals. `report balances` lists every customer with
charges, settlements, balance and deposit still held; `--outstanding`
keeps only those who owe money.

Two more views answer "how old is the debt" and "show me this customer":

```sh
kitward --db kitward.db report aging
kitward --db kitward.db report statement CUST-1 \
    --from 2026-01-01T00:00:00Z --to 2026-02-01T00:00:00Z
```

`report aging` buckets each customer's positive balance by whole days
past each rental's due date — current, 1–30, 31–60, 61–90 and over 90 —
allocating the balance oldest-debt-first, so the buckets always sum back
to the balance. `report statement` is the chronological ledger for one
customer: charges, settlements and deposit custody lines in order, with
a running balance that custody lines never move, and opening figures
folded in when you bound the window.

## Damage claims and insurance

The damage charge on a rental is what the customer owes; a **claim** is
the recovery side when an insurer covers some of it:

```sh
kitward --db kitward.db --actor sam claim open --rental 7 \
    --asset DRILL-1 --claimed 250.00 --insurer "Harbor Mutual" \
    --policy-ref HM-2026-114
kitward --db kitward.db --actor sam claim assess 1 --assessed 200.00
kitward --db kitward.db --actor sam claim approve 1
kitward --db kitward.db --actor sam claim settle 1
kitward --db kitward.db claim summary
```

A claim moves `open` to `assessed` to `approved` to `settled`, or to
`rejected` from `open` or `assessed`. Only one claim per rental and asset
may be open or assessed at a time — a second one for the same damage is a
duplicate, not a second recovery. Nothing touches money until settlement,
which posts the assessed amount back to the rental as a negative
`damage` adjustment charge, exactly once: the insurer, not the customer,
covers that part, and the statement shows both the original damage charge
and the settlement credit. If the customer already paid the damage in
full, the settlement leaves them in credit, to refund or carry forward
like any other negative balance.

## Invoices

An invoice is a document derived from the ledger, not a ledger entry:
building one writes nothing, and the tax it shows is not posted back to
the rental.

```sh
kitward --db kitward.db invoice show 7 --tax-percent 10
kitward --db kitward.db invoice text 7 --tax-percent 10
kitward --db kitward.db invoice csv 7 --tax-percent 10
```

Charge lines are grouped by kind, negative adjustments shown rather than
hidden, with payments applied and the balance due. Tax is charged on a
positive subtotal only — a rental whose adjustments outweigh its charges
owes no tax and is owed no tax credit by the document. The deposit held,
refunded and remaining sit in their own custody section, never netted
against the balance. The number is deterministic,
`INV-<issued year>-<rental id>`, so rebuilding after new charges land is
a revised document under the same number; `--at` sets the issued instant
and `--terms-days` your payment terms from the due date. Tax percent
and payment terms have no default. Until your shop enters its
country's tax rate and its own payment terms, the invoice shows both
as not set and no tax figure is presented as your rate. Pass
`--tax-percent` with your country's rate and `--terms-days` with your
terms.
`invoice text` is the aligned plain-text version to print or paste into
email, and `invoice csv` the same rows for a spreadsheet, exact cents
alongside decimal amounts.

## The revenue report

```sh
kitward --db kitward.db report revenue \
    --from 2026-01-01T00:00:00Z --to 2026-02-01T00:00:00Z
```

Revenue counts **charges by the instant they were recorded**, in the
half-open window `[from, to)`. The rental charge is recorded at checkout,
late/damage/cleaning at return, and manual charges when you add them — so
a hire that straddles a month end splits its revenue across the months in
which its charges were recorded, not across the hire window. The report
gives the total, a breakdown by charge kind, and a breakdown by depot. A
charge on a multi-asset rental is split evenly across the reservation's
lines, each line's share going to that asset's depot, with remainder cents
going to the first line's depot, so the depot figures always sum back to
the total exactly. Negative adjustment charges reduce revenue in the
window where they are recorded. Payments, writeoffs and deposits are not
revenue and never appear here; `report utilization --from ... --to ...`
is the companion view of how much of the window each asset was booked.

## The tax report

```sh
kitward --db kitward.db report tax \
    --from 2026-01-01T00:00:00Z --to 2026-04-01T00:00:00Z --tax-percent 10
kitward --db kitward.db --format csv report tax-rows \
    --from 2026-01-01T00:00:00Z --to 2026-04-01T00:00:00Z --tax-percent 10
```

Like invoice tax, this is a modelled figure, not a posting: nothing is
written back to any rental. Rental, late, damage, cleaning and delivery
charges are taxable; `other` charges are reported separately as
non-taxable. Negative adjustments reduce the taxable base, which floors
at zero — credits outweighing taxable charges owe no tax and earn no
tax credit. The summary reconciles with the revenue report for the same
window, adds payments received, ordinary refunds, writeoffs and net
cash, keeps deposit custody in its own figures, and breaks the period
into calendar months whose charge and payment figures sum back to the
period exactly. Monthly tax is rounded per month, so it can differ from
the period tax by rounding cents; neither figure is adjusted to match
the other. `report tax-rows` is the same summary as flat rows for a
spreadsheet.

## Contract rates and rate cards

Two more preview-only pricing shapes sit beside seasonal pricing.
**Contract rates** are recorded per customer and category for a
half-open window, as either a percent off standard or a fixed daily
rate; overlapping contracts for the same pair are refused, touching
renewals are fine, and `contract-rate expiring` warns about contracts
ending soon without a renewal recorded. Preview judges each billable
day by its block-start instant, so a hire straddling an expiry splits
exactly between contract and standard days, and the deposit is never
discounted. **Rate cards** are caller-held JSON like discount codes:
a customer rule beats a category rule beats standard, rules never
stack, and a fixed override may price above standard, reported as a
negative saving rather than clamped. Neither shape rewrites a
reservation by itself — folding the previewed total into the booking
is your step, and the quote log makes any difference visible.

## Kit bundle pricing

A kit's components still bill at their own snapshotted rates; there is
no stored bundle price. `kit price-preview` prices the alternative
before you quote it:

```sh
kitward --db kitward.db kit price-preview KIT-1 \
    --from 2026-02-02T09:00:00Z --to 2026-02-04T09:00:00Z \
    --bundle-percent 10
kitward --db kitward.db kit compare-bundles KIT-1 KIT-2 \
    --from 2026-02-02T09:00:00Z --to 2026-02-04T09:00:00Z \
    --bundle-daily-rate 36.00
```

Give exactly one of `--bundle-percent` (off the summed daily rates,
rounded once per day) or `--bundle-daily-rate` (a fixed daily price,
which may sit above the components and then reports a negative
saving rather than clamping). Both sides use the same billable days
and grace, the deposit is the plain sum of component deposits on both
sides, and the bundle total is allocated back to component lines by
largest remainder so the lines sum to the cent. A drill at 25.00 and
a saw at 15.00 hired for two days bill 80.00 as components; a 10%
bundle previews 72.00, saving 8.00, deposit 160.00 either way. The
preview also reports completeness — a component booked, out, in
maintenance or in transit during the window makes the kit incomplete
and the command exits 1 — but it writes nothing and a plain booking
still quotes standard component rates. Folding the bundle total into
what you charge is your step, exactly as with seasonal pricing.

## Chasing payment: reminders and deposit aging

`payment-reminder schedule` lists every positive balance with the
escalation level its oldest allocated debt implies — gentle at 1 day
overdue, firm at 14, final at 30, collections at 60 — and whether a
reminder is due: the first one, an escalation past the last level
sent, or a repeat after the repeat interval. Recording a send
snapshots the level and figures; paying off the oldest rental drops
the next reminder's level, because the level always follows the debt
that remains. Deposit custody is chased from the other side with
`report deposit-aging` and `report unrefunded-deposits`: remaining
custody per rental, aged from return into buckets, with the exact
action list of refunds still owed past a chosen number of days.
Custody is never netted against balances in either view.

## Customer groups: balances and exposure

Customers who trade together — branches of one firm, a crew and its
foreman — can be grouped without merging their ledgers:

```sh
kitward --db kitward.db customer-group assign CUST-1 CREW
kitward --db kitward.db customer-group balances CREW
kitward --db kitward.db customer-group exposure CREW \
    --group-limit 70.00
```

`balances` sums the members exactly: total balance (signed, so one
member in credit offsets another in that figure), total owed
(positive balances only), total in credit, charges, payments and
deposit still held as custody. `exposure` is the credit question, so
it counts only what is owed — one member's credit does not cover
another member's debt. It reports exposure against the summed member
limits (members with no enforced limit are counted separately),
names members over their own limit, and with `--group-limit` caps the
whole group: two members owing 50.00 and 30.00, each inside their own
limit, still exit 1 against a 70.00 group cap with headroom −10.00.
Grouping changes no balance and lifts no block; it is a view over the
same ledger, and membership is latest-assignment-wins.

## Cash flow, revenue breakdown and lifetime value

Three reports read the same ledger from the money side, and they
agree to the cent because none of them recomputes the others
differently:

```sh
kitward --db kitward.db report cash-flow \
    --from 2026-01-01T00:00:00Z --to 2027-01-01T00:00:00Z
kitward --db kitward.db report revenue-by-category \
    --from 2026-01-01T00:00:00Z --to 2027-01-01T00:00:00Z
kitward --db kitward.db report customer-lifetime
```

`cash-flow` buckets by UTC week. Cash in is settlement payments plus
deposits received; cash out is ordinary refunds plus deposit
refunds. Writeoffs settle without cash and are reported beside the
cash, never inside it. Billing sits beside cash too, with two exact
identities per week and in total: receivables change is billed net
minus payments in, plus ordinary refunds, minus writeoffs; custody
change is deposits in minus deposit refunds, never netted against
receivables. Collection percent is payments in over billed net and
can pass 100 when a week collects earlier billing; a negative net
cash total exits 1. A hire billed 60.00, paid 45.00 in cash with
15.00 written off and a 100.00 deposit taken and returned whole,
reads cash in 145.00, net cash 45.00, billed net 60.00, receivables
and custody change both exactly 0.00, collection 75%.

`revenue-by-category` splits each charge evenly across its rental's
lines — remainder cents, sign included, to the first line by depot
then asset code — and attributes the shares to category, home depot,
charge month and kind. Every view sums back to the same total as the
revenue report; categories and depots are current register values, so
reclassifying an asset moves its past revenue in this view.
`report revenue-concentration` builds on the same figures: shares,
top-1/3/5/10 and an HHI concentration index per dimension, judged on
gross billed revenue so shares sum to exactly one, with net beside
it and a net HHI only when every entity net is non-negative.

`customer-lifetime` is the per-customer version: historical value is
net charges, cash collected is payments less ordinary refunds,
writeoffs and settlement sit beside them, and balance is historical
value less settlement — the same identity as `customer balance`.
Deposit custody is reported separately, the projection repeats the
trailing 365 days of net charges without clamping a negative year,
and value share and concentration bands rank customers against the
fleet total. `report credit-score` and `report payment-behaviour`
read the settlement side the same way: timeliness against payment
terms, completeness, limit utilisation and writeoff conduct for the
score (unrated, never zero, when there is no obligation history);
payment cadence, method mix and deposit-refund lag for behaviour.

## Profit views: waterfall and rental profitability

Two reports turn the ledger into profit, from opposite directions,
and they agree on the figures they share:

```sh
kitward --db kitward.db report profit-waterfall \
    --from 2026-01-01T00:00:00Z --to 2027-01-01T00:00:00Z
kitward --db kitward.db report rental-profitability \
    --from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z
```

`profit-waterfall` walks the period in seven steps: gross billed
revenue (positive charges recorded in the window) less credits
(negative adjustments) is net revenue — the same total the revenue
report gives — less completed maintenance cost starting in the
window is gross profit, less write-offs recorded in the window is
operating profit, with margins on net revenue and a
profitable/break-even/loss-making band. Procurement, committed
maintenance and cash collected sit in a memo section and are never
subtracted: purchase orders are capital, not expense, and cash is
settlement, not revenue. Write-offs are recognised when recorded,
so a write-off of last year's billing lands in this year's walk;
that cohort mismatch is stated, not smoothed over.

`rental-profitability` is the cohort view: rentals checked out in
the window, every charge on them whenever recorded, less direct
costs — straight-line depreciation of the lines' replacement value
over the hire, write-offs, and inspection damage beyond what was
charged back. Maintenance is deliberately absent, because orders
hang off assets, not hires; it is in the waterfall instead.
Settlement sits beside profit: cash collected, outstanding and
collection percent, with deposit custody separate as always.

One hire shows both. A generator at 50.00 a day, replacement
3650.00, hired two days with 20.00 damage and a 10.00 goodwill
credit, paid 100.00 with 10.00 written off, then a completed 30.00
service order: the waterfall reads gross 120.00, credits 10.00,
net 110.00, maintenance 30.00, gross profit 80.00, write-offs
10.00, operating profit **70.00** (63.64% margin). The cohort view
reads the same net 110.00 less 2.00 of depreciation (3650.00 over
ten 365-day years is 1.00 a day) and the 10.00 write-off: profit
**98.00**, 89.09% margin, 90.91% collected, nothing outstanding.
The 28.00 difference is exactly the maintenance order and the
depreciation, each counted in one view and not the other.

The pricing stack and payment plans above have the same exact
shape. A 100.00 generator from Friday to Monday with 25% weekend
uplift, 10% long-rental and 10% customer discounts quotes base
300.00 + uplift 50.00 − 35.00 − 31.50 = **283.50**, and a late day
afterwards still bills the plain 100.00 snapshotted rate. A 120.00
balance over four monthly instalments is four payments of 30.00;
two weeks after the first due date with nothing paid the plan is
in arrears by exactly 30.00 and `payment-plan status` exits 1,
paying that instalment returns it to on-track, and settling the
rest completes it — the deposit refund is custody and never counts
as an instalment.

## Realization, margin and cost structure

Three newer reports read the same ledger from the pricing side, and
they agree because each states its basis plainly:

```sh
kitward --db kitward.db report price-realization \
    --from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z
kitward --db kitward.db report margin-analysis \
    --from 2026-01-01T00:00:00Z --to 2027-01-01T00:00:00Z
kitward --db kitward.db report cost-structure \
    --from 2026-01-01T00:00:00Z --to 2027-01-01T00:00:00Z
```

`price-realization` is a checkout cohort: for rentals checked out in
the window it compares three prices — list (snapshotted daily rates
times billable days), the stored quote, and realized `rental`-kind
charges whenever recorded, credits included. Late, damage, cleaning
and delivery charges sit beside the comparison, never inside it,
and deposits are not revenue. Realization above 100% is a premium
(extension charges do this), never clamped; a hire still out is
flagged provisional. `margin-analysis` and `cost-structure` instead
read charges by recording instant, like the revenue report, against
the equally long prior window for margin. Margin walks gross billed
less credits to net revenue, less completed maintenance to gross
profit, less write-offs to operating profit, and reports the gap to
a target margin in cents and points. Enter your own target margin
with `--target-margin-percent`; Kitward supplies none, so without
one the target fields read as not set and the band is
`target_not_set`. Cost
structure names the same three costs — credits, maintenance,
write-offs — as shares of total cost and of net revenue, with a
concentration index over the three; committed maintenance and
procurement are memo figures beside the total, never inside it,
and no payroll or rent is invented where no ledger exists.

One hire shows all three. A generator at 100.00 a day hired two
days with a 10% customer discount quotes 180.00 against 200.00
list; it returns on time with 20.00 of damage and a 20.00 goodwill
credit against the rental charge, is settled with 170.00 of cash
and a 10.00 writeoff, the 500.00 deposit comes back whole, and a
30.00 service order completes afterwards. Realization reads list
200.00, quoted 180.00 (10% quote discount), realized 160.00,
leakage 40.00 — 80% realization, the discounted band — with the
20.00 damage beside it. Margin reads gross 200.00, credits 20.00,
net 180.00, maintenance 30.00, write-offs 10.00, operating profit
**140.00** at 77.78%, comfortably past the example shop's entered
50% target, which needed only 90.00. Cost structure reads the same costs totalling 60.00,
exactly a third of net revenue, maintenance half of all cost: the
moderate band. The waterfall's operating profit for the same
window is the same 140.00.

The extension, invoice and tax views combine the same way. A drill
at 25.00 a day booked for two days, extended one day, then returned
25 hours after the new due instant with 15.00 damage and 5.00
cleaning, charges rental 75.00, late 25.00, damage 15.00 and
cleaning 5.00 — 120.00 in all. Pay 60.00 and refund the 100.00
deposit whole, and the ledger balance is 60.00. The invoice at 10%
tax models 12.00 of tax on the 120.00 subtotal: 132.00 total,
60.00 applied, **72.00** due on the document, custody shown
separately at zero remaining. The tax report for the recording
year reads the identical charges — every kind here is taxable, so
the base is the full 120.00 and the modelled tax the same 12.00 —
with payments received 60.00 and the deposit refund nowhere in net
cash.

## Discounts, payment risk and working capital

Scores, bands and weights in these reports are Kitward's own ranking
conventions, invented for sorting and comparison inside one shop.
They are not credit ratings, accounting measures or industry
standards, must not be shown to a customer, lender or insurer as an
assessment of them, and every weight and threshold is stated beside
its report (and in `rules-and-sources.md`).

Three reports judge the billing decisions above after the fact.
`discount-effectiveness` asks what quote discounts bought: a
creation cohort banded by depth against list — premium, none,
shallow to 10%, standard to 25%, deep to 50%, extreme beyond —
with conversion (ever confirmed, so confirmed-then-cancelled
still converted), completion, realized rental charges per
line-day and cash collection per band, and the discounted
cohort compared with the undiscounted one. It is association,
not causation: discounted bookings differ in mix, and nothing
estimates what the same booking would have done at list price.
A band needs three bookings and an undiscounted baseline before
it is assessed `effective`, `mixed` or `ineffective`; below
that it reads `insufficient_data`. Discount-code uses sit
beside the quote figures, never added, because a code folded
into a booking already sits inside its quoted total.

`customer-payment-risk` scores whose open balance is least
likely to arrive, 0 to 100 from five exact components: arrears
age of the oldest open lot (30, full at 90 days, charges and
settlements replayed first-in-first-out so age measures real
lots), exposure of the balance against the credit limit (25),
settlement speed — the share of gross billed not paid in cash
within 30 days of its charge (20; write-offs and credits never
count as cash) — write-off history (15) and overdue share
(10). Bands run low, watch, elevated, high, critical; a
customer never billed is unrated, never zero. Expected loss
weights the balance owed by the exact score, and deposit
custody is reported beside the score, never netted into it.

`working-capital-trend` closes each of the last months with
the operating snapshot — receivables and over-refunded custody
as current assets, deposit custody and customer credit as
current liabilities — and explains every month's movement
from its recorded flows: change is billed net, less
settlements (cash plus write-offs less ordinary refunds),
less deposits taken, plus deposit refunds, with any
unexplained remainder stated rather than smoothed over.
`category-profitability` and its depot and kit siblings read
the same charges by recording instant: net revenue less
completed maintenance, modelled straight-line depreciation of
replacement value over the chosen life, and write-offs (which
name a customer, so they sit unattributed), against the
capital tied up in each category.

One drill at 25.00 a day shows all three. Hired two days at
full price and again a week later with a 10% customer
discount, both returned and paid, discount effectiveness
reads list 100.00, quoted 95.00, 5.00 given away at a 5%
median depth, conversion, completion and collection all
100%, realized 95.00 — 95% of list, 23.75 a line-day, a
1900% return on the discount. The shallow band yielded
22.50 a line-day against 25.00 undiscounted, exactly 2.50
less, but one booking is below the assessment floor, so it
reads `insufficient_data`, not a verdict. The same hire
part-paid — 50.00 billed, 20.00 cash, deposit refunded whole,
30.00 owed against a 100.00 limit — scores payment risk
**19.5**, the watch band: exposure 7.5 of 25, settlement
speed 12 of 20 (60% not paid in cash), arrears and overdue
nothing while the lot is current, expected loss **5.85**.
And that December closes the working-capital trend with
30.00 of receivables and no custody: net working capital
moves 0.00 to 30.00, explained exactly by billed 50.00 less
settlements 20.00, less deposits taken 100.00, plus deposit
refunds 100.00 — collection 40%, receivables days 18.6,
nothing unexplained. Category profitability reads the same
50.00 as TOOLS net revenue against 450.00 of capital, profit
exactly net less modelled depreciation.

## Growth, wallet and revenue trends

The newest billing reports follow the same cents over time and
back into the customer's hands:

```sh
kitward --db kitward.db report revenue-growth \
    --from 2026-01-01T00:00:00Z --to 2027-01-01T00:00:00Z
kitward --db kitward.db report customer-revenue-trend \
    --from 2026-01-01T00:00:00Z --to 2027-01-01T00:00:00Z
kitward --db kitward.db report customer-wallet
```

`revenue-growth` compares a window with the equally long window
immediately before it, on the recording basis: gross billed,
credits and net, decomposed by charge kind and by volume against
net per hire, both decompositions summing to the change to the
cent. Growth against a prior window with no positive net is
`null` and the band is `new`, never infinite percent. The
revenue trends — customer, category, asset and kit — read the
same charges month by month, zero-filled, splitting each charge
evenly across its rental's lines where a line view needs it.
Core revenue is rental plus delivery, friction is late, damage
and cleaning, and credits stay apart from gross, so a goodwill
credit cannot flatter a share or a concentration index. A kit
collects its components' shares: revenue from a hire of every
component is whole-kit, the rest partial, and overlapping kits
can together attribute more than the window billed, which is
reported beside the window total rather than hidden.
`customer-wallet` reads settlement the other way round: a
positive balance is owed, a negative one is wallet credit held
against future hires, and deposit custody sits beside both,
never inside — custody is the cover already held against an
amount owed, so net exposure is owed less custody, floored per
rental when a deposit was over-refunded.

One ledger shows all of it. A generator at 100.00 and a drill
at 40.00 a day, hired together as a kit for two days, bill
rental 280.00, damage 20.00 and cleaning 10.00, less a 10.00
goodwill credit: 300.00 net. The drill alone for a day adds
40.00. Revenue growth over a window whose prior twin is empty
reads gross 350.00, credits 10.00, net **340.00**, all of it
new, rental driving 320.00 of the change. The customer trend
splits the same net into core 320.00, friction 30.00 and other
−10.00, the kit customer holding 88.57% of gross. The asset
trend splits the two-line hire evenly — 150.00 of net to each
asset — so the drill, with its solo day, carries 190.00
against the generator's 150.00; the kit trend reads 300.00
whole-kit and 40.00 partial, 88.24% whole. Settled as 240.00
of cash against the kit hire with 650.00 of the 700.00 deposit
back, and 70.00 overpaid on the solo day with its deposit back
whole, the wallet reads 60.00 owed against 50.00 of custody —
10.00 exposed, watchlisted — beside 30.00 of wallet credit:
owed less credit is the 30.00 summed balance, and total
customer funds held are the 30.00 credit plus 50.00 custody.

## Profit trends and the order book

The profit trends cut the profit views above by UTC month, each
stating its basis so the same cents reconcile across all of them:

```sh
kitward --db kitward.db report depot-profit-trend \
    --from 2026-01-01T00:00:00Z --to 2027-01-01T00:00:00Z
kitward --db kitward.db report customer-profit-trend \
    --from 2026-01-01T00:00:00Z --to 2027-01-01T00:00:00Z
kitward --db kitward.db report asset-booking-trend \
    --from 2026-10-01T00:00:00Z --to 2027-01-01T00:00:00Z
```

Charges and write-offs belong to the month they were recorded in,
never the hire month, and split evenly across a rental's lines
where a line view needs it. The depot trend is the operating
walk — net revenue less completed maintenance — with write-offs
unattributed, because they name a customer, not a depot; no
depreciation is modelled there. The asset, category and kit
trends are the economic view: operating profit less modelled
straight-line depreciation of replacement value, so a silent
month can still lose money on idle capital, and overlapping kits
can attribute more than the window billed, reported beside the
window total. The customer trend is contribution: net less
write-offs and capital wear on what the customer had out, with
maintenance deliberately absent because orders hang off assets,
not hires. Deposit custody appears in none of them. Direction
compares the least-squares slope of monthly profit with mean
absolute profit; fewer than two active months reads
`insufficient_data`, never a verdict from one month.

The booking trends read the order book instead of the ledger:
bookings counted in the month the reservation was **created**,
whatever its current status, with the status split beside the
count so growth built on drafts or cancellations is visible.
Booked time and quoted cents cover confirmed and fulfilled
bookings only, quoted splitting evenly across lines. The asset,
customer, depot, kit and category views share that basis; a kit
booking is whole when it touches every component and partial
otherwise. Trend is read on bookings per day of month exposure,
so short and partial months are not punished.

One ledger shows both. A generator at 100.00 and a drill at
40.00 a day, hired together as a kit for two days, bill rental
280.00, damage 20.00 and cleaning 10.00 less a 10.00 goodwill
credit: 300.00 net, settled with 240.00 of cash and a 10.00
write-off, 50.00 of the 700.00 deposit still held. The drill
alone for a day adds 40.00, overpaid with 70.00. The depot trend
reads gross 350.00, credits 10.00, net **340.00** at the home
depot, operating profit 330.00 after the unattributed write-off.
The customer trend reads the kit customer at 300.00 net less
the 10.00 write-off and 2.99 of capital wear — 5,450.00 of
replacement value held two days over ten 365-day years — for
**287.01** of contribution, and the drill customer at 39.88.
The asset trend splits the two-line hire evenly: 150.00 of net
to the generator, 190.00 to the drill with its solo day, the
write-off 5.00 each, operating profit 145.00 and 185.00 before
depreciation. The kit trend reads 300.00 whole-kit and 40.00
partial. And the order book behind it all is two bookings
created in one month — the generator booked once carrying
140.00 of quote, the drill twice carrying 180.00 — however the
damage, credit and write-off later moved the billing.

## Cancellation, late and damage trends

Three trend families follow the friction in billing — bookings
that never happened, returns that came back late, returns that
came back damaged — each on a stated cohort so the rates have
honest denominators:

```sh
kitward --db kitward.db report customer-cancellation-trend \
    --from 2026-10-01T00:00:00Z --to 2027-01-01T00:00:00Z
kitward --db kitward.db report customer-late-trend \
    --from 2026-12-01T00:00:00Z --to 2027-03-01T00:00:00Z
kitward --db kitward.db report customer-damage-trend \
    --from 2026-12-01T00:00:00Z --to 2027-03-01T00:00:00Z
```

The cancellation trends read the order book by creation month,
like the booking trends: lost is cancelled plus expired over
every booking created in the window, drafts included in the
denominator and shown beside it, so a rate cannot be flattered
by leaving bookings unconfirmed. Quoted cents lost and the
asset time released sit beside the rate, and notice is read
from the cancellation audit row — a booking cancelled without
one reads `unknown_notice`, never an invented figure. The late
and damage trends read the returned cohort by return month
instead: late is at least one billable day past due plus the
two-hour grace, with within-grace and early returns counted
beside the rate, and expected late money (billable days at
each line's snapshotted rate) beside charged money, the
variance reported rather than explained away. A return is
damaged when its rental carries a positive damage charge,
whenever recorded; gross, credits and net stay apart, and a
later credit does not un-damage the return. Rentals still out
past due, and damage already charged on rentals still out,
sit beside those trends and never inside their rates. The
cancellation and late families have asset, customer, depot,
kit and category views on the same basis, and the damage
views follow it too — line views count a multi-asset hire
once per line and split its money evenly across the lines —
and direction is read on the monthly rate over booked or
returned months only: a month with no bookings or returns has
no rate rather than zero, and fewer than three such months
reads `insufficient_data`.

One ledger shows all three. A generator at 100.00 and a drill
at 40.00 a day, hired together as a kit for two days, come back
27 hours after the due instant — two billable late days — with
20.00 of damage and 10.00 of cleaning, less a 10.00 goodwill
credit and a 5.00 damage credit: 575.00 net, settled with
500.00 of cash and 625.00 of the 700.00 deposit back. The drill
alone for a day returns an hour late, inside grace. Behind
them sit a confirmed generator booking the kit customer then
cancelled, quoted 100.00, and a drill draft never confirmed.
The customer cancellation trend reads four bookings created
in the month, one cancelled — 25% — quoted 460.00 with 100.00
cancelled and one asset-day released; the kit customer alone
is one of two, the draft keeping the other customer's
denominator honest. Per asset the kit booking counts on both
lines, so five line-bookings carry the same cancellation.
The late trend reads two December returns, one late: two late
days, expected and charged both 280.00, the grace return
beside the rate. Per asset, expected follows each line's rate
— 200.00 and 80.00 — while the charged 280.00 splits evenly,
so variance is −60.00 on the generator and +60.00 on the
drill, zero in total. The damage trend reads one damaged
return of two, gross 20.00, credits 5.00, net **15.00**; per
asset the gross and credit split evenly, 10.00 and −2.50 a
line, netting 7.50 each. The goodwill credit and the cleaning
charge appear in none of the three.

## Worked example

One drill, two booked days, returned a day late with damage and cleaning,
part-paid by card and the rest settled from the deposit. Run it against a
scratch database to see every number:

```sh
kitward --db billing.db init
kitward --db billing.db depot add --code MAIN --name "Main depot"
kitward --db billing.db category add --code TOOLS --name "Power tools"
kitward --db billing.db asset add --code DRILL-1 --name "Rotary drill" \
    --category TOOLS --depot MAIN --daily-rate 25.00 --deposit 100.00 \
    --replacement 450.00
kitward --db billing.db customer add --code CUST-1 \
    --name "Example Customer" --credit-limit 500.00
kitward --db billing.db reservation create --customer CUST-1 \
    --from 2026-01-05T09:00:00Z --to 2026-01-07T09:00:00Z --asset DRILL-1
kitward --db billing.db reservation confirm 1
kitward --db billing.db rental checkout 1 --at 2026-01-05T09:00:00Z \
    --deposit-held 100.00
```

The reservation quotes 2 days × 25.00 = **50.00**, with a **100.00**
deposit. At checkout the credit check projects
0.00 (balance) + 50.00 (quote) − 100.00 (deposit in hand) = −50.00, inside
the 500.00 limit. The 50.00 rental charge lands, the 100.00 deposit is
recorded as held, and the customer owes 50.00 with 100.00 of their money in
the drawer.

The drill comes back on 2026-01-08 at 10:00 — 25 hours after the due
instant, so past the two-hour grace by 23 hours: exactly **one late day**
at 25.00. There is 15.00 of damage and 5.00 of cleaning:

```sh
kitward --db billing.db rental return 1 --at 2026-01-08T10:00:00Z \
    --damage 15.00 --cleaning 5.00 --note "Cracked case, mud in vents"
kitward --db billing.db rental show 1
```

The statement now shows four charges:

| Charge | Amount |
| --- | --- |
| rental (2 days × 25.00) | 50.00 |
| late (1 day × 25.00) | 25.00 |
| damage | 15.00 |
| cleaning | 5.00 |
| **Total charges** | **95.00** |

The customer pays 60.00 by card, leaving 35.00 owed. Rather than take a
second card payment, you keep 35.00 of the deposit against the balance and
refund the remaining 65.00:

```sh
kitward --db billing.db rental pay --customer CUST-1 --amount 60.00 \
    --rental 1 --method card
kitward --db billing.db customer balance CUST-1
kitward --db billing.db rental pay --customer CUST-1 --amount 35.00 \
    --rental 1 --method deposit --note "Deposit retained against balance"
kitward --db billing.db rental refund-deposit 1 --amount 65.00 \
    --method card
kitward --db billing.db rental show 1
kitward --db billing.db report balances
```

`customer balance` after the card payment shows **35.00**. After the two
deposit movements the statement shows charges 95.00 and payments
**95.00** — 60.00 card + 35.00 deposit retained; the 65.00 deposit refund
is custody money going back, so it is not netted into payments — and
`balance_cents` reads **0.00**, with 65.00 of the 100.00 deposit
refunded. The balances report shows the same settled picture: charges
95.00, payments 95.00, balance 0.00, deposit still held 35.00 (the
retained part). That is the balance formula above applied literally: the
deposit held never reduced the balance, and handing part of it back does
not add to it either, so a fully settled rental reads exactly zero.

Finally, revenue. Charges are timestamped when recorded, so use a window
covering the day you run this example; for a run during 2026:

```sh
kitward --db billing.db report revenue \
    --from 2026-01-01T00:00:00Z --to 2027-01-01T00:00:00Z
```

The report totals **95.00** over 4 charges: rental 50.00, late 25.00,
damage 15.00, cleaning 5.00, all attributed to depot MAIN, whose only line
carries the whole rental. The 100.00 deposit, the 65.00 deposit refund and
the 95.00 of payments appear nowhere in it — revenue is what you charged,
not the cash that moved.
