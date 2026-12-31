"""The cell rule a metric hands to a scope function.

A scope function decides whose row a charge is and how it
splits; the metric decides what a share means inside a month
cell. ``MetricCells`` is that hand-off: how a blank month looks,
how one share lands in a cell, which keys sum, and -- for a
metric whose cells derive further figures at a flooring grain
(tax) -- how a finished cell finalises and how the window total
is taken from floored parts instead of a fresh derivation.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

BlankMonth = Callable[[Mapping[str, Any]], dict[str, Any]]
AddShare = Callable[[dict[str, Any], str, int], None]
Finalise = Callable[[dict[str, Any]], None]
WindowFinish = Callable[[dict[str, Any], list[dict[str, Any]]], None]
CellMerge = Callable[[dict[str, Any], dict[str, Any]], None]


@dataclass(frozen=True)
class MetricCells:
    """One metric's month-cell rule, shared by every scope."""

    blank_month: BlankMonth
    add_share: AddShare
    sum_keys: tuple[str, ...]
    kinds: tuple[str, ...]
    finalise: Finalise | None = None
    window_finish: WindowFinish | None = None
    # How a finalised asset-month cell folds into a wider scope
    # cell (category/depot): by default every sum key adds; a
    # metric whose scope cell already took the shares directly
    # merges only its derived keys. ``cellular_finish`` then
    # closes the scope cell, and ``floored_net_key`` names the
    # net a negative asset cell floored, when the metric flags it.
    cellular_merge: CellMerge | None = None
    cellular_finish: Finalise | None = None
    floored_net_key: str | None = None

    def merge_cell(self, scope_cell: dict[str, Any], asset_cell: dict[str, Any]) -> None:
        """Fold one finalised asset-month cell into a scope cell."""
        if self.cellular_merge is not None:
            self.cellular_merge(scope_cell, asset_cell)
            return
        for key in self.sum_keys:
            scope_cell[key] += int(asset_cell[key])
