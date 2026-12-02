# ruff: noqa: F811
# The fixtures are imported by name, and each test takes them as arguments.
from datetime import date, timedelta

import pytest

from app.models import AssignmentStatus, CycleStatus, QuestionKind, ReviewType, utcnow
from tests.conftest import bearer, error_code
from tests.review_helpers import (  # noqa: F401
    Q,
    answer_item,
    make_review,
    saved_answers,
    stored_assignment,
    today,
)

BASE = "/api/assignments"


def submit(client, user, assignment_id):
    return client.post(f"{BASE}/{assignment_id}/submit", headers=bearer(user))


def save(client, user, assignment_id, *items):
    return client.patch(
        f"{BASE}/{assignment_id}/answers",
        headers=bearer(user),
        json={"answers": list(items)},
    )


class TestSubmitting:
    def test_a_complete_review_is_submitted_and_the_whole_form_comes_back(
        self, client, db, make_review
    ):
        review = make_review(
            status=AssignmentStatus.draft, answers={0: (4, "Good"), 1: (5, None)}
        )
        first, second, third = review.questions
        before = utcnow()

        res = submit(client, review.reviewer, review.id)

        after = utcnow()
        assert res.status_code == 200
        body = res.json()
        assert body["assignment"]["status"] == "submitted"
        assert body["assignment"]["editable"] is False
        assert body["assignment"]["overdue"] is False
        assert body["assignment"]["submittedAt"].endswith("Z")
        assert body["reviewer"] is None
        answers = {
            q["id"]: q["answer"] for s in body["sections"] for q in s["questions"]
        }
        assert answers == {
            first.id: {"rating": 4, "comment": "Good"},
            second.id: {"rating": 5, "comment": None},
            third.id: None,
        }
        stored = stored_assignment(db, review)
        assert stored.status == AssignmentStatus.submitted
        # The time is stored in milliseconds, so allow a second on each side.
        assert (
            before - timedelta(seconds=1)
            <= stored.submitted_at
            <= after + timedelta(seconds=1)
        )

    def test_a_text_question_may_stay_empty(self, client, make_review):
        review = make_review(
            status=AssignmentStatus.draft, answers={0: (4, None), 1: (5, None)}
        )

        assert submit(client, review.reviewer, review.id).status_code == 200

    def test_what_was_submitted_is_in_the_form_and_cannot_be_edited(
        self, client, make_review
    ):
        review = make_review(
            status=AssignmentStatus.draft, answers={0: (4, None), 1: (5, None)}
        )
        submit(client, review.reviewer, review.id)

        body = client.get(f"{BASE}/{review.id}", headers=bearer(review.reviewer)).json()

        assert body["assignment"]["status"] == "submitted"
        assert body["assignment"]["editable"] is False

    def test_a_template_with_no_rating_question_can_be_submitted_from_pending(
        self, client, db, make_review
    ):
        text_only = (Q("Teamwork", "Anything else?", kind=QuestionKind.text),)
        review = make_review(questions=text_only)

        res = submit(client, review.reviewer, review.id)

        assert res.status_code == 200
        assert stored_assignment(db, review).status == AssignmentStatus.submitted

    def test_a_submit_after_the_end_date_works_and_is_not_overdue(
        self, client, make_review, today
    ):
        review = make_review(
            status=AssignmentStatus.draft,
            end_date=date(2026, 6, 15),
            answers={0: (4, None), 1: (5, None)},
        )
        today(date(2026, 6, 20))
        before = client.get(f"{BASE}/{review.id}", headers=bearer(review.reviewer))
        assert before.json()["assignment"]["overdue"] is True

        res = submit(client, review.reviewer, review.id)

        assert res.status_code == 200
        assert res.json()["assignment"]["overdue"] is False


class TestAnIncompleteReview:
    def test_the_missing_questions_are_listed_and_nothing_changes(
        self, client, db, make_review
    ):
        review = make_review(status=AssignmentStatus.draft, answers={0: (4, None)})
        _, second, _ = review.questions

        res = submit(client, review.reviewer, review.id)

        assert res.status_code == 409
        assert error_code(res) == "REVIEW_INCOMPLETE"
        assert res.json()["error"]["details"] == {"missingQuestionIds": [second.id]}
        stored = stored_assignment(db, review)
        assert stored.status == AssignmentStatus.draft
        assert stored.submitted_at is None

    def test_a_pending_review_lists_every_rating_question(
        self, client, db, make_review
    ):
        review = make_review()
        first, second, _ = review.questions

        res = submit(client, review.reviewer, review.id)

        assert error_code(res) == "REVIEW_INCOMPLETE"
        assert res.json()["error"]["details"] == {
            "missingQuestionIds": [first.id, second.id]
        }
        assert stored_assignment(db, review).status == AssignmentStatus.pending

    def test_a_comment_without_a_rating_does_not_count(self, client, make_review):
        review = make_review(
            status=AssignmentStatus.draft,
            answers={0: (None, "only words"), 1: (5, None)},
        )
        first = review.questions[0]

        res = submit(client, review.reviewer, review.id)

        assert res.json()["error"]["details"] == {"missingQuestionIds": [first.id]}

    def test_an_archived_rating_question_still_has_to_be_rated(
        self, client, make_review
    ):
        questions = (
            Q("Communication", "Explains ideas clearly."),
            Q("Communication", "Old question.", archived=True),
        )
        review = make_review(
            status=AssignmentStatus.draft, questions=questions, answers={0: (4, None)}
        )
        archived = review.questions[1]

        res = submit(client, review.reviewer, review.id)

        assert error_code(res) == "REVIEW_INCOMPLETE"
        assert res.json()["error"]["details"] == {"missingQuestionIds": [archived.id]}

    def test_a_save_that_completes_the_review_lets_the_submit_through(
        self, client, make_review
    ):
        review = make_review()
        first, second, _ = review.questions
        assert submit(client, review.reviewer, review.id).status_code == 409

        save(
            client,
            review.reviewer,
            review.id,
            answer_item(first, 4),
            answer_item(second, 3),
        )

        assert submit(client, review.reviewer, review.id).status_code == 200


class TestAfterTheSubmit:
    def test_a_second_submit_is_refused_and_keeps_the_first_time(
        self, client, db, make_review
    ):
        review = make_review(
            status=AssignmentStatus.draft, answers={0: (4, None), 1: (5, None)}
        )
        submit(client, review.reviewer, review.id)
        first_time = stored_assignment(db, review).submitted_at

        res = submit(client, review.reviewer, review.id)

        assert res.status_code == 409
        assert error_code(res) == "ASSIGNMENT_SUBMITTED"
        assert stored_assignment(db, review).submitted_at == first_time

    def test_a_save_after_the_submit_is_refused(self, client, db, make_review):
        review = make_review(
            status=AssignmentStatus.draft, answers={0: (4, None), 1: (5, None)}
        )
        submit(client, review.reviewer, review.id)

        res = save(
            client, review.reviewer, review.id, answer_item(review.questions[0], 1)
        )

        assert error_code(res) == "ASSIGNMENT_SUBMITTED"
        assert saved_answers(db, review)[review.questions[0].id] == (4, None)

    def test_a_submitted_review_stays_locked_after_the_cycle_is_reopened(
        self, client, db, make_review
    ):
        review = make_review(
            status=AssignmentStatus.submitted, cycle_status=CycleStatus.closed
        )
        review.cycle.status = CycleStatus.open
        db.commit()

        res = submit(client, review.reviewer, review.id)
        res_save = save(
            client, review.reviewer, review.id, answer_item(review.questions[0], 1)
        )

        assert error_code(res) == "ASSIGNMENT_SUBMITTED"
        assert error_code(res_save) == "ASSIGNMENT_SUBMITTED"


class TestTheCycle:
    @pytest.mark.parametrize(
        "cycle_status", [CycleStatus.closed, CycleStatus.finalized]
    )
    def test_the_cycle_must_be_open(self, client, db, make_review, cycle_status):
        review = make_review(
            status=AssignmentStatus.draft,
            cycle_status=cycle_status,
            answers={0: (4, None), 1: (5, None)},
        )

        res = submit(client, review.reviewer, review.id)

        assert res.status_code == 409
        assert error_code(res) == "CYCLE_NOT_OPEN"
        assert stored_assignment(db, review).status == AssignmentStatus.draft

    def test_a_reopened_cycle_lets_an_unsubmitted_review_be_submitted(
        self, client, db, make_review
    ):
        review = make_review(
            status=AssignmentStatus.draft,
            cycle_status=CycleStatus.closed,
            answers={0: (4, None), 1: (5, None)},
        )
        assert submit(client, review.reviewer, review.id).status_code == 409

        review.cycle.status = CycleStatus.open
        db.commit()

        assert submit(client, review.reviewer, review.id).status_code == 200


class TestWhoCanSubmit:
    def test_the_person_the_review_is_about_gets_404(self, client, db, make_review):
        review = make_review(
            ReviewType.peer,
            AssignmentStatus.draft,
            answers={0: (4, None), 1: (5, None)},
        )

        res = submit(client, review.reviewee, review.id)

        assert res.status_code == 404
        assert error_code(res) == "ASSIGNMENT_NOT_FOUND"
        assert stored_assignment(db, review).status == AssignmentStatus.draft

    def test_another_employee_gets_404(self, client, make_user, make_review):
        review = make_review(
            status=AssignmentStatus.draft, answers={0: (4, None), 1: (5, None)}
        )
        stranger = make_user(name="Sid Stranger", email="sid@example.test")

        assert submit(client, stranger, review.id).status_code == 404

    @pytest.mark.parametrize("who", ["admin", "super_admin"])
    def test_an_admin_cannot_submit_the_review_of_someone_else(
        self, client, db, make_review, request, who
    ):
        person = request.getfixturevalue(who)
        review = make_review(
            status=AssignmentStatus.draft, answers={0: (4, None), 1: (5, None)}
        )

        res = submit(client, person, review.id)

        assert res.status_code == 404
        assert stored_assignment(db, review).status == AssignmentStatus.draft

    @pytest.mark.parametrize("who", ["admin", "super_admin"])
    def test_an_admin_submits_their_own_review_like_anyone(
        self, client, make_review, request, who
    ):
        person = request.getfixturevalue(who)
        review = make_review(
            ReviewType.self_,
            AssignmentStatus.draft,
            reviewer=person,
            answers={0: (4, None), 1: (5, None)},
        )

        assert submit(client, person, review.id).status_code == 200

    def test_a_missing_review_and_a_forbidden_one_look_the_same(
        self, client, make_user, make_review
    ):
        review = make_review()
        stranger = make_user(name="Sid Stranger", email="sid@example.test")

        forbidden = submit(client, stranger, review.id)
        missing = submit(client, stranger, review.id + 1000)

        assert forbidden.status_code == missing.status_code == 404
        assert forbidden.json() == missing.json()

    def test_no_token_gets_401(self, client, make_review):
        review = make_review()

        assert client.post(f"{BASE}/{review.id}/submit").status_code == 401

    @pytest.mark.parametrize("raw", ["0", "-1", "abc", "2147483648"])
    def test_a_bad_id_is_a_validation_error(self, client, employee, raw):
        res = client.post(f"{BASE}/{raw}/submit", headers=bearer(employee))

        assert res.status_code == 400
        assert error_code(res) == "VALIDATION_ERROR"
