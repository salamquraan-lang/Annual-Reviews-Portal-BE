"""A small open cycle for the tests that read participants and assignments.

Ann manages Bob and Cy. Dee has no manager. Ann and Bob are in Engineering, Cy is in Sales, and
Dee is in the department the review builder gives everyone ("Review staff"). The department and
the manager are the snapshot values, which is what the lists show.
"""

from dataclasses import dataclass
from datetime import date

import pytest
from sqlalchemy import select, update

from app.models import (
    AssignmentStatus,
    Cycle,
    CycleParticipant,
    CycleStatus,
    CycleType,
    Department,
    ReviewType,
    Role,
    User,
)
from tests.review_helpers import Q


def _questions(label):
    """One question per template. The criterion names must differ, because they are unique."""
    return (Q(f"{label} skills", f"A question of the {label} review."),)


@dataclass
class World:
    cycle: object
    ann: User
    bob: User
    cy: User
    dee: User
    engineering: Department
    sales: Department
    staff: Department
    # Assignment ids by name, in the order they were created.
    ids: dict[str, int]


def set_snapshot(db, cycle, user, *, department=None, manager=None):
    """Change the snapshot row of one person. The live user row is not touched."""
    values = {}
    if department is not None:
        values["department_id"] = department.id
    if manager is not None:
        values["manager_id"] = manager.id
    db.execute(
        update(CycleParticipant)
        .where(
            CycleParticipant.cycle_id == cycle.id, CycleParticipant.user_id == user.id
        )
        .values(**values)
    )
    db.commit()


def closed_cycle_with(db, user, department):
    """An older, closed cycle that has one participant. Only one cycle may be open."""
    cycle = Cycle(
        name="Annual 2025",
        type=CycleType.annual,
        year=2025,
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        status=CycleStatus.closed,
    )
    db.add(cycle)
    db.flush()
    db.add(
        CycleParticipant(
            cycle_id=cycle.id,
            user_id=user.id,
            department_id=department.id,
            manager_id=None,
        )
    )
    db.commit()
    return cycle


@pytest.fixture
def world(db, make_review, make_user, make_department) -> World:
    ann = make_user(name="Ann Adams", email="ann@example.test", role=Role.manager)
    bob = make_user(name="Bob Brown", email="bob@example.test")
    cy = make_user(name="Cy Clark", email="cy@example.test")
    dee = make_user(name="Dee Dunn", email="dee@example.test")
    engineering = make_department("Engineering")
    sales = make_department("Sales")

    ids: dict[str, int] = {}
    first = make_review(
        ReviewType.self_,
        AssignmentStatus.pending,
        reviewer=ann,
        questions=_questions("self"),
    )
    cycle = first.cycle
    ids["self_ann"] = first.id
    for name, person in (("bob", bob), ("cy", cy), ("dee", dee)):
        ids[f"self_{name}"] = make_review(
            ReviewType.self_, cycle=cycle, reviewer=person, questions=_questions("self")
        ).id
    ids["manager_ann_bob"] = make_review(
        ReviewType.manager,
        cycle=cycle,
        reviewer=ann,
        reviewee=bob,
        questions=_questions("manager"),
    ).id
    ids["upward_bob_ann"] = make_review(
        ReviewType.upward,
        cycle=cycle,
        reviewer=bob,
        reviewee=ann,
        questions=_questions("upward"),
    ).id
    ids["peer_bob_cy"] = make_review(
        ReviewType.peer,
        cycle=cycle,
        reviewer=bob,
        reviewee=cy,
        questions=_questions("peer"),
    ).id
    ids["peer_cy_bob"] = make_review(
        ReviewType.peer,
        cycle=cycle,
        reviewer=cy,
        reviewee=bob,
        questions=_questions("peer"),
    ).id

    staff = db.scalars(
        select(Department).where(Department.name == "Review staff")
    ).one()
    set_snapshot(db, cycle, ann, department=engineering)
    set_snapshot(db, cycle, bob, department=engineering, manager=ann)
    set_snapshot(db, cycle, cy, department=sales, manager=ann)
    return World(cycle, ann, bob, cy, dee, engineering, sales, staff, ids)
