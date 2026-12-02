# ruff: noqa: F811
# The fixtures are imported by name, and each test takes them as arguments.
import pytest
from sqlalchemy import update

from app.models import (
    Assignment,
    AssignmentStatus,
    Cycle,
    CycleStatus,
    ReviewType,
    Role,
    utcnow,
)
from tests.conftest import bearer, error_code
from tests.cycle_world import closed_cycle_with, set_snapshot, world  # noqa: F401
from tests.review_helpers import make_review, today  # noqa: F401


def listing(client, user, cycle_id, query=""):
    return client.get(
        f"/api/cycles/{cycle_id}/assignments{query}", headers=bearer(user)
    )


def ids(response):
    return [item["id"] for item in response.json()["items"]]


class TestTheList:
    def test_lists_every_assignment_of_the_cycle_in_creation_order(
        self, client, admin, world
    ):
        res = listing(client, admin, world.cycle.id)

        assert res.status_code == 200
        body = res.json()
        assert body["total"] == 8
        assert body["page"] == 1
        assert body["pageSize"] == 20
        assert ids(res) == sorted(world.ids.values())

    def test_one_item_has_both_people_and_the_status(self, client, admin, world):
        res = listing(client, admin, world.cycle.id, "?reviewType=upward")

        assert res.json()["items"] == [
            {
                "id": world.ids["upward_bob_ann"],
                "reviewType": "upward",
                "status": "pending",
                "submittedAt": None,
                "reviewer": {"id": world.bob.id, "name": "Bob Brown"},
                "reviewee": {"id": world.ann.id, "name": "Ann Adams"},
            }
        ]

    def test_names_are_the_current_names(self, client, db, admin, world):
        from app.models import User

        db.execute(update(User).where(User.id == world.bob.id).values(name="Rob Brown"))
        db.commit()

        item = listing(client, admin, world.cycle.id, "?reviewType=upward").json()[
            "items"
        ][0]

        assert item["reviewer"]["name"] == "Rob Brown"

    def test_pages(self, client, admin, world):
        everything = sorted(world.ids.values())

        second = listing(client, admin, world.cycle.id, "?pageSize=3&page=2")
        last = listing(client, admin, world.cycle.id, "?pageSize=3&page=3")
        beyond = listing(client, admin, world.cycle.id, "?pageSize=3&page=4")

        assert ids(second) == everything[3:6]
        assert ids(last) == everything[6:]
        assert second.json()["total"] == 8
        assert beyond.json()["items"] == []

    @pytest.mark.parametrize(
        ("review_type", "expected"),
        [("self", 4), ("manager", 1), ("upward", 1), ("peer", 2)],
    )
    def test_filters_by_type(self, client, admin, world, review_type, expected):
        res = listing(client, admin, world.cycle.id, f"?reviewType={review_type}")

        assert res.json()["total"] == expected
        assert {i["reviewType"] for i in res.json()["items"]} == {review_type}

    def test_filters_by_status(self, client, db, admin, world):
        db.execute(
            update(Assignment)
            .where(Assignment.id.in_([world.ids["self_ann"], world.ids["self_bob"]]))
            .values(status=AssignmentStatus.submitted, submitted_at=utcnow())
        )
        db.execute(
            update(Assignment)
            .where(Assignment.id == world.ids["self_cy"])
            .values(status=AssignmentStatus.draft)
        )
        db.commit()

        submitted = listing(client, admin, world.cycle.id, "?status=submitted")
        draft = listing(client, admin, world.cycle.id, "?status=draft")
        pending = listing(client, admin, world.cycle.id, "?status=pending")

        assert ids(submitted) == [world.ids["self_ann"], world.ids["self_bob"]]
        assert submitted.json()["items"][0]["submittedAt"].endswith("Z")
        assert ids(draft) == [world.ids["self_cy"]]
        assert pending.json()["total"] == 5

    def test_filters_by_reviewer(self, client, admin, world):
        res = listing(client, admin, world.cycle.id, f"?reviewerId={world.bob.id}")

        assert ids(res) == [
            world.ids["self_bob"],
            world.ids["upward_bob_ann"],
            world.ids["peer_bob_cy"],
        ]

    def test_filters_by_reviewee(self, client, admin, world):
        res = listing(client, admin, world.cycle.id, f"?revieweeId={world.bob.id}")

        assert ids(res) == [
            world.ids["self_bob"],
            world.ids["manager_ann_bob"],
            world.ids["peer_cy_bob"],
        ]

    def test_filters_by_a_person_on_either_side(self, client, admin, world):
        res = listing(client, admin, world.cycle.id, f"?userId={world.ann.id}")

        assert ids(res) == [
            world.ids["self_ann"],
            world.ids["manager_ann_bob"],
            world.ids["upward_bob_ann"],
        ]

    def test_filters_by_the_department_of_the_reviewer_in_the_snapshot(
        self, client, db, admin, world
    ):
        # Cy moved to Engineering after the cycle opened. The snapshot still says Sales.
        from app.models import User

        db.execute(
            update(User)
            .where(User.id == world.cy.id)
            .values(department_id=world.engineering.id)
        )
        db.commit()

        sales = listing(
            client, admin, world.cycle.id, f"?departmentId={world.sales.id}"
        )
        engineering = listing(
            client, admin, world.cycle.id, f"?departmentId={world.engineering.id}"
        )

        assert ids(sales) == [world.ids["self_cy"], world.ids["peer_cy_bob"]]
        assert sales.json()["total"] == 2
        assert world.ids["self_cy"] not in ids(engineering)

    def test_the_department_filter_follows_the_snapshot_row(
        self, client, db, admin, world
    ):
        set_snapshot(db, world.cycle, world.dee, department=world.sales)

        res = listing(client, admin, world.cycle.id, f"?departmentId={world.sales.id}")

        assert world.ids["self_dee"] in ids(res)

    def test_filters_combine_with_and(self, client, admin, world):
        query = f"?reviewType=peer&reviewerId={world.bob.id}"

        assert ids(listing(client, admin, world.cycle.id, query)) == [
            world.ids["peer_bob_cy"]
        ]

    def test_a_filter_that_matches_nothing_gives_an_empty_page(
        self, client, admin, world
    ):
        res = listing(
            client,
            admin,
            world.cycle.id,
            f"?reviewType=manager&reviewerId={world.bob.id}",
        )

        assert res.status_code == 200
        assert res.json()["items"] == []
        assert res.json()["total"] == 0

    def test_assignments_of_another_cycle_are_not_listed(
        self, client, db, admin, world, make_user
    ):
        zed = make_user(name="Zed Old", email="zed@example.test")
        older = closed_cycle_with(db, zed, world.staff)

        assert listing(client, admin, older.id).json()["total"] == 0
        assert listing(client, admin, world.cycle.id).json()["total"] == 8

    @pytest.mark.parametrize("status", [CycleStatus.closed, CycleStatus.finalized])
    def test_still_works_after_the_cycle_closes(self, client, db, admin, world, status):
        db.execute(
            update(Cycle).where(Cycle.id == world.cycle.id).values(status=status)
        )
        db.commit()

        assert listing(client, admin, world.cycle.id).json()["total"] == 8

    def test_an_unknown_cycle_is_404(self, client, admin):
        res = listing(client, admin, 999999)

        assert res.status_code == 404
        assert error_code(res) == "CYCLE_NOT_FOUND"

    @pytest.mark.parametrize(
        "query",
        [
            "?page=0",
            "?pageSize=101",
            "?reviewType=bogus",
            "?status=done",
            "?reviewerId=0",
            "?revieweeId=abc",
            "?userId=-1",
            "?departmentId=0",
            "?bogus=1",
        ],
    )
    def test_a_bad_query_is_a_validation_error(self, client, admin, world, query):
        res = listing(client, admin, world.cycle.id, query)

        assert res.status_code == 400
        assert error_code(res) == "VALIDATION_ERROR"


class TestWhatTheAdminDoesNotSee:
    """V4 and P11: nobody sees the peer and upward reviews written about themself."""

    @pytest.fixture
    def about_the_admin(self, admin, world, make_review):
        peer = make_review(
            ReviewType.peer, cycle=world.cycle, reviewer=world.bob, reviewee=admin
        )
        upward = make_review(
            ReviewType.upward, cycle=world.cycle, reviewer=world.cy, reviewee=admin
        )
        manager = make_review(
            ReviewType.manager, cycle=world.cycle, reviewer=world.ann, reviewee=admin
        )
        mine = make_review(ReviewType.self_, cycle=world.cycle, reviewer=admin)
        return {"peer": peer, "upward": upward, "manager": manager, "self": mine}

    def test_the_list_leaves_them_out(self, client, admin, world, about_the_admin):
        res = listing(client, admin, world.cycle.id)

        shown = set(ids(res))
        assert about_the_admin["peer"].id not in shown
        assert about_the_admin["upward"].id not in shown
        # Manager and self reviews about the admin are not hidden.
        assert about_the_admin["manager"].id in shown
        assert about_the_admin["self"].id in shown

    def test_the_count_leaves_them_out(self, client, admin, world, about_the_admin):
        res = listing(client, admin, world.cycle.id)

        # Eight in the world, and two visible ones about the admin.
        assert res.json()["total"] == 10

    @pytest.mark.parametrize("query", ["?reviewType=peer", "?reviewType=upward"])
    def test_a_filter_cannot_bring_them_back(
        self, client, admin, world, about_the_admin, query
    ):
        res = listing(client, admin, world.cycle.id, f"{query}&revieweeId={admin.id}")

        assert res.json()["items"] == []
        assert res.json()["total"] == 0

    def test_filtering_by_the_person_does_not_bring_them_back(
        self, client, admin, world, about_the_admin
    ):
        res = listing(client, admin, world.cycle.id, f"?userId={admin.id}")

        assert sorted(ids(res)) == sorted(
            [about_the_admin["manager"].id, about_the_admin["self"].id]
        )

    def test_another_admin_does_see_them(
        self, client, make_user, world, about_the_admin
    ):
        other = make_user(name="Olga Admin", email="olga@example.test", role=Role.admin)

        shown = set(ids(listing(client, other, world.cycle.id)))

        assert about_the_admin["peer"].id in shown
        assert about_the_admin["upward"].id in shown


class TestWhoMayCall:
    @pytest.mark.parametrize("role", [Role.employee, Role.manager, Role.super_admin])
    def test_only_an_admin_may_list(self, client, make_user, world, role):
        person = make_user(name="Visitor", email="visitor@example.test", role=role)

        res = listing(client, person, world.cycle.id)

        assert res.status_code == 403
        assert error_code(res) == "FORBIDDEN"

    def test_no_token_gets_401(self, client, world):
        assert (
            client.get(f"/api/cycles/{world.cycle.id}/assignments").status_code == 401
        )

    @pytest.mark.parametrize("raw", ["0", "-1", "abc", "2147483648"])
    def test_a_bad_cycle_id_is_a_validation_error(self, client, admin, raw):
        res = client.get(f"/api/cycles/{raw}/assignments", headers=bearer(admin))

        assert res.status_code == 400
        assert error_code(res) == "VALIDATION_ERROR"
