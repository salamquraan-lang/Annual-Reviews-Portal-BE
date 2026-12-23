"""Scoring and results (cluster 9): score weights, calculating results, reading and adjusting them.

The scores are worked out with exact fractions and rounded once, to 2 decimals, for display and
storage (S6). Only the final score is stored (in `results`). The per-type and per-criterion scores
of a breakdown are worked out again from the submitted answers, which cannot change any more (W8).

This module does not import services.cycles, so services.cycles can call it from its hooks.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

from sqlalchemy import Row, and_, delete, func, select
from sqlalchemy.orm import Session, aliased

from app.errors import AppError
from app.models import (
    Answer,
    Assignment,
    AssignmentStatus,
    Criterion,
    Cycle,
    CycleParticipant,
    CycleStatus,
    Department,
    ProposalStatus,
    Question,
    QuestionKind,
    Result,
    ReviewType,
    RewardProposal,
    ScoreGroup,
    ScoreWeight,
    Template,
    TemplateQuestion,
    User,
    utcnow,
)
from app.services import templates
from app.sorting import ResultSort, SortDir, sort_clauses

CYCLE_NOT_FOUND = "CYCLE_NOT_FOUND"
WEIGHTS_LOCKED = "SCORE_WEIGHTS_LOCKED"
WEIGHTS_INVALID = "SCORE_WEIGHTS_INVALID"
RESULTS_NOT_AVAILABLE = "RESULTS_NOT_AVAILABLE"
RESULTS_FROZEN = "RESULTS_FROZEN"
RESULT_NOT_FOUND = "RESULT_NOT_FOUND"
PARTICIPANT_NOT_FOUND = "PARTICIPANT_NOT_FOUND"
TEAM_MEMBER_NOT_FOUND = "TEAM_MEMBER_NOT_FOUND"
OWN_RESULT = "OWN_RESULT"

# Codes of the problems that stop a cycle from opening (for services.cycles._template_problems).
WEIGHTS_SUM = "SCORE_WEIGHTS_SUM"
WEIGHTS_UPWARD = "SCORE_WEIGHTS_UPWARD"

CENT = Decimal("0.01")
TOTAL = 100

# The order review types are shown in.
REVIEW_TYPES = (ReviewType.self_, ReviewType.manager, ReviewType.peer, ReviewType.upward)

# S8: the default weights of a new cycle. Admins can change them per cycle.
DEFAULT_WEIGHTS: dict[ScoreGroup, dict[ReviewType, int]] = {
    ScoreGroup.without_reports: {
        ReviewType.self_: 25,
        ReviewType.manager: 55,
        ReviewType.peer: 20,
        ReviewType.upward: 0,
    },
    ScoreGroup.managers: {
        ReviewType.self_: 25,
        ReviewType.manager: 40,
        ReviewType.peer: 20,
        ReviewType.upward: 15,
    },
}

# S2 and R6: a peer or upward score exists only with at least 3 submitted reviews.
MIN_RESPONSES = {
    ReviewType.self_: 1,
    ReviewType.manager: 1,
    ReviewType.peer: 3,
    ReviewType.upward: 3,
}

Weights = dict[ScoreGroup, dict[ReviewType, int]]


# ------------------------------------------------------------------ the math
# Plain functions over plain values, so they can be tested without a database.


def round_score(value: Fraction) -> Decimal:
    """S6: 2 decimals, halves rounded up (3.125 becomes 3.13)."""
    return (Decimal(value.numerator) / Decimal(value.denominator)).quantize(CENT, rounding=ROUND_HALF_UP)


def weighted_average(pairs: Iterable[tuple[int, int]]) -> Fraction | None:
    """S1: the average of the ratings, each counted by its weight. None when there is nothing to count."""
    total = Fraction(0)
    weight_sum = 0
    for rating, weight in pairs:
        total += rating * weight
        weight_sum += weight
    return None if weight_sum == 0 else total / weight_sum


@dataclass
class TypeScore:
    review_type: ReviewType
    weight: int
    # Submitted reviews of this type that have at least one rating.
    responses: int
    # None when there are too few responses (S2).
    score: Fraction | None

    @property
    def available(self) -> bool:
        return self.score is not None

    @property
    def included(self) -> bool:
        """Counted in the final score: it has a score and a weight above 0 (S3)."""
        return self.score is not None and self.weight > 0


def type_scores(review_scores: dict[ReviewType, list[Fraction]], weights: dict[ReviewType, int]) -> list[TypeScore]:
    """S2: each type's score is the plain average of its review scores."""
    result = []
    for review_type in REVIEW_TYPES:
        scores = review_scores.get(review_type, [])
        enough = len(scores) >= MIN_RESPONSES[review_type]
        result.append(
            TypeScore(
                review_type=review_type,
                weight=weights[review_type],
                responses=len(scores),
                score=sum(scores, Fraction(0)) / len(scores) if enough else None,
            )
        )
    return result


def final_score(types: Sequence[TypeScore]) -> Fraction | None:
    """S3: the weighted average of the included types. A missing type is left out, not counted as 0.

    None when no type is included (S5).
    """
    return weighted_average((t.score, t.weight) for t in types if t.included)  # type: ignore[misc]


def weight_problems_of(weights: Weights) -> list[tuple[str, str]]:
    """S7: each group adds up to 100, and the upward weight is 0 for people without reports."""
    problems = []
    for group, label in ((ScoreGroup.without_reports, "people without reports"), (ScoreGroup.managers, "managers")):
        total = sum(weights[group].values())
        if total != TOTAL:
            problems.append((WEIGHTS_SUM, f"The weights for {label} add up to {total}, not 100."))
    if weights[ScoreGroup.without_reports][ReviewType.upward] != 0:
        problems.append((WEIGHTS_UPWARD, "The upward weight must be 0 for people without reports."))
    return problems


# ------------------------------------------------------------------ helpers


def _cycle(db: Session, cycle_id: int) -> Cycle:
    cycle = db.get(Cycle, cycle_id)
    if cycle is None:
        raise AppError(404, CYCLE_NOT_FOUND, "Cycle not found.")
    return cycle


def _lock_cycle(db: Session, cycle_id: int) -> Cycle:
    cycle = templates.lock_cycles(db, [cycle_id]).get(cycle_id)
    if cycle is None:
        raise AppError(404, CYCLE_NOT_FOUND, "Cycle not found.")
    return cycle


def _audit(db: Session, actor_id: int, action: str, table: str, record_id: str, details: dict | None = None) -> None:
    # TODO(C12): write the audit_log row here, inside the caller's transaction (before commit).
    # The audit log is cluster 11. Same stub as in services/cycles.py.
    return None


def _results_readable(cycle: Cycle) -> None:
    # S12: admins see results from the close onward.
    if cycle.status not in (CycleStatus.closed, CycleStatus.finalized):
        raise AppError(
            409, RESULTS_NOT_AVAILABLE, f"The cycle is {cycle.status.value}. Results exist once it is closed."
        )


def _finalized(cycle: Cycle) -> None:
    # S12: employees and managers see results only after finalization.
    if cycle.status != CycleStatus.finalized:
        raise AppError(
            409, RESULTS_NOT_AVAILABLE, f"The cycle is {cycle.status.value}. Results are shown once it is finalized."
        )


def _plain(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


# ------------------------------------------------------------------ weights


@dataclass
class WeightsView:
    cycle: Cycle
    weights: Weights
    # S9: weights change while the cycle is a draft or open.
    editable: bool


def weights_of(db: Session, cycle_id: int) -> Weights:
    """The stored weights of a cycle, or the PDF defaults where none are stored (S8)."""
    weights = {group: dict(values) for group, values in DEFAULT_WEIGHTS.items()}
    for row in db.scalars(select(ScoreWeight).where(ScoreWeight.cycle_id == cycle_id)):
        weights[row.score_group][row.review_type] = row.weight
    return weights


def _weights_view(db: Session, cycle: Cycle) -> WeightsView:
    return WeightsView(
        cycle=cycle,
        weights=weights_of(db, cycle.id),
        editable=cycle.status in (CycleStatus.draft, CycleStatus.open),
    )


def _store_weights(db: Session, cycle_id: int, weights: Weights) -> None:
    db.execute(delete(ScoreWeight).where(ScoreWeight.cycle_id == cycle_id))
    db.add_all(
        ScoreWeight(cycle_id=cycle_id, score_group=group, review_type=review_type, weight=weight)
        for group, values in weights.items()
        for review_type, weight in values.items()
    )
    db.flush()


def get_weights(db: Session, cycle_id: int) -> WeightsView:
    """SCR-1."""
    return _weights_view(db, _cycle(db, cycle_id))


def set_weights(db: Session, actor_id: int, cycle_id: int, weights: Weights) -> WeightsView:
    """SCR-2. Replaces all eight weights of the cycle."""
    cycle = _lock_cycle(db, cycle_id)
    if cycle.status not in (CycleStatus.draft, CycleStatus.open):
        raise AppError(
            409, WEIGHTS_LOCKED, f"The cycle is {cycle.status.value}. Score weights are locked once it closes."
        )
    problems = weight_problems_of(weights)
    if problems:
        raise AppError(
            400,
            WEIGHTS_INVALID,
            "The score weights are invalid.",
            details=[{"code": code, "message": message} for code, message in problems],
        )

    old = weights_of(db, cycle.id)
    _store_weights(db, cycle.id, weights)
    if cycle.status == CycleStatus.open:
        # S9: a change in an open cycle writes an audit row.
        _audit(
            db,
            actor_id,
            "update",
            "score_weights",
            str(cycle.id),
            {"old": _weights_json(old), "new": _weights_json(weights)},
        )
    db.commit()
    return _weights_view(db, cycle)


def _weights_json(weights: Weights) -> dict:
    return {group.value: {rt.value: weight for rt, weight in values.items()} for group, values in weights.items()}


# Hooks for services.cycles. Each runs inside the caller's transaction and never commits.


def create_default_weights(db: Session, cycle: Cycle) -> None:
    """S8, for services.cycles._create_default_templates: store the PDF defaults for a new cycle."""
    _store_weights(db, cycle.id, DEFAULT_WEIGHTS)


def copy_weights(db: Session, source: Cycle, cycle: Cycle) -> None:
    """S8, for services.cycles._copy_contents: a copied cycle gets the source's weights."""
    _store_weights(db, cycle.id, weights_of(db, source.id))


def weight_problems(db: Session, cycle: Cycle) -> list[tuple[str, str]]:
    """R7, for services.cycles._template_problems: (code, message) for each rule the weights break."""
    return weight_problems_of(weights_of(db, cycle.id))


# ------------------------------------------------------------- calculation


@dataclass
class Breakdown:
    user_id: int
    group: ScoreGroup
    types: list[TypeScore]
    # (criterion id, score), in criterion id order. Only criteria rated in an included type.
    criteria: list[tuple[int, Fraction]]
    final: Fraction | None

    @property
    def types_included(self) -> int:
        return sum(1 for t in self.types if t.included)


def _participants(db: Session, cycle_id: int) -> list[Row]:
    return list(
        db.execute(
            select(CycleParticipant.user_id, CycleParticipant.manager_id).where(CycleParticipant.cycle_id == cycle_id)
        ).all()
    )


def _groups(participants: Sequence[Row]) -> dict[int, ScoreGroup]:
    """S4: a manager if another participant lists the person as manager."""
    managers = {p.manager_id for p in participants if p.manager_id is not None and p.manager_id != p.user_id}
    return {
        p.user_id: ScoreGroup.managers if p.user_id in managers else ScoreGroup.without_reports for p in participants
    }


def _rating_rows(db: Session, cycle_id: int, reviewee_ids: Iterable[int] | None = None) -> list[Row]:
    """Every rating answer of every submitted review of the cycle, with its question's weight.

    Text answers and unsubmitted reviews are left out (S1, S2).
    """
    query = (
        select(
            Assignment.id.label("assignment_id"),
            Assignment.reviewee_id,
            Assignment.review_type,
            Answer.rating,
            TemplateQuestion.weight,
            Question.criterion_id,
        )
        .select_from(Assignment)
        .join(Answer, Answer.assignment_id == Assignment.id)
        .join(
            Template,
            and_(Template.cycle_id == Assignment.cycle_id, Template.review_type == Assignment.review_type),
        )
        .join(
            TemplateQuestion,
            and_(TemplateQuestion.template_id == Template.id, TemplateQuestion.question_id == Answer.question_id),
        )
        .join(Question, Question.id == Answer.question_id)
        .where(
            Assignment.cycle_id == cycle_id,
            Assignment.status == AssignmentStatus.submitted,
            Answer.rating.is_not(None),
            Question.kind == QuestionKind.rating,
            TemplateQuestion.weight.is_not(None),
        )
    )
    if reviewee_ids is not None:
        query = query.where(Assignment.reviewee_id.in_(list(reviewee_ids)))
    return list(db.execute(query).all())


def _breakdowns(
    db: Session, cycle_id: int, participants: Sequence[Row], groups: dict[int, ScoreGroup]
) -> dict[int, Breakdown]:
    weights = weights_of(db, cycle_id)
    rows = _rating_rows(db, cycle_id, [p.user_id for p in participants])

    # reviewee -> assignment -> [(rating, weight, criterion)]
    answers: dict[int, dict[int, list[Row]]] = defaultdict(lambda: defaultdict(list))
    review_type_of: dict[int, ReviewType] = {}
    for row in rows:
        answers[row.reviewee_id][row.assignment_id].append(row)
        review_type_of[row.assignment_id] = row.review_type

    result = {}
    for participant in participants:
        user_id = participant.user_id
        group = groups[user_id]
        reviews = answers.get(user_id, {})

        review_scores: dict[ReviewType, list[Fraction]] = defaultdict(list)
        for assignment_id, review_rows in reviews.items():
            score = weighted_average((r.rating, r.weight) for r in review_rows)
            if score is not None:
                review_scores[review_type_of[assignment_id]].append(score)

        types = type_scores(review_scores, weights[group])
        included = {t.review_type for t in types if t.included}

        by_criterion: dict[int, list[tuple[int, int]]] = defaultdict(list)
        for assignment_id, review_rows in reviews.items():
            if review_type_of[assignment_id] in included:
                for r in review_rows:
                    by_criterion[r.criterion_id].append((r.rating, r.weight))
        criteria = [
            (criterion_id, score)
            for criterion_id in sorted(by_criterion)
            if (score := weighted_average(by_criterion[criterion_id])) is not None
        ]

        result[user_id] = Breakdown(
            user_id=user_id, group=group, types=types, criteria=criteria, final=final_score(types)
        )
    return result


def calculate_results(db: Session, cycle: Cycle) -> int:
    """SCR-3 and S6, for services.cycles._calculate_scores: work out and store every participant's
    result. Runs each time the cycle closes. Returns how many results were stored.

    A person with no included review type gets no result (S5).
    """
    db.execute(delete(Result).where(Result.cycle_id == cycle.id))
    participants = _participants(db, cycle.id)
    breakdowns = _breakdowns(db, cycle.id, participants, _groups(participants))
    now = utcnow()
    stored = 0
    for breakdown in breakdowns.values():
        if breakdown.final is None:
            continue
        db.add(
            Result(
                cycle_id=cycle.id,
                user_id=breakdown.user_id,
                score_group=breakdown.group,
                calculated_score=round_score(breakdown.final),
                review_types_included=breakdown.types_included,
                calculated_at=now,
            )
        )
        stored += 1
    db.flush()
    return stored


def discard_results(db: Session, cycle: Cycle) -> None:
    """C8, for services.cycles._discard_results: a reopen deletes the results and any adjustment."""
    db.execute(delete(Result).where(Result.cycle_id == cycle.id))
    db.flush()


# ------------------------------------------------------------ admin reads


@dataclass
class ResultPage:
    items: list[Row]
    total: int


def _people_query(cycle_id: int):
    """One row per participant, with their result when there is one. Names are the current ones."""
    manager = aliased(User)
    return (
        select(
            User.id.label("user_id"),
            User.name.label("user_name"),
            Department.id.label("department_id"),
            Department.name.label("department_name"),
            manager.id.label("manager_id"),
            manager.name.label("manager_name"),
            Result.score_group,
            Result.calculated_score,
            Result.adjusted_score,
            Result.review_types_included,
        )
        .select_from(CycleParticipant)
        .join(User, User.id == CycleParticipant.user_id)
        .join(Department, Department.id == CycleParticipant.department_id)
        .outerjoin(manager, manager.id == CycleParticipant.manager_id)
        .outerjoin(
            Result, and_(Result.cycle_id == CycleParticipant.cycle_id, Result.user_id == CycleParticipant.user_id)
        )
        .where(CycleParticipant.cycle_id == cycle_id)
    )


def list_results(
    db: Session,
    cycle_id: int,
    *,
    department_id: int | None = None,
    manager_id: int | None = None,
    adjusted: bool | None = None,
    has_result: bool | None = None,
    page: int = 1,
    page_size: int = 20,
    sort_by: ResultSort | None = None,
    sort_dir: SortDir = SortDir.asc,
) -> ResultPage:
    """SCR-4. Every participant, with or without a result (S13). Filters combine with AND."""
    _results_readable(_cycle(db, cycle_id))

    query = _people_query(cycle_id)
    if department_id is not None:
        query = query.where(CycleParticipant.department_id == department_id)
    if manager_id is not None:
        query = query.where(CycleParticipant.manager_id == manager_id)
    if adjusted is True:
        query = query.where(Result.adjusted_score.is_not(None))
    elif adjusted is False:
        query = query.where(Result.user_id.is_not(None), Result.adjusted_score.is_(None))
    if has_result is True:
        query = query.where(Result.user_id.is_not(None))
    elif has_result is False:
        query = query.where(Result.user_id.is_(None))

    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    if sort_by is None:
        order = [User.name, User.id]
    else:
        cols = query.selected_columns
        column = {
            ResultSort.name: cols.user_name,
            ResultSort.department: cols.department_name,
            ResultSort.manager: cols.manager_name,
            ResultSort.calculated_score: cols.calculated_score,
            # S11: the final score is the adjusted one when HR changed it.
            ResultSort.final_score: func.coalesce(cols.adjusted_score, cols.calculated_score),
        }[sort_by]
        order = sort_clauses(column, sort_dir, User.id)
    rows = db.execute(query.order_by(*order).offset((page - 1) * page_size).limit(page_size)).all()
    return ResultPage(items=list(rows), total=total)


@dataclass
class Adjustment:
    score: Decimal
    reason: str
    by_id: int
    by_name: str
    at: datetime


@dataclass
class ResultDetail:
    cycle: Cycle
    person: Row
    group: ScoreGroup
    result: Result | None
    adjustment: Adjustment | None
    types: list[TypeScore]
    # (criterion id, name, score)
    criteria: list[tuple[int, str, Fraction]]
    comments: list[Row] = field(default_factory=list)
    reward: RewardProposal | None = None

    @property
    def final_score(self) -> Decimal | None:
        return None if self.result is None else self.result.final_score

    @property
    def calculated_score(self) -> Decimal | None:
        return None if self.result is None else self.result.calculated_score


def _person(db: Session, cycle_id: int, user_id: int) -> Row | None:
    return db.execute(_people_query(cycle_id).where(CycleParticipant.user_id == user_id)).first()


def _criterion_names(db: Session, ids: Iterable[int]) -> dict[int, str]:
    ids = list(ids)
    if not ids:
        return {}
    return {row.id: row.name for row in db.execute(select(Criterion.id, Criterion.name).where(Criterion.id.in_(ids)))}


def _detail(db: Session, cycle: Cycle, user_id: int, person: Row) -> ResultDetail:
    participants = _participants(db, cycle.id)
    groups = _groups(participants)
    mine = [p for p in participants if p.user_id == user_id]
    breakdown = _breakdowns(db, cycle.id, mine, groups)[user_id]

    result = db.get(Result, (cycle.id, user_id), populate_existing=True)
    adjustment = None
    if result is not None and result.adjusted_score is not None:
        adjuster = db.get(User, result.adjusted_by)
        adjustment = Adjustment(
            score=result.adjusted_score,
            reason=result.adjustment_reason or "",
            by_id=result.adjusted_by or 0,
            by_name=adjuster.name if adjuster else "",
            at=result.adjusted_at or utcnow(),
        )
    names = _criterion_names(db, (criterion_id for criterion_id, _ in breakdown.criteria))
    return ResultDetail(
        cycle=cycle,
        person=person,
        # The stored group is what the score used. Without a result, the snapshot decides.
        group=result.score_group if result is not None else breakdown.group,
        result=result,
        adjustment=adjustment,
        types=breakdown.types,
        criteria=[(cid, names.get(cid, ""), score) for cid, score in breakdown.criteria],
    )


def get_result(db: Session, cycle_id: int, user_id: int) -> ResultDetail:
    """SCR-5: one participant's breakdown, with response counts, for admins."""
    cycle = _cycle(db, cycle_id)
    _results_readable(cycle)
    person = _person(db, cycle_id, user_id)
    if person is None:
        raise AppError(404, PARTICIPANT_NOT_FOUND, "Participant not found.")
    return _detail(db, cycle, user_id, person)


def adjust_result(db: Session, actor_id: int, cycle_id: int, user_id: int, score: Decimal, reason: str) -> ResultDetail:
    """SCR-6 and S10: HR sets a person's final score, with a reason, while the cycle is closed."""
    cycle = _lock_cycle(db, cycle_id)
    # V4: an admin has the reviewee's limits on their own result. Another admin must adjust it.
    if user_id == actor_id:
        raise AppError(403, OWN_RESULT, "You cannot adjust your own result. Another admin must do it.")
    if cycle.status == CycleStatus.finalized:
        raise AppError(409, RESULTS_FROZEN, "The cycle is finalized. Its results cannot change any more.")
    if cycle.status != CycleStatus.closed:
        raise AppError(
            409, RESULTS_NOT_AVAILABLE, f"The cycle is {cycle.status.value}. Results can be adjusted once it is closed."
        )
    result = db.scalar(
        select(Result)
        .where(Result.cycle_id == cycle_id, Result.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if result is None:
        raise AppError(404, RESULT_NOT_FOUND, "This person has no result in this cycle.")

    old = {"adjustedScore": _plain(result.adjusted_score), "reason": result.adjustment_reason}
    result.adjusted_score = score
    result.adjustment_reason = reason
    result.adjusted_by = actor_id
    result.adjusted_at = utcnow()
    db.flush()
    _audit(
        db,
        actor_id,
        "update",
        "results",
        f"{cycle_id}:{user_id}",
        {
            "calculatedScore": _plain(result.calculated_score),
            "old": old,
            "new": {"adjustedScore": _plain(score), "reason": reason},
        },
    )
    db.commit()
    person = _person(db, cycle_id, user_id)
    return _detail(db, cycle, user_id, person)  # type: ignore[arg-type]


# ----------------------------------------------------- employee and manager


@dataclass
class MyResultRow:
    cycle: Cycle
    final_score: Decimal
    reward: RewardProposal | None


def _approved_rewards(db: Session, user_id: int, cycle_ids: Iterable[int]) -> dict[int, RewardProposal]:
    ids = list(cycle_ids)
    if not ids:
        return {}
    proposals = db.scalars(
        select(RewardProposal).where(
            RewardProposal.user_id == user_id,
            RewardProposal.cycle_id.in_(ids),
            RewardProposal.status == ProposalStatus.approved,
        )
    ).all()
    return {proposal.cycle_id: proposal for proposal in proposals}


def my_results(db: Session, user_id: int) -> list[MyResultRow]:
    """SCR-8: my results in finalized cycles, newest first, with my approved reward (RWD-12)."""
    rows = db.execute(
        select(Cycle, Result)
        .join(Result, Result.cycle_id == Cycle.id)
        .where(Result.user_id == user_id, Cycle.status == CycleStatus.finalized)
        .order_by(Cycle.year.desc(), Cycle.start_date.desc(), Cycle.id.desc())
    ).all()
    rewards = _approved_rewards(db, user_id, (cycle.id for cycle, _ in rows))
    return [
        MyResultRow(cycle=cycle, final_score=result.final_score, reward=rewards.get(cycle.id)) for cycle, result in rows
    ]


def _comments(db: Session, cycle_id: int, user_id: int, review_types: Iterable[ReviewType]) -> list[Row]:
    """The comments written about a person, without their authors (S12).

    They are sorted by review type and form order, then by text, so the order says nothing about
    who wrote which.
    """
    types = list(review_types)
    if not types:
        return []
    rows = db.execute(
        select(
            Assignment.review_type,
            Criterion.id.label("criterion_id"),
            Criterion.name.label("criterion_name"),
            Question.id.label("question_id"),
            Question.text.label("question_text"),
            Answer.comment,
            TemplateQuestion.position,
        )
        .select_from(Assignment)
        .join(Answer, Answer.assignment_id == Assignment.id)
        .join(
            Template,
            and_(Template.cycle_id == Assignment.cycle_id, Template.review_type == Assignment.review_type),
        )
        .join(
            TemplateQuestion,
            and_(TemplateQuestion.template_id == Template.id, TemplateQuestion.question_id == Answer.question_id),
        )
        .join(Question, Question.id == Answer.question_id)
        .join(Criterion, Criterion.id == Question.criterion_id)
        .where(
            Assignment.cycle_id == cycle_id,
            Assignment.reviewee_id == user_id,
            Assignment.status == AssignmentStatus.submitted,
            Assignment.review_type.in_(types),
            Answer.comment.is_not(None),
            func.trim(Answer.comment) != "",
        )
    ).all()
    order = {review_type: index for index, review_type in enumerate(REVIEW_TYPES)}
    return sorted(rows, key=lambda r: (order[r.review_type], r.position, r.comment))


def my_result(db: Session, user_id: int, cycle_id: int) -> ResultDetail:
    """SCR-7: my result in a finalized cycle. Peer and upward parts appear only with at least 3
    responses, and the comments have no authors (S12)."""
    cycle = _cycle(db, cycle_id)
    _finalized(cycle)
    person = _person(db, cycle_id, user_id)
    if person is None or person.calculated_score is None:
        raise AppError(404, RESULT_NOT_FOUND, "You have no result in this cycle.")
    detail = _detail(db, cycle, user_id, person)
    detail.comments = _comments(db, cycle_id, user_id, (t.review_type for t in detail.types if t.available))
    detail.reward = _approved_rewards(db, user_id, [cycle_id]).get(cycle_id)
    return detail


def _reports_query(cycle_id: int, caller_id: int):
    return _people_query(cycle_id).where(
        CycleParticipant.manager_id == caller_id, CycleParticipant.user_id != caller_id
    )


def team_results(db: Session, caller_id: int, cycle_id: int) -> list[Row]:
    """SCR-9: my direct reports in a finalized cycle (by the snapshot) and their final scores."""
    _finalized(_cycle(db, cycle_id))
    return list(db.execute(_reports_query(cycle_id, caller_id).order_by(User.name, User.id)).all())


def team_result(db: Session, caller_id: int, cycle_id: int, user_id: int) -> ResultDetail:
    """SCR-10: one direct report's result. Every failure is the same 404, so it reveals nothing."""
    cycle = _cycle(db, cycle_id)
    _finalized(cycle)
    person = db.execute(_reports_query(cycle_id, caller_id).where(CycleParticipant.user_id == user_id)).first()
    if person is None:
        raise AppError(404, TEAM_MEMBER_NOT_FOUND, "Team member not found.")
    return _detail(db, cycle, user_id, person)
