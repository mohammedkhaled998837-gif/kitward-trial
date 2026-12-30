"""Report command group for the CLI parser, fourth part.

Split from kitward.cli_parser_reports3 at the asset-charge-trend
seam; called from kitward.cli_parser_reports3 in place, so command
order and help output are unchanged. New report parser actions go
here.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime

from kitward.cli_parser_support import add_trend_pair

# (command, filters in help order, takes --tax-percent)
_TRENDS: tuple[tuple[str, tuple[str, ...], bool], ...] = (
    ("customer-discount-trend", ("customer", "depot", "category"), False),
    ("depot-discount-trend", ("depot", "category"), False),
    ("asset-discount-trend", ("depot", "category"), False),
    ("category-discount-trend", ("category", "depot"), False),
    ("kit-discount-trend", ("kit",), False),
    ("asset-warranty-trend", ("depot", "category"), False),
    ("depot-warranty-trend", ("depot", "category"), False),
    ("kit-warranty-trend", ("kit",), False),
    ("category-warranty-trend", ("category", "depot"), False),
    ("asset-insurance-trend", ("depot", "category"), False),
    ("depot-insurance-trend", ("depot", "category"), False),
    ("kit-insurance-trend", ("kit",), False),
    ("asset-charge-trend", ("depot", "category"), False),
    ("customer-charge-trend", ("customer", "depot", "category"), False),
    ("kit-charge-trend", ("kit",), False),
    ("depot-charge-trend", ("depot", "category"), False),
    ("category-charge-trend", ("category", "depot"), False),
    ("depot-deposit-trend", ("depot", "category"), False),
    ("customer-deposit-trend", ("customer", "depot", "category"), False),
    ("asset-deposit-trend", ("depot", "category"), False),
    ("category-deposit-trend", ("category", "depot"), False),
    ("customer-balance-trend", ("customer",), False),
    ("kit-deposit-trend", ("kit",), False),
    ("asset-balance-trend", ("depot", "category"), False),
    ("depot-balance-trend", ("depot", "category"), False),
    ("kit-balance-trend", ("kit",), False),
    ("category-balance-trend", ("category", "depot"), False),
    ("asset-invoice-trend", ("depot", "category"), True),
    ("customer-invoice-trend", ("customer", "depot", "category"), True),
    ("category-invoice-trend", ("category", "depot"), True),
    ("depot-invoice-trend", ("depot", "category"), True),
    ("kit-invoice-trend", ("kit",), True),
    ("customer-tax-trend", ("customer", "depot", "category"), True),
    ("asset-tax-trend", ("depot", "category"), True),
    ("category-tax-trend", ("category", "depot"), True),
    ("depot-tax-trend", ("depot", "category"), True),
    ("kit-tax-trend", ("kit",), True),
)


def register_report4(
    report: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    _instant: Callable[[str], datetime],
) -> None:
    for name, filters, tax in _TRENDS:
        add_trend_pair(report, name, _instant, *filters, tax=tax)
