"""Porta de processamento de documentos em segundo plano; não participa da voz."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

DocumentKind = Literal["pdf", "image"]


class ComputeConflict(Exception):
    """Reserva, resultado ou fonte não está mais disponível."""


@dataclass(frozen=True, slots=True)
class ComputeLease:
    job_id: str
    lease_id: str = field(repr=False)
    source_sha256: str
    expires_at: datetime
    kind: DocumentKind
    size_bytes: int
    limits: Mapping[str, int | float]


class ComputeQueue(Protocol):
    @property
    def max_result_bytes(self) -> int: ...

    def claim(self, kinds: Sequence[DocumentKind]) -> ComputeLease | None: ...

    def read_input(self, job_id: str, lease_id: str, source_sha256: str) -> bytes: ...

    def complete(
        self,
        job_id: str,
        lease_id: str,
        source_sha256: str,
        pages: Sequence[Mapping[str, object]],
        error: str | None = None,
    ) -> None: ...
