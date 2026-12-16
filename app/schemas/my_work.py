# app/schemas/my_work.py
from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from app.models import AssignmentStatus, CycleStatus, ReviewType
from app.schemas.departments import UtcDateTime
from app.schemas.participants import UserRef, UserState

# ------------------------------------------------------- my assignments


class CycleBrief(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    name: str
    status: CycleStatus
    end_date: date = Field(serialization_alias="endDate")


class MyAssignmentOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    review_type: ReviewType = Field(serialization_alias="reviewType")
    status: AssignmentStatus
    # Null unless the status is submitted.
    submitted_at: UtcDateTime | None = Field(serialization_alias="submittedAt")
    # True only while the cycle is open and its end date has passed (W11).
    overdue: bool
    reviewee: UserRef


class MyAssignmentsResponse(BaseModel):
    cycle: CycleBrief
    items: list[MyAssignmentOut]


# ---------------------------------------------------------------- my team


class TeamManagerReview(BaseModel):
    """The review the caller writes about this person."""

    model_config = ConfigDict(populate_by_name=True)

    assignment_id: int = Field(serialization_alias="assignmentId")
    status: AssignmentStatus
    submitted_at: UtcDateTime | None = Field(serialization_alias="submittedAt")


class PeerCounts(BaseModel):
    chosen: int
    submitted: int


class TeamPeerOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    assignment_id: int = Field(serialization_alias="assignmentId")
    peer: UserRef
    status: AssignmentStatus


class PeerCountsWithItems(PeerCounts):
    items: list[TeamPeerOut]


class TeamMemberOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    user: UserState
    # The id of this person's own review, so a manager can open it (REV-5).
    self_assignment_id: int = Field(serialization_alias="selfAssignmentId")
    self_status: AssignmentStatus = Field(serialization_alias="selfStatus")
    manager: TeamManagerReview | None
    peers: PeerCounts


class TeamListResponse(BaseModel):
    items: list[TeamMemberOut]


class TeamMemberDetail(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    user: UserState
    # The id of this person's own review, so a manager can open it (REV-5).
    self_assignment_id: int = Field(serialization_alias="selfAssignmentId")
    self_status: AssignmentStatus = Field(serialization_alias="selfStatus")
    manager: TeamManagerReview | None
    peers: PeerCountsWithItems
