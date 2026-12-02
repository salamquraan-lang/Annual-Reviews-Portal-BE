# ruff: noqa: F811
# The fixtures are imported by name, and each test takes them as arguments.
"""Races of writing a review (D5). Each lock gets a barrier test and a blocking test.

Barrier test: two requests start at the same moment. The end state must be valid in either order.

Blocking test: the test holds a row lock itself, like a request that is still in flight, and
starts the request that needs the same lock. The request must wait. When the test commits, the
request must see the new data. Without the lock it would answer at once from the old data.

The lock order (D5): the cycle row shared, then the assignment row exclusive. Closing a cycle and
removing a peer take the cycle row exclusive.
"""

import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update

from app.database import SessionLocal
from app.main import create_app
from app.models import (
    Assignment,
    AssignmentStatus,
    Cycle,
    CycleStatus,
    ReviewType,
    utcnow,
)
from tests.concurrency_helpers import run_together
from tests.conftest import bearer, error_code
from tests.review_helpers import (  # noqa: F401
    answer_item,
    make_review,
    saved_answers,
    stored_assignment,
    today,
)

BASE = "/api/assignments"
# Long enough for a request that is not blocked to finish, much shorter than the lock timeout.
PAUSE = 0.5
# A request that does not wait must be done long before the 5 s lock timeout.
QUICK = 3

PENDING = AssignmentStatus.pending
DRAFT = AssignmentStatus.draft
SUBMITTED = AssignmentStatus.submitted
COMPLETE = {0: (4, "Good"), 1: (5, None)}


def save(client, user, assignment_id, *items):
    return client.patch(
        f"{BASE}/{assignment_id}/answers",
        headers=bearer(user),
        json={"answers": list(items)},
    )


def submit(client, user, assignment_id):
    return client.post(f"{BASE}/{assignment_id}/submit", headers=bearer(user))


@contextmanager
def request_waiting_for_go(call):
    """Start a client in a thread. The request itself waits until the test sets `go`.

    Building the client takes a moment. Doing it first means the pause below measures the lock
    and not the start of the client.
    """
    ready, go = Event(), Event()

    def worker():
        with TestClient(create_app()) as client:
            ready.set()
            go.wait(10)
            return call(client)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(worker)
        assert ready.wait(10), "the client did not start"
        yield future, go


@contextmanager
def row_locked(statement):
    """A second session that holds the locks of `statement` until the block ends.

    It is a request that is still in flight. It has its own connection, so it does not share the
    test session's transaction.
    """
    session = SessionLocal()
    try:
        session.execute(statement)
        yield session
    finally:
        session.rollback()
        session.close()


def lock_cycle_exclusive(cycle_id):
    return select(Cycle.id).where(Cycle.id == cycle_id).with_for_update()


def lock_cycle_shared(cycle_id):
    return select(Cycle.id).where(Cycle.id == cycle_id).with_for_update(read=True)


def lock_assignment(assignment_id):
    return select(Assignment.id).where(Assignment.id == assignment_id).with_for_update()


def assert_still_waiting(future, what):
    time.sleep(PAUSE)
    assert not future.done(), f"{what} did not wait for the lock"


class TestWritersWaitForAnInFlightChange:
    """Blocking tests: the request waits for the lock, then reads what was committed."""

    def test_a_save_waits_for_a_close_in_flight(self, db, make_review):
        review = make_review(status=DRAFT, answers=COMPLETE)
        item = answer_item(review.questions[0], 1, "Changed")

        with request_waiting_for_go(
            lambda c: save(c, review.reviewer, review.id, item)
        ) as (future, go):
            with row_locked(lock_cycle_exclusive(review.cycle.id)) as closing:
                go.set()
                assert_still_waiting(future, "the save")
                closing.execute(
                    update(Cycle)
                    .where(Cycle.id == review.cycle.id)
                    .values(status=CycleStatus.closed)
                )
                closing.commit()
            res = future.result(timeout=10)

        assert res.status_code == 409
        assert error_code(res) == "CYCLE_NOT_OPEN"
        assert saved_answers(db, review)[review.questions[0].id] == (4, "Good")

    def test_a_submit_waits_for_a_close_in_flight(self, db, make_review):
        review = make_review(status=DRAFT, answers=COMPLETE)

        with request_waiting_for_go(
            lambda c: submit(c, review.reviewer, review.id)
        ) as (future, go):
            with row_locked(lock_cycle_exclusive(review.cycle.id)) as closing:
                go.set()
                assert_still_waiting(future, "the submit")
                closing.execute(
                    update(Cycle)
                    .where(Cycle.id == review.cycle.id)
                    .values(status=CycleStatus.closed)
                )
                closing.commit()
            res = future.result(timeout=10)

        assert res.status_code == 409
        assert error_code(res) == "CYCLE_NOT_OPEN"
        assert stored_assignment(db, review).status == DRAFT

    def test_a_save_waits_for_a_submit_in_flight(self, db, make_review):
        review = make_review(status=DRAFT, answers=COMPLETE)
        item = answer_item(review.questions[0], 1, "Changed")

        with request_waiting_for_go(
            lambda c: save(c, review.reviewer, review.id, item)
        ) as (future, go):
            with row_locked(lock_assignment(review.id)) as submitting:
                go.set()
                assert_still_waiting(future, "the save")
                submitting.execute(
                    update(Assignment)
                    .where(Assignment.id == review.id)
                    .values(status=SUBMITTED, submitted_at=utcnow())
                )
                submitting.commit()
            res = future.result(timeout=10)

        assert res.status_code == 409
        assert error_code(res) == "ASSIGNMENT_SUBMITTED"
        assert saved_answers(db, review)[review.questions[0].id] == (4, "Good")

    def test_a_submit_waits_for_a_submit_in_flight(self, db, make_review):
        review = make_review(status=DRAFT, answers=COMPLETE)

        with request_waiting_for_go(
            lambda c: submit(c, review.reviewer, review.id)
        ) as (future, go):
            with row_locked(lock_assignment(review.id)) as submitting:
                go.set()
                assert_still_waiting(future, "the second submit")
                # The column keeps milliseconds, so a value with microseconds would not compare equal.
                first_time = utcnow().replace(microsecond=0)
                submitting.execute(
                    update(Assignment)
                    .where(Assignment.id == review.id)
                    .values(status=SUBMITTED, submitted_at=first_time)
                )
                submitting.commit()
            res = future.result(timeout=10)

        assert res.status_code == 409
        assert error_code(res) == "ASSIGNMENT_SUBMITTED"
        # The waiting submit did not overwrite the time of the first one.
        assert stored_assignment(db, review).submitted_at == first_time

    def test_a_save_waits_for_a_peer_removal_in_flight(self, db, make_review):
        review = make_review(ReviewType.peer, DRAFT, answers=COMPLETE)
        item = answer_item(review.questions[0], 1, "Changed")

        with request_waiting_for_go(
            lambda c: save(c, review.reviewer, review.id, item)
        ) as (future, go):
            # Removing a peer or refreshing a snapshot holds the cycle row exclusively and
            # deletes the assignment. The database deletes its answers with it.
            with row_locked(lock_cycle_exclusive(review.cycle.id)) as removing:
                go.set()
                assert_still_waiting(future, "the save")
                removing.execute(delete(Assignment).where(Assignment.id == review.id))
                removing.commit()
            res = future.result(timeout=10)

        assert res.status_code == 404
        assert error_code(res) == "ASSIGNMENT_NOT_FOUND"
        assert saved_answers(db, review) == {}


class TestAClosingCycleWaitsForWriters:
    def test_a_close_waits_for_a_save_in_flight(self, db, make_review, admin):
        review = make_review(status=DRAFT, answers=COMPLETE)

        with request_waiting_for_go(
            lambda c: c.post(
                f"/api/cycles/{review.cycle.id}/close", headers=bearer(admin)
            )
        ) as (future, go):
            # A save holds the cycle row shared until it commits.
            with row_locked(lock_cycle_shared(review.cycle.id)):
                go.set()
                assert_still_waiting(future, "the close")
            res = future.result(timeout=10)

        assert res.status_code == 200
        status = db.scalar(select(Cycle.status).where(Cycle.id == review.cycle.id))
        assert status == CycleStatus.closed

    def test_writers_do_not_wait_for_each_other_on_the_cycle(self, make_review):
        first = make_review(status=DRAFT, answers={0: (4, None)})
        second = make_review(cycle=first.cycle, status=DRAFT)
        item = answer_item(second.questions[0], 3)

        # Another reviewer is writing now. The cycle lock is shared, so this one goes on.
        with (
            request_waiting_for_go(
                lambda c: save(c, second.reviewer, second.id, item)
            ) as (future, go),
            row_locked(lock_cycle_shared(first.cycle.id)),
        ):
            go.set()
            res = future.result(timeout=QUICK)

        assert res.status_code == 200


class TestRequestsAtTheSameMoment:
    """Barrier tests: both orders are possible. The end state must be valid in both."""

    def test_two_saves_of_different_questions_keep_both(self, db, make_review):
        review = make_review(status=DRAFT)
        first, second, _ = review.questions

        responses = run_together(
            [
                lambda c: save(c, review.reviewer, review.id, answer_item(first, 4)),
                lambda c: save(c, review.reviewer, review.id, answer_item(second, 2)),
            ]
        )

        assert [r.status_code for r in responses] == [200, 200]
        assert saved_answers(db, review) == {first.id: (4, None), second.id: (2, None)}

    def test_two_saves_of_the_same_question_leave_one_whole_answer(
        self, db, make_review
    ):
        review = make_review(status=DRAFT)
        question = review.questions[0]

        responses = run_together(
            [
                lambda c: save(
                    c, review.reviewer, review.id, answer_item(question, 4, "One")
                ),
                lambda c: save(
                    c, review.reviewer, review.id, answer_item(question, 2, "Two")
                ),
            ]
        )

        assert [r.status_code for r in responses] == [200, 200]
        # The last write wins. Rating and comment come from the same request, never mixed.
        assert saved_answers(db, review)[question.id] in {(4, "One"), (2, "Two")}

    def test_many_reviewers_write_at_once(self, db, make_review):
        first = make_review(status=DRAFT)
        reviews = [first] + [
            make_review(cycle=first.cycle, status=DRAFT) for _ in range(5)
        ]

        responses = run_together(
            [
                lambda c, review=review: save(
                    c, review.reviewer, review.id, answer_item(review.questions[0], 3)
                )
                for review in reviews
            ]
        )

        assert [r.status_code for r in responses] == [200] * 6
        for review in reviews:
            assert saved_answers(db, review) == {review.questions[0].id: (3, None)}

    def test_two_submits_let_one_through(self, db, make_review):
        review = make_review(status=DRAFT, answers=COMPLETE)

        responses = run_together([lambda c: submit(c, review.reviewer, review.id)] * 2)

        assert sorted(r.status_code for r in responses) == [200, 409]
        loser = next(r for r in responses if r.status_code == 409)
        assert error_code(loser) == "ASSIGNMENT_SUBMITTED"
        stored = stored_assignment(db, review)
        assert stored.status == SUBMITTED
        assert stored.submitted_at is not None

    def test_a_save_and_a_submit(self, db, make_review):
        review = make_review(status=DRAFT, answers=COMPLETE)
        question = review.questions[0]

        responses = run_together(
            [
                lambda c: save(
                    c, review.reviewer, review.id, answer_item(question, 2, "Late")
                ),
                lambda c: submit(c, review.reviewer, review.id),
            ]
        )

        save_response, submit_response = responses
        # The review stays complete either way, so the submit always works.
        assert submit_response.status_code == 200
        assert stored_assignment(db, review).status == SUBMITTED
        stored = saved_answers(db, review)[question.id]
        if save_response.status_code == 200:
            # The save went first, so the submit locked what it saved.
            assert stored == (2, "Late")
        else:
            assert save_response.status_code == 409
            assert error_code(save_response) == "ASSIGNMENT_SUBMITTED"
            assert stored == (4, "Good")

    def test_a_save_and_a_close(self, db, make_review, admin):
        review = make_review(status=DRAFT, answers=COMPLETE)
        question = review.questions[0]

        responses = run_together(
            [
                lambda c: save(
                    c, review.reviewer, review.id, answer_item(question, 2, "Late")
                ),
                lambda c: c.post(
                    f"/api/cycles/{review.cycle.id}/close", headers=bearer(admin)
                ),
            ]
        )

        save_response, close_response = responses
        assert close_response.status_code == 200
        stored = saved_answers(db, review)[question.id]
        if save_response.status_code == 200:
            assert stored == (2, "Late")
        else:
            assert save_response.status_code == 409
            assert error_code(save_response) == "CYCLE_NOT_OPEN"
            assert stored == (4, "Good")

    def test_a_submit_and_a_close(self, db, make_review, admin):
        review = make_review(status=DRAFT, answers=COMPLETE)

        responses = run_together(
            [
                lambda c: submit(c, review.reviewer, review.id),
                lambda c: c.post(
                    f"/api/cycles/{review.cycle.id}/close", headers=bearer(admin)
                ),
            ]
        )

        submit_response, close_response = responses
        assert close_response.status_code == 200
        status = stored_assignment(db, review).status
        if submit_response.status_code == 200:
            assert status == SUBMITTED
        else:
            assert submit_response.status_code == 409
            assert error_code(submit_response) == "CYCLE_NOT_OPEN"
            assert status == DRAFT

    def test_a_save_and_a_peer_removal(self, db, make_review, admin):
        review = make_review(ReviewType.peer, DRAFT, answers=COMPLETE)
        question = review.questions[0]
        remove = (
            f"/api/cycles/{review.cycle.id}/participants/{review.reviewee.id}"
            f"/peers/{review.reviewer.id}"
        )

        responses = run_together(
            [
                lambda c: save(
                    c, review.reviewer, review.id, answer_item(question, 2, "Late")
                ),
                lambda c: c.delete(remove, headers=bearer(admin)),
            ]
        )

        save_response, remove_response = responses
        assert remove_response.status_code == 200
        if save_response.status_code != 200:
            assert save_response.status_code == 404
            assert error_code(save_response) == "ASSIGNMENT_NOT_FOUND"
        # Either order ends with no review and no answers left behind.
        assert (
            db.scalar(select(Assignment.id).where(Assignment.id == review.id)) is None
        )
        assert saved_answers(db, review) == {}
