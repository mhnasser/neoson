"""Porta da memória curada (§9.1, D10): fatos com origem, usados no contexto."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

Namespace = Literal["user", "neoson"]
FactKind = Literal[
    "preference", "habit", "need", "fact", "reflection", "autobiographical"
]
KIND_LABELS: dict[str, str] = {
    "preference": "preferência",
    "habit": "hábito",
    "need": "necessidade",
    "fact": "fato",
    "reflection": "reflexão",
    "autobiographical": "autobiográfico",
}
# Valem para qualquer resposta, então entram no prompt antes dos mais recentes.
STANDING_KINDS = ("preference", "need")


@dataclass(frozen=True, slots=True)
class MemoryFact:
    id: int
    namespace: Namespace
    content: str
    created_at: datetime
    source_session_id: UUID | None = None
    source_run_id: UUID | None = None
    kind: FactKind = "fact"
    confidence: float = 1.0
    # Quantas vezes o mesmo fato foi guardado; a origem fica sendo a primeira.
    evidence: int = 1


class CuratedMemory(Protocol):
    async def save(
        self,
        namespace: Namespace,
        content: str,
        session_id: UUID | None,
        run_id: UUID | None,
        kind: FactKind = "fact",
        confidence: float = 1.0,
        replaces: int | None = None,
    ) -> MemoryFact:
        """Um fato ativo igual (sem diferenciar maiúsculas) ganha uma evidência.

        `replaces`: o fato corrigido por este, esquecido na mesma gravação.
        """
        ...

    async def forget(self, fact_id: int) -> bool:
        """`False` se o fato não existe ou já foi esquecido."""
        ...

    async def active(self, limit: int) -> Sequence[MemoryFact]:
        """Ativos: preferências e necessidades, depois os confirmados por último."""
        ...

    async def related(
        self, text: str, exclude: Collection[int], limit: int
    ) -> Sequence[MemoryFact]:
        """Fatos ativos com palavras do texto, os mais próximos primeiro."""
        ...
