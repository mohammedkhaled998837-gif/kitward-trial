"""Warranty/insurance trend seeders and shared trend assertions."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from kitward.store import Store
from seeders import CREATED, insert_asset, insert_category, insert_depot


# fmt: off
def insert_kit(store: Store, code: str, asset_ids: Sequence[int]) -> int:
    """One kit over the given component assets, in register order."""
    sql = "INSERT INTO kits(code, name, created_at) VALUES (?, ?, ?)"
    cursor = store.connection.execute(sql, (code, f"Kit {code}", CREATED))
    kit_id = int(cursor.lastrowid or 0)
    for asset_id in asset_ids:
        sql = "INSERT INTO kit_items(kit_id, asset_id) VALUES (?, ?)"
        store.connection.execute(sql, (kit_id, asset_id))
    return kit_id
def month_field(months: Sequence[dict[str, Any]], field: str) -> list[Any]:
    """One field across a trend report's month entries, in month order."""
    return [month[field] for month in months]
def seed_discount_registry(store: Store) -> tuple[int, int, int, int]:
    """NORTH/SOUTH depots and POWER/TOOL categories, in that order."""
    return (insert_depot(store, "NORTH"), insert_depot(store, "SOUTH"),
            insert_category(store, "POWER"), insert_category(store, "TOOL"))
def assert_fields(entry: dict[str, Any], **expected: Any) -> None:
    """Exact field values for one report entry or totals mapping."""
    for field, value in expected.items():
        assert entry[field] == value, field
def seed_warranty_trend_world(store: Store, *, east: bool = False,
        empty_category: bool = False, kits: bool = False) -> Store:
    """Warranty world: GEN-1 growing, SAW-1 declining; ``kits`` adds LONE-1."""
    from kitward import asset_documents, warranty_claims
    north, south, power, tool = seed_discount_registry(store)
    if east:
        insert_depot(store, "EAST", active=0)
    if empty_category:
        insert_category(store, "EMPTYCAT")
    ids = {}
    for code, depot, category, status in (("GEN-1", north, power, "available"),
            ("GEN-2", north, power, "available"), ("SAW-1", south, tool, "available"),
            ("OLD-1", north, power, "retired"), ("EMPTY-1", south, tool, "available")):
        ids[code] = insert_asset(store, code, depot, category, status=status)
    if kits:
        ids["LONE-1"] = insert_asset(store, "LONE-1", south, tool)
        for code, members in (("POWER-KIT", ("GEN-1", "GEN-2")), ("GEN-KIT", ("GEN-1", "OLD-1")),
                ("SAW-KIT", ("SAW-1",)), ("EMPTY-KIT", ())):
            insert_kit(store, code, [ids[member] for member in members])
    for code in ("GEN-1", "GEN-2", "SAW-1", "OLD-1") + (("LONE-1",) if kits else ()):
        asset_documents.register_document(store, "tester", code, "warranty",
            "Manufacturer warranty", f"WAR-{code}", expires_at="2027-01-01T00:00:00Z",
            as_of="2025-12-01T09:00:00Z")
    def claim(asset: str, month: int, claimed: int, approved: int | None = None,
              rejected: bool = False, resolved: str | None = None) -> None:
        opened = warranty_claims.open_claim(store, "tester", asset, f"{asset} failure {month}",
            claimed, at=f"2026-{month:02d}-05T09:00:00Z")
        if approved is not None or rejected:
            warranty_claims.resolve_claim(store, "adjuster", int(opened["id"]), approved,
                                          rejected=rejected, at=resolved)
    for args in (("GEN-1", 1, 10000, 10000, False, "2026-01-15T09:00:00Z"),
            ("GEN-1", 2, 20000, 15000, False, "2026-02-25T09:00:00Z"),
            ("GEN-1", 3, 30000, None, True, "2026-03-10T09:00:00Z"), ("GEN-1", 4, 40000),
            ("SAW-1", 1, 40000, 0, False, "2026-02-04T09:00:00Z"),
            ("SAW-1", 2, 30000, 30000, False, "2026-02-15T09:00:00Z"),
            ("SAW-1", 3, 20000, 20000, False, "2026-03-15T09:00:00Z"),
            ("SAW-1", 4, 10000, 10000, False, "2026-04-15T09:00:00Z"), ("GEN-2", 1, 5000),
            ("OLD-1", 2, 7000, 7000, False, "2026-02-12T09:00:00Z")):
        claim(*args[:3], approved=args[3] if len(args) > 3 else None,
              rejected=args[4] if len(args) > 4 else False,
              resolved=args[5] if len(args) > 5 else None)
    if kits:
        claim("LONE-1", 1, 3000, approved=3000, resolved="2026-01-15T09:00:00Z")
    for asset, note, amount, opened in (("GEN-2", "Earlier failure", 9999, "2025-12-20T09:00:00Z"),
            ("GEN-1", "Later failure", 8888, "2026-05-01T00:00:00Z")):
        warranty_claims.open_claim(store, "tester", asset, note, amount, at=opened)
    return store

def assert_warranty_fleet_totals(report: dict[str, Any]) -> None:
    """Fleet months and totals shared by the warranty trend suites."""
    fleet = report["fleet_months"]
    for field, values in (("claimed_cents", [55000, 57000, 50000, 50000]),
            ("claim_count", [3, 3, 2, 2]), ("approved_cents", [10000, 52000, 20000, 10000]),
            ("open_claimed_cents", [5000, 0, 0, 40000])):
        assert month_field(fleet, field) == values
    assert_fields(report["totals"], claim_count=10, claimed_cents=212000, open_count=2,
        open_claimed_cents=45000, approved_count=7, rejected_count=1, resolved_claimed_cents=167000,
        approved_cents=92000, shortfall_cents=75000, window_claimed_cents=212000,
        window_approved_cents=92000, unreadable_records=1, recovery_percent=55.09)
    totals = report["totals"]
    for key in ("claim_count", "claimed_cents", "approved_cents", "shortfall_cents"):
        assert totals[key] + totals[f"out_of_scope_{key}"] == totals[f"window_{key}"]
def corrupt_warranty_marker(store: Store) -> None:
    """One unreadable warranty marker on GEN-1, counted beside totals."""
    from kitward import warranty_claims
    row = store.fetch_one("SELECT id FROM assets WHERE code = 'GEN-1'")
    assert row is not None
    with store.transaction() as conn:
        conn.execute("INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES ('tester', ?, 'asset', ?, 'not json', '2026-02-01T09:00:00Z')",
            (warranty_claims.OPENED_ACTION, int(row["id"])))
def seed_insurance_trend_world(store: Store, *, east: bool = False, kits: bool = False) -> Store:
    """Insurance world: GEN-1 grows, SAW-1 declines, GEN-2 gap; kits share GEN-1."""
    from kitward import insurance
    north, south, power, tool = seed_discount_registry(store)
    if east:
        insert_depot(store, "EAST", active=0)
    ids = {}
    for code, depot, category, status in (
            ("GEN-1", north, power, "available"), ("GEN-2", north, power, "available"),
            ("SAW-1", south, tool, "available"), ("OLD-1", north, power, "retired"),
            ("EMPTY-1", south, tool, "available")):
        ids[code] = insert_asset(store, code, depot, category, status=status)
    if kits:  # GEN-1 shared between two kits; EMPTY-1 in no kit
        for code, members in (("POWER-KIT", ("GEN-1", "GEN-2")),
                ("GEN-KIT", ("GEN-1", "OLD-1")), ("SAW-KIT", ("SAW-1",)), ("EMPTY-KIT", ())):
            insert_kit(store, code, [ids[member] for member in members])
    def policy(asset: str, starts: str, ends: str, premium: int, excess: int = 5000,
               insurer: str = "Acme Mutual") -> None:
        insurance.record_policy(store, "tester", asset, insurer,
            f"POL-{asset}-{starts[:7]}", premium, starts, ends, excess)
    for asset, premiums, excess, insurer in (
            ("GEN-1", (10000, 20000, 30000, 40000), 5000, "Acme Mutual"),
            ("SAW-1", (40000, 30000, 20000, 10000), 0, "Harbor Insurance")):
        for month, premium in enumerate(premiums, start=1):
            policy(asset, f"2026-{month:02d}-01T00:00:00Z",
                   f"2026-{month + 1:02d}-01T00:00:00Z", premium, excess, insurer)
    policy("GEN-2", "2025-12-01T00:00:00Z", "2026-02-15T00:00:00Z", 9999)
    policy("GEN-2", "2026-03-15T00:00:00Z", "2026-05-15T00:00:00Z", 7000)
    policy("OLD-1", "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z", 7000)
    if kits:
        policy("EMPTY-1", "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z", 3000)
    return store
def corrupt_insurance_marker(store: Store) -> None:
    """One unreadable insurance marker on GEN-1, counted beside totals."""
    from kitward import insurance
    row = store.fetch_one("SELECT id FROM assets WHERE code = 'GEN-1'")
    assert row is not None
    with store.transaction() as conn:
        conn.execute("INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES ('tester', ?, 'asset', ?, 'not json', '2026-02-01T09:00:00Z')",
            (insurance.POLICY_ACTION, int(row["id"])))
def assert_insurance_fleet_totals(store: Store, report_fn: Callable[..., dict[str, Any]],
        start: datetime, end: datetime) -> dict[str, Any]:
    """Corrupt marker beside fleet months/totals shared by insurance suites."""
    corrupt_insurance_marker(store)
    report = report_fn(store, start, end)
    for field, values in (("premium_cents", [50000, 57000, 57000, 50000]),
            ("policy_count", [2, 3, 3, 2]), ("covered_asset_count", [3, 4, 3, 3])):
        assert month_field(report["fleet_months"], field) == values
    assert_fields(report["totals"], policy_count=10, premium_cents=214000, excess_cents=30000,
        expiring_count=10, covered_seconds=360 * 86400, gap_seconds=240 * 86400,
        coverage_percent=60.0, window_premium_cents=214000, unreadable_records=1)
    totals = report["totals"]
    for key in ("policy_count", "premium_cents", "covered_seconds", "expiring_count"):
        assert totals[key] + totals[f"out_of_scope_{key}"] == totals[f"window_{key}"]
    return report
# fmt: on
