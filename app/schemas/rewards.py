from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models import ProposalStatus
from app.schemas.departments import UtcDateTime
from app.schemas.participants import DepartmentRef, QueryId, UserRef
from app.schemas.scoring import BonusIn, Number, RaiseIn, Reason, ScoreIn
from app.sorting import ProposalSort, SortDir

# ------------------------------------------------------------------- bands


class BandCreate(BaseModel):
    """Body of RWD-2. The minimum is included and the maximum is not, except 5.00 (RW1).

    Managers and employees in the same band get different amounts, in whole shekels.
    """

    model_config = ConfigDict(extra="forbid")

    min_score: ScoreIn = Field(alias="minScore")
    max_score: ScoreIn = Field(alias="maxScore")
    manager_raise_amount: RaiseIn = Field(alias="managerRaiseAmount")
    manager_bonus_amount: BonusIn = Field(alias="managerBonusAmount")
    employee_raise_amount: RaiseIn = Field(alias="employeeRaiseAmount")
    employee_bonus_amount: BonusIn = Field(alias="employeeBonusAmount")

    @model_validator(mode="after")
    def _check_range(self) -> "BandCreate":
        if self.min_score >= self.max_score:
            raise ValueError("The minimum score must be below the maximum score.")
        return self


class BandUpdate(BaseModel):
    """Body of RWD-3. Only the fields that are sent change."""

    model_config = ConfigDict(extra="forbid")

    min_score: ScoreIn | None = Field(default=None, alias="minScore")
    max_score: ScoreIn | None = Field(default=None, alias="maxScore")
    manager_raise_amount: RaiseIn | None = Field(default=None, alias="managerRaiseAmount")
    manager_bonus_amount: BonusIn | None = Field(default=None, alias="managerBonusAmount")
    employee_raise_amount: RaiseIn | None = Field(default=None, alias="employeeRaiseAmount")
    employee_bonus_amount: BonusIn | None = Field(default=None, alias="employeeBonusAmount")

    @field_validator(
        "min_score",
        "max_score",
        "manager_raise_amount",
        "manager_bonus_amount",
        "employee_raise_amount",
        "employee_bonus_amount",
        mode="before",
    )
    @classmethod
    def _not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("This field cannot be empty.")
        return value

    @model_validator(mode="after")
    def _check_sent_fields(self) -> "BandUpdate":
        if not self.model_fields_set:
            raise ValueError("Send at least one field to change.")
        return self

    def changes(self) -> dict:
        return {name: getattr(self, name) for name in self.model_fields_set}


class BandOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    cycle_id: int = Field(serialization_alias="cycleId")
    min_score: Number = Field(serialization_alias="minScore")
    max_score: Number = Field(serialization_alias="maxScore")
    manager_raise_amount: int = Field(serialization_alias="managerRaiseAmount")
    manager_bonus_amount: int = Field(serialization_alias="managerBonusAmount")
    employee_raise_amount: int = Field(serialization_alias="employeeRaiseAmount")
    employee_bonus_amount: int = Field(serialization_alias="employeeBonusAmount")


class BandProblemOut(BaseModel):
    code: str
    message: str


class BandListResponse(BaseModel):
    """RWD-1."""

    model_config = ConfigDict(populate_by_name=True)

    cycle_id: int = Field(serialization_alias="cycleId")
    # False once the cycle is finalized (RW3).
    editable: bool
    items: list[BandOut]
    # One per gap or overlap. A cycle can be finalized only when this is empty (RW2).
    problems: list[BandProblemOut]


# --------------------------------------------------------------- proposals


class ProposalListQuery(BaseModel):
    """Query string of RWD-6. The filters combine with AND."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    status: ProposalStatus | None = None
    # The department in the cycle's snapshot.
    department_id: QueryId | None = Field(default=None, alias="departmentId")
    page: int = Field(default=1, ge=1, le=1_000_000)
    page_size: int = Field(default=20, ge=1, le=100, alias="pageSize")
    # Without sortBy the list keeps its usual order (by name).
    sort_by: ProposalSort | None = Field(default=None, alias="sortBy")
    sort_dir: SortDir = Field(default=SortDir.asc, alias="sortDir")


class ProposalOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    cycle_id: int = Field(serialization_alias="cycleId")
    user: UserRef
    department: DepartmentRef
    # The score the band was chosen by: the adjusted one when HR adjusted it (RW4).
    final_score: Number = Field(serialization_alias="finalScore")
    raise_amount: int = Field(serialization_alias="raiseAmount")
    bonus_amount: int = Field(serialization_alias="bonusAmount")
    status: ProposalStatus


class ProposalListResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    items: list[ProposalOut]
    page: int
    page_size: int = Field(serialization_alias="pageSize")
    total: int


class ProposalBand(BaseModel):
    """The band the proposal came from, with the amounts for this person's role when the proposal was made."""

    model_config = ConfigDict(populate_by_name=True)

    id: int
    min_score: Number = Field(serialization_alias="minScore")
    max_score: Number = Field(serialization_alias="maxScore")
    raise_amount: int = Field(serialization_alias="raiseAmount")
    bonus_amount: int = Field(serialization_alias="bonusAmount")


class ProposalDetail(ProposalOut):
    """RWD-7."""

    band: ProposalBand
    # True when the current values differ from the band's.
    adjusted: bool
    # The reason of the last adjustment or reversal.
    reason: str | None
    adjusted_by: UserRef | None = Field(serialization_alias="adjustedBy")
    adjusted_at: UtcDateTime | None = Field(serialization_alias="adjustedAt")
    decided_by: UserRef | None = Field(serialization_alias="decidedBy")
    decided_at: UtcDateTime | None = Field(serialization_alias="decidedAt")


class ProposalAdjust(BaseModel):
    """Body of RWD-8: a new raise, a new bonus, or both, and a reason (RW6)."""

    model_config = ConfigDict(extra="forbid")

    raise_amount: RaiseIn | None = Field(default=None, alias="raiseAmount")
    bonus_amount: BonusIn | None = Field(default=None, alias="bonusAmount")
    reason: Reason

    @field_validator("raise_amount", "bonus_amount", mode="before")
    @classmethod
    def _not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("This field cannot be empty.")
        return value

    @model_validator(mode="after")
    def _check_values(self) -> "ProposalAdjust":
        if self.raise_amount is None and self.bonus_amount is None:
            raise ValueError("Send raiseAmount, bonusAmount or both.")
        return self


class ProposalReverse(BaseModel):
    """Body of RWD-11 (RW8)."""

    model_config = ConfigDict(extra="forbid")

    reason: Reason
