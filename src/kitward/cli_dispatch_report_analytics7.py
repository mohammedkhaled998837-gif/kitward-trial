"""Analytics report dispatch, seventh half: invoice trend reports.

Split from kitward.cli_dispatch_report_analytics6 at the
asset-invoice-trend seam; called from there in place, so action
handling and exit statuses are unchanged. Returns None for actions it
does not own. No business rules live here.
"""

from __future__ import annotations

import argparse

from kitward import (
    asset_discount_trend,
    asset_insurance_trend,
    asset_invoice_trend,
    asset_tax_trend,
    asset_warranty_trend,
    category_discount_trend,
    category_invoice_trend,
    category_tax_trend,
    category_warranty_trend,
    customer_discount_trend,
    customer_invoice_trend,
    customer_tax_trend,
    depot_discount_trend,
    depot_insurance_trend,
    depot_invoice_trend,
    depot_tax_trend,
    depot_warranty_trend,
    kit_discount_trend,
    kit_insurance_trend,
    kit_invoice_trend,
    kit_tax_trend,
    kit_warranty_trend,
)
from kitward.cli_dispatch_report_support import Pair, Result, dispatch_pairs
from kitward.store import Store

_PAIRS: dict[tuple[str, ...], Pair] = {
    ("asset-invoice-trend", "asset-invoice-trend-rows"): (
        asset_invoice_trend.asset_invoice_trend_report,
        asset_invoice_trend.asset_invoice_trend_rows,
        "W tax_percent D G L",
    ),
    ("customer-invoice-trend", "customer-invoice-trend-rows"): (
        customer_invoice_trend.customer_invoice_trend_report,
        customer_invoice_trend.customer_invoice_trend_rows,
        "W tax_percent C D G L",
    ),
    ("category-invoice-trend", "category-invoice-trend-rows"): (
        category_invoice_trend.category_invoice_trend_report,
        category_invoice_trend.category_invoice_trend_rows,
        "W tax_percent G D L",
    ),
    ("depot-invoice-trend", "depot-invoice-trend-rows"): (
        depot_invoice_trend.depot_invoice_trend_report,
        depot_invoice_trend.depot_invoice_trend_rows,
        "W tax_percent D G L",
    ),
    ("kit-invoice-trend", "kit-invoice-trend-rows"): (
        kit_invoice_trend.kit_invoice_trend_report,
        kit_invoice_trend.kit_invoice_trend_rows,
        "W tax_percent K L",
    ),
    ("customer-tax-trend", "customer-tax-trend-rows"): (
        customer_tax_trend.customer_tax_trend_report,
        customer_tax_trend.customer_tax_trend_rows,
        "W tax_percent C D G L",
    ),
    ("asset-tax-trend", "asset-tax-trend-rows"): (
        asset_tax_trend.asset_tax_trend_report,
        asset_tax_trend.asset_tax_trend_rows,
        "W tax_percent D G L",
    ),
    ("category-tax-trend", "category-tax-trend-rows"): (
        category_tax_trend.category_tax_trend_report,
        category_tax_trend.category_tax_trend_rows,
        "W tax_percent G D L",
    ),
    ("depot-tax-trend", "depot-tax-trend-rows"): (
        depot_tax_trend.depot_tax_trend_report,
        depot_tax_trend.depot_tax_trend_rows,
        "W tax_percent D G L",
    ),
    ("kit-tax-trend", "kit-tax-trend-rows"): (
        kit_tax_trend.kit_tax_trend_report,
        kit_tax_trend.kit_tax_trend_rows,
        "W tax_percent K L",
    ),
    ("customer-discount-trend", "customer-discount-trend-rows"): (
        customer_discount_trend.customer_discount_trend_report,
        customer_discount_trend.customer_discount_trend_rows,
        "W C D G L",
    ),
    ("depot-discount-trend", "depot-discount-trend-rows"): (
        depot_discount_trend.depot_discount_trend_report,
        depot_discount_trend.depot_discount_trend_rows,
        "W D G L",
    ),
    ("asset-discount-trend", "asset-discount-trend-rows"): (
        asset_discount_trend.asset_discount_trend_report,
        asset_discount_trend.asset_discount_trend_rows,
        "W D G L",
    ),
    ("category-discount-trend", "category-discount-trend-rows"): (
        category_discount_trend.category_discount_trend_report,
        category_discount_trend.category_discount_trend_rows,
        "W G D L",
    ),
    ("kit-discount-trend", "kit-discount-trend-rows"): (
        kit_discount_trend.kit_discount_trend_report,
        kit_discount_trend.kit_discount_trend_rows,
        "W K L",
    ),
    ("asset-warranty-trend", "asset-warranty-trend-rows"): (
        asset_warranty_trend.asset_warranty_trend_report,
        asset_warranty_trend.asset_warranty_trend_rows,
        "W D G L",
    ),
    ("depot-warranty-trend", "depot-warranty-trend-rows"): (
        depot_warranty_trend.depot_warranty_trend_report,
        depot_warranty_trend.depot_warranty_trend_rows,
        "W D G L",
    ),
    ("kit-warranty-trend", "kit-warranty-trend-rows"): (
        kit_warranty_trend.kit_warranty_trend_report,
        kit_warranty_trend.kit_warranty_trend_rows,
        "W K L",
    ),
    ("category-warranty-trend", "category-warranty-trend-rows"): (
        category_warranty_trend.category_warranty_trend_report,
        category_warranty_trend.category_warranty_trend_rows,
        "W G D L",
    ),
    ("asset-insurance-trend", "asset-insurance-trend-rows"): (
        asset_insurance_trend.asset_insurance_trend_report,
        asset_insurance_trend.asset_insurance_trend_rows,
        "W D G L",
    ),
    ("depot-insurance-trend", "depot-insurance-trend-rows"): (
        depot_insurance_trend.depot_insurance_trend_report,
        depot_insurance_trend.depot_insurance_trend_rows,
        "W D G L",
    ),
    ("kit-insurance-trend", "kit-insurance-trend-rows"): (
        kit_insurance_trend.kit_insurance_trend_report,
        kit_insurance_trend.kit_insurance_trend_rows,
        "W K L",
    ),
}


def dispatch_report_analytics7(store: Store, args: argparse.Namespace) -> Result | None:
    return dispatch_pairs(store, args, _PAIRS)
