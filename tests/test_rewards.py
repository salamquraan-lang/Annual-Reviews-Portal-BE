# ruff: noqa: F811
# The fixtures are imported by name, and each test takes them as arguments.
"""RWD-1 to RWD-12: reward bands and reward proposals (RW1 to RW8, S13)."""

import pytest
from sqlalchemy import func, select

from app.models import Cycle, CycleStatus, RewardProposal, RewardRule, Role
from app.services import rewards
from tests.conftest import error_code
from tests.scoring_helpers import admin_headers, admin_user, world  # noqa: F401
from tests.test_results import reviewed_team

STANDARD = [
    {"minScore": 1, "maxScore": 3, "raisePct": 2, "bonusPct": 1},
    {"minScore": 3, "maxScore": 4.5, "raisePct": 4, "bonusPct": 2.5},
    {"minScore": 4.5, "maxScore": 5, "raisePct": 6, "bonusPct": 3},
]


def bands_url(cycle) -> str:
    return f"/api/cycles/{cycle.id}/reward-bands"


def add_bands(client, headers, cycle, bands=STANDARD) -> list[int]:
    ids = []
    for band in bands:
        res = client.post(bands_url(cycle), headers=headers, json=band)
        assert res.status_code == 201, res.text
        ids.append(res.json()["id"])
    return ids


# ------------------------------------------------------------------- bands


def test_a_new_cycle_has_no_bands(client, world, admin_headers):
    cycle = world.cycle(CycleStatus.draft)
    res = client.get(bands_url(cycle), headers=admin_headers)
    assert res.status_code == 200
    body = res.json()
    assert (body["cycleId"], body["editable"], body["items"]) == (cycle.id, True, [])
    assert [p["code"] for p in body["problems"]] == [rewards.NO_BANDS]


def test_create_bands_that_cover_every_score(client, world, admin_headers):
    cycle = world.cycle(CycleStatus.draft)
    res = client.post(bands_url(cycle), headers=admin_headers, json=STANDARD[1])
    assert res.status_code == 201
    band = res.json()
    assert res.headers["Location"] == f"/api/reward-bands/{band['id']}"
    assert band == {
        "id": band["id"],
        "cycleId": cycle.id,
        "minScore": 3.0,
        "maxScore": 4.5,
        "raisePct": 4.0,
        "bonusPct": 2.5,
    }

    add_bands(client, admin_headers, cycle, [STANDARD[2], STANDARD[0]])
    body = client.get(bands_url(cycle), headers=admin_headers).json()
    # In score order, and complete.
    assert [b["minScore"] for b in body["items"]] == [1.0, 3.0, 4.5]
    assert body["problems"] == []


def test_gaps_and_overlaps_are_listed_but_allowed(client, world, admin_headers):
    # RWD-1: the list warns. Finalizing is what refuses (RW2).
    cycle = world.cycle(CycleStatus.draft)
    add_bands(client, admin_headers, cycle, [STANDARD[0], {**STANDARD[1], "minScore": 2.5}])
    problems = client.get(bands_url(cycle), headers=admin_headers).json()["problems"]
    assert [p["code"] for p in problems] == [rewards.OVERLAP, rewards.GAP]
    assert problems[0]["message"] == "Bands overlap from 2.50 to 3.00."
    assert problems[1]["message"] == "No band covers the scores from 4.50 to 5.00."


@pytest.mark.parametrize(
    "body",
    [
        {**STANDARD[0], "minScore": 3},
        {**STANDARD[0], "maxScore": 0.5},
        {**STANDARD[0], "maxScore": 5.5},
        {**STANDARD[0], "maxScore": 2.555},
        {**STANDARD[0], "raisePct": -1},
        {**STANDARD[0], "bonusPct": 1000},
        {**STANDARD[0], "bonusPct": "1"},
        {"minScore": 1, "maxScore": 3, "raisePct": 2},
        {**STANDARD[0], "label": "Low"},
    ],
)
def test_invalid_bands_are_refused(client, world, admin_headers, body):
    cycle = world.cycle(CycleStatus.draft)
    res = client.post(bands_url(cycle), headers=admin_headers, json=body)
    assert res.status_code == 400
    assert error_code(res) == "VALIDATION_ERROR"


def test_edit_a_band(client, world, admin_headers):
    cycle = world.cycle(CycleStatus.closed)
    band_id = add_bands(client, admin_headers, cycle, [STANDARD[0]])[0]
    res = client.patch(f"/api/reward-bands/{band_id}", headers=admin_headers, json={"maxScore": 5, "bonusPct": 0})
    assert res.status_code == 200, res.text
    assert res.json()["maxScore"] == 5.0 and res.json()["bonusPct"] == 0.0 and res.json()["raisePct"] == 2.0
    assert client.get(bands_url(cycle), headers=admin_headers).json()["problems"] == []


@pytest.mark.parametrize("body", [{}, {"raisePct": None}, {"minScore": 1.001}])
def test_invalid_edits_are_refused(client, world, admin_headers, body):
    cycle = world.cycle(CycleStatus.draft)
    band_id = add_bands(client, admin_headers, cycle, [STANDARD[0]])[0]
    res = client.patch(f"/api/reward-bands/{band_id}", headers=admin_headers, json=body)
    assert res.status_code == 400
    assert error_code(res) == "VALIDATION_ERROR"


def test_an_edit_cannot_turn_a_band_around(client, world, admin_headers):
    cycle = world.cycle(CycleStatus.draft)
    band_id = add_bands(client, admin_headers, cycle, [STANDARD[0]])[0]
    res = client.patch(f"/api/reward-bands/{band_id}", headers=admin_headers, json={"minScore": 4})
    assert res.status_code == 400
    assert error_code(res) == rewards.BAND_RANGE_INVALID


def test_delete_a_band(client, world, admin_headers):
    cycle = world.cycle(CycleStatus.draft)
    first, second = add_bands(client, admin_headers, cycle, STANDARD[:2])
    assert client.delete(f"/api/reward-bands/{first}", headers=admin_headers).status_code == 204
    assert [b["id"] for b in client.get(bands_url(cycle), headers=admin_headers).json()["items"]] == [second]
    res = client.delete(f"/api/reward-bands/{first}", headers=admin_headers)
    assert res.status_code == 404
    assert error_code(res) == rewards.BAND_NOT_FOUND


def test_bands_are_locked_once_the_cycle_is_finalized(client, world, admin_headers):
    # RW3.
    cycle = world.cycle(CycleStatus.closed)
    band_id = add_bands(client, admin_headers, cycle, [STANDARD[0]])[0]
    world.set_status(cycle, CycleStatus.finalized)
    for res in (
        client.post(bands_url(cycle), headers=admin_headers, json=STANDARD[1]),
        client.patch(f"/api/reward-bands/{band_id}", headers=admin_headers, json={"raisePct": 9}),
        client.delete(f"/api/reward-bands/{band_id}", headers=admin_headers),
    ):
        assert res.status_code == 409
        assert error_code(res) == rewards.BANDS_LOCKED
    assert client.get(bands_url(cycle), headers=admin_headers).json()["editable"] is False


def test_bands_of_an_unknown_cycle(client, admin_headers):
    res = client.post("/api/cycles/999999/reward-bands", headers=admin_headers, json=STANDARD[0])
    assert res.status_code == 404
    assert error_code(res) == rewards.CYCLE_NOT_FOUND


def test_band_hooks(client, db, world, admin_headers):
    # For services.cycles: finalizing checks the bands, and copying a cycle copies them.
    source = world.cycle(CycleStatus.draft)
    add_bands(client, admin_headers, source)
    copy = world.cycle(CycleStatus.draft)
    rewards.copy_bands(db, db.get(Cycle, source.id), db.get(Cycle, copy.id))
    db.commit()
    assert rewards.band_problems(db, db.get(Cycle, copy.id)) == []
    count = db.scalar(select(func.count()).select_from(RewardRule).where(RewardRule.cycle_id == copy.id))
    assert count == 3
    assert [p.code for p in rewards.band_problems(db, world.cycle(CycleStatus.draft))] == [rewards.NO_BANDS]


# --------------------------------------------------------------- proposals


def finalize(client, db, world, admin_headers):
    """The worked example of test_results, with Max adjusted to 4.6, then finalized.

    Ann 4.18 -> 3 to 4.5 (4 and 2.5). Max 4.6 -> 4.5 to 5 (6 and 3). Pia 5.00 -> 4.5 to 5.
    Bea, Ben and Cal have no result, so no proposal (S13).
    """
    team = reviewed_team(world)
    world.calculate(team.cycle)
    add_bands(client, admin_headers, team.cycle)
    res = client.put(
        f"/api/cycles/{team.cycle.id}/results/{team.manager.id}/adjustment",
        headers=admin_headers,
        json={"score": 4.6, "reason": "Led the migration."},
    )
    assert res.status_code == 200
    # What services.cycles.finalize_cycle will do once its hooks call this module.
    cycle = db.get(Cycle, team.cycle.id, populate_existing=True)
    cycle.status = CycleStatus.finalized
    missing = rewards.create_proposals(db, cycle)
    db.commit()
    team.missing = missing
    return team


def proposals(client, headers, team, query: str = "") -> dict:
    res = client.get(f"/api/cycles/{team.cycle.id}/reward-proposals{query}", headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def by_name(body: dict) -> dict[str, dict]:
    return {item["user"]["name"]: item for item in body["items"]}


def test_finalizing_makes_one_proposal_per_result(client, db, world, admin_headers):
    team = finalize(client, db, world, admin_headers)
    assert [(m.name) for m in team.missing] == ["Bea Boss", "Ben Report", "Cal Report"]

    body = proposals(client, admin_headers, team)
    assert body["total"] == 3
    items = by_name(body)
    assert list(items) == ["Ann Report", "Max Manager", "Pia Peer"]
    assert items["Ann Report"] | {"id": 0} == {
        "id": 0,
        "cycleId": team.cycle.id,
        "user": {"id": team.reports[0].id, "name": "Ann Report"},
        "department": {"id": world.department.id, "name": "Engineering"},
        "finalScore": 4.18,
        "raisePct": 4.0,
        "bonusPct": 2.5,
        "status": "proposed",
    }
    # RW4: the adjusted score chooses the band. 5.00 falls in the top band.
    assert (items["Max Manager"]["finalScore"], items["Max Manager"]["raisePct"]) == (4.6, 6.0)
    assert (items["Pia Peer"]["finalScore"], items["Pia Peer"]["bonusPct"]) == (5.0, 3.0)


def test_making_proposals_twice_adds_none(client, db, world, admin_headers):
    team = finalize(client, db, world, admin_headers)
    rewards.create_proposals(db, db.get(Cycle, team.cycle.id))
    db.commit()
    count = db.scalar(select(func.count()).select_from(RewardProposal).where(RewardProposal.cycle_id == team.cycle.id))
    assert count == 3


def test_no_proposals_before_finalization(client, world, admin_headers):
    team = reviewed_team(world)
    res = client.get(f"/api/cycles/{team.cycle.id}/reward-proposals", headers=admin_headers)
    assert res.status_code == 409
    assert error_code(res) == rewards.PROPOSALS_NOT_AVAILABLE


def test_proposal_detail(client, db, world, admin_headers):
    team = finalize(client, db, world, admin_headers)
    ann_id = by_name(proposals(client, admin_headers, team))["Ann Report"]["id"]
    res = client.get(f"/api/reward-proposals/{ann_id}", headers=admin_headers)
    assert res.status_code == 200
    body = res.json()
    assert body["band"] | {"id": 0} == {"id": 0, "minScore": 3.0, "maxScore": 4.5, "raisePct": 4.0, "bonusPct": 2.5}
    assert (body["adjusted"], body["reason"], body["decidedBy"], body["adjustedBy"]) == (False, None, None, None)


def test_adjust_approve_reverse_and_reject(client, db, world, admin_headers, admin_user):
    team = finalize(client, db, world, admin_headers)
    ann_id = by_name(proposals(client, admin_headers, team))["Ann Report"]["id"]
    url = f"/api/reward-proposals/{ann_id}"
    me = {"id": admin_user.id, "name": "Ada Admin"}

    # RWD-8 and RW6: adjust with a reason. The band's values stay visible.
    res = client.patch(url, headers=admin_headers, json={"raisePct": 5, "reason": "Retention."})
    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["raisePct"], body["bonusPct"], body["adjusted"], body["reason"]) == (5.0, 2.5, True, "Retention.")
    assert body["band"]["raisePct"] == 4.0 and body["adjustedBy"] == me

    # RWD-9 and RW7.
    body = client.post(f"{url}/approve", headers=admin_headers).json()
    assert (body["status"], body["decidedBy"]) == ("approved", me)
    assert body["decidedAt"].endswith("Z")
    for res in (
        client.post(f"{url}/approve", headers=admin_headers),
        client.post(f"{url}/reject", headers=admin_headers),
        client.patch(url, headers=admin_headers, json={"bonusPct": 1, "reason": "Too late."}),
    ):
        assert res.status_code == 409
        assert error_code(res) == rewards.PROPOSAL_NOT_PROPOSED

    # RWD-11 and RW8: a reason is needed to reverse.
    assert client.post(f"{url}/reverse", headers=admin_headers, json={}).status_code == 400
    body = client.post(f"{url}/reverse", headers=admin_headers, json={"reason": "Budget review."}).json()
    assert (body["status"], body["decidedBy"], body["decidedAt"], body["reason"]) == (
        "proposed",
        None,
        None,
        "Budget review.",
    )
    res = client.post(f"{url}/reverse", headers=admin_headers, json={"reason": "Again."})
    assert res.status_code == 409
    assert error_code(res) == rewards.PROPOSAL_NOT_DECIDED

    # RWD-10: rejecting needs no reason.
    assert client.post(f"{url}/reject", headers=admin_headers).json()["status"] == "rejected"


@pytest.mark.parametrize(
    "body",
    [
        {"raisePct": 5},
        {"raisePct": 5, "reason": "  "},
        {"reason": "Nothing to change."},
        {"raisePct": None, "reason": "Null."},
        {"raisePct": -1, "reason": "Negative."},
        {"raisePct": 5, "reason": "Extra.", "status": "approved"},
    ],
)
def test_invalid_proposal_adjustments(client, db, world, admin_headers, body):
    team = finalize(client, db, world, admin_headers)
    ann_id = by_name(proposals(client, admin_headers, team))["Ann Report"]["id"]
    res = client.patch(f"/api/reward-proposals/{ann_id}", headers=admin_headers, json=body)
    assert res.status_code == 400
    assert error_code(res) == "VALIDATION_ERROR"


def test_list_filters(client, db, world, admin_headers):
    team = finalize(client, db, world, admin_headers)
    ids = {name: item["id"] for name, item in by_name(proposals(client, admin_headers, team)).items()}
    client.post(f"/api/reward-proposals/{ids['Max Manager']}/approve", headers=admin_headers)
    assert list(by_name(proposals(client, admin_headers, team, "?status=approved"))) == ["Max Manager"]
    assert list(by_name(proposals(client, admin_headers, team, "?status=proposed"))) == ["Ann Report", "Pia Peer"]
    dept = f"?departmentId={world.department.id}&pageSize=1&page=3"
    assert list(by_name(proposals(client, admin_headers, team, dept))) == ["Pia Peer"]
    assert proposals(client, admin_headers, team, "?departmentId=999999")["total"] == 0


def test_unknown_proposal(client, admin_headers):
    for res in (
        client.get("/api/reward-proposals/999999", headers=admin_headers),
        client.post("/api/reward-proposals/999999/approve", headers=admin_headers),
    ):
        assert res.status_code == 404
        assert error_code(res) == rewards.PROPOSAL_NOT_FOUND


@pytest.mark.parametrize("role", [Role.employee, Role.manager, Role.super_admin])
def test_only_admins_manage_rewards(client, db, world, admin_headers, role):
    team = finalize(client, db, world, admin_headers)
    headers = world.headers(world.user("Someone Else", role))
    assert client.get(bands_url(team.cycle), headers=headers).status_code == 403
    assert client.get(f"/api/cycles/{team.cycle.id}/reward-proposals", headers=headers).status_code == 403
    assert client.post("/api/reward-proposals/1/approve", headers=headers).status_code == 403


def test_an_employee_sees_only_an_approved_reward(client, db, world, admin_headers):
    # RWD-12.
    team = finalize(client, db, world, admin_headers)
    ids = {name: item["id"] for name, item in by_name(proposals(client, admin_headers, team)).items()}
    ann, max_ = team.reports[0], team.manager
    url = f"/api/users/me/results/{team.cycle.id}"
    assert client.get(url, headers=world.headers(ann)).json()["reward"] is None

    client.post(f"/api/reward-proposals/{ids['Ann Report']}/approve", headers=admin_headers)
    client.post(f"/api/reward-proposals/{ids['Max Manager']}/reject", headers=admin_headers)
    assert client.get(url, headers=world.headers(ann)).json()["reward"] == {"raisePct": 4.0, "bonusPct": 2.5}
    assert client.get(url, headers=world.headers(max_)).json()["reward"] is None
    listed = client.get("/api/users/me/results", headers=world.headers(ann)).json()["items"]
    assert listed[0]["reward"] == {"raisePct": 4.0, "bonusPct": 2.5}


def test_an_admin_cannot_change_or_decide_their_own_proposal(client, db, world, admin_headers):
    # V4: an admin cannot adjust, approve, reject or reverse their own proposal. Another admin must.
    team = finalize(client, db, world, admin_headers)
    ann = team.reports[0]
    ann.role = Role.admin
    db.commit()
    own = world.headers(ann)
    url = f"/api/reward-proposals/{by_name(proposals(client, admin_headers, team))['Ann Report']['id']}"

    for res in (
        client.patch(url, headers=own, json={"raisePct": 9, "reason": "Mine."}),
        client.post(url + "/approve", headers=own),
        client.post(url + "/reject", headers=own),
    ):
        assert res.status_code == 403
        assert error_code(res) == rewards.OWN_PROPOSAL
    body = client.get(url, headers=admin_headers).json()
    assert (body["status"], body["raisePct"], body["adjusted"]) == ("proposed", 4.0, False)

    assert client.post(url + "/approve", headers=admin_headers).status_code == 200
    res = client.post(url + "/reverse", headers=own, json={"reason": "Mine."})
    assert res.status_code == 403
    assert error_code(res) == rewards.OWN_PROPOSAL
    assert client.get(url, headers=admin_headers).json()["status"] == "approved"

    # Ann can still read her own proposal like any admin, and decide the others'.
    assert client.get(url, headers=own).status_code == 200
    max_id = by_name(proposals(client, own, team))["Max Manager"]["id"]
    assert client.post(f"/api/reward-proposals/{max_id}/approve", headers=own).status_code == 200
