# ruff: noqa: F811
# The fixture is imported by name, and each test takes it as an argument.
from datetime import date, datetime

import pytest
from sqlalchemy import update

from app import clock
from app.models import (
    AssignmentStatus,
    CycleStatus,
    QuestionKind,
    ReviewType,
    TemplateQuestion,
)
from tests.conftest import bearer, error_code
from tests.review_helpers import Q, make_review  # noqa: F401

BASE = "/api/assignments"


@pytest.fixture(autouse=True)
def today(monkeypatch):
    """Fix the day, so no test depends on the date it runs. The test can move it."""

    def set_today(value: date) -> None:
        monkeypatch.setattr(clock, "today", lambda: value)

    set_today(date(2026, 6, 15))
    return set_today


def read(client, user, assignment_id):
    return client.get(f"{BASE}/{assignment_id}", headers=bearer(user))


class TestTheForm:
    def test_the_reviewer_gets_the_whole_form(self, client, make_review):
        review = make_review(
            ReviewType.peer,
            AssignmentStatus.draft,
            answers={0: (4, "Good in meetings"), 2: (None, "More initiative")},
        )
        first, second, third = review.questions

        res = read(client, review.reviewer, review.id)

        assert res.status_code == 200
        assert res.headers["cache-control"] == "no-store"
        assert res.json() == {
            "assignment": {
                "id": review.id,
                "reviewType": "peer",
                "status": "draft",
                "submittedAt": None,
                "editable": True,
                "overdue": False,
            },
            "cycle": {
                "id": review.cycle.id,
                "name": "Annual 2026",
                "status": "open",
                "endDate": "2026-12-31",
            },
            "reviewee": {"id": review.reviewee.id, "name": review.reviewee.name},
            "reviewer": None,
            "template": {"name": "Peer review"},
            "sections": [
                {
                    "criterion": {"id": first.criterion_id, "name": "Communication"},
                    "questions": [
                        {
                            "id": first.id,
                            "text": "Explains ideas clearly.",
                            "kind": "rating",
                            "answer": {"rating": 4, "comment": "Good in meetings"},
                        },
                        {
                            "id": second.id,
                            "text": "Listens to others.",
                            "kind": "rating",
                            "answer": None,
                        },
                    ],
                },
                {
                    "criterion": {"id": third.criterion_id, "name": "Teamwork"},
                    "questions": [
                        {
                            "id": third.id,
                            "text": "Anything else?",
                            "kind": "text",
                            "answer": {"rating": None, "comment": "More initiative"},
                        }
                    ],
                },
            ],
        }

    def test_a_question_with_nothing_saved_has_a_null_answer(self, client, make_review):
        review = make_review()

        body = read(client, review.reviewer, review.id).json()

        answers = [
            q["answer"] for section in body["sections"] for q in section["questions"]
        ]
        assert answers == [None, None, None]

    def test_the_form_follows_the_order_of_the_template(self, client, db, make_review):
        review = make_review()
        first, second, third = review.questions
        # The teamwork question moves to the top, so its section comes first.
        for question, position in ((third, 1), (first, 2), (second, 3)):
            db.execute(
                update(TemplateQuestion)
                .where(
                    TemplateQuestion.template_id == review.template.id,
                    TemplateQuestion.question_id == question.id,
                )
                .values(position=position)
            )
        db.commit()

        body = read(client, review.reviewer, review.id).json()

        assert [s["criterion"]["name"] for s in body["sections"]] == [
            "Teamwork",
            "Communication",
        ]
        assert [q["id"] for s in body["sections"] for q in s["questions"]] == [
            third.id,
            first.id,
            second.id,
        ]

    def test_an_archived_question_is_still_in_the_form(self, client, make_review):
        questions = (
            Q("Communication", "Explains ideas clearly."),
            Q("Communication", "Old question.", archived=True),
            Q("Teamwork", "Anything else?", QuestionKind.text),
        )
        review = make_review(questions=questions)

        body = read(client, review.reviewer, review.id).json()

        texts = [q["text"] for s in body["sections"] for q in s["questions"]]
        assert texts == ["Explains ideas clearly.", "Old question.", "Anything else?"]

    def test_a_self_review_names_the_same_person_twice_and_has_no_reviewer(
        self, client, make_review
    ):
        review = make_review(ReviewType.self_)

        body = read(client, review.reviewer, review.id).json()

        assert review.reviewer.id == review.reviewee.id
        assert body["reviewee"] == {
            "id": review.reviewer.id,
            "name": review.reviewer.name,
        }
        assert body["reviewer"] is None
        assert body["template"] == {"name": "Self review"}

    def test_a_submitted_review_shows_when_it_was_submitted(self, client, make_review):
        review = make_review(
            status=AssignmentStatus.submitted,
            submitted_at=datetime.fromisoformat("2026-06-01T10:15:30.120"),
        )

        body = read(client, review.reviewer, review.id).json()

        assert body["assignment"]["status"] == "submitted"
        assert body["assignment"]["submittedAt"] == "2026-06-01T10:15:30.120Z"


class TestEditable:
    @pytest.mark.parametrize(
        ("cycle_status", "status", "editable"),
        [
            (CycleStatus.open, AssignmentStatus.pending, True),
            (CycleStatus.open, AssignmentStatus.draft, True),
            (CycleStatus.open, AssignmentStatus.submitted, False),
            (CycleStatus.closed, AssignmentStatus.pending, False),
            (CycleStatus.closed, AssignmentStatus.draft, False),
            (CycleStatus.closed, AssignmentStatus.submitted, False),
            (CycleStatus.finalized, AssignmentStatus.draft, False),
            (CycleStatus.finalized, AssignmentStatus.submitted, False),
        ],
    )
    def test_only_an_unsubmitted_review_of_an_open_cycle_can_be_edited(
        self, client, make_review, cycle_status, status, editable
    ):
        review = make_review(status=status, cycle_status=cycle_status)

        res = read(client, review.reviewer, review.id)

        # The reviewer reads in every cycle status. Only the flag changes.
        assert res.status_code == 200
        assert res.json()["assignment"]["editable"] is editable
        assert res.json()["cycle"]["status"] == cycle_status.value


class TestOverdue:
    def overdue(self, client, review) -> bool:
        return read(client, review.reviewer, review.id).json()["assignment"]["overdue"]

    def test_the_end_date_itself_is_not_overdue(self, client, make_review, today):
        review = make_review(end_date=date(2026, 6, 15))
        today(date(2026, 6, 15))

        assert self.overdue(client, review) is False

    def test_the_day_after_the_end_date_is_overdue(self, client, make_review, today):
        review = make_review(end_date=date(2026, 6, 15))
        today(date(2026, 6, 16))

        assert self.overdue(client, review) is True

    def test_a_submitted_review_is_never_overdue(self, client, make_review, today):
        review = make_review(
            status=AssignmentStatus.submitted, end_date=date(2026, 6, 15)
        )
        today(date(2026, 7, 1))

        assert self.overdue(client, review) is False

    def test_nothing_is_overdue_after_the_cycle_closes(
        self, client, make_review, today
    ):
        review = make_review(
            cycle_status=CycleStatus.closed, end_date=date(2026, 6, 15)
        )
        today(date(2026, 7, 1))

        assert self.overdue(client, review) is False

    def test_a_later_end_date_clears_it(self, client, db, make_review, today):
        review = make_review(end_date=date(2026, 6, 15))
        today(date(2026, 6, 20))
        assert self.overdue(client, review) is True

        review.cycle.end_date = date(2026, 6, 30)
        db.commit()

        assert self.overdue(client, review) is False


class TestWhoCanRead:
    """Only the reviewer reads in this slice. The manager and admin rules come with the access matrix."""

    @pytest.mark.parametrize(
        "review_type", [ReviewType.peer, ReviewType.manager, ReviewType.upward]
    )
    def test_the_person_the_review_is_about_gets_404(
        self, client, make_review, review_type
    ):
        review = make_review(review_type, AssignmentStatus.submitted)

        res = read(client, review.reviewee, review.id)

        assert res.status_code == 404
        assert error_code(res) == "ASSIGNMENT_NOT_FOUND"

    def test_another_employee_gets_404(self, client, make_user, make_review):
        review = make_review(ReviewType.peer, AssignmentStatus.draft)
        stranger = make_user(name="Sid Stranger", email="sid@example.test")

        res = read(client, stranger, review.id)

        assert res.status_code == 404
        assert error_code(res) == "ASSIGNMENT_NOT_FOUND"

    @pytest.mark.parametrize(
        "status", [AssignmentStatus.pending, AssignmentStatus.draft]
    )
    def test_an_admin_cannot_read_a_draft_of_someone_else(
        self, client, admin, make_review, status
    ):
        review = make_review(ReviewType.peer, status)

        assert read(client, admin, review.id).status_code == 404

    @pytest.mark.parametrize(
        "status", [AssignmentStatus.draft, AssignmentStatus.submitted]
    )
    def test_the_super_admin_reads_only_their_own_reviews(
        self, client, super_admin, make_review, status
    ):
        review = make_review(ReviewType.peer, status)

        assert read(client, super_admin, review.id).status_code == 404

    @pytest.mark.parametrize("who", ["admin", "super_admin"])
    def test_an_admin_writes_their_own_review_like_anyone(
        self, client, make_review, request, who
    ):
        person = request.getfixturevalue(who)
        review = make_review(ReviewType.self_, reviewer=person)

        res = read(client, person, review.id)

        assert res.status_code == 200
        assert res.json()["assignment"]["editable"] is True

    def test_a_missing_review_and_a_forbidden_one_look_the_same(
        self, client, make_user, make_review
    ):
        review = make_review(ReviewType.peer, AssignmentStatus.draft)
        stranger = make_user(name="Sid Stranger", email="sid@example.test")

        forbidden = read(client, stranger, review.id)
        missing = read(client, stranger, review.id + 1000)

        assert forbidden.status_code == missing.status_code == 404
        assert forbidden.json() == missing.json()

    def test_no_token_gets_401(self, client, make_review):
        review = make_review()

        assert client.get(f"{BASE}/{review.id}").status_code == 401


class TestThePath:
    @pytest.mark.parametrize("raw", ["0", "-1", "abc", "1.5", "2147483648"])
    def test_a_bad_id_is_a_validation_error(self, client, employee, raw):
        res = client.get(f"{BASE}/{raw}", headers=bearer(employee))

        assert res.status_code == 400
        assert error_code(res) == "VALIDATION_ERROR"
