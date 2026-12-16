import enum
from datetime import UTC, date, datetime
from decimal import Decimal

# test
from sqlalchemy import (
    CHAR,
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

# DATETIME(3) on MySQL, like the existing tables. Values are stored as naive UTC.
Timestamp = DateTime().with_variant(mysql.DATETIME(fsp=3), "mysql")


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Role(enum.StrEnum):
    employee = "employee"
    manager = "manager"
    admin = "admin"
    super_admin = "super_admin"


class AuthTokenType(enum.StrEnum):
    verify_email = "verify_email"
    reset_password = "reset_password"


class CycleType(enum.StrEnum):
    annual = "annual"
    midyear = "midyear"


class CycleStatus(enum.StrEnum):
    draft = "draft"
    open = "open"
    closed = "closed"
    finalized = "finalized"


class Department(Base):
    __tablename__ = "departments"
    __table_args__ = (Index("departments_parent_id_idx", "parent_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "departments.id",
            name="departments_parent_id_fkey",
            ondelete="SET NULL",
            onupdate="CASCADE",
        )
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    created_at: Mapped[datetime] = mapped_column(Timestamp, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        Timestamp, default=utcnow, onupdate=utcnow
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(255), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[Role] = mapped_column(
        Enum(Role, name="role", values_callable=lambda e: [m.value for m in e]),
        default=Role.employee,
        server_default=Role.employee.value,
    )
    department_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "departments.id",
            name="users_department_id_fkey",
            ondelete="SET NULL",
            onupdate="CASCADE",
        )
    )
    manager_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "users.id",
            name="users_manager_id_fkey",
            ondelete="SET NULL",
            onupdate="CASCADE",
        )
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # P16: the day the person was hired. Empty for people hired before it was recorded,
    # and an empty date counts as eligible. A cycle uses it to decide who takes part.
    hire_date: Mapped[date | None] = mapped_column(Date)
    email_verified_at: Mapped[datetime | None] = mapped_column(Timestamp)
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(Timestamp, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        Timestamp, default=utcnow, onupdate=utcnow
    )

    department: Mapped[Department | None] = relationship(lazy="joined")
    manager: Mapped["User | None"] = relationship(
        remote_side="User.id", lazy="joined", join_depth=1
    )


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    __table_args__ = (Index("refresh_tokens_user_id_idx", "user_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey(
            "users.id",
            name="refresh_tokens_user_id_fkey",
            ondelete="RESTRICT",
            onupdate="CASCADE",
        )
    )
    token_hash: Mapped[str] = mapped_column(CHAR(64), unique=True)
    user_agent: Mapped[str | None] = mapped_column(String(255))
    expires_at: Mapped[datetime] = mapped_column(Timestamp)
    created_at: Mapped[datetime] = mapped_column(Timestamp, default=utcnow)

    user: Mapped[User] = relationship(lazy="joined")


class AuthToken(Base):
    __tablename__ = "auth_tokens"
    __table_args__ = (Index("auth_tokens_user_id_type_idx", "user_id", "type"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey(
            "users.id",
            name="auth_tokens_user_id_fkey",
            ondelete="RESTRICT",
            onupdate="CASCADE",
        )
    )
    type: Mapped[AuthTokenType] = mapped_column(
        Enum(
            AuthTokenType,
            name="auth_token_type",
            values_callable=lambda e: [m.value for m in e],
        )
    )
    token_hash: Mapped[str] = mapped_column(CHAR(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(Timestamp)
    used_at: Mapped[datetime | None] = mapped_column(Timestamp)
    created_at: Mapped[datetime] = mapped_column(Timestamp, default=utcnow)

    user: Mapped[User] = relationship(lazy="joined")


class Cycle(Base):
    __tablename__ = "cycles"
    __table_args__ = (
        UniqueConstraint("year", "type", name="cycles_year_type_key"),
        # open_marker is 1 for an open cycle and NULL for any other. NULLs never collide in a
        # unique index, so the database allows many non-open cycles but only one open cycle.
        UniqueConstraint("open_marker", name="cycles_one_open_key"),
        CheckConstraint("start_date <= end_date", name="cycles_dates_check"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    type: Mapped[CycleType] = mapped_column(
        Enum(
            CycleType, name="cycle_type", values_callable=lambda e: [m.value for m in e]
        )
    )
    year: Mapped[int] = mapped_column(Integer)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    status: Mapped[CycleStatus] = mapped_column(
        Enum(
            CycleStatus,
            name="cycle_status",
            values_callable=lambda e: [m.value for m in e],
        ),
        default=CycleStatus.draft,
        server_default=CycleStatus.draft.value,
    )
    open_marker: Mapped[int | None] = mapped_column(
        Integer, Computed("CASE WHEN status = 'open' THEN 1 END", persisted=True)
    )


# ------------------------------------------------- question bank and templates (clusters 5, 6)


class QuestionKind(enum.StrEnum):
    rating = "rating"
    text = "text"


class ReviewType(enum.StrEnum):
    self_ = "self"
    manager = "manager"
    peer = "peer"
    upward = "upward"


class Criterion(Base):
    __tablename__ = "criteria"
    __table_args__ = (UniqueConstraint("name_key", name="criteria_name_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    # The name in lower case with all spaces removed. The unique index on it enforces Q1.
    # Lower-casing can make a name up to 3 times longer (one "ß" becomes "ss"), so it has 360.
    name_key: Mapped[str] = mapped_column(String(360))
    description: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(Timestamp, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        Timestamp, default=utcnow, onupdate=utcnow
    )


class Question(Base):
    __tablename__ = "questions"
    __table_args__ = (Index("questions_criterion_id_idx", "criterion_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    criterion_id: Mapped[int] = mapped_column(
        ForeignKey(
            "criteria.id",
            name="questions_criterion_id_fkey",
            ondelete="RESTRICT",
            onupdate="CASCADE",
        )
    )
    text: Mapped[str] = mapped_column(String(500))
    kind: Mapped[QuestionKind] = mapped_column(
        Enum(
            QuestionKind,
            name="question_kind",
            values_callable=lambda e: [m.value for m in e],
        )
    )
    # Set when the question is archived (Q9). NULL means it is not archived.
    archived_at: Mapped[datetime | None] = mapped_column(Timestamp)
    created_at: Mapped[datetime] = mapped_column(Timestamp, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        Timestamp, default=utcnow, onupdate=utcnow
    )

    criterion: Mapped[Criterion] = relationship(lazy="joined")


class Template(Base):
    __tablename__ = "templates"
    __table_args__ = (
        # T1: a cycle owns at most one template for each review type.
        UniqueConstraint(
            "cycle_id", "review_type", name="templates_cycle_id_review_type_key"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # ON DELETE CASCADE: deleting a draft cycle deletes its templates (CYC-8).
    cycle_id: Mapped[int] = mapped_column(
        ForeignKey(
            "cycles.id",
            name="templates_cycle_id_fkey",
            ondelete="CASCADE",
            onupdate="CASCADE",
        )
    )
    review_type: Mapped[ReviewType] = mapped_column(
        Enum(
            ReviewType,
            name="review_type",
            values_callable=lambda e: [m.value for m in e],
        )
    )
    name: Mapped[str] = mapped_column(String(150))
    # T7: the template this one's questions were last copied from.
    copied_from_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "templates.id",
            name="templates_copied_from_id_fkey",
            ondelete="SET NULL",
            onupdate="CASCADE",
        )
    )
    created_at: Mapped[datetime] = mapped_column(Timestamp, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        Timestamp, default=utcnow, onupdate=utcnow
    )

    cycle: Mapped[Cycle] = relationship(lazy="joined")


class TemplateQuestion(Base):
    __tablename__ = "template_questions"
    __table_args__ = (
        Index("template_questions_question_id_idx", "question_id"),
        CheckConstraint(
            "weight IS NULL OR weight >= 1", name="template_questions_weight_check"
        ),
        CheckConstraint("position >= 1", name="template_questions_position_check"),
    )

    # The primary key enforces T3: a question appears at most once in a template.
    template_id: Mapped[int] = mapped_column(
        ForeignKey(
            "templates.id",
            name="template_questions_template_id_fkey",
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        primary_key=True,
    )
    question_id: Mapped[int] = mapped_column(
        ForeignKey(
            "questions.id",
            name="template_questions_question_id_fkey",
            ondelete="RESTRICT",
            onupdate="CASCADE",
        ),
        primary_key=True,
    )
    # 1, 2, 3 and so on inside the template, with no gaps (T4).
    position: Mapped[int] = mapped_column(Integer)
    # A whole number, 1 or more, for a rating question. NULL for a text question (T5).
    weight: Mapped[int | None] = mapped_column(Integer)

    question: Mapped[Question] = relationship(lazy="joined")

    # ------------------------------------------------- participants and assignments (cluster 7)


class AssignmentStatus(enum.StrEnum):
    pending = "pending"
    draft = "draft"
    submitted = "submitted"


class CycleParticipant(Base):
    """One person in one cycle, with the department and manager they had when it opened (C6)."""

    __tablename__ = "cycle_participants"
    __table_args__ = (
        Index("cycle_participants_user_id_idx", "user_id"),
        Index("cycle_participants_department_id_idx", "department_id", "cycle_id"),
        Index("cycle_participants_manager_id_idx", "manager_id", "cycle_id"),
    )

    cycle_id: Mapped[int] = mapped_column(
        ForeignKey(
            "cycles.id",
            name="cycle_participants_cycle_id_fkey",
            ondelete="RESTRICT",
            onupdate="CASCADE",
        ),
        primary_key=True,
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey(
            "users.id",
            name="cycle_participants_user_id_fkey",
            ondelete="RESTRICT",
            onupdate="CASCADE",
        ),
        primary_key=True,
    )
    # Snapshot values. They do not follow later changes to the user.
    department_id: Mapped[int] = mapped_column(
        ForeignKey(
            "departments.id",
            name="cycle_participants_department_id_fkey",
            ondelete="RESTRICT",
            onupdate="CASCADE",
        )
    )
    # There is no foreign key to cycle_participants for the manager. The service checks that the
    # manager is a participant too. The key to users only keeps the id real.
    manager_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "users.id",
            name="cycle_participants_manager_id_fkey",
            ondelete="RESTRICT",
            onupdate="CASCADE",
        )
    )
    created_at: Mapped[datetime] = mapped_column(Timestamp, default=utcnow)


class Assignment(Base):
    """One review to write: the reviewer writes about the reviewee, in one cycle, of one type."""

    __tablename__ = "assignments"
    __table_args__ = (
        # P3: the same review is never assigned twice.
        UniqueConstraint(
            "cycle_id",
            "reviewer_id",
            "reviewee_id",
            "review_type",
            name="assignments_cycle_reviewer_reviewee_type_key",
        ),
        ForeignKeyConstraint(
            ["cycle_id", "reviewer_id"],
            ["cycle_participants.cycle_id", "cycle_participants.user_id"],
            name="assignments_reviewer_fkey",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["cycle_id", "reviewee_id"],
            ["cycle_participants.cycle_id", "cycle_participants.user_id"],
            name="assignments_reviewee_fkey",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        # The cycle must have a template of this type. There is no template_id column.
        ForeignKeyConstraint(
            ["cycle_id", "review_type"],
            ["templates.cycle_id", "templates.review_type"],
            name="assignments_template_fkey",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        CheckConstraint(
            "(review_type = 'self' AND reviewer_id = reviewee_id)"
            " OR (review_type <> 'self' AND reviewer_id <> reviewee_id)",
            name="assignments_people_check",
        ),
        CheckConstraint(
            "(status = 'submitted' AND submitted_at IS NOT NULL) OR (status <> 'submitted' AND submitted_at IS NULL)",
            name="assignments_submitted_at_check",
        ),
        Index("assignments_reviewee_idx", "cycle_id", "reviewee_id", "review_type"),
        Index("assignments_type_status_idx", "cycle_id", "review_type", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cycle_id: Mapped[int] = mapped_column(Integer)
    reviewer_id: Mapped[int] = mapped_column(Integer)
    reviewee_id: Mapped[int] = mapped_column(Integer)
    review_type: Mapped[ReviewType] = mapped_column(
        Enum(
            ReviewType,
            name="review_type",
            values_callable=lambda e: [m.value for m in e],
        )
    )
    status: Mapped[AssignmentStatus] = mapped_column(
        Enum(
            AssignmentStatus,
            name="assignment_status",
            values_callable=lambda e: [m.value for m in e],
        ),
        default=AssignmentStatus.pending,
        server_default=AssignmentStatus.pending.value,
    )
    # Set exactly when the status is submitted (W8).
    submitted_at: Mapped[datetime | None] = mapped_column(Timestamp)
    created_at: Mapped[datetime] = mapped_column(Timestamp, default=utcnow)


class Answer(Base):
    """The saved answer to one question of one assignment. Cluster 8 writes and reads it."""

    __tablename__ = "answers"
    __table_args__ = (
        Index("answers_question_id_idx", "question_id"),
        CheckConstraint(
            "rating IS NULL OR (rating >= 1 AND rating <= 5)",
            name="answers_rating_check",
        ),
    )

    # The database removes the answers when their assignment is removed.
    assignment_id: Mapped[int] = mapped_column(
        ForeignKey(
            "assignments.id",
            name="answers_assignment_id_fkey",
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        primary_key=True,
    )
    question_id: Mapped[int] = mapped_column(
        ForeignKey(
            "questions.id",
            name="answers_question_id_fkey",
            ondelete="RESTRICT",
            onupdate="CASCADE",
        ),
        primary_key=True,
    )
    rating: Mapped[int | None] = mapped_column(SmallInteger)
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(Timestamp, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        Timestamp, default=utcnow, onupdate=utcnow
    )


# --------------------------------------------------------- audit log (cluster 11)


class AuditTable(enum.StrEnum):
    """The tables an audit row can be about (L4). The column is VARCHAR, not ENUM.

    A new table means one new member here. A MySQL ENUM would need an ALTER TABLE for
    every new value. On a table that only grows, that can rebuild millions of rows.
    """

    users = "users"
    departments = "departments"
    cycles = "cycles"
    criteria = "criteria"
    questions = "questions"
    cycle_participants = "cycle_participants"
    assignments = "assignments"
    score_weights = "score_weights"
    results = "results"
    reward_proposals = "reward_proposals"


class AuditAction(enum.StrEnum):
    """What happened. services/audit.py says which action fits which table."""

    create = "create"
    update = "update"
    delete = "delete"
    rename = "rename"
    move = "move"
    deactivate = "deactivate"
    reactivate = "reactivate"
    move_users = "move_users"
    change_end_date = "change_end_date"
    open = "open"
    close = "close"
    reopen = "reopen"
    finalize = "finalize"
    archive = "archive"
    unarchive = "unarchive"
    add = "add"
    refresh = "refresh"
    add_peer = "add_peer"
    remove_peer = "remove_peer"
    submit = "submit"
    adjust = "adjust"
    approve = "approve"
    reject = "reject"
    reverse = "reverse"
    change_role = "change_role"
    change_manager = "change_manager"
    reset_password = "reset_password"


class AuditLog(Base):
    """One change to one record (L2). Rows are only added (L1).

    Triggers made by migration 0007 refuse every UPDATE and DELETE on this table. The
    foreign key to users is RESTRICT on both actions. InnoDB runs a cascade without
    firing triggers, so a CASCADE here would change audit rows past the triggers.
    """

    __tablename__ = "audit_log"
    __table_args__ = (
        # AUD-3: the history of one record, in order.
        Index("audit_log_record_idx", "table_name", "record_key", "id"),
        # AUD-2: filter by who made the change. It also serves the foreign key.
        Index("audit_log_actor_id_idx", "actor_id", "id"),
        # AUD-2: filter by date range.
        Index("audit_log_created_at_idx", "created_at", "id"),
        # The rows that one change wrote together.
        Index("audit_log_change_id_idx", "change_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(Timestamp, default=utcnow)
    # L3: every row names a user. Users are never deleted (U2), so the key always holds.
    actor_id: Mapped[int] = mapped_column(
        ForeignKey(
            "users.id",
            name="audit_log_actor_id_fkey",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        )
    )
    table_name: Mapped[str] = mapped_column(String(64))
    # The record's primary key as text: "12", or "12:34" for a two-column key.
    record_key: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64))
    # Only the fields that changed. A reason, when there is one, is in new_values (L2).
    old_values: Mapped[dict | None] = mapped_column(JSON)
    new_values: Mapped[dict | None] = mapped_column(JSON)
    # The same value on every row written by one transaction, such as opening a cycle
    # and the questions it archived.
    change_id: Mapped[str] = mapped_column(CHAR(32))

    hidden_from: Mapped[list["AuditLogHidden"]] = relationship(
        lazy="raise", passive_deletes="all"
    )


class AuditLogHidden(Base):
    """A person who must not read one audit row (V4, V6).

    Some rows name who writes a peer or upward review about someone. That someone may be
    an admin, and an admin reads the log. Each row here hides one audit row from one
    person. Rows are only added, like the audit rows themselves.
    """

    __tablename__ = "audit_log_hidden_from"
    __table_args__ = (Index("audit_log_hidden_from_user_id_idx", "user_id"),)

    audit_log_id: Mapped[int] = mapped_column(
        ForeignKey(
            "audit_log.id",
            name="audit_log_hidden_from_audit_log_id_fkey",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        primary_key=True,
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey(
            "users.id",
            name="audit_log_hidden_from_user_id_fkey",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        primary_key=True,
    )

# ------------------------------------------------------ scoring and rewards (clusters 9, 10)


class ScoreGroup(enum.StrEnum):
    """S4: a participant is in the managers group if another participant lists them as manager."""

    without_reports = "without_reports"
    managers = "managers"


class ProposalStatus(enum.StrEnum):
    proposed = "proposed"
    approved = "approved"
    rejected = "rejected"


def _enum(cls: type[enum.Enum], name: str) -> Enum:
    return Enum(cls, name=name, values_callable=lambda e: [m.value for m in e])


# A score from 1.00 to 5.00, with 2 decimals.
Score = Numeric(3, 2)


class ScoreWeight(Base):
    """How much one review type counts for one group of a cycle (S7).

    A cycle without rows uses the PDF defaults (S8).
    """

    __tablename__ = "score_weights"
    __table_args__ = (CheckConstraint("weight >= 0 AND weight <= 100", name="score_weights_weight_check"),)

    cycle_id: Mapped[int] = mapped_column(
        ForeignKey("cycles.id", name="score_weights_cycle_id_fkey", ondelete="CASCADE", onupdate="CASCADE"),
        primary_key=True,
    )
    score_group: Mapped[ScoreGroup] = mapped_column(_enum(ScoreGroup, "score_group"), primary_key=True)
    review_type: Mapped[ReviewType] = mapped_column(_enum(ReviewType, "review_type"), primary_key=True)
    weight: Mapped[int] = mapped_column(SmallInteger)


class Result(Base):
    """The result of one participant in one cycle (SCR-3).

    The final score is the adjusted score when HR adjusted it (S10), otherwise the calculated one.
    """

    __tablename__ = "results"
    __table_args__ = (
        ForeignKeyConstraint(
            ["cycle_id", "user_id"],
            ["cycle_participants.cycle_id", "cycle_participants.user_id"],
            name="results_participant_fkey",
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        CheckConstraint("calculated_score >= 1 AND calculated_score <= 5", name="results_calculated_score_check"),
        CheckConstraint(
            "adjusted_score IS NULL OR (adjusted_score >= 1 AND adjusted_score <= 5)",
            name="results_adjusted_score_check",
        ),
        CheckConstraint(
            "review_types_included >= 1 AND review_types_included <= 4", name="results_types_included_check"
        ),
        CheckConstraint(
            "(adjusted_score IS NULL AND adjustment_reason IS NULL AND adjusted_by IS NULL AND adjusted_at IS NULL)"
            " OR (adjusted_score IS NOT NULL AND adjustment_reason IS NOT NULL"
            " AND adjusted_by IS NOT NULL AND adjusted_at IS NOT NULL)",
            name="results_adjustment_check",
        ),
        Index("results_adjusted_by_idx", "adjusted_by"),
    )

    cycle_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    score_group: Mapped[ScoreGroup] = mapped_column(_enum(ScoreGroup, "score_group"))
    calculated_score: Mapped[Decimal] = mapped_column(Score)
    review_types_included: Mapped[int] = mapped_column(SmallInteger)
    adjusted_score: Mapped[Decimal | None] = mapped_column(Score)
    adjustment_reason: Mapped[str | None] = mapped_column(String(500))
    adjusted_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", name="results_adjusted_by_fkey", ondelete="RESTRICT", onupdate="RESTRICT")
    )
    adjusted_at: Mapped[datetime | None] = mapped_column(Timestamp)
    calculated_at: Mapped[datetime] = mapped_column(Timestamp, default=utcnow)

    @property
    def final_score(self) -> Decimal:
        return self.calculated_score if self.adjusted_score is None else self.adjusted_score


class RewardRule(Base):
    """A reward band (RW1): from min_score (included) to max_score (excluded, except 5.00)."""

    __tablename__ = "reward_rules"
    __table_args__ = (
        CheckConstraint(
            "min_score >= 1 AND max_score <= 5 AND min_score < max_score", name="reward_rules_range_check"
        ),
        CheckConstraint(
            "manager_raise_amount >= 0 AND manager_bonus_amount >= 0"
            " AND employee_raise_amount >= 0 AND employee_bonus_amount >= 0",
            name="reward_rules_amount_check",
        ),
        Index("reward_rules_cycle_id_idx", "cycle_id", "min_score"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cycle_id: Mapped[int] = mapped_column(
        ForeignKey("cycles.id", name="reward_rules_cycle_id_fkey", ondelete="CASCADE", onupdate="CASCADE")
    )
    min_score: Mapped[Decimal] = mapped_column(Score)
    max_score: Mapped[Decimal] = mapped_column(Score)
    # Whole shekels. People with the manager role get the manager amounts; everyone else the employee ones.
    manager_raise_amount: Mapped[int] = mapped_column(Integer)
    manager_bonus_amount: Mapped[int] = mapped_column(Integer)
    employee_raise_amount: Mapped[int] = mapped_column(Integer)
    employee_bonus_amount: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(Timestamp, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(Timestamp, default=utcnow, onupdate=utcnow)


class RewardProposal(Base):
    """One suggested raise and bonus for one person in one finalized cycle (RW4)."""

    __tablename__ = "reward_proposals"
    __table_args__ = (
        UniqueConstraint("cycle_id", "user_id", name="reward_proposals_cycle_id_user_id_key"),
        ForeignKeyConstraint(
            ["cycle_id", "user_id"],
            ["results.cycle_id", "results.user_id"],
            name="reward_proposals_result_fkey",
            ondelete="RESTRICT",
            onupdate="CASCADE",
        ),
        CheckConstraint(
            "raise_amount >= 0 AND bonus_amount >= 0 AND band_raise_amount >= 0 AND band_bonus_amount >= 0",
            name="reward_proposals_amount_check",
        ),
        CheckConstraint("score >= 1 AND score <= 5", name="reward_proposals_score_check"),
        CheckConstraint(
            "(status = 'proposed' AND decided_by IS NULL AND decided_at IS NULL)"
            " OR (status <> 'proposed' AND decided_by IS NOT NULL AND decided_at IS NOT NULL)",
            name="reward_proposals_decision_check",
        ),
        Index("reward_proposals_reward_rule_id_idx", "reward_rule_id"),
        Index("reward_proposals_decided_by_idx", "decided_by"),
        Index("reward_proposals_adjusted_by_idx", "adjusted_by"),
        Index("reward_proposals_status_idx", "cycle_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cycle_id: Mapped[int] = mapped_column(Integer)
    user_id: Mapped[int] = mapped_column(Integer)
    reward_rule_id: Mapped[int] = mapped_column(
        ForeignKey(
            "reward_rules.id", name="reward_proposals_reward_rule_id_fkey", ondelete="RESTRICT", onupdate="CASCADE"
        )
    )
    # The score the band was chosen by: the adjusted one when there is one (RW4).
    score: Mapped[Decimal] = mapped_column(Score)
    # The band's values when the proposal was made, and the current values (RWD-7).
    band_raise_amount: Mapped[int] = mapped_column(Integer)
    band_bonus_amount: Mapped[int] = mapped_column(Integer)
    raise_amount: Mapped[int] = mapped_column(Integer)
    bonus_amount: Mapped[int] = mapped_column(Integer)
    status: Mapped[ProposalStatus] = mapped_column(
        _enum(ProposalStatus, "proposal_status"),
        default=ProposalStatus.proposed,
        server_default=ProposalStatus.proposed.value,
    )
    decided_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", name="reward_proposals_decided_by_fkey", ondelete="RESTRICT", onupdate="RESTRICT")
    )
    decided_at: Mapped[datetime | None] = mapped_column(Timestamp)
    # The reason of the last adjustment or reversal (RW6, RW8).
    reason: Mapped[str | None] = mapped_column(String(500))
    adjusted_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", name="reward_proposals_adjusted_by_fkey", ondelete="RESTRICT", onupdate="RESTRICT")
    )
    adjusted_at: Mapped[datetime | None] = mapped_column(Timestamp)
    created_at: Mapped[datetime] = mapped_column(Timestamp, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(Timestamp, default=utcnow, onupdate=utcnow)
