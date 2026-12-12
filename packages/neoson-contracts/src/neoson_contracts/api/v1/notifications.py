"""Notificações proativas: a ponte do canal busca as vencidas e confirma cada uma."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class NotificationClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protocol_version: Literal[1] = 1
    channel: Literal["whatsapp"]


class NotificationItem(BaseModel):
    id: UUID
    text: str = Field(min_length=1)
    urgency: Literal["low", "normal", "high"]
    created_at: datetime


class NotificationBatch(BaseModel):
    protocol_version: Literal[1] = 1
    items: list[NotificationItem]


class NotificationAck(BaseModel):
    """`session_id` é a conversa da ponte; inválida ou ausente, o gateway cria outra."""

    model_config = ConfigDict(extra="forbid")
    protocol_version: Literal[1] = 1
    session_id: UUID | None = None


class NotificationAcked(BaseModel):
    protocol_version: Literal[1] = 1
    session_id: UUID


class NotificationRecord(BaseModel):
    """`sending`: a ponte buscou e não confirmou; `scheduled`: espera o horário."""

    id: UUID
    channel: Literal["whatsapp"]
    text: str
    urgency: Literal["low", "normal", "high"]
    task_id: int | None
    created_at: datetime
    deliver_after: datetime
    acked_at: datetime | None
    state: Literal["scheduled", "queued", "sending", "delivered"]


class NotificationHistory(BaseModel):
    protocol_version: Literal[1] = 1
    items: list[NotificationRecord]
