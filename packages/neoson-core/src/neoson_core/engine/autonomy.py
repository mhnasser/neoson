"""Autonomia por categoria, registro de decisões e feedback das iniciativas (ADR-023).

Os níveis valem só para escrita interna: `ask` pede o sim do dono, `notify` faz e
acrescenta um aviso fixo à resposta, `silent` faz sem aviso extra. Escrita externa
(agenda, e-mail) continua sempre com a aprovação concreta da ADR-003/012.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

Level = Literal["ask", "notify", "silent"]
Category = Literal["memory", "profile", "tasks", "documents", "game"]
Rating = Literal["low", "medium", "high"]
Urgency = Literal["low", "normal", "high"]
Feedback = Literal["useful", "not_useful"]

LEVELS: tuple[Level, ...] = ("ask", "notify", "silent")
# Sem escolha do dono, o comportamento de antes: faz e o modelo conta se quiser.
DEFAULT_LEVEL: Level = "silent"
CATEGORIES: dict[Category, str] = {
    "memory": "a memória",
    "profile": "o perfil",
    "tasks": "as tarefas e objetivos",
    "documents": "os documentos",
    "game": "o jogo",
}
CATEGORY_TOOLS: dict[str, Category] = {
    "memory_save": "memory",
    "memory_forget": "memory",
    # shortcut: anotações contam como memória; separar se o dono quiser outro nível.
    "note_save": "memory",
    "note_update": "memory",
    "note_delete": "memory",
    "note_category_create": "memory",
    "profile_save": "profile",
    "profile_forget": "profile",
    "task_create": "tasks",
    "task_update": "tasks",
    "task_cancel": "tasks",
    "goal_create": "tasks",
    "goal_update": "tasks",
    "function_request": "tasks",
    "document_save": "documents",
    "game_log": "game",
    "game_spend": "game",
    "game_correct": "game",
    "game_setup": "game",
}


def notice(categories: Sequence[Category]) -> str:
    """Aviso fixo do nível `notify`, sem emoji (a voz lê o texto)."""
    labels = [CATEGORIES[c] for c in dict.fromkeys(categories)]
    joined = (
        labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " e " + labels[-1]
    )
    return f"Aviso: alterei {joined} sem perguntar."


class AutonomySettings(Protocol):
    async def levels(self) -> Mapping[Category, Level]:
        """Só as categorias que o dono escolheu; o resto fica em `DEFAULT_LEVEL`."""
        ...


@dataclass(frozen=True, slots=True)
class Alternative:
    option: str
    risk: Rating
    cost: Rating
    benefit: Rating
    reversible: bool


@dataclass(frozen=True, slots=True)
class Decision:
    title: str
    alternatives: tuple[Alternative, ...]
    chosen: int  # índice em `alternatives`
    urgency: Urgency
    confidence: float  # 0 a 1
    reason: str | None = None
    # Preenchidos na leitura.
    id: int = 0
    created_at: datetime | None = None
    channel: str | None = None
    feedback: Feedback | None = None
    feedback_note: str | None = None


class InitiativeLog(Protocol):
    async def record(
        self, decision: Decision, run_id: UUID, session_id: UUID
    ) -> int: ...

    async def rate_decision(
        self, decision_id: int, feedback: Feedback, note: str | None
    ) -> bool:
        """`False` se a decisão não existe."""
        ...

    async def rate_last_notice(
        self, session_id: UUID, since: datetime, feedback: Feedback, note: str | None
    ) -> bool:
        """Avalia o último aviso entregue nesta conversa desde `since`."""
        ...
