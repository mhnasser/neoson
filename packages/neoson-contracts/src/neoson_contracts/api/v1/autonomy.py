"""Autonomia pelo painel: níveis por categoria, decisões registradas e feedback."""

from datetime import datetime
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


class LevelChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: Level


class FeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    useful: bool
    note: str | None = Field(default=None, max_length=300)
