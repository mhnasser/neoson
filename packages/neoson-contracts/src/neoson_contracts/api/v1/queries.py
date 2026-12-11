"""Consultas da API v1: execução, sessão, prontidão e resumo de métricas (§12)."""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from neoson_contracts.api.v1.messages import MessageStatus


class RunUsage(BaseModel):
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cached_tokens: int = Field(ge=0)


class RunSpan(BaseModel):
    """Um passo do trace: tipo, nome, estado e duração; nunca argumentos ou textos."""

    seq: int = Field(ge=0)
    kind: str
    name: str
    status: str
    started_at: datetime
    duration_ms: int = Field(ge=0)
    tokens: int | None = None
    error_code: str | None = None
    detail: str | None = None


class RunResponse(BaseModel):
    protocol_version: Literal[1] = 1
    run_id: UUID
    session_id: UUID
    status: MessageStatus
    text: str | None
    model: str | None
    started_at: datetime
    ended_at: datetime
    usage: RunUsage
    channel: str | None = None
    error_code: str | None = None
    cost_usd: float | None = None
    spans: list[RunSpan] | None = None


class RunListItem(BaseModel):
    run_id: UUID
    session_id: UUID
    channel: str
    status: MessageStatus
    model: str | None
    error_code: str | None
    started_at: datetime
    ended_at: datetime
    duration_ms: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    cost_usd: float | None


class RunPage(BaseModel):
    """Mais recentes primeiro; `next_before` pede a página anterior."""

    protocol_version: Literal[1] = 1
    items: list[RunListItem]
    next_before: str | None


class SessionMessage(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    content: str
    created_at: datetime
    run_id: UUID | None


class SessionResponse(BaseModel):
    """Mensagens mais recentes primeiro; `next_before` pede a página anterior."""

    protocol_version: Literal[1] = 1
    session_id: UUID
    channel: str
    created_at: datetime
    messages: list[SessionMessage]
    next_before: int | None


class ReadyResponse(BaseModel):
    protocol_version: Literal[1] = 1
    status: Literal["ready", "not_ready"]
    checks: dict[str, bool]


class MetricsSummary(BaseModel):
    protocol_version: Literal[1] = 1
    day: date
    runs_total: int = Field(ge=0)
    completed: int = Field(ge=0)
    failed: int = Field(ge=0)
    waiting_approval: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cached_tokens: int = Field(ge=0)
    cost_usd: float | None
    runs_without_cost: int = Field(ge=0)
    outbox_pending: int = Field(ge=0)
    outbox_dead_letter: int = Field(ge=0)


class Percentiles(BaseModel):
    p50_ms: int | None
    p95_ms: int | None
    count: int = Field(ge=0)


class DayStats(BaseModel):
    day: date
    runs_total: int = Field(ge=0)
    failed: int = Field(ge=0)
    waiting_approval: int = Field(ge=0)
    tokens: int = Field(ge=0)
    cost_usd: float | None
    runs_without_cost: int = Field(ge=0)


class FailureCount(BaseModel):
    code: str
    count: int = Field(ge=0)


class ToolStats(BaseModel):
    name: str
    calls: int = Field(ge=0)
    errors: int = Field(ge=0)
    avg_ms: int = Field(ge=0)


class ApprovalCount(BaseModel):
    state: str
    count: int = Field(ge=0)


class SkillVersion(BaseModel):
    id: str
    version: str
    status: str
    approved_at: datetime


class ConfigChange(BaseModel):
    changed_at: datetime
    keys: list[str]


class ObservabilityResponse(BaseModel):
    """Resumo do período para o painel: custos, latência, falhas e mudanças."""

    protocol_version: Literal[1] = 1
    days: list[DayStats]
    run_latency: Percentiles
    voice_first_audio: Percentiles
    failures: list[FailureCount]
    tools: list[ToolStats]
    approvals: list[ApprovalCount]
    skills: list[SkillVersion]
    config_changes: list[ConfigChange]
    outbox_pending: int = Field(ge=0)
    outbox_dead_letter: int = Field(ge=0)
