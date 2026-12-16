"""The audit log (cluster 11): writing a row for each change, and reading the rows.

Writing: every service calls record() inside its own transaction, before its one commit.
The row and the change are saved together or not at all. record() never commits.

Reading: list_entries() (AUD-2) and record_history() (AUD-3). Admins read every row. The
super admin reads only the rows about users and departments (L7). Nobody reads a row
that is hidden from them (V4, V6). Reading is not logged (L7).

This module imports no other service, so every service can import it.
"""

import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, Row, func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.errors import forbidden
from app.models import (
    AuditAction,
    AuditLog,
    AuditLogHidden,
    AuditTable,
    Role,
    User,
    utcnow,
)

# ------------------------------------------------------------------- the rules of a row

A = AuditAction


@dataclass(frozen=True)
class TableRules:
    """Which actions fit a table, and which keys its old and new values may hold."""

    actions: frozenset[AuditAction]
    keys: frozenset[str]


def _rules(actions: Iterable[AuditAction], keys: Iterable[str]) -> TableRules:
    return TableRules(frozenset(actions), frozenset(keys))


# L4: what is logged, table by table. A key that is not listed here is refused, so a new
# field can never reach the log by accident (L6). "reason" is allowed everywhere (L2).
RULES: dict[AuditTable, TableRules] = {
    # U13. The users cluster is not built yet. Its rules are set now, so the super
    # admin's part of the log works the day it is.
    AuditTable.users: _rules(
        [
            A.create,
            A.update,
            A.change_manager,
            A.change_role,
            A.deactivate,
            A.reactivate,
            A.reset_password,
        ],
        [
            "name",
            "email",
            "role",
            "departmentId",
            "managerId",
            "isActive",
            "mustChangePassword",
        ],
    ),
    # D10
    AuditTable.departments: _rules(
        [A.create, A.rename, A.move, A.deactivate, A.reactivate, A.move_users],
        ["name", "parentId", "isActive", "targetDepartmentId", "movedCount"],
    ),
    # C12. Opening, closing and finalizing write one row for the cycle (L3).
    AuditTable.cycles: _rules(
        [
            A.create,
            A.update,
            A.change_end_date,
            A.delete,
            A.open,
            A.close,
            A.reopen,
            A.finalize,
        ],
        [
            "name",
            "type",
            "year",
            "startDate",
            "endDate",
            "status",
            "copiedFromId",
            "participantCount",
            "assignmentCount",
            "skippedCount",
            "archivedQuestionCount",
            "resultCount",
            "proposalCount",
        ],
    ),
    # Q8
    AuditTable.criteria: _rules(
        [A.create, A.update, A.delete],
        ["name", "description"],
    ),
    # Q8. Automatic archiving writes one row per question (L3), with a reason.
    AuditTable.questions: _rules(
        [A.create, A.update, A.delete, A.archive, A.unarchive],
        [
            "criterionId",
            "text",
            "kind",
            "copiedFromId",
            "archived",
            "cycleId",
            "templateId",
        ],
    ),
    # P12. The record is the participant: "cycleId:userId". Peer changes by an admin are
    # recorded on the reviewee, so their history shows every change to their peer list.
    AuditTable.cycle_participants: _rules(
        [A.add, A.refresh, A.add_peer, A.remove_peer],
        [
            "departmentId",
            "managerId",
            "assignmentCount",
            "createdAssignmentIds",
            "removedAssignments",
            "assignmentId",
            "peerId",
            "status",
        ],
    ),
    # REV-3. A review is an assignment. Only the submit is logged, never a draft save
    # (L5). The values hold the status and a count, never an answer (L6).
    AuditTable.assignments: _rules([A.submit], ["status", "ratedQuestionCount"]),
    # S9. The record is the cycle.
    AuditTable.score_weights: _rules([A.update], ["withoutReports", "managers"]),
    # S10. The record is the result: "cycleId:userId".
    AuditTable.results: _rules([A.adjust], ["adjustedScore", "calculatedScore"]),
    # RW9
    AuditTable.reward_proposals: _rules(
        [A.adjust, A.approve, A.reject, A.reverse],
        ["status", "raisePct", "bonusPct", "decidedBy"],
    ),
}

REASON = "reason"

# L6: never in any value, at any depth, whatever the table rules say. Keys are compared
# without case or underscores: "password_hash" and "passwordHash" both match.
FORBIDDEN_KEYS = frozenset(
    {
        "password",
        "passwordhash",
        "token",
        "tokenhash",
        "accesstoken",
        "refreshtoken",
        "comment",
        "comments",
        "rating",
        "ratings",
        "answer",
        "answers",
        "rawoutput",
        "finaltext",
        "bullets",
        "prompt",
    }
)

# A guard against a caller that dumps a whole record or a long list into one row.
MAX_VALUES_BYTES = 16_384
MAX_REASON_LENGTH = 500
MAX_KEY_PART = 2_147_483_647

# L7: the super admin reads only these tables.
SUPER_ADMIN_TABLES = frozenset({AuditTable.users, AuditTable.departments})

_CHANGE_ID = "audit_change_id"


class AuditError(Exception):
    """A caller asked for a row the rules do not allow. This is a bug in the caller.

    It is raised before the commit, so the change fails with it and nothing is saved.
    The message names the key or the action, never a value. It ends up in the logs.
    """


# ------------------------------------------------------------------------- writing

RecordId = int | tuple[int, ...]


def record(
    db: Session,
    *,
    actor_id: int,
    table: AuditTable,
    record: RecordId,
    action: AuditAction,
    old: Mapping[str, object] | None = None,
    new: Mapping[str, object] | None = None,
    reason: str | None = None,
    hidden_from: Iterable[int | None] = (),
) -> AuditLog:
    """AUD-1: add one audit row to the caller's transaction. Never commits.

    actor_id: who made the change, or the admin who triggered an automatic one (L3).
    record: the record's primary key, an int or a tuple of ints for a two-column key.
    old, new: only the fields that changed. Keys follow the table's RULES (L6).
    reason: stored in the new values (L2).
    hidden_from: users who must not read this row. It names who reviews them (V4).
    """
    rules = RULES.get(table)
    if rules is None:
        raise AuditError(f"No audit rules for the table {table!r}.")
    if action not in rules.actions:
        raise AuditError(
            f"The action {action.value!r} is not allowed on {table.value!r}."
        )
    if not isinstance(actor_id, int) or isinstance(actor_id, bool) or actor_id < 1:
        raise AuditError("The actor must be a user id.")

    old_values = _values(old, rules, "old")
    new_values = _values(new, rules, "new")
    if reason is not None:
        if not isinstance(reason, str) or not reason.strip():
            raise AuditError("A reason must be non-empty text.")
        if len(reason) > MAX_REASON_LENGTH:
            raise AuditError(f"A reason has at most {MAX_REASON_LENGTH} characters.")
        new_values = (new_values or {}) | {REASON: reason}
    for name, values in (("old", old_values), ("new", new_values)):
        if values is not None and len(_dump(values)) > MAX_VALUES_BYTES:
            raise AuditError(
                f"The {name} values are larger than {MAX_VALUES_BYTES} bytes."
            )

    row = AuditLog(
        created_at=_now(),
        actor_id=actor_id,
        table_name=table.value,
        record_key=record_key(record),
        action=action.value,
        old_values=old_values,
        new_values=new_values,
        change_id=_change_id(db),
    )
    hidden = sorted({user_id for user_id in hidden_from if user_id is not None})
    row.hidden_from = [AuditLogHidden(user_id=user_id) for user_id in hidden]
    db.add(row)
    return row


def record_key(record: RecordId) -> str:
    """The text form of a primary key: 12 becomes "12", (12, 34) becomes "12:34"."""
    parts = record if isinstance(record, tuple) else (record,)
    if not parts or len(parts) > 3:
        raise AuditError("A record key has one to three parts.")
    for part in parts:
        if (
            not isinstance(part, int)
            or isinstance(part, bool)
            or not 1 <= part <= MAX_KEY_PART
        ):
            raise AuditError("Each part of a record key must be a positive id.")
    return ":".join(str(part) for part in parts)


def _now() -> datetime:
    """The current UTC time, cut to the milliseconds that DATETIME(3) stores.

    MySQL rounds a longer value. Cutting first keeps the value in memory equal to the
    stored one. Tests patch this function to control the time of a row.
    """
    now = utcnow()
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def _change_id(db: Session) -> str:
    """One id per transaction, shared by every row it writes (decision D8).

    The session keeps the id with the transaction it belongs to. A new transaction,
    after a commit or a rollback, gets a new id.
    """
    transaction = db.get_transaction() or db.begin()
    stored = db.info.get(_CHANGE_ID)
    if stored is not None and stored[0] is transaction:
        return stored[1]
    change_id = uuid.uuid4().hex
    db.info[_CHANGE_ID] = (transaction, change_id)
    return change_id


def _values(
    values: Mapping[str, object] | None, rules: TableRules, side: str
) -> dict | None:
    if values is None:
        return None
    if not isinstance(values, Mapping):
        raise AuditError(f"The {side} values must be a mapping.")
    unknown = sorted(str(key) for key in values if key not in rules.keys)
    if unknown:
        raise AuditError(
            f"Keys not allowed in the {side} values: {', '.join(unknown)}."
        )
    plain = _plain(values)
    _refuse_forbidden_keys(plain, side)
    return plain


def _plain(value: object) -> object:
    """Turn a value into plain JSON. Anything without one exact JSON form is refused."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, Enum):
        return _plain(value.value)
    if isinstance(value, Decimal):
        # A decimal keeps its exact digits as text: 3.50 stays "3.50".
        if not value.is_finite():
            raise AuditError("A decimal value must be finite.")
        return str(value)
    if isinstance(value, datetime):
        moment = (
            value
            if value.tzinfo is None
            else value.astimezone(UTC).replace(tzinfo=None)
        )
        return moment.isoformat(timespec="milliseconds") + "Z"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise AuditError("Keys inside the values must be text.")
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    # float is refused on purpose: 0.1 + 0.2 is not 0.3. Use Decimal for scores.
    raise AuditError(f"A value of type {type(value).__name__} cannot be stored.")


def _refuse_forbidden_keys(value: object, side: str) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key.replace("_", "").lower() in FORBIDDEN_KEYS:
                raise AuditError(
                    f"The key {key!r} is never stored in the {side} values (L6)."
                )
            _refuse_forbidden_keys(item, side)
    elif isinstance(value, list):
        for item in value:
            _refuse_forbidden_keys(item, side)


def _dump(values: object) -> str:
    return json.dumps(values, separators=(",", ":"), ensure_ascii=False)


# ------------------------------------------------------------------------- reading


@dataclass
class EntryPage:
    # Each row has the AuditLog and the actor's current name (actor_name).
    items: list[Row]
    total: int


def readable_tables(reader: User) -> frozenset[AuditTable] | None:
    """L7: the tables this reader may see. None means every table.

    The router lets only admins and super admins in. This check repeats it, so a new
    caller of the service cannot skip the rule.
    """
    if reader.role == Role.admin:
        return None
    if reader.role == Role.super_admin:
        return SUPER_ADMIN_TABLES
    raise forbidden()


def _visible_to(reader: User) -> list[ColumnElement[bool]]:
    """The conditions every read applies, whatever the filters."""
    hidden = (
        select(AuditLogHidden.audit_log_id)
        .where(
            AuditLogHidden.audit_log_id == AuditLog.id,
            AuditLogHidden.user_id == reader.id,
        )
        .exists()
    )
    conditions: list[ColumnElement[bool]] = [~hidden]
    tables = readable_tables(reader)
    if tables is not None:
        # A table outside the reader's set is not an error. It gives an empty page.
        # The total counts only readable rows, so it says nothing about other tables.
        conditions.append(AuditLog.table_name.in_(sorted(t.value for t in tables)))
    return conditions


def _zone() -> ZoneInfo:
    return ZoneInfo(get_settings().app_timezone)


def day_start_utc(day: date) -> datetime:
    """The start of a day in the company timezone, as naive UTC, like stored times."""
    start = datetime.combine(day, time.min, tzinfo=_zone())
    return start.astimezone(UTC).replace(tzinfo=None)


def _page(
    db: Session,
    conditions: list[ColumnElement[bool]],
    *,
    newest_first: bool,
    page: int,
    page_size: int,
) -> EntryPage:
    total = (
        db.scalar(select(func.count()).select_from(AuditLog).where(*conditions)) or 0
    )
    order = AuditLog.id.desc() if newest_first else AuditLog.id.asc()
    rows = db.execute(
        select(AuditLog, User.name.label("actor_name"))
        .join(User, User.id == AuditLog.actor_id)
        .where(*conditions)
        .order_by(order)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return EntryPage(items=list(rows), total=total)


def list_entries(
    db: Session,
    reader: User,
    *,
    table: AuditTable | None = None,
    record_key: str | None = None,
    action: AuditAction | None = None,
    actor_id: int | None = None,
    change_id: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    page: int = 1,
    page_size: int = 20,
) -> EntryPage:
    """AUD-2: newest first. The filters combine with AND. Dates are whole days in the
    company timezone, and both ends are included."""
    conditions = _visible_to(reader)
    if table is not None:
        conditions.append(AuditLog.table_name == table.value)
    if record_key is not None:
        conditions.append(AuditLog.record_key == record_key)
    if action is not None:
        conditions.append(AuditLog.action == action.value)
    if actor_id is not None:
        conditions.append(AuditLog.actor_id == actor_id)
    if change_id is not None:
        conditions.append(AuditLog.change_id == change_id)
    if date_from is not None:
        conditions.append(AuditLog.created_at >= day_start_utc(date_from))
    if date_to is not None:
        conditions.append(
            AuditLog.created_at < day_start_utc(date_to + timedelta(days=1))
        )
    return _page(db, conditions, newest_first=True, page=page, page_size=page_size)


def record_history(
    db: Session,
    reader: User,
    table: AuditTable,
    record_key: str,
    *,
    page: int = 1,
    page_size: int = 20,
) -> EntryPage:
    """AUD-3: every row about one record, oldest first.

    The record need not exist any more. A deleted draft cycle keeps its history (L8).
    """
    conditions = _visible_to(reader)
    conditions += [
        AuditLog.table_name == table.value,
        AuditLog.record_key == record_key,
    ]
    return _page(db, conditions, newest_first=False, page=page, page_size=page_size)
