from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PlainSerializer, StrictInt, model_validator

from app.models import ReviewType, ScoreGroup
from app.schemas.departments import UtcDateTime
from app.schemas.participants import DepartmentRef, QueryId, UserRef
from app.schemas.question_bank import CriterionRef, CycleRef, clean_text, is_blank
from app.sorting import ResultSort, SortDir

CENT = Decimal("0.01")

# Scores are exact decimals inside the app and plain JSON numbers outside.
Number = Annotated[Decimal, PlainSerializer(float, return_type=float)]


def to_cents(value: float) -> Decimal:
    """A JSON number with at most 2 decimal places, as an exact decimal."""
    number = Decimal(str(value))
    if number != number.quantize(CENT):
        raise ValueError("Use at most 2 decimal places.")
    return number.quantize(CENT)


def _check_reason(value: str) -> str:
    value = clean_text(value, keep="\n\t").strip()
    if is_blank(value):
        raise ValueError("A reason is required.")
    if len(value) > 500:
        raise ValueError("Reason must be at most 500 characters.")
    return value


# 1.00 to 5.00, at most 2 decimals. A number, never a number inside a string.
ScoreIn = Annotated[float, Field(strict=True, ge=1, le=5, allow_inf_nan=False), AfterValidator(to_cents)]
# Raises and bonuses are whole shekel amounts (RW1), sized to Palestinian IT pay.
# A raise is added to the monthly salary; a bonus is paid once.
MAX_RAISE = 3_000
MAX_BONUS = 20_000
RaiseIn = Annotated[StrictInt, Field(ge=0, le=MAX_RAISE)]
BonusIn = Annotated[StrictInt, Field(ge=0, le=MAX_BONUS)]
Reason = Annotated[str, AfterValidator(_check_reason)]
# S7: a whole number from 0 to 100.
WeightIn = Annotated[StrictInt, Field(ge=0, le=100)]


# ------------------------------------------------------------------ weights


class GroupWeights(BaseModel):
    """The weight of each review type in one group."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    self_: WeightIn = Field(alias="self")
    manager: WeightIn
    peer: WeightIn
    upward: WeightIn

    def as_dict(self) -> dict[ReviewType, int]:
        return {
            ReviewType.self_: self.self_,
            ReviewType.manager: self.manager,
            ReviewType.peer: self.peer,
            ReviewType.upward: self.upward,
        }

    @classmethod
    def of(cls, values: dict[ReviewType, int]) -> "GroupWeights":
        return cls(
            self_=values[ReviewType.self_],
            manager=values[ReviewType.manager],
            peer=values[ReviewType.peer],
            upward=values[ReviewType.upward],
        )


class ScoreWeightsBody(BaseModel):
    """Body of SCR-2. All eight weights are sent together."""

    model_config = ConfigDict(extra="forbid")

    without_reports: GroupWeights = Field(alias="withoutReports")
    managers: GroupWeights

    @model_validator(mode="after")
    def _check_totals(self) -> "ScoreWeightsBody":
        # S7: each group adds up to 100, and people without reports have no upward weight.
        for name, group in (("withoutReports", self.without_reports), ("managers", self.managers)):
            total = sum(group.as_dict().values())
            if total != 100:
                raise ValueError(f"The {name} weights add up to {total}. They must add up to 100.")
        if self.without_reports.upward != 0:
            raise ValueError("The upward weight must be 0 for people without reports.")
        return self

    def as_weights(self) -> dict[ScoreGroup, dict[ReviewType, int]]:
        return {
            ScoreGroup.without_reports: self.without_reports.as_dict(),
            ScoreGroup.managers: self.managers.as_dict(),
        }


class ScoreWeightsOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    cycle_id: int = Field(serialization_alias="cycleId")
    # True while the cycle is a draft or open (S9).
    editable: bool
    without_reports: GroupWeights = Field(serialization_alias="withoutReports")
    managers: GroupWeights


# ------------------------------------------------------------------ results


class ResultListQuery(BaseModel):
    """Query string of SCR-4. The filters combine with AND."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    # The department and manager in the cycle's snapshot.
    department_id: QueryId | None = Field(default=None, alias="departmentId")
    manager_id: QueryId | None = Field(default=None, alias="managerId")
    adjusted: bool | None = None
    has_result: bool | None = Field(default=None, alias="hasResult")
    page: int = Field(default=1, ge=1, le=1_000_000)
    page_size: int = Field(default=20, ge=1, le=100, alias="pageSize")
    # Without sortBy the list keeps its usual order (by name).
    sort_by: ResultSort | None = Field(default=None, alias="sortBy")
    sort_dir: SortDir = Field(default=SortDir.asc, alias="sortDir")


class ResultListItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    user: UserRef
    department: DepartmentRef
    manager: UserRef | None
    # Null when the person has no result (S5).
    group: ScoreGroup | None
    final_score: Number | None = Field(serialization_alias="finalScore")
    calculated_score: Number | None = Field(serialization_alias="calculatedScore")
    adjusted: bool
    review_types_included: int = Field(serialization_alias="reviewTypesIncluded")


class ResultListResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    items: list[ResultListItem]
    page: int
    page_size: int = Field(serialization_alias="pageSize")
    total: int


class TypeScoreOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    review_type: ReviewType = Field(serialization_alias="reviewType")
    weight: int
    # Null when there are too few responses (S2).
    score: Number | None
    responses: int
    # Counted in the final score: it has a score and a weight above 0.
    included: bool


class CriterionScoreOut(BaseModel):
    criterion: CriterionRef
    score: Number


class AdjustmentOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    score: Number
    reason: str
    adjusted_by: UserRef = Field(serialization_alias="adjustedBy")
    adjusted_at: UtcDateTime = Field(serialization_alias="adjustedAt")


class ResultDetailOut(BaseModel):
    """SCR-5: the admin's view, with response counts and the adjustment."""

    model_config = ConfigDict(populate_by_name=True)

    cycle: CycleRef
    user: UserRef
    department: DepartmentRef
    manager: UserRef | None
    group: ScoreGroup
    # Null when the person has no result (S5).
    final_score: Number | None = Field(serialization_alias="finalScore")
    calculated_score: Number | None = Field(serialization_alias="calculatedScore")
    adjustment: AdjustmentOut | None
    review_types: list[TypeScoreOut] = Field(serialization_alias="reviewTypes")
    criteria: list[CriterionScoreOut]


class ResultAdjustBody(BaseModel):
    """Body of SCR-6."""

    model_config = ConfigDict(extra="forbid")

    score: ScoreIn
    reason: Reason


# ------------------------------------------------ employee and manager views


class VisibleTypeScore(BaseModel):
    """A review type's score as an employee or manager sees it: only types with a score (S12)."""

    model_config = ConfigDict(populate_by_name=True)

    review_type: ReviewType = Field(serialization_alias="reviewType")
    weight: int
    score: Number


class QuestionRef(BaseModel):
    id: int
    text: str


class CommentOut(BaseModel):
    """A comment without its author (S12)."""

    model_config = ConfigDict(populate_by_name=True)

    review_type: ReviewType = Field(serialization_alias="reviewType")
    criterion: CriterionRef
    question: QuestionRef
    comment: str


class RewardOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    raise_amount: int = Field(serialization_alias="raiseAmount")
    bonus_amount: int = Field(serialization_alias="bonusAmount")


class MyResultOut(BaseModel):
    """SCR-7 and RWD-12."""

    model_config = ConfigDict(populate_by_name=True)

    cycle: CycleRef
    final_score: Number = Field(serialization_alias="finalScore")
    review_types: list[VisibleTypeScore] = Field(serialization_alias="reviewTypes")
    criteria: list[CriterionScoreOut]
    comments: list[CommentOut]
    # Null unless the reward proposal was approved.
    reward: RewardOut | None


class MyResultListItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    cycle: CycleRef
    year: int
    final_score: Number = Field(serialization_alias="finalScore")
    reward: RewardOut | None


class MyResultListResponse(BaseModel):
    items: list[MyResultListItem]


class TeamResultItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    user: UserRef
    # Null when the person has no result (S5).
    final_score: Number | None = Field(serialization_alias="finalScore")


class TeamResultListResponse(BaseModel):
    items: list[TeamResultItem]


class TeamResultOut(BaseModel):
    """SCR-10: a direct report's result, without comments."""

    model_config = ConfigDict(populate_by_name=True)

    cycle: CycleRef
    user: UserRef
    final_score: Number | None = Field(serialization_alias="finalScore")
    review_types: list[VisibleTypeScore] = Field(serialization_alias="reviewTypes")
    criteria: list[CriterionScoreOut]
