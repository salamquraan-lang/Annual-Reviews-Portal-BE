# ruff: noqa: F811
# The fixtures are imported by name, and each test takes them as arguments.
from datetime import date

import pytest
from sqlalchemy import update

from app.models import (
    AssignmentStatus,
    Cycle,
    CycleStatus,
    CycleType,
    Department,
    ReviewType,
    Role,
    User,
)
from tests.conftest import bearer, error_code
from tests.cycle_world import closed_cycle_with, world  # noqa: F401
from tests.review_helpers import make_review, today  # noqa: F401


def listing(client, user, cycle_id, query=""):
    return client.get(
        f"/api/cycles/{cycle_id}/participants{query}", headers=bearer(user)
    )


def detail(client, user, cycle_id, user_id):
    return client.get(
        f"/api/cycles/{cycle_id}/participants/{user_id}", headers=bearer(user)
    )


def names(response):
    return [item["user"]["name"] for item in response.json()["items"]]


class TestTheList:
    def test_shows_every_participant_with_the_snapshot_values(
        self, client, admin, world
    ):
        res = listing(client, admin, world.cycle.id)

        assert res.status_code == 200
        body = res.json()
        assert body["page"] == 1
        assert body["pageSize"] == 20
        assert body["total"] == 4
        assert names(res) == ["Ann Adams", "Bob Brown", "Cy Clark", "Dee Dunn"]
        ann, bob, cy, dee = body["items"]
        assert ann["user"] == {
            "id": world.ann.id,
            "name": "Ann Adams",
            "isActive": True,
        }
        assert ann["department"] == {"id": world.engineering.id, "name": "Engineering"}
        assert ann["manager"] is None
        assert bob["manager"] == {"id": world.ann.id, "name": "Ann Adams"}
        assert cy["department"]["name"] == "Sales"
        assert dee["department"]["id"] == world.staff.id
        assert ann["createdAt"].endswith("Z")

    def test_the_ids_are_the_snapshot_and_the_names_are_current(
        self, client, db, admin, world
    ):
        # After the cycle opened: Bob moved to Sales and Ann changed her name.
        db.execute(
            update(User)
            .where(User.id == world.bob.id)
            .values(department_id=world.sales.id)
        )
        db.execute(update(User).where(User.id == world.ann.id).values(name="Ann Zed"))
        db.execute(
            update(Department)
            .where(Department.id == world.engineering.id)
            .values(name="Platform")
        )
        db.commit()

        items = {
            item["user"]["id"]: item
            for item in listing(client, admin, world.cycle.id).json()["items"]
        }

        bob = items[world.bob.id]
        assert bob["department"] == {"id": world.engineering.id, "name": "Platform"}
        assert bob["manager"] == {"id": world.ann.id, "name": "Ann Zed"}

    def test_pages(self, client, admin, world):
        second = listing(client, admin, world.cycle.id, "?pageSize=2&page=2")
        beyond = listing(client, admin, world.cycle.id, "?pageSize=2&page=3")

        assert names(second) == ["Cy Clark", "Dee Dunn"]
        assert second.json()["total"] == 4
        assert second.json()["pageSize"] == 2
        assert beyond.json()["items"] == []
        assert beyond.json()["total"] == 4

    def test_filters_by_department(self, client, admin, world):
        res = listing(
            client, admin, world.cycle.id, f"?departmentId={world.engineering.id}"
        )

        assert names(res) == ["Ann Adams", "Bob Brown"]
        assert res.json()["total"] == 2

    def test_filters_by_manager(self, client, admin, world):
        res = listing(client, admin, world.cycle.id, f"?managerId={world.ann.id}")

        assert names(res) == ["Bob Brown", "Cy Clark"]

    def test_filters_combine_with_and(self, client, admin, world):
        query = f"?managerId={world.ann.id}&departmentId={world.sales.id}"

        assert names(listing(client, admin, world.cycle.id, query)) == ["Cy Clark"]

    def test_search_ignores_case_and_matches_a_part_of_the_name(
        self, client, admin, world
    ):
        assert names(listing(client, admin, world.cycle.id, "?search=BRO")) == [
            "Bob Brown"
        ]
        assert names(listing(client, admin, world.cycle.id, "?search=%20a")) == [
            "Ann Adams",
            "Cy Clark",
        ]

    def test_search_takes_a_percent_sign_as_a_plain_character(
        self, client, admin, world
    ):
        res = listing(client, admin, world.cycle.id, "?search=%25")

        assert res.json()["total"] == 0

    def test_a_cycle_without_participants_has_an_empty_list(self, client, db, admin):
        cycle = Cycle(
            name="Annual 2025",
            type=CycleType.annual,
            year=2025,
            start_date=date(2025, 1, 1),
            end_date=date(2025, 12, 31),
            status=CycleStatus.draft,
        )
        db.add(cycle)
        db.commit()

        res = listing(client, admin, cycle.id)

        assert res.status_code == 200
        assert res.json()["items"] == []
        assert res.json()["total"] == 0

    def test_people_of_another_cycle_are_not_listed(
        self, client, db, admin, world, make_user
    ):
        zed = make_user(name="Zed Old", email="zed@example.test")
        older = closed_cycle_with(db, zed, world.staff)

        assert names(listing(client, admin, older.id)) == ["Zed Old"]
        assert "Zed Old" not in names(listing(client, admin, world.cycle.id))
        assert len(names(listing(client, admin, world.cycle.id))) == 4

    @pytest.mark.parametrize("status", [CycleStatus.closed, CycleStatus.finalized])
    def test_still_works_after_the_cycle_closes(self, client, db, admin, world, status):
        db.execute(
            update(Cycle).where(Cycle.id == world.cycle.id).values(status=status)
        )
        db.commit()

        assert listing(client, admin, world.cycle.id).json()["total"] == 4

    def test_an_unknown_cycle_is_404(self, client, admin):
        res = listing(client, admin, 999999)

        assert res.status_code == 404
        assert error_code(res) == "CYCLE_NOT_FOUND"

    @pytest.mark.parametrize(
        "query",
        [
            "?page=0",
            "?pageSize=0",
            "?pageSize=101",
            "?departmentId=0",
            "?departmentId=abc",
            "?managerId=-1",
            "?bogus=1",
            "?search=" + "x" * 101,
        ],
    )
    def test_a_bad_query_is_a_validation_error(self, client, admin, world, query):
        res = listing(client, admin, world.cycle.id, query)

        assert res.status_code == 400
        assert error_code(res) == "VALIDATION_ERROR"

    @pytest.mark.parametrize("raw", ["0", "-1", "abc", "2147483648"])
    def test_a_bad_cycle_id_is_a_validation_error(self, client, admin, raw):
        res = client.get(f"/api/cycles/{raw}/participants", headers=bearer(admin))

        assert res.status_code == 400
        assert error_code(res) == "VALIDATION_ERROR"


class TestWhoMayCall:
    @pytest.mark.parametrize("role", [Role.employee, Role.manager, Role.super_admin])
    def test_only_an_admin_may_list(self, client, make_user, world, role):
        person = make_user(name="Visitor", email="visitor@example.test", role=role)

        res = listing(client, person, world.cycle.id)

        assert res.status_code == 403
        assert error_code(res) == "FORBIDDEN"

    @pytest.mark.parametrize("role", [Role.employee, Role.manager, Role.super_admin])
    def test_only_an_admin_may_read_one_person(self, client, make_user, world, role):
        person = make_user(name="Visitor", email="visitor@example.test", role=role)

        assert detail(client, person, world.cycle.id, world.bob.id).status_code == 403

    def test_no_token_gets_401(self, client, world):
        url = f"/api/cycles/{world.cycle.id}/participants"

        assert client.get(url).status_code == 401
        assert client.get(f"{url}/{world.bob.id}").status_code == 401


class TestOnePerson:
    def test_shows_what_the_person_writes_and_what_is_written_about_them(
        self, client, admin, world
    ):
        res = detail(client, admin, world.cycle.id, world.bob.id)

        assert res.status_code == 200
        body = res.json()
        assert body["user"] == {
            "id": world.bob.id,
            "name": "Bob Brown",
            "isActive": True,
        }
        assert body["department"]["name"] == "Engineering"
        assert body["manager"] == {"id": world.ann.id, "name": "Ann Adams"}
        assert [a["id"] for a in body["assignmentsAsReviewer"]] == [
            world.ids["self_bob"],
            world.ids["upward_bob_ann"],
            world.ids["peer_bob_cy"],
        ]
        assert [a["id"] for a in body["assignmentsAsReviewee"]] == [
            world.ids["self_bob"],
            world.ids["manager_ann_bob"],
            world.ids["peer_cy_bob"],
        ]
        first = body["assignmentsAsReviewer"][1]
        assert first == {
            "id": world.ids["upward_bob_ann"],
            "reviewType": "upward",
            "status": "pending",
            "submittedAt": None,
            "reviewer": {"id": world.bob.id, "name": "Bob Brown"},
            "reviewee": {"id": world.ann.id, "name": "Ann Adams"},
        }

    def test_a_person_without_a_manager_has_a_null_manager(self, client, admin, world):
        body = detail(client, admin, world.cycle.id, world.dee.id).json()

        assert body["manager"] is None
        assert [a["reviewType"] for a in body["assignmentsAsReviewer"]] == ["self"]

    def test_a_submitted_review_shows_its_time(self, client, db, admin, world):
        from app.models import Assignment, utcnow

        db.execute(
            update(Assignment)
            .where(Assignment.id == world.ids["self_dee"])
            .values(status=AssignmentStatus.submitted, submitted_at=utcnow())
        )
        db.commit()

        body = detail(client, admin, world.cycle.id, world.dee.id).json()

        mine = body["assignmentsAsReviewer"][0]
        assert mine["status"] == "submitted"
        assert mine["submittedAt"].endswith("Z")

    def test_the_admin_never_sees_the_peer_and_upward_reviews_about_themself(
        self, client, admin, world, make_review
    ):
        # V4. An admin has the limits of any reviewee on what is written about them.
        mine = make_review(ReviewType.self_, cycle=world.cycle, reviewer=admin)
        make_review(
            ReviewType.peer, cycle=world.cycle, reviewer=world.bob, reviewee=admin
        )
        make_review(
            ReviewType.upward, cycle=world.cycle, reviewer=world.cy, reviewee=admin
        )
        make_review(
            ReviewType.manager, cycle=world.cycle, reviewer=world.ann, reviewee=admin
        )

        about_me = detail(client, admin, world.cycle.id, admin.id).json()
        about_bob = detail(client, admin, world.cycle.id, world.bob.id).json()

        received = {a["reviewType"] for a in about_me["assignmentsAsReviewee"]}
        assert received == {"self", "manager"}
        assert mine.id in [a["id"] for a in about_me["assignmentsAsReviewee"]]
        # What Bob wrote about the admin is hidden from the admin too.
        written = {a["reviewee"]["id"] for a in about_bob["assignmentsAsReviewer"]}
        assert admin.id not in written

    def test_a_person_of_another_cycle_is_404(
        self, client, db, admin, world, make_user
    ):
        zed = make_user(name="Zed Old", email="zed@example.test")
        closed_cycle_with(db, zed, world.staff)

        res = detail(client, admin, world.cycle.id, zed.id)

        assert res.status_code == 404
        assert error_code(res) == "PARTICIPANT_NOT_FOUND"

    def test_an_unknown_person_is_404(self, client, admin, world):
        res = detail(client, admin, world.cycle.id, 999999)

        assert res.status_code == 404
        assert error_code(res) == "PARTICIPANT_NOT_FOUND"

    def test_an_unknown_cycle_is_404(self, client, admin, world):
        res = detail(client, admin, 999999, world.bob.id)

        assert res.status_code == 404
        assert error_code(res) == "CYCLE_NOT_FOUND"
