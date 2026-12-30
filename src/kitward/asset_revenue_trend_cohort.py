"""Asset revenue trend cohort: monthly charge shares per asset.

The loading layer behind :mod:`kitward.asset_revenue_trend`: a charge belongs
to the UTC month it was created in and is split evenly across its rental's
lines, the sign-carrying remainder to the first line by depot then asset
code, matching the revenue breakdown; positive shares are gross, negative
shares credits. Charges on rentals with no lines are unattributed, never
guessed onto an asset, and shares outside the scope are totalled beside, so
scope plus unattributed plus out-of-scope equals every charge in the window.
"""

from __future__ import annotations

from kitward.trend_support import add_revenue_share as add_share
from kitward.trend_support import blank_month_fn as _blank_month_fn
from kitward.trend_support import charge_aggregates_fn as _aggregates_fn
from kitward.trend_support import split_share as split

__all__ = ["KINDS", "SUM_KEYS", "add_share", "aggregates", "blank_month", "split"]

KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
SUM_KEYS = ("gross_revenue_cents", "credits_cents", "net_revenue_cents", "charge_count")


blank_month = _blank_month_fn(SUM_KEYS, ("rental_count",))


aggregates = _aggregates_fn(blank_month, SUM_KEYS, KINDS, add_share, "kinds", ignore_kind=True)
