"""Users cluster (USR-1 to USR-11): the super admin creates, edits and deactivates people.

Admins can list and view users. Only the super admin changes them (U8). The routers check the role.
"""

import csv
import io
import secrets
import string
from dataclasses import dataclass

from sqlalchemy import String, cast, delete, func, or_, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.errors import AppError, bad_request
from app.models import AuditAction, AuditTable, Department, RefreshToken, Role, User, utcnow
from app.schemas import _check_name, _normalize_email
from app.security import hash_password
from app.services import audit
from app.sorting import SortDir, UserSort, sort_clauses

# Error codes. Message text lives next to the line that raises it.
NOT_FOUND = "USER_NOT_FOUND"
EMAIL_TAKEN = "EMAIL_TAKEN"
DEPARTMENT_NOT_FOUND = "DEPARTMENT_NOT_FOUND"
DEPARTMENT_INACTIVE = "DEPARTMENT_INACTIVE"
MANAGER_NOT_FOUND = "MANAGER_NOT_FOUND"
MANAGER_INACTIVE = "MANAGER_INACTIVE"
MANAGER_ROLE = "MANAGER_ROLE_NOT_ALLOWED"
MANAGER_LOOP = "MANAGER_LOOP"
SAME_MANAGER = "SAME_MANAGER"
HAS_ACTIVE_REPORTS = "USER_HAS_ACTIVE_REPORTS"
LAST_SUPER_ADMIN = "LAST_SUPER_ADMIN"
CANNOT_DEACTIVATE_SELF = "CANNOT_DEACTIVATE_SELF"
ALREADY_INACTIVE = "USER_ALREADY_INACTIVE"
ALREADY_ACTIVE = "USER_ALREADY_ACTIVE"
USER_INACTIVE = "USER_INACTIVE"
IMPORT_INVALID = "IMPORT_INVALID"
TRY_AGAIN = "TRY_AGAIN"

# U9: the roles that can be someone's manager.
MANAGER_ROLES = (Role.manager, Role.admin, Role.super_admin)
IMPORT_COLUMNS = ("name", "email", "role", "departmentId", "managerEmail")
IMPORT_MAX_ROWS = 500

MYSQL_DUPLICATE_ENTRY = 1062
MYSQL_LOCK_ERRORS = (1205, 1213)  # lock wait timeout, deadlock


@dataclass
class UserPage:
    items: list[User]
    total: int


@dataclass
class UserView:
    user: User
    active_report_count: int


@dataclass
class ImportRow:
    line: int
    name: str
    email: str
    role: Role
    department_id: int
    manager_email: str | None


# ---------------------------------------------------------------- helpers


def _not_found() -> AppError:
    return AppError(404, NOT_FOUND, "User not found.")


def _email_taken() -> AppError:
    return AppError(409, EMAIL_TAKEN, "Another user already has this email.")


def _try_again() -> AppError:
    return AppError(409, TRY_AGAIN, "Other changes to the same people were being saved. Send the request again.")


def temporary_password() -> str:
    """12 characters with letters and digits, so it passes the password rules of AUTH-5."""
    alphabet = string.ascii_letters + string.digits
    while True:
        value = "".join(secrets.choice(alphabet) for _ in range(12))
        if any(c.isalpha() for c in value) and any(c.isdigit() for c in value):
            return value


def _lock(db: Session, *ids: int) -> dict[int, User]:
    """Load the users and lock them until the transaction ends. Ascending ids, so no circular waits."""
    rows = db.scalars(
        select(User)
        .where(User.id.in_(set(ids)))
        .order_by(User.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    return {row.id: row for row in rows}


def _lock_one(db: Session, user_id: int) -> User:
    user = _lock(db, user_id).get(user_id)
    if user is None:
        raise _not_found()
    return user


def _commit(db: Session) -> None:
    """Commit. A duplicate email from a race becomes a 409, and so does a deadlock.

    The email check before this gives a friendly early answer. The unique index is the real guard.
    """
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if exc.orig is not None and exc.orig.args and exc.orig.args[0] == MYSQL_DUPLICATE_ENTRY:
            raise _email_taken() from None
        raise
    except OperationalError as exc:
        db.rollback()
        if exc.orig is not None and exc.orig.args and exc.orig.args[0] in MYSQL_LOCK_ERRORS:
            raise _try_again() from None
        raise


def _email_in_use(db: Session, email: str, exclude_id: int | None = None) -> bool:
    query = select(User.id).where(User.email == email)
    if exclude_id is not None:
        query = query.where(User.id != exclude_id)
    return db.scalar(select(query.exists())) is True


def _active_department(db: Session, department_id: int) -> Department:
    # D3 and D7: a user belongs to an active department.
    department = db.scalar(select(Department).where(Department.id == department_id).with_for_update(read=True))
    if department is None:
        raise bad_request(DEPARTMENT_NOT_FOUND, "Department not found.")
    if not department.is_active:
        raise AppError(409, DEPARTMENT_INACTIVE, "The department is inactive.")
    return department


def _check_manager(manager: User | None) -> None:
    if manager is None:
        raise bad_request(MANAGER_NOT_FOUND, "Manager not found.")
    if not manager.is_active:
        raise AppError(409, MANAGER_INACTIVE, "The manager is deactivated.")
    if manager.role not in MANAGER_ROLES:
        # U9.
        raise AppError(
            409, MANAGER_ROLE, f"{manager.name} is an employee. A manager must be a manager, admin or super admin."
        )


def _would_loop(db: Session, user_id: int, manager_id: int) -> bool:
    """U4: true if user_id is manager_id or one of manager_id's managers, up the chain.

    Locking reads, so a chain that another request is changing is read after that change commits.
    """
    seen: set[int] = set()
    current: int | None = manager_id
    while current is not None:
        if current == user_id or current in seen:
            return True
        seen.add(current)
        current = db.scalar(select(User.manager_id).where(User.id == current).with_for_update())
    return False


def _active_report_count(db: Session, user_id: int) -> int:
    return (
        db.scalar(select(func.count()).select_from(User).where(User.manager_id == user_id, User.is_active.is_(True)))
        or 0
    )


def _end_sessions(db: Session, user_id: int) -> None:
    # U5 and U12: the user logs in again. Inside the caller's transaction.
    db.execute(delete(RefreshToken).where(RefreshToken.user_id == user_id))


def _require_other_super_admin(db: Session, user: User) -> None:
    """U6: the last active super admin cannot be deactivated or demoted.

    All active super admins are locked first, so two requests cannot remove the last two at once.
    """
    if user.role != Role.super_admin or not user.is_active:
        return
    others = db.scalars(
        select(User.id)
        .where(User.role == Role.super_admin, User.is_active.is_(True), User.id != user.id)
        .order_by(User.id)
        .with_for_update()
    ).all()
    if not others:
        raise AppError(409, LAST_SUPER_ADMIN, "This is the last active super admin. Make another one first.")


# The audit log's names for the fields USR-4 changes.
AUDIT_KEYS = {"name": "name", "email": "email", "department_id": "departmentId"}


def _audit(
    db: Session,
    actor_id: int,
    action: AuditAction,
    user_id: int,
    *,
    old: dict | None = None,
    new: dict | None = None,
) -> None:
    """U13: one audit row, in the caller's transaction. Never a password or its hash (L6)."""
    audit.record(db, actor_id=actor_id, table=AuditTable.users, record=user_id, action=action, old=old, new=new)


def _created_values(user: User) -> dict:
    return {
        "name": user.name,
        "email": user.email,
        "role": user.role.value,
        "departmentId": user.department_id,
        "managerId": user.manager_id,
        "mustChangePassword": True,
    }


def _view(db: Session, user: User) -> UserView:
    db.refresh(user)
    return UserView(user=user, active_report_count=_active_report_count(db, user.id))


# ------------------------------------------------------------------ reads


def list_users(
    db: Session,
    *,
    search: str | None = None,
    role: Role | None = None,
    is_active: bool | None = None,
    department_id: int | None = None,
    manager_id: int | None = None,
    page: int = 1,
    page_size: int = 20,
    sort_by: UserSort | None = None,
    sort_dir: SortDir = SortDir.asc,
) -> UserPage:
    """USR-2. Sorted by name, then id, unless sort_by says otherwise."""
    conditions = []
    if search and search.strip():
        text = search.strip()
        conditions.append(or_(User.name.icontains(text, autoescape=True), User.email.icontains(text, autoescape=True)))
    if role is not None:
        conditions.append(User.role == role)
    if is_active is not None:
        conditions.append(User.is_active.is_(is_active))
    if department_id is not None:
        conditions.append(User.department_id == department_id)
    if manager_id is not None:
        conditions.append(User.manager_id == manager_id)

    total = db.scalar(select(func.count()).select_from(User).where(*conditions)) or 0
    query = select(User).where(*conditions)
    if sort_by is None:
        order = [User.name, User.id]
    else:
        if sort_by is UserSort.department:
            # Users without a department come last (sort_clauses).
            query = query.outerjoin(Department, Department.id == User.department_id)
        column = {
            UserSort.name: User.name,
            UserSort.email: User.email,
            # As text, so it sorts by the name shown, not by the order the values were declared.
            UserSort.role: cast(User.role, String),
            UserSort.department: Department.name,
            UserSort.is_active: User.is_active,
        }[sort_by]
        order = sort_clauses(column, sort_dir, User.id)
    items = db.scalars(query.order_by(*order).offset((page - 1) * page_size).limit(page_size)).all()
    return UserPage(items=list(items), total=total)


def get_user(db: Session, user_id: int) -> UserView:
    """USR-3."""
    user = db.get(User, user_id)
    if user is None:
        raise _not_found()
    return UserView(user=user, active_report_count=_active_report_count(db, user.id))


# ----------------------------------------------------------------- writes


def create_user(
    db: Session, actor_id: int, name: str, email: str, role: Role, department_id: int, manager_id: int | None
) -> tuple[UserView, str]:
    """USR-1. Returns the user and the temporary password, which is shown once."""
    if _email_in_use(db, email):
        raise _email_taken()
    _active_department(db, department_id)
    if manager_id is not None:
        _check_manager(_lock(db, manager_id).get(manager_id))

    password = temporary_password()
    user = User(
        name=name,
        email=email,
        password_hash=hash_password(password),
        role=role,
        department_id=department_id,
        manager_id=manager_id,
        is_active=True,
        # The super admin typed the address, so there is no verification mail. AUTH-6 applies at first login.
        email_verified_at=utcnow(),
        must_change_password=True,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise _email_taken() from None
    _audit(db, actor_id, AuditAction.create, user.id, new=_created_values(user))
    _commit(db)
    return _view(db, user), password


def update_user(db: Session, actor_id: int, user_id: int, changes: dict) -> UserView:
    """USR-4: name, email or department. Open cycles keep their snapshot (U7)."""
    user = _lock_one(db, user_id)
    if "email" in changes and changes["email"] != user.email and _email_in_use(db, changes["email"], user.id):
        raise _email_taken()
    if "department_id" in changes and changes["department_id"] != user.department_id:
        _active_department(db, changes["department_id"])

    changed = {name: value for name, value in changes.items() if getattr(user, name) != value}
    if changed:
        _audit(
            db,
            actor_id,
            AuditAction.update,
            user.id,
            old={AUDIT_KEYS[name]: getattr(user, name) for name in changed},
            new={AUDIT_KEYS[name]: value for name, value in changed.items()},
        )
    for name, value in changed.items():
        setattr(user, name, value)
    _commit(db)
    return _view(db, user)


def change_manager(db: Session, actor_id: int, user_id: int, manager_id: int | None) -> UserView:
    """USR-5. U4: nobody manages themselves and chains do not loop. U9: who can be a manager."""
    locked = _lock(db, user_id, *([manager_id] if manager_id is not None else []))
    user = locked.get(user_id)
    if user is None:
        raise _not_found()
    if manager_id is not None and manager_id != user.manager_id:
        _check_manager(locked.get(manager_id))
        if _would_loop(db, user.id, manager_id):
            raise AppError(409, MANAGER_LOOP, "A user cannot manage themselves or one of the people above them.")
    if manager_id != user.manager_id:
        _audit(
            db, actor_id, AuditAction.change_manager, user.id, old={"managerId": user.manager_id}, new={"managerId": manager_id}
        )
        user.manager_id = manager_id
    _commit(db)
    return _view(db, user)


def change_role(db: Session, actor_id: int, user_id: int, role: Role) -> UserView:
    """USR-6. The new role applies at once, and the user's sessions end (U12)."""
    user = _lock_one(db, user_id)
    if role == user.role:
        _commit(db)
        return _view(db, user)
    if role == Role.employee and _active_report_count(db, user.id):
        # U10.
        raise AppError(
            409, HAS_ACTIVE_REPORTS, "This user manages active people. Move their reports to another manager first."
        )
    if role != Role.super_admin:
        _require_other_super_admin(db, user)

    _audit(db, actor_id, AuditAction.change_role, user.id, old={"role": user.role.value}, new={"role": role.value})
    user.role = role
    _end_sessions(db, user.id)
    _commit(db)
    return _view(db, user)


def deactivate_user(db: Session, actor_id: int, user_id: int) -> UserView:
    """USR-7. Users are never deleted (U2). Their sessions end (U5)."""
    if user_id == actor_id:
        raise AppError(409, CANNOT_DEACTIVATE_SELF, "You cannot deactivate yourself.")
    user = _lock_one(db, user_id)
    if not user.is_active:
        raise AppError(409, ALREADY_INACTIVE, "The user is already deactivated.")
    if _active_report_count(db, user.id):
        # U11.
        raise AppError(
            409, HAS_ACTIVE_REPORTS, "This user manages active people. Move their reports to another manager first."
        )
    _require_other_super_admin(db, user)

    user.is_active = False
    _end_sessions(db, user.id)
    _audit(db, actor_id, AuditAction.deactivate, user.id, old={"isActive": True}, new={"isActive": False})
    _commit(db)
    return _view(db, user)


def reactivate_user(db: Session, actor_id: int, user_id: int) -> UserView:
    """USR-8. The user's department must be active (D3), and so must their manager."""
    user = _lock_one(db, user_id)
    if user.is_active:
        raise AppError(409, ALREADY_ACTIVE, "The user is already active.")
    if user.department_id is not None:
        _active_department(db, user.department_id)
    if user.manager_id is not None:
        manager = _lock(db, user.manager_id).get(user.manager_id)
        if manager is not None and not manager.is_active:
            raise AppError(409, MANAGER_INACTIVE, "The user's manager is deactivated. Change the manager first.")

    user.is_active = True
    _audit(db, actor_id, AuditAction.reactivate, user.id, old={"isActive": False}, new={"isActive": True})
    _commit(db)
    return _view(db, user)


def reset_password(db: Session, actor_id: int, user_id: int) -> str:
    """USR-9. A new temporary password, shown once. Sessions end, and AUTH-6 applies at the next login."""
    user = _lock_one(db, user_id)
    if not user.is_active:
        raise AppError(409, USER_INACTIVE, "The user is deactivated. Reactivate them first.")
    was_forced = user.must_change_password
    password = temporary_password()
    user.password_hash = hash_password(password)
    user.must_change_password = True
    _end_sessions(db, user.id)
    _audit(
        db,
        actor_id,
        AuditAction.reset_password,
        user.id,
        old={"mustChangePassword": was_forced},
        new={"mustChangePassword": True},
    )
    _commit(db)
    return password


def move_reports(db: Session, actor_id: int, manager_id: int, target_id: int) -> int:
    """USR-11: every active direct report of one manager moves to another. Returns how many moved."""
    if manager_id == target_id:
        raise bad_request(SAME_MANAGER, "The target must be a different manager.")
    locked = _lock(db, manager_id, target_id)
    if manager_id not in locked:
        raise _not_found()
    _check_manager(locked.get(target_id))
    # U4: the target cannot sit below the old manager, or a report would end up above itself.
    if _would_loop(db, manager_id, target_id):
        raise AppError(409, MANAGER_LOOP, "The target manager reports to this manager, directly or further down.")

    reports = db.scalars(
        select(User).where(User.manager_id == manager_id, User.is_active.is_(True)).order_by(User.id).with_for_update()
    ).all()
    for report in reports:
        # One row per person, so each user's history shows their new manager (U13).
        _audit(
            db, actor_id, AuditAction.change_manager, report.id, old={"managerId": manager_id}, new={"managerId": target_id}
        )
        report.manager_id = target_id
    _commit(db)
    return len(reports)


# ------------------------------------------------------------------ import


def _parse(text: str) -> tuple[list[ImportRow], list[dict]]:
    errors: list[dict] = []
    reader = csv.DictReader(io.StringIO(text.removeprefix("﻿")))  # a byte order mark from Excel
    header = [(name or "").strip() for name in (reader.fieldnames or [])]
    if tuple(header) != IMPORT_COLUMNS:
        return [], [{"row": 1, "field": "header", "message": f"The first line must be: {','.join(IMPORT_COLUMNS)}."}]
    reader.fieldnames = header

    rows: list[ImportRow] = []
    for line, raw in enumerate(reader, start=2):
        if not any((value or "").strip() for value in raw.values() if isinstance(value, str)):
            continue  # a blank line
        if None in raw:
            errors.append({"row": line, "field": "row", "message": "The row has too many values."})
            continue
        values = {key: (raw.get(key) or "").strip() for key in IMPORT_COLUMNS}
        row_errors = len(errors)
        name = _cell(values, line, "name", _check_name, errors)
        email = _cell(values, line, "email", _normalize_email, errors)
        role = _cell(values, line, "role", _parse_role, errors)
        department_id = _cell(values, line, "departmentId", _parse_id, errors)
        manager_email = _cell(values, line, "managerEmail", lambda v: _normalize_email(v) if v else None, errors)
        if len(errors) == row_errors:
            rows.append(ImportRow(line, name, email, role, department_id, manager_email))  # type: ignore[arg-type]
    if not rows and not errors:
        errors.append({"row": 2, "field": "row", "message": "The file has no users."})
    if len(rows) > IMPORT_MAX_ROWS:
        errors.append({"row": 1, "field": "row", "message": f"A file can hold at most {IMPORT_MAX_ROWS} users."})
    return rows, errors


def _cell(values: dict[str, str], line: int, field: str, convert, errors: list[dict]):
    """One checked cell of a CSV row. A problem is added to errors and the value is None."""
    try:
        return convert(values[field])
    except ValueError as exc:
        errors.append({"row": line, "field": field, "message": str(exc)})
        return None


def _parse_role(value: str) -> Role:
    if value not in Role._value2member_map_:
        raise ValueError("Role must be employee, manager, admin or super_admin.")
    return Role(value)


def _parse_id(value: str) -> int:
    if not value.isdigit() or not 1 <= int(value) <= 2_147_483_647:
        raise ValueError("Enter a department id.")
    return int(value)


def import_users(db: Session, actor_id: int, text: str) -> list[tuple[User, str]]:
    """USR-10. All or nothing: if any row is wrong, no user is created and every problem is listed."""
    rows, errors = _parse(text)

    def fail(row: ImportRow, field: str, message: str) -> None:
        errors.append({"row": row.line, "field": field, "message": message})

    by_email: dict[str, ImportRow] = {}
    for row in rows:
        if row.email in by_email:
            fail(row, "email", f"This email is also on row {by_email[row.email].line}.")
        by_email.setdefault(row.email, row)

    taken = set(db.scalars(select(User.email).where(User.email.in_(list(by_email)))).all()) if by_email else set()
    department_ids = {row.department_id for row in rows}
    departments = {
        d.id: d
        for d in db.scalars(select(Department).where(Department.id.in_(department_ids)).with_for_update(read=True))
    }
    manager_emails = {row.manager_email for row in rows if row.manager_email and row.manager_email not in by_email}
    existing_managers = {
        u.email: u for u in db.scalars(select(User).where(User.email.in_(manager_emails)).with_for_update())
    }

    for row in rows:
        if row.email in taken:
            fail(row, "email", "Another user already has this email.")
        department = departments.get(row.department_id)
        if department is None:
            fail(row, "departmentId", "Department not found.")
        elif not department.is_active:
            fail(row, "departmentId", "The department is inactive.")
        if row.manager_email is None:
            continue
        if row.manager_email == row.email:
            fail(row, "managerEmail", "A user cannot manage themselves.")
        elif row.manager_email in by_email:
            if by_email[row.manager_email].role not in MANAGER_ROLES:
                fail(row, "managerEmail", "The manager on that row is an employee.")
        elif row.manager_email in existing_managers:
            manager = existing_managers[row.manager_email]
            if not manager.is_active:
                fail(row, "managerEmail", "The manager is deactivated.")
            elif manager.role not in MANAGER_ROLES:
                fail(row, "managerEmail", "The manager is an employee.")
        else:
            fail(row, "managerEmail", "No user and no row has this email.")

    # U4 inside the file. Existing users never point at new ones, so a loop can only be among new rows.
    for row in rows:
        seen: set[str] = set()
        current = row.manager_email
        while current in by_email and current not in seen:
            seen.add(current)
            current = by_email[current].manager_email
        if current is not None and current in seen and row.email in seen:
            fail(row, "managerEmail", "The managers in the file go round in a circle.")

    if errors:
        errors.sort(key=lambda e: (e["row"], e["field"]))
        raise AppError(400, IMPORT_INVALID, "The file has problems. No user was created.", details=errors)

    created: list[tuple[User, str]] = []
    users: dict[str, User] = {}
    for row in rows:
        password = temporary_password()
        user = User(
            name=row.name,
            email=row.email,
            password_hash=hash_password(password),
            role=row.role,
            department_id=row.department_id,
            is_active=True,
            email_verified_at=utcnow(),
            must_change_password=True,
        )
        db.add(user)
        users[row.email] = user
        created.append((user, password))
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise _email_taken() from None
    for row in rows:
        if row.manager_email:
            manager = users.get(row.manager_email) or existing_managers[row.manager_email]
            users[row.email].manager_id = manager.id
    for user, _password in created:
        _audit(db, actor_id, AuditAction.create, user.id, new=_created_values(user))
    _commit(db)
    return created
