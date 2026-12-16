# ruff: noqa: F811
# The fixtures are imported by name, and each test takes them as arguments.
"""Closing, reopening, finalizing and copying a cycle reach scoring and rewards.

SCR-3 (results at close), C8 (results discarded at reopen), RW2 (bands checked at finalize),
RW4 and S13 (proposals and warnings at finalize), S8 (weights and bands copied), R7 (weights checked).
"""

from decimal import Decimal

from sqlalchemy import func, select

from app.models import (
    CycleStatus,
    Result,
    ReviewType,
    RewardProposal,
    RewardRule,
    ScoreGroup,
    ScoreWeight,
)
from app.services import rewards, scoring
from tests.conftest import error_code
from tests.scoring_helpers import SELF, admin_headers, admin_user, world  # noqa: F401

BASE = "/api/cycles"

NEW_CYCLE = {
    "name": "Annual 2031",
    "type": "annual",
    "year": 2031,
    "startDate": "2031-01-01",
    "endDate": "2031-12-31",
}


def ann_and_bob(world, cycle):
    """Ann has one submitted self review, rated 4 on both questions, so her score is 4.00. Bob has none."""
    ann, bob = world.user("Ann Lee"), world.user("Bob Ray")
    world.join(cycle, ann)
    world.join(cycle, bob)
    world.review(cycle, ann, ann, SELF, 4, 4)
    return ann, bob


def results_of(db, cycle):
    # Ending the open transaction first, so the session sees what the request committed.
    db.rollback()
    return list(db.scalars(select(Result).where(Result.cycle_id == cycle.id).order_by(Result.user_id)))


def one_band(cycle, low="1.00", high="5.00", amounts=(900, 9000, 400, 3500)):
    manager_raise, manager_bonus, employee_raise, employee_bonus = amounts
    return RewardRule(
        cycle_id=cycle.id,
        min_score=Decimal(low),
        max_score=Decimal(high),
        manager_raise_amount=manager_raise,
        manager_bonus_amount=manager_bonus,
        employee_raise_amount=employee_raise,
        employee_bonus_amount=employee_bonus,
    )


# ------------------------------------------------------------------ close and reopen


def test_closing_stores_the_results(client, db, world, admin_headers):
    cycle = world.cycle(CycleStatus.open)
    ann, _bob = ann_and_bob(world, cycle)

    res = client.post(f"{BASE}/{cycle.id}/close", headers=admin_headers)

    assert res.status_code == 200
    stored = results_of(db, cycle)
    assert [(r.user_id, r.calculated_score) for r in stored] == [(ann.id, Decimal("4.00"))]


def test_reopening_discards_the_results_and_the_next_close_starts_again(client, db, world, admin_headers):
    cycle = world.cycle(CycleStatus.open)
    ann, _bob = ann_and_bob(world, cycle)
    client.post(f"{BASE}/{cycle.id}/close", headers=admin_headers)
    adjust = client.put(
        f"{BASE}/{cycle.id}/results/{ann.id}/adjustment",
        headers=admin_headers,
        json={"score": 4.6, "reason": "Led the migration."},
    )
    assert adjust.status_code == 200
    assert results_of(db, cycle)[0].adjusted_score is not None

    assert client.post(f"{BASE}/{cycle.id}/reopen", headers=admin_headers).status_code == 200
    assert results_of(db, cycle) == []

    assert client.post(f"{BASE}/{cycle.id}/close", headers=admin_headers).status_code == 200
    again = results_of(db, cycle)
    assert [(r.user_id, r.calculated_score, r.adjusted_score) for r in again] == [(ann.id, Decimal("4.00"), None)]


# ---------------------------------------------------------------------- finalize


def test_finalizing_is_refused_while_there_are_no_bands(client, db, world, admin_headers):
    cycle = world.cycle(CycleStatus.closed)

    res = client.post(f"{BASE}/{cycle.id}/finalize", headers=admin_headers)

    assert res.status_code == 409
    assert error_code(res) == "REWARD_BANDS_INCOMPLETE"
    assert [d["code"] for d in res.json()["error"]["details"]] == [rewards.NO_BANDS]
    assert client.get(f"{BASE}/{cycle.id}", headers=admin_headers).json()["status"] == "closed"


def test_finalizing_is_refused_while_the_bands_leave_a_gap(client, db, world, admin_headers):
    cycle = world.cycle(CycleStatus.closed)
    db.add(one_band(cycle, high="3.00"))
    db.commit()

    res = client.post(f"{BASE}/{cycle.id}/finalize", headers=admin_headers)

    assert res.status_code == 409
    assert error_code(res) == "REWARD_BANDS_INCOMPLETE"
    details = res.json()["error"]["details"]
    assert [d["code"] for d in details] == [rewards.GAP]
    assert details[0]["message"] == "No band covers the scores from 3.00 to 5.00."
    assert client.get(f"{BASE}/{cycle.id}", headers=admin_headers).json()["status"] == "closed"
    db.rollback()
    assert db.scalar(select(func.count()).select_from(RewardProposal)) == 0


def test_finalizing_makes_proposals_and_warns_about_people_without_a_result(client, db, world, admin_headers):
    cycle = world.cycle(CycleStatus.closed)
    ann, bob = ann_and_bob(world, cycle)
    world.calculate(cycle)
    band = one_band(cycle)
    db.add(band)
    db.commit()

    res = client.post(f"{BASE}/{cycle.id}/finalize", headers=admin_headers)

    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "finalized"
    assert body["warnings"] == [{"code": rewards.NO_RESULT, "userId": bob.id, "message": "Bob Ray has no result."}]
    db.rollback()
    proposals = list(db.scalars(select(RewardProposal).where(RewardProposal.cycle_id == cycle.id)))
    assert [
        (p.user_id, p.reward_rule_id, p.score, p.raise_amount, p.bonus_amount, p.status.value) for p in proposals
    ] == [(ann.id, band.id, Decimal("4.00"), 400, 3500, "proposed")]


# ------------------------------------------------------------- weights and copying


def test_a_new_cycle_stores_the_default_weights(client, db, world, admin_headers):
    res = client.post(BASE, json=NEW_CYCLE, headers=admin_headers)

    assert res.status_code == 201
    db.rollback()
    stored = db.scalar(select(func.count()).select_from(ScoreWeight).where(ScoreWeight.cycle_id == res.json()["id"]))
    assert stored == 8


def test_copying_a_cycle_copies_its_weights_and_bands(client, db, world, admin_headers, admin_user):
    source = world.cycle(CycleStatus.draft)
    weights = scoring.weights_of(db, source.id)
    weights[ScoreGroup.without_reports] = {
        ReviewType.self_: 30,
        ReviewType.manager: 50,
        ReviewType.peer: 20,
        ReviewType.upward: 0,
    }
    scoring.set_weights(db, admin_user.id, source.id, weights)
    db.add(one_band(source, amounts=(100, 200, 300, 400)))
    db.commit()
    body = {"name": "Annual 2030", "type": "annual", "year": 2030, "startDate": "2030-01-01", "endDate": "2030-12-31"}

    res = client.post(f"{BASE}/{source.id}/copy", headers=admin_headers, json=body)

    assert res.status_code == 201, res.text
    copy_id = res.json()["id"]
    db.rollback()
    assert scoring.weights_of(db, copy_id) == weights
    bands = list(db.scalars(select(RewardRule).where(RewardRule.cycle_id == copy_id)))
    assert [
        (
            b.min_score,
            b.max_score,
            b.manager_raise_amount,
            b.manager_bonus_amount,
            b.employee_raise_amount,
            b.employee_bonus_amount,
        )
        for b in bands
    ] == [(Decimal("1.00"), Decimal("5.00"), 100, 200, 300, 400)]


def test_weights_that_do_not_add_up_to_100_stop_a_cycle_from_opening(client, db, world, admin_headers):
    cycle = world.cycle(CycleStatus.draft)
    broken = scoring.weights_of(db, cycle.id)
    broken[ScoreGroup.without_reports][ReviewType.peer] += 1
    db.add_all(
        ScoreWeight(cycle_id=cycle.id, score_group=group, review_type=review_type, weight=weight)
        for group, values in broken.items()
        for review_type, weight in values.items()
    )
    db.commit()

    readiness = client.get(f"{BASE}/{cycle.id}/readiness", headers=admin_headers).json()
    assert readiness["ready"] is False
    assert scoring.WEIGHTS_SUM in [p["code"] for p in readiness["problems"]]

    res = client.post(f"{BASE}/{cycle.id}/open", headers=admin_headers)
    assert res.status_code == 409
    assert error_code(res) == "CYCLE_NOT_READY"
    assert scoring.WEIGHTS_SUM in [d["code"] for d in res.json()["error"]["details"]]
