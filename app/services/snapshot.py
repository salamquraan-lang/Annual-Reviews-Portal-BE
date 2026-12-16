"""The people of a cycle: who takes part, and the snapshot taken at open.

Opening a cycle freezes who takes part and who reviews whom (C6, P1, PART-1).

A person takes part only if they qualify (P16, P17): active, hired at least six months before
the cycle starts, with a department, with a manager, and the manager is active. Everybody else
is skipped. Skipping never stops the cycle from opening (P18). The skipped people are shown in
the readiness check before the opening and in the "not in this cycle" list after it (PART-6).

One question decides everything: why is this person not in the cycle? `_reason` answers it in
SQL, and the snapshot, the readiness check and the list all use that one answer.
"""

import calendar
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from sqlalchemy import ColumnElement, Row, Select, and_, case, exists, func, insert, literal, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.errors import try_again
from app.models import Assignment, Cycle, CycleParticipant, Department, ReviewType, User

# The reasons, in the order they are checked. A person gets the first one that fits (P19).
USER_TOO_NEW = "USER_TOO_NEW"
USER_WITHOUT_DEPARTMENT = "USER_WITHOUT_DEPARTMENT"
USER_WITHOUT_MANAGER = "USER_WITHOUT_MANAGER"
MANAGER_NOT_ACTIVE = "MANAGER_NOT_ACTIVE"
REASONS = (USER_TOO_NEW, USER_WITHOUT_DEPARTMENT, USER_WITHOUT_MANAGER, MANAGER_NOT_ACTIVE)

MYSQL_BAD_NULL = 1048
MYSQL_FOREIGN_KEY_FAILS = 1452

# P16: a person takes part from six calendar months after the hire date. It is a constant of
# the company, not a setting of one cycle.
MIN_TENURE_MONTHS = 6

# A cycle with 5,000 skipped people must not produce a 5,000-line answer.
LISTED_PER_CODE = 20


@dataclass
class SnapshotProblem:
    code: str
    message: str
    user_id: int | None = None


@dataclass
class PeopleCheck:
    """What the readiness check says about the people (CYC-9)."""

    warnings: list[SnapshotProblem]
    skipped_count: int
    too_new_count: int


# ------------------------------------------------------------------ tenure


def _add_months(day: date, months: int) -> date:
    """The same day number some months later. A day that does not exist moves to month end."""
    index = day.year * 12 + (day.month - 1) + months
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def eligible_from(hire_date: date) -> date:
    """The first day a person hired on hire_date can take part: six calendar months later.

    31 Aug becomes 28 Feb (or 29), because February has no 31st.
    """
    return _add_months(hire_date, MIN_TENURE_MONTHS)


def hire_cutoff(start_date: date) -> date:
    """The latest hire date that is eligible for a cycle that starts on start_date.

    It gives the same answer as `eligible_from(hire) <= start_date`, as one date that a
    database can compare with a column. The tests check both against each other.
    """
    index = start_date.year * 12 + (start_date.month - 1) - MIN_TENURE_MONTHS
    year, month = divmod(index, 12)
    month += 1
    last = calendar.monthrange(year, month)[1]
    if start_date.day == calendar.monthrange(start_date.year, start_date.month)[1]:
        return date(year, month, last)
    return date(year, month, min(start_date.day, last))


def is_eligible(hire_date: date | None, start_date: date) -> bool:
    """P16: no hire date counts as eligible."""
    return hire_date is None or hire_date <= hire_cutoff(start_date)


# ------------------------------------------------------------ the reason


def _reason(cutoff: date, manager) -> ColumnElement:
    """Why this user is not in the cycle, or NULL when they qualify. The first match wins."""
    return case(
        (and_(User.hire_date.is_not(None), User.hire_date > cutoff), USER_TOO_NEW),
        (User.department_id.is_(None), USER_WITHOUT_DEPARTMENT),
        (User.manager_id.is_(None), USER_WITHOUT_MANAGER),
        (manager.is_active.is_(False), MANAGER_NOT_ACTIVE),
        else_=None,
    )


def not_in_cycle_query(cycle: Cycle) -> tuple[Select, ColumnElement]:
    """Every active user who is not a participant of the cycle, with the reason (PART-6).

    The reason is NULL for a person who qualifies now but is not in the cycle yet. That is
    the person to add. Returns the query and the reason expression, so a caller can filter.
    """
    manager = aliased(User)
    reason = _reason(hire_cutoff(cycle.start_date), manager)
    query = (
        select(
            User.id.label("user_id"),
            User.name.label("user_name"),
            Department.id.label("department_id"),
            Department.name.label("department_name"),
            manager.id.label("manager_id"),
            manager.name.label("manager_name"),
            manager.is_active.label("manager_is_active"),
            User.hire_date.label("hire_date"),
            reason.label("reason"),
        )
        .select_from(User)
        .outerjoin(Department, Department.id == User.department_id)
        .outerjoin(manager, manager.id == User.manager_id)
        .where(
            User.is_active.is_(True),
            ~exists().where(
                CycleParticipant.cycle_id == cycle.id,
                CycleParticipant.user_id == User.id,
            ),
        )
    )
    return query, reason


def skip_reason(db: Session, cycle: Cycle, user_id: int) -> Row | None:
    """The row of one active non-participant, or None. Its `reason` is None when they qualify."""
    query, _ = not_in_cycle_query(cycle)
    return db.execute(query.where(User.id == user_id)).first()


# -------------------------------------------------------------- readiness


def check_people(db: Session, cycle: Cycle) -> PeopleCheck:
    """Who would be left out if the cycle opened now (CYC-9). It never blocks the opening.

    Each code lists at most 20 people, then a line that counts the rest. A person with two
    reasons is listed once, under the first one (P19).
    """
    query, reason = not_in_cycle_query(cycle)
    counts = _counts(db, query, reason)

    warnings = [
        *_listed(
            db,
            query.where(reason == USER_WITHOUT_DEPARTMENT),
            USER_WITHOUT_DEPARTMENT,
            counts.get(USER_WITHOUT_DEPARTMENT, 0),
            lambda row: f"{row.user_name} has no department.",
            "more users have no department.",
        ),
        *_listed(
            db,
            query.where(reason == USER_WITHOUT_MANAGER),
            USER_WITHOUT_MANAGER,
            counts.get(USER_WITHOUT_MANAGER, 0),
            lambda row: f"{row.user_name} has no manager.",
            "more users have no manager.",
        ),
        *_listed(
            db,
            query.where(reason == MANAGER_NOT_ACTIVE),
            MANAGER_NOT_ACTIVE,
            counts.get(MANAGER_NOT_ACTIVE, 0),
            lambda row: f"{row.user_name}'s manager, {row.manager_name}, is not active.",
            "more users have a manager who is not active.",
        ),
    ]
    return PeopleCheck(
        warnings=warnings,
        skipped_count=sum(counts.values()),
        too_new_count=counts.get(USER_TOO_NEW, 0),
    )


def count_skipped(db: Session, cycle: Cycle) -> int:
    """How many active users are left out for a reason. Not the ones who only wait to be added."""
    query, reason = not_in_cycle_query(cycle)
    return sum(_counts(db, query, reason).values())


def _counts(db: Session, query: Select, reason: ColumnElement) -> dict[str, int]:
    people = query.where(reason.is_not(None)).subquery()
    rows = db.execute(select(people.c.reason, func.count()).group_by(people.c.reason)).all()
    return {code: count for code, count in rows}


def _listed(
    db: Session, query: Select, code: str, total: int, describe, more: str
) -> list[SnapshotProblem]:
    rows = db.execute(query.order_by(User.id).limit(LISTED_PER_CODE)).all()
    problems = [SnapshotProblem(code, describe(row), user_id=row.user_id) for row in rows]
    if total > LISTED_PER_CODE:
        problems.append(SnapshotProblem(code, f"{total - LISTED_PER_CODE} {more}"))
    return problems


# --------------------------------------------------------------- snapshot


def take_snapshot(
    db: Session, cycle: Cycle, user_ids: Sequence[int] | None = None
) -> None:
    """Make the people who qualify participants, then create their reviews.

    Runs inside the caller's transaction and never commits. With user_ids, only those users
    are handled. Add person uses that. A person who does not qualify is left out without an
    error, so the caller decides whether that is a problem.
    """
    manager = aliased(User)
    qualify: list[ColumnElement[bool]] = [
        User.is_active.is_(True),
        _reason(hire_cutoff(cycle.start_date), manager).is_(None),
    ]
    if user_ids is not None:
        qualify.append(User.id.in_(user_ids))

    try:
        db.execute(
            insert(CycleParticipant).from_select(
                [
                    CycleParticipant.cycle_id,
                    CycleParticipant.user_id,
                    CycleParticipant.department_id,
                    CycleParticipant.manager_id,
                ],
                select(literal(cycle.id), User.id, User.department_id, User.manager_id)
                .select_from(User)
                .outerjoin(manager, manager.id == User.manager_id)
                .where(*qualify),
            )
        )
        _create_self_reviews(db, cycle.id, user_ids)
        create_manager_reviews(db, cycle.id, user_ids)
    except IntegrityError as exc:
        db.rollback()
        if _data_changed(exc):
            raise try_again("Users changed while the cycle was opening. Try again.") from None
        raise


def _create_self_reviews(
    db: Session, cycle_id: int, user_ids: Sequence[int] | None
) -> None:
    people = [CycleParticipant.cycle_id == cycle_id]
    if user_ids is not None:
        people.append(CycleParticipant.user_id.in_(user_ids))
    db.execute(
        insert(Assignment).from_select(
            [
                Assignment.cycle_id,
                Assignment.reviewer_id,
                Assignment.reviewee_id,
                Assignment.review_type,
            ],
            select(
                CycleParticipant.cycle_id,
                CycleParticipant.user_id,
                CycleParticipant.user_id,
                literal(ReviewType.self_, Assignment.review_type.type),
            ).where(*people),
        )
    )


def create_manager_reviews(
    db: Session, cycle_id: int, user_ids: Sequence[int] | None = None
) -> None:
    """Create the manager review and the upward review for each person and their manager.

    A pair gets them only when both are participants (P21). A person whose manager is not in
    the cycle has the self review only. The pairs that already have a review are left alone,
    so this can run again when a manager joins the cycle later.

    With user_ids, only pairs that include one of those users, as the person or as the
    manager, are handled.
    """
    person = aliased(CycleParticipant)
    boss = aliased(CycleParticipant)
    pairs = [person.cycle_id == cycle_id]
    if user_ids is not None:
        pairs.append(or_(person.user_id.in_(user_ids), person.manager_id.in_(user_ids)))

    for review_type, reviewer, reviewee in (
        (ReviewType.manager, boss, person),
        (ReviewType.upward, person, boss),
    ):
        done = exists().where(
            Assignment.cycle_id == cycle_id,
            Assignment.reviewer_id == reviewer.user_id,
            Assignment.reviewee_id == reviewee.user_id,
            Assignment.review_type == review_type,
        )
        db.execute(
            insert(Assignment).from_select(
                [
                    Assignment.cycle_id,
                    Assignment.reviewer_id,
                    Assignment.reviewee_id,
                    Assignment.review_type,
                ],
                select(
                    literal(cycle_id),
                    reviewer.user_id,
                    reviewee.user_id,
                    literal(review_type, Assignment.review_type.type),
                )
                .select_from(person)
                .join(
                    boss,
                    and_(boss.cycle_id == person.cycle_id, boss.user_id == person.manager_id),
                )
                .where(*pairs, ~done),
            )
        )


def _data_changed(exc: IntegrityError) -> bool:
    """True for the two errors that mean a user changed after the readiness check."""
    orig = exc.orig
    return (
        orig is not None
        and bool(orig.args)
        and orig.args[0] in (MYSQL_BAD_NULL, MYSQL_FOREIGN_KEY_FAILS)
    )
