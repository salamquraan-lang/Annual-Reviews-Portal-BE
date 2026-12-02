from typing import Annotated

from fastapi import APIRouter, Path, Response

from app.dependencies import CurrentUser, DbSession
from app.schemas.my_work import CycleBrief
from app.schemas.participants import UserRef
from app.schemas.question_bank import MAX_ID, CriterionRef
from app.schemas.reviews import (
    ReviewAnswerOut,
    ReviewAssignmentOut,
    ReviewFormOut,
    ReviewQuestionOut,
    ReviewSectionOut,
    ReviewTemplateOut,
)
from app.services import reviews

# Any signed-in role passes (CurrentUser). The relationship to the review decides the rest.
router = APIRouter(prefix="/api/assignments")

AssignmentId = Annotated[int, Path(ge=1, le=MAX_ID)]


def _form_out(form: reviews.ReviewForm) -> ReviewFormOut:
    assignment, cycle = form.assignment, form.cycle
    return ReviewFormOut(
        assignment=ReviewAssignmentOut(
            id=assignment.id,
            review_type=assignment.review_type,
            status=assignment.status,
            submitted_at=assignment.submitted_at,
            editable=form.editable,
            overdue=form.overdue,
        ),
        cycle=CycleBrief(
            id=cycle.id,
            name=cycle.name,
            status=cycle.status,
            end_date=cycle.end_date,
        ),
        reviewee=UserRef(id=form.reviewee.id, name=form.reviewee.name),
        reviewer=(
            None
            if form.reviewer is None
            else UserRef(id=form.reviewer.id, name=form.reviewer.name)
        ),
        template=ReviewTemplateOut(name=form.template.name),
        sections=[
            ReviewSectionOut(
                criterion=CriterionRef(
                    id=section.criterion.id, name=section.criterion.name
                ),
                questions=[
                    ReviewQuestionOut(
                        id=item.question.id,
                        text=item.question.text,
                        kind=item.question.kind,
                        answer=(
                            None
                            if item.answer is None
                            else ReviewAnswerOut(
                                rating=item.answer.rating, comment=item.answer.comment
                            )
                        ),
                    )
                    for item in section.questions
                ],
            )
            for section in form.sections
        ],
    )


@router.get("/{assignment_id}")
def get_review(
    db: DbSession, user: CurrentUser, response: Response, assignment_id: AssignmentId
) -> ReviewFormOut:
    # The form holds a draft that only its reviewer may read, so no cache keeps a copy.
    response.headers["Cache-Control"] = "no-store"
    return _form_out(reviews.get_form(db, user, assignment_id))
