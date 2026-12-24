"""Sandbox da Pi (ADR-026): terminal, Python e arquivos isolados do resto do NeoSon.

O motor só conhece o contrato. Quem executa é um adaptador que chama o wrapper do
sistema, e tudo o que volta é conteúdo de fora. A voz tem prioridade: um job novo
espera o fim da fala, e os que estão rodando ficam congelados durante um turno de voz.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

Kind = Literal["shell", "python", "read", "write", "browser"]


@dataclass(frozen=True, slots=True)
class SandboxResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False
    truncated: bool = False


class SandboxBusy(Exception):
    """A voz continuou ocupada além da espera; o job não começou."""


class SandboxRunner(Protocol):
    async def run(
        self,
        session_id: UUID,
        kind: Kind,
        value: str,
        *,
        content: str = "",
        timeout: int = 60,
        network: bool = True,
    ) -> SandboxResult: ...


class VoiceGate:
    """Turnos de voz e jobs do sandbox não disputam a Pi.

    `pause` recebe "freeze" ou "thaw" e é chamado quando um turno de voz começa ou
    termina com jobs rodando.
    """

    def __init__(self, pause: Callable[[str], Awaitable[None]] | None = None) -> None:
        self.pause = pause
        self._voice = 0
        self._jobs = 0
        self._quiet = asyncio.Event()
        self._quiet.set()

    @asynccontextmanager
    async def voice_turn(self) -> AsyncIterator[None]:
        self._voice += 1
        self._quiet.clear()
        if self._voice == 1 and self._jobs and self.pause is not None:
            await self.pause("freeze")
        try:
            yield
        finally:
            self._voice -= 1
            if self._voice == 0:
                self._quiet.set()
                if self._jobs and self.pause is not None:
                    await self.pause("thaw")

    @asynccontextmanager
    async def job(self, wait_seconds: float = 30) -> AsyncIterator[None]:
        """Só começa com a voz parada; `SandboxBusy` se ela não parar a tempo."""
        try:
            await asyncio.wait_for(self._quiet.wait(), wait_seconds)
        except TimeoutError:
            raise SandboxBusy from None
        self._jobs += 1
        try:
            yield
        finally:
            self._jobs -= 1
