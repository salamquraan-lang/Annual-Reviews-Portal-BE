"""What the audit log looks like in requests and responses (AUD-2, AUD-3)."""

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.models import AuditAction, AuditTable
from app.schemas.cycles import IsoDate
from app.schemas.departments import UtcDateTime
from app.schemas.participants import QueryId, UserRef

# "12", or "12:34" for a two-column key. services/audit.record_key makes them this way.
RECORD_KEY_PATTERN = r"^[1-9][0-9]{0,9}(:[1-9][0-9]{0,9}){0,2}$"
RecordKey = Annotated[str, StringConstraints(pattern=RECORD_KEY_PATTERN, max_length=64)]
# 32 lowercase hex characters (uuid4().hex).
ChangeId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


# ---------------------------------------------------------------- queries


class AuditListQuery(BaseModel):
    """Query string of AUD-2. The filters combine with AND."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    table: AuditTable | None = None
    record_key: RecordKey | None = Field(default=None, alias="recordKey")
    action: AuditAction | None = None
    actor_id: QueryId | None = Field(default=None, alias="actorId")
    change_id: ChangeId | None = Field(default=None, alias="changeId")
    # Whole days in the company timezone. Both ends are included.
    date_from: IsoDate | None = Field(default=None, alias="from")
    date_to: IsoDate | None = Field(default=None, alias="to")
    # The upper limit keeps the row offset inside what MySQL accepts.
    page: int = Field(default=1, ge=1, le=1_000_000)
    page_size: int = Field(default=20, ge=1, le=100, alias="pageSize")

    @model_validator(mode="after")
    def _check(self) -> "AuditListQuery":
        # The same key means different records in different tables.
        if self.record_key is not None and self.table is None:
            raise ValueError("Send table together with recordKey.")
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("from must not be after to.")
        return self


class AuditHistoryQuery(BaseModel):
    """Query string of AUD-3."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    page: int = Field(default=1, ge=1, le=1_000_000)
    page_size: int = Field(default=20, ge=1, le=100, alias="pageSize")


# --------------------------------------------------------------- responses


class AuditEntryOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    created_at: UtcDateTime = Field(serialization_alias="createdAt")
    # The actor's current name. An old row shows today's name of the same person.
    actor: UserRef
    table: str
    record_key: str = Field(serialization_alias="recordKey")
    action: str
    # Only the fields that changed. The reason, when there is one, is in newValues.
    old_values: dict[str, Any] | None = Field(serialization_alias="oldValues")
    new_values: dict[str, Any] | None = Field(serialization_alias="newValues")
    # Shared by the rows of one change: a cycle opening and the questions it archived.
    change_id: str = Field(serialization_alias="changeId")


class AuditPageOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    items: list[AuditEntryOut]
    page: int
    page_size: int = Field(serialization_alias="pageSize")
    total: int
