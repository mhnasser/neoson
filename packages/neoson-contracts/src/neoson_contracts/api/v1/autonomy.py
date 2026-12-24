"""Autonomia pelo painel: níveis por categoria, decisões registradas e feedback."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Level = Literal["ask", "notify", "silent"]
Rating = Literal["low", "medium", "high"]
Feedback = Literal["useful", "not_useful"]


class AutonomyLevelItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Literal["memory", "profile", "tasks", "documents", "game"]
    level: Level


class DecisionAlternative(BaseModel):
    model_config = ConfigDict(extra="forbid")

    option: str
    risk: Rating
    cost: Rating
    benefit: Rating
    reversible: bool


class DecisionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    title: str
    alternatives: list[DecisionAlternative]
    chosen: int  # índice em `alternatives`
    urgency: Literal["low", "normal", "high"]
    confidence: float
    reason: str | None
    channel: str | None
    created_at: datetime
    feedback: Feedback | None
    feedback_note: str | None


class AutonomyBoard(BaseModel):
    model_config = ConfigDict(extra="forbid")

    levels: list[AutonomyLevelItem]
    decisions: list[DecisionItem]


class ProposalItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    week: date
    kind: Literal["prompt", "persona", "skill", "config", "retrieval"]
    title: str
    evidence: str
    metric: str
    direction: Literal["down", "up"]
    baseline: float
    latest: float | None  # medida nas semanas seguintes
    latest_at: datetime | None
    status: Literal["pending", "accepted", "rejected"]
    decided_at: datetime | None
    note: str | None
    created_at: datetime


class SelfReviewBoard(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_day: date | None
    report: str | None  # o último relatório semanal
    proposals: list[ProposalItem]


class ProposalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accept: bool
    note: str | None = Field(default=None, max_length=300)


class FunctionItem(BaseModel):
    """Pedido do construtor de funções; `review` espera o sim do dono para publicar."""

    model_config = ConfigDict(extra="forbid")

    id: int
    name: str
    summary: str
    inputs: str
    output: str
    example: str
    external: bool
    status: Literal[
        "requested", "building", "review", "approved", "published", "rejected"
    ]
    pr_url: str | None
    created_at: datetime
    updated_at: datetime


class FunctionBoard(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[FunctionItem]


class FunctionDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    publish: bool


class LevelChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: Level


class FeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    useful: bool
    note: str | None = Field(default=None, max_length=300)
