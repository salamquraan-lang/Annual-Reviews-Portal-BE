from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query

from app.dependencies import DbSession, require_auth, require_roles
from app.errors import forbidden
from app.models import Role, User
from app.schemas.participants import DepartmentRef, UserRef
from app.schemas.question_bank import MAX_ID, CriterionRef, CycleRef
from app.schemas.scoring import (
    AdjustmentOut,
    CommentOut,
    CriterionScoreOut,
    GroupWeights,
    MyResultListItem,
    MyResultListResponse,
    MyResultOut,
    QuestionRef,
    ResultAdjustBody,
    ResultDetailOut,
    ResultListItem,
    ResultListQuery,
    ResultListResponse,
    RewardOut,
    ScoreWeightsBody,
    ScoreWeightsOut,
    TeamResultItem,
    TeamResultListResponse,
    TeamResultOut,
    TypeScoreOut,
    VisibleTypeScore,
)
from app.services import scoring
from app.services.scoring import round_score

CycleId = Annotated[int, Path(ge=1, le=MAX_ID)]
UserId = Annotated[int, Path(ge=1, le=MAX_ID)]
Admin = Annotated[User, Depends(require_roles(Role.admin))]


def _not_super_admin(user: Annotated[User, Depends(require_auth())]) -> User:
    # S12: the super admin sees no results.
    if user.role == Role.super_admin:
        raise forbidden()
    return user


# SCR-1 to SCR-6: admins only. The super admin is not allowed (S12).
admin_router = APIRouter(prefix="/api/cycles", dependencies=[Depends(require_roles(Role.admin))])
# SCR-7 to SCR-10: any signed-in role but the super admin. The data decides what comes back.
personal_router = APIRouter(prefix="/api", dependencies=[Depends(_not_super_admin)])
Person = Annotated[User, Depends(_not_super_admin)]


# ------------------------------------------------------------------ mapping


def _weights_out(view: scoring.WeightsView) -> ScoreWeightsOut:
    return ScoreWeightsOut(
        cycle_id=view.cycle.id,
        editable=view.editable,
        without_reports=GroupWeights.of(view.weights[scoring.ScoreGroup.without_reports]),
        managers=GroupWeights.of(view.weights[scoring.ScoreGroup.managers]),
    )


def _cycle_ref(cycle) -> CycleRef:
    return CycleRef(id=cycle.id, name=cycle.name, status=cycle.status)


def _manager(row) -> UserRef | None:
    return None if row.manager_id is None else UserRef(id=row.manager_id, name=row.manager_name)


def _final(row):
    if row.calculated_score is None:
        return None
    return row.calculated_score if row.adjusted_score is None else row.adjusted_score


def _criteria(detail: scoring.ResultDetail) -> list[CriterionScoreOut]:
    return [
        CriterionScoreOut(criterion=CriterionRef(id=cid, name=name), score=round_score(score))
        for cid, name, score in detail.criteria
    ]


def _visible_types(detail: scoring.ResultDetail) -> list[VisibleTypeScore]:
    return [
        VisibleTypeScore(review_type=t.review_type, weight=t.weight, score=round_score(t.score))
        for t in detail.types
        if t.score is not None
    ]


def _reward(proposal) -> RewardOut | None:
    return (
        None if proposal is None else RewardOut(raise_amount=proposal.raise_amount, bonus_amount=proposal.bonus_amount)
    )


def _admin_detail(detail: scoring.ResultDetail) -> ResultDetailOut:
    person = detail.person
    adjustment = detail.adjustment
    return ResultDetailOut(
        cycle=_cycle_ref(detail.cycle),
        user=UserRef(id=person.user_id, name=person.user_name),
        department=DepartmentRef(id=person.department_id, name=person.department_name),
        manager=_manager(person),
        group=detail.group,
        final_score=detail.final_score,
        calculated_score=detail.calculated_score,
        adjustment=(
            None
            if adjustment is None
            else AdjustmentOut(
                score=adjustment.score,
                reason=adjustment.reason,
                adjusted_by=UserRef(id=adjustment.by_id, name=adjustment.by_name),
                adjusted_at=adjustment.at,
            )
        ),
        review_types=[
            TypeScoreOut(
                review_type=t.review_type,
                weight=t.weight,
                score=None if t.score is None else round_score(t.score),
                responses=t.responses,
                included=t.included,
            )
            for t in detail.types
        ],
        criteria=_criteria(detail),
    )


# -------------------------------------------------------------- admin routes


@admin_router.get("/{cycle_id}/score-weights")
def get_score_weights(db: DbSession, cycle_id: CycleId) -> ScoreWeightsOut:
    return _weights_out(scoring.get_weights(db, cycle_id))


@admin_router.put("/{cycle_id}/score-weights")
def set_score_weights(db: DbSession, admin: Admin, cycle_id: CycleId, body: ScoreWeightsBody) -> ScoreWeightsOut:
    return _weights_out(scoring.set_weights(db, admin.id, cycle_id, body.as_weights()))


@admin_router.get("/{cycle_id}/results")
def list_results(db: DbSession, cycle_id: CycleId, query: Annotated[ResultListQuery, Query()]) -> ResultListResponse:
    page = scoring.list_results(db, cycle_id, **query.model_dump())
    return ResultListResponse(
        items=[
            ResultListItem(
                user=UserRef(id=row.user_id, name=row.user_name),
                department=DepartmentRef(id=row.department_id, name=row.department_name),
                manager=_manager(row),
                group=row.score_group,
                final_score=_final(row),
                calculated_score=row.calculated_score,
                adjusted=row.adjusted_score is not None,
                review_types_included=row.review_types_included or 0,
            )
            for row in page.items
        ],
        page=query.page,
        page_size=query.page_size,
        total=page.total,
    )


@admin_router.get("/{cycle_id}/results/{user_id}")
def get_result(db: DbSession, cycle_id: CycleId, user_id: UserId) -> ResultDetailOut:
    return _admin_detail(scoring.get_result(db, cycle_id, user_id))


@admin_router.put("/{cycle_id}/results/{user_id}/adjustment")
def adjust_result(
    db: DbSession, admin: Admin, cycle_id: CycleId, user_id: UserId, body: ResultAdjustBody
) -> ResultDetailOut:
    return _admin_detail(scoring.adjust_result(db, admin.id, cycle_id, user_id, body.score, body.reason))  # type: ignore[arg-type]


# ----------------------------------------------------------- personal routes


@personal_router.get("/users/me/results")
def my_results(db: DbSession, user: Person) -> MyResultListResponse:
    return MyResultListResponse(
        items=[
            MyResultListItem(
                cycle=_cycle_ref(row.cycle),
                year=row.cycle.year,
                final_score=row.final_score,
                reward=_reward(row.reward),
            )
            for row in scoring.my_results(db, user.id)
        ]
    )


@personal_router.get("/users/me/results/{cycle_id}")
def my_result(db: DbSession, user: Person, cycle_id: CycleId) -> MyResultOut:
    detail = scoring.my_result(db, user.id, cycle_id)
    return MyResultOut(
        cycle=_cycle_ref(detail.cycle),
        final_score=detail.final_score,  # type: ignore[arg-type]
        review_types=_visible_types(detail),
        criteria=_criteria(detail),
        comments=[
            CommentOut(
                review_type=row.review_type,
                criterion=CriterionRef(id=row.criterion_id, name=row.criterion_name),
                question=QuestionRef(id=row.question_id, text=row.question_text),
                comment=row.comment,
            )
            for row in detail.comments
        ],
        reward=_reward(detail.reward),
    )


@personal_router.get("/cycles/{cycle_id}/team-results")
def team_results(db: DbSession, user: Person, cycle_id: CycleId) -> TeamResultListResponse:
    return TeamResultListResponse(
        items=[
            TeamResultItem(user=UserRef(id=row.user_id, name=row.user_name), final_score=_final(row))
            for row in scoring.team_results(db, user.id, cycle_id)
        ]
    )


@personal_router.get("/cycles/{cycle_id}/team-results/{user_id}")
def team_result(db: DbSession, user: Person, cycle_id: CycleId, user_id: UserId) -> TeamResultOut:
    detail = scoring.team_result(db, user.id, cycle_id, user_id)
    return TeamResultOut(
        cycle=_cycle_ref(detail.cycle),
        user=UserRef(id=detail.person.user_id, name=detail.person.user_name),
        final_score=detail.final_score,
        review_types=_visible_types(detail),
        criteria=_criteria(detail),
    )
