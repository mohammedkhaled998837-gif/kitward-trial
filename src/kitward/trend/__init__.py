"""Shared trend package: sources, scopes, report, metrics.

One reader per source (``trend.sources``), one attribution
function per scope (``trend.scopes``), one month/trend/ranking
calculation (``trend.report``), and one file per metric
(``trend.metrics``) carrying only that metric's fields and the
meaning of its numbers. A metric never reads a table itself and
never re-decides whose row a charge is: it hands its cell rule
to the scope function and its field rules to the report
calculation. No file here is over 600 lines, and nothing here
imports a name starting with an underscore from another module.
"""
