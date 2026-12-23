"""Request and response bodies of the Users cluster (USR-1 to USR-11)."""

from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictInt, model_validator

from app.models import Role
from app.schemas import Email, NamedRef, _check_name
from app.sorting import SortDir, UserSort

MAX_ID = 2_147_483_647
Id = Annotated[StrictInt, Field(ge=1, le=MAX_ID)]
QueryId = Annotated[int, Field(ge=1, le=MAX_ID)]
Name = Annotated[str, AfterValidator(_check_name)]


# ------------------------------------------------------------------ reads


class UserListQuery(BaseModel):
    """Query string of USR-2. The filters combine with AND."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    search: str | None = Field(default=None, max_length=100)
    role: Role | None = None
    is_active: bool | None = Field(default=None, alias="isActive")
    department_id: QueryId | None = Field(default=None, alias="departmentId")
    manager_id: QueryId | None = Field(default=None, alias="managerId")
    page: int = Field(default=1, ge=1, le=1_000_000)
    page_size: int = Field(default=20, ge=1, le=100, alias="pageSize")
    # Without sortBy the list keeps its usual order (by name).
    sort_by: UserSort | None = Field(default=None, alias="sortBy")
    sort_dir: SortDir = Field(default=SortDir.asc, alias="sortDir")


class UserListItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    name: str
    email: str
    role: Role
    department: NamedRef | None
    manager: NamedRef | None
    is_active: bool = Field(serialization_alias="isActive")


class UserListResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    items: list[UserListItem]
    page: int
    page_size: int = Field(serialization_alias="pageSize")
    total: int


class UserDetail(UserListItem):
    email_verified: bool = Field(serialization_alias="emailVerified")
    # True until the user replaces the temporary password from USR-1 or USR-9 (AUTH-6).
    must_change_password: bool = Field(serialization_alias="mustChangePassword")
    # How many active users have this user as their manager (U10, U11).
    active_report_count: int = Field(serialization_alias="activeReportCount")


# ----------------------------------------------------------------- writes


class UserCreate(BaseModel):
    """Body of USR-1. Every user belongs to an active department (D3). The manager is optional."""

    model_config = ConfigDict(extra="forbid")

    name: Name
    email: Email
    role: Role
    department_id: Id = Field(alias="departmentId")
    manager_id: Id | None = Field(default=None, alias="managerId")


class UserCreated(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    user: UserDetail
    # Shown once. Only its hash is stored.
    temporary_password: str = Field(serialization_alias="temporaryPassword")


class UserUpdate(BaseModel):
    """Body of USR-4. Only the fields that are sent change."""

    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    email: Email | None = None
    department_id: Id | None = Field(default=None, alias="departmentId")

    @model_validator(mode="after")
    def _check_fields(self) -> "UserUpdate":
        if not self.model_fields_set:
            raise ValueError("Send at least one field to change.")
        # name, email and department cannot be cleared (D3): a sent field needs a value.
        for field, label in (("name", "name"), ("email", "email"), ("department_id", "departmentId")):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{label} cannot be empty.")
        return self


class ManagerChange(BaseModel):
    """Body of USR-5. Required, but it may be null: null means no manager."""

    model_config = ConfigDict(extra="forbid")

    manager_id: Id | None = Field(alias="managerId")


class RoleChange(BaseModel):
    """Body of USR-6."""

    model_config = ConfigDict(extra="forbid")

    role: Role


class TemporaryPassword(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    temporary_password: str = Field(serialization_alias="temporaryPassword")


class MoveReports(BaseModel):
    """Body of USR-11."""

    model_config = ConfigDict(extra="forbid")

    target_manager_id: Id = Field(alias="targetManagerId")


class MoveReportsResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    moved_count: int = Field(serialization_alias="movedCount")


class UserImport(BaseModel):
    """Body of USR-10: the text of a CSV file.

    The first line is the header: name,email,role,departmentId,managerEmail. managerEmail may be
    empty, or the email of an existing user or of another row in the same file.
    """

    model_config = ConfigDict(extra="forbid")

    csv: str = Field(min_length=1, max_length=1_000_000)


class ImportedUser(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    name: str
    email: str
    temporary_password: str = Field(serialization_alias="temporaryPassword")


class UserImportResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    created_count: int = Field(serialization_alias="createdCount")
    # Each new user with their temporary password, shown once.
    users: list[ImportedUser]
