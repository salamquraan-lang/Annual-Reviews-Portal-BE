from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Response
from sqlalchemy import Row

from app.dependencies import DbSession, require_roles
from app.models import AuditTable, Role, User
from app.schemas.audit import (
    RECORD_KEY_PATTERN,
    AuditEntryOut,
    AuditHistoryQuery,
    AuditListQuery,
    AuditPageOut,
)
from app.schemas.participants import UserRef
from app.services import audit

# L7: admins and the super admin read the log. Everyone else gets 403, because the role
# never has this feature (V7). The service limits the super admin to two tables.
router = APIRouter(
    prefix="/api/audit-log",
    dependencies=[Depends(require_roles(Role.admin, Role.super_admin))],
)

Reader = Annotated[User, Depends(require_roles(Role.admin, Role.super_admin))]
RecordKeyPath = Annotated[str, Path(pattern=RECORD_KEY_PATTERN, max_length=64)]


def _entry_out(row: Row) -> AuditEntryOut:
    entry = row.AuditLog
    return AuditEntryOut(
        id=entry.id,
        created_at=entry.created_at,
        actor=UserRef(id=entry.actor_id, name=row.actor_name),
        table=entry.table_name,
        record_key=entry.record_key,
        action=entry.action,
        old_values=entry.old_values,
        new_values=entry.new_values,
        change_id=entry.change_id,
    )


def _page_out(page: audit.EntryPage, number: int, size: int) -> AuditPageOut:
    return AuditPageOut(
        items=[_entry_out(row) for row in page.items],
        page=number,
        page_size=size,
        total=page.total,
    )


@router.get("")
def list_audit_entries(
    db: DbSession,
    reader: Reader,
    response: Response,
    query: Annotated[AuditListQuery, Query()],
) -> AuditPageOut:
    """AUD-2: newest first."""
    # The rows describe HR decisions. No browser or proxy keeps a copy.
    response.headers["Cache-Control"] = "no-store"
    page = audit.list_entries(db, reader, **query.model_dump())
    return _page_out(page, query.page, query.page_size)


@router.get("/{table}/{record_key}")
def get_record_history(
    db: DbSession,
    reader: Reader,
    response: Response,
    table: AuditTable,
    record_key: RecordKeyPath,
    query: Annotated[AuditHistoryQuery, Query()],
) -> AuditPageOut:
    """AUD-3: oldest first. It replaces USR-12."""
    response.headers["Cache-Control"] = "no-store"
    page = audit.record_history(
        db, reader, table, record_key, page=query.page, page_size=query.page_size
    )
    return _page_out(page, query.page, query.page_size)
