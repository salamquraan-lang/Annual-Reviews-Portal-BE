from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Response, status

from app.dependencies import CurrentUserAllowPending, DbSession, require_roles
from app.models import Role, User
from app.schemas import NamedRef, Profile
from app.schemas.users import (
    MAX_ID,
    ImportedUser,
    ManagerChange,
    MoveReports,
    MoveReportsResponse,
    RoleChange,
    TemporaryPassword,
    UserCreate,
    UserCreated,
    UserDetail,
    UserImport,
    UserImportResponse,
    UserListItem,
    UserListQuery,
    UserListResponse,
    UserUpdate,
)
from app.services import users

router = APIRouter(prefix="/api/users")

UserId = Annotated[int, Path(ge=1, le=MAX_ID)]
# U8: admins and super admins read users. Only the super admin changes them.
Reader = Depends(require_roles(Role.super_admin, Role.admin))
SuperAdmin = Annotated[User, Depends(require_roles(Role.super_admin))]


def _ref(item) -> NamedRef | None:
    return None if item is None else NamedRef(id=item.id, name=item.name)


def _item(user: User) -> UserListItem:
    return UserListItem(
        id=user.id,
        name=user.name,
        email=user.email,
        role=user.role,
        department=_ref(user.department),
        manager=_ref(user.manager),
        is_active=user.is_active,
    )


def _detail(view: users.UserView) -> UserDetail:
    user = view.user
    return UserDetail(
        **_item(user).model_dump(),
        email_verified=user.email_verified_at is not None,
        must_change_password=user.must_change_password,
        active_report_count=view.active_report_count,
    )


@router.get("/me")
def me(user: CurrentUserAllowPending) -> Profile:
    return Profile(
        id=user.id,
        name=user.name,
        email=user.email,
        role=user.role,
        department=NamedRef(id=user.department.id, name=user.department.name) if user.department else None,
        manager=NamedRef(id=user.manager.id, name=user.manager.name) if user.manager else None,
        email_verified=user.email_verified_at is not None,
        must_change_password=user.must_change_password,
    )


# ------------------------------------------------------------------ reads


@router.get("", dependencies=[Reader])
def list_users(db: DbSession, query: Annotated[UserListQuery, Query()]) -> UserListResponse:
    page = users.list_users(db, **query.model_dump())
    return UserListResponse(
        items=[_item(user) for user in page.items], page=query.page, page_size=query.page_size, total=page.total
    )


@router.get("/{user_id}", dependencies=[Reader])
def get_user(db: DbSession, user_id: UserId) -> UserDetail:
    return _detail(users.get_user(db, user_id))


# ----------------------------------------------------------------- writes


@router.post("", status_code=status.HTTP_201_CREATED)
def create_user(db: DbSession, actor: SuperAdmin, body: UserCreate, response: Response) -> UserCreated:
    view, password = users.create_user(
        db, actor.id, body.name, body.email, body.role, body.department_id, body.manager_id
    )
    response.headers["Location"] = f"/api/users/{view.user.id}"
    return UserCreated(user=_detail(view), temporary_password=password)


# Declared before "/{user_id}" routes of the same method, so "import" is not read as an id.
@router.post("/import", status_code=status.HTTP_201_CREATED)
def import_users(db: DbSession, actor: SuperAdmin, body: UserImport) -> UserImportResponse:
    created = users.import_users(db, actor.id, body.csv)
    return UserImportResponse(
        created_count=len(created),
        users=[
            ImportedUser(id=user.id, name=user.name, email=user.email, temporary_password=password)
            for user, password in created
        ],
    )


@router.patch("/{user_id}")
def update_user(db: DbSession, actor: SuperAdmin, user_id: UserId, body: UserUpdate) -> UserDetail:
    changes = {name: getattr(body, name) for name in body.model_fields_set}
    return _detail(users.update_user(db, actor.id, user_id, changes))


@router.put("/{user_id}/manager")
def change_manager(db: DbSession, actor: SuperAdmin, user_id: UserId, body: ManagerChange) -> UserDetail:
    return _detail(users.change_manager(db, actor.id, user_id, body.manager_id))


@router.put("/{user_id}/role")
def change_role(db: DbSession, actor: SuperAdmin, user_id: UserId, body: RoleChange) -> UserDetail:
    return _detail(users.change_role(db, actor.id, user_id, body.role))


@router.post("/{user_id}/deactivate")
def deactivate_user(db: DbSession, actor: SuperAdmin, user_id: UserId) -> UserDetail:
    return _detail(users.deactivate_user(db, actor.id, user_id))


@router.post("/{user_id}/reactivate")
def reactivate_user(db: DbSession, actor: SuperAdmin, user_id: UserId) -> UserDetail:
    return _detail(users.reactivate_user(db, actor.id, user_id))


@router.post("/{user_id}/reset-password")
def reset_password(db: DbSession, actor: SuperAdmin, user_id: UserId) -> TemporaryPassword:
    return TemporaryPassword(temporary_password=users.reset_password(db, actor.id, user_id))


@router.post("/{user_id}/move-reports")
def move_reports(db: DbSession, actor: SuperAdmin, user_id: UserId, body: MoveReports) -> MoveReportsResponse:
    return MoveReportsResponse(moved_count=users.move_reports(db, actor.id, user_id, body.target_manager_id))
