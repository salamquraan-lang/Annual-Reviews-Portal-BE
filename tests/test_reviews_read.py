# ruff: noqa: F811
# The fixtures are imported by name, and each test takes them as arguments.
import pytest
from sqlalchemy import update

from app.models import (
    AssignmentStatus,
    CycleParticipant,
    CycleStatus,
    ReviewType,
    Role,
    User,
)
from tests.conftest import bearer, error_code
from tests.review_helpers import Q, answer_item, make_review, today  # noqa: F401

BASE = "/api/assignments"

PENDING = AssignmentStatus.pending
DRAFT = AssignmentStatus.draft
SUBMITTED = AssignmentStatus.submitted
ALL_TYPES = [
    ReviewType.self_,
    ReviewType.manager,
    ReviewType.peer,
    ReviewType.upward,
]


def read(client, user, assignment_id):
    return client.get(f"{BASE}/{assignment_id}", headers=bearer(user))


def snapshot_manager(db, review, manager, person=None):
    """Make `manager` the manager of `person` (the reviewee by default) in the cycle snapshot."""
    person = person or review.reviewee
    db.execute(
        update(CycleParticipant)
        .where(
            CycleParticipant.cycle_id == review.cycle.id,
            CycleParticipant.user_id == person.id,
        )
        .values(manager_id=manager.id)
    )
    db.commit()


@pytest.fixture
def manager(make_user):
    return make_user(name="Mona Manager", email="mona@example.test", role=Role.manager)


class TestTheAccessMatrix:
    """Who reads what. Every cell of role x review type x status (V9)."""

    @staticmethod
    def allowed(viewer, review_type, status):
        if viewer == "reviewer":
            return True
        submitted = status == SUBMITTED
        if viewer == "manager":
            return submitted and review_type in (ReviewType.self_, ReviewType.peer)
        if viewer == "admin":
            return submitted
        # The reviewee reads nothing, and a stranger or the super admin reads nothing.
        return False

    @pytest.mark.parametrize("status", [PENDING, DRAFT, SUBMITTED])
    @pytest.mark.parametrize("review_type", ALL_TYPES)
    @pytest.mark.parametrize(
        "viewer",
        ["reviewer", "reviewee", "manager", "stranger", "admin", "super_admin"],
    )
    def test_every_cell(
        self,
        client,
        db,
        make_review,
        make_user,
        manager,
        admin,
        super_admin,
        viewer,
        review_type,
        status,
    ):
        review = make_review(review_type, status)
        snapshot_manager(db, review, manager)
        people = {
            "reviewer": review.reviewer,
            "reviewee": review.reviewee,
            "manager": manager,
            "stranger": make_user(name="Sid", email="sid@example.test"),
            "admin": admin,
            "super_admin": super_admin,
        }
        # In a self review the reviewee is the reviewer, so they read it like any reviewer.
        expect_viewer = (
            "reviewer"
            if viewer == "reviewee" and review_type == ReviewType.self_
            else viewer
        )

        res = read(client, people[viewer], review.id)

        if self.allowed(expect_viewer, review_type, status):
            assert res.status_code == 200
        else:
            assert res.status_code == 404
            assert error_code(res) == "ASSIGNMENT_NOT_FOUND"


class TestTheManager:
    def test_reads_a_submitted_peer_review_with_the_name_of_the_author(
        self, client, db, make_review, manager
    ):
        review = make_review(
            ReviewType.peer, SUBMITTED, answers={0: (4, "Good"), 2: (None, "More")}
        )
        snapshot_manager(db, review, manager)

        res = read(client, manager, review.id)

        assert res.status_code == 200
        body = res.json()
        assert body["reviewer"] == {
            "id": review.reviewer.id,
            "name": review.reviewer.name,
        }
        assert body["reviewee"]["id"] == review.reviewee.id
        assert body["assignment"]["status"] == "submitted"
        assert body["assignment"]["editable"] is False
        answers = {
            q["id"]: q["answer"] for s in body["sections"] for q in s["questions"]
        }
        assert answers[review.questions[0].id] == {"rating": 4, "comment": "Good"}
        assert answers[review.questions[2].id] == {"rating": None, "comment": "More"}

    def test_reads_the_submitted_self_review_of_a_report(
        self, client, db, make_review, manager
    ):
        review = make_review(ReviewType.self_, SUBMITTED)
        snapshot_manager(db, review, manager)

        res = read(client, manager, review.id)

        assert res.status_code == 200
        assert res.json()["reviewer"]["id"] == review.reviewee.id

    @pytest.mark.parametrize("review_type", [ReviewType.manager, ReviewType.upward])
    def test_never_reads_the_manager_or_upward_review_about_a_report(
        self, client, db, make_review, manager, review_type
    ):
        review = make_review(review_type, SUBMITTED)
        snapshot_manager(db, review, manager)

        assert read(client, manager, review.id).status_code == 404

    @pytest.mark.parametrize("status", [PENDING, DRAFT])
    def test_never_reads_a_review_that_is_not_submitted(
        self, client, db, make_review, manager, status
    ):
        review = make_review(ReviewType.peer, status)
        snapshot_manager(db, review, manager)

        assert read(client, manager, review.id).status_code == 404

    def test_the_snapshot_decides_not_the_live_manager(
        self, client, db, make_review, make_user, manager
    ):
        review = make_review(ReviewType.peer, SUBMITTED)
        other = make_user(name="Olga", email="olga@example.test", role=Role.manager)
        snapshot_manager(db, review, manager)
        # The live manager changed after the cycle opened. The snapshot did not.
        db.execute(
            update(User)
            .where(User.id == review.reviewee.id)
            .values(manager_id=other.id)
        )
        db.commit()

        assert read(client, manager, review.id).status_code == 200
        assert read(client, other, review.id).status_code == 404

    def test_a_live_manager_who_is_not_in_the_snapshot_reads_nothing(
        self, client, db, make_review, manager
    ):
        review = make_review(ReviewType.peer, SUBMITTED)
        db.execute(
            update(User)
            .where(User.id == review.reviewee.id)
            .values(manager_id=manager.id)
        )
        db.commit()

        assert read(client, manager, review.id).status_code == 404

    def test_the_manager_of_the_author_reads_nothing(
        self, client, db, make_review, manager
    ):
        review = make_review(ReviewType.peer, SUBMITTED)
        snapshot_manager(db, review, manager, person=review.reviewer)

        assert read(client, manager, review.id).status_code == 404

    def test_a_manager_of_someone_else_reads_nothing(
        self, client, db, make_review, make_user, manager
    ):
        review = make_review(ReviewType.peer, SUBMITTED)
        stranger = make_user(name="Sid", email="sid@example.test")
        snapshot_manager(db, review, manager, person=stranger)

        assert read(client, manager, review.id).status_code == 404

    def test_a_manager_never_reads_a_review_about_themself(
        self, client, db, make_review, make_user, manager
    ):
        boss = make_user(name="Bea Boss", email="bea@example.test", role=Role.manager)
        review = make_review(ReviewType.peer, SUBMITTED, reviewee=manager)
        snapshot_manager(db, review, boss, person=manager)

        assert read(client, manager, review.id).status_code == 404

    def test_the_role_does_not_matter_only_the_snapshot(
        self, client, db, make_review, make_user
    ):
        # P14: a manager is anyone with direct reports in the snapshot.
        plain = make_user(name="Eli", email="eli@example.test", role=Role.employee)
        review = make_review(ReviewType.peer, SUBMITTED)
        snapshot_manager(db, review, plain)

        assert read(client, plain, review.id).status_code == 200

    @pytest.mark.parametrize(
        "cycle_status", [CycleStatus.closed, CycleStatus.finalized]
    )
    def test_reads_in_a_closed_or_finalized_cycle(
        self, client, db, make_review, manager, cycle_status
    ):
        review = make_review(ReviewType.peer, SUBMITTED, cycle_status=cycle_status)
        snapshot_manager(db, review, manager)

        assert read(client, manager, review.id).status_code == 200


class TestTheAdmin:
    @pytest.mark.parametrize("review_type", ALL_TYPES)
    def test_reads_any_submitted_review_with_the_name_of_the_author(
        self, client, make_review, admin, review_type
    ):
        review = make_review(review_type, SUBMITTED)

        res = read(client, admin, review.id)

        assert res.status_code == 200
        body = res.json()
        assert body["reviewer"] == {
            "id": review.reviewer.id,
            "name": review.reviewer.name,
        }
        assert body["assignment"]["editable"] is False

    @pytest.mark.parametrize(
        "review_type", [ReviewType.manager, ReviewType.peer, ReviewType.upward]
    )
    def test_never_reads_a_review_about_themself(
        self, client, make_review, admin, review_type
    ):
        # V4: an admin has the limits of any reviewee on what is written about them.
        review = make_review(review_type, SUBMITTED, reviewee=admin)

        res = read(client, admin, review.id)

        assert res.status_code == 404
        assert error_code(res) == "ASSIGNMENT_NOT_FOUND"

    def test_reads_their_own_draft_as_the_reviewer(self, client, make_review, admin):
        review = make_review(ReviewType.self_, DRAFT, reviewer=admin)

        res = read(client, admin, review.id)

        assert res.status_code == 200
        assert res.json()["reviewer"] is None
        assert res.json()["assignment"]["editable"] is True

    @pytest.mark.parametrize(
        "cycle_status", [CycleStatus.closed, CycleStatus.finalized]
    )
    def test_reads_in_a_closed_or_finalized_cycle(
        self, client, make_review, admin, cycle_status
    ):
        review = make_review(ReviewType.peer, SUBMITTED, cycle_status=cycle_status)

        assert read(client, admin, review.id).status_code == 200


class TestTheSuperAdmin:
    def test_reads_their_own_review(self, client, make_review, super_admin):
        review = make_review(ReviewType.self_, DRAFT, reviewer=super_admin)

        assert read(client, super_admin, review.id).status_code == 200

    @pytest.mark.parametrize("review_type", ALL_TYPES)
    def test_reads_nothing_of_anyone_else_even_when_submitted(
        self, client, make_review, super_admin, review_type
    ):
        review = make_review(review_type, SUBMITTED)

        assert read(client, super_admin, review.id).status_code == 404

    def test_reads_nothing_even_as_the_manager_in_the_snapshot(
        self, client, db, make_review, super_admin
    ):
        review = make_review(ReviewType.peer, SUBMITTED)
        snapshot_manager(db, review, super_admin)

        assert read(client, super_admin, review.id).status_code == 404

    def test_reads_nothing_about_themself(self, client, make_review, super_admin):
        review = make_review(ReviewType.peer, SUBMITTED, reviewee=super_admin)

        assert read(client, super_admin, review.id).status_code == 404


class TestWhatTheReaderSees:
    def test_the_reviewer_sees_no_author_and_a_reader_sees_one(
        self, client, db, make_review, manager
    ):
        review = make_review(ReviewType.peer, SUBMITTED)
        snapshot_manager(db, review, manager)

        by_author = read(client, review.reviewer, review.id).json()
        by_manager = read(client, manager, review.id).json()

        assert by_author["reviewer"] is None
        assert by_manager["reviewer"]["name"] == review.reviewer.name
        assert by_author["assignment"]["editable"] is False
        assert by_manager["assignment"]["editable"] is False

    def test_a_reader_cannot_write(self, client, db, make_review, manager, admin):
        review = make_review(ReviewType.peer, SUBMITTED)
        snapshot_manager(db, review, manager)
        item = answer_item(review.questions[0], 4)

        for person in (manager, admin):
            res = client.patch(
                f"{BASE}/{review.id}/answers",
                headers=bearer(person),
                json={"answers": [item]},
            )
            assert res.status_code == 404
            assert (
                client.post(
                    f"{BASE}/{review.id}/submit", headers=bearer(person)
                ).status_code
                == 404
            )

    def test_a_missing_review_and_a_forbidden_one_look_the_same(
        self, client, make_review, make_user
    ):
        review = make_review(ReviewType.peer, SUBMITTED)
        stranger = make_user(name="Sid", email="sid@example.test")

        forbidden = read(client, stranger, review.id)
        missing = read(client, stranger, review.id + 1000)

        assert forbidden.status_code == missing.status_code == 404
        assert forbidden.json() == missing.json()

    def test_no_token_gets_401(self, client, make_review):
        review = make_review(ReviewType.peer, SUBMITTED)

        assert client.get(f"{BASE}/{review.id}").status_code == 401
