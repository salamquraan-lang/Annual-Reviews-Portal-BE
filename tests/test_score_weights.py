# ruff: noqa: F811
# The fixtures are imported by name, and each test takes them as arguments.
"""SCR-1 and SCR-2: the score weights of a cycle (S7, S8, S9)."""

import pytest
from sqlalchemy import func, select

from app.models import CycleStatus, Role, ScoreWeight
from app.services import scoring
from tests.conftest import error_code
from tests.scoring_helpers import admin_headers, admin_user, world  # noqa: F401

DEFAULTS = {
    "withoutReports": {"self": 20, "manager": 50, "peer": 30, "upward": 0},
    "managers": {"self": 15, "manager": 40, "peer": 25, "upward": 20},
}
CHANGED = {
    "withoutReports": {"self": 10, "manager": 60, "peer": 30, "upward": 0},
    "managers": {"self": 10, "manager": 40, "peer": 20, "upward": 30},
}


def url(cycle) -> str:
    return f"/api/cycles/{cycle.id}/score-weights"


def test_a_new_cycle_has_the_pdf_defaults(client, world, admin_headers):
    cycle = world.cycle(CycleStatus.draft)
    res = client.get(url(cycle), headers=admin_headers)
    assert res.status_code == 200
    assert res.json() == {"cycleId": cycle.id, "editable": True, **DEFAULTS}


def test_set_the_weights_of_a_draft_cycle(client, world, admin_headers):
    cycle = world.cycle(CycleStatus.draft)
    res = client.put(url(cycle), headers=admin_headers, json=CHANGED)
    assert res.status_code == 200, res.text
    assert res.json() == {"cycleId": cycle.id, "editable": True, **CHANGED}
    assert client.get(url(cycle), headers=admin_headers).json()["managers"] == CHANGED["managers"]


def test_weights_can_change_while_the_cycle_is_open(client, world, admin_headers):
    cycle = world.cycle(CycleStatus.open)
    assert client.put(url(cycle), headers=admin_headers, json=CHANGED).status_code == 200


@pytest.mark.parametrize("status", [CycleStatus.closed, CycleStatus.finalized])
def test_weights_are_locked_once_the_cycle_closes(client, world, admin_headers, status):
    # S9.
    cycle = world.cycle(status)
    res = client.put(url(cycle), headers=admin_headers, json=CHANGED)
    assert res.status_code == 409
    assert error_code(res) == scoring.WEIGHTS_LOCKED
    assert client.get(url(cycle), headers=admin_headers).json()["editable"] is False


@pytest.mark.parametrize(
    "body",
    [
        # A group that does not add up to 100.
        {**CHANGED, "managers": {"self": 10, "manager": 40, "peer": 20, "upward": 20}},
        # People without reports have no upward weight.
        {**CHANGED, "withoutReports": {"self": 10, "manager": 50, "peer": 30, "upward": 10}},
        # Out of range.
        {**CHANGED, "managers": {"self": -10, "manager": 60, "peer": 20, "upward": 30}},
        # Not a whole number, and a number inside a string.
        {**CHANGED, "managers": {"self": 10.5, "manager": 39.5, "peer": 20, "upward": 30}},
        {**CHANGED, "managers": {"self": "10", "manager": 40, "peer": 20, "upward": 30}},
        # A missing type, a missing group, and an unknown key.
        {**CHANGED, "managers": {"self": 10, "manager": 70, "peer": 20}},
        {"withoutReports": CHANGED["withoutReports"]},
        {**CHANGED, "extra": 1},
    ],
)
def test_invalid_weights_are_refused(client, world, admin_headers, body):
    cycle = world.cycle(CycleStatus.draft)
    res = client.put(url(cycle), headers=admin_headers, json=body)
    assert res.status_code == 400
    assert error_code(res) == "VALIDATION_ERROR"


def test_unknown_cycle(client, admin_headers):
    res = client.get("/api/cycles/999999/score-weights", headers=admin_headers)
    assert res.status_code == 404
    assert error_code(res) == scoring.CYCLE_NOT_FOUND


@pytest.mark.parametrize("role", [Role.employee, Role.manager, Role.super_admin])
def test_only_admins_see_or_set_weights(client, world, role):
    cycle = world.cycle(CycleStatus.draft)
    headers = world.headers(world.user("Someone Else", role))
    assert client.get(url(cycle), headers=headers).status_code == 403
    assert client.put(url(cycle), headers=headers, json=CHANGED).status_code == 403


def test_hooks_store_and_copy_weights(client, db, world, admin_headers):
    # For services.cycles: a new cycle stores the defaults, a copy takes the source's weights.
    source = world.cycle(CycleStatus.draft)
    client.put(url(source), headers=admin_headers, json=CHANGED)
    fresh = world.cycle(CycleStatus.draft)
    copy = world.cycle(CycleStatus.draft)
    scoring.create_default_weights(db, fresh)
    scoring.copy_weights(db, source, copy)
    db.commit()

    count = db.scalar(select(func.count()).select_from(ScoreWeight).where(ScoreWeight.cycle_id == fresh.id))
    assert count == 8
    assert client.get(url(fresh), headers=admin_headers).json()["managers"] == DEFAULTS["managers"]
    assert client.get(url(copy), headers=admin_headers).json()["managers"] == CHANGED["managers"]
    assert scoring.weight_problems(db, copy) == []
