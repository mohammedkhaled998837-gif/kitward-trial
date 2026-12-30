# A day in the depot

This guide walks through one working day at a rental depot using Kitward
commands exactly as you would type them. It assumes a database at
`kitward.db` with depots, assets and customers already registered (the
README quick start and the `examples/` imports show how to get there), and
that you attribute your work with `--actor sam` so the audit trail says who
did what. Replace `sam` with your own name; the examples keep
`--db kitward.db` explicit so they work from any directory.

Times in the examples carry a `Z` offset (UTC). If your depot works in
another timezone, write the offset instead — `2026-01-05T11:00:00+02:00` is
the same instant as `2026-01-05T09:00:00Z` — and Kitward stores it in UTC.
Naive times without an offset are refused.

## Morning checks

Start with what should have come back, what needs servicing, and who owes
money:

```sh
kitward --db kitward.db doctor
kitward --db kitward.db report overdue
kitward --db kitward.db rental list --status out
kitward --db kitward.db maintenance due
kitward --db kitward.db report balances --outstanding
kitward --db kitward.db reservation list --status confirmed
kitward --db kitward.db --actor sam waitlist promote
kitward --db kitward.db notification digest
```

- `doctor` is the one-command version of this list: a read-only sweep
  that counts overdue rentals, maintenance due, balances over credit
  limits, blocked customers holding future bookings, waitlist entries a
  promotion sweep would offer now, deposits still held on returned
  rentals, stale delivery jobs and database integrity, each with a few
  sample ids to start from. It changes nothing, and exits 1 when any
  check warns — so a script can page you only on the mornings that need
  it. `health` is the narrower question of whether the database itself
  can be trusted, and `metrics` is the fleet-and-money totals snapshot.

- `report overdue` lists rentals still out past their due instant, oldest
  due first, with whole days overdue (a rental due an hour ago shows 0 days
  rather than being hidden). These are your phone calls for the morning.
- `rental list --status out` is everything currently with customers,
  including rentals not yet due, so you know what the yard should and
  should not contain.
- `maintenance due` lists assets whose meter hours since last service have
  reached their service interval, most overdue first. Book the work before
  someone books the asset (see "Maintenance" below).
- `report balances --outstanding` shows only customers who owe money, with
  charges, settlements, balance and deposit still held. A customer with a
  large balance and a small deposit is a conversation to have before their
  next checkout, not at it.
- `reservation list --status confirmed` is today's expected pickups and the
  days ahead. Cross-check it against the yard: an asset promised for 09:00
  that is still out on an overdue rental needs a call now, not at 09:00.

Clear out bookings whose window has ended without a checkout, so drafts and
no-shows stop cluttering the lists:

```sh
kitward --db kitward.db --actor sam reservation expire
```

`reservation expire` marks draft and confirmed reservations whose window
has ended as `expired` and reports how many. It never touches fulfilled or
cancelled reservations.

`notification digest` groups everything unread by customer and kind —
waitlist offers, expiries and the like — and exits 1 while anything is
unread, so the morning script can insist the queue was looked at.
`notification digest-text` prints the same digest for a noticeboard, and
`notification mark-read ID...` clears a batch in one transaction,
refusing the whole batch if any id is unknown.

## Taking a booking

Check what is actually free for the window first, then quote, then commit:

```sh
kitward --db kitward.db availability \
    --from 2026-01-05T09:00:00Z --to 2026-01-07T09:00:00Z --depot MAIN
kitward --db kitward.db customer show CUST-1
kitward --db kitward.db customer balance CUST-1
kitward --db kitward.db --actor sam reservation create --customer CUST-1 \
    --from 2026-01-05T09:00:00Z --to 2026-01-07T09:00:00Z \
    --asset DRILL-1 --note "Site cabin job, collect after 09:00"
kitward --db kitward.db reservation show 12
kitward --db kitward.db --actor sam reservation confirm 12
```

(Reservation numbers are assigned by the database; `12` stands for whatever
number `reservation create` printed.)

Creating a reservation makes a **draft**: a quote with each asset's daily
rate and deposit snapshotted onto its lines. A draft holds nothing — another
customer can still book the same asset for the same window. Confirming is
the commitment, and it is where Kitward protects you: confirmation refuses,
with exit code 1 and an error naming the asset and the clashing record, if

- another confirmed or fulfilled reservation overlaps the window,
- a scheduled or in-progress maintenance order covers it,
- a planned or in-transit transfer moves the asset during it,
- the asset is not `available` (in maintenance, retired or lost), or
- the customer is blocked.

Windows are half-open: a booking ending at 09:00 and another starting at
09:00 do not clash, so back-to-back hires need no artificial gap.

Kits book as one unit — `--kit KIT-1` expands to the kit's member assets,
and you can mix `--asset` and `--kit` on one reservation. Naming the same
asset twice, directly or through a kit, is refused rather than quoted
twice. Before promising a kit, `kit status KIT-1` says whether every
component is actually free and names substitutes for the blocked ones,
exiting 1 while the kit is incomplete; `kit packing-list KIT-1` prints
the checklist for the yard, and `label sheet --depot MAIN` prints asset
labels for the shelf.

When the customer is still deciding, price it without drafting anything:

```sh
kitward --db kitward.db reservation quote --customer CUST-1 \
    --from 2026-01-09T09:00:00Z --to 2026-01-12T09:00:00Z \
    --asset DRILL-1 --weekend-uplift-percent 25
```

A quote writes nothing and holds nothing. It reports the price breakdown,
the deposit, the upfront total, and — per asset — whether the window is
actually bookable and, when it is not, what blocks it. It exits 1 when
the window is priced but not bookable, which makes it safe to script.
The pricing-rule flags (`--weekend-uplift-percent`,
`--long-rental-threshold-days` with `--long-rental-discount-percent`, and
`--customer-discount-percent`) work the same on `reservation create`;
the billing guide explains how they stack. A quote is a snapshot,
valid for the period your shop states when sending it (enter it with
`--validity-hours`; Kitward supplies no standard validity, and with
none entered `valid_until` reads as not set), never a promise:
confirmation re-checks every clash.

A customer who wants the same kit every week is a series:

```sh
kitward --db kitward.db reservation series-preview \
    --from 2026-01-05T09:00:00Z --duration-hours 48 --occurrences 4
kitward --db kitward.db --actor sam reservation series-create \
    --customer CUST-1 --from 2026-01-05T09:00:00Z --duration-hours 48 \
    --occurrences 4 --asset DRILL-1
```

`series-preview` shows the four weekly windows and writes nothing.
`series-create` drafts one ordinary reservation per occurrence,
all-or-nothing — if any occurrence is refused, none are created — and
each draft is then confirmed, cancelled or expired on its own. Cancelling
a series is the opposite shape: `reservation series-cancel 21 22 23 24`
cancels what can still be cancelled and reports each id's outcome,
exiting 1 when any was skipped because it was already fulfilled, expired
or cancelled.

If the customer changes their mind before pickup:

```sh
kitward --db kitward.db --actor sam reservation cancel 12
```

Only draft and confirmed reservations can be cancelled; a fulfilled one is
already a rental and is settled through return and billing instead.

### When the asset is not free: the waitlist

First run `availability` for the window and offer what is free, including
at other depots (drop `--depot`, or check each depot in turn). A transfer
may be faster than turning the customer away; see "Transfers" below.

If the customer wants that specific asset for that window, put them on the
waitlist:

```sh
kitward --db kitward.db --actor sam waitlist join --customer CUST-1 \
    --asset DRILL-1 --from 2026-01-05T09:00:00Z --to 2026-01-07T09:00:00Z \
    --note "Call before 17:00 if it frees up"
kitward --db kitward.db waitlist list --asset DRILL-1 --status waiting
```

Joining holds nothing — it is a place in a queue, not a promise, and the
asset's current status is not even checked. What moves the queue is a
promotion sweep, which you run when something frees up (a cancellation, an
early return, a completed repair) and as part of the morning checks:

```sh
kitward --db kitward.db --actor sam waitlist promote
kitward --db kitward.db notification list --customer CUST-1 --unread
kitward --db kitward.db --actor sam notification read 4
```

The sweep walks waiting entries in join order. For each entry whose window
has not started yet and whose asset is free for the whole window — no
overlapping confirmed or fulfilled booking, maintenance block or transfer,
and the asset `available` — it creates a **draft** reservation with rates
snapshotted at promotion time and leaves the customer a notification.
Entries whose window has already ended expire, also with a notification.
A blocked entry stays waiting and never blocks the queue behind it, so a
later entry for a different asset or window can still promote in the same
sweep.

Promotion is an offer, not a hold: the draft blocks nothing until the
customer confirms it, and confirmation re-checks every clash. Two waiting
customers can therefore hold drafts for the same asset and window; the
first to confirm takes it and the other confirmation fails with the usual
conflict. Tell customers that plainly when you call them. A customer who
no longer wants to wait leaves the queue with `waitlist leave ID` (only a
waiting entry can leave; a promoted one is settled by cancelling or
expiring its draft). Expire stale drafts regularly (`reservation expire`,
above) so old offers do not look like live demand.

## Checkout

Inspect the asset with the customer present, record the inspection, then
check out against the confirmed reservation, taking the deposit:

```sh
kitward --db kitward.db --actor sam inspection record --asset DRILL-1 \
    --result pass --note "Chuck and cable checked with customer"
kitward --db kitward.db --actor sam rental checkout 12 \
    --deposit-held 100.00
```

Checkout charges the quoted amount immediately, records the deposit as
held (separately from money owed), marks the reservation `fulfilled`, and
sets the rental's due instant to the reservation's end. `--at` overrides the
checkout instant if you are recording it after the fact; without it, the
current time is used. Checkout refuses a reservation that is not confirmed,
a checkout at or after the reservation's end, a blocked customer, and —
when the customer has a positive credit limit — a checkout that would take
their balance plus this quote, minus the deposit in hand, over the limit.
The billing guide explains that arithmetic.

Photograph the condition at the same moment, and register the reference
where the file lives — Kitward records the reference, it does not fetch or
store the image:

```sh
kitward --db kitward.db --actor sam photo register DRILL-1 \
    --kind checkout --reference "photos/drill1-out.jpg" --rental 7 \
    --at 2026-01-05T09:05:00Z
kitward --db kitward.db photo missing --rental 7
```

A checkout or return photo must name its rental, and the asset must be on
that rental; an `inspection` photo may stand alone. `photo missing` is the
checklist: while the rental is still out, a missing return photo is
pending rather than a gap, and the command exits 1 only when a pair is
genuinely incomplete. Registering the same reference twice for the same
asset, kind and rental is refused, so a re-run cannot fake a second
photograph.

A failed inspection takes the asset out of service on the spot:

```sh
kitward --db kitward.db --actor sam inspection record --asset GEN-2 \
    --result fail --damage 40.00 --note "Fuel leak at the tank seam"
```

Do not check out an asset that just failed; schedule the repair instead.

## Return

Inspect first, while the customer is still there to see the same damage you
see, then record the return with any damage, cleaning and meter reading:

```sh
kitward --db kitward.db --actor sam inspection record --asset DRILL-1 \
    --result pass --rental 7 --note "Returned clean, bit set complete"
kitward --db kitward.db --actor sam rental return 7 \
    --damage 0.00 --cleaning 5.00 --meter-hours 341 \
    --note "Mud in the case"
kitward --db kitward.db rental show 7
```

(Rental numbers are also assigned by the database; `7` is the number
`rental checkout` printed.)

Return adds charges automatically: one day's rate per late day past the due
instant plus a two-hour grace, plus the damage and cleaning amounts you
give. `--meter-hours` is accepted only for a single-asset rental, where the
reading unambiguously belongs to that asset, and it must not go backwards.
`--at` records a return time other than now. The return output lists
`late_days` and every charge added, so there are no surprises to explain
later.

Take the matching return photograph before the customer leaves, and
register it against the rental. A return photo is refused until the rental
is actually returned, and its taken-at instant must not predate the return
— the pair then proves condition out and condition back, which is what
settles most damage arguments. `photo list DRILL-1` shows the register for
one asset, oldest first.

Then settle up: `rental show` is the statement — lines, charges, payments,
balance, deposit held and refunded. Take payment and hand the deposit back
as two separate movements, because they are two different kinds of money:

```sh
kitward --db kitward.db --actor sam rental pay --customer CUST-1 \
    --amount 55.00 --rental 7 --method card
kitward --db kitward.db --actor sam rental refund-deposit 7 \
    --amount 100.00 --method card
```

Deposit refunds are only possible after return and never exceed what was
held. If part of the deposit is being kept against damage or a late fee,
record that part as a payment and refund the rest — the billing guide's
worked example shows the exact sequence.

If the returned asset needs work before it goes out again, say so in the
system before the next booking attempt does:

```sh
kitward --db kitward.db --actor sam asset status DRILL-1 maintenance
```

### Extending a hire that is still out

When the customer needs the equipment longer, extend the rental rather
than letting it drift overdue. Price it first, then commit:

```sh
kitward --db kitward.db rental extend-quote 7 --to 2026-01-08T09:00:00Z
kitward --db kitward.db --actor sam rental extend 7 --to 2026-01-08T09:00:00Z
```

Extra days are cumulative from the reservation start at the snapshotted
daily rates, with the same two-hour grace — so extending a whole-day
hire by an hour or two is free, and chaining small extensions cannot
spend the grace twice. The extension charge lands on the statement
immediately, and the reservation's end moves with the due instant, so
availability, calendars and later confirmations all see the longer hold.
If another booking, maintenance order or transfer already owns part of
the extension window, `extend-quote` still prices it but exits 1 and
names the clash, and `extend` refuses with nothing written — settle the
clash with the other customer first, or agree a shorter extension.

## Delivery and collection

When equipment travels instead of being collected, schedule the trip
against the rental once it is checked out:

```sh
kitward --db kitward.db --actor sam delivery schedule --rental 7 \
    --kind delivery --address "Site cabin, Harbor Road" \
    --at 2026-01-05T11:00:00Z --fee 20.00
kitward --db kitward.db delivery manifest 2026-01-05
kitward --db kitward.db --actor sam delivery dispatch 3
kitward --db kitward.db --actor sam delivery complete 3
```

A delivery must fall between checkout and the due instant — delivering
after the equipment is due back is a diary mistake, and Kitward refuses
it. A collection (`--kind collection`) may be scheduled any time from
checkout onward, because collecting late is exactly when the run matters.
Only one active job of each kind exists per rental; a failed or cancelled
job can simply be scheduled again.

The fee is charged to the rental when the job is scheduled, so the
statement shows it straight away. If the trip fails or is cancelled
before dispatch, the fee is reversed with an exactly offsetting negative
charge — the customer never pays for a trip that did not happen:

```sh
kitward --db kitward.db --actor sam delivery fail 3 \
    --reason "Gate locked, nobody on site"
kitward --db kitward.db delivery list --rental 7
```

`delivery manifest YYYY-MM-DD` is the day's run sheet: every job
scheduled that UTC day with counts and fees by status, and the net fees
excluding reversed jobs. `delivery route --date YYYY-MM-DD` groups the
day's stops by customer and address in diary order — Kitward holds no
coordinates, so it does not pretend to optimise the drive — and
`delivery route-sheet` prints the same stops for the cab. Completing a
collection does not return the
rental — the return, with its late, damage and cleaning charges and meter
reading, is still recorded with `rental return` when the equipment is
back and inspected.

## Maintenance

Schedule work as a block on the calendar, not just a note. A scheduled or
in-progress order prevents confirmation of any booking that overlaps it:

```sh
kitward --db kitward.db --actor sam maintenance schedule --asset GEN-2 \
    --kind service --from 2026-01-06T08:00:00Z --to 2026-01-06T12:00:00Z \
    --cost 40.00 --note "250-hour service, oil and filters"
kitward --db kitward.db --actor sam maintenance start 3
kitward --db kitward.db --actor sam maintenance complete 3 \
    --cost 46.50 --meter-at-service 460
kitward --db kitward.db maintenance list --asset GEN-2
```

Starting an order puts the asset into `maintenance` status; completing it
records the final cost and the meter reading at service — which is what
resets the service-due calculation — and returns the asset to `available`
when no other order is in progress. `maintenance cancel` abandons a
scheduled or in-progress order and likewise frees the asset. Scheduling is
refused outright if the window overlaps a confirmed or fulfilled booking,
another live maintenance order, or a live transfer, so the workshop and
the booking diary can never promise the same hours twice: move the service
window, or settle the clashing booking with the customer first.

Recurring upkeep belongs in a service plan — every N days, every N meter
hours, or whichever comes first — and the forecast looks ahead instead of
waiting for the due list:

```sh
kitward --db kitward.db --actor sam service-plan create --asset GEN-2 \
    --name "Monthly service" --interval-days 30 \
    --last-done-at 2026-01-01T09:00:00Z
kitward --db kitward.db report maintenance-forecast \
    --at 2026-01-26T09:00:00Z --within-days 30
kitward --db kitward.db --actor sam service-plan generate \
    --as-of 2026-02-02T09:00:00Z
```

The forecast projects each plan's due instant from both clocks: the time
interval exactly, and the meter interval from the asset's recent meter-log
trend when there are readings enough to project from — with too few
readings, or a flat meter, it says so instead of inventing a date. Each
entry carries an estimated cost from past completed work of the same kind,
or an explicit unknown when there is no history, and flags whether an open
order already covers it. It exits 1 while work is due or overdue.
`service-plan generate` books the one-day window for each due plan and
resets its clock only when an order was actually created, so re-running it
generates nothing twice; plans that clash or are already covered are
skipped and reported with their clock untouched.

The open-order pile has its own view, because "scheduled" hides both
tomorrow's service and last month's missed repair:

```sh
kitward --db kitward.db report maintenance-backlog
kitward --db kitward.db maintenance propose GEN-2 --duration-hours 4 \
    --from 2026-01-06T08:00:00Z --to 2026-01-13T08:00:00Z
kitward --db kitward.db maintenance check GEN-2 \
    --from 2026-01-06T08:00:00Z --to 2026-01-06T12:00:00Z
```

`report maintenance-backlog` ages every open order from its creation,
separates missed starts from overruns, and ranks by a priority score
whose points are shown per order, so the ranking can be argued with.
`maintenance propose` finds windows of the requested length that avoid
bookings, other orders and transfers — with an honest shortfall when
the diary has no room — and `maintenance check` tests one window you
have in mind. `report downtime --from ... --to ...` closes the loop
afterwards: how much of the window each asset lost, attributed to
maintenance or transfers without double-counting overlaps.

Meter readings and fuel belong in the same habit. Record readings as
they happen, not just at return, and purchases as they are made:

```sh
kitward --db kitward.db --actor sam meter record --asset GEN-2 \
    --hours 452 --at 2026-01-06T08:00:00Z --source manual
kitward --db kitward.db --actor sam fuel purchase GEN-2 \
    --millilitres 20000 --cost 31.50 --at 2026-01-06T08:05:00Z
kitward --db kitward.db report usage GEN-2 \
    --from 2026-01-01T00:00:00Z --to 2026-02-01T00:00:00Z
kitward --db kitward.db fuel report \
    --from 2026-01-01T00:00:00Z --to 2026-02-01T00:00:00Z
```

Readings never go backwards. The usage report flags jumps no elapsed
time can explain; the fuel report states fuel added against hours
worked and flags purchases with no additions, additions with no
purchases, and consumption over your threshold — it measures what was
put in, never claims what was burned.

## Transfers between depots

Moving an asset is a planned window, not an instant edit, so the asset
cannot be promised at either end while it is on the road:

```sh
kitward --db kitward.db --actor sam transfer plan --asset SCAFFOLD-1 \
    --to-depot MAIN --from 2026-01-06T07:00:00Z --to 2026-01-06T11:00:00Z \
    --note "Needed for the Harbor Build booking"
kitward --db kitward.db --actor sam transfer dispatch 2
kitward --db kitward.db --actor sam transfer receive 2
kitward --db kitward.db asset show SCAFFOLD-1
kitward --db kitward.db transfer list --asset SCAFFOLD-1
```

Planning is refused if the window overlaps a confirmed or fulfilled
booking, a live maintenance order, or another live transfer, and a planned
or in-transit transfer in turn blocks booking confirmation for its window,
exactly like a maintenance block. `dispatch` marks it on the road;
`receive` completes the move and changes the asset's depot, which `asset
show` then reflects. `transfer cancel` abandons a planned or in-transit
transfer without moving the asset. Plan the window generously — a transfer
that overruns its window does not extend its own block.

Whether a depot can hold what is coming, and whether the fleet is in
the right places, are weekly questions with caller-held limits:

```sh
cat > limits.json <<'EOF'
{"MAIN": {"POWER": 12}, "SOUTH": {"POWER": 6}}
EOF
kitward --db kitward.db report capacity --limits-file limits.json
kitward --db kitward.db report transfer-suggestions --within-days 14 \
    --limits-file limits.json
```

Capacity counts what is homed at each depot now and where live
transfers will put it, exiting 1 when a depot is over its limit.
Transfer suggestions compare each depot's share of the next fortnight's
confirmed demand with its share of the fleet and name specific movable
assets to rebalance — suggestions only; nothing moves until you plan
the transfers above. Assets already booked, in maintenance or on the
road are never offered, and any need that cannot be met stays visible
as a remaining figure rather than being rounded away.

Opening hours are likewise a file you keep, checked before promising a
pickup or a delivery slot:

```sh
cat > hours.json <<'EOF'
{"MAIN": {"weekly": {"monday": [["08:00", "17:00"]],
                     "saturday": [["08:00", "12:00"]]}}}
EOF
kitward --db kitward.db depot-hours check MAIN \
    --at 2026-01-05T16:30:00Z --hours-file hours.json
kitward --db kitward.db depot-hours delivery-warnings 2026-01-05 \
    --hours-file hours.json
```

Hours are UTC, half-open, and may split a day around lunch; a `24:00`
close is allowed, overnight shifts are not. `check` exits 1 when the
depot is closed, `next` names the next opening, and
`delivery-warnings` flags the day's jobs scheduled too close to
closing. The file is validated whole — overlapping or malformed shifts
are refused, never silently merged into a guess. (Touching shifts are
the one exception: they read as one continuous opening.)

## Buying new fleet: vendors and purchase orders

New equipment arrives through a vendor and a purchase order, so the fleet
registry and the money committed to it stay in one place:

```sh
kitward --db kitward.db --actor sam vendor create --code ACME \
    --name "Acme Plant" --email orders@acme.example --lead-time-days 14
cat > lines.json <<'EOF'
[{"category_code": "TOOLS", "description": "Rotary drill",
  "quantity": 2, "unit_cost_cents": 45000}]
EOF
kitward --db kitward.db --actor sam purchase-order create \
    --vendor ACME --file lines.json --note "Spring fleet top-up"
kitward --db kitward.db --actor sam purchase-order place 1 \
    --ordered-at 2026-01-05T09:00:00Z
```

Order lines are a JSON list; `unit_cost_cents` is integer cents, so
45000 is 450.00 per drill. A draft order commits nothing — the money
counts as committed only once the order is placed, and the expected date
defaults to the ordered date plus the vendor's lead time. When the
crates arrive, receive them: each unit becomes a real asset, available at
the receiving depot, named by the code you give it.

```sh
cat > receipts.json <<'EOF'
[{"line_id": 1, "quantity": 2, "asset_codes": ["DRILL-2", "DRILL-3"],
  "daily_rate_cents": 2500, "deposit_cents": 10000}]
EOF
kitward --db kitward.db --actor sam purchase-order receive 1 \
    --depot MAIN --file receipts.json
kitward --db kitward.db asset show DRILL-2
kitward --db kitward.db purchase-order summary
```

Partial deliveries are normal: receive what arrived and the order sits
at `partially_received` with the outstanding quantity and value still
shown, until the rest lands. Receiving more than was ordered, or reusing
an existing asset code, refuses the whole receipt and creates nothing —
fix the file and run it again. The replacement value of a received asset
defaults to the line's unit cost, what you actually paid; pass
`replacement_cents` in the receipt to override it. An order can be
cancelled only before anything has been received, and deactivating a
vendor stops new orders without stranding ones already placed.

## Insurance and paperwork

Record cover when the policy is bought, not when the claim arrives:

```sh
kitward --db kitward.db --actor sam insurance record GEN-1 \
    --insurer "Acme Mutual" --policy-number POL-2026-1 \
    --premium 600.00 --from 2026-02-09T09:00:00Z \
    --to 2027-02-09T09:00:00Z --excess 250.00
kitward --db kitward.db insurance coverage GEN-1 --at 2026-02-10T09:00:00Z
kitward --db kitward.db insurance expiring --within-days 30
```

Windows are half-open, so a renewal starting exactly when the old
policy ends is allowed, while any real overlap for the same asset is
refused. `insurance coverage` exits 1 when the asset is uncovered and
names the next policy start when a renewal is already recorded, so a
gap with cover coming reads differently from a gap with nothing coming.
`insurance expiring` lists policies in force that end inside the
horizon and exits 1 when any do — put it in the weekly checks.

When damage happens there are two different claims, and they are not
interchangeable. The rental damage claim (`claim open/assess/approve/
settle`) is against the customer and settles as a credit on the rental
statement. The insurance claim is against the insurer:

```sh
kitward --db kitward.db --actor sam insurance-claim file GEN-1 \
    --description "Forklift punctured the fuel tank" \
    --claimed 2000.00 --incident-at 2026-02-01T15:00:00Z \
    --filed-at 2026-02-03T09:00:00Z --reference CLM-1
kitward --db kitward.db insurance-claim summary
kitward --db kitward.db --actor sam insurance-claim settle 4 \
    --approved 1800.00 --at 2026-02-20T09:00:00Z
```

Cover is judged at the incident instant, not the filing instant, so a
December loss reported after the January renewal still claims on the old
policy, whose insurer, number and excess are snapshotted onto the claim.
With no covering policy the filing is refused and nothing is written.
Settlement approves up to the claimed amount (or rejects outright); the
snapshotted excess comes off the approved amount, so approving 1800.00
against a 250.00 excess pays 1550.00 and leaves 450.00 of the 2000.00
claim unrecovered — all three figures are on the record. Settlement is
terminal, and `insurance-claim summary` exits 1 while any claim is still
open, with totals split by policy so they reconcile against the insurer's
own statements.

Certificates, manuals and registrations live in the document register
the same way:

```sh
kitward --db kitward.db --actor sam document register GEN-1 \
    --kind certificate --title "Pressure test certificate" \
    --reference "Binder 4, page 12" --expires-at 2027-02-09T09:00:00Z
kitward --db kitward.db document expiring --within-days 30
kitward --db kitward.db document missing --requirements-file requirements.json
```

The newest registration per asset and kind is the current one; renewals
supersede without deleting history. `document missing` takes a JSON
mapping of category code to required kinds and distinguishes a document
that is absent from one that has expired, because the remedy differs.

## Shift handover

At a shift change, hand over a snapshot instead of a memory:

```sh
kitward --db kitward.db handover show
kitward --db kitward.db --actor sam handover record --note "Keys in office"
```

The snapshot lists rentals out, overdue and due today, maintenance in
progress, pending deliveries (flagging the overdue ones), unread
notifications and open claims, with deposits held and claim totals in
the summary. It exits 1 when rentals or deliveries are overdue, so the
incoming operator's first screen is the problems, not the whole yard.
`handover record` writes the same counts and ids into the audit trail;
recording a messy handover is allowed — the row is evidence of what was
handed over, not a claim that everything was tidy.

## Retiring and disposing of an asset

When an asset reaches end of life, retire it first, then dispose of it
through a proposal someone else approves:

```sh
kitward --db kitward.db --actor sam asset status OLD-1 retired
kitward --db kitward.db --actor sam disposal propose OLD-1 \
    --reason "End of life, replaced by GEN-1 and GEN-2" \
    --expected-proceeds 150.00
kitward --db kitward.db --actor manager disposal approve OLD-1
kitward --db kitward.db --actor sam disposal sell OLD-1 \
    --proceeds 150.00 --buyer "Scrap yard"
kitward --db kitward.db disposal status OLD-1
```

Only retired or lost assets can be proposed, never one still out on a
rental. The proposal snapshots the depreciation terms and the book
value, so the expected gain or loss is on record before anyone approves
it; the approver must differ from the proposer. `disposal write-off`
completes without proceeds, and completion is terminal — an asset
cannot be disposed of twice. Proceeds are recorded, not collected: the
money movement itself stays in your accounting, and
`report disposals --from ... --to ...` totals proceeds, book value and
gain or loss for the period.

## Weekly planning checks

Once a week, look at the fleet as a whole rather than one job at a
time:

```sh
kitward --db kitward.db report service-compliance
kitward --db kitward.db report asset-health
kitward --db kitward.db report occupancy-forecast --horizon-weeks 4
kitward --db kitward.db report demand-patterns \
    --from 2026-01-01T00:00:00Z --to 2026-02-01T00:00:00Z
kitward --db kitward.db report kit-utilization \
    --from 2026-01-01T00:00:00Z --to 2026-02-01T00:00:00Z
kitward --db kitward.db report booking-cancellations \
    --from 2026-01-01T00:00:00Z --to 2026-02-01T00:00:00Z
kitward --db kitward.db report capacity-planning --horizon-weeks 12
kitward --db kitward.db report fleet-mix \
    --from 2026-01-01T00:00:00Z --to 2026-02-01T00:00:00Z
kitward --db kitward.db report asset-reliability \
    --from 2026-01-01T00:00:00Z --to 2026-02-01T00:00:00Z
kitward --db kitward.db report depot-throughput \
    --from 2026-01-01T00:00:00Z --to 2026-02-01T00:00:00Z
```

- `report service-compliance` judges every active service plan against
  both its clocks — days since last done and meter hours since last
  service. A plan due but already covered by an open order counts as
  compliant, while the on-schedule rate beside it stays honest about
  plans that needed rescuing. Working assets with no plan at all are a
  coverage gap reported beside the rates, never folded into them, and
  the action-required list names the assets to book work for first.
  `--grace-days` allows a stated grace on the time clock only; a
  meter-due asset is due however recent its last service was.
- `report asset-health` scores each asset from its latest inspection,
  trailing damage, service currency, open maintenance backlog and age,
  worst first, with the component points shown so the ranking can be
  argued with. Unknowns earn partial credit rather than a clean bill:
  an asset never inspected does not outrank one inspected and passed.
  Retired and lost assets are scored but kept off the actionable
  worklists.
- `report occupancy-forecast` projects committed occupancy per depot
  and category over the coming weeks: booked time plus scheduled
  maintenance against the rentable fleet, with overbooked cells named.
  It forecasts only demand already confirmed — pair it with
  `report transfer-suggestions` (above) when one depot is full and
  another is idle.
- `report demand-patterns` reads the hires that started in a window by
  start hour, weekday and duration band, so staffing and opening hours
  follow when customers actually book. `report kit-utilization` shows
  whether kits go out whole or piecemeal, and
  `report booking-cancellations` shows how much confirmed demand
  evaporates, and how late — the three together say whether the fleet
  you own matches the demand you get.
- `report capacity-planning` looks forward week by week per depot and
  category: rentable supply (moved by live transfers, reduced by
  scheduled maintenance) against confirmed demand plus waiting waitlist
  entries. Required fleet is the larger of peak concurrent demand and
  the fleet that keeps demand at the target utilisation, so a week can
  read balanced on utilisation and still be short at the peak. A
  shortfall names the first short week, an order-by date at the stated
  lead time — flagged when that date is already past — and the capital
  at the cell's average replacement cost; outstanding purchase orders
  sit beside the category shortfall, never inside a depot's supply.
  Drafts are pipeline memo only and hold nothing.
- `report fleet-mix` reads the same question backwards over a window
  that has happened: per category, the smallest fleet meeting both the
  target utilisation and the observed peak, with expand, reduce or hold
  beside the capital the change represents. Zero demand recommends
  zero — a retirement candidate, never floored at one. Capacity and
  fleet mix can disagree honestly: the plan counts waiting demand the
  mix never sees.
- `report asset-reliability` counts every done or in-progress
  maintenance order overlapping the window as a failure — the register
  does not separate planned servicing from breakdowns, and the report
  says so rather than guessing. Availability is uptime over exposure
  clipped at registration; MTBF and MTTR are pooled across the fleet
  before dividing, and an asset with no failures has no MTBF, not an
  infinite one. Scheduled and cancelled orders are counted beside the
  figures, never as failures.
- `report depot-throughput` counts counter work per depot — checkouts,
  returns, deliveries, collections, completed maintenance, inspections
  and transfers in and out — as movements per day and per asset against
  the fleet, with late-return and inspection pass rates beside them. A
  transfer counts out of its origin and into its destination, so depot
  movements sum above the distinct jobs; the totals carry the distinct
  counts for exactly that reason. Pair it with
  `report depot-efficiency` and `report depot-benchmark` when the
  question is not how busy a depot is but what the busywork earns.

### Where the fleet is, and whether the work worked

Four newer reads answer the questions the weekly list above raises.
Run them at the same instant or over the same window and they agree
with each other, because they judge the same records:

```sh
kitward --db kitward.db report fleet-availability \
    --at 2026-02-04T10:00:00Z
kitward --db kitward.db report depot-inventory \
    --at 2026-02-04T10:00:00Z
kitward --db kitward.db report maintenance-effectiveness \
    --from 2026-01-01T00:00:00Z --to 2026-04-01T00:00:00Z
kitward --db kitward.db report booking-quality \
    --from 2026-01-01T00:00:00Z --to 2026-04-01T00:00:00Z
kitward --db kitward.db report depot-load-balance \
    --from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z
kitward --db kitward.db report depot-growth \
    --from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z
kitward --db kitward.db report asset-ageing --at 2026-02-04T10:00:00Z
```

- `report fleet-availability` puts every rentable asset in exactly
  one state at the instant — out on hire, in maintenance, in transit,
  transfer planned, reserved, or available — and then measures the
  next fourteen days: how much of that horizon each asset is
  actually free, when it next blocks or frees, and which day is
  tightest. An unreturned rental blocks the whole horizon, however
  overdue it is; the due instant is an expectation, not a promise
  the asset comes back. A maintenance status with no open order
  covering the instant likewise blocks everything, because nobody
  has said when it ends. This is the report to read before promising
  a customer a date; `availability` still answers the single-window
  question at the counter.
- `report depot-inventory` is the same instant read as piles rather
  than states: per depot, what is homed there, what is physically on
  hand, what is out on hire and what is in transit out, with inbound
  and planned moves beside them. The piles partition the homed fleet
  exactly on count, replacement value and daily rate, so depot,
  category and fleet totals reconcile to the cent. It differs from
  stocktake, which compares a physical count against the register:
  inventory is what the register believes, stocktake is what your
  eyes saw, and a gap between the two is the finding. Home depot is
  the current register value, so a past instant reproduces that
  day's piles against today's homes.
- `report maintenance-effectiveness` judges the workshop rather
  than the diary. Done orders starting in the window split into
  preventive (the order kind matches a service-plan name for the
  asset) and corrective, and the score combines planned share,
  first-time fix, freedom from repeats and availability, with the
  component points shown. First-time fix means no corrective order
  started within the repeat window — thirty days unless you pass
  `--repeat-window-days` — after the order ended; an order whose
  repeat window runs past the report's end is unjudged, never
  assumed fixed, so a past window reproduces exactly. An asset can
  look reliable and still score badly here: few failures, all of
  them repeats, is a workshop problem, not a fleet problem.
- `report booking-quality` scores each reservation created in the
  window on completion, checkout and return punctuality, condition,
  settlement and quote accuracy. A textbook hire scores 100, a
  cancellation 0, and bookings still in flight are provisional
  rather than final. Read it beside `report booking-cancellations`:
  cancellations say how much demand evaporates, quality says what
  the demand that stayed actually cost in lateness, damage and
  chasing payment. The cohort is by creation, so open the window
  before the bookings were made, not before they started.
- `report depot-load-balance` compares each depot's share of busy
  time with its fair share of the fleet, so a depot doing twice its
  share of the work while another idles is visible before the
  transfer suggestions are run. `report depot-growth` reads the
  window against the equal window before it — revenue, booked time
  and fleet per depot, with each depot's contribution to the fleet
  change — so growth is never compared across unequal spans.
- `report asset-ageing` is the idle clock, distinct from
  chronological age: time since the last earning activity, bucketed
  from fresh to dead, with the capital at risk in stale assets and
  a next action per asset. An asset out on hire has zero idle time
  and one never hired ages from its in-service date, labelled as
  such rather than pretending a return happened.

## Profitability, renewal and the workshop budget

The newer operations reports answer whether the work pays, when the
fleet must be replaced, and whether the workshop is spending to
plan:

- `report depot-profitability`, `report category-profitability`,
  `report kit-profitability` and `report asset-profitability-trend`
  walk the same cents four ways: net revenue less maintenance is
  operating profit, less modelled depreciation (replacement value
  straight-line over the life you pass, on exposure since
  registration) is economic profit. Charges are recognised when
  recorded and maintenance when it starts, so a window must span
  both to tell one story; the depot and category views reconcile to
  the cent, write-offs sit on the unattributed row, and a kit that
  shares components with another kit counts those shares in both —
  kit totals can exceed the fleet total and say so beside it.
- `report fleet-renewal` is the capital calendar, distinct from
  replacement scoring: each rentable asset falls due one life after
  it entered service, bucketed overdue, year by year, or beyond the
  horizon, with the annualised budget stated as a planning average
  over the horizon, not a quote. `report asset-lifecycle-cost`
  reads the same life from the other end — whole-life cost against
  whole-life earnings per asset, worst first.
- `report maintenance-budget --budgets-file budgets.json` paces
  category spend against caller budgets: preventive when the kind
  matches a service-plan name, corrective otherwise, open orders
  committed beside spend rather than inside it. Expected spend is
  the budget times the elapsed share of the window and the
  projection is a straight-line run rate, not a failure forecast;
  a category with no budget reads `no_budget` while its spend still
  shows. `report depot-staffing` sizes the counter the same way —
  movements and handling time per depot against the window — and
  `report depot-capacity-utilization` is the time-weighted yard:
  how full each depot physically was, when it peaked, and how long
  it sat over its limit, with absent limits read as unlimited,
  never invented.
- `report revenue-growth` and `report customer-growth` decompose
  the change against the equal prior window — by charge kind and
  by volume against rate, so growth is never compared across
  unequal spans and new revenue reads `new`, never infinite.
  `report customer-wallet` ranks what each customer holds and owes
  at an instant, deposit custody beside settlement, and
  `report customer-service-quality` scores the service each
  customer received, renormalising components that cannot be judged
  rather than punishing silence.

## Monthly trends: which way is it heading?

The reports above judge a window or an instant. The trend family
cuts the same records into UTC calendar months — zero-filled,
partly covered months flagged `complete: false` and never scaled
up, silent months real zeros — and fits an exact least-squares
line, so direction is argued from the slope, not from two endpoints
someone chose. Every trend has a `-rows` twin for CSV.

Revenue trends read billed money, never cash and never custody:

```sh
kitward --db kitward.db report asset-revenue-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
kitward --db kitward.db report depot-revenue-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
kitward --db kitward.db report category-revenue-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
kitward --db kitward.db report kit-revenue-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
kitward --db kitward.db report customer-revenue-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
```

A charge belongs to the month it was recorded in and splits evenly
across its rental's lines, so asset, depot, category and customer
months reconcile cent-for-cent with the revenue breakdown; a kit
collects its components' shares, whole-kit revenue apart from
partial, and overlapping kits count shared shares in both. Depot,
category and kit membership are current register values — a
transferred asset's past revenue follows its present home, because
no register history is kept. Direction compares the slope with mean
absolute monthly net: beyond five percent of that scale per month
is improving or declining, inside it stable, and fewer than two
active months is `insufficient_data`, never a guess. That five
percent is Kitward's own ranking convention for sorting inside one
shop, not an accounting measure or industry standard. The customer
read adds a trailing three-month rolling net and its annualised
run rate — exactly four times the rolling net, a run rate, not a
forecast — and `report customer-lifetime-trend` follows cumulative
value instead, opening plus monthly increments equalling closing
to the cent, with custody beside value, never inside it.

Profit trends subtract costs month by month, each on its own
basis, and the bases differ on purpose:

- `report depot-profit-trend` is the recorded walk by month: net
  revenue less done maintenance starting in the month less
  write-offs recorded in it is operating profit. No depreciation
  is modelled; write-offs, which name a customer and not a depot,
  sit on the unattributed row.
- `report asset-profit-trend`, `report category-profit-trend` and
  `report kit-profit-trend` go one step further to economic
  profit, subtracting modelled straight-line depreciation on
  replacement value over the life you pass. A silent month still
  bears depreciation, so it can show a real loss; monthly rounding
  can differ by a cent from the whole-window profitability
  reports, which round once.
- `report customer-profit-trend` is contribution, not full profit:
  billed net less the customer's write-offs and capital wear on
  the assets they had out. Maintenance is absent on purpose —
  orders hang off assets, not hires — and no payroll, rent or fuel
  is invented anywhere in the family.

Because charges land in their recording month and maintenance in
its start month, a trend window must span both to tell one story:
a February hire recorded in December shows December revenue and a
February workshop cost, and reading either month alone misleads.

Utilisation trends read time rather than money:

```sh
kitward --db kitward.db report asset-utilization-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
kitward --db kitward.db report depot-utilization-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
kitward --db kitward.db report category-utilization-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
kitward --db kitward.db report kit-utilization-trend
kitward --db kitward.db report category-demand-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
```

Each asset-month's exposure — from the later of the window start
and registration, so a mid-window purchase is not charged idle
time before it existed — splits exactly into booked, maintenance,
transfer and idle seconds, overlaps attributed booked first, so
utilisation never exceeds 100 percent. Retired and lost assets
leave the fleet figures and are counted. The depot read is the
same split per home depot, and `report category-utilization-trend`
the same split per category, empty categories answering `unrated`
rather than a fabricated zero; the kit read is weekly instead,
whole, partial and idle seconds partitioning each complete
Monday-to-Monday week, so a kit increasingly broken up is visible
before it stops going out whole.

Demand trends read gross booked line time — overlaps counting in
full, so an overbooked month can read above full — as a monthly
rate, asset-days demanded per day, never raw seconds, so February
and partial edge months are not punished for being short:

```sh
kitward --db kitward.db report asset-demand-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
kitward --db kitward.db report customer-demand-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
kitward --db kitward.db report depot-demand-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
kitward --db kitward.db report kit-demand-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
kitward --db kitward.db report category-demand-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
```

Every view totals the same demand seconds for a window — a kit
counts its components' demand, shared components in every kit
containing them, with distinct component demand beside the
kit-attributed total — and share movement shows a customer, depot
or category quietly doubling inside a flat fleet. Read demand,
utilisation and profit together: demand rising while utilisation
falls means the fleet grew faster than the work; utilisation
rising while profit falls means the work is being bought too
cheaply or the workshop is eating it.

Booking trends read the order book instead of the hire: a
reservation counts in the month it was taken, whatever month the
hire falls in and whatever became of it, so a drying-up order
book shows before utilisation moves:

```sh
kitward --db kitward.db report asset-booking-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
kitward --db kitward.db report customer-booking-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
kitward --db kitward.db report depot-booking-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
kitward --db kitward.db report kit-booking-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
kitward --db kitward.db report category-booking-trend \
    --from 2026-10-01T00:00:00Z --to 2027-04-01T00:00:00Z
```

The status split sits beside every count, so conversion —
confirmed and fulfilled over everything taken — and cancellation
have an honest denominator, drafts included; only firm bookings
carry booked time and quoted money, split across lines by the
house rule. Direction is fitted on bookings per day, never raw
counts. `report asset-cancellation-trend` and
`report customer-cancellation-trend` judge the same creation
cohort by its loss rate: cancelled and expired over all bookings
taken, a month with no bookings having no rate rather than a
flattering zero, with released asset-days, lost quoted value and
notice timing beside it — notice read from the audit trail, and
`unknown_notice` where no audit row proves it, never invented.

## Month-end reconciliation

Once a month, prove the reports agree with the statements before anyone
asks:

```sh
kitward --db kitward.db report revenue \
    --from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z
kitward --db kitward.db report tax \
    --from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z --tax-percent 10
kitward --db kitward.db report utilization \
    --from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z
kitward --db kitward.db report disposals \
    --from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z
kitward --db kitward.db claim summary
kitward --db kitward.db purchase-order summary
kitward --db kitward.db report balances --outstanding
kitward --db kitward.db stocktake show MAIN GEN-1 GEN-2
```

- Revenue by kind must add back to the rental statements: booked and
  extension days under `rental`, delivery fees net of reversals, late
  and cleaning as charged, and `damage` net of claim settlement
  credits. Note revenue and tax window on when charges were recorded,
  while utilization and disposals window on the business instant — a
  charge recorded late belongs to the month it was recorded in.
- The tax report models tax on the same base (it posts nothing):
  taxable kinds less adjustments, floored at zero, with payments and
  deposit custody shown separately so custody money is never mistaken
  for income.
- Utilization is booked time over the window per asset; an extended
  hire counts its extended days. Compare it with the forecast
  (`report forecast`) before buying more fleet.
- `stocktake show` compares the codes you physically saw against the
  register and exits 1 on anything missing or unexpected; record the
  count with `stocktake record` once discrepancies are explained.
  Expected means registered at the depot as `available` or
  `maintenance` — an asset out on hire is still expected on paper, so
  count with the out list beside you and expect those codes to read
  missing until they return. `stocktake fleet --file counts.json`
  takes every depot's count at once and refuses an asset seen at two
  depots; depots you did not count are named as uncounted, never
  treated as clean.

The depot scorecard rolls the same figures into one row per depot —
utilization, revenue, maintenance cost and profit reconciling with the
reports above, the overdue rate on lines that fell due in the window,
and the survey average with its low-score count:

```sh
kitward --db kitward.db report depot-scorecard \
    --from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z
kitward --db kitward.db payment-reminder schedule --at 2026-03-10T09:00:00Z
kitward --db kitward.db --actor sam payment-reminder record CUST-1 \
    --at 2026-03-10T10:00:00Z --channel letter
```

Balances the scorecard cannot collect become reminders. The schedule
ages each customer's oldest allocated debt — deposit custody never counts
as payment — and escalates gentle, firm, final, collections at 1, 14, 30
and 60 days overdue. A reminder is due when none has been sent, when the
debt has escalated past the last level sent (immediately, without waiting
out the repeat interval), or when the repeat interval — 14 days unless
you pass `--repeat-days` — has elapsed since the last send. Recording the
send snapshots the level, channel and balance, and the schedule then
stays quiet until the next escalation or repeat falls due. Paying off the
oldest rental drops the next reminder's level, because the level always
follows the debt that remains. `payment-reminder schedule` exits 1 while
reminders are due, so month-end chasing can be scripted like the morning
checks.

## End of day

Close the day the way you opened it, then back up:

```sh
kitward --db kitward.db report overdue
kitward --db kitward.db report balances --outstanding
kitward --db kitward.db --actor sam reservation expire
kitward --db kitward.db backup /backups/kitward-2026-01-05.db
kitward --db kitward.db audit list --limit 20
```

- Anything still overdue at close is tomorrow morning's first call. When
  an asset's story is disputed, `asset timeline ASSET_CODE` gives its
  chronological trail — registration, reservations, checkouts and
  returns, maintenance, inspections, transfers, documents, insurance,
  rate changes, warranty claims, fuel and disposal — filterable by
  `--from`/`--to` and `--kind`, with `asset timeline-rows` for CSV. For
  the month at a glance, `asset month-calendar CODE --year YYYY
  --month M` shows booked, maintenance, transfer and free days with the
  longest free streak, and `asset month-grid` prints the same month as a
  wall chart.
- The backup is verified before Kitward reports success and refuses to
  overwrite an existing file unless you pass `--overwrite`. Use a dated
  filename and keep backups somewhere other than the depot PC. Restore is
  `kitward restore /backups/kitward-2026-01-05.db kitward-restored.db`, and
  it validates the backup before writing; test it after any change to the
  backup schedule.
- `audit list` shows the most recent mutations with their actors. Filter
  with `--entity rental --id 7` to reconstruct everything that happened to
  one record when a customer disputes a charge.

Exit codes throughout the day: `0` done, `1` a real "no" (conflict, illegal
transition, unknown code — the database is unchanged for that command), `2`
unusable input such as a naive timestamp or a malformed amount, where
nothing was written and the fix is in what you typed.
