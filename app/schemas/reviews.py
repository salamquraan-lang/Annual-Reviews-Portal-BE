"""What a review form and a saved draft look like in a response (REV-1, REV-2, REV-3)."""

from pydantic import BaseModel, ConfigDict, Field

from app.models import AssignmentStatus, QuestionKind, ReviewType
from app.schemas.departments import UtcDateTime
from app.schemas.my_work import CycleBrief
from app.schemas.participants import UserRef
from app.schemas.question_bank import CriterionRef

# ------------------------------------------------------------ the form


class ReviewAssignmentOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    review_type: ReviewType = Field(serialization_alias="reviewType")
    status: AssignmentStatus
    # Null unless the status is submitted.
    submitted_at: UtcDateTime | None = Field(serialization_alias="submittedAt")
    # True only for the reviewer, while the cycle is open and the review is not submitted (W2).
    editable: bool
    # True only while the cycle is open, its end date has passed and the review is not submitted (W11).
    overdue: bool


class ReviewTemplateOut(BaseModel):
    name: str


class ReviewAnswerOut(BaseModel):
    rating: int | None
    comment: str | None


class ReviewQuestionOut(BaseModel):
    id: int
    text: str
    kind: QuestionKind
    # Null when nothing is saved for this question. There is no weight here (D2).
    answer: ReviewAnswerOut | None


class ReviewSectionOut(BaseModel):
    criterion: CriterionRef
    questions: list[ReviewQuestionOut]


class ReviewFormOut(BaseModel):
    assignment: ReviewAssignmentOut
    cycle: CycleBrief
    reviewee: UserRef
    # Null when the caller is the reviewer. The author for a manager or an admin (REV-6, REV-7).
    reviewer: UserRef | None
    template: ReviewTemplateOut
    # Template order. Every question of the template appears, archived ones too (D2).
    sections: list[ReviewSectionOut]


# ----------------------------------------------------------- a saved draft


class SavedAssignmentOut(BaseModel):
    """The state of the review after a save. The client does not redraw the form from it."""

    id: int
    status: AssignmentStatus
    editable: bool
    overdue: bool


class SavedAnswerOut(BaseModel):
    """One answer as it is stored. A cleared answer has both fields null."""

    model_config = ConfigDict(populate_by_name=True)

    question_id: int = Field(serialization_alias="questionId")
    rating: int | None
    comment: str | None


class SaveAnswersResponse(BaseModel):
    assignment: SavedAssignmentOut
    # An echo of each item sent, in the order sent.
    answers: list[SavedAnswerOut]
