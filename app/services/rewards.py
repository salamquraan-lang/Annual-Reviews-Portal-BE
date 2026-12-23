"""Rewards (cluster 10): the reward bands of a cycle and the reward proposals made from them.

This module does not import services.cycles, so services.cycles can call it from its hooks.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from sqlalchemy import Row, String, and_, cast, func, select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    Cycle,
    CycleParticipant,
    CycleStatus,
    Department,
    ProposalStatus,
    Result,
    RewardProposal,
    RewardRule,
    Role,
    User,
    utcnow,
)
from app.services import templates
from app.sorting import ProposalSort, SortDir, sort_clauses

CYCLE_NOT_FOUND = "CYCLE_NOT_FOUND"
BAND_NOT_FOUND = "REWARD_BAND_NOT_FOUND"
BANDS_LOCKED = "REWARD_BANDS_LOCKED"
BAND_RANGE_INVALID = "REWARD_BAND_RANGE_INVALID"
PROPOSAL_NOT_FOUND = "REWARD_PROPOSAL_NOT_FOUND"
PROPOSALS_NOT_AVAILABLE = "REWARD_PROPOSALS_NOT_AVAILABLE"
PROPOSAL_NOT_PROPOSED = "REWARD_PROPOSAL_NOT_PROPOSED"
PROPOSAL_NOT_DECIDED = "REWARD_PROPOSAL_NOT_DECIDED"
OWN_PROPOSAL = "OWN_REWARD_PROPOSAL"

# Codes of the band problems (RWD-1, RW2). services.cycles.finalize_cycle refuses while any exist.
NO_BANDS = "REWARD_BANDS_EMPTY"
GAP = "REWARD_BANDS_GAP"
OVERLAP = "REWARD_BANDS_OVERLAP"

# The warning for a participant with no result at finalization (S13).
NO_RESULT = "PARTICIPANT_WITHOUT_RESULT"

LOWEST = Decimal("1.00")
HIGHEST = Decimal("5.00")


# ------------------------------------------------------------------ the math


@dataclass(frozen=True)
class Range:
    min_score: Decimal
    max_score: Decimal


@dataclass(frozen=True)
class BandProblem:
    code: str
    message: str


def band_problems_of(bands: Sequence[Range]) -> list[BandProblem]:
    """RW2: the bands must cover 1.00 to 5.00 with no gap and no overlap.

    The minimum is included and the maximum is not, so 1.00-2.50 and 2.50-5.00 meet exactly.
    """
    if not bands:
        return [BandProblem(NO_BANDS, "There are no reward bands. Add bands that cover 1.00 to 5.00.")]
    ordered = sorted(bands, key=lambda b: (b.min_score, b.max_score))
    problems = []
    reached = LOWEST
    for band in ordered:
        if band.min_score > reached:
            problems.append(BandProblem(GAP, f"No band covers the scores from {reached} to {band.min_score}."))
        elif band.min_score < reached:
            problems.append(
                BandProblem(OVERLAP, f"Bands overlap from {band.min_score} to {min(reached, band.max_score)}.")
            )
        reached = max(reached, band.max_score)
    if reached < HIGHEST:
        problems.append(BandProblem(GAP, f"No band covers the scores from {reached} to {HIGHEST}."))
    return problems


class HasRange(Protocol):
    min_score: Decimal
    max_score: Decimal


def band_for[B: HasRange](bands: Sequence[B], score: Decimal) -> B | None:
    """RW1: the band whose range holds the score. The band that ends at 5.00 also holds 5.00."""
    for band in bands:
        if band.min_score <= score < band.max_score or (score == HIGHEST == band.max_score):
            return band
    return None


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


def _audit(db: Session, actor_id: int, action: str, table: str, record_id: int, details: dict | None = None) -> None:
    # TODO(C12, RW9): write the audit_log row here, inside the caller's transaction (before commit).
    # The audit log is cluster 11. Same stub as in services/cycles.py.
    return None


def _bands(db: Session, cycle_id: int) -> list[RewardRule]:
    return list(
        db.scalars(
            select(RewardRule)
            .where(RewardRule.cycle_id == cycle_id)
            .order_by(RewardRule.min_score, RewardRule.max_score, RewardRule.id)
            .execution_options(populate_existing=True)
        ).all()
    )


def _ranges(bands: Sequence[RewardRule]) -> list[Range]:
    return [Range(band.min_score, band.max_score) for band in bands]


def _require_bands_editable(cycle: Cycle) -> None:
    # RW3: bands change until the cycle is finalized.
    if cycle.status == CycleStatus.finalized:
        raise AppError(409, BANDS_LOCKED, "The cycle is finalized. Its reward bands cannot change any more.")


def _require_range(min_score: Decimal, max_score: Decimal) -> None:
    if min_score >= max_score:
        raise AppError(400, BAND_RANGE_INVALID, "The minimum score must be below the maximum score.")


# ------------------------------------------------------------------- bands


@dataclass
class BandsView:
    cycle: Cycle
    bands: list[RewardRule]
    problems: list[BandProblem]
    editable: bool


def list_bands(db: Session, cycle_id: int) -> BandsView:
    """RWD-1: the bands in score order, with a warning for each gap and overlap."""
    cycle = _cycle(db, cycle_id)
    bands = _bands(db, cycle_id)
    return BandsView(
        cycle=cycle,
        bands=bands,
        problems=band_problems_of(_ranges(bands)),
        editable=cycle.status != CycleStatus.finalized,
    )


# The amount columns of a band, in shekels.
AMOUNTS = ("manager_raise_amount", "manager_bonus_amount", "employee_raise_amount", "employee_bonus_amount")


def create_band(db: Session, cycle_id: int, min_score: Decimal, max_score: Decimal, **amounts: int) -> RewardRule:
    """RWD-2. Gaps and overlaps are allowed while editing. RWD-1 lists them.

    amounts: every name in AMOUNTS.
    """
    cycle = _lock_cycle(db, cycle_id)
    _require_bands_editable(cycle)
    _require_range(min_score, max_score)
    band = RewardRule(cycle_id=cycle.id, min_score=min_score, max_score=max_score, **amounts)
    db.add(band)
    db.commit()
    return band


def _lock_band(db: Session, band_id: int) -> tuple[Cycle, RewardRule]:
    """Lock the band's cycle, then the band: the same order as finalizing a cycle."""
    band = db.get(RewardRule, band_id)
    if band is None:
        raise AppError(404, BAND_NOT_FOUND, "Reward band not found.")
    cycle = _lock_cycle(db, band.cycle_id)
    band = db.scalar(
        select(RewardRule).where(RewardRule.id == band_id).with_for_update().execution_options(populate_existing=True)
    )
    if band is None:
        raise AppError(404, BAND_NOT_FOUND, "Reward band not found.")
    return cycle, band


def update_band(db: Session, band_id: int, changes: dict[str, Decimal | int]) -> RewardRule:
    """RWD-3. Only the fields that are sent change."""
    cycle, band = _lock_band(db, band_id)
    _require_bands_editable(cycle)
    _require_range(changes.get("min_score", band.min_score), changes.get("max_score", band.max_score))
    for name, value in changes.items():
        setattr(band, name, value)
    db.commit()
    return band


def delete_band(db: Session, band_id: int) -> None:
    """RWD-4."""
    cycle, band = _lock_band(db, band_id)
    _require_bands_editable(cycle)
    db.delete(band)
    db.commit()


# Hooks for services.cycles. Each runs inside the caller's transaction and never commits.


def band_problems(db: Session, cycle: Cycle) -> list[BandProblem]:
    """RW2, for services.cycles._reward_band_problems."""
    return band_problems_of(_ranges(_bands(db, cycle.id)))


def copy_bands(db: Session, source: Cycle, cycle: Cycle) -> None:
    """RW3, for services.cycles._copy_contents: a copied cycle gets the source's bands."""
    db.add_all(
        RewardRule(
            cycle_id=cycle.id,
            min_score=band.min_score,
            max_score=band.max_score,
            **{name: getattr(band, name) for name in AMOUNTS},
        )
        for band in _bands(db, source.id)
    )
    db.flush()


def amounts_for(band: RewardRule, role: Role) -> tuple[int, int]:
    """The raise and bonus a person gets from a band: the manager amounts for managers, else the employee ones."""
    if role == Role.manager:
        return band.manager_raise_amount, band.manager_bonus_amount
    return band.employee_raise_amount, band.employee_bonus_amount


@dataclass(frozen=True)
class MissingResult:
    user_id: int
    name: str


def create_proposals(db: Session, cycle: Cycle) -> list[MissingResult]:
    """RWD-5 and RW4, for services.cycles._create_reward_proposals.

    One proposal for each participant with a result, from the band that holds the final score
    (the adjusted one when HR adjusted it), with the amounts for the person's role at that moment.
    Returns the participants who have no result (S13).
    The caller has checked the bands (RW2), so every score has a band.
    """
    bands = _bands(db, cycle.id)
    rows = db.execute(
        select(CycleParticipant.user_id, User.name, User.role, Result)
        .select_from(CycleParticipant)
        .join(User, User.id == CycleParticipant.user_id)
        .outerjoin(
            Result, and_(Result.cycle_id == CycleParticipant.cycle_id, Result.user_id == CycleParticipant.user_id)
        )
        .where(CycleParticipant.cycle_id == cycle.id)
        .order_by(User.name, User.id)
    ).all()
    existing = set(db.scalars(select(RewardProposal.user_id).where(RewardProposal.cycle_id == cycle.id)).all())

    missing = []
    for user_id, name, role, result in rows:
        if result is None:
            missing.append(MissingResult(user_id, name))
            continue
        if user_id in existing:
            continue
        score = result.final_score
        band = band_for(bands, score)
        if band is None:
            # Only reachable if the bands were not checked first.
            raise AppError(409, NO_BANDS, f"No reward band holds the score {score}.")
        raise_amount, bonus_amount = amounts_for(band, role)
        db.add(
            RewardProposal(
                cycle_id=cycle.id,
                user_id=user_id,
                reward_rule_id=band.id,
                score=score,
                band_raise_amount=raise_amount,
                band_bonus_amount=bonus_amount,
                raise_amount=raise_amount,
                bonus_amount=bonus_amount,
                status=ProposalStatus.proposed,
            )
        )
    db.flush()
    return missing


# --------------------------------------------------------------- proposals


@dataclass
class ProposalPage:
    items: list[Row]
    total: int


def _proposal_query():
    return (
        select(
            RewardProposal,
            User.name.label("user_name"),
            Department.id.label("department_id"),
            Department.name.label("department_name"),
        )
        .join(User, User.id == RewardProposal.user_id)
        .join(
            CycleParticipant,
            and_(
                CycleParticipant.cycle_id == RewardProposal.cycle_id, CycleParticipant.user_id == RewardProposal.user_id
            ),
        )
        .join(Department, Department.id == CycleParticipant.department_id)
    )


def list_proposals(
    db: Session,
    cycle_id: int,
    *,
    status: ProposalStatus | None = None,
    department_id: int | None = None,
    page: int = 1,
    page_size: int = 20,
    sort_by: ProposalSort | None = None,
    sort_dir: SortDir = SortDir.asc,
) -> ProposalPage:
    """RWD-6. The department is the one in the cycle's snapshot."""
    cycle = _cycle(db, cycle_id)
    if cycle.status != CycleStatus.finalized:
        raise AppError(
            409,
            PROPOSALS_NOT_AVAILABLE,
            f"The cycle is {cycle.status.value}. Reward proposals are made when it is finalized.",
        )
    query = _proposal_query().where(RewardProposal.cycle_id == cycle_id)
    if status is not None:
        query = query.where(RewardProposal.status == status)
    if department_id is not None:
        query = query.where(CycleParticipant.department_id == department_id)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    if sort_by is None:
        order = [User.name, RewardProposal.id]
    else:
        column = {
            ProposalSort.name: User.name,
            ProposalSort.department: Department.name,
            ProposalSort.score: RewardProposal.score,
            ProposalSort.raise_amount: RewardProposal.raise_amount,
            ProposalSort.bonus_amount: RewardProposal.bonus_amount,
            # As text, so it sorts by the name shown, not by the order the values were declared.
            ProposalSort.status: cast(RewardProposal.status, String),
        }[sort_by]
        order = sort_clauses(column, sort_dir, RewardProposal.id)
    rows = db.execute(query.order_by(*order).offset((page - 1) * page_size).limit(page_size)).all()
    return ProposalPage(items=list(rows), total=total)


@dataclass
class ProposalDetail:
    proposal: RewardProposal
    user_name: str
    department_id: int
    department_name: str
    band: RewardRule
    decided_by_name: str | None
    adjusted_by_name: str | None


def _detail(db: Session, proposal_id: int) -> ProposalDetail:
    row = db.execute(
        _proposal_query().where(RewardProposal.id == proposal_id).execution_options(populate_existing=True)
    ).first()
    if row is None:
        raise AppError(404, PROPOSAL_NOT_FOUND, "Reward proposal not found.")
    proposal = row.RewardProposal
    people = [i for i in (proposal.decided_by, proposal.adjusted_by) if i is not None]
    names = (
        {row.id: row.name for row in db.execute(select(User.id, User.name).where(User.id.in_(people)))}
        if people
        else {}
    )
    return ProposalDetail(
        proposal=proposal,
        user_name=row.user_name,
        department_id=row.department_id,
        department_name=row.department_name,
        band=db.get(RewardRule, proposal.reward_rule_id),  # type: ignore[arg-type]
        decided_by_name=names.get(proposal.decided_by) if proposal.decided_by else None,
        adjusted_by_name=names.get(proposal.adjusted_by) if proposal.adjusted_by else None,
    )


def get_proposal(db: Session, proposal_id: int) -> ProposalDetail:
    """RWD-7."""
    return _detail(db, proposal_id)


def _lock_proposal(db: Session, proposal_id: int) -> RewardProposal:
    proposal = db.scalar(
        select(RewardProposal)
        .where(RewardProposal.id == proposal_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if proposal is None:
        raise AppError(404, PROPOSAL_NOT_FOUND, "Reward proposal not found.")
    return proposal


def _require_not_own(proposal: RewardProposal, actor_id: int) -> None:
    # V4: an admin cannot adjust or decide their own proposal. Another admin must do it.
    if proposal.user_id == actor_id:
        raise AppError(
            403, OWN_PROPOSAL, "You cannot change or decide your own reward proposal. Another admin must do it."
        )


def _require_proposed(proposal: RewardProposal) -> None:
    if proposal.status != ProposalStatus.proposed:
        raise AppError(
            409,
            PROPOSAL_NOT_PROPOSED,
            f"The proposal is {proposal.status.value}. Only a proposed one can change. Reverse the decision first.",
        )


def _values(proposal: RewardProposal) -> dict:
    return {
        "status": proposal.status.value,
        "raiseAmount": proposal.raise_amount,
        "bonusAmount": proposal.bonus_amount,
    }


def adjust_proposal(
    db: Session,
    actor_id: int,
    proposal_id: int,
    reason: str,
    raise_amount: int | None = None,
    bonus_amount: int | None = None,
) -> ProposalDetail:
    """RWD-8 and RW6: change the raise or the bonus of a proposed proposal, with a reason."""
    proposal = _lock_proposal(db, proposal_id)
    _require_not_own(proposal, actor_id)
    _require_proposed(proposal)
    old = _values(proposal)
    if raise_amount is not None:
        proposal.raise_amount = raise_amount
    if bonus_amount is not None:
        proposal.bonus_amount = bonus_amount
    proposal.reason = reason
    proposal.adjusted_by = actor_id
    proposal.adjusted_at = utcnow()
    db.flush()
    _audit(
        db,
        actor_id,
        "adjust",
        "reward_proposals",
        proposal.id,
        {"old": old, "new": _values(proposal), "reason": reason},
    )
    db.commit()
    return _detail(db, proposal_id)


def _decide(db: Session, actor_id: int, proposal_id: int, status: ProposalStatus, action: str) -> ProposalDetail:
    proposal = _lock_proposal(db, proposal_id)
    _require_not_own(proposal, actor_id)
    _require_proposed(proposal)
    old = _values(proposal)
    proposal.status = status
    proposal.decided_by = actor_id
    proposal.decided_at = utcnow()
    db.flush()
    _audit(db, actor_id, action, "reward_proposals", proposal.id, {"old": old, "new": _values(proposal)})
    db.commit()
    return _detail(db, proposal_id)


def approve_proposal(db: Session, actor_id: int, proposal_id: int) -> ProposalDetail:
    """RWD-9 and RW7."""
    return _decide(db, actor_id, proposal_id, ProposalStatus.approved, "approve")


def reject_proposal(db: Session, actor_id: int, proposal_id: int) -> ProposalDetail:
    """RWD-10 and RW7. No reason is needed."""
    return _decide(db, actor_id, proposal_id, ProposalStatus.rejected, "reject")


def reverse_decision(db: Session, actor_id: int, proposal_id: int, reason: str) -> ProposalDetail:
    """RWD-11 and RW8: an approved or rejected proposal goes back to proposed, with a reason."""
    proposal = _lock_proposal(db, proposal_id)
    _require_not_own(proposal, actor_id)
    if proposal.status == ProposalStatus.proposed:
        raise AppError(409, PROPOSAL_NOT_DECIDED, "The proposal is proposed. There is no decision to reverse.")
    old = _values(proposal) | {"decidedBy": proposal.decided_by}
    proposal.status = ProposalStatus.proposed
    proposal.decided_by = None
    proposal.decided_at = None
    proposal.reason = reason
    db.flush()
    _audit(
        db,
        actor_id,
        "reverse",
        "reward_proposals",
        proposal.id,
        {"old": old, "new": _values(proposal), "reason": reason},
    )
    db.commit()
    return _detail(db, proposal_id)
