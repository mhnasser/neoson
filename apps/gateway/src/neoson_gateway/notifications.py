"""Rotas das notificações proativas, para a ponte de cada canal (token do dono)."""

import base64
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
    VoiceNotification,
    VoiceNotificationBatch,
)
from neoson_core.engine.notifications import NotificationStore
from neoson_core.engine.voice import VoicePipeline


def notifications_router(
    store: NotificationStore,
    auth: Callable[..., Awaitable[None]],
    speech: VoicePipeline | None = None,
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
        session = await store.ack(notification_id, request.session_id, request.channel)
        if session is None:
            raise HTTPException(404, "Notificação não encontrada.")
        return NotificationAcked(session_id=session)

    if speech is not None:

        @router.post("/voice/claim", response_model=VoiceNotificationBatch)
        async def claim_voice() -> VoiceNotificationBatch:
            """O robô busca só com o dono perto; o que não vira áudio vai à ponte."""
            items = []
            for note in await store.claim_voice(datetime.now(UTC)):
                clip = await speech.say(note.text)
                if clip is None:
                    await store.release_voice(note.id)
                    continue
                items.append(
                    VoiceNotification(
                        id=note.id,
                        text=note.text,
                        audio_base64=base64.b64encode(clip.wav).decode("ascii"),
                        audio_seconds=clip.seconds,
                    )
                )
            return VoiceNotificationBatch(items=items)

    return router
