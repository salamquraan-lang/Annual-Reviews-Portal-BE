"""Who takes part in a cycle: tenure (P16), skipping (P17, P18), adding later (P20, P21) and PART-6."""

from dataclasses import dataclass
from datetime import date, timedelta

import pytest
from sqlalchemy import select, update

from app.models import (
    Assignment,
    AssignmentStatus,
    AuditLog,
    Cycle,
    CycleParticipant,
    CycleStatus,
    Department,
    ReviewType,
    User,
)
from app.services.snapshot import eligible_from, hire_cutoff, is_eligible
from tests.conftest import bearer, error_code

BASE = "/api/cycles"
START = date(2026, 1, 1)


# ------------------------------------------------------------------ the rule itself


class TestTenure:
    @pytest.mark.parametrize(
        ("hired", "expected"),
        [
            (date(2025, 1, 15), date(2025, 7, 15)),
            (date(2025, 12, 31), date(2026, 6, 30)),
            (date(2025, 1, 31), date(2025, 7, 31)),
            (date(2025, 8, 31), date(2026, 2, 28)),
            (date(2027, 8, 31), date(2028, 2, 29)),
        ],
    )
    def test_six_calendar_months_after_the_hire_date(self, hired, expected):
        assert eligible_from(hired) == expected

    @pytest.mark.parametrize(
        ("hired", "eligible"),
        [
            (None, True),
            (date(2025, 6, 30), True),
            (date(2025, 7, 1), True),
            (date(2025, 7, 2), False),
            (date(2025, 8, 31), False),
            (date(2026, 1, 1), False),
        ],
    )
    def test_a_cycle_starting_on_1_january_2026(self, hired, eligible):
        assert is_eligible(hired, START) is eligible

    def test_the_cutoff_date_agrees_with_the_exact_rule_for_every_day(self):
        # The database compares a hire date with one cutoff date. This is the same rule as
        # "eligible_from(hire) <= start", checked for every start day of 2026 and 2027.
        hires = [date(2024, 12, 1) + timedelta(days=i) for i in range(0, 900)]
        for offset in range(0, 730):
            start = date(2026, 1, 1) + timedelta(days=offset)
            cutoff = hire_cutoff(start)
            for hired in hires:
                assert (hired <= cutoff) == (eligible_from(hired) <= start), (hired, start)


# --------------------------------------------------------------------------- the people


@dataclass
class Org:
    cycle: Cycle
    department: Department
    ceo: User
    mona: User
    eli: User
    zoe: User


@pytest.fixture
def headers(admin):
    return bearer(admin)


@pytest.fixture
def org(db, make_user, make_department, make_cycle, give_templates, admin) -> Org:
    """A draft cycle with its templates, and this company, all in one department.

    The admin is not a participant in any test below, because they have no manager.
    Cleo has no manager and manages Mona. Mona manages Eli and Zoe.
    """
    staff = make_department("Staff")
    db.query(User).filter(User.id == admin.id).update({"department_id": staff.id})
    db.commit()
    ceo = make_user(name="Cleo Ceo", email="cleo@example.test", department_id=staff.id)
    mona = make_user(name="Mona Manager", email="mona@example.test", department_id=staff.id, manager_id=ceo.id)
    eli = make_user(name="Eli Employee", email="eli@example.test", department_id=staff.id, manager_id=mona.id)
    zoe = make_user(name="Zoe Zed", email="zoe@example.test", department_id=staff.id, manager_id=mona.id)
    cycle = make_cycle()
    give_templates(cycle)
    return Org(cycle, staff, ceo, mona, eli, zoe)


def open_it(client, headers, cycle):
    res = client.post(f"{BASE}/{cycle.id}/open", headers=headers)
    assert res.status_code == 200, res.text
    return res


def members(db, cycle) -> set[int]:
    return set(db.scalars(select(CycleParticipant.user_id).where(CycleParticipant.cycle_id == cycle.id)))


def reviews(db, cycle) -> set[tuple[int, int, ReviewType]]:
    db.expire_all()
    rows = db.execute(
        select(Assignment.reviewer_id, Assignment.reviewee_id, Assignment.review_type).where(
            Assignment.cycle_id == cycle.id
        )
    ).all()
    return {(row.reviewer_id, row.reviewee_id, row.review_type) for row in rows}


def change(db, user, **values):
    db.execute(update(User).where(User.id == user.id).values(**values))
    db.commit()


# ------------------------------------------------------------------------ opening


class TestOpening:
    def test_the_top_of_the_company_is_skipped_and_their_report_has_the_self_review_only(
        self, client, db, headers, org
    ):
        open_it(client, headers, org.cycle)

        assert org.ceo.id not in members(db, org.cycle)
        assert org.mona.id in members(db, org.cycle)
        assert not {r for r in reviews(db, org.cycle) if org.ceo.id in r[:2]}
        assert (org.mona.id, org.mona.id, ReviewType.self_) in reviews(db, org.cycle)

    def test_people_with_a_manager_in_the_cycle_get_manager_and_upward_reviews(
        self, client, db, headers, org
    ):
        open_it(client, headers, org.cycle)

        assert reviews(db, org.cycle) == {
            (org.mona.id, org.mona.id, ReviewType.self_),
            (org.eli.id, org.eli.id, ReviewType.self_),
            (org.zoe.id, org.zoe.id, ReviewType.self_),
            (org.mona.id, org.eli.id, ReviewType.manager),
            (org.eli.id, org.mona.id, ReviewType.upward),
            (org.mona.id, org.zoe.id, ReviewType.manager),
            (org.zoe.id, org.mona.id, ReviewType.upward),
        }

    @pytest.mark.parametrize(
        ("hired", "joins"),
        [
            (None, True),
            (date(2025, 7, 1), True),
            (date(2025, 7, 2), False),
            (date(2025, 8, 31), False),
        ],
    )
    def test_the_hire_date_decides_by_the_start_date_of_the_cycle(
        self, client, db, headers, org, hired, joins
    ):
        change(db, org.eli, hire_date=hired)

        open_it(client, headers, org.cycle)

        assert (org.eli.id in members(db, org.cycle)) is joins

    def test_the_start_date_of_the_cycle_is_the_reference_not_today(
        self, client, db, headers, org
    ):
        change(db, org.eli, hire_date=date(2025, 12, 1))
        db.execute(update(Cycle).where(Cycle.id == org.cycle.id).values(start_date=date(2026, 6, 1), end_date=date(2026, 12, 31)))
        db.commit()

        open_it(client, headers, org.cycle)

        assert org.eli.id in members(db, org.cycle)

    def test_a_person_who_is_too_new_has_no_reviews_at_all(self, client, db, headers, org):
        change(db, org.eli, hire_date=date(2025, 12, 1))

        open_it(client, headers, org.cycle)

        assert not {r for r in reviews(db, org.cycle) if org.eli.id in r[:2]}

    def test_a_manager_who_is_too_new_leaves_their_reports_with_the_self_review_only(
        self, client, db, headers, org
    ):
        change(db, org.mona, hire_date=date(2025, 12, 1))

        open_it(client, headers, org.cycle)

        assert members(db, org.cycle) == {org.eli.id, org.zoe.id}
        assert reviews(db, org.cycle) == {
            (org.eli.id, org.eli.id, ReviewType.self_),
            (org.zoe.id, org.zoe.id, ReviewType.self_),
        }

    def test_a_person_without_a_department_is_left_out_and_the_cycle_opens(
        self, client, db, headers, org
    ):
        change(db, org.eli, department_id=None)

        open_it(client, headers, org.cycle)

        assert org.eli.id not in members(db, org.cycle)
        assert org.zoe.id in members(db, org.cycle)

    def test_a_person_whose_manager_is_not_active_is_left_out(self, client, db, headers, org):
        change(db, org.mona, is_active=False)

        open_it(client, headers, org.cycle)

        assert members(db, org.cycle) == set()

    def test_the_count_of_skipped_people_is_in_the_audit_row(self, client, db, headers, org):
        change(db, org.eli, hire_date=date(2025, 12, 1))

        open_it(client, headers, org.cycle)

        row = db.scalars(select(AuditLog).where(AuditLog.table_name == "cycles", AuditLog.action == "open")).one()
        # The admin, Cleo and Eli. Mona and Zoe are in.
        assert row.new_values["participantCount"] == 2
        assert row.new_values["skippedCount"] == 3


class TestReadinessCounts:
    def test_too_new_people_are_counted_and_not_listed(self, client, db, headers, org, admin):
        change(db, org.eli, hire_date=date(2025, 12, 1))

        body = client.get(f"{BASE}/{org.cycle.id}/readiness", headers=headers).json()

        assert body["ready"] is True
        assert body["tooNewCount"] == 1
        assert body["skippedCount"] == 3
        assert {w["userId"] for w in body["warnings"]} == {admin.id, org.ceo.id}
        assert all(w["code"] != "USER_TOO_NEW" for w in body["warnings"])

    def test_a_person_with_two_reasons_is_named_once(self, client, db, headers, org):
        change(db, org.eli, department_id=None, manager_id=None)

        body = client.get(f"{BASE}/{org.cycle.id}/readiness", headers=headers).json()

        assert [(w["code"], w["userId"]) for w in body["warnings"] if w["userId"] == org.eli.id] == [
            ("USER_WITHOUT_DEPARTMENT", org.eli.id)
        ]


# ------------------------------------------------------------------- adding a person


@pytest.fixture
def opened(client, headers, org) -> Org:
    open_it(client, headers, org.cycle)
    return org


def add(client, headers, org, user):
    return client.post(f"{BASE}/{org.cycle.id}/participants", json={"userId": user.id}, headers=headers)


class TestAddPerson:
    def test_a_person_who_was_skipped_is_added_after_the_data_is_fixed(
        self, client, db, headers, make_user, org
    ):
        newcomer = make_user(name="Nia New", email="nia@example.test", manager_id=org.mona.id)
        open_it(client, headers, org.cycle)
        assert newcomer.id not in members(db, org.cycle)
        change(db, newcomer, department_id=org.department.id)

        res = add(client, headers, org, newcomer)

        assert res.status_code == 201
        assert {r for r in reviews(db, org.cycle) if newcomer.id in r[:2]} == {
            (newcomer.id, newcomer.id, ReviewType.self_),
            (org.mona.id, newcomer.id, ReviewType.manager),
            (newcomer.id, org.mona.id, ReviewType.upward),
        }
        row = db.scalars(
            select(AuditLog).where(AuditLog.table_name == "cycle_participants", AuditLog.action == "add")
        ).one()
        assert row.new_values == {
            "departmentId": org.department.id,
            "managerId": org.mona.id,
            "assignmentCount": 3,
        }

    def test_a_person_whose_manager_is_not_in_the_cycle_gets_the_self_review_only(
        self, client, db, headers, make_user, org
    ):
        change(db, org.mona, hire_date=date(2025, 12, 1))
        open_it(client, headers, org.cycle)
        newcomer = make_user(name="Nia New", email="nia@example.test", department_id=org.department.id, manager_id=org.mona.id)

        res = add(client, headers, org, newcomer)

        assert res.status_code == 201
        assert {r for r in reviews(db, org.cycle) if newcomer.id in r[:2]} == {
            (newcomer.id, newcomer.id, ReviewType.self_)
        }

    def test_adding_a_manager_creates_the_reviews_of_their_reports_in_the_same_step(
        self, client, db, headers, org
    ):
        change(db, org.mona, department_id=None)
        open_it(client, headers, org.cycle)
        assert reviews(db, org.cycle) == {
            (org.eli.id, org.eli.id, ReviewType.self_),
            (org.zoe.id, org.zoe.id, ReviewType.self_),
        }
        change(db, org.mona, department_id=org.department.id)

        res = add(client, headers, org, org.mona)

        assert res.status_code == 201
        assert reviews(db, org.cycle) == {
            (org.eli.id, org.eli.id, ReviewType.self_),
            (org.zoe.id, org.zoe.id, ReviewType.self_),
            (org.mona.id, org.mona.id, ReviewType.self_),
            (org.mona.id, org.eli.id, ReviewType.manager),
            (org.eli.id, org.mona.id, ReviewType.upward),
            (org.mona.id, org.zoe.id, ReviewType.manager),
            (org.zoe.id, org.mona.id, ReviewType.upward),
        }
        row = db.scalars(
            select(AuditLog).where(AuditLog.table_name == "cycle_participants", AuditLog.action == "add")
        ).one()
        assert row.new_values["assignmentCount"] == 5

    def test_the_reviews_a_report_already_had_are_not_touched(self, client, db, headers, org):
        change(db, org.mona, department_id=None)
        open_it(client, headers, org.cycle)
        db.execute(
            update(Assignment)
            .where(Assignment.reviewer_id == org.eli.id, Assignment.reviewee_id == org.eli.id)
            .values(status=AssignmentStatus.draft)
        )
        db.commit()
        change(db, org.mona, department_id=org.department.id)

        add(client, headers, org, org.mona)

        status = db.scalar(
            select(Assignment.status).where(
                Assignment.reviewer_id == org.eli.id, Assignment.reviewee_id == org.eli.id
            )
        )
        assert status == AssignmentStatus.draft

    @pytest.mark.parametrize(
        ("values", "code"),
        [
            ({"department_id": None}, "USER_WITHOUT_DEPARTMENT"),
            ({"manager_id": None}, "USER_WITHOUT_MANAGER"),
            ({"hire_date": date(2025, 12, 31)}, "USER_TOO_NEW"),
        ],
    )
    def test_a_person_who_does_not_qualify_is_refused_with_the_reason(
        self, client, db, headers, make_user, org, values, code
    ):
        open_it(client, headers, org.cycle)
        newcomer = make_user(
            name="Nia New", email="nia@example.test", department_id=org.department.id, manager_id=org.mona.id
        )
        change(db, newcomer, **values)

        res = add(client, headers, org, newcomer)

        assert res.status_code == 409
        assert error_code(res) == code
        assert newcomer.id not in members(db, org.cycle)

    def test_the_too_new_message_says_when_they_could_have_joined(self, client, db, headers, make_user, org):
        open_it(client, headers, org.cycle)
        newcomer = make_user(
            name="Nia New", email="nia@example.test", department_id=org.department.id,
            manager_id=org.mona.id, hire_date=date(2025, 12, 31),
        )

        message = add(client, headers, org, newcomer).json()["error"]["message"]

        assert "2026-06-30" in message

    def test_a_manager_who_is_not_active_refuses_the_person(self, client, db, headers, make_user, org):
        open_it(client, headers, org.cycle)
        newcomer = make_user(
            name="Nia New", email="nia@example.test", department_id=org.department.id, manager_id=org.mona.id
        )
        change(db, org.mona, is_active=False)

        res = add(client, headers, org, newcomer)

        assert error_code(res) == "MANAGER_NOT_ACTIVE"

    def test_a_person_who_is_already_in_the_cycle_is_refused(self, client, headers, opened):
        assert error_code(add(client, headers, opened, opened.eli)) == "ALREADY_PARTICIPANT"

    def test_an_inactive_person_is_refused(self, client, db, headers, make_user, org):
        newcomer = make_user(name="Nia New", email="nia@example.test", is_active=False)
        open_it(client, headers, org.cycle)

        assert error_code(add(client, headers, org, newcomer)) == "USER_NOT_ACTIVE"

    def test_a_cycle_that_is_not_open_refuses(self, client, headers, org):
        res = add(client, headers, org, org.eli)

        assert res.status_code == 409
        assert error_code(res) == "CYCLE_NOT_OPEN"


# ------------------------------------------------------------------ the list, PART-6


def not_in_cycle(client, headers, org, **params):
    return client.get(f"{BASE}/{org.cycle.id}/participants/not-in-cycle", params=params, headers=headers)


class TestNotInCycle:
    def test_is_empty_while_the_cycle_is_a_draft(self, client, headers, org):
        body = not_in_cycle(client, headers, org).json()

        assert body["items"] == []
        assert body["total"] == 0

    def test_names_each_person_with_one_reason(self, client, db, headers, make_user, org):
        change(db, org.eli, hire_date=date(2025, 12, 31))
        change(db, org.zoe, department_id=None)
        open_it(client, headers, org.cycle)

        items = not_in_cycle(client, headers, org).json()["items"]

        reasons = {item["user"]["name"]: item["reason"] for item in items}
        assert reasons == {
            "Ada Admin": "USER_WITHOUT_MANAGER",
            "Cleo Ceo": "USER_WITHOUT_MANAGER",
            "Eli Employee": "USER_TOO_NEW",
            "Zoe Zed": "USER_WITHOUT_DEPARTMENT",
        }
        eli = next(item for item in items if item["user"]["name"] == "Eli Employee")
        assert eli["eligibleFrom"] == "2026-06-30"
        assert eli["manager"] == {"id": org.mona.id, "name": "Mona Manager", "isActive": True}
        zoe = next(item for item in items if item["user"]["name"] == "Zoe Zed")
        assert zoe["department"] is None
        assert zoe["eligibleFrom"] is None

    def test_people_in_the_cycle_and_inactive_people_are_not_listed(self, client, db, headers, make_user, org):
        make_user(name="Gone Gary", email="gone@example.test", is_active=False)
        open_it(client, headers, org.cycle)

        names = {item["user"]["name"] for item in not_in_cycle(client, headers, org).json()["items"]}

        assert names == {"Ada Admin", "Cleo Ceo"}

    def test_a_person_whose_data_was_fixed_is_ready_to_add_and_comes_first(
        self, client, db, headers, make_user, org
    ):
        newcomer = make_user(name="Zed Late", email="late@example.test", manager_id=org.mona.id)
        open_it(client, headers, org.cycle)
        change(db, newcomer, department_id=org.department.id)

        items = not_in_cycle(client, headers, org).json()["items"]

        assert items[0]["user"]["name"] == "Zed Late"
        assert items[0]["reason"] is None

    def test_filters_by_reason_and_ready_to_add(self, client, db, headers, make_user, org):
        newcomer = make_user(name="Zed Late", email="late@example.test", manager_id=org.mona.id)
        open_it(client, headers, org.cycle)
        change(db, newcomer, department_id=org.department.id)

        ready = not_in_cycle(client, headers, org, reason="READY_TO_ADD").json()
        no_manager = not_in_cycle(client, headers, org, reason="USER_WITHOUT_MANAGER").json()

        assert [i["user"]["name"] for i in ready["items"]] == ["Zed Late"]
        assert {i["user"]["name"] for i in no_manager["items"]} == {"Ada Admin", "Cleo Ceo"}

    def test_searches_by_name_and_pages(self, client, db, headers, make_user, org):
        for number in range(5):
            make_user(name=f"Pat {number}", email=f"pat{number}@example.test")
        open_it(client, headers, org.cycle)

        found = not_in_cycle(client, headers, org, search="pat").json()
        page = not_in_cycle(client, headers, org, search="pat", page=2, pageSize=2).json()

        assert found["total"] == 5
        assert [i["user"]["name"] for i in page["items"]] == ["Pat 2", "Pat 3"]
        assert page["page"] == 2
        assert page["pageSize"] == 2

    def test_a_bad_reason_is_refused(self, client, headers, org):
        res = not_in_cycle(client, headers, org, reason="BANANA")

        assert res.status_code == 400

    def test_only_an_admin_may_read_it(self, client, headers, org):
        res = client.get(f"{BASE}/{org.cycle.id}/participants/not-in-cycle", headers=bearer(org.eli))

        assert res.status_code == 403

    def test_a_person_added_leaves_the_list(self, client, db, headers, make_user, org):
        newcomer = make_user(name="Zed Late", email="late@example.test", manager_id=org.mona.id)
        open_it(client, headers, org.cycle)
        change(db, newcomer, department_id=org.department.id)

        add(client, headers, org, newcomer)

        names = {i["user"]["name"] for i in not_in_cycle(client, headers, org).json()["items"]}
        assert "Zed Late" not in names


# ------------------------------------------------------------------- refresh, P8, P21


class TestRefreshWithAManagerOutsideTheCycle:
    def test_a_new_manager_who_is_not_in_the_cycle_leaves_the_person_with_the_self_review_only(
        self, client, db, headers, opened
    ):
        # Cleo has no manager, so she is not in the cycle. Eli is moved under her.
        change(db, opened.eli, manager_id=opened.ceo.id)

        res = client.post(f"{BASE}/{opened.cycle.id}/participants/{opened.eli.id}/refresh", headers=headers)

        assert res.status_code == 200, res.text
        body = res.json()
        assert body["changes"]["createdAssignmentIds"] == []
        assert len(body["changes"]["removedAssignmentIds"]) == 2
        assert {r for r in reviews(db, opened.cycle) if opened.eli.id in r[:2]} == {
            (opened.eli.id, opened.eli.id, ReviewType.self_)
        }


# ------------------------------------------------------------- the team of a manager who is left out


class TestTeamOfAManagerWhoIsLeftOut:
    def test_the_team_answers_with_no_manager_review(self, client, headers, org):
        open_it(client, headers, org.cycle)

        res = client.get(f"{BASE}/{org.cycle.id}/team", headers=bearer(org.ceo))

        assert res.status_code == 200, res.text
        items = res.json()["items"]
        assert [item["user"]["id"] for item in items] == [org.mona.id]
        assert items[0]["manager"] is None
        assert items[0]["selfStatus"] == "pending"

    def test_one_report_answers_with_no_manager_review(self, client, headers, org):
        open_it(client, headers, org.cycle)

        res = client.get(f"{BASE}/{org.cycle.id}/team/{org.mona.id}", headers=bearer(org.ceo))

        assert res.status_code == 200, res.text
        assert res.json()["manager"] is None

    def test_a_manager_in_the_cycle_still_has_a_review_for_each_report(self, client, headers, org):
        open_it(client, headers, org.cycle)

        res = client.get(f"{BASE}/{org.cycle.id}/team", headers=bearer(org.mona))

        assert res.status_code == 200, res.text
        items = res.json()["items"]
        assert {item["user"]["id"] for item in items} == {org.eli.id, org.zoe.id}
        assert all(item["manager"] is not None for item in items)
