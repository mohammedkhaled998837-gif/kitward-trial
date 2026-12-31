"""Asset scope: a charge splits evenly across its rental's lines.

Each line's share lands in that asset's month cell; shares on
assets outside the scope and line-less charges total beside, so
scope + unattributed + out-of-scope equals every window charge.
With a finalising cell rule (tax) the beside shares floor in
their own asset-month / rental-month cells first, so the window
figure never depends on which assets a filter scopes in.
"""

from __future__ import annotations

from typing import Any

from kitward.store import Store
from kitward.trend.scopes.cells import MetricCells
from kitward.trend.sources import read_charges
from kitward.trend_support import CohortWindow, SplitAggregate


def asset_scope(
    store: Store,
    cohort: CohortWindow,
    scope_ids: set[int],
    cells: MetricCells,
) -> dict[str, Any]:
    """Per-asset monthly shares in scope, plus reconciliation."""
    start_text, end_text, segments = cohort
    split = SplitAggregate(
        segments,
        cells.blank_month,
        cells.sum_keys,
        scope_ids=scope_ids,
        track_customers=True,
        kind_keys=cells.kinds,
        count_kinds=True,
        cellular_buckets=cells.finalise is not None,
    )
    for charge in read_charges(store, start_text, end_text):

        def apply(cell: dict[str, Any], part: int, kind: str = charge.kind) -> None:
            cells.add_share(cell, kind, part)

        split.attribute(
            month=charge.month,
            amount=charge.amount_cents,
            lines=[line.asset_id for line in charge.lines],
            apply=apply,
            rental_id=charge.rental_id,
            customer_id=charge.customer_id,
            kind=charge.kind,
        )
    split.finish()
    if cells.finalise is not None:
        for cell in (
            *split.monthly.values(),
            *split.stray_cells.values(),
            *split.outside_cells.values(),
        ):
            cells.finalise(cell)
        split.fold_cells()
        if cells.window_finish is not None:
            cells.window_finish(
                split.window,
                [*split.monthly.values(), *split.unattributed.values(), split.outside],
            )
    return split.result("kinds", "kind_counts")
