# app/schemas/participants.py
from datetime import date
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.models import AssignmentStatus, ReviewType
from app.schemas.departments import UtcDateTime
from app.schemas.question_bank import MAX_ID, BodyId

# Query strings are text, so ids here are not strict integers.
QueryId = Annotated[int, Field(ge=1, le=MAX_ID)]


def _check_search(value: str) -> str:
    value = value.strip()
    if len(value) > 100:
        raise ValueError("Search must be at most 100 characters.")
    return value


SearchText = Annotated[str, AfterValidator(_check_search)]


# ---------------------------------------------------------------- queries


class ParticipantListQuery(BaseModel):
    """Query string of PART-2."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    department_id: QueryId | None = Field(default=None, alias="departmentId")
    manager_id: QueryId | None = Field(default=None, alias="managerId")
    search: SearchText | None = None
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100, alias="pageSize")


# The reasons of PART-6, plus the filter value for people who qualify now and can be added.
NotInCycleReason = Literal[
    "USER_TOO_NEW",
    "USER_WITHOUT_DEPARTMENT",
    "USER_WITHOUT_MANAGER",
    "MANAGER_NOT_ACTIVE",
]


class NotInCycleQuery(BaseModel):
    """Query string of PART-6."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    reason: NotInCycleReason | Literal["READY_TO_ADD"] | None = None
    department_id: QueryId | None = Field(default=None, alias="departmentId")
    search: SearchText | None = None
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100, alias="pageSize")


class AssignmentListQuery(BaseModel):
    """Query string of ASG-8. The filters combine with AND."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    review_type: ReviewType | None = Field(default=None, alias="reviewType")
    status: AssignmentStatus | None = None
    reviewer_id: QueryId | None = Field(default=None, alias="reviewerId")
    reviewee_id: QueryId | None = Field(default=None, alias="revieweeId")
    # Matches the person as reviewer or as reviewee.
    user_id: QueryId | None = Field(default=None, alias="userId")
    # The reviewer's department as it was when the cycle opened.
    department_id: QueryId | None = Field(default=None, alias="departmentId")
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100, alias="pageSize")


# ------------------------------------------------------------------ body


class ParticipantAdd(BaseModel):
    """The user to add to the open cycle."""

    model_config = ConfigDict(extra="forbid")

    user_id: BodyId = Field(alias="userId")


# ----------------------------------------------------------- shared types


class UserRef(BaseModel):
    id: int
    name: str


class UserState(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    name: str
    is_active: bool = Field(serialization_alias="isActive")


class DepartmentRef(BaseModel):
    id: int
    name: str


class AssignmentOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    review_type: ReviewType = Field(serialization_alias="reviewType")
    status: AssignmentStatus
    # Null unless the status is submitted.
    submitted_at: UtcDateTime | None = Field(serialization_alias="submittedAt")
    reviewer: UserRef
    reviewee: UserRef


class ParticipantOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    user: UserState
    department: DepartmentRef
    # Null when the participant had no manager when the cycle opened.
    manager: UserRef | None
    created_at: UtcDateTime = Field(serialization_alias="createdAt")


class ParticipantDetail(ParticipantOut):
    assignments_as_reviewer: list[AssignmentOut] = Field(
        serialization_alias="assignmentsAsReviewer"
    )
    assignments_as_reviewee: list[AssignmentOut] = Field(
        serialization_alias="assignmentsAsReviewee"
    )


# -------------------------------------------------------- paged responses


class RefreshBody(BaseModel):
    """The reviews the admin has seen and agreed to discard when refreshing a person."""

    model_config = ConfigDict(extra="forbid")

    # A refresh removes at most four reviews, so a longer list can never match.
    discard_assignment_ids: list[BodyId] | None = Field(
        default=None, alias="discardAssignmentIds", max_length=20
    )


class DepartmentChange(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_: DepartmentRef = Field(serialization_alias="from")
    to: DepartmentRef


class ManagerChange(BaseModel):
    """Either side is null when the person had no manager before or has none now."""

    model_config = ConfigDict(populate_by_name=True)

    from_: UserRef | None = Field(serialization_alias="from")
    to: UserRef | None


class RefreshChanges(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    # Null when that part did not change.
    department: DepartmentChange | None
    manager: ManagerChange | None
    created_assignment_ids: list[int] = Field(
        serialization_alias="createdAssignmentIds"
    )
    removed_assignment_ids: list[int] = Field(
        serialization_alias="removedAssignmentIds"
    )


class RefreshResponse(ParticipantDetail):
    changes: RefreshChanges


class ParticipantListResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    items: list[ParticipantOut]
    page: int
    page_size: int = Field(serialization_alias="pageSize")
    total: int


class ManagerState(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    name: str
    is_active: bool = Field(serialization_alias="isActive")


class NotInCyclePerson(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    user: UserRef
    # Null for a person who has no department.
    department: DepartmentRef | None
    manager: ManagerState | None
    # Null when the person qualifies now and can be added.
    reason: NotInCycleReason | None
    # Only for USER_TOO_NEW: the first day the person could have taken part.
    eligible_from: date | None = Field(serialization_alias="eligibleFrom")


class NotInCycleResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    items: list[NotInCyclePerson]
    page: int
    page_size: int = Field(serialization_alias="pageSize")
    total: int


class AssignmentListResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    items: list[AssignmentOut]
    page: int
    page_size: int = Field(serialization_alias="pageSize")
    total: int
