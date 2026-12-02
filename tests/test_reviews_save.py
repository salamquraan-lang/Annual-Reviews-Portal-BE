# ruff: noqa: F811
# The fixtures are imported by name, and each test takes them as arguments.
from datetime import date

import pytest

from app.models import AssignmentStatus, CycleStatus, QuestionKind, ReviewType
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


def save(client, user, assignment_id, *items):
    return client.patch(
        f"{BASE}/{assignment_id}/answers",
        headers=bearer(user),
        json={"answers": list(items)},
    )


class TestSavingADraft:
    def test_a_first_save_stores_the_answers_and_makes_the_review_a_draft(
        self, client, db, make_review
    ):
        review = make_review()
        first, _, third = review.questions

        res = save(
            client,
            review.reviewer,
            review.id,
            answer_item(first, 4, "Good in meetings"),
            answer_item(third, None, "More initiative"),
        )

        assert res.status_code == 200
        assert res.json() == {
            "assignment": {
                "id": review.id,
                "status": "draft",
                "editable": True,
                "overdue": False,
            },
            "answers": [
                {"questionId": first.id, "rating": 4, "comment": "Good in meetings"},
                {"questionId": third.id, "rating": None, "comment": "More initiative"},
            ],
        }
        assert saved_answers(db, review) == {
            first.id: (4, "Good in meetings"),
            third.id: (None, "More initiative"),
        }
        assert stored_assignment(db, review).status == AssignmentStatus.draft

    def test_a_question_that_is_not_sent_is_not_touched(self, client, db, make_review):
        review = make_review(
            status=AssignmentStatus.draft, answers={0: (4, "Good"), 1: (2, None)}
        )
        first, second, third = review.questions

        res = save(client, review.reviewer, review.id, answer_item(third, None, "Hi"))

        assert res.status_code == 200
        assert saved_answers(db, review) == {
            first.id: (4, "Good"),
            second.id: (2, None),
            third.id: (None, "Hi"),
        }

    def test_each_item_replaces_the_whole_answer(self, client, db, make_review):
        review = make_review(status=AssignmentStatus.draft, answers={0: (4, "Good")})
        first = review.questions[0]

        # The new item has no comment, so the old comment goes.
        res = save(client, review.reviewer, review.id, answer_item(first, 5, None))

        assert res.status_code == 200
        assert saved_answers(db, review) == {first.id: (5, None)}

    def test_an_item_with_both_values_null_deletes_the_answer(
        self, client, db, make_review
    ):
        review = make_review(
            status=AssignmentStatus.draft, answers={0: (4, "Good"), 2: (None, "More")}
        )
        first, _, third = review.questions

        res = save(client, review.reviewer, review.id, answer_item(first))

        assert res.status_code == 200
        assert res.json()["answers"] == [
            {"questionId": first.id, "rating": None, "comment": None}
        ]
        assert saved_answers(db, review) == {third.id: (None, "More")}

    def test_clearing_every_answer_leaves_the_review_a_draft(
        self, client, db, make_review
    ):
        review = make_review(status=AssignmentStatus.draft, answers={0: (4, None)})

        res = save(client, review.reviewer, review.id, answer_item(review.questions[0]))

        assert res.status_code == 200
        assert res.json()["assignment"]["status"] == "draft"
        assert saved_answers(db, review) == {}
        assert stored_assignment(db, review).status == AssignmentStatus.draft

    def test_a_save_of_nothing_keeps_a_pending_review_pending(
        self, client, db, make_review
    ):
        review = make_review()

        res = save(client, review.reviewer, review.id, answer_item(review.questions[0]))

        assert res.status_code == 200
        assert res.json()["assignment"]["status"] == "pending"
        assert saved_answers(db, review) == {}
        assert stored_assignment(db, review).status == AssignmentStatus.pending

    def test_a_comment_with_only_spaces_is_no_comment(self, client, db, make_review):
        review = make_review()
        first = review.questions[0]

        res = save(
            client, review.reviewer, review.id, answer_item(first, None, "  \n ")
        )

        assert res.status_code == 200
        assert res.json()["answers"][0]["comment"] is None
        assert saved_answers(db, review) == {}
        assert stored_assignment(db, review).status == AssignmentStatus.pending

    def test_the_comment_is_cleaned_before_it_is_stored(self, client, db, make_review):
        review = make_review()
        first = review.questions[0]

        res = save(
            client,
            review.reviewer,
            review.id,
            answer_item(first, 3, "  Fine\u0000 work \n"),
        )

        assert res.status_code == 200
        assert res.json()["answers"][0]["comment"] == "Fine work"
        assert saved_answers(db, review) == {first.id: (3, "Fine work")}

    def test_saving_the_same_body_twice_changes_nothing(self, client, db, make_review):
        review = make_review()
        first = review.questions[0]
        body = answer_item(first, 4, "Good")

        one = save(client, review.reviewer, review.id, body)
        two = save(client, review.reviewer, review.id, body)

        assert one.status_code == two.status_code == 200
        assert one.json() == two.json()
        assert saved_answers(db, review) == {first.id: (4, "Good")}

    def test_two_saves_of_different_questions_keep_both(self, client, db, make_review):
        review = make_review()
        first, second, _ = review.questions

        save(client, review.reviewer, review.id, answer_item(first, 4, None))
        save(client, review.reviewer, review.id, answer_item(second, 2, None))

        assert saved_answers(db, review) == {first.id: (4, None), second.id: (2, None)}

    def test_an_archived_question_can_be_answered(self, client, db, make_review):
        questions = (
            Q("Communication", "Explains ideas clearly."),
            Q("Communication", "Old question.", archived=True),
        )
        review = make_review(questions=questions)
        archived = review.questions[1]

        res = save(client, review.reviewer, review.id, answer_item(archived, 3, None))

        assert res.status_code == 200
        assert saved_answers(db, review) == {archived.id: (3, None)}

    def test_what_was_saved_is_in_the_form(self, client, make_review):
        review = make_review()
        first, _, third = review.questions
        save(
            client,
            review.reviewer,
            review.id,
            answer_item(first, 4, "Good"),
            answer_item(third, None, "More"),
        )

        body = client.get(f"{BASE}/{review.id}", headers=bearer(review.reviewer)).json()

        assert body["assignment"]["status"] == "draft"
        answers = {
            q["id"]: q["answer"] for s in body["sections"] for q in s["questions"]
        }
        assert answers[first.id] == {"rating": 4, "comment": "Good"}
        assert answers[third.id] == {"rating": None, "comment": "More"}

    def test_a_save_after_the_end_date_works_and_the_review_is_overdue(
        self, client, make_review, today
    ):
        review = make_review(end_date=date(2026, 6, 15))
        today(date(2026, 6, 20))

        res = save(
            client, review.reviewer, review.id, answer_item(review.questions[0], 4)
        )

        assert res.status_code == 200
        assert res.json()["assignment"]["overdue"] is True
        assert res.json()["assignment"]["editable"] is True


class TestWhenASaveIsRefused:
    @pytest.mark.parametrize(
        "cycle_status", [CycleStatus.closed, CycleStatus.finalized]
    )
    def test_the_cycle_must_be_open(self, client, db, make_review, cycle_status):
        review = make_review(status=AssignmentStatus.draft, cycle_status=cycle_status)

        res = save(
            client, review.reviewer, review.id, answer_item(review.questions[0], 4)
        )

        assert res.status_code == 409
        assert error_code(res) == "CYCLE_NOT_OPEN"
        assert saved_answers(db, review) == {}

    def test_a_closed_cycle_that_is_reopened_lets_the_review_go_on(
        self, client, db, make_review
    ):
        review = make_review(
            status=AssignmentStatus.draft, cycle_status=CycleStatus.closed
        )
        first = review.questions[0]
        assert (
            save(client, review.reviewer, review.id, answer_item(first, 4)).status_code
            == 409
        )

        review.cycle.status = CycleStatus.open
        db.commit()
        res = save(client, review.reviewer, review.id, answer_item(first, 4))

        assert res.status_code == 200
        assert saved_answers(db, review) == {first.id: (4, None)}

    def test_a_submitted_review_is_locked(self, client, db, make_review):
        review = make_review(
            status=AssignmentStatus.submitted, answers={0: (4, "Good")}
        )
        first = review.questions[0]

        res = save(client, review.reviewer, review.id, answer_item(first, 1, "Changed"))

        assert res.status_code == 409
        assert error_code(res) == "ASSIGNMENT_SUBMITTED"
        assert saved_answers(db, review) == {first.id: (4, "Good")}

    def test_the_cycle_is_checked_before_the_status_of_the_review(
        self, client, make_review
    ):
        review = make_review(
            status=AssignmentStatus.submitted, cycle_status=CycleStatus.closed
        )

        res = save(
            client, review.reviewer, review.id, answer_item(review.questions[0], 4)
        )

        assert error_code(res) == "CYCLE_NOT_OPEN"

    def test_a_question_that_is_not_in_the_template_is_refused_and_nothing_is_saved(
        self, client, db, make_review
    ):
        review = make_review()
        first = review.questions[0]

        res = save(
            client,
            review.reviewer,
            review.id,
            answer_item(first, 4),
            {"questionId": 999999, "rating": 3, "comment": None},
        )

        assert res.status_code == 400
        assert error_code(res) == "QUESTION_NOT_IN_REVIEW"
        assert res.json()["error"]["details"] == [
            {
                "field": "answers.1.questionId",
                "message": "This question is not part of this review.",
            }
        ]
        # The valid item in the same body is not saved either.
        assert saved_answers(db, review) == {}
        assert stored_assignment(db, review).status == AssignmentStatus.pending

    def test_a_question_of_another_template_of_the_same_cycle_is_refused(
        self, client, db, make_review
    ):
        review = make_review(ReviewType.peer)
        other = make_review(
            ReviewType.self_,
            cycle=review.cycle,
            questions=(Q("Ownership", "Takes ownership."),),
        )

        res = save(
            client, review.reviewer, review.id, answer_item(other.questions[0], 4)
        )

        assert res.status_code == 400
        assert error_code(res) == "QUESTION_NOT_IN_REVIEW"
        assert saved_answers(db, review) == {}

    def test_every_wrong_item_is_listed(self, client, make_review):
        review = make_review()

        res = save(
            client,
            review.reviewer,
            review.id,
            {"questionId": 999998, "rating": None, "comment": "a"},
            answer_item(review.questions[0], 4),
            {"questionId": 999999, "rating": None, "comment": "b"},
        )

        fields = [d["field"] for d in res.json()["error"]["details"]]
        assert fields == ["answers.0.questionId", "answers.2.questionId"]

    def test_a_rating_on_a_text_question_is_refused_and_nothing_is_saved(
        self, client, db, make_review
    ):
        review = make_review()
        first, _, third = review.questions
        assert third.kind == QuestionKind.text

        res = save(
            client,
            review.reviewer,
            review.id,
            answer_item(first, 4),
            answer_item(third, 5, "x"),
        )

        assert res.status_code == 400
        assert error_code(res) == "RATING_NOT_ALLOWED"
        assert res.json()["error"]["details"] == [
            {"field": "answers.1.rating", "message": "A text question takes no rating."}
        ]
        assert saved_answers(db, review) == {}

    def test_a_missing_question_is_reported_before_a_rating_on_text(
        self, client, make_review
    ):
        review = make_review()
        third = review.questions[2]

        res = save(
            client,
            review.reviewer,
            review.id,
            answer_item(third, 5),
            {"questionId": 999999, "rating": None, "comment": "x"},
        )

        assert error_code(res) == "QUESTION_NOT_IN_REVIEW"


class TestTheBody:
    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"answers": []},
            {"answers": [{"questionId": 1, "rating": 4}]},
            {"answers": [{"questionId": 1, "comment": None}]},
            {"answers": [{"questionId": 1, "rating": 6, "comment": None}]},
            {"answers": [{"questionId": 1, "rating": 0, "comment": None}]},
            {"answers": [{"questionId": 1, "rating": "4", "comment": None}]},
            {"answers": [{"questionId": "1", "rating": 4, "comment": None}]},
            {"answers": [{"questionId": 1, "rating": 4, "comment": "x" * 2001}]},
            {"answers": [{"questionId": 1, "rating": 4, "comment": None, "x": 1}]},
            {"answers": [{"questionId": 1, "rating": 4, "comment": None}], "x": 1},
            {
                "answers": [
                    {"questionId": 1, "rating": 4, "comment": None},
                    {"questionId": 1, "rating": 2, "comment": None},
                ]
            },
            {
                "answers": [
                    {"questionId": number, "rating": None, "comment": "x"}
                    for number in range(1, 202)
                ]
            },
        ],
    )
    def test_a_bad_body_is_a_validation_error(self, client, db, make_review, body):
        review = make_review()

        res = client.patch(
            f"{BASE}/{review.id}/answers", headers=bearer(review.reviewer), json=body
        )

        assert res.status_code == 400
        assert error_code(res) == "VALIDATION_ERROR"
        assert saved_answers(db, review) == {}

    def test_the_error_names_the_field(self, client, make_review):
        review = make_review()

        res = client.patch(
            f"{BASE}/{review.id}/answers",
            headers=bearer(review.reviewer),
            json={"answers": [{"questionId": 1, "rating": 4}]},
        )

        assert res.json()["error"]["details"] == [
            {"field": "answers.0.comment", "message": "This field is required."}
        ]

    def test_a_comment_of_exactly_2000_characters_is_accepted(
        self, client, db, make_review
    ):
        review = make_review()
        first = review.questions[0]

        res = save(
            client, review.reviewer, review.id, answer_item(first, None, "x" * 2000)
        )

        assert res.status_code == 200
        assert saved_answers(db, review) == {first.id: (None, "x" * 2000)}

    @pytest.mark.parametrize("raw", ["0", "-1", "abc", "2147483648"])
    def test_a_bad_id_is_a_validation_error(self, client, employee, raw):
        res = client.patch(
            f"{BASE}/{raw}/answers",
            headers=bearer(employee),
            json={"answers": [{"questionId": 1, "rating": 4, "comment": None}]},
        )

        assert res.status_code == 400
        assert error_code(res) == "VALIDATION_ERROR"


class TestWhoCanSave:
    def test_the_person_the_review_is_about_gets_404(self, client, db, make_review):
        review = make_review(ReviewType.peer)

        res = save(
            client, review.reviewee, review.id, answer_item(review.questions[0], 4)
        )

        assert res.status_code == 404
        assert error_code(res) == "ASSIGNMENT_NOT_FOUND"
        assert saved_answers(db, review) == {}

    def test_another_employee_gets_404(self, client, db, make_user, make_review):
        review = make_review()
        stranger = make_user(name="Sid Stranger", email="sid@example.test")

        res = save(client, stranger, review.id, answer_item(review.questions[0], 4))

        assert res.status_code == 404
        assert saved_answers(db, review) == {}

    @pytest.mark.parametrize("who", ["admin", "super_admin"])
    def test_an_admin_cannot_write_the_review_of_someone_else(
        self, client, db, make_review, request, who
    ):
        person = request.getfixturevalue(who)
        review = make_review()

        res = save(client, person, review.id, answer_item(review.questions[0], 4))

        assert res.status_code == 404
        assert error_code(res) == "ASSIGNMENT_NOT_FOUND"
        assert saved_answers(db, review) == {}

    @pytest.mark.parametrize("who", ["admin", "super_admin"])
    def test_an_admin_writes_their_own_review_like_anyone(
        self, client, db, make_review, request, who
    ):
        person = request.getfixturevalue(who)
        review = make_review(ReviewType.self_, reviewer=person)

        res = save(client, person, review.id, answer_item(review.questions[0], 4))

        assert res.status_code == 200
        assert saved_answers(db, review) == {review.questions[0].id: (4, None)}

    def test_a_missing_review_and_a_forbidden_one_look_the_same(
        self, client, make_user, make_review
    ):
        review = make_review()
        stranger = make_user(name="Sid Stranger", email="sid@example.test")
        item = answer_item(review.questions[0], 4)

        forbidden = save(client, stranger, review.id, item)
        missing = save(client, stranger, review.id + 1000, item)

        assert forbidden.status_code == missing.status_code == 404
        assert forbidden.json() == missing.json()

    def test_no_token_gets_401(self, client, make_review):
        review = make_review()

        res = client.patch(
            f"{BASE}/{review.id}/answers",
            json={"answers": [answer_item(review.questions[0], 4)]},
        )

        assert res.status_code == 401
