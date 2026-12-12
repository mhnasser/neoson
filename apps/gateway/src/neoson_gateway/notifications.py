"""Rotas das notificações proativas, para a ponte de cada canal (token do dono)."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from neoson_contracts.api.v1.notifications import (
    NotificationAck,
    NotificationAcked,
    NotificationBatch,
    NotificationClaim,
    NotificationItem,
)
from neoson_core.engine.notifications import NotificationStore


def notifications_router(
    store: NotificationStore, auth: Callable[..., Awaitable[None]]
) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/notifications",
        tags=["notifications"],
        dependencies=[Depends(auth)],
    )

    @router.post("/claim", response_model=NotificationBatch)
    async def claim(request: NotificationClaim) -> NotificationBatch:
        found = await store.claim(request.channel, datetime.now(UTC))
        return NotificationBatch(
            items=[
                NotificationItem(
                    id=n.id, text=n.text, urgency=n.urgency, created_at=n.created_at
                )
                for n in found
            ]
        )

    @router.post("/{notification_id}/ack", response_model=NotificationAcked)
    async def ack(notification_id: UUID, request: NotificationAck) -> NotificationAcked:
        session = await store.ack(notification_id, request.session_id)
        if session is None:
            raise HTTPException(404, "Notificação não encontrada.")
        return NotificationAcked(session_id=session)

    return router
