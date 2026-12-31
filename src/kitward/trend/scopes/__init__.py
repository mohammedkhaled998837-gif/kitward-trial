"""One attribution function per scope the trend metrics use.

Each function says whose row a charge is and how it splits --
asset and customer -- and takes the metric's cell rule
(``MetricCells``) for what a share means. Nothing here knows a
metric's fields.
"""

from kitward.trend.scopes.asset import asset_scope
from kitward.trend.scopes.cells import MetricCells
from kitward.trend.scopes.customer import customer_scope

__all__ = [
    "MetricCells",
    "asset_scope",
    "customer_scope",
]
