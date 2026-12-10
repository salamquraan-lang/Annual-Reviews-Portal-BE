"""Reading, saving and submitting a review (REV-1 to REV-3)."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    Answer,
    Assignment,
    AssignmentStatus,
    AuditAction,
    AuditTable,
    Criterion,
    Cycle,
    CycleParticipant,
    CycleStatus,
    Question,
    QuestionKind,
    ReviewType,
    Role,
    Template,
    TemplateQuestion,
    User,
    utcnow,
)
from app.services import assignments, audit, cycles, templates

ASSIGNMENT_NOT_FOUND = "ASSIGNMENT_NOT_FOUND"
ASSIGNMENT_SUBMITTED = "ASSIGNMENT_SUBMITTED"
REVIEW_INCOMPLETE = "REVIEW_INCOMPLETE"
QUESTION_NOT_IN_REVIEW = "QUESTION_NOT_IN_REVIEW"
RATING_NOT_ALLOWED = "RATING_NOT_ALLOWED"


@dataclass
class FormQuestion:
    question: Question
    # None when nothing is saved for this question.
    answer: Answer | None


@dataclass
class FormSection:
    criterion: Criterion
    questions: list[FormQuestion]


@dataclass
class ReviewForm:
    assignment: Assignment
    cycle: Cycle
    reviewee: User
    # None when the caller is the reviewer. The author for anyone else (REV-6, REV-7).
    reviewer: User | None
    template: Template
    sections: list[FormSection]
    editable: bool
    overdue: bool


@dataclass
class AnswerInput:
    """One answer sent to a save, and the same answer echoed back as it is stored."""

    question_id: int
    rating: int | None
    comment: str | None


@dataclass
class SaveResult:
    assignment: Assignment
    editable: bool
    overdue: bool
    # One per item sent, in the order sent. A cleared answer has both values None.
    answers: list[AnswerInput]


# ---------------------------------------------------------------- helpers


def _not_found() -> AppError:
    return AppError(404, ASSIGNMENT_NOT_FOUND, "Assignment not found.")


def _is_snapshot_manager(
    db: Session, caller: User, assignment: Assignment, cycle: Cycle
) -> bool:
    """V2: the manager is the one the reviewee had when the cycle opened, not the live one."""
    manager_id = db.scalar(
        select(CycleParticipant.manager_id).where(
            CycleParticipant.cycle_id == cycle.id,
            CycleParticipant.user_id == assignment.reviewee_id,
        )
    )
    return manager_id == caller.id


def _can_read(db: Session, caller: User, assignment: Assignment, cycle: Cycle) -> bool:
    """The access table of the plan (section 7.1). Every False becomes the same 404 (V7)."""
    # The reviewer reads their own review in any status and any cycle status. This includes
    # the super admin, who takes part like everyone else.
    if assignment.reviewer_id == caller.id:
        return True
    # W9, VIS-5: a draft or a pending review is read by its reviewer only.
    if assignment.status != AssignmentStatus.submitted:
        return False
    # P11, V4: the person a review is about never reads it. This holds for an admin too.
    if assignment.reviewee_id == caller.id:
        return False
    # D6: the super admin reads their own reviews only.
    if caller.role == Role.super_admin:
        return False
    # REV-7: an admin reads any submitted review about someone else.
    if caller.role == Role.admin:
        return True
    # REV-5, REV-6: a manager reads the self review and the peer reviews about a report.
    # The manager and the upward reviews are left out, so a report cannot be identified.
    if assignment.review_type in (ReviewType.self_, ReviewType.peer):
        return _is_snapshot_manager(db, caller, assignment, cycle)
    return False


def _editable(caller: User, assignment: Assignment, cycle: Cycle) -> bool:
    """W1, W2: the reviewer, while the cycle is open and the review is not submitted."""
    return (
        assignment.reviewer_id == caller.id
        and cycle.status == CycleStatus.open
        and assignment.status != AssignmentStatus.submitted
    )


def _user(db: Session, user_id: int) -> User:
    return db.execute(select(User).where(User.id == user_id)).scalar_one()


def _template_detail(db: Session, assignment: Assignment) -> templates.TemplateDetail:
    """R1: an assignment has no template_id. Its template is the row with the same cycle and type.

    The foreign key `assignments_template_fkey` guarantees the row exists, so a miss is a bug
    and gives a 500, not a 404.
    """
    template_id = db.execute(
        select(Template.id).where(
            Template.cycle_id == assignment.cycle_id,
            Template.review_type == assignment.review_type,
        )
    ).scalar_one()
    return templates.get_template(db, template_id)


def _build_form(
    db: Session, caller: User, assignment: Assignment, cycle: Cycle
) -> ReviewForm:
    detail = _template_detail(db, assignment)
    saved = {
        answer.question_id: answer
        for answer in db.scalars(
            select(Answer).where(Answer.assignment_id == assignment.id)
        )
    }
    sections = [
        FormSection(
            criterion=section.criterion,
            questions=[
                FormQuestion(link.question, saved.get(link.question_id))
                for link in section.links
            ],
        )
        for section in detail.sections
    ]
    is_reviewer = assignment.reviewer_id == caller.id
    return ReviewForm(
        assignment=assignment,
        cycle=cycle,
        reviewee=_user(db, assignment.reviewee_id),
        reviewer=None if is_reviewer else _user(db, assignment.reviewer_id),
        template=detail.template,
        sections=sections,
        editable=_editable(caller, assignment, cycle),
        overdue=assignments.is_overdue(cycle, assignment.status),
    )


# ------------------------------------------------------------------ reads


def get_form(db: Session, caller: User, assignment_id: int) -> ReviewForm:
    """REV-1. Every refusal is the same 404, so it reveals nothing (V7)."""
    assignment = db.get(Assignment, assignment_id)
    if assignment is None:
        raise _not_found()
    cycle = cycles.get_cycle(db, assignment.cycle_id)
    if not _can_read(db, caller, assignment, cycle):
        raise _not_found()
    return _build_form(db, caller, assignment, cycle)


# ----------------------------------------------------------------- writes
# Lock order (D5): the cycle row shared, then the assignment row exclusive. Cluster 7 writes take
# the cycle row exclusive, so they wait for every review that is being written, and new reviews
# wait for them. Two requests on one assignment run one after the other, so the last write wins.


def _lock_for_write(
    db: Session, caller: User, assignment_id: int
) -> tuple[Assignment, Cycle]:
    """Steps 2 to 6 of a save and of a submit. Returns the locked assignment and its cycle."""
    # W1: only the reviewer writes. Everyone else gets the same 404 as a missing id (V7).
    assignment = db.scalar(
        select(Assignment).where(
            Assignment.id == assignment_id, Assignment.reviewer_id == caller.id
        )
    )
    if assignment is None:
        raise _not_found()
    # An assignment never changes cycle, so reading it before the lock is safe.
    cycle = cycles.lock_cycle_shared(db, assignment.cycle_id)
    # W2: while the cycle is open. A closed cycle that is reopened lets the review go on.
    cycles.require_open(cycle)
    assignment = db.scalar(
        select(Assignment)
        .where(Assignment.id == assignment_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if assignment is None:
        raise _not_found()
    # W8: a submitted review is locked for good.
    if assignment.status == AssignmentStatus.submitted:
        raise AppError(409, ASSIGNMENT_SUBMITTED, "This review is already submitted.")
    return assignment, cycle


def _questions_of(db: Session, assignment: Assignment) -> dict[int, Question]:
    """The questions of the assignment's template, archived ones too (W4, R1)."""
    questions = db.scalars(
        select(Question)
        .join(TemplateQuestion, TemplateQuestion.question_id == Question.id)
        .join(Template, Template.id == TemplateQuestion.template_id)
        .where(
            Template.cycle_id == assignment.cycle_id,
            Template.review_type == assignment.review_type,
        )
    ).all()
    return {question.id: question for question in questions}


def _check_items(items: list[AnswerInput], questions: dict[int, Question]) -> None:
    """W4 and W5. Every wrong item is listed, so the client can show all of them at once."""
    unknown = [
        index for index, item in enumerate(items) if item.question_id not in questions
    ]
    if unknown:
        raise AppError(
            400,
            QUESTION_NOT_IN_REVIEW,
            "Some questions are not part of this review.",
            details=[
                {
                    "field": f"answers.{index}.questionId",
                    "message": "This question is not part of this review.",
                }
                for index in unknown
            ],
        )
    rated_text = [
        index
        for index, item in enumerate(items)
        if item.rating is not None
        and questions[item.question_id].kind != QuestionKind.rating
    ]
    if rated_text:
        raise AppError(
            400,
            RATING_NOT_ALLOWED,
            "A text question takes a comment only.",
            details=[
                {
                    "field": f"answers.{index}.rating",
                    "message": "A text question takes no rating.",
                }
                for index in rated_text
            ],
        )


def _has_answers(db: Session, assignment_id: int) -> bool:
    return (
        db.scalar(
            select(
                select(Answer.question_id)
                .where(Answer.assignment_id == assignment_id)
                .exists()
            )
        )
        is True
    )


def save_answers(
    db: Session, caller: User, assignment_id: int, items: list[AnswerInput]
) -> SaveResult:
    """REV-2. Each item replaces the saved answer of its question as a whole (W12)."""
    assignment, cycle = _lock_for_write(db, caller, assignment_id)
    _check_items(items, _questions_of(db, assignment))

    # The assignment row is locked, so nobody else writes these rows until the commit (D5).
    saved = {
        answer.question_id: answer
        for answer in db.scalars(
            select(Answer)
            .where(
                Answer.assignment_id == assignment.id,
                Answer.question_id.in_([item.question_id for item in items]),
            )
            .execution_options(populate_existing=True)
        )
    }
    for item in items:
        row = saved.get(item.question_id)
        empty = item.rating is None and item.comment is None
        if row is None:
            # D7-1: a row exists only while it holds a rating or a comment.
            if not empty:
                db.add(
                    Answer(
                        assignment_id=assignment.id,
                        question_id=item.question_id,
                        rating=item.rating,
                        comment=item.comment,
                    )
                )
        elif empty:
            db.delete(row)
        else:
            row.rating = item.rating
            row.comment = item.comment
    db.flush()

    # W3: pending becomes draft once a row exists. It never goes back, even at zero rows.
    if assignment.status == AssignmentStatus.pending and _has_answers(
        db, assignment.id
    ):
        assignment.status = AssignmentStatus.draft
    db.commit()
    return SaveResult(
        assignment=assignment,
        editable=_editable(caller, assignment, cycle),
        overdue=assignments.is_overdue(cycle, assignment.status),
        answers=items,
    )


def submit(db: Session, caller: User, assignment_id: int) -> ReviewForm:
    """REV-3. Every rating question of the template needs a rating (W7), archived ones too."""
    assignment, cycle = _lock_for_write(db, caller, assignment_id)
    required = {
        question_id
        for question_id, question in _questions_of(db, assignment).items()
        if question.kind == QuestionKind.rating
    }
    rated = set(
        db.scalars(
            select(Answer.question_id).where(
                Answer.assignment_id == assignment.id, Answer.rating.is_not(None)
            )
        )
    )
    missing = sorted(required - rated)
    if missing:
        raise AppError(
            409,
            REVIEW_INCOMPLETE,
            "Every rating question needs a rating before the review is submitted.",
            details={"missingQuestionIds": missing},
        )

    # W8, W11: no end-date check. The review is overdue, not refused.
    previous = assignment.status
    assignment.status = AssignmentStatus.submitted
    assignment.submitted_at = utcnow()
    # L4: a submit is logged, a draft save is not (L5). The row holds the status and a
    # count, never an answer (L6). It names the reviewer, so the reviewee cannot read it (D10).
    audit.record(
        db,
        actor_id=caller.id,
        table=AuditTable.assignments,
        record=assignment.id,
        action=AuditAction.submit,
        old={"status": previous},
        new={"status": AssignmentStatus.submitted, "ratedQuestionCount": len(rated)},
        hidden_from=(assignment.reviewee_id,),
    )
    db.commit()
    return _build_form(db, caller, assignment, cycle)
