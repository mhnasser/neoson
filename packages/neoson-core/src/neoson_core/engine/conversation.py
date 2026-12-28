from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal, Protocol
from uuid import UUID

from neoson_core.engine.llm import TextObserver, Usage
from neoson_core.engine.messages import ToolCall

EngineActivity = Literal["thinking", "using_tool", "using_camera"]
# O que a tela do robô deve mostrar depois da resposta (só no canal de voz).
ScreenChoice = Literal["camera", "face"]
ActivityObserver = Callable[[EngineActivity], None]


@dataclass(frozen=True, slots=True)
class Unfinished:
    """O que a continuação herda do pedido que parou numa aprovação."""

    # Ações que o dono já respondeu neste pedido: não voltam a ser propostas.
    answered: tuple[ToolCall, ...]
    # Skill em uso (id, versão e selo): os limites dela valem até o fim do pedido.
    skill: tuple[str, str, str] | None = None


@dataclass(frozen=True, slots=True)
class UserMessage:
    text: str
    session_id: UUID | None = None
    channel: str = "http"
    principal: str | None = None
    # Chegou como áudio e foi transcrita (robô ou nota de voz do WhatsApp).
    spoken: bool = False
    # Mensagem citada: vale como dado neste pedido e não fica como fala do dono.
    quoted: str | None = None
    # Encaminhada: o texto é de outra pessoa e conta como conteúdo de fora.
    forwarded: bool = False
    on_activity: ActivityObserver | None = field(
        default=None, repr=False, compare=False
    )
    on_text: TextObserver | None = field(default=None, repr=False, compare=False)
    # Tarefa de fundo: a resposta final é conferida com isto antes de concluir.
    expected_result: str | None = None
    # Só faz o que falta do último pedido: `text` repete esse pedido, já gravado no
    # histórico, e o dono não disse nada novo.
    finishing: Unfinished | None = None


class RunStatus(StrEnum):
    COMPLETED = "completed"
    NEEDS_APPROVAL = "needs_approval"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class RunResult:
    run_id: UUID
    text: str
    status: RunStatus
    usage: Usage = field(default_factory=Usage)
    model: str | None = None
    session_id: UUID | None = None
    end_conversation: bool = False
    screen: ScreenChoice | None = None
    # A resposta deve ir como nota de voz (pedido digitado no WhatsApp).
    voice_reply: bool = False


class Engine(Protocol):
    """Porta de entrada do motor: uma mensagem do usuário gera uma execução."""

    async def run(self, message: UserMessage) -> RunResult: ...
