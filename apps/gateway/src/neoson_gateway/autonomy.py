"""Autonomia no painel (token do dono): níveis por categoria, decisões e feedback.

Os níveis só mexem em escrita interna; escrita externa segue pedindo aprovação.
"""

from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC
from functools import cache
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi import Path as PathParam

from neoson_contracts.api.v1.autonomy import (
    AutonomyBoard,
    AutonomyLevelItem,
    DecisionAlternative,
    DecisionItem,
    FeedbackRequest,
    FunctionBoard,
    FunctionDecision,
    FunctionItem,
    LevelChange,
    ProposalDecision,
    ProposalItem,
    SelfReviewBoard,
)
from neoson_core.engine.autonomy import CATEGORIES, DEFAULT_LEVEL, Category, Feedback
from neoson_core.memory.autonomy import SqliteAutonomy
from neoson_core.memory.functions import FunctionConflict, SqliteFunctionRequests
from neoson_core.memory.self_review import SqliteSelfReview


def autonomy_router(db: Path, auth: Callable[..., Awaitable[None]]) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1", tags=["autonomy"], dependencies=[Depends(auth)]
    )

    # Na primeira requisição: montar o app não cria o banco (a prontidão confere isso).
    @cache
    def store() -> SqliteAutonomy:
        return SqliteAutonomy(db)

    @cache
    def review() -> SqliteSelfReview:
        return SqliteSelfReview(db, UTC)

    @cache
    def functions() -> SqliteFunctionRequests:
        return SqliteFunctionRequests(db)

    async def function_board() -> FunctionBoard:
        return FunctionBoard(
            items=[
                FunctionItem(
                    id=r.id,
                    **asdict(r.spec),
                    status=r.status,
                    pr_url=r.pr_url,
                    created_at=r.created_at,
                    updated_at=r.updated_at,
                )
                for r in await functions().requests()
            ]
        )

    @router.get("/functions", response_model=FunctionBoard)
    async def get_functions(response: Response) -> FunctionBoard:
        response.headers["Cache-Control"] = "no-store"
        return await function_board()

    @router.post("/functions/{request_id}/decision", response_model=FunctionBoard)
    async def decide_function(
        request: FunctionDecision, request_id: int = PathParam(ge=1)
    ) -> FunctionBoard:
        """O sim (ou não) do dono para publicar o que o agente deixou pronto."""
        try:
            await functions().decide(request_id, request.publish)
        except FunctionConflict:
            raise HTTPException(409, "Função inexistente ou não está pronta.") from None
        return await function_board()

    async def board() -> AutonomyBoard:
        levels = await store().levels()
        return AutonomyBoard(
            levels=[
                AutonomyLevelItem(category=c, level=levels.get(c, DEFAULT_LEVEL))
                for c in CATEGORIES
            ],
            decisions=[
                DecisionItem(
                    id=d.id,
                    title=d.title,
                    alternatives=[
                        DecisionAlternative(**asdict(a)) for a in d.alternatives
                    ],
                    chosen=d.chosen,
                    urgency=d.urgency,
                    confidence=d.confidence,
                    reason=d.reason,
                    channel=d.channel,
                    created_at=d.created_at,
                    feedback=d.feedback,
                    feedback_note=d.feedback_note,
                )
                for d in await store().decisions()
                if d.created_at is not None
            ],
        )

    @router.get("/autonomy", response_model=AutonomyBoard)
    async def get_board(response: Response) -> AutonomyBoard:
        response.headers["Cache-Control"] = "no-store"
        return await board()

    @router.put("/autonomy/{category}", response_model=AutonomyBoard)
    async def set_level(request: LevelChange, category: Category) -> AutonomyBoard:
        await store().set_level(category, request.level)
        return await board()

    @router.post("/decisions/{decision_id}/feedback", status_code=204)
    async def rate_decision(
        request: FeedbackRequest, decision_id: int = PathParam(ge=1)
    ) -> None:
        if not await store().rate_decision(
            decision_id, _feedback(request), request.note
        ):
            raise HTTPException(404, "Decisão não encontrada.")

    @router.post("/notifications/{notification_id}/feedback", status_code=204)
    async def rate_notification(
        request: FeedbackRequest, notification_id: UUID
    ) -> None:
        if not await store().rate_notification(
            notification_id, _feedback(request), request.note
        ):
            raise HTTPException(404, "Aviso não encontrado ou ainda não entregue.")

    @router.get("/self-review", response_model=SelfReviewBoard)
    async def self_review(response: Response) -> SelfReviewBoard:
        response.headers["Cache-Control"] = "no-store"
        latest = await review().latest_report()
        return SelfReviewBoard(
            report_day=None if latest is None else latest[0],
            report=None if latest is None else latest[1],
            proposals=[
                ProposalItem.model_validate(asdict(p))
                for p in await review().proposals()
            ],
        )

    @router.post("/self-review/proposals/{proposal_id}/decision", status_code=204)
    async def decide(
        request: ProposalDecision, proposal_id: int = PathParam(ge=1)
    ) -> None:
        if not await review().decide(proposal_id, request.accept, request.note):
            raise HTTPException(409, "Proposta inexistente ou já decidida.")

    return router


def _feedback(request: FeedbackRequest) -> Feedback:
    return "useful" if request.useful else "not_useful"
