# ruff: noqa: F811
# The fixtures are imported by name, and each test takes them as arguments.
"""SCR-7 to SCR-10: what employees and managers see of results, after finalization (S12)."""

import pytest

from app.models import CycleStatus, Role
from app.services import scoring
from tests.conftest import error_code
from tests.scoring_helpers import admin_headers, admin_user, world  # noqa: F401
from tests.test_results import reviewed_team


def finalized_team(world):
    team = reviewed_team(world)
    world.calculate(team.cycle)
    world.set_status(team.cycle, CycleStatus.finalized)
    return team


def test_my_result_in_a_finalized_cycle(client, world):
    team = finalized_team(world)
    ann = team.reports[0]

    res = client.get(f"/api/users/me/results/{team.cycle.id}", headers=world.headers(ann))
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["cycle"] == {"id": team.cycle.id, "name": team.cycle.name, "status": "finalized"}
    assert body["finalScore"] == 4.18
    # Only the types that have a score. No response counts, no authors.
    assert body["reviewTypes"] == [
        {"reviewType": "self", "weight": 20, "score": 4.0},
        {"reviewType": "manager", "weight": 50, "score": 4.5},
        {"reviewType": "peer", "weight": 30, "score": 3.75},
    ]
    assert [c["score"] for c in body["criteria"]] == [3.8, 4.0]
    assert body["reward"] is None


def test_comments_have_no_authors_and_skip_drafts_and_blanks(client, world):
    team = finalized_team(world)
    body = client.get(f"/api/users/me/results/{team.cycle.id}", headers=world.headers(team.reports[0])).json()
    assert [(c["reviewType"], c["question"]["text"], c["comment"]) for c in body["comments"]] == [
        ("self", "Anything else?", "I grew a lot."),
        ("manager", "Explains ideas clearly.", "Keep it up."),
        ("peer", "Explains ideas clearly.", "Great teammate."),
        ("peer", "Anything else?", "Ships fast."),
    ]
    assert all(set(c) == {"reviewType", "criterion", "question", "comment"} for c in body["comments"])


def test_peer_comments_stay_hidden_with_fewer_than_three_peers(client, world):
    # S12 and R6: Max has one peer review, so neither its score nor its comment appears.
    team = finalized_team(world)
    body = client.get(f"/api/users/me/results/{team.cycle.id}", headers=world.headers(team.manager)).json()
    assert [t["reviewType"] for t in body["reviewTypes"]] == ["self", "manager", "upward"]
    assert [c["comment"] for c in body["comments"]] == ["Clear goals."]


@pytest.mark.parametrize("status", [CycleStatus.closed, CycleStatus.open])
def test_no_result_before_finalization(client, world, status):
    team = finalized_team(world)
    world.set_status(team.cycle, status)
    res = client.get(f"/api/users/me/results/{team.cycle.id}", headers=world.headers(team.reports[0]))
    assert res.status_code == 409
    assert error_code(res) == scoring.RESULTS_NOT_AVAILABLE


def test_someone_without_a_result(client, world):
    team = finalized_team(world)
    res = client.get(f"/api/users/me/results/{team.cycle.id}", headers=world.headers(team.boss))
    assert res.status_code == 404
    assert error_code(res) == scoring.RESULT_NOT_FOUND


def test_my_results_list_only_finalized_cycles(client, world):
    team = finalized_team(world)
    later = world.cycle(CycleStatus.closed)
    world.join(later, team.reports[0])
    world.review(later, team.reports[0], team.reports[0], scoring.ReviewType.self_, 2, 2)
    world.calculate(later)

    res = client.get("/api/users/me/results", headers=world.headers(team.reports[0]))
    assert res.status_code == 200
    assert res.json() == {
        "items": [
            {
                "cycle": {"id": team.cycle.id, "name": team.cycle.name, "status": "finalized"},
                "year": team.cycle.year,
                "finalScore": 4.18,
                "reward": None,
            }
        ]
    }


def test_super_admin_sees_no_results(client, world):
    team = finalized_team(world)
    headers = world.headers(world.user("Sam Super", Role.super_admin))
    assert client.get("/api/users/me/results", headers=headers).status_code == 403
    assert client.get(f"/api/users/me/results/{team.cycle.id}", headers=headers).status_code == 403
    assert client.get(f"/api/cycles/{team.cycle.id}/team-results", headers=headers).status_code == 403


# ------------------------------------------------------------------- team


def test_a_manager_lists_their_direct_reports(client, world):
    team = finalized_team(world)
    res = client.get(f"/api/cycles/{team.cycle.id}/team-results", headers=world.headers(team.manager))
    assert res.status_code == 200
    assert res.json() == {
        "items": [
            {"user": {"id": team.reports[0].id, "name": "Ann Report"}, "finalScore": 4.18},
            {"user": {"id": team.reports[1].id, "name": "Ben Report"}, "finalScore": None},
            {"user": {"id": team.reports[2].id, "name": "Cal Report"}, "finalScore": None},
        ]
    }


def test_a_manager_sees_a_report_without_comments(client, world):
    team = finalized_team(world)
    ann = team.reports[0]
    res = client.get(f"/api/cycles/{team.cycle.id}/team-results/{ann.id}", headers=world.headers(team.manager))
    assert res.status_code == 200
    body = res.json()
    assert set(body) == {"cycle", "user", "finalScore", "reviewTypes", "criteria"}
    assert body["finalScore"] == 4.18
    assert [t["reviewType"] for t in body["reviewTypes"]] == ["self", "manager", "peer"]


def test_a_manager_sees_the_adjusted_score(client, world, admin_headers):
    team = reviewed_team(world)
    world.calculate(team.cycle)
    client.put(
        f"/api/cycles/{team.cycle.id}/results/{team.reports[0].id}/adjustment",
        headers=admin_headers,
        json={"score": 3.9, "reason": "Calibration."},
    )
    world.set_status(team.cycle, CycleStatus.finalized)
    items = client.get(f"/api/cycles/{team.cycle.id}/team-results", headers=world.headers(team.manager)).json()["items"]
    assert items[0]["finalScore"] == 3.9


@pytest.mark.parametrize("who", ["boss", "report", "outsider"])
def test_only_the_direct_manager_sees_a_report(client, world, who):
    # Bea manages Max, not Ann. Ann and Pia manage nobody. The same 404 every time.
    team = finalized_team(world)
    caller = {"boss": team.boss, "report": team.reports[1], "outsider": team.outsider}[who]
    res = client.get(f"/api/cycles/{team.cycle.id}/team-results/{team.reports[0].id}", headers=world.headers(caller))
    assert res.status_code == 404
    assert error_code(res) == scoring.TEAM_MEMBER_NOT_FOUND


def test_someone_with_no_reports_gets_an_empty_team(client, world):
    team = finalized_team(world)
    res = client.get(f"/api/cycles/{team.cycle.id}/team-results", headers=world.headers(team.reports[0]))
    assert res.json() == {"items": []}


def test_team_results_wait_for_finalization(client, world):
    team = reviewed_team(world)
    world.calculate(team.cycle)
    res = client.get(f"/api/cycles/{team.cycle.id}/team-results", headers=world.headers(team.manager))
    assert res.status_code == 409
    assert error_code(res) == scoring.RESULTS_NOT_AVAILABLE
