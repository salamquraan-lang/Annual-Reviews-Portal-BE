"""What a review form and a saved draft look like in a response (REV-1, REV-2, REV-3)."""

from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    field_validator,
)

from app.models import AssignmentStatus, QuestionKind, ReviewType
from app.schemas.departments import UtcDateTime
from app.schemas.my_work import CycleBrief
from app.schemas.participants import UserRef
from app.schemas.question_bank import BodyId, CriterionRef, clean_text, is_blank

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


# ------------------------------------------------------------- requests

# A save is partial, so a reviewer with a bigger template saves in several requests.
# The cap only stops an oversized body.
MAX_ANSWERS = 200
MAX_COMMENT = 2000


def _check_comment(value: str | None) -> str | None:
    if value is None:
        return None
    value = clean_text(value, keep="\n\t").strip()
    if len(value) > MAX_COMMENT:
        raise ValueError(f"Comment must be at most {MAX_COMMENT} characters.")
    # A comment with nothing visible in it is no comment.
    return None if is_blank(value) else value


# W5: a rating is a whole number from 1 to 5. A number inside a string is refused.
Rating = Annotated[StrictInt, Field(ge=1, le=5)]
Comment = Annotated[str | None, AfterValidator(_check_comment)]


class AnswerItem(BaseModel):
    """One item of the body of REV-2.

    It replaces the saved answer of its question as a whole (W12). Both fields must be sent. A
    field that is not wanted is sent as null, so nothing is cleared by leaving a field out.
    Null in both deletes the saved answer.
    """

    model_config = ConfigDict(extra="forbid")

    question_id: BodyId = Field(alias="questionId")
    rating: Rating | None
    comment: Comment


class SaveAnswers(BaseModel):
    """Body of REV-2."""

    model_config = ConfigDict(extra="forbid")

    answers: Annotated[list[AnswerItem], Field(min_length=1, max_length=MAX_ANSWERS)]

    @field_validator("answers")
    @classmethod
    def _no_repeats(cls, items: list[AnswerItem]) -> list[AnswerItem]:
        ids = [item.question_id for item in items]
        if len(set(ids)) != len(ids):
            raise ValueError("A question may appear only once.")
        return items
