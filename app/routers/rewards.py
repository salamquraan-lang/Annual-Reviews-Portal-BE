from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Response, status

from app.dependencies import DbSession, require_roles
from app.models import Role, User
from app.schemas.participants import DepartmentRef, UserRef
from app.schemas.question_bank import MAX_ID
from app.schemas.rewards import (
    BandCreate,
    BandListResponse,
    BandOut,
    BandProblemOut,
    BandUpdate,
    ProposalAdjust,
    ProposalBand,
    ProposalDetail,
    ProposalListQuery,
    ProposalListResponse,
    ProposalOut,
    ProposalReverse,
)
from app.services import rewards

# RWD-1 to RWD-11: admins only. The super admin is not allowed.
router = APIRouter(prefix="/api", dependencies=[Depends(require_roles(Role.admin))])

CycleId = Annotated[int, Path(ge=1, le=MAX_ID)]
BandId = Annotated[int, Path(ge=1, le=MAX_ID)]
ProposalId = Annotated[int, Path(ge=1, le=MAX_ID)]
Admin = Annotated[User, Depends(require_roles(Role.admin))]


def _band_out(band) -> BandOut:
    return BandOut(
        id=band.id,
        cycle_id=band.cycle_id,
        min_score=band.min_score,
        max_score=band.max_score,
        manager_raise_amount=band.manager_raise_amount,
        manager_bonus_amount=band.manager_bonus_amount,
        employee_raise_amount=band.employee_raise_amount,
        employee_bonus_amount=band.employee_bonus_amount,
    )


def _proposal_out(proposal, user_name: str, department_id: int, department_name: str) -> ProposalOut:
    return ProposalOut(
        id=proposal.id,
        cycle_id=proposal.cycle_id,
        user=UserRef(id=proposal.user_id, name=user_name),
        department=DepartmentRef(id=department_id, name=department_name),
        final_score=proposal.score,
        raise_amount=proposal.raise_amount,
        bonus_amount=proposal.bonus_amount,
        status=proposal.status,
    )


def _detail_out(detail: rewards.ProposalDetail) -> ProposalDetail:
    proposal = detail.proposal
    base = _proposal_out(proposal, detail.user_name, detail.department_id, detail.department_name)
    return ProposalDetail(
        **base.model_dump(),
        band=ProposalBand(
            id=detail.band.id,
            min_score=detail.band.min_score,
            max_score=detail.band.max_score,
            raise_amount=proposal.band_raise_amount,
            bonus_amount=proposal.band_bonus_amount,
        ),
        adjusted=(proposal.raise_amount, proposal.bonus_amount)
        != (proposal.band_raise_amount, proposal.band_bonus_amount),
        reason=proposal.reason,
        adjusted_by=(
            None
            if proposal.adjusted_by is None
            else UserRef(id=proposal.adjusted_by, name=detail.adjusted_by_name or "")
        ),
        adjusted_at=proposal.adjusted_at,
        decided_by=(
            None if proposal.decided_by is None else UserRef(id=proposal.decided_by, name=detail.decided_by_name or "")
        ),
        decided_at=proposal.decided_at,
    )


# ------------------------------------------------------------------- bands


@router.get("/cycles/{cycle_id}/reward-bands")
def list_bands(db: DbSession, cycle_id: CycleId) -> BandListResponse:
    view = rewards.list_bands(db, cycle_id)
    return BandListResponse(
        cycle_id=view.cycle.id,
        editable=view.editable,
        items=[_band_out(band) for band in view.bands],
        problems=[BandProblemOut(code=p.code, message=p.message) for p in view.problems],
    )


@router.post("/cycles/{cycle_id}/reward-bands", status_code=status.HTTP_201_CREATED)
def create_band(db: DbSession, cycle_id: CycleId, body: BandCreate, response: Response) -> BandOut:
    amounts = {name: getattr(body, name) for name in rewards.AMOUNTS}
    band = rewards.create_band(db, cycle_id, body.min_score, body.max_score, **amounts)  # type: ignore[arg-type]
    response.headers["Location"] = f"/api/reward-bands/{band.id}"
    return _band_out(band)


@router.patch("/reward-bands/{band_id}")
def update_band(db: DbSession, band_id: BandId, body: BandUpdate) -> BandOut:
    return _band_out(rewards.update_band(db, band_id, body.changes()))


@router.delete("/reward-bands/{band_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_band(db: DbSession, band_id: BandId) -> Response:
    rewards.delete_band(db, band_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --------------------------------------------------------------- proposals


@router.get("/cycles/{cycle_id}/reward-proposals")
def list_proposals(
    db: DbSession, cycle_id: CycleId, query: Annotated[ProposalListQuery, Query()]
) -> ProposalListResponse:
    page = rewards.list_proposals(db, cycle_id, **query.model_dump())
    return ProposalListResponse(
        items=[
            _proposal_out(row.RewardProposal, row.user_name, row.department_id, row.department_name)
            for row in page.items
        ],
        page=query.page,
        page_size=query.page_size,
        total=page.total,
    )


@router.get("/reward-proposals/{proposal_id}")
def get_proposal(db: DbSession, proposal_id: ProposalId) -> ProposalDetail:
    return _detail_out(rewards.get_proposal(db, proposal_id))


@router.patch("/reward-proposals/{proposal_id}")
def adjust_proposal(db: DbSession, admin: Admin, proposal_id: ProposalId, body: ProposalAdjust) -> ProposalDetail:
    return _detail_out(
        rewards.adjust_proposal(db, admin.id, proposal_id, body.reason, body.raise_amount, body.bonus_amount)  # type: ignore[arg-type]
    )


@router.post("/reward-proposals/{proposal_id}/approve")
def approve_proposal(db: DbSession, admin: Admin, proposal_id: ProposalId) -> ProposalDetail:
    return _detail_out(rewards.approve_proposal(db, admin.id, proposal_id))


@router.post("/reward-proposals/{proposal_id}/reject")
def reject_proposal(db: DbSession, admin: Admin, proposal_id: ProposalId) -> ProposalDetail:
    return _detail_out(rewards.reject_proposal(db, admin.id, proposal_id))


@router.post("/reward-proposals/{proposal_id}/reverse")
def reverse_decision(db: DbSession, admin: Admin, proposal_id: ProposalId, body: ProposalReverse) -> ProposalDetail:
    return _detail_out(rewards.reverse_decision(db, admin.id, proposal_id, body.reason))
