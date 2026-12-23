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


def band(min_score, max_score, manager: tuple[int, int], employee: tuple[int, int]) -> dict:
    """A band body: the (raise, bonus) for managers and for everyone else, in shekels."""
    return {
        "minScore": min_score,
        "maxScore": max_score,
        "managerRaiseAmount": manager[0],
        "managerBonusAmount": manager[1],
        "employeeRaiseAmount": employee[0],
        "employeeBonusAmount": employee[1],
    }


STANDARD = [
    band(1, 3, (300, 1500), (200, 1000)),
    band(3, 4.5, (600, 5000), (400, 3500)),
    band(4.5, 5, (1000, 10000), (700, 7000)),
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
        "managerRaiseAmount": 600,
        "managerBonusAmount": 5000,
        "employeeRaiseAmount": 400,
        "employeeBonusAmount": 3500,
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
        {**STANDARD[0], "employeeRaiseAmount": -1},
        {**STANDARD[0], "managerRaiseAmount": 3_001},
        {**STANDARD[0], "employeeBonusAmount": 20_001},
        {**STANDARD[0], "managerRaiseAmount": 2.5},
        {**STANDARD[0], "managerBonusAmount": "1"},
        {k: v for k, v in STANDARD[0].items() if k != "managerBonusAmount"},
        {**STANDARD[0], "raiseAmount": 100},
        {**STANDARD[0], "label": "Low"},
    ],
)
def test_invalid_bands_are_refused(client, world, admin_headers, body):
    # A raise is at most 3,000 a month and a bonus at most 20,000.
    cycle = world.cycle(CycleStatus.draft)
    res = client.post(bands_url(cycle), headers=admin_headers, json=body)
    assert res.status_code == 400
    assert error_code(res) == "VALIDATION_ERROR"


def test_edit_a_band(client, world, admin_headers):
    cycle = world.cycle(CycleStatus.closed)
    band_id = add_bands(client, admin_headers, cycle, [STANDARD[0]])[0]
    res = client.patch(
        f"/api/reward-bands/{band_id}", headers=admin_headers, json={"maxScore": 5, "managerBonusAmount": 0}
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["maxScore"], body["managerBonusAmount"], body["managerRaiseAmount"]) == (5.0, 0, 300)
    assert (body["employeeRaiseAmount"], body["employeeBonusAmount"]) == (200, 1000)
    assert client.get(bands_url(cycle), headers=admin_headers).json()["problems"] == []


@pytest.mark.parametrize(
    "body",
    [{}, {"employeeRaiseAmount": None}, {"minScore": 1.001}, {"raiseAmount": 100}, {"managerBonusAmount": 25_000}],
)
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
        client.patch(f"/api/reward-bands/{band_id}", headers=admin_headers, json={"managerRaiseAmount": 900}),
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
    copied = db.scalars(select(RewardRule).where(RewardRule.cycle_id == copy.id).order_by(RewardRule.min_score)).all()
    assert [(b.manager_raise_amount, b.employee_bonus_amount) for b in copied] == [
        (300, 1000),
        (600, 3500),
        (1000, 7000),
    ]
    assert [p.code for p in rewards.band_problems(db, world.cycle(CycleStatus.draft))] == [rewards.NO_BANDS]


# --------------------------------------------------------------- proposals


def finalize(client, db, world, admin_headers):
    """The worked example of test_results, with Max adjusted to 4.6, then finalized.

    Ann 4.23 -> 3 to 4.5, employee amounts (400 and 3,500). Max is a manager: 4.6 -> 4.5 to 5, manager
    amounts (1,000 and 10,000). Pia 5.00 -> 4.5 to 5, employee amounts (700 and 7,000).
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
        "finalScore": 4.23,
        "raiseAmount": 400,
        "bonusAmount": 3500,
        "status": "proposed",
    }
    # RW4: the adjusted score chooses the band, and a manager gets the band's manager amounts.
    max_ = items["Max Manager"]
    assert (max_["finalScore"], max_["raiseAmount"], max_["bonusAmount"]) == (4.6, 1000, 10000)
    # 5.00 falls in the top band. Pia is an employee, so she gets less than Max from the same band.
    pia = items["Pia Peer"]
    assert (pia["finalScore"], pia["raiseAmount"], pia["bonusAmount"]) == (5.0, 700, 7000)


def test_the_role_when_proposals_are_made_picks_the_amounts(client, db, world, admin_headers):
    # Ann becomes a manager before finalizing, so she gets the manager amounts of her band.
    team = reviewed_team(world)
    team.reports[0].role = Role.manager
    db.commit()
    world.calculate(team.cycle)
    add_bands(client, admin_headers, team.cycle)
    cycle = db.get(Cycle, team.cycle.id, populate_existing=True)
    cycle.status = CycleStatus.finalized
    rewards.create_proposals(db, cycle)
    db.commit()
    ann = by_name(proposals(client, admin_headers, team))["Ann Report"]
    assert (ann["raiseAmount"], ann["bonusAmount"]) == (600, 5000)
    detail = client.get(f"/api/reward-proposals/{ann['id']}", headers=admin_headers).json()
    assert (detail["band"]["raiseAmount"], detail["band"]["bonusAmount"], detail["adjusted"]) == (600, 5000, False)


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
    assert body["band"] | {"id": 0} == {
        "id": 0,
        "minScore": 3.0,
        "maxScore": 4.5,
        "raiseAmount": 400,
        "bonusAmount": 3500,
    }
    assert (body["adjusted"], body["reason"], body["decidedBy"], body["adjustedBy"]) == (False, None, None, None)


def test_adjust_approve_reverse_and_reject(client, db, world, admin_headers, admin_user):
    team = finalize(client, db, world, admin_headers)
    ann_id = by_name(proposals(client, admin_headers, team))["Ann Report"]["id"]
    url = f"/api/reward-proposals/{ann_id}"
    me = {"id": admin_user.id, "name": "Ada Admin"}

    # RWD-8 and RW6: adjust with a reason. The band's values stay visible.
    res = client.patch(url, headers=admin_headers, json={"raiseAmount": 500, "reason": "Retention."})
    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["raiseAmount"], body["bonusAmount"], body["adjusted"], body["reason"]) == (
        500,
        3500,
        True,
        "Retention.",
    )
    assert body["band"]["raiseAmount"] == 400 and body["adjustedBy"] == me

    # RWD-9 and RW7.
    body = client.post(f"{url}/approve", headers=admin_headers).json()
    assert (body["status"], body["decidedBy"]) == ("approved", me)
    assert body["decidedAt"].endswith("Z")
    for res in (
        client.post(f"{url}/approve", headers=admin_headers),
        client.post(f"{url}/reject", headers=admin_headers),
        client.patch(url, headers=admin_headers, json={"bonusAmount": 100, "reason": "Too late."}),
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
        {"raiseAmount": 500},
        {"raiseAmount": 500, "reason": "  "},
        {"reason": "Nothing to change."},
        {"raiseAmount": None, "reason": "Null."},
        {"raiseAmount": -1, "reason": "Negative."},
        {"raiseAmount": 2.5, "reason": "Decimals."},
        {"raiseAmount": 3_001, "reason": "Too much."},
        {"bonusAmount": 20_001, "reason": "Too much."},
        {"raiseAmount": 500, "reason": "Extra.", "status": "approved"},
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
    assert client.get(url, headers=world.headers(ann)).json()["reward"] == {"raiseAmount": 400, "bonusAmount": 3500}
    assert client.get(url, headers=world.headers(max_)).json()["reward"] is None
    listed = client.get("/api/users/me/results", headers=world.headers(ann)).json()["items"]
    assert listed[0]["reward"] == {"raiseAmount": 400, "bonusAmount": 3500}


def test_an_admin_cannot_change_or_decide_their_own_proposal(client, db, world, admin_headers):
    # V4: an admin cannot adjust, approve, reject or reverse their own proposal. Another admin must.
    team = finalize(client, db, world, admin_headers)
    ann = team.reports[0]
    ann.role = Role.admin
    db.commit()
    own = world.headers(ann)
    url = f"/api/reward-proposals/{by_name(proposals(client, admin_headers, team))['Ann Report']['id']}"

    for res in (
        client.patch(url, headers=own, json={"raiseAmount": 900, "reason": "Mine."}),
        client.post(url + "/approve", headers=own),
        client.post(url + "/reject", headers=own),
    ):
        assert res.status_code == 403
        assert error_code(res) == rewards.OWN_PROPOSAL
    body = client.get(url, headers=admin_headers).json()
    assert (body["status"], body["raiseAmount"], body["adjusted"]) == ("proposed", 400, False)

    assert client.post(url + "/approve", headers=admin_headers).status_code == 200
    res = client.post(url + "/reverse", headers=own, json={"reason": "Mine."})
    assert res.status_code == 403
    assert error_code(res) == rewards.OWN_PROPOSAL
    assert client.get(url, headers=admin_headers).json()["status"] == "approved"

    # Ann can still read her own proposal like any admin, and decide the others'.
    assert client.get(url, headers=own).status_code == 200
    max_id = by_name(proposals(client, own, team))["Max Manager"]["id"]
    assert client.post(f"/api/reward-proposals/{max_id}/approve", headers=own).status_code == 200


@pytest.mark.parametrize(
    ("sort", "names"),
    [
        ("sortBy=name", ["Ann Report", "Max Manager", "Pia Peer"]),
        ("sortBy=name&sortDir=desc", ["Pia Peer", "Max Manager", "Ann Report"]),
        ("sortBy=score", ["Ann Report", "Max Manager", "Pia Peer"]),
        ("sortBy=score&sortDir=desc", ["Pia Peer", "Max Manager", "Ann Report"]),
        ("sortBy=raise", ["Ann Report", "Pia Peer", "Max Manager"]),
        ("sortBy=raise&sortDir=desc", ["Max Manager", "Pia Peer", "Ann Report"]),
        ("sortBy=bonus&sortDir=desc", ["Max Manager", "Pia Peer", "Ann Report"]),
        # By the status's name: approved, proposed, rejected.
        ("sortBy=status", ["Max Manager", "Ann Report", "Pia Peer"]),
        ("sortBy=status&sortDir=desc", ["Pia Peer", "Ann Report", "Max Manager"]),
        ("sortBy=score&sortDir=desc&pageSize=1&page=2", ["Max Manager"]),
        ("sortBy=department&status=proposed", ["Ann Report"]),
    ],
)
def test_list_sorting(client, db, world, admin_headers, sort, names):
    # Ann 4.23 (400 and 3,500), Max 4.6 (1,000 and 10,000), Pia 5.00 (700 and 7,000). See finalize().
    team = finalize(client, db, world, admin_headers)
    ids = {name: item["id"] for name, item in by_name(proposals(client, admin_headers, team)).items()}
    client.post(f"/api/reward-proposals/{ids['Max Manager']}/approve", headers=admin_headers)
    client.post(f"/api/reward-proposals/{ids['Pia Peer']}/reject", headers=admin_headers)

    assert list(by_name(proposals(client, admin_headers, team, "?" + sort))) == names


def test_unknown_proposal_sorting_is_refused(client, db, world, admin_headers):
    team = finalize(client, db, world, admin_headers)

    res = client.get(f"/api/cycles/{team.cycle.id}/reward-proposals?sortBy=salary", headers=admin_headers)

    assert res.status_code == 400
    assert error_code(res) == "VALIDATION_ERROR"
