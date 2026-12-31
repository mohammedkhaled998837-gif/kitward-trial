"""Period tax summary over the rental ledger.

Like :mod:`kitward.reports`, this is a read-only report: money stays in
integer cents, the window is half-open ``[starts_at, ends_at)`` on the
``created_at`` instant of each charge and payment, and instants may be
aware datetimes or ISO-8601 text with an explicit offset. Back-to-back
periods therefore never double count a row.

The tax figure is a model, not a ledger entry: nothing is posted, and
the rate is supplied by the caller as a whole percent, exactly as on an
invoice (see :mod:`kitward.invoices`). A charge taxed as recorded
(an addition answered taxed, a late fee answered untaxed) counts by
that answer; charges written before the answer was recorded keep the
historical kind rule, every kind taxable except ``other``. Negative
charges are adjustments: taxable adjustments
reduce the taxable base, and the base is floored at zero so a period
whose credits outweigh its taxable charges owes no tax and is owed no
tax credit by this report. Tax is ``percent_of`` the base, rounded half
away from zero.

Deposit money is custody, not income: deposits received and deposit
refunds (``refund`` payments whose note begins ``deposit refund``, the
ledger marker) are reported separately and never enter payments
received, refunds or net cash.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.errors import ValidationError
from kitward.ledger import CHARGE_KINDS
from kitward.money import percent_of
from kitward.reports import Instant, _instant_text, _window
from kitward.store import Store
from kitward.timeparse import UTC as UTC
from kitward.timeparse import format_instant
from kitward.validation import require_int

TAXABLE_KINDS = ("rental", "late", "damage", "cleaning", "delivery")
NON_TAXABLE_KINDS = tuple(kind for kind in CHARGE_KINDS if kind not in TAXABLE_KINDS)


def finish_tax_cell(cell: dict[str, Any], tax_percent: int, *, derive: bool = False) -> None:
    """Floor the base at zero and model tax for one bucket-month cell.

    With ``derive`` the net and charges total are first derived from
    the gross, adjustments and non-taxable sums the caller folded;
    without it those totals already stand in the cell.
    """
    if derive:
        cell["net_taxable_cents"] = cell["gross_taxable_cents"] + cell["taxable_adjustments_cents"]
        cell["charges_total_cents"] = cell["net_taxable_cents"] + cell["non_taxable_cents"]
    cell["taxable_base_cents"] = max(int(cell["net_taxable_cents"]), 0)
    cell["tax_cents"] = percent_of(int(cell["taxable_base_cents"]), tax_percent)
    cell["total_with_tax_cents"] = int(cell["charges_total_cents"]) + int(cell["tax_cents"])


def _checked_tax_percent(tax_percent: int) -> int:
    return require_int(tax_percent, field="tax_percent", minimum=0, maximum=100)


def _charge_rows(store: Store, start_text: str, end_text: str) -> list[dict[str, Any]]:
    """Charges in the window grouped by kind, every kind present.

    Each kind splits into gross (positive charges), adjustments
    (negative charges, kept signed) and their net, so the rows sum back
    to the window total in :func:`kitward.reports.revenue` exactly.
    """
    rows = store.fetch_all(
        """
        SELECT kind,
               COALESCE(SUM(CASE WHEN amount_cents > 0 THEN amount_cents END), 0)
                   AS gross_cents,
               COALESCE(SUM(CASE WHEN amount_cents < 0 THEN amount_cents END), 0)
                   AS adjustments_cents,
               SUM(amount_cents) AS total_cents,
               COUNT(*) AS charge_count,
               COALESCE(SUM(CASE WHEN COALESCE(taxable, kind <> 'other')
                                 AND amount_cents > 0 THEN amount_cents END), 0)
                   AS taxable_gross_cents,
               COALESCE(SUM(CASE WHEN COALESCE(taxable, kind <> 'other')
                                 AND amount_cents < 0 THEN amount_cents END), 0)
                   AS taxable_adjustments_cents,
               COALESCE(SUM(CASE WHEN COALESCE(taxable, kind <> 'other')
                                 THEN amount_cents END), 0)
                   AS taxable_total_cents
        FROM charges
        WHERE created_at >= ? AND created_at < ?
        GROUP BY kind
        """,
        (start_text, end_text),
    )
    by_kind = {row["kind"]: row for row in rows}
    report: list[dict[str, Any]] = []
    for kind in CHARGE_KINDS:
        row = by_kind.get(kind)
        report.append(
            {
                "kind": kind,
                "taxable": (
                    bool(row["taxable_gross_cents"] or row["taxable_adjustments_cents"])
                    if row
                    else kind in TAXABLE_KINDS
                ),
                "gross_cents": int(row["gross_cents"]) if row else 0,
                "adjustments_cents": int(row["adjustments_cents"]) if row else 0,
                "total_cents": int(row["total_cents"]) if row else 0,
                "charge_count": int(row["charge_count"]) if row else 0,
                "taxable_gross_cents": int(row["taxable_gross_cents"]) if row else 0,
                "taxable_adjustments_cents": (int(row["taxable_adjustments_cents"]) if row else 0),
                "taxable_total_cents": int(row["taxable_total_cents"]) if row else 0,
            }
        )
    return report


def _payment_totals(store: Store, start_text: str, end_text: str) -> dict[str, Any]:
    """Payments in the window by kind, deposit custody kept separate."""
    row = store.fetch_one(
        """
        SELECT
            COALESCE(SUM(CASE WHEN kind = 'payment' THEN amount_cents END), 0)
                AS payments_received_cents,
            COALESCE(SUM(CASE WHEN kind = 'payment' THEN 1 END), 0)
                AS payment_count,
            COALESCE(SUM(CASE WHEN kind = 'refund'
                               AND lower(note) NOT LIKE 'deposit refund%'
                              THEN amount_cents END), 0) AS refunds_cents,
            COALESCE(SUM(CASE WHEN kind = 'refund'
                               AND lower(note) NOT LIKE 'deposit refund%'
                              THEN 1 END), 0) AS refund_count,
            COALESCE(SUM(CASE WHEN kind = 'writeoff' THEN amount_cents END), 0)
                AS writeoffs_cents,
            COALESCE(SUM(CASE WHEN kind = 'writeoff' THEN 1 END), 0)
                AS writeoff_count,
            COALESCE(SUM(CASE WHEN kind = 'deposit' THEN amount_cents END), 0)
                AS deposits_received_cents,
            COALESCE(SUM(CASE WHEN kind = 'refund'
                               AND lower(note) LIKE 'deposit refund%'
                              THEN amount_cents END), 0) AS deposit_refunds_cents
        FROM payments
        WHERE created_at >= ? AND created_at < ?
        """,
        (start_text, end_text),
    )
    assert row is not None  # aggregate always returns a row
    payments_received = int(row["payments_received_cents"])
    refunds = int(row["refunds_cents"])
    return {
        "payments_received_cents": payments_received,
        "payment_count": int(row["payment_count"]),
        "refunds_cents": refunds,
        "refund_count": int(row["refund_count"]),
        "writeoffs_cents": int(row["writeoffs_cents"]),
        "writeoff_count": int(row["writeoff_count"]),
        # Cash that settled charges, net of ordinary refunds. Write-offs
        # forgive debt without cash moving, so they stay out of net cash.
        "net_cash_received_cents": payments_received - refunds,
        "deposits_received_cents": int(row["deposits_received_cents"]),
        "deposit_refunds_cents": int(row["deposit_refunds_cents"]),
    }


def _frozen_rate_note(store: Store, start_text: str, end_text: str, tax_percent: int) -> str | None:
    """Name differing frozen rental rates in the window, if any.

    The report still models tax at the one caller-supplied rate; when
    rentals charged in the window froze different rates at checkout,
    the note says so and lists them, so the single-rate figure is
    never read as each rental's own tax.
    """
    rows = store.fetch_all(
        """
        SELECT DISTINCT rt.tax_percent AS rate
        FROM charges c JOIN rental_tax rt ON rt.rental_id = c.rental_id
        WHERE c.created_at >= ? AND c.created_at < ?
        ORDER BY rt.tax_percent
        """,
        (start_text, end_text),
    )
    rates = [int(row["rate"]) for row in rows]
    if len(rates) < 2:
        return None
    listed = ", ".join(f"{rate}%" for rate in rates)
    return (
        f"Rentals charged in this period froze different tax rates ({listed}); "
        f"this report still models tax at the single {tax_percent}% rate."
    )


def _period_metrics(
    store: Store, start_text: str, end_text: str, tax_percent: int
) -> dict[str, Any]:
    by_kind = _charge_rows(store, start_text, end_text)
    gross_taxable = sum(row["taxable_gross_cents"] for row in by_kind)
    taxable_adjustments = sum(row["taxable_adjustments_cents"] for row in by_kind)
    net_taxable = gross_taxable + taxable_adjustments
    taxable_base = max(net_taxable, 0)
    tax_cents = percent_of(taxable_base, tax_percent)
    charges_total = sum(row["total_cents"] for row in by_kind)
    non_taxable = charges_total - sum(row["taxable_total_cents"] for row in by_kind)
    for row in by_kind:  # the recorded-answer split stays internal
        del row["taxable_gross_cents"], row["taxable_adjustments_cents"]
        del row["taxable_total_cents"]
    metrics: dict[str, Any] = {
        "by_kind": by_kind,
        "charges_total_cents": charges_total,
        "charge_count": sum(row["charge_count"] for row in by_kind),
        "gross_charges_cents": sum(row["gross_cents"] for row in by_kind),
        "adjustments_cents": sum(row["adjustments_cents"] for row in by_kind),
        "gross_taxable_cents": gross_taxable,
        "taxable_adjustments_cents": taxable_adjustments,
        "net_taxable_cents": net_taxable,
        "taxable_base_cents": taxable_base,
        "non_taxable_cents": non_taxable,
        "tax_percent": tax_percent,
        "tax_cents": tax_cents,
        "total_with_tax_cents": charges_total + tax_cents,
        "rate_note": _frozen_rate_note(store, start_text, end_text, tax_percent),
    }
    metrics.update(_payment_totals(store, start_text, end_text))
    return metrics


def _month_segments(start: datetime, end: datetime) -> list[tuple[str, datetime, datetime]]:
    """Calendar months intersecting ``[start, end)``, clipped to it.

    Labels are UTC ``YYYY-MM``; the first and last segments are short
    when the window starts or ends mid-month.
    """
    segments: list[tuple[str, datetime, datetime]] = []
    cursor = start.astimezone(UTC)
    while cursor < end:
        if cursor.month == 12:
            next_month = cursor.replace(year=cursor.year + 1, month=1, day=1)
        else:
            next_month = cursor.replace(month=cursor.month + 1, day=1)
        next_month = next_month.replace(hour=0, minute=0, second=0, microsecond=0)
        segment_end = min(next_month, end)
        segments.append((cursor.strftime("%Y-%m"), cursor, segment_end))
        cursor = segment_end
    return segments


def monthly_breakdown(
    store: Store, starts_at: Instant, ends_at: Instant, tax_percent: int
) -> list[dict[str, Any]]:
    """The tax summary split by UTC calendar month, zero months included.

    Every month intersecting the window gets a row, clipped to the
    window at the edges, so the charge and payment figures sum back to
    the whole-period summary exactly. Tax is computed per month with
    ``percent_of`` that month's base, so the monthly tax figures can
    differ from the whole-period tax by rounding cents; neither is
    adjusted to force agreement.
    """
    tax_percent = _checked_tax_percent(tax_percent)
    start, start_text = _instant_text(starts_at, field="starts_at")
    end, end_text = _instant_text(ends_at, field="ends_at")
    _window(starts_at, ends_at)  # refuses an empty or reversed window
    months: list[dict[str, Any]] = []
    for label, segment_start, segment_end in _month_segments(start, end):
        segment_start_text = start_text if segment_start == start else format_instant(segment_start)
        segment_end_text = end_text if segment_end == end else format_instant(segment_end)
        row: dict[str, Any] = {
            "month": label,
            "starts_at": segment_start_text,
            "ends_at": segment_end_text,
        }
        row.update(_period_metrics(store, segment_start_text, segment_end_text, tax_percent))
        months.append(row)
    return months


def tax_csv_rows(summary: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten a tax summary into CSV-ready rows.

    One row per figure with ``section``, ``item``, ``amount_cents`` and
    ``count`` columns, in the shape :func:`kitward.render.render_csv`
    takes directly (it adds the decimal companion column itself).
    ``count`` is the charge or payment count where one exists and
    ``None`` for derived totals. Monthly rows carry the month in the
    section, for example ``month:2026-01``.
    """
    required = ("by_kind", "charges_total_cents", "tax_cents", "monthly_breakdown")
    if not isinstance(summary, dict) or any(key not in summary for key in required):
        raise ValidationError("summary must come from tax_summary", code="bad_summary")
    rows: list[dict[str, Any]] = []

    def row(section: str, item: str, amount_cents: int, count: int | None = None) -> None:
        rows.append(
            {"section": section, "item": item, "amount_cents": amount_cents, "count": count}
        )

    for kind_row in summary["by_kind"]:
        row("charges", kind_row["kind"], kind_row["total_cents"], kind_row["charge_count"])
    row("charges", "total", summary["charges_total_cents"], summary["charge_count"])
    row("charges", "gross", summary["gross_charges_cents"])
    row("charges", "adjustments", summary["adjustments_cents"])
    row("tax", "gross_taxable", summary["gross_taxable_cents"])
    row("tax", "taxable_adjustments", summary["taxable_adjustments_cents"])
    row("tax", "taxable_base", summary["taxable_base_cents"])
    row("tax", "non_taxable", summary["non_taxable_cents"])
    row("tax", "tax", summary["tax_cents"])
    row("tax", "total_with_tax", summary["total_with_tax_cents"])
    row(
        "payments",
        "payments_received",
        summary["payments_received_cents"],
        summary["payment_count"],
    )
    row("payments", "refunds", summary["refunds_cents"], summary["refund_count"])
    row("payments", "writeoffs", summary["writeoffs_cents"], summary["writeoff_count"])
    row("payments", "net_cash_received", summary["net_cash_received_cents"])
    row("custody", "deposits_received", summary["deposits_received_cents"])
    row("custody", "deposit_refunds", summary["deposit_refunds_cents"])
    for month in summary["monthly_breakdown"]:
        section = f"month:{month['month']}"
        row(section, "charges_total", month["charges_total_cents"], month["charge_count"])
        row(section, "taxable_base", month["taxable_base_cents"])
        row(section, "tax", month["tax_cents"])
        row(section, "payments_received", month["payments_received_cents"], month["payment_count"])
        row(section, "refunds", month["refunds_cents"], month["refund_count"])
        row(section, "writeoffs", month["writeoffs_cents"], month["writeoff_count"])
    return rows


def tax_summary(
    store: Store, starts_at: Instant, ends_at: Instant, tax_percent: int
) -> dict[str, Any]:
    """Tax summary for charges and payments created in the window.

    ``by_kind`` lists every charge kind (zero-filled) with gross,
    adjustments and net; ``charges_total_cents`` and ``charge_count``
    reconcile with :func:`kitward.reports.revenue` for the same window.
    ``taxable_base_cents`` is the net of the taxable kinds floored at
    zero and ``tax_cents`` is ``percent_of`` it at ``tax_percent``
    (a whole percent, 0 to 100). Payments received, ordinary refunds
    and write-offs are totalled separately, with deposit custody money
    alongside but never mixed in. ``monthly_breakdown`` splits the same
    figures by UTC calendar month and ``csv_rows`` flattens the whole
    summary for CSV rendering. Read-only; writes nothing.
    """
    tax_percent = _checked_tax_percent(tax_percent)
    start_text, end_text, _ = _window(starts_at, ends_at)
    summary: dict[str, Any] = {"starts_at": start_text, "ends_at": end_text}
    summary.update(_period_metrics(store, start_text, end_text, tax_percent))
    summary["monthly_breakdown"] = monthly_breakdown(store, starts_at, ends_at, tax_percent)
    summary["csv_rows"] = tax_csv_rows(summary)
    return summary
