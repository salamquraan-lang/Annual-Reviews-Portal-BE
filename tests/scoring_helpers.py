"""Fixtures and helpers shared by the scoring and reward tests (clusters 9 and 10).

Writing reviews (cluster 8) has no API yet, so the reviews and their answers are put straight into
the database. Everything else goes through the API.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Answer,
    Assignment,
    AssignmentStatus,
    Criterion,
    Cycle,
    CycleParticipant,
    CycleStatus,
    CycleType,
    Department,
    Question,
    QuestionKind,
    ReviewType,
    Role,
    Template,
    TemplateQuestion,
    User,
    utcnow,
)
from app.services import question_bank, scoring
from app.services import templates as template_service
from tests.conftest import PASSWORD_HASH, bearer

SELF, MANAGER, PEER, UPWARD = ReviewType.self_, ReviewType.manager, ReviewType.peer, ReviewType.upward


@dataclass
class Form:
    """The questions of one cycle's templates: two rating questions and one text question."""

    communication: Criterion
    delivery: Criterion
    clear: Question  # rating, Communication, weight 1
    on_time: Question  # rating, Delivery, weight 3
    notes: Question  # text, Communication


class World:
    """Shortcuts that build cycles, people and submitted reviews straight in the database."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.department = Department(name="Engineering")
        db.add(self.department)
        db.commit()
        self._years = 2020
        self.form: Form | None = None

    # -- people

    def user(self, name: str, role: Role = Role.employee) -> User:
        email = name.lower().replace(" ", ".") + "@example.test"
        user = User(
            name=name,
            email=email,
            password_hash=PASSWORD_HASH,
            role=role,
            is_active=True,
            email_verified_at=utcnow(),
            must_change_password=False,
            department_id=self.department.id,
        )
        self.db.add(user)
        self.db.commit()
        return user

    def headers(self, user: User) -> dict[str, str]:
        return bearer(user)

    # -- cycles and forms

    def _criterion(self, name: str) -> Criterion:
        found = self.db.scalar(select(Criterion).where(Criterion.name_key == question_bank.name_key(name)))
        if found:
            return found
        criterion = Criterion(name=name, name_key=question_bank.name_key(name))
        self.db.add(criterion)
        self.db.flush()
        return criterion

    def _question(self, criterion: Criterion, text: str, kind: QuestionKind) -> Question:
        question = Question(criterion_id=criterion.id, text=text, kind=kind)
        self.db.add(question)
        self.db.flush()
        return question

    def cycle(self, status: CycleStatus = CycleStatus.closed, **overrides) -> Cycle:
        """A cycle whose four templates hold the same three questions."""
        self._years += 1
        values = {
            "name": f"Annual {self._years}",
            "type": CycleType.annual,
            "year": self._years,
            "start_date": date(self._years, 1, 1),
            "end_date": date(self._years, 12, 31),
            "status": status,
        } | overrides
        cycle = Cycle(**values)
        self.db.add(cycle)
        self.db.flush()
        template_service.create_default_templates(self.db, cycle)
        if self.form is None:
            communication = self._criterion("Communication")
            delivery = self._criterion("Delivery")
            self.form = Form(
                communication=communication,
                delivery=delivery,
                clear=self._question(communication, "Explains ideas clearly.", QuestionKind.rating),
                on_time=self._question(delivery, "Delivers on time.", QuestionKind.rating),
                notes=self._question(communication, "Anything else?", QuestionKind.text),
            )
        for template in self.db.scalars(select(Template).where(Template.cycle_id == cycle.id)):
            for position, (question, weight) in enumerate(
                ((self.form.clear, 1), (self.form.on_time, 3), (self.form.notes, None)), start=1
            ):
                self.db.add(
                    TemplateQuestion(template_id=template.id, question_id=question.id, position=position, weight=weight)
                )
        self.db.commit()
        return cycle

    def set_status(self, cycle: Cycle, status: CycleStatus) -> None:
        self.db.get(Cycle, cycle.id).status = status
        self.db.commit()

    # -- participants and reviews

    def join(self, cycle: Cycle, user: User, manager: User | None = None) -> None:
        self.db.add(
            CycleParticipant(
                cycle_id=cycle.id,
                user_id=user.id,
                department_id=self.department.id,
                manager_id=manager.id if manager else None,
            )
        )
        self.db.commit()

    def review(
        self,
        cycle: Cycle,
        reviewer: User,
        reviewee: User,
        review_type: ReviewType,
        clear: int | None,
        on_time: int | None,
        comment: str | None = None,
        notes: str | None = None,
        submitted: bool = True,
    ) -> Assignment:
        """One review with its answers. `clear` counts once and `on_time` three times (S1)."""
        assignment = Assignment(
            cycle_id=cycle.id,
            reviewer_id=reviewer.id,
            reviewee_id=reviewee.id,
            review_type=review_type,
            status=AssignmentStatus.submitted if submitted else AssignmentStatus.draft,
            submitted_at=utcnow() if submitted else None,
        )
        self.db.add(assignment)
        self.db.flush()
        form = self.form
        assert form is not None
        answers = [
            (form.clear.id, clear, comment),
            (form.on_time.id, on_time, None),
            (form.notes.id, None, notes),
        ]
        for question_id, rating, text in answers:
            if rating is not None or text is not None:
                self.db.add(Answer(assignment_id=assignment.id, question_id=question_id, rating=rating, comment=text))
        self.db.commit()
        return assignment

    def calculate(self, cycle: Cycle) -> int:
        """What closing the cycle will do once services.cycles calls scoring.calculate_results."""
        stored = scoring.calculate_results(self.db, self.db.get(Cycle, cycle.id))
        self.db.commit()
        return stored

    def result_count(self, cycle: Cycle) -> int:
        from app.models import Result

        return self.db.scalar(select(func.count()).select_from(Result).where(Result.cycle_id == cycle.id)) or 0


@pytest.fixture
def world(db: Session) -> World:
    return World(db)


@pytest.fixture
def admin_user(world: World) -> User:
    return world.user("Ada Admin", Role.admin)


@pytest.fixture
def admin_headers(world: World, admin_user: User) -> dict[str, str]:
    return world.headers(admin_user)


@dataclass
class Team:
    """A manager with three reports, who all review each other: enough for peer and upward scores.

    Each report gets a self review, a manager review and 3 peer reviews (from the other two reports
    and from Pia, a peer in another team). The manager gets 3 upward reviews.
    """

    cycle: Cycle
    boss: User  # manages the manager
    manager: User
    reports: list[User]
    outsider: User


def make_team(world: World, status: CycleStatus = CycleStatus.closed) -> Team:
    cycle = world.cycle(status)
    boss = world.user("Bea Boss", Role.manager)
    manager = world.user("Max Manager", Role.manager)
    reports = [world.user("Ann Report"), world.user("Ben Report"), world.user("Cal Report")]
    outsider = world.user("Pia Peer")
    world.join(cycle, boss)
    world.join(cycle, manager, boss)
    world.join(cycle, outsider, boss)
    for report in reports:
        world.join(cycle, report, manager)
    return Team(cycle=cycle, boss=boss, manager=manager, reports=reports, outsider=outsider)


def D(value: str) -> Decimal:
    return Decimal(value)


__all__ = ["MANAGER", "PEER", "SELF", "UPWARD", "D", "Team", "World", "make_team"]
