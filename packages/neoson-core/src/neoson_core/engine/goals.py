"""Objetivos de curto, médio e longo prazo, com as tarefas ligadas a cada um."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal, Protocol

Horizon = Literal["short", "medium", "long"]
GoalStatus = Literal["active", "done", "dropped"]
HORIZONS: dict[str, str] = {
    "short": "curto prazo",
    "medium": "médio prazo",
    "long": "longo prazo",
}


@dataclass(frozen=True, slots=True)
class Goal:
    id: int
    title: str
    horizon: Horizon
    status: GoalStatus = "active"
    progress: int = 0  # 0 a 100, informado pelo dono
    blocker: str | None = None
    target_date: date | None = None
    # Calculados na leitura, a partir das tarefas ligadas.
    tasks_done: int = 0
    tasks_open: int = 0
    tasks_blocked: int = 0  # abertas, esperando uma dependência


class GoalStore(Protocol):
    async def create(self, goal: Goal) -> Goal: ...

    async def get(self, goal_id: int) -> Goal | None: ...

    async def save(self, goal: Goal) -> bool:
        """`False` se o objetivo não existe."""
        ...

    async def goals(self, include_closed: bool = False) -> Sequence[Goal]: ...


def goal_line(goal: Goal) -> str:
    parts = [HORIZONS[goal.horizon], f"{goal.progress}%"]
    if goal.target_date is not None:
        parts.append(f"até {goal.target_date:%d/%m/%Y}")
    if goal.status != "active":
        parts.append({"done": "concluído", "dropped": "abandonado"}[goal.status])
    line = f"#{goal.id} {goal.title} ({', '.join(parts)})"
    tasks = goal.tasks_open + goal.tasks_done
    if tasks:
        line += f"; tarefas: {goal.tasks_done} de {tasks} concluídas"
        if goal.tasks_blocked:
            line += f", {goal.tasks_blocked} esperando outra"
    if goal.blocker:
        line += f"; impedimento: {goal.blocker}"
    return line
