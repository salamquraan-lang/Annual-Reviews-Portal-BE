# ruff: noqa: F811
# The fixtures are imported by name, and each test takes them as arguments.
"""SCR-3 to SCR-6: calculating results when a cycle closes, and the admin's views (S1 to S6, S10)."""

import pytest

from app.models import Cycle, CycleStatus, Result, Role, ScoreGroup
from app.services import scoring
from tests.conftest import error_code
from tests.scoring_helpers import (  # noqa: F401
    MANAGER,
    PEER,
    SELF,
    UPWARD,
    D,
    Team,
    World,
    admin_headers,
    admin_user,
    make_team,
    world,
)


def reviewed_team(world: World, status: CycleStatus = CycleStatus.closed) -> Team:
    """The worked example. A review's score is (clear + 3 x on_time) / 4.

    Ann: self 4, manager 4.5, peers 3.5, 4 and 3.75 (average 3.75), plus one draft that is left out.
         Without reports: (4 x 25 + 4.5 x 55 + 3.75 x 20) / 100 = 4.225, rounded to 4.23.
    Max: self 4, manager 2, one peer review (too few), upward 5, 4 and 3 (average 4).
         Manager: (4 x 25 + 2 x 40 + 4 x 15) / 80 = 3.00.
    Pia: a self review of 5 only. 5.00.
    Bea, Ben and Cal have no submitted review about them, so no result (S5).
    """
    team = make_team(world, status)
    ann, ben, cal = team.reports
    cycle, max_, bea, pia = team.cycle, team.manager, team.boss, team.outsider

    world.review(cycle, ann, ann, SELF, 4, 4, notes="I grew a lot.")
    world.review(cycle, max_, ann, MANAGER, 3, 5, comment="Keep it up.")
    world.review(cycle, ben, ann, PEER, 5, 3, comment="Great teammate.")
    world.review(cycle, cal, ann, PEER, 4, 4, notes="Ships fast.")
    world.review(cycle, pia, ann, PEER, 3, 4, comment="   ")
    world.review(cycle, bea, ann, PEER, 1, 1, comment="Draft, never sent.", submitted=False)

    world.review(cycle, max_, max_, SELF, 4, 4)
    world.review(cycle, bea, max_, MANAGER, 2, 2)
    world.review(cycle, pia, max_, PEER, 1, 1, comment="Hidden: only one peer.")
    world.review(cycle, ann, max_, UPWARD, 5, 5, comment="Clear goals.")
    world.review(cycle, ben, max_, UPWARD, 4, 4)
    world.review(cycle, cal, max_, UPWARD, 3, 3)

    world.review(cycle, pia, pia, SELF, 5, 5)
    return team


def results_url(cycle: Cycle, user=None) -> str:
    base = f"/api/cycles/{cycle.id}/results"
    return base if user is None else f"{base}/{user.id}"


# ------------------------------------------------------------- calculation


def test_closing_stores_one_result_per_person_with_a_score(db, world):
    team = reviewed_team(world)
    assert world.calculate(team.cycle) == 3

    results = {r.user_id: r for r in db.query(Result).filter(Result.cycle_id == team.cycle.id)}
    ann, max_, pia = team.reports[0], team.manager, team.outsider
    assert set(results) == {ann.id, max_.id, pia.id}
    assert (results[ann.id].calculated_score, results[ann.id].review_types_included) == (D("4.23"), 3)
    assert (results[max_.id].calculated_score, results[max_.id].review_types_included) == (D("3.00"), 3)
    assert (results[pia.id].calculated_score, results[pia.id].review_types_included) == (D("5.00"), 1)
    # S4: Max and Bea manage other participants. Ann and Pia do not.
    assert results[max_.id].score_group == ScoreGroup.managers
    assert results[ann.id].score_group == ScoreGroup.without_reports


def test_calculating_again_replaces_the_results(world):
    # S6: scores are calculated each time the cycle closes, also after a reopen.
    team = reviewed_team(world)
    world.calculate(team.cycle)
    assert world.calculate(team.cycle) == 3
    assert world.result_count(team.cycle) == 3


def test_reopening_discards_the_results(db, world):
    # C8.
    team = reviewed_team(world)
    world.calculate(team.cycle)
    scoring.discard_results(db, db.get(Cycle, team.cycle.id))
    db.commit()
    assert world.result_count(team.cycle) == 0


def test_the_cycle_weights_are_used(client, world, admin_headers):
    team = reviewed_team(world, CycleStatus.open)
    body = {
        "withoutReports": {"self": 0, "manager": 100, "peer": 0, "upward": 0},
        "managers": {"self": 15, "manager": 40, "peer": 25, "upward": 20},
    }
    assert client.put(f"/api/cycles/{team.cycle.id}/score-weights", headers=admin_headers, json=body).status_code == 200
    world.set_status(team.cycle, CycleStatus.closed)
    world.calculate(team.cycle)

    ann = client.get(results_url(team.cycle, team.reports[0]), headers=admin_headers).json()
    # Only the manager review counts: 4.5. Self and peer have weight 0, so they are not included.
    assert ann["finalScore"] == 4.5
    assert [t["reviewType"] for t in ann["reviewTypes"] if t["included"]] == ["manager"]


# -------------------------------------------------------------- admin list


def test_list_every_participant_with_their_result(client, world, admin_headers):
    team = reviewed_team(world)
    world.calculate(team.cycle)

    res = client.get(results_url(team.cycle), headers=admin_headers)
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 6
    rows = {item["user"]["name"]: item for item in body["items"]}
    assert list(rows) == ["Ann Report", "Bea Boss", "Ben Report", "Cal Report", "Max Manager", "Pia Peer"]
    assert rows["Ann Report"] == {
        "user": {"id": team.reports[0].id, "name": "Ann Report"},
        "department": {"id": world.department.id, "name": "Engineering"},
        "manager": {"id": team.manager.id, "name": "Max Manager"},
        "group": "without_reports",
        "finalScore": 4.23,
        "calculatedScore": 4.23,
        "adjusted": False,
        "reviewTypesIncluded": 3,
    }
    assert rows["Bea Boss"]["finalScore"] is None and rows["Bea Boss"]["group"] is None


@pytest.mark.parametrize(
    ("query", "names"),
    [
        ("hasResult=false", ["Bea Boss", "Ben Report", "Cal Report"]),
        ("hasResult=true", ["Ann Report", "Max Manager", "Pia Peer"]),
        ("adjusted=true", ["Pia Peer"]),
        ("adjusted=false", ["Ann Report", "Max Manager"]),
        ("managerId={manager}", ["Ann Report", "Ben Report", "Cal Report"]),
        ("managerId={manager}&hasResult=true", ["Ann Report"]),
        ("pageSize=2&page=2", ["Ben Report", "Cal Report"]),
    ],
)
def test_list_filters(client, world, admin_headers, query, names):
    team = reviewed_team(world)
    world.calculate(team.cycle)
    client.put(
        results_url(team.cycle, team.outsider) + "/adjustment",
        headers=admin_headers,
        json={"score": 4.5, "reason": "Calibration."},
    )
    res = client.get(results_url(team.cycle) + "?" + query.format(manager=team.manager.id), headers=admin_headers)
    assert res.status_code == 200, res.text
    assert [item["user"]["name"] for item in res.json()["items"]] == names


@pytest.mark.parametrize("status", [CycleStatus.draft, CycleStatus.open])
def test_no_results_before_the_close(client, world, admin_headers, status):
    team = make_team(world, status)
    for url in (results_url(team.cycle), results_url(team.cycle, team.manager)):
        res = client.get(url, headers=admin_headers)
        assert res.status_code == 409
        assert error_code(res) == scoring.RESULTS_NOT_AVAILABLE


@pytest.mark.parametrize("role", [Role.employee, Role.manager, Role.super_admin])
def test_only_admins_read_all_results(client, world, role):
    # S12: the super admin sees no results.
    team = reviewed_team(world)
    world.calculate(team.cycle)
    headers = world.headers(world.user("Someone Else", role))
    assert client.get(results_url(team.cycle), headers=headers).status_code == 403
    assert client.get(results_url(team.cycle, team.manager), headers=headers).status_code == 403


# --------------------------------------------------------- admin breakdown


def test_breakdown_of_one_person(client, world, admin_headers):
    team = reviewed_team(world)
    world.calculate(team.cycle)
    ann = team.reports[0]

    res = client.get(results_url(team.cycle, ann), headers=admin_headers)
    assert res.status_code == 200
    body = res.json()
    assert body["cycle"] == {"id": team.cycle.id, "name": team.cycle.name, "status": "closed"}
    assert body["user"] == {"id": ann.id, "name": "Ann Report"}
    assert body["group"] == "without_reports"
    assert (body["finalScore"], body["calculatedScore"], body["adjustment"]) == (4.23, 4.23, None)
    assert body["reviewTypes"] == [
        {"reviewType": "self", "weight": 25, "score": 4.0, "responses": 1, "included": True},
        {"reviewType": "manager", "weight": 55, "score": 4.5, "responses": 1, "included": True},
        {"reviewType": "peer", "weight": 20, "score": 3.75, "responses": 3, "included": True},
        {"reviewType": "upward", "weight": 0, "score": None, "responses": 0, "included": False},
    ]
    # S1: Communication is rated 4, 3, 5, 4 and 3; Delivery 4, 5, 3, 4 and 4.
    assert body["criteria"] == [
        {"criterion": {"id": world.form.communication.id, "name": "Communication"}, "score": 3.8},
        {"criterion": {"id": world.form.delivery.id, "name": "Delivery"}, "score": 4.0},
    ]


def test_breakdown_shows_types_that_have_too_few_responses(client, world, admin_headers):
    team = reviewed_team(world)
    world.calculate(team.cycle)
    body = client.get(results_url(team.cycle, team.manager), headers=admin_headers).json()
    types = {t["reviewType"]: t for t in body["reviewTypes"]}
    assert body["group"] == "managers" and body["finalScore"] == 3.0
    assert types["peer"] == {"reviewType": "peer", "weight": 20, "score": None, "responses": 1, "included": False}
    assert types["upward"] == {"reviewType": "upward", "weight": 15, "score": 4.0, "responses": 3, "included": True}


def test_breakdown_of_a_person_without_a_result(client, world, admin_headers):
    team = reviewed_team(world)
    world.calculate(team.cycle)
    body = client.get(results_url(team.cycle, team.boss), headers=admin_headers).json()
    assert (body["finalScore"], body["group"], body["criteria"]) == (None, "managers", [])


def test_breakdown_of_someone_who_is_not_a_participant(client, world, admin_headers, admin_user):
    team = reviewed_team(world)
    res = client.get(results_url(team.cycle, admin_user), headers=admin_headers)
    assert res.status_code == 404
    assert error_code(res) == scoring.PARTICIPANT_NOT_FOUND


# -------------------------------------------------------------- adjusting


def test_adjust_a_result(client, world, admin_headers, admin_user):
    # SCR-6 and S10.
    team = reviewed_team(world)
    world.calculate(team.cycle)
    ann = team.reports[0]

    res = client.put(
        results_url(team.cycle, ann) + "/adjustment",
        headers=admin_headers,
        json={"score": 3.5, "reason": "  Calibration meeting.  "},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["finalScore"], body["calculatedScore"]) == (3.5, 4.23)
    adjustment = body["adjustment"]
    assert (adjustment["score"], adjustment["reason"]) == (3.5, "Calibration meeting.")
    assert adjustment["adjustedBy"] == {"id": admin_user.id, "name": "Ada Admin"}
    assert adjustment["adjustedAt"].endswith("Z")

    # It can be adjusted again while the cycle is closed.
    res = client.put(
        results_url(team.cycle, ann) + "/adjustment", headers=admin_headers, json={"score": 4, "reason": "Again."}
    )
    assert res.json()["finalScore"] == 4.0


@pytest.mark.parametrize(
    "body",
    [
        {"score": 3.5},
        {"score": 3.5, "reason": "   "},
        {"score": 3.5, "reason": "x" * 501},
        {"score": 3.555, "reason": "Too precise."},
        {"score": 0.5, "reason": "Too low."},
        {"score": 5.5, "reason": "Too high."},
        {"score": "3.5", "reason": "A string."},
        {"reason": "No score."},
    ],
)
def test_invalid_adjustments_are_refused(client, world, admin_headers, body):
    team = reviewed_team(world)
    world.calculate(team.cycle)
    res = client.put(results_url(team.cycle, team.reports[0]) + "/adjustment", headers=admin_headers, json=body)
    assert res.status_code == 400
    assert error_code(res) == "VALIDATION_ERROR"


def test_a_person_without_a_result_cannot_be_adjusted(client, world, admin_headers):
    team = reviewed_team(world)
    world.calculate(team.cycle)
    res = client.put(
        results_url(team.cycle, team.boss) + "/adjustment", headers=admin_headers, json={"score": 3, "reason": "No."}
    )
    assert res.status_code == 404
    assert error_code(res) == scoring.RESULT_NOT_FOUND


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (CycleStatus.finalized, scoring.RESULTS_FROZEN),
        (CycleStatus.open, scoring.RESULTS_NOT_AVAILABLE),
    ],
)
def test_adjusting_works_only_while_the_cycle_is_closed(client, world, admin_headers, status, code):
    # S10 and S11.
    team = reviewed_team(world)
    world.calculate(team.cycle)
    world.set_status(team.cycle, status)
    res = client.put(
        results_url(team.cycle, team.reports[0]) + "/adjustment",
        headers=admin_headers,
        json={"score": 3, "reason": "Late."},
    )
    assert res.status_code == 409
    assert error_code(res) == code


def test_reopening_discards_the_adjustment(client, db, world, admin_headers):
    # S10 and C8: reopen, then close again.
    team = reviewed_team(world)
    world.calculate(team.cycle)
    client.put(
        results_url(team.cycle, team.reports[0]) + "/adjustment",
        headers=admin_headers,
        json={"score": 2, "reason": "x"},
    )
    scoring.discard_results(db, db.get(Cycle, team.cycle.id))
    db.commit()
    world.calculate(team.cycle)
    body = client.get(results_url(team.cycle, team.reports[0]), headers=admin_headers).json()
    assert (body["finalScore"], body["adjustment"]) == (4.23, None)


def test_an_admin_cannot_adjust_their_own_result(client, world, admin_headers):
    # V4: an admin has the reviewee's limits on their own result. Another admin adjusts it.
    team = reviewed_team(world)
    world.calculate(team.cycle)
    ann = team.reports[0]
    ann.role = Role.admin
    world.db.commit()

    url = results_url(team.cycle, ann) + "/adjustment"
    res = client.put(url, headers=world.headers(ann), json={"score": 5, "reason": "Mine."})
    assert res.status_code == 403
    assert error_code(res) == scoring.OWN_RESULT
    assert client.get(results_url(team.cycle, ann), headers=admin_headers).json()["adjustment"] is None

    res = client.put(url, headers=admin_headers, json={"score": 4.5, "reason": "Calibration meeting."})
    assert res.status_code == 200


# ---------------------------------------------------------------- sorting


def assert_sorted(values: list, descending: bool = False) -> None:
    """Empty values last in both directions; the rest in order (names ignoring case, as MySQL does)."""
    present = [v for v in values if v is not None]
    assert values == present + [None] * (len(values) - len(present))
    key = (lambda v: v.lower()) if present and isinstance(present[0], str) else None
    assert present == sorted(present, key=key, reverse=descending)


RESULT_SORTS = {
    "name": lambda item: item["user"]["name"],
    "department": lambda item: item["department"]["name"],
    "manager": lambda item: item["manager"] and item["manager"]["name"],
    "calculatedScore": lambda item: item["calculatedScore"],
    "finalScore": lambda item: item["finalScore"],
}


@pytest.mark.parametrize("direction", ["asc", "desc"])
@pytest.mark.parametrize("field", list(RESULT_SORTS))
def test_list_sorting(client, world, admin_headers, field, direction):
    team = reviewed_team(world)
    world.calculate(team.cycle)
    # Pia's final score is now her adjusted 1.5, below everyone else's calculated score.
    client.put(
        results_url(team.cycle, team.outsider) + "/adjustment",
        headers=admin_headers,
        json={"score": 1.5, "reason": "Calibration."},
    )
    url = f"{results_url(team.cycle)}?sortBy={field}&sortDir={direction}"

    items = client.get(url, headers=admin_headers).json()["items"]

    assert len(items) == 6
    assert_sorted([RESULT_SORTS[field](item) for item in items], descending=direction == "desc")
    if field == "finalScore":
        assert (items[0 if direction == "asc" else 2]["user"]["name"]) == "Pia Peer"


def test_sorting_keeps_one_order_across_pages(client, world, admin_headers):
    # Everyone is in the same department, so only the tie breaker decides the order.
    team = reviewed_team(world)
    world.calculate(team.cycle)
    url = f"{results_url(team.cycle)}?sortBy=department&sortDir=desc"

    everyone = [item["user"]["id"] for item in client.get(url, headers=admin_headers).json()["items"]]
    paged = [
        item["user"]["id"]
        for page in (1, 2, 3)
        for item in client.get(f"{url}&pageSize=2&page={page}", headers=admin_headers).json()["items"]
    ]

    assert paged == everyone
    assert len(set(everyone)) == 6


def test_sorting_combines_with_filters(client, world, admin_headers):
    team = reviewed_team(world)
    world.calculate(team.cycle)
    url = f"{results_url(team.cycle)}?managerId={team.manager.id}&sortBy=name&sortDir=desc"

    names = [item["user"]["name"] for item in client.get(url, headers=admin_headers).json()["items"]]

    assert names == ["Cal Report", "Ben Report", "Ann Report"]


@pytest.mark.parametrize("query", ["sortBy=salary", "sortBy=name&sortDir=up", "sortDir=desc&sortBy="])
def test_unknown_sorting_is_refused(client, world, admin_headers, query):
    team = reviewed_team(world)
    world.calculate(team.cycle)

    res = client.get(f"{results_url(team.cycle)}?{query}", headers=admin_headers)

    assert res.status_code == 400
    assert error_code(res) == "VALIDATION_ERROR"
