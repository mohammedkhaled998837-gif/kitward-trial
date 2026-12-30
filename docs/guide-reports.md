# Reading the reports, and proving they agree

Kitward's reports are read-only views over the same ledger. None of
them posts, adjusts or repairs anything: if two reports disagree, the
ledger holds something you did not expect, and the disagreement is the
clue. This guide explains what each financial report counts, which
figures must match across reports to the cent, and which figures
deliberately do not match because they answer different questions.

All amounts are integer cents. Windows are half-open
`[from, to)` in UTC: a charge recorded at the first instant of the
window is in, a charge recorded at the first instant after it is out,
so back-to-back months never double count. Instants need an explicit
offset, for example `2026-02-01T00:00:00Z`.

## The worked example

The figures below come from one February 2026 ledger, the same world
the reconciliation tests seed:

- ACME hires a NORTH generator and a SOUTH drill together: rental
  100001¢, delivery 2501¢ less a 501¢ reversal, damage 12000¢ less a
  9000¢ claim credit, cleaning 1501¢ and a non-taxable `other` 777¢.
  ACME also has a January hire (20000¢ charged, 15000¢ paid, 10000¢
  deposit still held) with February cleaning 999¢ and late 4001¢.
- BETA hires a NORTH generator for 41000¢ in February and pays in
  full, then takes an 8888¢ charge recorded on 1 March.
- GAMMA has a 333¢ charge on a rental with no reservation lines, paid
  in full.
- Maintenance done in February costs NORTH 7500¢, SOUTH 1200¢ and
  EAST 700¢. Procurement ordered in February totals 65000¢, of which
  40000¢ has been received into NORTH and SOUTH and 25000¢ has not
  been received yet.

February charges total **153612¢ across 13 charges**. Every identity
below is that number, or a named part of it, arriving by a different
route.

## Revenue: what was charged in the window

```sh
kitward --db kitward.db report revenue \
    --from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z
```

Revenue windows on when each charge was **recorded**, not on the hire
it belongs to. A late fee recorded in February for a January hire is
February revenue; the 8888¢ charge recorded at the first instant of
March is March revenue even though BETA's hire was in February. The
999¢ cleaning charge recorded at the first instant of February is in.

The report gives the total, the split by kind, and the split by depot.
Both splits sum back to the total exactly:

| Kind | Cents | | Depot | Cents |
| --- | ---: | --- | --- | ---: |
| rental | 130334 | | NORTH | 94641 |
| late | 14001 | | SOUTH | 58638 |
| damage | 3000 | | unattributed | 333 |
| cleaning | 2500 | | **total** | **153612** |
| delivery | 3000 | | | |
| other | 777 | | | |
| **total** | **153612** | | | |

A charge belongs to a rental, and a rental may span depots. The charge
is split evenly across the rental's reservation lines, each line's
depot taking its share, and the remainder cents go to the depot of
the first line in depot-code then asset-code order. ACME's joint hire
charged 107279¢ across one NORTH and one SOUTH line, so NORTH takes
53641¢ and SOUTH 53638¢; the three-cent difference is the odd cents
of its charges landing in NORTH. Negative charges split the same way
with the sign kept, so a reversal never leaks a cent. A charge whose
rental has no lines at all — GAMMA's 333¢ — is reported as
`unattributed` rather than dropped, which is what keeps the depot
split honest. In a healthy ledger `unattributed` is zero; a non-zero
figure means a rental exists without lines and is worth investigating
before month-end, not explaining away.

Adjacent windows sum to the whole: January revenue 20000¢ plus
February 153612¢ plus March 8888¢ is the quarter's 182500¢, and
splitting February at any instant gives two halves that sum to
153612¢ with no charge counted twice.

## Tax: a model over the same charges

```sh
kitward --db kitward.db report tax \
    --from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z --tax-percent 10
kitward --db kitward.db report tax-rows \
    --from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z --tax-percent 10
```

The tax report posts nothing. It models tax at a whole percent you
supply, over the same recorded-charge window as revenue, so its
`charges_total_cents` and `charge_count` must equal revenue's total
and count exactly, and each kind's net must equal revenue's figure
for that kind. Where revenue nets each kind, tax also splits gross
from adjustments: February gross charges are 163113¢ and adjustments
are −9501¢ (the 501¢ delivery reversal and the 9000¢ damage credit).

Rental, late, damage, cleaning and delivery charges are taxable;
`other` is not. February's taxable base is therefore the revenue
total less the 777¢ `other` charge: 152835¢. Tax at 10% is 15284¢,
rounded half away from zero, and `total_with_tax_cents` is 168896¢.
Taxable adjustments reduce the base, and the base is floored at zero:
a period whose credits outweigh its taxable charges owes no tax and
is owed no credit by this report.

Payments are totalled separately, and deposit custody is never income:

| February payments | Cents |
| --- | ---: |
| payments received | 91333 |
| ordinary refunds | 1000 |
| net cash received | 90333 |
| write-offs (no cash moves) | 2000 |
| deposits received (custody) | 125000 |
| deposit refunds (custody) | 20000 |

Net cash plus write-offs is February's settlements, 92333¢. Add
January's 15000¢ payment and you reach the all-time settlements in
the balances report, 107333¢.

The monthly breakdown splits charges and payments by UTC calendar
month, clipped to the window at the edges, and those figures sum
back to the period exactly. Tax itself is computed per month and for
the whole period separately, so the two can differ by rounding cents
and neither is adjusted to force agreement: over January to March the
monthly tax figures are 2000¢ + 15284¢ + 889¢ = 18173¢, while tax on
the quarter's 181723¢ base is 18172¢. A one-cent difference of that
shape is rounding, not an error. `report tax-rows` flattens the same
summary for CSV; its rows carry the identical figures.

## Statements and balances: what each customer owes

```sh
kitward --db kitward.db report balances [--outstanding]
kitward --db kitward.db report statement ACME \
    --from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z
kitward --db kitward.db report aging --as-of 2026-03-08T09:00:00Z
```

Balances are **all-time**, with no window: charges, settlements
(payments and write-offs add, ordinary refunds subtract), the balance
owed, and deposit custody held, per customer.

| Customer | Charges | Settlements | Balance | Deposit held |
| --- | ---: | ---: | ---: | ---: |
| ACME | 132279 | 66000 | 66279 | 40000 |
| BETA | 49888 | 41000 | 8888 | 75000 |
| GAMMA | 333 | 333 | 0 | 0 |
| **total** | **182500** | **107333** | **75167** | **115000** |

The totals tie back to the windowed reports: all-time charges are
January plus February plus March revenue, and all-time settlements
are January's payment plus February's settlements from the tax
report. BETA's balance is the 8888¢ March charge; February reports
exclude it and balances include it, and both are right.

A statement is one customer's chronological ledger, optionally
windowed. Movements before the window fold into an opening balance
and opening custody, so running figures stay absolute. ACME's
February statement opens at 5000¢ owed and 10000¢ custody from the
January hire, its February charge lines sum to 112279¢ (the joint
hire's 107279¢ plus the January hire's February 5000¢), its
settlement lines move the balance by −51000¢, and it closes at
66279¢ — the balances figure, because nothing of ACME's falls after
February. BETA's February statement closes at zero while its balance
is 8888¢, which is the March charge sitting outside the window; the
unwindowed statement closes on 8888¢. Every customer's February
charge lines together sum to February revenue, 153612¢.

Deposit lines on a statement move custody only, never the balance:
ACME's custody runs 10000¢ opening + 50000¢ held − 20000¢ refunded =
40000¢ closing. The tax report's February custody flow across all
customers is 125000¢ received − 20000¢ refunded = 105000¢ net, which
is a flow for the month, not the 115000¢ stock of custody held; the
difference is January's 10000¢ already held when February opened.
Flow and stock reconcile only through the opening figure, and
mistaking one for the other is the commonest month-end false alarm.

Receivables aging takes the positive balances and ages them by
rental due date, allocating each customer's balance to rentals
oldest-due first, each rental carrying at most its charges less
settlements recorded against it. At 8 March, ACME's 66279¢ splits
into 10000¢ at 31–60 days (the January hire, due 20 January) and
56279¢ at 1–30 days (the joint hire, due 6 February, exactly 30
days); BETA's 8888¢ is 1–30 days; GAMMA owes nothing and is omitted.
The buckets sum to 75167¢, the outstanding balances total. A balance
with no rental capacity behind it — an unallocated refund, say — has
no due date and ages as current rather than disappearing.

## Depot profit: revenue less completed maintenance

```sh
kitward --db kitward.db report depot-profit \
    --from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z
```

Depot profit uses the same window and the same even split as revenue,
so each depot's `revenue_cents` must equal revenue's by-depot figure
for that depot, with every registered depot listed even at zero:

| Depot | Gross | Reversals | Revenue | Maintenance | Profit |
| --- | ---: | ---: | ---: | ---: | ---: |
| NORTH | 94892 | 251 | 94641 | 7500 | 87141 |
| SOUTH | 58888 | 250 | 58638 | 1200 | 57438 |
| EAST | 0 | 0 | 0 | 700 | −700 |
| unattributed | 333 | 0 | 333 | 0 | 333 |
| **total** | **154113** | **501** | **153612** | **9400** | **144212** |

Gross revenue excludes negative **delivery** charges only, shown as
`delivery_reversals_cents` at their positive magnitude, so gross less
reversals is revenue. Other negative charges stay inside gross: the
9000¢ damage credit is in depot profit's gross but in the tax
report's adjustments, which is why the two gross figures differ by
exactly 9000¢ (154113¢ against 163113¢). `delivery_fees_net_cents`
(3000¢ here, matching revenue's delivery kind) is already inside
revenue and is shown for reference, never subtracted again.

Maintenance cost counts `done` orders **starting** in the window,
attributed to the asset's current depot. Scheduled or in-progress
work is an estimate, not yet a cost, and cancelled work counts
nowhere. Profit is revenue less that cost, so profit plus
maintenance is revenue again: 144212¢ + 9400¢ = 153612¢. Procurement
is not in depot profit at all; buying fleet is not a depot's monthly
operating cost in this report, which is what the budget report is
for.

## Budgets: spend against a caller-supplied month

```sh
kitward --db kitward.db report budget --year 2026 --month 2 \
    --budgets-file budgets.json
kitward --db kitward.db report budget-rows --year 2026 --month 2 \
    --budgets-file budgets.json
```

Budgets are not stored. Each call takes a JSON mapping of depot code
to that depot's budget for the month, in integer cents, either as a
single total or as components:

```json
{"NORTH": 50000,
 "SOUTH": {"maintenance_cents": 1000, "procurement_cents": 25000}}
```

When only the two components are given, the total budget is their
sum (SOUTH: 26000¢); when a total is given alongside components, each
is judged on its own, because a depot may hold a contingency inside
its total. A depot absent from the mapping reports no budget and
status `no_budget` while its spend is still shown — EAST spends 700¢
here with no budget at all. Naming a depot that does not exist is an
error, so a mistyped code cannot masquerade as an unbudgeted depot.
The month is the UTC calendar month, half-open like every window.

Maintenance spend is the same figure as depot profit's maintenance
cost for that month, depot by depot — NORTH 7500¢, SOUTH 1200¢, EAST
700¢ — because both count `done` orders starting in the month at the
asset's current depot. Work scheduled or in progress starting in the
month is reported separately as committed (NORTH 9999¢, SOUTH
3000¢), so a depot can see what is already booked against the rest
of the month without it counting as spend.

Procurement spend is recognised when an order is **placed**, not when
goods arrive: placed, partially received and received orders whose
order instant falls in the month, at quantity times unit cost.
Drafts are not spend and cancelled orders never became spend. A
purchase order names no depot, so attribution follows the goods:
units already received belong to the current depot of the asset each
unit became. February ordered 65000¢; two received units attribute
20000¢ to NORTH and 20000¢ to SOUTH, and the 25000¢ not yet received
is reported once as unattributed rather than guessed into a depot,
so attributed plus unattributed is always the ordered total. A unit
received in March still counts against February, the month it was
ordered in.

Variance is budget less spend and goes negative when a depot is
over. Status is `over` above budget, `at_risk` at or above 90% of
budget, `under` below that, `no_budget` without one. SOUTH's
maintenance line is over (1200¢ against 1000¢, variance −200¢) while
its depot total is under (21200¢ against 26000¢, variance 4800¢);
the report's headline `over_budget` judges depot totals, so it is
false here even though a component is over. Read the component lines
before concluding a month was comfortable.

Totals need care. Budget totals sum only depots that have a budget,
paired with those depots' spend, while spend totals cover every
depot: total budget 76000¢ against budgeted spend 48700¢ (variance
27300¢), with all-depot spend 49400¢ once EAST's unbudgeted 700¢ is
included. `grand_spend_cents` adds unattributed procurement back:
49400¢ + 25000¢ = 74400¢, which is also maintenance 9400¢ plus
everything ordered 65000¢. Grand spend is spend, not income; it does
not net against revenue or profit, and comparing it with depot
profit without that in mind compares two different questions.

## Profitability, scorecards and deposit aging

Three newer reports reuse the figures above rather than recomputing
them, so their identities are the check:

- `report customer-profitability --from TIME --to TIME
  [--customer CODE] [--limit N]` windows on recorded charges exactly
  like revenue, so its totals' `net_cents` and `charge_count` equal
  revenue's total and count for the same window. Gross is positive
  charges, credits are negative charges at their magnitude, and net
  is gross less credits, split by kind with damage and delivery shown
  gross, credited and net. Customers rank by net, then gross, then
  code; every registered customer appears, zero-filled, and a limit
  truncates the ranking without changing the totals. Recorded
  discounts — pricing-rule discounts and discount-code uses — are
  reported beside net, never subtracted again: they are already
  folded into the quoted rental totals, so subtracting would
  double-count. They are attributed to the window in which the
  discount was recorded, which can differ from the billing window,
  and unreadable discount audit rows are counted, not guessed into
  money.
- `report depot-scorecard --from TIME --to TIME` composes the depot
  reports: utilization from booked seconds against homed fleet,
  revenue, maintenance and profit identical to depot profit's row
  for the same window, survey count, average and low scores, and an
  overdue rate defined on reservation lines — a line is due when its
  rental's due instant falls in the window and overdue when returned
  after it, or still out at the window end. A cross-depot hire
  contributes a line to each depot it touches, so depot due lines
  can sum above the number of rentals; the headline totals count
  lines the same way and reconcile across rows. Rates are `null`,
  never zero, when nothing fell due or a depot holds no assets.
- `report deposit-aging [--at TIME] [--customer CODE]` and
  `report unrefunded-deposits [--at TIME] [--min-days N]` age the
  custody stock, not the flow: remaining custody per rental is the
  deposit recorded less deposit refunds, split into still-out and
  awaiting-refund, the latter bucketed by whole days since return.
  Remaining plus not-yet-held custody equals the balances report's
  deposit held, to the cent. Refund payments carry no business
  instant, so refunded and remaining are current ledger state judged
  against the evaluation instant for timing only; a past instant
  does not reconstruct past custody. Deposit money applied to
  charges is an ordinary settlement payment and is not netted here,
  exactly as in balances. Both commands exit 1 while refunds await,
  and `unrefunded-deposits` lists only deposits at least `--min-days`
  whole days past return, oldest first — the action list for chasing
  refunds, with the boundary exact: 30 days listed at
  `--min-days 30`, not at 31.

Each has a `-rows` variant flattening the same figures for CSV or
table output; rows carry identical numbers, never a second opinion.

## Forecasts: demand, revenue and maintenance

Forecasts are models over recorded history, like the tax report:
they post nothing, and where history gives no basis they say so
instead of inventing one.

- `report forecast [--as-of TIME] [--trailing-weeks N]
  [--horizon-weeks N] [--category CODE]` averages confirmed and
  fulfilled demand over complete Monday-to-Monday weeks ending at
  the current week's Monday, then projects moving average plus
  least-squares trend, floored at zero. Risk is `shortage` when the
  forecast peak exceeds the rentable fleet (available plus
  maintenance), `tight` at 85% of it, otherwise `ok`; the command
  exits 1 only on shortage. A peak exactly equal to the fleet is
  tight, not shortage: the fleet covers it, with nothing spare.
- `report revenue-forecast [--at TIME] [--horizon-weeks N]
  [--history-weeks N]` buckets committed pipeline — confirmed and
  fulfilled quoted totals, attributed whole to the week the hire
  starts — and weights open quotes by the historical yield: booked
  cents of converted quotes over sent cents of all resolved quotes
  in the history window, so conversion rate and renegotiation drift
  are one exact fraction, uncapped. With no resolved quoted cents
  the basis is `none`, the yield is `null`, and open quotes
  contribute zero expected revenue while their sent total is still
  shown. Hires already running and pipeline beyond the horizon are
  reported beside the buckets, never folded into a week they did
  not start in, and a converted quote is never double-counted: its
  booking is already committed. Only recorded quotes are known
  pipeline, and only the quoted rental total is forecast — late,
  damage, cleaning and delivery are not.
- `report maintenance-forecast [--at TIME] [--within-days N]
  [--trend-window-days N] [--asset CODE]` projects each active
  service plan by both clocks: the time interval exactly as
  `service-plan due` computes it, and the meter interval projected
  from the meter log's recent rate, rounded up to the second. Fewer
  than two readings, or a flat meter, gives no projection rather
  than an invented date; plans beyond the horizon and plans with no
  forecastable instant are counted, never dropped. Estimated cost
  is the mean of completed orders, narrowing asset-and-kind to
  fleet-and-kind to asset-any-kind, with its basis and sample count
  stated; no history is a `null` estimate counted as unknown, never
  a fabricated zero. A covering open order is flagged and excluded
  from the uncovered estimate. The command exits 1 when work is
  overdue or due.

## Utilization trend, condition and replacement

- `report utilization-trend [--at TIME] [--weeks N]
  [--category CODE] [--idle-threshold-percent N]` reads complete
  Monday-to-Monday weeks ending at the current week's Monday, so
  the partial current week never dilutes the trend. Booked seconds
  merge overlapping lines on one asset, so utilization never
  exceeds 100%, while the line count still counts lines as
  recorded. The denominator is the current rentable fleet; retired
  and lost assets are excluded from both sides and counted, because
  there is no status history to judge past weeks by. Idle assets are
  those at or below the threshold share of the whole window,
  maintenance time included as idle — the status beside each asset
  says why. An empty-fleet category reports `null` percents.
- Scores, bands and weights in the condition and replacement
  reports are Kitward's own ranking conventions, invented for
  sorting and comparison inside one shop — not accounting measures
  or industry standards, and not an assessment to show a lender or
  insurer. Every weight and threshold is stated beside its report.
  `report condition`, `report deterioration` and
  `asset condition CODE` score each asset from 100 less three exact
  deductions: inspections (no inspection in the window, latest
  failure, failure share), damage (the larger of inspection and
  claim damage, never both for one incident, as twice its share of
  replacement cost), and missing condition photos. Bands are good,
  fair, poor and critical, decided on the exact score. Deterioration
  compares against the score one comparison period earlier over its
  own trailing window; an asset that did not exist then has no
  previous score and cannot deteriorate, and late-filed photos do
  not rewrite an earlier score. Both reports exit 1 when assets
  deteriorate.
- `report replacement [--at TIME] [--life-years N] [--min-score N]`
  and `asset replacement CODE` score age against the planning life,
  lifetime maintenance cost against replacement value, and downtime
  share, weighted 40/35/25. Retired and lost assets are scored and
  listed but never candidates; the candidate budget sums their
  replacement costs. It exits 1 when candidates exist. Condition
  asks whether an asset is being looked after; replacement asks
  whether keeping it still pays — read them together before
  disposing of anything.

## Lead time, operator activity, transfers and maintenance costs

- `report booking-lead-time --from TIME --to TIME` cohorts
  reservations by when they were **created**, counted once whatever
  their current status. Lead is start less creation in exact
  seconds, never clamped: a booking recorded after its nominal
  start has a negative lead and its own bucket. Same-day compares
  UTC calendar dates and is reported beside within-24-hours, because
  a 23:00 booking for 01:00 is one and not the other. Cancellation
  rate is cancelled over the whole created cohort, by lead bucket
  and by customer; confirmed lead and cancellation notice come from
  the audit trail, with missing audit rows counted, never assumed.
- `report operator-activity [--from TIME] [--to TIME]
  [--actor NAME] [--action ACTION] [--entity ENTITY]` counts audit
  events by actor, action, entity and UTC day, every breakdown
  reconciling to the event count, with registered-operator matches
  flagged. Outside strict operator mode an actor is claimed
  attribution, not identity proof: the report shows who the work
  was recorded under, not who proved they did it. Unreadable audit
  rows are counted and excluded, never window-placed by guess.
- `report transfers [--from TIME --to TIME] [--at TIME]` cohorts
  transfers by scheduled start. No dispatch or receipt instant is
  stored, so ages are scheduled ages and are named as such; depot
  rows are zero-filled and reconcile, and the command exits 1 on
  overdue planned or in-transit moves. `report transfer-pairs`
  flattens depot-pair movement for CSV.
- `report maintenance-costs --from TIME --to TIME` totals completed
  orders starting in the window — the same maintenance figure depot
  profit and budgets carry for that window — with downtime clipped
  to the window, cost per meter hour only where the meter log
  supports it (`null`, never invented), and repeat failures flagged
  by kind, exiting 1 when any repeat. Rental revenue beside an
  asset's costs is split evenly across lines, remainder to the
  first, so it reconciles with revenue's depot split.

## Breakdowns, behaviour and fleet health

The newer analytical reports reuse the same ledger figures; each
states its window and its honest limits rather than inventing data.

- `report revenue-by-category --from TIME --to TIME` splits the
  revenue window by category, depot, month and kind, every view
  summing back to the same total, gross and credits. The split rule
  is revenue's: even shares across reservation lines, remainder
  cents to the first line, line-less rentals `unattributed`.
  Category and depot are current register values, so reclassifying
  an asset moves its past revenue in this report.
- `report cash-flow --from TIME --to TIME [--customer CODE]` puts
  weekly cash beside billing: payments and deposits received are
  cash in, ordinary and deposit refunds cash out, write-offs are
  non-cash and shown separately. Receivables change and custody
  change are separate identities and never netted. It exits 1 when
  net cash is negative, and a window over 520 weeks is refused.
- `report seasonality --from TIME --to TIME` indexes booked time
  and revenue by month and weekday against the window's daily
  rate, with exact exposure per bucket so short months compare
  fairly. An untouched bucket's index is `null`, not zero demand.
- `report churn`, `report credit-score` and
  `report customer-lifetime` judge customers at an instant.
  Scores, bands and weights here are Kitward's own ranking
  conventions, invented for sorting and comparison inside one shop;
  they are not credit ratings, accounting measures or industry
  standards, and must not be shown to a customer, lender or insurer
  as an assessment of them. Churn bands flip on recency since the
  last completed return: at least `--at-risk-days` (default 90)
  whole days reads `at_risk`, at least `--churned-days` (default
  180) reads `churned`, boundaries inclusive on the worse side; set
  both to your shop's own cadence. A rental out or a confirmed
  future booking reads active however old the last return. The
  credit score is 100 points from four components — timeliness 40
  (amount-weighted; settling by the deadline earns the full share,
  each day late removes a sixtieth, zero at sixty days),
  completeness 25 (settled share of due-or-settled obligations),
  utilisation 20 (headroom against a positive credit limit, else
  overdue money against lifetime obligations) and write-off conduct
  15 (allocated write-offs remove twice their share of lifetime
  obligations, capped at the component) — banded excellent from
  85, good from 70, fair from 55, poor from 40, critical below,
  with confidence low under three obligations, medium under six,
  high from six. Obligations fall due `--payment-terms-days` after
  the rental's due instant; that flag's 14 is a starting value to
  replace with your shop's terms, and the value used is named in
  the output. Credit score needs payment evidence: no obligations
  means `unrated` with a `null` score, never a fabricated number.
  Lifetime value is net charges with custody beside it, and its
  projection repeats the trailing year, negative years included.
- `report late-returns --from TIME --to TIME` cohorts rentals by
  return instant and keeps raw lateness apart from billable late
  days past the grace period; charged, expected and variance
  cents show waivers as negative variance. It exits 1 while late
  or still-out-overdue rentals exist.
  `report damage-analytics --from TIME --to TIME` ranks assets by
  net damage charges beside inspection and claim figures; rates
  with no inspections or no settled claims stay `null`.
- `report downtime --from TIME --to TIME` attributes every
  downtime second to one cause, maintenance before transfer, so
  causes sum to downtime and overlap is shown, not double-counted.
  `report maintenance-backlog` ages open orders and scores
  priority from state, age and overdue days; retired assets are
  listed but not actionable. `report roi-ranking` ranks payback
  on exact fractions, with zero-cost assets last and `null`
  percents rather than invented infinity.
- `report elasticity` measures utilisation and revenue before and
  after each recorded rate change; an empty side is
  `insufficient_data` with named reasons. `report
  occupancy-forecast` projects committed occupancy per depot and
  category cell. `report transfer-suggestions` proposes fleet
  moves from demand share and caller capacity limits, naming
  movable assets only and leaving unmovable surplus visible; it
  exits 1 when moves are suggested. `report depot-benchmark`
  ranks depots against the fleet benchmark composed from the
  scorecard, renormalising its composite over measured components
  only, so an unmeasured depot is `unrated`, never scored zero.

## Concentration, waterfall and working capital

Three reports read the money from above, and each reconciles with
the windowed reports rather than restating them:

- `report revenue-concentration --from TIME --to TIME [--limit N]`
  measures how much of the window's **gross** billed revenue sits
  with how few customers, categories and depots: shares, HHI,
  normalised HHI, Gini, effective entity count and the Pareto
  counts (entities to 50, 80 and 90 percent). Gross is the basis
  because credits would let a heavily credited customer look small;
  a net HHI is shown beside it and is `null`, with its reason, when
  an entity's net is negative or the total is not positive. Totals
  gross, credits and net equal the waterfall's for the same window,
  and net equals revenue's total. Registered-but-quiet entities are
  counted at zero, so a Gini over customers and a Gini over depots
  are not the same population and should not be compared as if they
  were.
- `report profit-waterfall --from TIME --to TIME` walks gross billed
  revenue down in seven steps: less credits is net revenue, less
  completed maintenance is gross profit, less write-offs is
  operating profit, each step signed with its running cumulative and
  its percent of gross and of net. Net revenue and charge count
  equal revenue's; gross profit equals depot profit's total profit,
  because both count `done` maintenance starting in the window.
  Write-offs are bad-debt expense recognised when recorded, so a
  write-off of last year's billing lands in this window's walk —
  the cohort mismatch is stated, not smoothed. Depot rows reconcile
  to the fleet, with write-offs whole on `unattributed` rather than
  guessed into a depot, and months each recognise their own items.
  Procurement ordered, committed maintenance and cash collected are
  memo figures beside the walk, never subtracted: buying fleet is
  capital, and cash is not profit. Margins are `null` when net
  revenue is not positive.
- `report working-capital [--at TIME] [--trailing-days N]
  [--months N] [--limit N]` is a stock at an instant, reconstructed
  from recording times so a past instant reproduces that day.
  Receivables are positive customer balances, customer credit is
  negative balances at their magnitude, and deposit custody held is
  a liability beside them, never netted: current assets less
  current liabilities is net working capital, with the current
  ratio banded strong, adequate, tight, strained or unrated.
  Purchase obligations sit beside the position, not inside it —
  received value and unreceived commitments separately, because no
  vendor-payment data exists to say what is actually still owed —
  with working capital after each shown so the exposure is visible.
  Days sales outstanding divides receivables by trailing net billed;
  with nothing billed it is `null`, not zero days. The monthly
  trend is the operating snapshot at month ends; purchase
  obligations are excluded from it because received quantities
  cannot rewind.

## Customers over time: segments, retention and payment behaviour

- `report customer-segments [--at TIME] [--limit N]` scores every
  customer with a completed rental on recency, frequency and
  monetary value, 1 to 5 by exact midrank position with ties
  sharing a score, and names the segment the three scores land in —
  champions, loyal, at risk, can't lose, lost and the rest.
  Customers with nothing completed are `never_rented`, outside the
  ladder, and a hire still out rates nobody yet. Monetary is net
  charges recorded by the instant, custody excluded, and the
  segment money sums back to the totals. Scores are relative to
  this fleet's customers at this instant: a champion in a weak
  ledger is still only the best of that ledger, and adding one
  strong customer can demote others without their behaviour
  changing.
- `report customer-retention [--at TIME] [--limit N]` cohorts
  customers by the month of their first **completed** rental and
  reads each cohort's curve month by month: retained means at least
  one completed rental checked out that month. Offset zero is 100%
  by construction. The month containing the instant is partial,
  flagged as such, and excluded from the `by_offset` headline curve,
  so a young month never drags the average down. Spend is net
  charges on the cell's completed rentals recorded by the instant,
  attributed to checkout month. A hire still out acquires nobody,
  and a return after the instant is invisible, so a past instant
  reproduces that day exactly.
- `report payment-behaviour --from TIME --to TIME
  [--customer CODE] [--limit N]` cohorts rentals by return and
  measures how they were settled: days to settle, method mix, gaps
  between payments, deposit refund lag, and the share still owing.
  It answers how customers pay, where aging answers what is owed
  now; a customer can be current in aging and slow in behaviour.
- `report booking-cancellations --from TIME --to TIME` cohorts
  reservations by creation and reads cancellation rate and notice
  against lead time, customer, depot and category, so a depot whose
  bookings cancel late is visible beside the lead-time report's
  created cohort.

## Fleet shape: demand, mix, health and efficiency

- `report demand-patterns --from TIME --to TIME [--category CODE]
  [--depot CODE]` cohorts confirmed and fulfilled reservations by
  start and reads the shape of demand: hour and weekday buckets,
  duration bands, business-hours and weekend shares, quoted cents
  per asset-day. Every view reconciles to the same reservations,
  lines, asset-seconds and quoted total. It describes when demand
  arrives, not whether the fleet met it — read it with the forecast
  before changing opening hours or fleet size.
- `report fleet-mix --from TIME --to TIME [--depot CODE]
  [--target-utilization-percent N] [--limit N]` recommends a fleet
  size per category: the smallest fleet meeting both the target
  utilisation on average demand and the peak concurrent demand
  observed, with scenarios for one fewer, current, one more and
  recommended so the trade-off is visible. Zero demand recommends
  zero; nothing is floored at one to spare feelings. The capital
  delta values the change at average replacement cost. A category
  can be quiet on average and still hold its size on peak, which is
  the report working, not contradicting itself. Capacity counts
  rentable assets from when they entered service, so a window
  before registration has no capacity to divide by.
- `report asset-health [--at TIME] [--window-days N]
  [--life-years N]` scores each asset out of 100 across inspection
  recency and result, damage against replacement cost, service
  clocks, open maintenance and age, banded healthy, watch, at risk
  and critical on the exact score. Condition asks whether an asset
  is being looked after; health folds in whether its service clocks
  and open work say it is ready. Retired and lost assets are scored
  but never actionable, and the critical and attention worklists
  name actionable assets only.
- `report asset-age-profile [--at TIME] [--life-years N]` bands the
  fleet by age against planning life, value-weighted, with
  past-life assets named; read it with replacement before a budget
  round, because a young fleet by count can be old by value.
- `report kit-utilization --from TIME --to TIME [--kit CODE]`
  separates whole-kit, any-component and partial use, so a kit that
  only ever rents one component is visible as idle capital.
- `report service-compliance [--at TIME] [--grace-days N]` judges
  every active service plan against both its clocks at the instant:
  overdue, due within grace, due but covered by an open order,
  compliant, or not applicable for retired and lost assets.
  Compliance counts compliant plus due-covered over judged plans;
  on-schedule counts compliant only; working assets with no plan
  are a coverage gap beside the rates, never folded into them.
  Meter-due has no grace, however generous the time grace is.
  History gaps between completed services are judged on time
  within interval plus grace, with the first service unjudged.
- `report price-optimization [--at TIME] [--window-days N]
  [--max-change-percent N]` suggests a rate move per rentable
  asset. Where recorded rate changes measured an elasticity, the
  suggestion is modelled on it, capped by how many changes support
  the estimate; where they did not, it falls back to directional
  utilisation bands and says so. Perverse (non-negative) elasticity
  is ignored and named, zero demand is not priced by elasticity,
  and a zero rate is a `set_rate` at the category median or
  `insufficient_data`. Suggestions post nothing and change no rate;
  the projected gain is a model over trailing demand, not a promise.
- `report depot-efficiency --from TIME --to TIME [--limit N]`
  ranks depots on revenue, utilisation, maintenance burden and
  overdue performance over the window, composed from the same
  figures the scorecard and benchmark carry, so a depot cannot be
  efficient here and failing there on different arithmetic.

Each of these has a `-rows` variant flattening the same figures for
CSV or table output, with identical numbers.

## Margin, quality, acquisition and idle capital

The newest reports keep the same discipline: every figure either
reconciles with a report above or is named as a model beside them.

- `report margin-analysis --from TIME --to TIME [--limit N]` walks
  the window like the waterfall — gross billed, credits, net,
  completed maintenance, write-offs, operating profit — and sets it
  against the prior window of equal length, with a driver bridge
  whose four impacts sum to the operating change. Its net and
  operating figures equal the waterfall's for the same window; the
  comparison is only as honest as the prior window, so a first
  month compares against silence and says so in growth percents of
  `null`, never infinity.
- `report revenue-quality --from TIME --to TIME [--at TIME]` scores
  the window's billing out of 100: collection, core mix (rental and
  delivery against late, damage and cleaning friction), leakage
  from credits and write-offs, and repeat-customer share. Cash
  collected is linked payments less ordinary refunds judged at the
  instant; deposit movement is a memo figure, never cash. Net,
  gross and charge count equal revenue's; outstanding is net less
  cash less write-offs, the same identity balances carry.
- `report rental-profitability --from TIME --to TIME` cohorts
  rentals by checkout, so its net is the cohort's charges whenever
  recorded — compare it with revenue only when every charge fell
  inside the window. Direct costs are modelled depreciation over
  the hire, write-offs and unrecovered damage; maintenance is
  deliberately absent because orders hang off assets, not hires.
  Settlement and custody sit beside profit, never inside it, and a
  hire still out is flagged provisional.
- `report customer-acquisition [--at TIME]` cohorts customers by
  registration month and reads conversion to a first completed
  rental, speed to that hire, and new against returning revenue by
  acquisition month. A hire still out acquires nobody yet, the same
  rule retention uses, and no marketing cost exists in the ledger,
  so none is invented: this is conversion and value, not CAC. A
  first checkout recorded before registration — direct database
  writes only — is counted with its negative wait shown, never
  clamped into a fast conversion.
- `report customer-value-matrix [--at TIME]` places rated
  customers by share of rated lifetime value against recent trend:
  high is at least a tenth, medium at least a fiftieth, decided on
  exact fractions, and growth is recent year against prior year
  with new customers named rather than scored. Lifetime value
  equals the lifetime and segments monetary totals at the same
  instant; when rated value is not positive every share is `null`
  and every band low, because a share of nothing is not a ranking.
- `report asset-ageing [--at TIME] [--stale-days N]` reads the idle
  clock, not the calendar: days since last return, never-hired
  assets ageing from in-service in their own bucket, out-on-hire at
  zero. Forgone list value prices idle time at the current daily
  rate as a memo of scale, never booked revenue, and capital at
  risk is the stale fleet's replacement value. Chronological age
  is the age profile's question; ageing asks what has stopped
  earning.
- `report asset-utilization-gap --from TIME --to TIME
  [--target-utilization-percent N]` splits each rentable asset's
  exposure exactly into booked, maintenance, transfer and idle, so
  the four always sum to exposure, and measures the shortfall
  against the target without netting one asset's surplus against
  another's gap. The part of the gap downtime explains is shown
  separately from plain lack of demand, and lost revenue is a
  labelled estimate at the current rate.
- `report depot-load-balance --from TIME --to TIME` compares each
  depot's busy rate with its fair share of fleet load: an index of
  100 is exactly fair, and the imbalance percent is the positive
  excess over fleet busy time. One depot is balanced by
  construction; the report earns its keep from the second depot on,
  read with transfer suggestions before moving anything.
- `report seasonal-demand`, `report demand-forecast` and
  `report customer-churn-risk` are models over recorded history
  like the other forecasts: seasonal indices with exact exposure,
  a daily forecast with measured backtest error beside it rather
  than a confidence interval, and churn-risk scores whose reasons
  are named per customer. `report asset-reliability`,
  `report asset-turnover`, `report maintenance-roi`,
  `report booking-funnel`, `report capacity-planning`,
  `report cash-conversion`, `report depot-throughput` and
  `report customer-profitability-trend` each state their window
  and reconcile their money with the reports above; where a figure
  is estimated — lost revenue, payback, committed supply — the
  report labels it, and a `null` means no basis, never zero.

Each has a `-rows` variant flattening the same figures for CSV or
table output, with identical numbers.

## Realization, risk, availability and renewal

The reports added since keep the same rule: a figure either
reconciles with a report above or is named as a score or a model
beside them, with its basis stated.

- `report price-realization --from TIME --to TIME` cohorts rentals
  by checkout and compares three prices: list (snapshotted daily
  rate times billable days, so a later rate change never rewrites
  it), the stored quote, and realized net `rental`-kind charges
  whenever recorded. Late, damage, cleaning and delivery sit
  beside realization, never inside it, so realized plus those
  other charges is the cohort's billed total. Above 100% is a
  premium — usually extension charges — named, never clamped, and
  a hire still out is provisional. Depot and category views split
  each rental's charges across its lines by the revenue rule and
  sum back to the fleet; a depot filter keeps only matching lines
  and their share, so a filtered total is a share of rentals, not
  whole rentals.
- `report discount-effectiveness --from TIME --to TIME` cohorts
  reservations by creation and reads list less quote as the
  discount, with uplifts carried gross beside gross discounts
  rather than netted away. Bands report conversion from the audit
  trail — confirmed then cancelled still converted — completion,
  cancellation, realized revenue per line-day and cash collection,
  against the undiscounted cohort as baseline. That comparison is
  association, not causation: discounted bookings differ in mix,
  and nothing here estimates what the same booking would have done
  at list price. Discount-code uses sit beside the quote figures,
  never added, because a code folded into a booking already sits
  inside its quoted total.
- `report cost-structure --from TIME --to TIME` states what
  recorded operating cost is made of: completed maintenance
  starting in the window, credits at their magnitude, and
  write-offs recorded in the window. Gross and net revenue equal
  revenue's for the same window, and operating profit is net less
  maintenance less write-offs — the waterfall's figure, reached by
  naming the costs. Credits and write-offs name a customer, not an
  asset, so depot and category views carry them `unattributed` and
  still reconcile. Committed maintenance and procurement ordered
  are memo figures beside the total, never inside it, and there is
  no payroll, rent or fuel ledger, so none is invented: a lean
  band means recorded cost is lean, not that the business is.
- `report booking-quality --from TIME --to TIME` cohorts
  reservations by creation and scores how cleanly each booking
  ran: completion, checkout and return punctuality past the
  two-hour grace, condition friction against the quote,
  settlement in cash with write-offs never reading as paid, and
  quote accuracy. Components not yet judgeable renormalise out,
  so a booking still out is provisional rather than punished for
  a return that has not happened; a cancelled booking scores its
  completion honestly at the bottom. Quoted, billed, cash and
  outstanding totals reconcile with the ledger for the cohort,
  and returned-deposit outstanding is custody awaiting refund,
  beside the score.
- `report customer-payment-risk [--at TIME]` replays charges and
  settlements first-in-first-out, so arrears age measures real
  open lots rather than the net balance: a credit settles oldest
  lots without being cash, an ordinary refund reopens lots, and
  open less unallocated always equals the balance. The score
  weights arrears age, exposure against credit limit or lifetime
  billing, settlement speed within thirty days, write-off history
  and overdue share; expected loss weights the balance owed by
  the exact score and is a ranking aid, not a provision.
  `report customer-concentration --from TIME --to TIME` asks the
  dependency question across exposures at once — window net
  revenue, receivables and forward pipeline scored, deposit
  custody reported but never scored because it is the customer's
  money — with loss scenarios stating exactly what removing the
  largest customers would take. Read the two together: risk says
  whose balance may not arrive, concentration says how much of
  the business rides on them arriving.
- `report customer-service-quality --from TIME --to TIME` cohorts
  rentals by return and scores the service each customer
  received: survey satisfaction where surveys exist, condition
  friction, billing fairness against the quote, delivery
  reliability and dispute-free rentals. Unjudgeable components
  renormalise out, so silence is flagged `no_surveys`, never
  punished as dissatisfaction, and a customer with nothing
  returned is unrated. Friction may reflect the customer's own
  damage as much as service, which is why satisfaction carries
  the largest weight; surveys and claims read as they stand today,
  so a late survey restates the window it belongs to.
- `report fleet-availability [--at TIME]` is the counter question:
  every rentable asset in exactly one state at the instant —
  out, in maintenance, in transit, transfer planned, reserved or
  available — and exact available asset-seconds over the horizon
  from merged blocks. An unreturned rental blocks to the horizon
  end; its due instant is an expectation beside the figures, not
  a promise, and overdue blocks are flagged. Maintenance status
  with no open order covering the instant means an unknown return
  and blocks the whole horizon rather than reading as free.
  `report depot-inventory [--at TIME]` is physical position
  instead: on hand, out on hire and in transit partition each
  depot's homed fleet exactly on count, replacement value and
  daily-rate potential, with inbound and planned moves beside the
  piles. A reserved asset that has not gone out is still on hand
  in inventory and still not available at the counter; the two
  reports disagreeing on that asset is both of them being right.
  `report depot-capacity-utilization --from TIME --to TIME
  --limits-file FILE` time-weights that physical presence against
  caller limits — peak occupancy and time over limit, pooled
  peaks swept from presence intervals rather than summed from
  cell peaks. Absent limits read unlimited with utilisation
  `null`; a zero limit means none here.
- `report maintenance-effectiveness --from TIME --to TIME` judges
  the outcome of completed orders rather than their price:
  preventive work is kind matching a service-plan name, first-time
  fix means no corrective order started within the repeat window
  after the order ended, and orders whose repeat window runs past
  the window end are unjudged, never assumed fixed. Planned share,
  repeat failures and availability complete the score; read it
  with maintenance costs and ROI before concluding upkeep is
  cheap or dear, because effective work can cost more and still
  pay.
- `report fleet-renewal [--at TIME] [--life-years N]
  [--horizon-years N]` is the capital calendar beside replacement
  scoring: each rentable asset falls due at in-service plus the
  planning life, bucketed overdue, by horizon year, or beyond,
  with cumulative replacement cents reconciling to the fleet.
  The annualised budget spreads the backlog and horizon evenly as
  a planning average, never a promise that any single year costs
  that much; the peak bucket beside it shows how uneven the real
  schedule is. Retired and lost assets are excluded and counted,
  because renewing them is a disposal decision.
- `report depot-growth --from TIME --to TIME` compares the window
  with the equal window before it — never unequal spans — on
  revenue split by the revenue rule, booked time merged per
  asset, hires, fleet and revenue per asset. Growth percents are
  `null` when the prior figure is not positive, and the
  annualised rate appears only for windows of at least ninety
  days. Home depot is the current register value, so a moved
  asset's past revenue follows it; read growth with load balance
  before crediting a depot for a transfer.
- `report revenue-forecast-accuracy [--at TIME]` backtests the
  revenue forecast at rolling Monday origins, reconstructing each
  forecast from the audit trail as it stood at that origin, so the
  score carries no hindsight. Actual is net rental-kind charges
  on rentals starting in the target week; a booking cancelled
  after the origin scores its full quoted value as error and a
  walk-in booked after it scores as a miss, because both are what
  forecasting had to live with. Bias is signed — positive means
  the method under-forecasts — MAPE averages only entries with
  positive actual, and the persistence baseline beside it says
  whether the method beats repeating last week at all.
- `report working-capital-trend [--at TIME] [--months N]` closes
  each month with the working-capital snapshot at that month end,
  so closing receivables, custody and net working capital equal
  the headline report judged at the same instant, and the month's
  flows explain the movement exactly: change is billed net less
  settlements less deposits taken plus deposit refunds. Taking a
  deposit lowers net working capital because the till owes it
  back; that is custody arithmetic, not deteriorating trade.
  Purchase obligations stay absent, as in the snapshot trend,
  because received quantities cannot rewind.

Each has a `-rows` variant flattening the same figures for CSV or
table output, with identical numbers.

## Profitability, growth, wallet and trends

The newest reports keep the same discipline: recorded money
reconciles with the reports above, modelled money is named, and
custody never reads as revenue.

- `report category-profitability`, `report depot-profitability`
  and `report kit-profitability` (all `--from TIME --to TIME`)
  state profit as net revenue less completed maintenance, less
  modelled depreciation, less write-offs. Revenue composes from
  the revenue breakdown, so gross, credits and net reconcile
  cent-for-cent including the split rule and the `unattributed`
  row; depot rows plus unattributed equal the waterfall's walk,
  with write-offs unattributed because they name a customer.
  Depreciation is the one modelled figure — replacement value
  straight-line over the life you supply, for exposure inside the
  window — so economic profit is contribution after capital
  wear, still not full net profit: no payroll, rent or fuel
  ledger exists and none is invented. A kit collects its
  components' shares and distinguishes whole-kit hires from
  partial ones; overlapping kits can sum above the fleet, with
  window totals beside them. Depot profitability also compares
  the equal prior window, never unequal spans.
- `report revenue-growth --from TIME --to TIME` and
  `report customer-growth --from TIME --to TIME` compare the
  window with the equally long window before it on the recording
  basis. The fleet change decomposes exactly by charge kind and
  by volume against rate; growth percent is `null` where the
  prior figure is not positive — new revenue is `new`, never
  infinite percent, and vanished revenue is `lost`. Per-customer
  figures sum to the fleet net in each window, and contribution
  is `null` only when the fleet did not move at all.
- `report customer-wallet [--at TIME]` reads the settlement
  position the other way round: a positive balance is owed, a
  negative one is wallet credit held against future hires, and
  deposit custody sits beside the wallet, never inside it.
  Total customer funds and net exposure state the two together
  honestly — custody beside an amount owed is cover already
  held — and custody floors per rental, with over-refunded
  excess flagged rather than netted against another deposit.
  Judged at a past instant it reproduces that day's wallet.
- `report asset-lifecycle-cost [--at TIME]` is the whole-life
  account per asset: capital consumed (depreciation of
  replacement less salvage, capped at the base) plus completed
  maintenance, against net charges attributed by the split
  rule, with line-less charges unattributed beside the totals.
  Cost recovery, net position and per-booked-day figures are
  exact; remaining-life projections at lifetime run rates are
  labelled models, and an asset with no age gets none.
- `report depot-staffing --from TIME --to TIME` turns counter
  throughput into the staffing question with caller handling
  times and headcount: a depot absent from the mapping is
  `unrated`, never invented as zero, and required staff plans
  below full utilisation. `report maintenance-budget --from
  TIME --to TIME --budgets-file FILE` paces category spend
  against caller budgets — preventive work is kind matching a
  service-plan name, open orders are committed beside spend,
  an absent category has no budget while its spend still shows,
  and the projection is pacing arithmetic, not a forecast.
- The trend reports follow one figure across calendar months
  (or complete weeks for kits), zero-filled, with partly covered
  months flagged `complete: False` and never scaled up, silent
  months as real zeros, and direction from an exact
  least-squares slope against the figure's own scale — fewer
  than two active months is `insufficient_data`, not stable.
  `report asset-profitability-trend` months sum to the window's
  profit with unattributed beside; `report depot-revenue-trend`
  months sum to the revenue breakdown, split core, friction and
  other; `report customer-lifetime-trend` opening plus monthly
  increments equals closing lifetime value, with cash and
  custody beside billed value; `report asset-utilization-trend`
  splits each asset-month's exposure exactly into booked,
  maintenance, transfer and idle; `report category-demand-trend`
  reads direction on the monthly demand rate, never raw
  seconds, so short months are not punished; and
  `report kit-utilization-trend` partitions each complete week
  into whole-kit, partial and idle seconds. Current register
  values attribute the past throughout: a moved asset's history
  follows its present home, depot and category.
- The revenue trends (`report asset-revenue-trend`,
  `report customer-revenue-trend`, `report category-revenue-trend`
  and `report kit-revenue-trend`) follow billed money by its
  recording month, split by the house rule where lines carry it:
  gross and credits stay apart, core, friction and other mix
  reconciles to net, and line-less charges sit unattributed
  beside the fleet rather than vanishing. The customer view adds
  a trailing three-month rolling net and its annualised run
  rate — a run rate, not a forecast — and gross concentration,
  so credits cannot masquerade as dependence. A kit collects
  its components' shares whole against partial, and overlapping
  kits can sum above the window total, stated beside it.
- The profit trends (`report asset-profit-trend`,
  `report customer-profit-trend`, `report depot-profit-trend`,
  `report kit-profit-trend` and `report category-profit-trend`)
  follow monthly profit, and each names its own subtractions:
  asset and category profit is net less completed maintenance,
  modelled exposure depreciation and write-offs, with operating
  profit beside the asset view so the two reconcile; depot
  profit is the recorded walk only, gross profit less
  write-offs, with committed maintenance a memo and no
  depreciation modelled; kit profit wears its components for
  each month segment, so a silent month still bears wear; and
  customer profit charges write-offs
  and capital wear for hire time, maintenance deliberately
  excluded because orders hang off assets, not hires. Compare
  the views only after aligning those definitions — the same
  month legitimately carries different profits in each.
- The demand trends (`report asset-demand-trend`,
  `report customer-demand-trend`, `report depot-demand-trend`
  and `report kit-demand-trend`, with category demand above)
  follow gross booked line seconds clipped to each month,
  overlaps counting twice, so an overbooked month reads above
  full rather than being capped. Direction reads the monthly
  demand rate, never raw seconds. Every view of the same
  window totals the same demand seconds; they differ only in
  whose name the seconds sit under, and a multi-asset hire
  counts once per asset, customer, depot, kit component and
  category it touches, once in the fleet month.
- `report depot-utilization-trend` and
  `report category-utilization-trend` are the monthly booked
  utilisation counterparts of the asset trend: each month's
  exposure splits exactly into booked, maintenance, transfer
  and idle, attribution in that order, so utilisation never
  exceeds full. Exposure runs from registration, so an asset
  registered after the window is excluded and counted, an
  empty depot or category is `unrated` rather than zero, and
  a quiet month for a registered fleet is a real zero.
- The booking trends (`report asset-booking-trend`,
  `report customer-booking-trend`, `report depot-booking-trend`,
  `report kit-booking-trend` and
  `report category-booking-trend`) read the order book by
  creation month, whatever month the hire falls in and whatever
  became of it: a December booking for February is December
  activity, so a drying-up order book shows before utilisation
  moves. The status split sits beside the count, conversion
  and cancellation read against the whole cohort including
  drafts, and firm bookings alone carry booked time and quoted
  money, split across lines by the house rule in the asset,
  kit and category views and whole in the customer and depot
  views. Direction reads bookings per day of month exposure,
  never raw counts.
- The cancellation trends (`report asset-cancellation-trend`,
  `report customer-cancellation-trend`,
  `report depot-cancellation-trend`,
  `report kit-cancellation-trend` and
  `report category-cancellation-trend`) follow the loss rate
  on the same creation cohort: cancelled plus expired over
  every booking, drafts in the denominator and shown apart. A
  month with no bookings has no rate, never zero percent, and
  stays out of the slope. Released asset-days and lost quoted
  value sit beside the rate, and notice reads from the audit
  trail — a cancellation with no audit row is
  `unknown_notice`, never invented, and short notice is under
  forty-eight hours.
- The late trends (`report asset-late-trend` and
  `report customer-late-trend`) cohort rentals by return
  month: billable late days (whole days past due plus the
  two-hour grace) stay apart from raw overrun, expected late
  money is billable days at each line's snapshotted rate, and
  charged money is the ledger's late charges split across
  lines, so variance shows waivers and uneven splits rather
  than explaining them away. Rentals still out past due at the
  window end are the chase list beside the trend, never inside
  the rate, and a month with no returns has no rate.

Each has a `-rows` variant flattening the same figures for CSV or
table output, with identical numbers.

## The month-end checklist

Run the reports over the same window and prove, in order:

1. Revenue by kind and by depot each sum to the revenue total.
2. Tax charges total and count equal revenue's; each kind's net
   matches; the taxable base is revenue less non-taxable kinds, less
   any taxable adjustments already inside those nets.
3. Each customer's statement charge lines for the window sum, across
   customers, to revenue; each statement closes on the balance once
   movements after the window are accounted for.
4. Balances totals equal adjacent-window revenue summed, and
   settlements equal the tax report's net cash plus write-offs,
   summed over the same span.
5. Aging buckets sum to the outstanding balances total.
6. Depot profit revenue per depot equals revenue by depot; gross
   less delivery reversals is revenue; profit plus maintenance is
   revenue.
7. Budget maintenance spend per depot equals depot profit's
   maintenance cost for the month; attributed plus unattributed
   procurement equals the ordered total; grand spend is maintenance
   plus ordered procurement.
8. Custody reconciles through the opening figure: opening held plus
   deposits received less deposit refunds is closing held. Never
   compare a month's custody flow directly with custody held.
9. Profitability net and charge count equal revenue's for the same
   window; recorded discounts sit beside net and are never
   subtracted from it.
10. Scorecard revenue, maintenance and profit per depot equal depot
    profit's row for the same window; deposit aging remaining plus
    not-yet-held equals balances deposit held.
11. Maintenance costs for the window equal depot profit's and the
    budget's maintenance figure for the same span.
12. Forecasts state their basis: a revenue forecast with basis
    `none` expects nothing from open quotes, and a maintenance
    forecast with unknown estimates is missing history, not zero
    cost. Treat both as gaps to fill, not figures to quote.
13. The waterfall's net revenue and charge count equal revenue's,
    its gross profit equals depot profit's total, and its memo
    figures were never subtracted. Concentration totals gross,
    credits and net equal the waterfall's for the same window.
14. Working capital receivables equal the positive balances,
    custody held equals balances deposit held, and neither was
    netted against the other; purchase obligations sit beside the
    position until vendor payments exist to settle them.
15. Segment money sums to its totals and retention spend to its
    cohorts; both judge recorded money at their instant, so compare
    them with balances only at the same instant.
16. Margin analysis net and operating profit equal the waterfall's
    for the same window, and its driver bridge sums to the
    operating change against the prior equal window. Revenue
    quality net, gross and charge count equal revenue's, and its
    outstanding is net less cash less write-offs.
17. Rental profitability nets the checkout cohort's charges
    whenever recorded; compare it with revenue only when the
    cohort's charges all fell inside the window, and keep its
    modelled depreciation out of the waterfall.
18. Acquisition conversion counts a first completed rental only,
    value-matrix lifetime equals segments monetary at the same
    instant, ageing capital at risk is stale replacement value,
    and utilisation-gap booked plus maintenance plus transfer plus
    idle equals exposure asset by asset.
19. Price realization realized plus other charges equals the
    checkout cohort's billed total, and cost structure gross and
    net equal revenue's for the same window with operating profit
    equal to the waterfall's. Booking quality billed, cash and
    outstanding reconcile for its created cohort, with deposit
    custody beside the score.
20. Payment risk open less unallocated equals each balance, and
    concentration net, receivables and custody equal the windowed
    revenue, positive balances and deposit held at the window
    end. Service quality renormalises unjudgeable components;
    an unrated customer is missing evidence, not bad service.
21. Fleet availability states partition the rentable fleet and
    inventory piles partition each depot's homed fleet, while a
    reserved asset reads on hand in one and unavailable in the
    other. Renewal buckets and cumulative cents reconcile to the
    fleet, growth compares equal windows only, forecast accuracy
    carries no hindsight, and each working-capital-trend month's
    flows explain its change exactly.
22. Category, depot and kit profitability net equals the revenue
    breakdown's for the same window, depot operating profit
    equals the waterfall's, and depreciation is the only modelled
    subtraction; kit totals may exceed the fleet only through
    overlapping components, stated beside the window totals.
23. Revenue growth kind changes sum to the fleet change and
    customer growth sums to fleet net in both windows, with
    `null` growth wherever the prior figure is not positive.
    Wallet owed less credit equals summed balances, funds and
    exposure are the per-customer sums, and custody was never
    netted into either.
24. Trend months sum to their window totals — profit, depot
    revenue, lifetime increments, demand seconds — with partial
    months flagged and silent months zero; lifecycle attributed
    plus unattributed equals every charge to the instant, and
    staffing and maintenance-budget figures rest on the caller
    mappings supplied, absent entries unrated or unbudgeted,
    never zero.
25. Revenue-trend gross, credits and net equal revenue's for
    the same window in the asset, customer and category views,
    core plus friction plus other equals net, and kit-attributed
    may exceed the window only through overlapping components.
    The customer rolling net is the last three months summed,
    and its run rate is exactly four times that, never a
    forecast.
26. Profit trends reconcile only within their own definitions:
    asset operating profit less depreciation equals asset
    profit, depot operating profit equals the waterfall's,
    category months compose the category profitability walk,
    kit profit carries month-segment wear, and customer profit
    carries
    hire-time wear with no maintenance. A difference between
    views is a definition to align, not an error to chase.
27. Demand-trend totals agree across asset, customer, depot,
    kit and category views for the same window, and
    utilisation-trend booked plus maintenance plus transfer
    plus idle equals exposure in every depot, category and
    asset month, with excluded assets counted beside.
28. Booking-trend months follow creation, not hire: the
    customer and depot totals count each booking once at whole
    quoted value, asset and category quoted shares partition
    the firm quoted total, and a booking created outside the
    window never appears because its hire falls inside.
29. Cancellation-trend rates read on the booking cohort with
    drafts in the denominator, released days and lost quoted
    value reconcile to the cancelled bookings, and
    `unknown_notice` is missing evidence, not short notice.
30. Late-trend expected money is billable days at snapshotted
    rates and charged money is the ledger's late charges;
    variance is reported, never netted away, and still-out
    rentals sit beside the rate, not inside it.

Differences that are expected, and are not errors: monthly tax
rounding against period tax; depot profit's gross against tax gross,
differing by non-delivery credits; a windowed statement closing away
from the all-time balance when charges fall outside the window;
budget grand spend against profit, which measure spend and income
respectively; and any `unattributed` figure, which is a real ledger
shape to investigate rather than a rounding difference.

## The other reports

The remaining reports describe operations rather than money, and each
windows on the instant its subject happens:

- `report utilization` and the calendar reports (`calendar`,
  `occupancy`, `fleet-calendar`) window on booked time, clipped to
  the window, counting confirmed and fulfilled reservations only. An
  extended hire counts its extended days. Compare utilization and
  its trend with `report forecast` before buying more fleet.
- `report overdue` lists rentals still out past due, with deposits
  held; `report history` and `report asset-roi` give one asset's
  trail and its lifetime revenue against maintenance cost and
  replacement value.
- `report depreciation`, `book-value`, `fleet-valuation` and
  `valuation-history` model book value from replacement cost and
  in-service date under a method, life and salvage percent you
  supply. They are valuation models, like the tax report: changing
  the terms restates the model and posts nothing.
- `report usage` reads the meter and fuel log and exits 1 on
  anomalies; `report capacity` compares current and projected depot
  holdings with caller-supplied limits and exits 1 when over;
  `report disposals` totals proceeds, book value and gain or loss
  for completed disposals in the window.

Exit codes throughout: `0` answered, `1` a real negative answer such
as a shortage, an over-budget month, anomalies found, refunds
awaiting, deteriorating assets or replacement candidates, `2`
unusable input such as a naive timestamp, a malformed budgets file
or a depot named in one that does not exist, where nothing was
written and the fix is in what you typed.
Reports never write, so a report that exits 1 has still answered;
read its output before treating the exit code as a failure.
