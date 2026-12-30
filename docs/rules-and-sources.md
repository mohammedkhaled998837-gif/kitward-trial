# Rules and their sources

Every rule, rate, limit and file format in Kitward falls into one of three
classes. Nothing in the third class is a universal rule, and nothing in the
second class is presented as law.

1. **Sourced** — a law, a standard, or a known program's file format, with a
   link.
2. **Shop choice** — the hire shop's own policy or price. Kitward records
   the value the shop enters; it does not supply one.
3. **Named country setting required** — the rule belongs to one country (or
   city), so it must be entered as a setting named for that place before it
   is used. Until then its state is "not set", never a silent default.

## Tax and invoices

| Rule | Class | Source or owner |
| --- | --- | --- |
| VAT / sales-tax rate on a hire | Named country setting | Each country sets its own rates; in the EU member states set standard and reduced rates themselves: https://taxation-customs.ec.europa.eu/taxation/vat/vat-directive/vat-rates_en |
| Whether hire of equipment is standard-rated, reduced-rated or exempt | Named country setting | Same source as above; the category is the country's, not Kitward's |
| Invoice contents, sequential numbering, retention of invoice copies | Named country setting | EU invoicing requirements as an example of one market's rules: https://taxation-customs.ec.europa.eu/taxation/vat/vat-businesses/invoicing_en |
| Credit notes and correcting an issued invoice | Named country setting | Same invoicing source; correction rules are local |
| Tax registration number format and invoice language | Named country setting | Local tax authority of the named country |
| The 10% tax in examples and tests | Shop choice (example) | An example shop's chosen rate to show the arithmetic. It is not a universal rate and not any named country's rate |
| Payment terms days on an invoice | Shop choice | Agreed between shop and customer, within any local late-payment law the shop must check itself |

Tax percent and payment terms have no default. Until your shop enters
its country's tax rate and its own payment terms, the invoice shows
both as not set and no tax figure is presented as your rate. Pass
`--tax-percent` with your country's rate and `--terms-days` with your
terms.

Kitward's modelled tax on an invoice is a calculation aid. It does not make
an invoice compliant with any country's law; compliance needs the named
country setting above, filled in from that country's rules.

## Deposits, damage and cleaning

| Rule | Class | Source or owner |
| --- | --- | --- |
| Deposit amount per asset (100.00 in the quick start) | Shop choice (example) | The example shop's chosen amount for that drill. Your shop sets its own per asset |
| Holding a deposit as the customer's money in custody, separate from money owed | Shop choice, recorded faithfully | Kitward keeps held deposits out of the balance until refunded or recorded as a payment; whether custody must be in a separate account is local law |
| Refunding the deposit after return, never more than was held | Shop choice within local law | Rules on how quickly deposits must be returned, and what may be kept, are consumer/contract law in many places — a named country setting if the shop relies on them |
| Deducting damage from the deposit | Shop choice within local law | The damage amount is entered by the clerk; what proof is needed and what may be deducted is local law and the hire contract |
| Damage charge amount | Shop choice | Entered at return from the shop's inspection and repair cost |
| Cleaning charge amount | Shop choice | Entered at return; a fixed cleaning fee is the shop's published policy, not a standard |
| Replacement value charged for a lost asset | Shop choice | The value the shop recorded on the asset, within the hire contract and local law |

## Late returns and hire periods

| Rule | Class | Source or owner |
| --- | --- | --- |
| Two-hour grace on the last day, then whole days | Shop choice | Kitward's billing convention, stated in the README so the customer can be told. It is not a legal grace period |
| Late days billed at the daily rate, no multiplier | Shop choice | A late multiplier, if the shop wants one, is its policy and must be in the hire contract; local consumer law may cap it |
| Daily rate, weekend or long-hire pricing | Shop choice | The shop's price list |
| Which days are the weekend, and in which timezone | Shop choice | Weekend uplift applies to billable days starting on the weekend days your shop names (`--weekend-days`), in your shop's timezone (`--weekend-timezone`, an IANA name: https://www.iana.org/time-zones). Kitward does not assume Saturday and Sunday, and does not judge the weekend in UTC unless your shop is on UTC. Limitation: with no weekend named, uplift still prices Saturday and Sunday in UTC and the quote names that limit in `weekend_definition` |
| Cancellation terms and no-show charges | Shop choice within local law | Set in the hire contract; consumer cancellation rights are local |
| How long a quote is honoured | Shop choice | The period the shop states when sending it, entered with `--validity-hours` (a named input limit of 1 to 8760 hours). Kitward supplies no standard validity: with none entered, `valid_until` reads as not set |

## Customers, credit and discounts

| Rule | Class | Source or owner |
| --- | --- | --- |
| Credit limit per customer (0 = no limit enforced) | Shop choice | The shop's credit policy for that customer |
| Blocking a customer from new bookings | Shop choice | The shop's decision; existing rentals and balances stay visible |
| Discount codes, customer rate cards, long-rental discount | Shop choice | The shop's promotions, with the validity and minimum spend the shop sets |
| Instalment plans and write-offs | Shop choice within local law | Agreed with the customer; debt-collection and write-off tax treatment are local |

## Money and currency

| Rule | Class | Source or owner |
| --- | --- | --- |
| Currency code for the shop's money | Shop choice, coded by standard | ISO 4217 currency codes: https://help.iso.org/en/articles/376283-iso-4217-international-currency-codes-for-clarity-and-consistency-in-global-trade |
| Amounts as plain decimals with at most two places | **Limitation, stated plainly** | Kitward assumes a two-decimal currency. Currencies with no minor unit (for example JPY) or three decimals (for example KWD) are not handled correctly today; do not use Kitward for them until that changes |
| Exact-cent arithmetic, no fractional cents | Internal design | Chosen so totals never drift; it is Kitward's design, not an external rule |

## Files, dates and retention

| Rule | Class | Source or owner |
| --- | --- | --- |
| CSV file format | Sourced | RFC 4180: https://www.rfc-editor.org/rfc/rfc4180 |
| Import/export column names | Kitward's own specification | Documented by the files in `examples/`; the delimiter and decimal mark in a spreadsheet export depend on the user's locale settings and are the user's choice to match |
| Times stored in UTC with an explicit offset, naive times refused | Internal design | Chosen so a due time is never guessed; the shop enters times in its own timezone with the offset |
| Data-retention periods and archive candidates | Shop choice within local law | How long invoices, contracts and customer records must be kept is local tax/privacy law — a named country setting if the shop relies on a period. Kitward only reports candidates; it deletes nothing on a schedule of its own |
| Depreciation method and disposal | Shop choice with its accountant | Accounting and tax treatment are local; Kitward records the figures the shop enters |
| Database file kept owner-only (`0600`) | Internal design | A security choice, not a legal requirement |

## Scores, bands and analytic weights

Scores, bands and weights in reports are Kitward's own ranking
conventions, invented for sorting and comparison inside one shop.
They are not credit ratings, accounting measures or industry
standards, must not be shown to a customer, lender or insurer as an
assessment of them, and every weight and threshold is stated beside
its report. The named conventions are:

| Report | Class | Weights / thresholds (Kitward's own, stated at the report) |
| --- | --- | --- |
| Margin analysis target | Shop choice | Enter your own target margin (`--target-margin-percent`); Kitward supplies none, and without one the target fields read as not set. Bands sit 10 points either side of the entered target |
| Discount-depth bands | Internal design | Shallow to 10%, standard to 25%, deep to 50%, extreme beyond; a band is assessed only with at least three bookings |
| Customer payment risk | Internal design | Arrears age 30 (full at 90 days), exposure 25, settlement speed 20 (cash within 30 days of charge), write-off history 15, overdue share 10 |
| Replacement score | Internal design | Age, maintenance cost and downtime weighted 40/35/25 |
| Condition score | Internal design | 100 less inspection, damage and missing-photo deductions; bands good/fair/poor/critical on the exact score |
| Customer-value bands | Internal design | High at least a tenth of rated lifetime value, medium at least a fiftieth |
| Annualised growth | Internal design | Shown only for windows of at least ninety days |
| Cash-flow window | Internal design (named input limit) | Windows over 520 weeks are refused |
| Trend direction | Internal design | Improving/declining beyond five percent of mean absolute monthly net per month, stable inside it |
| Churn bands | Shop choice with named defaults | `at_risk` from `--at-risk-days` (default 90) since the last completed return, `churned` from `--churned-days` (default 180), boundaries inclusive; set both to your shop's cadence |
| Credit score | Internal design | Timeliness 40 (zero at sixty days late), completeness 25, utilisation 20, write-off conduct 15; bands excellent 85, good 70, fair 55, poor 40; confidence low under three obligations, medium under six, high from six. Obligations fall due after the `--payment-terms-days` you enter (named in the output) |

## Before you rely on a number

1. Name your country (and city, where a local charge applies).
2. Enter its tax rate, invoice requirements and deposit/consumer rules as
   settings named for that place, from the official source.
3. Replace every example amount — tax, deposit, rates, credit limits — with
   your shop's own.
4. Check your currency has two decimal places; if it does not, Kitward's
   amounts will not mean what you think they mean.
