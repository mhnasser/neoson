"""Revisão da memória pelo painel: fatos, perfil e fatos pendentes do grafo."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class MemoryFactItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    namespace: Literal["user", "neoson"]
    kind: str
    content: str
    evidence: int
    confidence: float
    created_at: datetime


class ProfileEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    section: str
    content: str
    created_at: datetime


class GraphPendingItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    subject: str
    relation: str
    object: str
    confirmed: bool  # o mesmo trio já foi ativado por outra fonte
    rejected: bool  # o mesmo trio já foi retirado por outra fonte


class MemoryReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    facts: list[MemoryFactItem]
    profile: list[ProfileEntry]
    graph_pending: list[GraphPendingItem] | None = None  # `None`: grafo desligado


class GraphDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    activate: bool
    reason: str | None = Field(default=None, max_length=200)
