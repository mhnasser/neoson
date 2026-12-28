"""Consulta e decisão humana de ações propostas; nunca aceita novos argumentos."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictBool

ActionState = Literal[
    "pending",
    "approved",
    "denied",
    "expired",
    "executing",
    "completed",
    "unknown",
    "invalid",
]


class ActionDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: StrictBool


class ActionResume(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ActionResponse(BaseModel):
    id: UUID
    run_id: UUID
    session_id: UUID
    tool: str
    arguments: dict[str, object]
    fingerprint: str
    expires_at: datetime
    state: ActionState
    tool_description: str | None = None
    # Texto atual do que a ação apaga (fato ou item do perfil), lido no servidor:
    # o número sozinho não diz ao dono o que ele está aprovando.
    target: str | None = None
    # Só na resposta de `resume`: o que a ferramenta disse ao terminar.
    result: str | None = None
