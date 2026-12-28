"""Ferramentas e Policy Engine (ADR-003, D15). O modelo propõe; a política decide."""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Literal, Protocol
from uuid import UUID, uuid4

from neoson_core.engine.llm import ToolSpec
from neoson_core.engine.messages import ToolCall, ToolResult

END_CONVERSATION = "end_conversation"
SCREEN_VIEW = "screen_view"
# Controlam o corpo do robô: só fazem sentido (e só são oferecidas) na voz.
VOICE_ONLY_TOOLS = frozenset({END_CONVERSATION, SCREEN_VIEW})
GAME_TOOLS = frozenset(
    {"game_log", "game_spend", "game_correct", "game_report", "game_setup"}
)
# shortcut: sem reconhecer o dono pela voz, o jogo fica fora dela; liberar quando
# houver reconhecimento.
# O registro de decisão e o sandbox custariam mais idas ao modelo no caminho da fala.
NO_VOICE_TOOLS = GAME_TOOLS | {
    "decision_record",
    "shell_run",
    "python_run",
    "file_read",
    "file_write",
    "browser_read",
    "browser_fill",
    "browser_submit",
    "code_check",
}
# Enviar formulário só numa conversa com o dono: tarefa de fundo nunca envia (ADR-026).
NOT_IN_TASKS = frozenset({"browser_submit"})
CAMERA_LOOK = "camera_look"
CAMERA_PHOTO = "camera_photo"
PHOTO_LOOK = "photo_look"
# Tiram foto: o robô solta a prévia ao vivo, porque a câmera atende um programa por vez.
CAMERA_TOOLS = frozenset({CAMERA_LOOK, CAMERA_PHOTO})
VOICE_REPLY = "voice_reply"
PHOTO_STUDIO = "photo_studio"
# A foto volta como anexo da resposta, e só a ponte do WhatsApp envia anexos e
# notas de voz.
# shortcut: voz e tarefas não pedem foto; liberar quando a notificação levar mídia.
# As fotos do dono também só chegam por lá.
WHATSAPP_ONLY_TOOLS = frozenset({CAMERA_PHOTO, PHOTO_LOOK, VOICE_REPLY, PHOTO_STUDIO})
# Ferramentas de servidores MCP declarados pelo dono: `mcp_<servidor>_<ferramenta>`.
MCP_PREFIX = "mcp_"
# Ferramentas cuja saída vem de fora (e-mails, páginas, documentos, conversas antigas).
EXTERNAL_CONTENT_TOOLS = frozenset(
    {
        "calendar_list",
        "email_list",
        "web_fetch",
        "web_search",
        "memory_search",
        "weather_forecast",
        "camera_look",
        "photo_look",
        # Sandbox: a saída de comandos e arquivos pode trazer páginas e dados de fora.
        "shell_run",
        "python_run",
        "file_read",
        "browser_read",
        "browser_fill",
        "browser_submit",
        "code_check",
    }
)


def from_outside(tool_name: str) -> bool:
    """A saída da ferramenta é conteúdo de fora (inclui todo servidor MCP)."""
    return tool_name in EXTERNAL_CONTENT_TOOLS or tool_name.startswith(MCP_PREFIX)


def offered(name: str, channel: str) -> bool:
    """A ferramenta é oferecida (e aceita) neste canal."""
    if name in VOICE_ONLY_TOOLS:
        return channel == "voice"
    if name in WHATSAPP_ONLY_TOOLS:
        # A avaliação de skills só tem ferramentas simuladas pelas fixtures.
        return channel in ("whatsapp", "skill_eval")
    if name in NOT_IN_TASKS and channel == "task":
        return False
    return name not in NO_VOICE_TOOLS or channel != "voice"


class RiskLevel(StrEnum):
    READ = "read"
    SENSITIVE_WRITE = "sensitive_write"
    FORBIDDEN = "forbidden"


# Reserva da execução para o modelo responder depois de um job longo.
ANSWER_SECONDS = 15


@dataclass(frozen=True, slots=True)
class ToolContext:
    run_id: UUID
    session_id: UUID
    action_id: UUID | None = None
    # Tarefa de fundo, sem ninguém olhando: o sandbox roda sem rede (nada sai).
    offline: bool = False
    deadline: datetime | None = None

    def job_seconds(self, wanted: int) -> int:
        """Tempo de um job que ainda deixa a execução responder com o resultado."""
        if self.deadline is None:
            return wanted
        left = (self.deadline - datetime.now(UTC)).total_seconds() - ANSWER_SECONDS
        return max(1, min(wanted, int(left)))


class ToolRejected(Exception):
    """Pedido de ferramenta inválido (nome desconhecido ou argumentos fora do schema).

    `summary` é seguro para devolver ao modelo.
    """

    def __init__(self, summary: str) -> None:
        super().__init__(summary)
        self.summary = summary


class ToolCatalog(Protocol):
    """Registro de ferramentas: descreve, valida e executa (a política fica fora)."""

    def specs(self) -> tuple[ToolSpec, ...]: ...

    def check(self, call: ToolCall) -> RiskLevel:
        """Nível de risco da ferramenta; `ToolRejected` se o pedido for inválido."""
        ...

    async def execute(self, call: ToolCall, context: ToolContext) -> ToolResult: ...


class Verdict(StrEnum):
    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    DENY = "deny"


@dataclass(frozen=True, slots=True)
class Approval:
    """Autoriza uma ação concreta (ferramenta + argumentos) até `expires_at`."""

    fingerprint: str
    expires_at: datetime
    approval_id: UUID = field(default_factory=uuid4)


ApprovalMode = Literal["required_for_sensitive", "always"]


class PolicyEngine:
    def __init__(self, mode: ApprovalMode = "required_for_sensitive") -> None:
        if mode not in ("required_for_sensitive", "always"):
            raise ValueError(f"Modo de aprovação desconhecido: {mode}.")
        self._mode = mode
        self._approvals: dict[str, Approval] = {}

    @property
    def mode(self) -> ApprovalMode:
        return self._mode

    def evaluate(
        self, call: ToolCall, risk: RiskLevel, now: datetime | None = None
    ) -> Verdict:
        if risk is RiskLevel.FORBIDDEN:
            return Verdict.DENY
        needs_approval = self._mode == "always" or risk is RiskLevel.SENSITIVE_WRITE
        if not needs_approval:
            return Verdict.ALLOW
        if self._consume(fingerprint(call), now or datetime.now(UTC)):
            return Verdict.ALLOW
        return Verdict.REQUIRE_APPROVAL

    def grant(
        self, call: ToolCall, ttl: timedelta, now: datetime | None = None
    ) -> Approval:
        approval = Approval(
            fingerprint=fingerprint(call),
            expires_at=(now or datetime.now(UTC)) + ttl,
        )
        self._approvals[approval.fingerprint] = approval
        return approval

    def _consume(self, key: str, now: datetime) -> bool:
        approval = self._approvals.pop(key, None)
        return approval is not None and now < approval.expires_at


def fingerprint(call: ToolCall) -> str:
    """Identifica a ação: nome + argumentos canônicos (não depende do `call.id`)."""
    canonical = json.dumps(
        {"name": call.name, "arguments": dict(call.arguments)},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
