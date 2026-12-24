"""Construtor de funções (ADR-007): o NeoSon pede, o agente de código implementa por PR.

O NeoSon nunca escreve nem publica código. Quando falta uma função, ele pergunta se o
dono quer que ela seja criada e, com o sim, registra a especificação. O agente de
código implementa com testes e CI e marca o pedido para revisão. O dono decide
publicar no painel, e cada uso da função nova pede o sim dele (`tools/built`).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

Status = Literal["requested", "building", "review", "approved", "published", "rejected"]
STATUS_LABELS: dict[str, str] = {
    "requested": "pedida",
    "building": "em construção",
    "review": "pronta, esperando o seu sim para publicar",
    "approved": "aprovada, esperando a implantação",
    "published": "publicada",
    "rejected": "recusada",
}
# O agente de código avança estes passos; `approved` só vem da decisão do dono.
AGENT_STEPS: dict[str, tuple[str, ...]] = {
    "requested": ("building", "rejected"),
    "building": ("review", "rejected"),
    "approved": ("published",),
}


@dataclass(frozen=True, slots=True)
class FunctionSpec:
    name: str
    summary: str
    inputs: str
    output: str
    example: str
    external: bool  # escreve ou envia algo fora do NeoSon


@dataclass(frozen=True, slots=True)
class FunctionRequest:
    id: int
    spec: FunctionSpec
    status: Status
    pr_url: str | None
    created_at: datetime
    updated_at: datetime
    draft: str | None = None  # código conferido no sandbox; dado, não instrução


class FunctionRequests(Protocol):
    async def create(
        self,
        spec: FunctionSpec,
        run_id: UUID,
        session_id: UUID,
        draft: str | None = None,
    ) -> FunctionRequest | None:
        """`None` se já existe pedido com esse nome."""
        ...

    async def requests(self) -> Sequence[FunctionRequest]: ...


def request_line(request: FunctionRequest) -> str:
    line = f"#{request.id} {request.spec.name}: {STATUS_LABELS[request.status]}"
    return line + (f" ({request.pr_url})" if request.pr_url else "")
