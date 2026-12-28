"""Quadro de tarefas do painel: o dono vê, cria, pausa, retoma e cancela."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

TaskKind = Literal["reminder", "agent"]
Priority = Literal["low", "normal", "high"]


class TaskItem(BaseModel):
    id: int
    kind: TaskKind
    title: str
    rule: str
    schedule: str = Field(description="A regra em português, ex.: 'todo dia às 08:00'.")
    status: Literal["active", "paused", "done", "cancelled"]
    priority: Priority
    next_run_at: datetime | None
    due_at: datetime | None
    expected_result: str | None
    last_error: str | None
    updated_at: datetime


class TaskBoard(BaseModel):
    protocol_version: Literal[1] = 1
    items: list[TaskItem] = Field(
        description="Abertas pela próxima execução, depois as últimas encerradas."
    )


class TaskCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protocol_version: Literal[1] = 1
    title: str = Field(min_length=2, max_length=300)
    rule: str = Field(
        max_length=60,
        description="once AAAA-MM-DD HH:MM, daily HH:MM, weekdays HH:MM,"
        " weekly mon,thu HH:MM ou every Nm, no horário local.",
    )
    kind: TaskKind = "reminder"
    priority: Priority = "normal"
    due: str | None = Field(default=None, max_length=20)
    expected_result: str | None = Field(default=None, max_length=300)


class TaskStatusChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protocol_version: Literal[1] = 1
    status: Literal["active", "paused", "done", "cancelled"]


class GoalItem(BaseModel):
    id: int
    title: str
    horizon: Literal["short", "medium", "long"]
    status: Literal["active", "done", "dropped"]
    progress: int
    blocker: str | None
    target_date: str | None
    tasks_done: int
    tasks_open: int
    tasks_blocked: int = Field(description="Abertas esperando outra tarefa.")


class GoalBoard(BaseModel):
    protocol_version: Literal[1] = 1
    items: list[GoalItem]
