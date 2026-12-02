"""One builder for the review tests: a cycle with its templates, two people, an assignment, answers.

The rows are written straight into the database. Opening a cycle through the API is covered by its
own tests, so these tests start from the state that opening leaves behind.
"""

from dataclasses import dataclass
from datetime import date, datetime
from itertools import count

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.models import (
    Answer,
    Assignment,
    AssignmentStatus,
    Criterion,
    Cycle,
    CycleParticipant,
    CycleStatus,
    CycleType,
    Question,
    QuestionKind,
    ReviewType,
    Template,
    TemplateQuestion,
    User,
    utcnow,
)
from app.services import templates as template_service


@dataclass(frozen=True)
class Q:
    """One question of a template, in the order it should have there."""

    criterion: str
    text: str
    kind: QuestionKind = QuestionKind.rating
    archived: bool = False


DEFAULT_QUESTIONS = (
    Q("Communication", "Explains ideas clearly."),
    Q("Communication", "Listens to others."),
    Q("Teamwork", "Anything else?", QuestionKind.text),
)


@dataclass
class Review:
    cycle: Cycle
    assignment: Assignment
    reviewer: User
    reviewee: User
    template: Template
    # In template order. The first one has index 0 in the `answers` argument of the factory.
    questions: list[Question]

    @property
    def id(self) -> int:
        return self.assignment.id


def _add_questions(db: Session, template: Template, spec: tuple[Q, ...]) -> None:
    criteria: dict[str, Criterion] = {}
    for position, item in enumerate(spec, start=1):
        if item.criterion not in criteria:
            criterion = Criterion(
                name=item.criterion, name_key=item.criterion.lower().replace(" ", "")
            )
            db.add(criterion)
            db.flush()
            criteria[item.criterion] = criterion
        question = Question(
            criterion_id=criteria[item.criterion].id,
            text=item.text,
            kind=item.kind,
            archived_at=utcnow() if item.archived else None,
        )
        db.add(question)
        db.flush()
        # Rating questions carry a weight, so a form that leaks it shows up in the tests.
        weight = 1 if item.kind == QuestionKind.rating else None
        db.add(
            TemplateQuestion(
                template_id=template.id,
                question_id=question.id,
                position=position,
                weight=weight,
            )
        )
    db.flush()


def _template_questions(db: Session, template: Template) -> list[Question]:
    links = db.scalars(
        select(TemplateQuestion)
        .where(TemplateQuestion.template_id == template.id)
        .order_by(TemplateQuestion.position)
    ).all()
    return [link.question for link in links]


@pytest.fixture
def make_review(db: Session, make_user, make_department):
    """Build one assignment. Call it again with `cycle=` to add more reviews to the same cycle.

    The defaults give a peer review in an open cycle that ends on 2026-12-31, with two new people.
    `answers` maps the index of a question to (rating, comment).
    """
    numbers = count(1)
    department = make_department("Review staff")

    def new_user(role: str) -> User:
        number = next(numbers)
        return make_user(
            name=f"{role} {number}", email=f"{role.lower()}{number}@example.test"
        )

    def join(cycle: Cycle, user: User) -> None:
        if db.get(CycleParticipant, (cycle.id, user.id)) is None:
            db.add(
                CycleParticipant(
                    cycle_id=cycle.id,
                    user_id=user.id,
                    department_id=department.id,
                    manager_id=None,
                )
            )
            db.flush()

    def factory(
        review_type: ReviewType = ReviewType.peer,
        status: AssignmentStatus = AssignmentStatus.pending,
        *,
        cycle: Cycle | None = None,
        cycle_status: CycleStatus = CycleStatus.open,
        end_date: date = date(2026, 12, 31),
        reviewer: User | None = None,
        reviewee: User | None = None,
        questions: tuple[Q, ...] = DEFAULT_QUESTIONS,
        answers: dict[int, tuple[int | None, str | None]] | None = None,
        submitted_at: datetime | None = None,
    ) -> Review:
        if cycle is None:
            cycle = Cycle(
                name="Annual 2026",
                type=CycleType.annual,
                year=2026,
                start_date=date(2026, 1, 1),
                end_date=end_date,
                status=cycle_status,
            )
            db.add(cycle)
            db.flush()
            template_service.create_default_templates(db, cycle)
            db.flush()
        template = db.scalars(
            select(Template).where(
                Template.cycle_id == cycle.id, Template.review_type == review_type
            )
        ).one()
        if not _template_questions(db, template):
            _add_questions(db, template, questions)
        template_questions = _template_questions(db, template)

        reviewer = reviewer or new_user("Reviewer")
        reviewee = (
            reviewer
            if review_type == ReviewType.self_
            else (reviewee or new_user("Reviewee"))
        )
        join(cycle, reviewer)
        join(cycle, reviewee)

        assignment = Assignment(
            cycle_id=cycle.id,
            reviewer_id=reviewer.id,
            reviewee_id=reviewee.id,
            review_type=review_type,
            status=status,
            submitted_at=(submitted_at or utcnow())
            if status == AssignmentStatus.submitted
            else None,
        )
        db.add(assignment)
        db.flush()
        for index, (rating, comment) in (answers or {}).items():
            db.add(
                Answer(
                    assignment_id=assignment.id,
                    question_id=template_questions[index].id,
                    rating=rating,
                    comment=comment,
                )
            )
        db.commit()
        return Review(
            cycle, assignment, reviewer, reviewee, template, template_questions
        )

    return factory


@pytest.fixture(autouse=True)
def today(monkeypatch):
    """Fix the day, so no test depends on the date it runs. The test can move it."""

    def set_today(value: date) -> None:
        monkeypatch.setattr(clock, "today", lambda: value)

    set_today(date(2026, 6, 15))
    return set_today


def answer_item(
    question: Question, rating: int | None = None, comment: str | None = None
) -> dict:
    """One item of the body of a save."""
    return {"questionId": question.id, "rating": rating, "comment": comment}


def saved_answers(
    db: Session, review: Review
) -> dict[int, tuple[int | None, str | None]]:
    """What is stored for the review: question id -> (rating, comment).

    It reads plain columns, so the test session's own cache cannot hide a change made by a
    request.
    """
    rows = db.execute(
        select(Answer.question_id, Answer.rating, Answer.comment).where(
            Answer.assignment_id == review.id
        )
    ).all()
    return {row.question_id: (row.rating, row.comment) for row in rows}


def stored_assignment(db: Session, review: Review):
    """The stored status and submitted_at of the review, as plain columns."""
    return db.execute(
        select(Assignment.status, Assignment.submitted_at).where(
            Assignment.id == review.id
        )
    ).one()
