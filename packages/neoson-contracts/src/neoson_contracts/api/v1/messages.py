"""Mensagens do usuário e respostas do NeoSon: `POST /api/v1/messages`."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

MessageStatus = Literal["completed", "needs_approval", "failed"]
MessageChannel = Literal["http", "whatsapp", "task"]
MediaKind = Literal["sticker", "animated_sticker", "image", "video"]


class MediaOutput(BaseModel):
    id: str = Field(min_length=32, max_length=64, pattern=r"^[a-f0-9]+$")
    kind: MediaKind
    mime_type: str = Field(min_length=3, max_length=128)
    file_name: str = Field(min_length=1, max_length=160)
    size_bytes: int = Field(gt=0, le=20_000_000)


class MessageRequest(BaseModel):
    protocol_version: Literal[1] = 1
    session_id: UUID | None = None
    text: str = Field(min_length=1, max_length=8000)
    channel: MessageChannel | None = None
    # Texto da mensagem que esta responde (citação do WhatsApp); opcional (ADR-005).
    quoted: str | None = Field(default=None, max_length=4000)
    # Encaminhada no WhatsApp: as palavras são de outra pessoa.
    forwarded: bool = False


class FinishRequest(BaseModel):
    """Corpo opcional de `POST /api/v1/actions/{id}/finish`."""

    # A mensagem que o pedido citava; o gateway não a guarda no histórico.
    quoted: str | None = Field(default=None, max_length=4000)


class MessageResponse(BaseModel):
    protocol_version: Literal[1] = 1
    run_id: UUID
    text: str
    status: MessageStatus
    # Acrescentado depois da v1 inicial: opcional, para clientes antigos (ADR-005).
    session_id: UUID | None = None
    media: list[MediaOutput] = Field(default_factory=list, max_length=32)
    # Resposta falada (WAV), quando o modelo escolheu responder por áudio.
    audio_base64: str | None = None
    audio_seconds: float | None = Field(default=None, gt=0)
