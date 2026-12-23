"""Autonomia no painel (token do dono): níveis por categoria, decisões e feedback.

Os níveis só mexem em escrita interna; escrita externa segue pedindo aprovação.
"""

from collections.abc import Awaitable, Callable
from dataclasses import asdict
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
    LevelChange,
)
from neoson_core.engine.autonomy import CATEGORIES, DEFAULT_LEVEL, Category, Feedback
from neoson_core.memory.autonomy import SqliteAutonomy


def autonomy_router(db: Path, auth: Callable[..., Awaitable[None]]) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1", tags=["autonomy"], dependencies=[Depends(auth)]
    )

    # Na primeira requisição: montar o app não cria o banco (a prontidão confere isso).
    @cache
    def store() -> SqliteAutonomy:
        return SqliteAutonomy(db)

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

    return router


def _feedback(request: FeedbackRequest) -> Feedback:
    return "useful" if request.useful else "not_useful"
