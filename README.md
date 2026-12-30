# Kitward

Kitward is a command-line operations tool for equipment rental and lending
businesses: depots that hold assets, customers who book them, reservations
that cannot double-book an asset, checkouts and returns with deposits, late
and damage charges, maintenance and inspection blocks, transfers between
depots, payments, reports, import/export and backup. Around that core sit
the rest of a rental operation: read-only quotes with pricing rules,
recurring booking series, a waitlist with notifications, delivery and
collection jobs, damage claims settled through insurance, invoices,
vendors and purchase orders that receive new fleet, and a doctor sweep
that lists what needs attention today. Later additions cover the rest of
the counter and the back office: rental extensions, meter and fuel logs,
depot stocktakes and capacity, discount codes and customer rate cards,
instalment payment plans, depreciation and disposal, tax reporting,
demand forecasting, data retention, printable labels, and an optional
strict operator mode with roles.

Everything lives in one SQLite database file that you own. There is no
account to create and no network access: Kitward opens the database file
you name with `--db`, does one command, and exits. If you would rather
work on screen, the optional local screen (`kitward --db kitward.db web`,
see "The same day on screen" below) serves one page on this computer
only, over the same database file and the same rules, for as long as you
leave it running. Amounts are integer cents internally and plain decimal
amounts on the command line. Times are ISO-8601 instants with an explicit
offset, stored in UTC.

## Who it is for

- A single-site or multi-depot hire business that wants bookings, deposits
  and balances in one file it can back up like any other file.
- A tool library, workshop or facilities team lending equipment to members
  or departments, where "who has it, when is it due, what deposit did we
  take" are the questions that matter.
- Anyone scripting rental operations: every command can emit JSON, and the
  exit codes distinguish "no" from "that input was unusable".

Kitward is deliberately not a storefront. It does not take card payments
or send email, and its only web page is the optional local screen above,
served on this computer alone; it records the money movements you make at
the counter (kind, amount, method label, note) and keeps the ledger straight.

## Features

- **Registry** — depots, categories, assets (daily rate, deposit,
  replacement value, serial, meter hours, service interval), customers
  (contact, credit limit, block/unblock) and kits that bundle assets booked
  as one unit.
- **Authorized pickup** — a customer can register who may collect for
  them (`customer pickup-add CUST-1 --name "Sam Driver"
  --id-kind driving_licence --id-expires 2027-03-01`); once anyone is
  registered, `rental checkout --pickup "Sam Driver"` refuses anyone
  else and refuses an expired identity document, judged on the shop's
  calendar day (`--timezone Africa/Cairo` overrides the configured
  shop timezone). `customer pickup-list`, `pickup-check` and
  `pickup-remove` manage the register; a customer with nobody
  registered checks out as before, flagged `no_pickup_registered` in
  the result so the missing check is visible.
- **Bookings without double-booking** — draft reservations snapshot rates
  and deposits; confirming one refuses clashes with other confirmed or
  fulfilled bookings, maintenance blocks, transfer windows, unavailable
  assets and blocked customers. Windows are half-open, so a return at 09:00
  and a pickup at 09:00 do not clash. A waitlist queues customers for a
  booked-out asset; a promotion sweep offers freed windows as draft
  reservations with a notification, and confirmation still decides.
- **Quotes, pricing rules and series** — price a window without writing
  anything, with per-asset availability and the blocking reason when it
  cannot be honoured. A quote can opt in to a weekend uplift, a
  long-rental discount and a customer discount, reported as an exact-cent
  breakdown. Recurring series draft one reservation per occurrence,
  all-or-nothing, and cancel per occurrence with individual outcomes.
- **Short-hire rate bands** — an asset may carry an optional hourly rate,
  half-day rate and minimum billable hours (`asset add --hourly-rate
  15.00 --half-day-rate 60.00 --minimum-hours 2` on a 100.00/day asset).
  A part-day remainder prices at the cheapest band covering it, started
  hours rounding up, never above the daily rate; whole days and the
  two-hour grace bill as before, so 3 hours costs 45.00, 5 hours the
  60.00 half-day, and 30 hours 160.00. Bands snapshot onto the
  reservation lines with the daily rate, so quote, booking and checkout
  agree. Assets without bands price plain daily exactly as before.
  Bands do not combine with a pricing rule or a date-only booking in one
  quote (refused, not guessed), and late days and extensions still bill
  whole days at the daily rate. Rate-card and contract previews still
  compare daily rates only; the banded quote is the counter price.
- **Checkout, extension and return** — the quoted amount is charged at
  checkout, the deposit held is recorded separately from money owed, and
  returns add late, damage and cleaning charges. Late days bill at the
  daily rate after a two-hour grace, with no multiplier. An out rental
  can be extended (`rental extend`, priced first with `extend-quote`):
  extra billable days are priced under the pricing rule stored on the
  reservation, so a customer discount and weekend uplift apply to them
  as to the original days, and the quote shows the days, the discount
  and the amount; the grace cannot
  be spent twice by chaining extensions, and a conflicting booking,
  maintenance or transfer window refuses the extension whole. If an
  asset breaks mid-rental, `rental swap` replaces it with a
  same-category asset without closing the rental: the remaining days
  are repriced under the reservation's pricing rule, so discounts and
  weekend uplift apply to the difference; a cheaper replacement
  credits it, and a dearer one keeps the agreed price unless the
  operator explicitly passes `--charge-dearer`. Deposit
  custody moves only by the explicit `--deposit-delta`, and the broken
  asset goes into maintenance on a breakdown order instead of quietly
  returning to the shelf.
  maintenance or transfer window refuses the extension whole. Fuel or
  charge level is recorded per asset leaving (`rental fuel-out <id>
  --asset CODE --level-percent 80 --refill-price-per-percent 0.75`) and
  returning (`rental fuel-in <id> --asset CODE --level-percent 40`):
  missing percent points charge at the snapshotted price per point, in
  exact cents, returning fuller charges nothing, and the charge can be
  waived only with a reason (`--waive-reason` at return, or `rental
  fuel-waive <id> --asset CODE --reason ...` afterwards, which posts a
  reversal). `rental fuel-list <id>` shows the records.
- **Delivery and collection** — trips scheduled against a rental that is
  out, with a daily manifest. The fee is charged at scheduling and
  reversed exactly when a trip fails or is cancelled.
- **Billing** — extra charges (delivery, other, negative adjustments),
  payments, refunds and writeoffs per customer or per rental, deposit
  refunds capped at what was actually held, writeoffs capped at what is
  owed, ordinary refunds capped at cash actually received, and a
  credit-limit check at checkout. Invoices are derived documents (JSON,
  text or CSV) whose tax and deposit-custody sections never disturb the
  ledger. Discount codes (percent or fixed, minimum spend, validity
  window, global use cap) and customer rate cards price from a JSON file
  you keep; instalment payment plans spread a balance over a schedule
  you keep, with arrears reported against it.
- **Counter consumables** — stocked blades, discs, gloves and fuel
  (`consumable add/list/show/restock/sell/sales`) sold for cash at the
  counter or on a customer's account, optionally against their rental
  as an ordinary charge. Stock comes down with every sale, selling
  past stock is refused whole, and an account sale counts once in the
  customer's balance and statement.
  you keep, with arrears reported against it. A deposit can also be
  built up before pickup (`deposit-plan create/pay/show/settle`): instalments
  are stored against the reservation as money on account towards the
  deposit — not deposit held, and not a payment against charges — and
  checkout is refused with the exact shortfall until instalments paid
  plus deposit taken at the counter reach the plan total, when the
  paid instalments convert into deposit held.
- **Damage claims** — damage followed from open through assessment and
  approval to an insurer settlement posted back to the rental as a
  negative damage adjustment, exactly once.
- **Damage waiver (LDW)** — opt in per reservation with
  `reservation create --damage-waiver-percent 10`: the fee is that whole
  percent of the quoted rental (rounded half away from zero to the
  cent), snapshotted on the reservation, shown in its quoted total and
  charged at checkout so it appears on the invoice. In return,
  accidental damage charged at return is capped at the reservation's
  deposit total and the shop absorbs the excess, once per rental;
  cleaning and late fees are never waived, and extension days carry no
  further waiver fee. Without the option nothing changes.
- **Upkeep** — maintenance orders that block bookings, preventive service
  plans (time or meter intervals) that generate due orders idempotently,
  service-due listing from meter hours, inspections (a fail takes the
  asset out of service) and inter-depot transfers that move the asset
  when received. A meter log keeps reading history with fuel, flags
  jumps and physically impossible gains, and attributes usage hours to
  the rentals that held the asset. Spare parts are stocked with a
  reorder level and unit cost (`spare-part add/list/restock`); issuing
  a part to a maintenance order (`spare-part issue --order ID --part
  CODE --quantity N`) deducts the shelf stock and adds the part cost
  to the order, and issuing beyond the shelf is refused.
- **Procurement** — vendors and purchase orders; receiving an order
  creates real fleet assets at the depot, partially or in full, with
  committed spend tracked by vendor and status.
- **Cross-hire** — when the fleet is fully out, hire a supplier's asset
  in against a customer reservation (`cross-hire create`): supplier
  cost against customer charge with the margin in exact cents, a
  supplier return due time shown in shop time, and
  `cross-hire list --overdue` for what must go back. The temporary
  asset never joins the fleet, so fleet counts and valuation stay
  owned-only; the customer charge is the agreed figure for the margin
  and is not posted to the rental ledger by cross-hire itself.
- **Fleet value and disposal** — straight-line and declining-balance
  depreciation schedules, book value and fleet valuation, and a disposal
  workflow for retired or lost assets: propose, approve by a different
  actor, then sell or write off with the exact gain or loss recorded.
- **Depot control** — stocktakes compare the assets you can see with the
  register (missing and unexpected named, recorded counts kept in the
  audit trail), and a capacity report shows current and projected
  holdings per depot and category against limits you supply, counting
  live transfers once at their final destination. Returned equipment
  enters the turnaround queue (`turnaround list`) for cleaning and
  inspection: it cannot be checked out, and a booking starting now or
  in the past cannot be confirmed, until an operator marks it ready
  (`turnaround ready ASSET`), which is recorded in the audit trail. A
  booking for a future window can be confirmed while it is still in
  turnaround, and the confirmation and the availability search carry a
  "still in turnaround since ..." line for it.
- **Reports** — utilization per asset, revenue by kind and depot, depot
  profit, customer balances, receivables aging, customer statements,
  overdue rentals, a chronological history per asset, lifetime asset
  ROI, an availability calendar with depot occupancy, a modelled tax
  summary with monthly breakdown that reconciles with revenue, and a
  per-category demand forecast with shortage risk against the rentable
  fleet. `health`, `metrics` (including a Prometheus text exposition)
  and a read-only `doctor` sweep cover the operational snapshot.
- **Labels and paperwork** — printable asset labels and label sheets, kit
  packing lists and rental handover sheets, all plain text at a fixed
  width.
- **Scan at the counter** — a barcode scanner (or a typed plate) feeds
  the asset code from its label, or its serial, straight into
  `rental scan CODE` (what is this machine, is it out, what is booked
  next), `rental scan-checkout CODE` (check out its one confirmed
  reservation) and `rental scan-return CODE` (return its out rental,
  late/damage/cleaning as usual), so nobody types rental ids at
  handover. An unknown or ambiguous code is refused with the reason,
  never guessed.
- **Data movement** — CSV/JSON export of every table, row-by-row import of
  depots, customers, categories and assets with per-row error reporting,
  and verified backup/restore.
- **Audit trail and operators** — every mutation records an actor
  (`--actor`, default `local`) in the same transaction as the change.
  Attribution, not authentication; see `SECURITY.md`. With
  `KITWARD_REQUIRE_OPERATOR=1` the actor must be a registered active
  operator: viewers are read-only, operator administration and restore
  are admin-only, and the last admin cannot be deactivated.
- **Observability** — structured logging (text or JSON lines, level and
  format from flags or `KITWARD_LOG_LEVEL`/`KITWARD_LOG_FORMAT`),
  health checks, and error tracking that stays local unless you set
  `KITWARD_SENTRY_DSN`. Nothing leaves the machine by default.
- **Retention** — a report of archive candidates (audit rows, old
  notifications, cancelled reservations, returned rentals) and a guarded
  purge of notifications both created and read before a cutoff at least
  30 days old. Unread notifications are never purged.
- **Registers and handover** — an asset documents register (certificates
  and manuals with expiry), an asset insurance register, daily-rate
  price history, customer groups rolled up for balance and credit, and
  a shift-handover snapshot of everything live that needs attention.
- **Keys and accessories** — define what goes out with each asset or
  category (`accessory define --category POWER --name "ignition key"
  --quantity 2 --missing-charge 75`), mark it issued and returned
  against the rental (`accessory issue|return <rental> --asset GEN-1
  --name "ignition key"`), and check the checklist with
  `accessory status <rental>`. Whatever is still out after the rental
  returns is named as missing; `accessory settle <rental>` only
  reports it, while `--charge-missing` posts the defined per-item
  amounts once (75 means 75.00).
- **Lost property** — things left behind in returned equipment, recorded
  against the rental, asset and customer they came back with, where they
  are stored, and held until handed back to their owner or disposed of
  after the hold period with a named approval (`lost-property record`,
  `list`, `show`, `return`, `dispose`). Times show in the shop timezone;
  records are never deleted.

## Install

Kitward needs Python 3.10 or newer. Its only runtime dependency is
`structlog` (structured logging), declared in `pyproject.toml` as the
tested compatible range (`structlog>=26.1,<27`); the exact version CI
and releases install is pinned in `uv.lock`. Error tracking is an
optional extra
(`pip install .[sentry]`), imported only when you configure
`KITWARD_SENTRY_DSN` (directly or via the secret file named by
`KITWARD_SENTRY_DSN_FILE`; see `docs/security.md`). Secrets resolve
through an operator-managed secret manager — the OS keyring (the
optional `secrets` extra, `pip install .[secrets]`), a directory of
mounted secret files, or the environment — selected with
`KITWARD_SECRET_BACKEND`; a configured-but-broken backend is an
error, never a silent fallback to a stale value. No other secret is
needed or read, and with no DSN configured nothing leaves the machine.
CI installs the locked dependency set (`uv sync --locked`) and audits
it with `pip-audit` on every change; Dependabot proposes dependency,
base-image and GitHub Actions updates weekly.

From a checkout of this repository:

```sh
python3 -m pip install .
kitward --version
```

For an isolated install that keeps the `kitward` command on your path
without touching your system Python packages:

```sh
python3 -m pip install --user pipx   # if pipx is not installed yet
pipx install .
```

### Docker

The repository ships a `Dockerfile` (and a `docker-compose.yml`) that
packages the CLI with its database on a volume. No published image is
provided; build it from the checkout:

```sh
docker build -t kitward .
docker run --rm -v kitward-data:/data kitward --db /data/kitward.db init
docker run --rm -v kitward-data:/data kitward --db /data/kitward.db \
    depot add --code MAIN --name "Main depot"
```

With Compose, the same thing is:

```sh
docker compose run --rm kitward --db /data/kitward.db init
docker compose run --rm kitward --db /data/kitward.db depot list
```

The database lives in the `kitward-data` volume, so it survives the
container. Back it up with `kitward backup` (below) rather than copying the
volume while a command is running.

## Quick start

The dates below are fixed so the example is reproducible whenever you run
it; in daily use you would omit `--at` and Kitward would use the current
time.

```sh
kitward --db kitward.db init
kitward --db kitward.db depot add --code MAIN --name "Main depot"
kitward --db kitward.db category add --code TOOLS --name "Power tools"
kitward --db kitward.db asset add --code DRILL-1 --name "Rotary drill" \
    --category TOOLS --depot MAIN --daily-rate 25.00 --deposit 100.00 \
    --replacement 450.00
kitward --db kitward.db customer add --code CUST-1 --name "Example Customer"
kitward --db kitward.db reservation create --customer CUST-1 \
    --from 2026-01-05T09:00:00Z --to 2026-01-07T09:00:00Z --asset DRILL-1
kitward --db kitward.db reservation confirm 1
kitward --db kitward.db rental checkout 1 --at 2026-01-05T09:00:00Z \
    --deposit-held 100.00
kitward --db kitward.db rental return 1 --at 2026-01-07T09:00:00Z
kitward --db kitward.db report balances
```

That books the drill for two days at 25.00 a day, so the reservation quotes
50.00 plus a 100.00 deposit. Checkout charges the 50.00 and records the
100.00 deposit as held; the on-time return adds no charges. The balances
report therefore shows 50.00 owed and 100.00 of deposit still held — the
deposit is the customer's money in your custody, not a payment, so it never
reduces the balance until you refund it or record it as a payment.

Add `--json` before the command for machine-readable output, and
`--actor NAME` to attribute mutations in the audit trail:

```sh
kitward --db kitward.db --actor sam --json rental show 1
```

Global options (`--db`, `--actor`, `--json`, `--format
text|json|csv|table`, `--log-level`, `--log-format`) always come before
the command.
Amounts are plain decimals with at most two places (`25`, `25.5`, `25.50`);
fractional cents, thousands separators and exponent notation are refused.
Times need an explicit offset (`2026-01-05T09:00:00Z`, `+02:00` also works
and is converted to UTC); naive times are refused rather than guessed.

To start from sample data instead of an empty registry, import the files in
`examples/` in this order — assets reference depots and categories by code,
so those must exist first:

```sh
kitward --db kitward.db init
kitward --db kitward.db import depots examples/depots.json
kitward --db kitward.db import categories examples/categories.json
kitward --db kitward.db import customers examples/customers.json
kitward --db kitward.db import assets examples/assets.json
```

Which numbers in this guide are law, which are your shop's choice, and which
need a setting named for your country is set out in
[docs/rules-and-sources.md](docs/rules-and-sources.md) — read it before
relying on any example amount, tax rate or deposit.

## A full working day

This is one rental-counter day from opening to closing, using the
ordinary files in `examples/workday/`. The files have ordinary mistakes
in them on purpose: a duplicated row, a customer with no name, and a
booking for equipment the shop does not own. The dates are written
day/month/year, the way the clerk's spreadsheet writes them. Example
dates are in December 2027 so the import accepts them whenever you try
this; a real file carries real arrival dates. The `examples/workday/`
paths assume you are standing in a checkout of this repository; if you
installed Kitward on its own, copy your own CSV files beside the
database and point each import at the copy.

The rate (25.00 a day) and deposit (100.00) below are this example
shop's own choices, not Kitward rules — set your shop's prices. The
customer file writes amounts the way you would: `credit_limit` is a
plain decimal, so `300.00` means a 300.00 credit limit. (An exported
file's `credit_limit_cents` whole-cents form is also accepted, but a
row naming both must name the same amount.) Command-line import files
must be UTF-8: a file saved in another encoding, such as a
Windows-1256 Arabic spreadsheet export, is refused by name with
nothing imported — re-save it as UTF-8 and import it again (on the
screen below you may instead declare Windows-1256). A row carrying
the replacement character `�`, where a lossy save already dropped a
letter, is refused by row naming the field — restore the original
text rather than importing the loss marker as a name. Double-encoded
Arabic — `ريم` arriving as `Ø±ÙŠÙ…`, or `سارة` arriving as
`ط³ط§ط±ط©` through Windows-1256, after being saved twice — is
refused by row the same way, naming the garbled text and what it
reads as once decoded; good Arabic lands letter-exact. A name
carrying a bidirectional override or isolate control (such as
U+202E), which can make it display as something else, is refused
by row naming the field and the control. A blank,
`null`, or missing `credit_limit` is refused by row, never guessed:
write an amount, or `0` when you mean no credit limit. A file with
only its header row imports nothing and says so in a `warnings` list, exiting **1** —
check you sent the file you meant to send. A row of nothing but
separators (`,,,`) is named as an empty row by its row number,
whether it sits between good rows or is the only row, rather than
being skipped silently. A semicolon-separated
export is read with semicolons, but its amounts still need a decimal
point: `300,00` with a decimal comma is refused by row, naming the
comma, rather than guessed at, and so is `1.250,75` with a thousands
dot in front of the comma — write that one `1250.75` — and
`2 750,50` with a space (or non-breaking, thin, figure or hair
space) thousands separator, written `2750.50`, `3'125,25` with an
apostrophe thousands separator, written `3125.25`, and `4_500,75`
with an underscore thousands separator, written `4500.75`. The same
naming covers an ogham, ideographic, or tab thousands separator, the
US thousands comma in `5,600.85` (write `5600.85`), a thousands
separator in front of a decimal point such as `6_000.85` or
`6'000.85` (write `6000.85` — the correction keeps the decimal
point), and an amount
in Eastern Arabic digits or with the Arabic decimal separator `٫`,
refused with the Western-digit correction rather than converted
silently — and likewise an invisible zero-width-space or word-joiner
grouping, the Arabic thousands separator `٬` between Western
digits, and fullwidth digits. Bengali, mathematical or circled
digits are likewise refused naming the character, with the
Western-digit correction. Indian (lakh) grouping such as
`6,00,000.85` (write `600000.85`), dots grouping thousands such as
`6.000.000` or `6.000.85` (write `6000000` or `6000.85`), and an
amount with more than two decimal places such as `6000.850` are
likewise refused naming the shape; a single dot or comma before
three digits (`6.000`, `6,000`) is refused naming both readings —
thousands grouping or three decimal places — rather than guessed
either way. A code or asset serial carrying an
invisible character — `SN9-001` with a zero-width space inside —
a look-alike space such as a non-breaking or thin space in the
same place, a Cyrillic or Greek letter that looks like a Latin
letter or digit (Cyrillic О in `SN11-0О1`, which reads as the
plate `SN11-001`), or repeated ordinary spaces (`SN11  002`
beside `SN11 002`), is refused by row naming the character, so
the same plate cannot register twice; a single ordinary space
in a serial still lands. A name made only of invisible
characters, or with no letter or digit at all — Arabic vowel
marks with no letter under them, or tatweel elongation strokes
alone — is refused as missing, naming what it is made of,
instead of landing as a customer who shows as nobody. The same
serial and name checks guard manual entry — the screen forms and
the `add` commands — so a plate or a name import would refuse
cannot be typed in by hand either; the refusal names the
character or what the name is made of and shows the spelling to
write, and the form stays on screen to correct it in. A tab-,
pipe-, caret-, tilde-, colon-, slash-, backslash-, equals-,
asterisk-, hash-, at-sign-, percent-, plus-, question-mark-,
dollar- or ampersand-delimited file is refused naming its
delimiter: re-save it as comma- or semicolon-separated CSV. A JSON name carrying a lone surrogate,
half of a character with no partner, is refused by row naming the
field, while a whole character lands normally.

```bash
kitward --db kitward.db init
kitward --db kitward.db depot add --code MAIN --name "Main depot"
kitward --db kitward.db category add --code TOOLS --name "Power tools"
kitward --db kitward.db asset add --code DRILL-1 --name "Rotary drill" --category TOOLS --depot MAIN --daily-rate 25.00 --deposit 100.00 --replacement 450.00
kitward --db kitward.db import customers examples/workday/customers.csv
kitward --db kitward.db bookings import --file examples/workday/bookings.csv --date-format %d/%m/%Y
kitward --db kitward.db rental checkout 1 --at 2027-12-27T09:00:00Z --deposit-held 100.00
kitward --db kitward.db rental return 1 --at 2027-12-29T09:00:00Z
kitward --db kitward.db invoice show 1
kitward --db kitward.db rental pay --customer CUST-1 --amount 50.00 --rental 1
kitward --db kitward.db rental refund-deposit 1 --amount 100.00
kitward --db kitward.db report balances
kitward --db kitward.db backup kitward-backup.db
```

What to expect, step by step:

- The customer import reports **imported 2** and exits **1**: row 4 is
  `CUST-1` a second time and row 5 has no name, so both are reported
  and skipped while the two good customers land. Fix the name in the
  file and import it again later — the customers already in are
  reported as duplicates, never created twice.
- The bookings import reports **booked 1, skipped 2** and exits **1**:
  row 3 repeats row 2 exactly, and row 4 asks for `SAW-9`, which the
  shop does not own. The good booking lands already confirmed as
  reservation 1, ready for checkout. The
  `--date-format %d/%m/%Y` is your declaration of how your file writes
  dates; Kitward never guesses an ambiguous date.
- The hand arithmetic: 27 to 29 December is **2 days × 25.00 = 50.00**
  of hire, plus the **100.00** deposit held at checkout. The deposit
  is the customer's money in your custody, not payment. In the
  bookings file `ends_on` is the return-by day itself: hire is
  charged for the days between the two dates, the equipment is due
  back any time on the `ends_on` day, and it stays blocked through
  that day, so the next booking for it starts the day after. The
  file's days are shop days: once the shop is set up (step 1 of the
  screen day below) they are read in its timezone, so a booking
  starts at shop midnight exactly as one created on the screen;
  before any shop setup they read as UTC days.
- The return on the morning of the 29th is on time, so no late
  charge. The invoice totals **50.00** before tax. Tax percent and
  payment terms have no default. Until your shop enters its
  country's tax rate and its own payment terms, the invoice shows
  both as not set and no tax figure is presented as your rate. Pass
  `--tax-percent` with your country's rate and `--terms-days` with
  your terms on `invoice show` (see `docs/rules-and-sources.md` for
  which of these is law and which is your choice). Paying 50.00 and refunding the
  100.00 deposit leaves the balances report at **zero owed and zero
  held**, and the backup closes the day.

## The same day on screen

If you would rather not type commands, run `kitward --db kitward.db web`
and open `http://127.0.0.1:8767` in your browser. The screen is one
page, worked top to bottom, and it serves only this computer: it is the
same database file and the same rules as the commands above, with a
form for each step instead of a command. Leave the command running
while you work; stop it with Ctrl-C when the day is done.

1. **Shop setup.** Fill in every field yourself — shop name, timezone
   (an IANA name such as `Africa/Cairo`), currency code, tax percent
   and payment terms in days — and save. Nothing is assumed for you:
   until the shop is set up there is no invoice tax or payment terms
   to show. For the day above, tax `0` and terms `14` reproduce the
   command-line totals. The currency cannot change once rentals exist,
   so an invoice already issued is never relabelled in another
   currency at the same amounts.
2. **Depot, category and asset.** Add depot `MAIN`, category `TOOLS`,
   then the asset `DRILL-1` at a daily rate of 25.00 with a 100.00
   deposit (the asset form appears once a depot and a category exist).
   The rate and deposit are your shop's prices, as before.
3. **Add or import customers, then import bookings.** A single customer
   can be added on the screen with code, name, optional contact, a
   credit limit (75 means 75.00; 0 or blank means no credit) and an
   optional blocked flag; a duplicate code or missing name is refused
   with the reason and the typed values stay on the form. For a file,
   choose it, declare its
   encoding — UTF-8, or Windows-1256 for an Arabic spreadsheet export
   — and preview. The preview lists every row that would not be
   imported, by its row in the file, and imports nothing yet; check
   it, then apply. The faulty customer file above previews its
   duplicate row 4 and its nameless row 5 and applies the two good
   customers. For bookings, also declare the date format your file
   uses (`%d/%m/%Y` for the example file); Kitward never guesses an
   ambiguous date. A preview can be applied once: applying the same
   file again is refused rather than creating anybody twice, and a
   file where every row is wrong offers no apply at all. Semicolon
   exports preview the same way as comma ones.
4. **Create a booking.** Instead of importing bookings, pick the
   customer, tick the assets (each shows its daily rate and deposit,
   for example 25.00 a day with a 100.00 deposit), and give the start
   and return days in shop time. The return day is included in the
   booking and the hire is charged for the days between the two
   dates, as in the bookings import. The booking is confirmed
   straight away at the quoted amount and deposit the form reports;
   a clash with another booking, maintenance or a transfer is
   refused with its reason, nothing is booked, and what you typed
   stays on the form to correct.
5. **Check out, then take the return.** The confirmed booking appears
   under Reservations with its own forms: check out holding the
   100.00 deposit, move or cancel the booking while it is still
   confirmed, and record the return. Times are shop time, in the
   timezone from step 1, and the booking, checkout, due, return and
   invoice times on the page are shown in that timezone, labelled
   with its name: a checkout typed as 09:00 is shown back as 09:00
   shop time, and an invoice due at shop midnight shows that date,
   not the UTC evening before it.
   Returned on the morning of the 29th, the
   hire is on time and the invoice on the page totals **50.00**
   (2 days × 25.00, tax 0%).
6. **Take the payment and refund the deposit.** Pay 50.00 and refund
5. **Take the payment and refund the deposit.** The balances section
   also lists each customer with a form to edit their name, contact
   and credit limit (the code itself never changes) and a button to
   block or unblock them; blocking stops new bookings and checkouts
   without touching history, and saving an edit never unblocks
   anybody by itself. Pay 50.00 and refund
   the 100.00 deposit from the booking's forms; the balances table
   then shows zero owed and zero deposit still held. Part of a deposit
   can instead be kept against the balance by paying with method
   `deposit`: that part stops counting as still held and cannot also
   be refunded. Correcting such a payment makes it refundable again.
7. **Back up, and restore when you need to.** Give the backup a file
   path and back up. To restore, name the backup file and the file to
   restore to; restoring over an existing file needs the overwrite
   box ticked, so a restore never silently replaces a database.

## Concepts

**Codes.** Depots, categories, assets, customers and kits are named by short
codes you choose (`MAIN`, `DRILL-1`, `CUST-1`): letters, digits, dot, dash
and underscore, up to 64 characters, unique within their kind. Reservations
and rentals are numbered by the database.

**Depots and assets.** An asset lives at exactly one depot and belongs to
one category. It carries a daily rate, a deposit, a replacement value, an
optional serial, meter hours and an optional service interval in meter
hours. Asset status is `available`, `maintenance`, `retired` or `lost`;
retired is final, a lost asset can be found again (`lost` back to
`available`), and meter readings never go backwards. A deactivated depot
keeps its history but is hidden from the default depot list.

**Kits.** A kit bundles existing assets so they are booked as one unit.
Booking a kit expands to its member assets; naming the same asset twice in
one reservation — directly, through a kit, or through two kits — is refused
rather than quoted twice.

**Customers.** A customer has a contact string, a credit limit and a
blocked flag. A credit limit of 0 means no limit is enforced; a positive
limit is checked at checkout (see `docs/guide-billing.md`). Blocked
customers cannot confirm new bookings or check equipment out, but their
existing rentals and balances remain visible. A company customer can
apply for a trade account (`customer trade-apply CODE
--requested-limit 5000.00 --terms-days 30`); approving the application
(`customer trade-approve`) sets that customer's credit limit and records
the payment terms, and rejecting it (`customer trade-reject --reason
"..."`) records why. One application waits at a time per customer;
`customer trade-show` and `customer trade-list` show the record with
times in your timezone.

**Reservations.** A reservation starts as a `draft`: a quote with each
line's daily rate and deposit snapshotted, so later price changes never
rewrite it. Drafts hold nothing. `reservation confirm` is the moment of
commitment — it refuses double bookings, maintenance and transfer blocks,
assets that are not available, and blocked customers. A confirmed
reservation can be cancelled, expires if its window ends unfulfilled, and
becomes `fulfilled` at checkout. Hire time bills in whole days with a
two-hour grace on the last day: 26 hours is one day, 26 hours and a second
is two.

**Rentals and deposits.** Checkout turns a confirmed reservation into a
rental, charges the quoted amount immediately, and records any deposit
held. The due instant is the reservation's end. Returning late adds one
day's rate per late day after the same two-hour grace; damage and cleaning
amounts given at return become charges of those kinds. The deposit is
handed back with `rental refund-deposit` after return, never more than was
held; if you keep part of it against the balance, record that part as a
payment first (the billing guide walks through the arithmetic).

**Cash drawer.** At the end of the day, count the physical cash by
denomination and compare it with the day's recorded cash movements —
payments and deposits held in, refunds and deposit refunds out:

```sh
kitward --db kitward.db cash-drawer reconcile --date 2026-01-05 \
    --timezone Africa/Cairo --opening 50.00 \
    --count 100x2 --count 20x3 --count 0.25x4
```

The date is a calendar day in `--timezone` (your local timezone when
omitted), movements are taken by the instant they were recorded, and
the result shows expected, counted and the variance (counted minus
expected, so a shortage is negative; exit `1` when it is not zero).
Only rows whose method is `cash` are proven drawer cash. A blank method
— which is how a deposit held at checkout is recorded — is counted but
reported separately as method-unrecorded, never silently; card and
other methods, writeoffs and every `deposit`-method row (a deposit
kept against the balance and its custody twin) move no counter cash
and are totalled as excluded. A payment correction that releases
deposit kept against the balance makes that deposit refundable again
without cash crossing the counter, so only the rest of the correction
counts as cash out, and the released part is named in the result with
a warning. The command is read-only: it records nothing, and an
unreadable movement row — including a `created_at` that cannot be
read, so its day cannot be proved — is an error, not an empty drawer.
Part of a multi-asset rental can come back while the rest stays out:
`rental return-partial <id> --asset CODE [--asset CODE ...]` records each
returned line, charges late days at the returned lines' rates only, and
makes the returned lines' share of the held deposit refundable through
`rental refund-deposit` (proportional to the lines' deposits, or to their
daily rates when no line carries a deposit). The rental stays out until
its last line returns; `rental partial-returns <id>` lists what has come
back. Extending the rental afterwards prices and conflict-checks only
the lines still out, and a returned line can be booked again from its
return instant, even inside the original window. `--timezone
Africa/Cairo` (or your shop timezone setting) shows
return times in local time.

**Blocks on availability.** Scheduled or in-progress maintenance and
planned or in-transit transfers block confirmation for their window, as do
confirmed and fulfilled reservations. `availability --from ... --to ...`
lists assets that are free for a window, optionally at one depot.

## Exit codes

- `0` — answered or completed.
- `1` — negative or partial answer: not found, a booking conflict, an
  illegal state transition, a balance or credit limit that does not cover a
  charge, or an import where some rows failed (the good rows committed and
  every bad row is reported by number).
- `2` — unusable input or environment: bad values, unknown fields, an
  unreadable database or import file. Nothing was written.

Errors print a stable code, for example `error [credit_limit]: ...`, or the
same information as JSON on stderr when `--json` is given.

## Your data: ownership, backup, export

The database file is the business. Kitward creates it owner-only (`0600`),
keeps backups and restores at the same permissions, and never sends data
anywhere. Treat the file itself as the security boundary: anyone who can
read it can read customer names, contacts and balances. On Windows the
permission bits always read `0666`, so file permissions are not checked
there and `health` says so instead of reporting degraded.

```sh
kitward --db kitward.db backup /backups/kitward-2026-01-05.db
kitward restore /backups/kitward-2026-01-05.db kitward-restored.db
kitward --db kitward.db export customers --format csv --out customers.csv
```

Backup verifies the copy's integrity before reporting success and refuses
to overwrite an existing file unless you pass `--overwrite`; restore
validates the backup before writing anything. Test a restore after every
backup schedule change. Exports contain exactly the table you ask for —
review one before sharing it. The runbook (`docs/runbook.md`) covers
day-to-day operation in more detail.

## Architecture

Kitward is layered so each rule has exactly one home. The CLI
(`cli`, `cli_parser`, `cli_commands`, `render`) only parses arguments,
calls one domain function and formats the result; it contains no
business rules. The CLI layer also includes `cli_dispatch_registry`,
`cli_dispatch_ops`, `cli_dispatch_backoffice`, `cli_dispatch_report_core`
and `cli_dispatch_growth` for the
operational command groups, and `cli_parser_registry`, `cli_parser_ops`,
`cli_parser_growth`
and `cli_parser_reports` for their argument definitions, with
`cli_parser_support` holding the shared argument shapes those parsers
build from and `cli_dispatch_report_support` the paired report/`-rows`
dispatch mechanics (no business rules in either). Domain modules own
the rules: `registry`
(depots, categories, assets, kits) with `registry_places`, `customers` and
`customer_groups` with `customer_groups_membership`, `bookings` with
`booking_checks`, `booking_lifecycle`,
`selection`
and `blocks` (reservations, availability, clash checks), `quotes`,
`quotes_availability`,
`recurring` and `waitlist` with `waitlist_promotion`,
`waitlist_checks` and
`notifications` (pricing without writing,
series, the queue), `rentals`, `rentals_checks`, `rentals_availability`,
`extensions`, `extensions_conflicts`, `ledger` and
`ledger_rows` (checkout,
return, charges, payments, deposits), `deliveries` with
`deliveries_checks`, `deliveries_lifecycle`, `claims`, `claims_support`,
`claims_queries`,
`invoices`, `invoices_render`, `payment_plans`, `payment_plans_schedule`,
`payment_reminders`,
`payment_reminders_markers`, `payment_reminders_schedule`,
`discount_codes`, `discount_codes_usage`,
`discount_codes_definitions`,
`rate_cards`, `rate_cards_definitions`,
`seasonal_pricing`, `seasonal_calendar`,
`contract_rates` with `contract_records`,
`contract_rates_register`, and
`credit_control` (billing),
`maintenance`, `maintenance_support`, `spare_parts`, `trade_accounts`, `authorized_pickup`,
`service_plans`, `service_plans_support`, `inspections`, `transfers`,
`meter_log`,
`meter_log_checks`, `meter_log_usage` and
`maintenance_costs`, `maintenance_costs_support`,
`maintenance_forecast`,
`maintenance_forecast_support`,
`maintenance_scheduling`, `maintenance_scheduling_support` and `fuel_tracking`
(upkeep), `vendors`,
`procurement`, `procurement_checks`, `procurement_queries` and `receiving`
(buying fleet), `depreciation`, `asset_disposal`,
`asset_disposal_report` and
`asset_valuation_history` (fleet value), `stocktake`, `depot_capacity`, `depot_performance`
and `budget` (depot control), `budget_spend`, `labels` (paperwork),
`labels_support`, `labels_sheets`,
`asset_documents`,
`asset_documents_markers`, `asset_documents_compliance`, `accessories`,
`lost_property`,
`insurance`, `insurance_records`,
`asset_insurance_claims` with `insurance_claim_records`,
`price_history`, `price_history_markers`,
`warranty_claims`, `warranty_claims_markers`, `asset_photos` and
`asset_photos_markers`
(registers, sharing
`markers`), `shift_handover` (the live snapshot),
`shift_handover_sections`, `kit_availability`
(kit completeness), `route_planning` (delivery routes),
`notification_digest` (unread inbox), `customer_surveys`,
`customer_surveys_records`
(satisfaction), `customer_tiers` (loyalty),
`customer_tiers_definitions`, `customer_profitability` (ranking),
`customer_profitability_cohort`,
`deposit_aging` (custody), `deposit_aging_support`,
`depot_hours` with `depot_hours_schedule`,
`depot_hours_status`
(opening
hours), `asset_lifecycle` (timeline), `asset_reservations_calendar`
(month grid), `asset_replacement` (planning), `asset_replacement_scoring`,
`asset_utilization_trend` (weekly
use), `asset_utilization_trend_support`,
`asset_utilization_trend_cohort`, `asset_condition` (scoring),
`asset_condition_scoring`, `asset_condition_cohort`,
`booking_lead_time`, `booking_lead_time_support`,
`booking_lead_time_cohort`, `kit_pricing`,
`kit_pricing_support`, `kit_pricing_blockers`,
`operator_activity`, `operator_activity_breakdown`,
`asset_location_history`,
`revenue_by_category`, `revenue_by_category_support`,
`revenue_by_category_cohort`, `customer_churn`,
`customer_churn_entry`,
`asset_downtime`, `asset_downtime_attribution`,
`price_elasticity`, `price_elasticity_measure`,
`depot_transfer_suggestions`, `depot_transfer_suggestions_allocation`,
`cash_flow`, `cash_flow_support`, `cash_drawer` (end-of-day drawer count against recorded cash movements), `scan` (barcode checkout and return), `partial_returns` (returning some lines of a rental), `damage_waiver` (limited damage waiver), `consumables` (consumables sale), `cross_hire` (cross-hire from another supplier), `deposit_instalments` (deposit instalment plans), `deposit_balance` (the one deposit balance), `rental_swap` (asset swap mid-rental), `turnaround` (turnaround queue), `fuel_levels` (fuel level charge),
`asset_roi_ranking`, `asset_roi_ranking_scoring`, `seasonality`,
`seasonality_loading`, `customer_credit_score`,
`maintenance_backlog`, `maintenance_backlog_support`,
`maintenance_backlog_entries`,
`cli_dispatch_field`, `cli_parser_field`, `cli_parser_booking`,
`cli_dispatch_commerce`, `cli_dispatch_registers`,
`asset_location_data`, `asset_location_timeline`,
`asset_location_timeline_checks`, `elasticity_data`,
`transfer_suggestions_data`, `downtime_data`, `backlog_rollups`,
`credit_score_data`, `credit_score_allocation`, `credit_score_scoring`,
`occupancy_forecast`, `occupancy_forecast_cohort`,
`customer_lifetime`, `customer_lifetime_entry`,
`damage_analytics`, `damage_analytics_support`,
`damage_analytics_cohort`, `late_return_analytics`,
`late_return_analytics_support`,
`depot_benchmark`, `depot_benchmark_entry`,
`revenue_concentration`, `revenue_concentration_support`,
`asset_age_profile`, `asset_age_profile_support`,
`booking_cancellation`, `booking_cancellation_cohort`,
`booking_cancellation_support`, `kit_utilization`,
`kit_utilization_entry`, `kit_utilization_support`,
`payment_behaviour`,
`damage_data`, `occupancy_forecast_week`, `fuel_tracking_data`,
`fuel_tracking_hours`, `fuel_tracking_report`,
`cli_parser_system`, `late_return_analytics_data`,
`depot_benchmark_scoring`, `maintenance_costs_data`,
`customer_lifetime_data`, `booking_conflicts`, `disposal_records`,
`cli_dispatch_service_plans`, `cli_dispatch_report_analytics`,
`cli_dispatch_report_analytics2`,
`cli_dispatch_waitlist`, `customer_segments`,
`customer_segments_support`,
`asset_health_index`, `asset_health_index_components`,
`asset_health_index_cohort`,
`demand_patterns`, `demand_patterns_cohort`,
`demand_patterns_support`, `profit_waterfall`,
`profit_waterfall_data`, `profit_waterfall_support`,
`service_compliance`, `service_compliance_judging`,
`service_compliance_rollup`,
`payment_behaviour_data`, `payment_behaviour_support`,
`operator_commands`, `operator_report_commands`,
`operator_report_trend_commands`,
`price_optimization`, `price_optimization_entries`,
`customer_retention`, `customer_retention_curves`,
`fleet_mix`, `fleet_mix_support`, `working_capital`,
`working_capital_position`, `working_capital_support`,
`depot_efficiency`, `depot_efficiency_data`, `depot_efficiency_support`,
`rental_profitability`, `rental_profitability_cohort`,
`rental_profitability_entry`,
`asset_turnover`, `asset_turnover_support`, `asset_turnover_cohort`,
`customer_value_matrix`, `customer_value_matrix_history`,
`customer_value_matrix_support`, `customer_value_matrix_entry`,
`maintenance_roi`, `maintenance_roi_scoring`, `maintenance_roi_cohort`,
`booking_funnel`,
`booking_funnel_cohort`,
`capacity_planning`, `capacity_planning_support`,
`capacity_planning_loading`, `customer_acquisition`,
`customer_acquisition_cohort`, `customer_acquisition_support`,
`asset_reliability`, `asset_reliability_scoring`,
`asset_reliability_cohort`,
`revenue_quality`, `revenue_quality_cohort`,
`revenue_quality_support`, `depot_throughput`,
`depot_throughput_counts`, `depot_throughput_row`,
`demand_forecast`, `demand_forecast_model`, `demand_forecast_entry`,
`customer_profitability_trend`, `customer_profitability_trend_reading`,
`customer_profitability_trend_cohort`,
`customer_profitability_trend_entry`,
`asset_utilization_gap`, `asset_utilization_gap_support`,
`asset_utilization_gap_loading`,
`cash_conversion`, `cash_conversion_data`, `depot_load_balance`,
`depot_load_balance_scoring`, `depot_load_balance_cohort`,
`seasonal_demand`, `seasonal_demand_profile`,
`seasonal_demand_cohort`,
`customer_churn_risk`, `customer_churn_risk_history`,
`customer_churn_risk_scoring`, `asset_ageing`,
`asset_ageing_entries`,
`margin_analysis`, `margin_analysis_figures`,
`margin_analysis_segments`,
`price_realization`, `price_realization_figures`,
`price_realization_cohort`,
`customer_payment_risk`,
`customer_payment_risk_ledger`, `customer_payment_risk_scoring`,
`fleet_availability`,
`fleet_availability_blocks`,
`cost_structure`, `cost_structure_support`, `cost_structure_sections`,
`depot_growth`,
`depot_growth_data`, `depot_growth_support`,
`revenue_forecast_accuracy`,
`revenue_forecast_accuracy_scoring`,
`revenue_forecast_accuracy_cohort`,
`customer_concentration`, `customer_concentration_exposure`,
`customer_concentration_support`,
`customer_concentration_scoring`,
`maintenance_effectiveness`,
`maintenance_effectiveness_scoring`,
`maintenance_effectiveness_cohort`,
`booking_quality`, `booking_quality_cohort`, `depot_inventory`,
`depot_inventory_support`, `depot_inventory_positions`,
`discount_effectiveness`, `discount_effectiveness_scoring`,
`discount_effectiveness_cohort`,
`customer_service_quality`, `customer_service_quality_cohort`,
`customer_service_quality_scoring`,
`fleet_renewal`, `fleet_renewal_support`,
`working_capital_trend`, `working_capital_trend_support`,
`working_capital_trend_cohort`,
`depot_capacity_utilization`,
`depot_capacity_utilization_pools`, `depot_capacity_limits`,
`cli_parser_reports2`, `cli_parser_reports2_tail`,
`cli_parser_reports3`, `cli_parser_reports3_tail`,
`cli_parser_reports4`,
`asset_profitability_trend`, `asset_profitability_trend_cohort`,
`asset_profitability_trend_support`,
`customer_growth`, `depot_profitability`, `depot_profitability_data`, `kit_profitability`,
`kit_profitability_entries`, `kit_profitability_cohort`,
`category_profitability`, `category_profitability_cohort`,
`category_profitability_entry`, `revenue_growth`,
`asset_lifecycle_cost`, `asset_lifecycle_cost_entry`,
`asset_lifecycle_cost_cohort`,
`asset_lifecycle_events`, `customer_wallet`, `customer_wallet_cohort`,
`depot_staffing`, `depot_staffing_demand`, `depot_staffing_entry`,
`maintenance_budget`, `maintenance_budget_lines`,
`maintenance_budget_cohort`, `asset_utilization_trend2`,
`asset_utilization_trend2_reading`, `asset_utilization_trend2_cohort`,
`asset_utilization_trend2_entry`,
`customer_lifetime_trend`, `customer_lifetime_trend_cohort`,
`customer_lifetime_trend_support`,
`depot_revenue_trend`,
`depot_revenue_trend_cohort`, `depot_revenue_trend_support`,
`depot_revenue_trend_reading`,
`kit_utilization_trend`, `kit_utilization_trend_entry`,
`kit_utilization_trend_support`,
`category_demand_trend`,
`category_demand_trend_reading`, `category_demand_trend_cohort`,
`cli_dispatch_report_analytics3`, `asset_revenue_trend`,
`asset_revenue_trend_cohort`, `trend_support`,
`category_trend_support` (shared scaffolding for the per-category
monthly trend reports), `scoped_trend_support` (the same for the
customer, depot and kit trend reports),
`asset_revenue_trend_reading`,
`customer_revenue_trend`,
`depot_utilization_trend`,
`depot_utilization_trend_cohort`,
`kit_revenue_trend`, `kit_revenue_trend_reading`,
`kit_revenue_trend_cohort`, `category_revenue_trend`,
`category_revenue_trend_cohort`, `category_revenue_trend_support`,
`category_revenue_trend_reading`,
`asset_profit_trend`, `asset_profit_trend_cohort`,
`asset_profit_trend_reading`,
`customer_profit_trend`,
`customer_profit_trend_cohort`, `customer_profit_trend_support`,
`depot_profit_trend`, `depot_profit_trend_cohort`,
`depot_profit_trend_support`, `depot_profit_trend_reading`,
`kit_profit_trend`,
`kit_profit_trend_reading`, `kit_profit_trend_entry`,
`category_profit_trend`, `category_profit_trend_reading`,
`asset_demand_trend`, `asset_demand_trend_cohort`,
`customer_demand_trend`, `customer_demand_trend_cohort`,
`customer_demand_trend_entry`,
`depot_demand_trend`, `depot_demand_trend_reading`,
`depot_demand_trend_cohort`,
`kit_demand_trend`, `kit_demand_trend_reading`,
`kit_demand_trend_cohort`,
`category_utilization_trend`,
`category_utilization_trend_reading`,
`category_utilization_trend_cohort`,
`cli_dispatch_report_analytics4`,
`cli_dispatch_report_analytics5`,
`cli_dispatch_report_analytics5_tail`,
`cli_dispatch_report_analytics6`, `cli_dispatch_report_analytics7`,
`asset_booking_trend`,
`asset_booking_trend_cohort`, `asset_booking_trend_reading`,
`customer_booking_trend`, `customer_booking_trend_cohort`,
`customer_booking_trend_reading`,
`depot_booking_trend`,
`depot_booking_trend_reading`, `depot_booking_trend_cohort`,
`depot_booking_trend_entry`,
`kit_booking_trend`, `kit_booking_trend_reading`,
`kit_booking_trend_cohort`,
`category_booking_trend`, `category_booking_trend_cohort`,
`category_booking_trend_reading`, `category_booking_trend_entry`,
`asset_cancellation_trend`, `asset_cancellation_trend_cohort`,
`asset_cancellation_trend_reading`,
`customer_cancellation_trend`,
`customer_cancellation_trend_reading`,
`customer_cancellation_trend_entry`,
`depot_cancellation_trend`, `depot_cancellation_trend_cohort`,
`depot_cancellation_trend_entry`,
`kit_cancellation_trend`,
`kit_cancellation_trend_cohort`, `kit_cancellation_trend_entry`,
`category_cancellation_trend`,
`category_cancellation_trend_cohort`,
`asset_late_trend`,
`asset_late_trend_cohort`, `asset_late_trend_reading`,
`customer_late_trend`, `customer_late_trend_reading`,
`customer_late_trend_entry`, `depot_late_trend`,
`depot_late_trend_cohort`, `depot_late_trend_entry`,
`kit_late_trend`, `kit_late_trend_cohort`,
`kit_late_trend_entry`,
`category_late_trend`, `category_late_trend_cohort`,
`category_late_trend_entry`,
`asset_damage_trend`, `asset_damage_trend_reading`,
`asset_damage_trend_cohort`,
`customer_damage_trend`, `customer_damage_trend_cohort`,
`customer_damage_trend_entry`,
`depot_damage_trend`, `depot_damage_trend_cohort`,
`depot_damage_trend_entry`, `kit_damage_trend`,
`kit_damage_trend_cohort`, `kit_damage_trend_entry`,
`category_damage_trend`, `category_damage_trend_cohort`,
`category_damage_trend_entry`,
`asset_maintenance_trend`, `asset_maintenance_trend_cohort`,
`asset_maintenance_trend_reading`,
`depot_maintenance_trend`, `depot_maintenance_trend_reading`,
`customer_maintenance_trend`, `customer_maintenance_trend_cohort`,
`customer_maintenance_trend_entry`,
`kit_maintenance_trend`, `kit_maintenance_trend_cohort`,
`category_maintenance_trend`, `category_maintenance_trend_cohort`,
`asset_payment_trend`,
`asset_payment_trend_cohort`, `asset_payment_trend_reading`,
`customer_payment_trend`, `customer_payment_trend_cohort`,
`depot_payment_trend`,
`depot_payment_trend_cohort`, `category_payment_trend`,
`category_payment_trend_cohort`,
`kit_payment_trend`, `kit_payment_trend_cohort`, `asset_charge_trend`,
`asset_charge_trend_cohort`, `asset_charge_trend_reading`,
`customer_charge_trend`,
`customer_charge_trend_cohort`, `customer_charge_trend_reading`,
`kit_charge_trend`,
`kit_charge_trend_cohort`,
`depot_charge_trend`, `depot_charge_trend_cohort`,
`category_charge_trend`,
`category_charge_trend_cohort`, `depot_deposit_trend`,
`depot_deposit_trend_cohort`, `depot_deposit_trend_reading`,
`customer_deposit_trend`,
`customer_deposit_trend_cohort`, `customer_deposit_trend_reading`,
`asset_deposit_trend`,
`asset_deposit_trend_cohort`, `asset_deposit_trend_reading`,
`category_deposit_trend`,
`category_deposit_trend_cohort`,
`customer_balance_trend`, `customer_balance_trend_cohort`,
`kit_deposit_trend`,
`kit_deposit_trend_cohort`, `asset_balance_trend`, `asset_balance_trend_cohort`,
`asset_balance_trend_reading`,
`depot_balance_trend`, `depot_balance_trend_cohort`, `kit_balance_trend`,
`kit_balance_trend_cohort`,
`category_balance_trend`, `category_balance_trend_cohort`,
`asset_invoice_trend`,
`asset_invoice_trend_cohort`, `asset_invoice_trend_reading`,
`customer_invoice_trend`,
`customer_invoice_trend_cohort`,
`category_invoice_trend`, `category_invoice_trend_cohort`,
`depot_invoice_trend`, `depot_invoice_trend_cohort`,
`kit_invoice_trend`, `kit_invoice_trend_cohort`,
`customer_tax_trend`,
`customer_tax_trend_cohort`, `customer_tax_trend_reading`,
`asset_tax_trend`, `asset_tax_trend_cohort`,
`asset_tax_trend_reading`,
`category_tax_trend`, `category_tax_trend_cohort`, `depot_tax_trend`,
`depot_tax_trend_cohort`,
`kit_tax_trend`, `kit_tax_trend_cohort`, `customer_discount_trend`,
`customer_discount_trend_cohort`, `customer_discount_trend_reading`,
`depot_discount_trend`,
`depot_discount_trend_cohort`, `depot_discount_trend_reading`,
`asset_discount_trend`,
`asset_discount_trend_cohort`, `asset_discount_trend_reading`,
`category_discount_trend`, `category_discount_trend_cohort`,
`kit_discount_trend`,
`kit_discount_trend_cohort`, `asset_warranty_trend`,
`asset_warranty_trend_cohort`, `depot_warranty_trend`,
`kit_warranty_trend`, `kit_warranty_trend_cohort`,
`category_warranty_trend`, `asset_insurance_trend`,
`asset_insurance_trend_cohort`, `asset_insurance_trend_reading`,
`depot_insurance_trend`,
`depot_insurance_trend_cohort`,
`kit_insurance_trend`, `kit_insurance_trend_cohort`,
`quote_followup`, `quote_followup_checks`
with
`quote_matching` (quote conversion), `operators` (strict-mode roles),
`operators_access`,
`retention` (archive candidates and the notification purge), and
`reports`, `reports_support`, `reports_money`, `ledger_reports`,
`asset_reports`, `asset_report_support` (the building blocks the
per-asset reports genuinely share), `asset_transfers_report`,
`asset_transfers_report_sections`, `calendar_report`,
`calendar_report_holds`,
`tax_reports`, `forecast` and `revenue_forecast`
(read-only aggregations). The counter screen is `webui` (a local
127.0.0.1-only server dispatching every form to the same domain
services as the CLI, owning the explicit shop setup) with
`webui_pages` rendering the one-page rental day and writing nothing
itself. `doctor`, `observability`,
`observability_render`, `observability_errors`, `secrets` and
`health_metrics` with `health_metrics_checks` cover health,
metrics, structured logging and error tracking; `transfer_io`,
`importing`, `importing_parse`, `importing_fields`, `bookings_import`
and `backup` move data in
and out. Underneath, the pure
rules (`pricing`, `money`, `timeparse`, `validation`, `errors`) have no
database access,
and `store` with `schema_migrations` owns the SQLite file: append-only
migrations, one transaction
per multi-row write, owner-only permissions (the file is created
0600 by `private_file` before SQLite writes into it) and the audit log.
`docs/architecture.md` describes the layering and invariants in full.

## Documentation

- `docs/commands.md` — every command and flag.
- `docs/guide-operations.md` — a day in the depot, command by command.
- `docs/guide-reports.md` — how the reports reconcile at month end.
- `docs/guide-billing.md` — how pricing, deposits, credit limits and
  balances work, with a worked example.
- `docs/architecture.md` — layering, transactions and the data model.
- `docs/runbook.md` — backup, restore and day-to-day operation.
- `docs/security.md` — threat model, secret management (including the
  mounted-secret DSN file), strict operators, dependency auditing and
  what to do if you suspect a compromise.
- `SECURITY.md` — what the audit actor does and does not guarantee.

## Development

Install the locked development environment exactly as CI does, so the
versions you test with are the versions that were audited:

```sh
python -m pip install "uv==0.14.0"
uv sync --locked --extra dev
uv run pytest --cov=kitward --cov-fail-under=90
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pip-audit
```

CI (`.github/workflows/ci.yml`) runs those gates on every push and
pull request — lint, format, the duplication ceiling, strict type
checking and the dependency audit on Linux, the test suite with its
coverage floor across Linux, macOS and Windows on Python 3.10–3.12 —
and additionally builds the sdist and wheel, installs the wheel into
a clean environment, and smoke-tests the installed `kitward` command
(`--version`, `init`, `health`). CI publishes and deploys nothing:
Kitward is a local tool, and the image and package are built by
whoever operates it (see Install and Docker above).

See `CONTRIBUTING.md` for the rules of the codebase (integer cents, aware
UTC times, one transaction and audit row per mutation, typed errors).

## Licence

Kitward is proprietary software, as declared in `pyproject.toml`. It may be
used only under a licence from its owner; no open-source licence is granted
by this repository.

## Not connected

Measured on 2026-12-29 by static import reachability: of the 654 modules in `src/kitward/`, 34 are reached transitively from the screen (`webui`, `webui_pages`) and from the modules the full working day above calls (`store`, `registry`, `registry_places`, `importing`, `bookings_import`, `rentals`, `invoices`, `ledger`, `reports`, `backup`). The other 620 modules are not connected to either: they are listed here, grouped by prefix, so the gap is on the record. Modules that call these roots (such as the command dispatcher) are not counted as reached by them. Nothing was deleted to make this list shorter; connecting or removing a module is a separate, deliberate change, after which this appendix should be re-measured.

<details>
<summary><code>asset</code> — 106 modules</summary>

- `accessories`
- `asset_age_profile`
- `asset_age_profile_support`
- `asset_ageing`
- `asset_ageing_entries`
- `asset_balance_trend`
- `asset_balance_trend_cohort`
- `asset_balance_trend_reading`
- `asset_booking_trend`
- `asset_booking_trend_cohort`
- `asset_booking_trend_reading`
- `asset_cancellation_trend`
- `asset_cancellation_trend_cohort`
- `asset_cancellation_trend_reading`
- `asset_charge_trend`
- `asset_charge_trend_cohort`
- `asset_charge_trend_reading`
- `asset_condition`
- `asset_condition_cohort`
- `asset_condition_scoring`
- `asset_damage_trend`
- `asset_damage_trend_cohort`
- `asset_damage_trend_reading`
- `asset_demand_trend`
- `asset_demand_trend_cohort`
- `asset_deposit_trend`
- `asset_deposit_trend_cohort`
- `asset_deposit_trend_reading`
- `asset_discount_trend`
- `asset_discount_trend_cohort`
- `asset_discount_trend_reading`
- `asset_disposal`
- `asset_disposal_report`
- `asset_documents`
- `asset_documents_compliance`
- `asset_documents_markers`
- `asset_downtime`
- `asset_downtime_attribution`
- `asset_health_index`
- `asset_health_index_cohort`
- `asset_health_index_components`
- `asset_insurance_claims`
- `asset_insurance_trend`
- `asset_insurance_trend_cohort`
- `asset_insurance_trend_reading`
- `asset_invoice_trend`
- `asset_invoice_trend_cohort`
- `asset_invoice_trend_reading`
- `asset_late_trend`
- `asset_late_trend_cohort`
- `asset_late_trend_reading`
- `asset_lifecycle`
- `asset_lifecycle_cost`
- `asset_lifecycle_cost_cohort`
- `asset_lifecycle_cost_entry`
- `asset_lifecycle_events`
- `asset_location_data`
- `asset_location_history`
- `asset_location_timeline`
- `asset_location_timeline_checks`
- `asset_maintenance_trend`
- `asset_maintenance_trend_cohort`
- `asset_maintenance_trend_reading`
- `asset_payment_trend`
- `asset_payment_trend_cohort`
- `asset_payment_trend_reading`
- `asset_photos`
- `asset_photos_markers`
- `asset_profit_trend`
- `asset_profit_trend_cohort`
- `asset_profit_trend_reading`
- `asset_profitability_trend`
- `asset_profitability_trend_cohort`
- `asset_profitability_trend_support`
- `asset_reliability`
- `asset_reliability_cohort`
- `asset_reliability_scoring`
- `asset_replacement`
- `asset_replacement_scoring`
- `asset_reports`
- `asset_reservations_calendar`
- `asset_revenue_trend`
- `asset_revenue_trend_cohort`
- `asset_revenue_trend_reading`
- `asset_roi_ranking`
- `asset_roi_ranking_scoring`
- `asset_tax_trend`
- `asset_tax_trend_cohort`
- `asset_tax_trend_reading`
- `asset_transfers_report`
- `asset_transfers_report_sections`
- `asset_turnover`
- `asset_turnover_cohort`
- `asset_turnover_support`
- `asset_utilization_gap`
- `asset_utilization_gap_loading`
- `asset_utilization_gap_support`
- `asset_utilization_trend`
- `asset_utilization_trend2`
- `asset_utilization_trend2_cohort`
- `asset_utilization_trend2_entry`
- `asset_utilization_trend2_reading`
- `asset_utilization_trend_cohort`
- `asset_utilization_trend_support`
- `asset_valuation_history`
- `asset_warranty_trend`
- `asset_warranty_trend_cohort`

</details>

<details>
<summary><code>backlog</code> — 1 modules</summary>

- `backlog_rollups`

</details>

<details>
<summary><code>blocks</code> — 1 modules</summary>

- `blocks`

</details>

<details>
<summary><code>booking</code> — 10 modules</summary>

- `booking_cancellation`
- `booking_cancellation_cohort`
- `booking_cancellation_support`
- `booking_funnel`
- `booking_funnel_cohort`
- `booking_lead_time`
- `booking_lead_time_cohort`
- `booking_lead_time_support`
- `booking_quality`
- `booking_quality_cohort`

</details>

<details>
<summary><code>budget</code> — 2 modules</summary>

- `budget`
- `budget_spend`

</details>

<details>
<summary><code>calendar</code> — 2 modules</summary>

- `calendar_report`
- `calendar_report_holds`

</details>

<details>
<summary><code>capacity</code> — 3 modules</summary>

- `capacity_planning`
- `capacity_planning_loading`
- `capacity_planning_support`

</details>

<details>
<summary><code>cash</code> — 4 modules</summary>

- `cash_conversion`
- `cash_conversion_data`
- `cash_flow`
- `cash_flow_support`

</details>

<details>
<summary><code>category</code> — 44 modules</summary>

- `category_balance_trend`
- `category_balance_trend_cohort`
- `category_booking_trend`
- `category_booking_trend_cohort`
- `category_booking_trend_entry`
- `category_booking_trend_reading`
- `category_cancellation_trend`
- `category_cancellation_trend_cohort`
- `category_charge_trend`
- `category_charge_trend_cohort`
- `category_damage_trend`
- `category_damage_trend_cohort`
- `category_damage_trend_entry`
- `category_demand_trend`
- `category_demand_trend_cohort`
- `category_demand_trend_reading`
- `category_deposit_trend`
- `category_deposit_trend_cohort`
- `category_discount_trend`
- `category_discount_trend_cohort`
- `category_invoice_trend`
- `category_invoice_trend_cohort`
- `category_late_trend`
- `category_late_trend_cohort`
- `category_late_trend_entry`
- `category_maintenance_trend`
- `category_maintenance_trend_cohort`
- `category_payment_trend`
- `category_payment_trend_cohort`
- `category_profit_trend`
- `category_profit_trend_reading`
- `category_profitability`
- `category_profitability_cohort`
- `category_profitability_entry`
- `category_revenue_trend`
- `category_revenue_trend_cohort`
- `category_revenue_trend_reading`
- `category_revenue_trend_support`
- `category_tax_trend`
- `category_tax_trend_cohort`
- `category_utilization_trend`
- `category_utilization_trend_cohort`
- `category_utilization_trend_reading`
- `category_warranty_trend`

</details>

<details>
<summary><code>claims</code> — 3 modules</summary>

- `claims`
- `claims_queries`
- `claims_support`

</details>

<details>
<summary><code>cli</code> — 33 modules</summary>

- `cli`
- `cli_commands`
- `cli_dispatch_backoffice`
- `cli_dispatch_commerce`
- `cli_dispatch_field`
- `cli_dispatch_growth`
- `cli_dispatch_ops`
- `cli_dispatch_registers`
- `cli_dispatch_registry`
- `cli_dispatch_report_analytics`
- `cli_dispatch_report_analytics2`
- `cli_dispatch_report_analytics3`
- `cli_dispatch_report_analytics4`
- `cli_dispatch_report_analytics5`
- `cli_dispatch_report_analytics5_tail`
- `cli_dispatch_report_analytics6`
- `cli_dispatch_report_analytics7`
- `cli_dispatch_report_core`
- `cli_dispatch_service_plans`
- `cli_dispatch_waitlist`
- `cli_parser`
- `cli_parser_booking`
- `cli_parser_field`
- `cli_parser_growth`
- `cli_parser_ops`
- `cli_parser_registry`
- `cli_parser_reports`
- `cli_parser_reports2`
- `cli_parser_reports2_tail`
- `cli_parser_reports3`
- `cli_parser_reports3_tail`
- `cli_parser_reports4`
- `cli_parser_system`

</details>

<details>
<summary><code>contract</code> — 3 modules</summary>

- `contract_rates`
- `contract_rates_register`
- `contract_records`

</details>

<details>
<summary><code>cost</code> — 3 modules</summary>

- `cost_structure`
- `cost_structure_sections`
- `cost_structure_support`

</details>

<details>
<summary><code>credit</code> — 4 modules</summary>

- `credit_control`
- `credit_score_allocation`
- `credit_score_data`
- `credit_score_scoring`

</details>

<details>
<summary><code>customer</code> — 88 modules</summary>

- `customer_acquisition`
- `customer_acquisition_cohort`
- `customer_acquisition_support`
- `customer_balance_trend`
- `customer_balance_trend_cohort`
- `customer_booking_trend`
- `customer_booking_trend_cohort`
- `customer_booking_trend_reading`
- `customer_cancellation_trend`
- `customer_cancellation_trend_entry`
- `customer_cancellation_trend_reading`
- `customer_charge_trend`
- `customer_charge_trend_cohort`
- `customer_charge_trend_reading`
- `customer_churn`
- `customer_churn_entry`
- `customer_churn_risk`
- `customer_churn_risk_history`
- `customer_churn_risk_scoring`
- `customer_concentration`
- `customer_concentration_exposure`
- `customer_concentration_scoring`
- `customer_concentration_support`
- `customer_credit_score`
- `customer_damage_trend`
- `customer_damage_trend_cohort`
- `customer_damage_trend_entry`
- `customer_demand_trend`
- `customer_demand_trend_cohort`
- `customer_demand_trend_entry`
- `customer_deposit_trend`
- `customer_deposit_trend_cohort`
- `customer_deposit_trend_reading`
- `customer_discount_trend`
- `customer_discount_trend_cohort`
- `customer_discount_trend_reading`
- `customer_groups`
- `customer_groups_membership`
- `customer_growth`
- `customer_invoice_trend`
- `customer_invoice_trend_cohort`
- `customer_late_trend`
- `customer_late_trend_entry`
- `customer_late_trend_reading`
- `customer_lifetime`
- `customer_lifetime_data`
- `customer_lifetime_entry`
- `customer_lifetime_trend`
- `customer_lifetime_trend_cohort`
- `customer_lifetime_trend_support`
- `customer_maintenance_trend`
- `customer_maintenance_trend_cohort`
- `customer_maintenance_trend_entry`
- `customer_payment_risk`
- `customer_payment_risk_ledger`
- `customer_payment_risk_scoring`
- `customer_payment_trend`
- `customer_payment_trend_cohort`
- `customer_profit_trend`
- `customer_profit_trend_cohort`
- `customer_profit_trend_support`
- `customer_profitability`
- `customer_profitability_cohort`
- `customer_profitability_trend`
- `customer_profitability_trend_cohort`
- `customer_profitability_trend_entry`
- `customer_profitability_trend_reading`
- `customer_retention`
- `customer_retention_curves`
- `customer_revenue_trend`
- `customer_segments`
- `customer_segments_support`
- `customer_service_quality`
- `customer_service_quality_cohort`
- `customer_service_quality_scoring`
- `customer_surveys`
- `customer_surveys_records`
- `customer_tax_trend`
- `customer_tax_trend_cohort`
- `customer_tax_trend_reading`
- `customer_tiers`
- `customer_tiers_definitions`
- `customer_value_matrix`
- `customer_value_matrix_entry`
- `customer_value_matrix_history`
- `customer_value_matrix_support`
- `customer_wallet`
- `customer_wallet_cohort`

</details>

<details>
<summary><code>customers</code> — 1 modules</summary>

- `customers`

</details>

<details>
<summary><code>damage</code> — 4 modules</summary>

- `damage_analytics`
- `damage_analytics_cohort`
- `damage_analytics_support`
- `damage_data`

</details>

<details>
<summary><code>deliveries</code> — 3 modules</summary>

- `deliveries`
- `deliveries_checks`
- `deliveries_lifecycle`

</details>

<details>
<summary><code>demand</code> — 6 modules</summary>

- `demand_forecast`
- `demand_forecast_entry`
- `demand_forecast_model`
- `demand_patterns`
- `demand_patterns_cohort`
- `demand_patterns_support`

</details>

<details>
<summary><code>deposit</code> — 3 modules</summary>

- `deposit_aging`
- `deposit_aging_support`
- `deposit_balance`
- `deposit_instalments`

</details>

<details>
<summary><code>depot</code> — 81 modules</summary>

- `depot_balance_trend`
- `depot_balance_trend_cohort`
- `depot_benchmark`
- `depot_benchmark_entry`
- `depot_benchmark_scoring`
- `depot_booking_trend`
- `depot_booking_trend_cohort`
- `depot_booking_trend_entry`
- `depot_booking_trend_reading`
- `depot_cancellation_trend`
- `depot_cancellation_trend_cohort`
- `depot_cancellation_trend_entry`
- `depot_capacity`
- `depot_capacity_limits`
- `depot_capacity_utilization`
- `depot_capacity_utilization_pools`
- `depot_charge_trend`
- `depot_charge_trend_cohort`
- `depot_damage_trend`
- `depot_damage_trend_cohort`
- `depot_damage_trend_entry`
- `depot_demand_trend`
- `depot_demand_trend_cohort`
- `depot_demand_trend_reading`
- `depot_deposit_trend`
- `depot_deposit_trend_cohort`
- `depot_deposit_trend_reading`
- `depot_discount_trend`
- `depot_discount_trend_cohort`
- `depot_discount_trend_reading`
- `depot_efficiency`
- `depot_efficiency_data`
- `depot_efficiency_support`
- `depot_growth`
- `depot_growth_data`
- `depot_growth_support`
- `depot_hours`
- `depot_hours_schedule`
- `depot_hours_status`
- `depot_insurance_trend`
- `depot_insurance_trend_cohort`
- `depot_inventory`
- `depot_inventory_positions`
- `depot_inventory_support`
- `depot_invoice_trend`
- `depot_invoice_trend_cohort`
- `depot_late_trend`
- `depot_late_trend_cohort`
- `depot_late_trend_entry`
- `depot_load_balance`
- `depot_load_balance_cohort`
- `depot_load_balance_scoring`
- `depot_maintenance_trend`
- `depot_maintenance_trend_reading`
- `depot_payment_trend`
- `depot_payment_trend_cohort`
- `depot_performance`
- `depot_profit_trend`
- `depot_profit_trend_cohort`
- `depot_profit_trend_reading`
- `depot_profit_trend_support`
- `depot_profitability`
- `depot_profitability_data`
- `depot_revenue_trend`
- `depot_revenue_trend_cohort`
- `depot_revenue_trend_reading`
- `depot_revenue_trend_support`
- `depot_staffing`
- `depot_staffing_demand`
- `depot_staffing_entry`
- `depot_tax_trend`
- `depot_tax_trend_cohort`
- `depot_throughput`
- `depot_throughput_counts`
- `depot_throughput_row`
- `depot_transfer_suggestions`
- `depot_transfer_suggestions_allocation`
- `depot_utilization_trend`
- `depot_utilization_trend_cohort`
- `depot_warranty_trend`

</details>

<details>
<summary><code>depreciation</code> — 1 modules</summary>

- `depreciation`

</details>

<details>
<summary><code>discount</code> — 6 modules</summary>

- `discount_codes`
- `discount_codes_definitions`
- `discount_codes_usage`
- `discount_effectiveness`
- `discount_effectiveness_cohort`
- `discount_effectiveness_scoring`

</details>

<details>
<summary><code>disposal</code> — 1 modules</summary>

- `disposal_records`

</details>

<details>
<summary><code>doctor</code> — 1 modules</summary>

- `doctor`

</details>

<details>
<summary><code>downtime</code> — 1 modules</summary>

- `downtime_data`

</details>

<details>
<summary><code>elasticity</code> — 1 modules</summary>

- `elasticity_data`

</details>

<details>
<summary><code>extensions</code> — 2 modules</summary>

- `extensions`
- `extensions_conflicts`

</details>

<details>
<summary><code>fleet</code> — 6 modules</summary>

- `fleet_availability`
- `fleet_availability_blocks`
- `fleet_mix`
- `fleet_mix_support`
- `fleet_renewal`
- `fleet_renewal_support`

</details>

<details>
<summary><code>forecast</code> — 1 modules</summary>

- `forecast`

</details>

<details>
<summary><code>fuel</code> — 4 modules</summary>

- `fuel_tracking`
- `fuel_tracking_data`
- `fuel_tracking_hours`
- `fuel_tracking_report`

</details>

<details>
<summary><code>health</code> — 2 modules</summary>

- `health_metrics`
- `health_metrics_checks`

</details>

<details>
<summary><code>inspections</code> — 1 modules</summary>

- `inspections`

</details>

<details>
<summary><code>insurance</code> — 3 modules</summary>

- `insurance`
- `insurance_claim_records`
- `insurance_records`

</details>

<details>
<summary><code>kit</code> — 54 modules</summary>

- `kit_availability`
- `kit_balance_trend`
- `kit_balance_trend_cohort`
- `kit_booking_trend`
- `kit_booking_trend_cohort`
- `kit_booking_trend_reading`
- `kit_cancellation_trend`
- `kit_cancellation_trend_cohort`
- `kit_cancellation_trend_entry`
- `kit_charge_trend`
- `kit_charge_trend_cohort`
- `kit_damage_trend`
- `kit_damage_trend_cohort`
- `kit_damage_trend_entry`
- `kit_demand_trend`
- `kit_demand_trend_cohort`
- `kit_demand_trend_reading`
- `kit_deposit_trend`
- `kit_deposit_trend_cohort`
- `kit_discount_trend`
- `kit_discount_trend_cohort`
- `kit_insurance_trend`
- `kit_insurance_trend_cohort`
- `kit_invoice_trend`
- `kit_invoice_trend_cohort`
- `kit_late_trend`
- `kit_late_trend_cohort`
- `kit_late_trend_entry`
- `kit_maintenance_trend`
- `kit_maintenance_trend_cohort`
- `kit_payment_trend`
- `kit_payment_trend_cohort`
- `kit_pricing`
- `kit_pricing_blockers`
- `kit_pricing_support`
- `kit_profit_trend`
- `kit_profit_trend_entry`
- `kit_profit_trend_reading`
- `kit_profitability`
- `kit_profitability_cohort`
- `kit_profitability_entries`
- `kit_revenue_trend`
- `kit_revenue_trend_cohort`
- `kit_revenue_trend_reading`
- `kit_tax_trend`
- `kit_tax_trend_cohort`
- `kit_utilization`
- `kit_utilization_entry`
- `kit_utilization_support`
- `kit_utilization_trend`
- `kit_utilization_trend_entry`
- `kit_utilization_trend_support`
- `kit_warranty_trend`
- `kit_warranty_trend_cohort`

</details>

<details>
<summary><code>labels</code> — 3 modules</summary>

- `labels`
- `labels_sheets`
- `labels_support`

</details>

<details>
<summary><code>late</code> — 3 modules</summary>

- `late_return_analytics`
- `late_return_analytics_data`
- `late_return_analytics_support`

</details>

<details>
<summary><code>ledger</code> — 1 modules</summary>

- `ledger_reports`

</details>

<details>
<summary><code>lost</code> — 1 modules</summary>

- `lost_property`

</details>

<details>
<summary><code>maintenance</code> — 21 modules</summary>

- `maintenance`
- `maintenance_backlog`
- `maintenance_backlog_entries`
- `maintenance_backlog_support`
- `maintenance_budget`
- `maintenance_budget_cohort`
- `maintenance_budget_lines`
- `maintenance_costs`
- `maintenance_costs_data`
- `maintenance_costs_support`
- `maintenance_effectiveness`
- `maintenance_effectiveness_cohort`
- `maintenance_effectiveness_scoring`
- `maintenance_forecast`
- `maintenance_forecast_support`
- `maintenance_roi`
- `maintenance_roi_cohort`
- `maintenance_roi_scoring`
- `maintenance_scheduling`
- `maintenance_scheduling_support`
- `maintenance_support`

</details>

<details>
<summary><code>margin</code> — 3 modules</summary>

- `margin_analysis`
- `margin_analysis_figures`
- `margin_analysis_segments`

</details>

<details>
<summary><code>meter</code> — 3 modules</summary>

- `meter_log`
- `meter_log_checks`
- `meter_log_usage`

</details>

<details>
<summary><code>notification</code> — 1 modules</summary>

- `notification_digest`

</details>

<details>
<summary><code>notifications</code> — 1 modules</summary>

- `notifications`

</details>

<details>
<summary><code>observability</code> — 3 modules</summary>

- `observability`
- `observability_errors`
- `observability_render`

</details>

<details>
<summary><code>occupancy</code> — 3 modules</summary>

- `occupancy_forecast`
- `occupancy_forecast_cohort`
- `occupancy_forecast_week`

</details>

<details>
<summary><code>operator</code> — 5 modules</summary>

- `operator_activity`
- `operator_activity_breakdown`
- `operator_commands`
- `operator_report_commands`
- `operator_report_trend_commands`

</details>

<details>
<summary><code>operators</code> — 2 modules</summary>

- `operators`
- `operators_access`

</details>

<details>
<summary><code>payment</code> — 8 modules</summary>

- `payment_behaviour`
- `payment_behaviour_data`
- `payment_behaviour_support`
- `payment_plans`
- `payment_plans_schedule`
- `payment_reminders`
- `payment_reminders_markers`
- `payment_reminders_schedule`

</details>

<details>
<summary><code>price</code> — 9 modules</summary>

- `price_elasticity`
- `price_elasticity_measure`
- `price_history`
- `price_history_markers`
- `price_optimization`
- `price_optimization_entries`
- `price_realization`
- `price_realization_cohort`
- `price_realization_figures`

</details>

<details>
<summary><code>procurement</code> — 3 modules</summary>

- `procurement`
- `procurement_checks`
- `procurement_queries`

</details>

<details>
<summary><code>profit</code> — 3 modules</summary>

- `profit_waterfall`
- `profit_waterfall_data`
- `profit_waterfall_support`

</details>

<details>
<summary><code>quote</code> — 3 modules</summary>

- `quote_followup`
- `quote_followup_checks`
- `quote_matching`

</details>

<details>
<summary><code>quotes</code> — 2 modules</summary>

- `quotes`
- `quotes_availability`

</details>

<details>
<summary><code>rate</code> — 2 modules</summary>

- `rate_cards`
- `rate_cards_definitions`

</details>

<details>
<summary><code>receiving</code> — 1 modules</summary>

- `receiving`

</details>

<details>
<summary><code>recurring</code> — 1 modules</summary>

- `recurring`

</details>

<details>
<summary><code>render</code> — 1 modules</summary>

- `render`

</details>

<details>
<summary><code>rental</code> — 3 modules</summary>

- `rental_profitability`
- `rental_profitability_cohort`
- `rental_profitability_entry`

</details>

<details>
<summary><code>retention</code> — 1 modules</summary>

- `retention`

</details>

<details>
<summary><code>revenue</code> — 13 modules</summary>

- `revenue_by_category`
- `revenue_by_category_cohort`
- `revenue_by_category_support`
- `revenue_concentration`
- `revenue_concentration_support`
- `revenue_forecast`
- `revenue_forecast_accuracy`
- `revenue_forecast_accuracy_cohort`
- `revenue_forecast_accuracy_scoring`
- `revenue_growth`
- `revenue_quality`
- `revenue_quality_cohort`
- `revenue_quality_support`

</details>

<details>
<summary><code>route</code> — 1 modules</summary>

- `route_planning`

</details>

<details>
<summary><code>seasonal</code> — 5 modules</summary>

- `seasonal_calendar`
- `seasonal_demand`
- `seasonal_demand_cohort`
- `seasonal_demand_profile`
- `seasonal_pricing`

</details>

<details>
<summary><code>seasonality</code> — 2 modules</summary>

- `seasonality`
- `seasonality_loading`

</details>

<details>
<summary><code>secrets</code> — 1 modules</summary>

- `secrets`

</details>

<details>
<summary><code>service</code> — 5 modules</summary>

- `service_compliance`
- `service_compliance_judging`
- `service_compliance_rollup`
- `service_plans`
- `service_plans_support`

</details>

<details>
<summary><code>shift</code> — 2 modules</summary>

- `shift_handover`
- `shift_handover_sections`

</details>

<details>
<summary><code>stocktake</code> — 1 modules</summary>

- `stocktake`

</details>

<details>
<summary><code>tax</code> — 1 modules</summary>

- `tax_reports`

</details>

<details>
<summary><code>transfer</code> — 1 modules</summary>

- `transfer_suggestions_data`

</details>

<details>
<summary><code>transfers</code> — 1 modules</summary>

- `transfers`

</details>

<details>
<summary><code>trend</code> — 1 modules</summary>

- `trend_support`

</details>

<details>
<summary><code>vendors</code> — 1 modules</summary>

- `vendors`

</details>

<details>
<summary><code>waitlist</code> — 3 modules</summary>

- `waitlist`
- `waitlist_checks`
- `waitlist_promotion`

</details>

<details>
<summary><code>warranty</code> — 2 modules</summary>

- `warranty_claims`
- `warranty_claims_markers`

</details>

<details>
<summary><code>working</code> — 6 modules</summary>

- `working_capital`
- `working_capital_position`
- `working_capital_support`
- `working_capital_trend`
- `working_capital_trend_cohort`
- `working_capital_trend_support`

</details>
