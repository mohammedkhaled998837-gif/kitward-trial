"""Post-rental satisfaction surveys and their exact summaries."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from conftest import (
    UTC,
    assert_validation_refusals,
    audit_count,
    insert_asset,
    insert_category,
    insert_depot,
    raises_code,
    seed_fleet,
    unchanged,
)
from conftest import photo_rental_row as make_rental
from kitward import customer_surveys
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store

RETURNED = "2026-02-04T09:00:00Z"
AT = datetime(2026, 2, 5, 9, 0, tzinfo=UTC)


@pytest.fixture()
def world(store: Store) -> dict[str, Any]:
    """Six surveyed hires across three depots and two categories.

    Scores: NORTH hires 5 and 4, SOUTH hires 2 and 1, one cross-depot
    hire 3 (counts in both NORTH and SOUTH), one EAST/TOOLS hire 4.
    WEST is registered but never surveyed.
    """
    seed_fleet(store)
    east = insert_depot(store, "EAST")
    insert_depot(store, "WEST")
    tools = insert_category(store, "TOOLS")
    mixer = insert_asset(store, "MIX-1", east, tools)
    with store.transaction() as conn:
        conn.execute("UPDATE customers SET contact = 'ops@beta.example' WHERE id = 2")
    rentals = {
        "north_five": make_rental(store, 1, [1]),
        "north_four": make_rental(store, 1, [2]),
        "south_two": make_rental(store, 2, [3]),
        "cross_three": make_rental(store, 2, [1, 3]),
        "south_one": make_rental(store, 1, [4]),
        "east_four": make_rental(store, 2, [mixer]),
        "still_out": make_rental(store, 1, [1], status="out", returned_at=None),
        "unsurveyed": make_rental(store, 1, [2]),
    }
    scores = {
        "north_five": (5, "Flawless"),
        "north_four": (4, ""),
        "south_two": (2, "Drill chuck slipped"),
        "cross_three": (3, "Delivery was late"),
        "south_one": (1, "Saw blade blunt"),
        "east_four": (4, "Good mixer"),
    }
    for name, (score, comment) in scores.items():
        customer_surveys.record_survey(store, "tester", rentals[name], score, comment, at=AT)
    return {"store": store, "rentals": rentals}


def test_record_survey_shape(world: dict[str, Any]) -> None:
    store = world["store"]
    rental_id = world["rentals"]["unsurveyed"]
    survey = customer_surveys.record_survey(
        store, "sam", rental_id, 5, "  Great kit  ", at="2026-02-06T10:00:00+01:00"
    )
    assert survey["rental_id"] == rental_id
    assert survey["customer_code"] == "CUST-1"
    assert survey["customer_name"] == "Alpha Builders"
    assert survey["score"] == 5
    assert survey["comment"] == "Great kit"
    assert survey["recorded_at"] == "2026-02-06T09:00:00Z"
    assert survey["recorded_by"] == "sam"
    assert survey["returned_at"] == RETURNED
    assert survey["asset_codes"] == ["GEN-2"]
    assert survey["depot_codes"] == ["NORTH"]
    assert survey["category_codes"] == ["POWER"]
    assert isinstance(survey["id"], int)


def test_summary_exact_figures(world: dict[str, Any]) -> None:
    summary = customer_surveys.survey_summary(world["store"])
    assert summary["count"] == 6
    assert summary["score_sum"] == 19
    assert summary["average_score"] == 3.17
    assert summary["low_score_count"] == 2
    assert summary["distribution"] == {"1": 1, "2": 1, "3": 1, "4": 2, "5": 1}
    assert summary["unreadable_records"] == 0
    by_depot = {row["code"]: row for row in summary["by_depot"]}
    assert list(by_depot) == ["EAST", "NORTH", "SOUTH", "WEST"]
    # The cross-depot hire counts in both depots it touched.
    assert (by_depot["NORTH"]["count"], by_depot["NORTH"]["score_sum"]) == (3, 12)
    assert by_depot["NORTH"]["average_score"] == 4.0
    assert by_depot["NORTH"]["low_score_count"] == 0
    assert (by_depot["SOUTH"]["count"], by_depot["SOUTH"]["score_sum"]) == (3, 6)
    assert by_depot["SOUTH"]["average_score"] == 2.0
    assert by_depot["SOUTH"]["low_score_count"] == 2
    assert by_depot["SOUTH"]["distribution"] == {"1": 1, "2": 1, "3": 1, "4": 0, "5": 0}
    assert by_depot["EAST"]["average_score"] == 4.0
    # A silent depot is zero-filled with no fabricated average.
    assert by_depot["WEST"]["count"] == 0
    assert by_depot["WEST"]["average_score"] is None
    by_category = {row["code"]: row for row in summary["by_category"]}
    assert (by_category["POWER"]["count"], by_category["POWER"]["score_sum"]) == (5, 15)
    assert by_category["POWER"]["average_score"] == 3.0
    assert by_category["TOOLS"]["average_score"] == 4.0


def test_average_rounds_half_up(store: Store) -> None:
    seed_fleet(store)
    for score in [1, 1, 1, 1, 1, 1, 1, 2]:
        rental_id = make_rental(store, 1, [1])
        customer_surveys.record_survey(store, "tester", rental_id, score, at=AT)
    summary = customer_surveys.survey_summary(store)
    assert summary["score_sum"] == 9
    assert summary["count"] == 8
    assert summary["average_score"] == 1.13  # 1.125 rounds half-up, not to even


def test_summary_window_is_half_open(world: dict[str, Any]) -> None:
    store = world["store"]
    rental_id = world["rentals"]["unsurveyed"]
    customer_surveys.record_survey(
        store, "tester", rental_id, 5, at=datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
    )
    february = customer_surveys.survey_summary(
        store, starts_at="2026-02-01T00:00:00Z", ends_at="2026-03-01T09:00:00Z"
    )
    assert february["count"] == 6  # the March survey sits on the exclusive bound
    from_bound = customer_surveys.survey_summary(store, starts_at="2026-03-01T09:00:00Z")
    assert from_bound["count"] == 1  # and on the inclusive bound
    assert from_bound["average_score"] == 5.0
    with raises_code(ValidationError, "bad_window"):
        customer_surveys.survey_summary(
            store, starts_at="2026-03-01T00:00:00Z", ends_at="2026-03-01T00:00:00Z"
        )


def test_low_score_followups(world: dict[str, Any]) -> None:
    store = world["store"]
    result = customer_surveys.low_score_followups(store)
    assert result["threshold"] == 2
    assert result["count"] == 2
    followups = result["followups"]
    assert [f["score"] for f in followups] == [2, 1]  # oldest first
    assert followups[0]["customer_code"] == "CUST-2"
    assert followups[0]["customer_contact"] == "ops@beta.example"
    assert followups[0]["comment"] == "Drill chuck slipped"
    assert followups[0]["depot_codes"] == ["SOUTH"]
    wider = customer_surveys.low_score_followups(store, threshold=3)
    assert [f["score"] for f in wider["followups"]] == [2, 3, 1]
    assert_validation_refusals(
        ("bad_int", lambda: customer_surveys.low_score_followups(store, threshold=0)),
        ("bad_int", lambda: customer_surveys.low_score_followups(store, threshold=6)),
    )


def test_list_surveys_filters(world: dict[str, Any]) -> None:
    store = world["store"]
    beta = customer_surveys.list_surveys(store, customer_code="CUST-2")
    assert beta["count"] == 3
    assert [s["score"] for s in beta["surveys"]] == [2, 3, 4]
    low = customer_surveys.list_surveys(store, max_score=2)
    assert [s["score"] for s in low["surveys"]] == [2, 1]
    with raises_code(NotFoundError, "customer_not_found"):
        customer_surveys.list_surveys(store, customer_code="NOPE-1")
    with raises_code(ValidationError, "bad_int"):
        customer_surveys.list_surveys(store, max_score=9)


def test_record_refusals_write_nothing(world: dict[str, Any]) -> None:
    store = world["store"]
    rentals = world["rentals"]
    with unchanged(store, audit_count):
        with raises_code(StateError, "rental_not_returned"):
            customer_surveys.record_survey(store, "tester", rentals["still_out"], 5, at=AT)
        with raises_code(ConflictError, "duplicate_survey"):
            customer_surveys.record_survey(store, "tester", rentals["north_five"], 1, at=AT)
        with raises_code(NotFoundError, "rental_not_found"):
            customer_surveys.record_survey(store, "tester", 9999, 5, at=AT)
        with raises_code(ValidationError, "bad_time"):
            customer_surveys.record_survey(
                store,
                "tester",
                rentals["unsurveyed"],
                5,
                at=datetime(2026, 2, 4, 8, 59, 59, tzinfo=UTC),
            )


@pytest.mark.parametrize("score", [0, 6, -1, True, 4.5, "5"])
def test_bad_scores_refused(world: dict[str, Any], score: Any) -> None:
    store = world["store"]
    with unchanged(store, audit_count), raises_code(ValidationError, "bad_int"):
        customer_surveys.record_survey(
            store, "tester", world["rentals"]["unsurveyed"], score, at=AT
        )


def test_bad_inputs_refused(world: dict[str, Any]) -> None:
    store = world["store"]
    rental_id = world["rentals"]["unsurveyed"]
    with unchanged(store, audit_count):
        assert_validation_refusals(
            ("blank", lambda: customer_surveys.record_survey(store, " ", rental_id, 5, at=AT)),
            ("bad_int", lambda: customer_surveys.record_survey(store, "tester", 10**30, 5, at=AT)),
            (
                "too_long",
                lambda: customer_surveys.record_survey(
                    store, "tester", rental_id, 5, "x" * 1001, at=AT
                ),
            ),
            (
                "bad_time",
                lambda: customer_surveys.record_survey(
                    store,
                    "tester",
                    rental_id,
                    5,
                    at=datetime(2026, 2, 5, 9, 0, 0, 500000, tzinfo=UTC),
                ),
            ),
            (
                "bad_time",
                lambda: customer_surveys.record_survey(
                    store, "tester", rental_id, 5, at=datetime(2026, 2, 5, 9, 0)
                ),
            ),
        )


def test_corrupt_and_orphan_markers_counted_not_averaged(world: dict[str, Any]) -> None:
    store = world["store"]
    rental_id = world["rentals"]["unsurveyed"]
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES ('tester', ?, 'rental', ?, 'not json', '2026-02-05T09:00:00Z')",
            (customer_surveys.RECORDED_ACTION, rental_id),
        )
        conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES ('tester', ?, 'rental', 9999, "
            '\'{"score": 5, "comment": "", '
            '"recorded_at": "2026-02-05T09:00:00Z"}\', \'2026-02-05T09:00:00Z\')',
            (customer_surveys.RECORDED_ACTION,),
        )
    summary = customer_surveys.survey_summary(store)
    assert summary["count"] == 6
    assert summary["score_sum"] == 19
    assert summary["unreadable_records"] == 2
    with raises_code(StateError, "survey_corrupt"):
        customer_surveys.record_survey(store, "tester", rental_id, 5, at=AT)


def test_reads_write_nothing(world: dict[str, Any]) -> None:
    store = world["store"]
    with unchanged(store, audit_count):
        customer_surveys.survey_summary(store)
        customer_surveys.list_surveys(store)
        customer_surveys.low_score_followups(store)


def test_empty_store_summary(store: Store) -> None:
    seed_fleet(store)
    summary = customer_surveys.survey_summary(store)
    assert summary["count"] == 0
    assert summary["average_score"] is None
    assert summary["distribution"] == {"1": 0, "2": 0, "3": 0, "4": 0, "5": 0}
    assert [row["code"] for row in summary["by_depot"]] == ["NORTH", "SOUTH"]
    assert customer_surveys.low_score_followups(store)["count"] == 0
