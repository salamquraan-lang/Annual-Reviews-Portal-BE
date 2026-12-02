"""Reading a review form (REV-1). Saving and submitting are added in the next slices."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    Answer,
    Assignment,
    AssignmentStatus,
    Criterion,
    Cycle,
    CycleStatus,
    Question,
    Template,
    User,
)
from app.services import assignments, cycles, templates

ASSIGNMENT_NOT_FOUND = "ASSIGNMENT_NOT_FOUND"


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


# ---------------------------------------------------------------- helpers


def _not_found() -> AppError:
    return AppError(404, ASSIGNMENT_NOT_FOUND, "Assignment not found.")


def _can_read(db: Session, caller: User, assignment: Assignment, cycle: Cycle) -> bool:
    """The access table of the plan (section 7.1). Only the reviewer reads for now.

    The manager and admin branches come in step 16. They are why `db` and `cycle` are here.
    """
    return assignment.reviewer_id == caller.id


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
