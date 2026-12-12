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
