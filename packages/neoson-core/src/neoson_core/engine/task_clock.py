"""Relógio das tarefas (ADR-023): executa as vencidas sem depender de pedido.

Lembrete vira notificação. Tarefa `agent` roda no engine de fundo, sem principal (nunca
cria ação aprovável), no canal `task`, dentro do orçamento mensal.
"""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from neoson_core.engine.conversation import Engine, RunStatus, UserMessage
from neoson_core.engine.notifications import NotificationStore
from neoson_core.engine.tasks import Claimed, TaskQueue, next_run, parse_rule

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
RETRY = timedelta(minutes=5)
LATE = timedelta(minutes=10)
# Por tick: o resto espera o próximo, para o laço devolver a vez à voz.
MAX_PER_TICK = 20


class BackgroundBudget(Protocol):
    async def reserve(self, task_id: int, claim_id: str, now: datetime) -> bool: ...

    async def bind_run(self, claim_id: str, run_id: UUID) -> None: ...


class TaskClock:
    def __init__(
        self,
        tasks: TaskQueue,
        notifications: NotificationStore,
        clock: Callable[[], datetime],
        *,
        lease_seconds: float,
        engine: Engine | None = None,
        budget: BackgroundBudget | None = None,
    ) -> None:
        self._tasks, self._notifications = tasks, notifications
        self._clock, self._lease = clock, lease_seconds
        self._engine, self._budget = engine, budget

    async def run(self, interval_seconds: float) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                # Nunca para o relógio: a tarefa fica com o lease e volta depois.
                logger.exception("relógio de tarefas falhou neste ciclo")
            await asyncio.sleep(interval_seconds)

    async def tick(self) -> int:
        """Processa as vencidas, uma por vez; devolve quantas concluiu ou devolveu."""
        # shortcut: uma execução de fundo por vez, em sequência; paralelizar só se a
        # fila de tarefas `agent` crescer a ponto de atrasar os lembretes.
        agents = self._engine is not None and self._budget is not None
        handled = 0
        while handled < MAX_PER_TICK:
            now = self._clock()
            claimed = await self._tasks.claim_due(now, self._lease, agents)
            if claimed is None:
                break
            handled += 1
            if claimed.task.kind == "reminder":
                await self._remind(claimed, now)
            elif not await self._agent(claimed, now):
                agents = False
        return handled

    async def _remind(self, claimed: Claimed, now: datetime) -> None:
        task, zone = claimed.task, now.tzinfo or UTC
        text = f"⏰ Lembrete: {task.title}"
        if now - claimed.scheduled > LATE:
            text += f" (era para {claimed.scheduled.astimezone(zone):%d/%m %H:%M})"
        await self._notifications.create(
            "whatsapp",
            text,
            "high",
            claimed.scheduled,
            dedup_key=_key(claimed),
            task_id=task.id,
        )
        await self._tasks.finish(claimed, self._next(claimed, now))

    async def _agent(self, claimed: Claimed, now: datetime) -> bool:
        """`False` quando o orçamento do mês não comporta outra execução."""
        assert self._engine is not None and self._budget is not None
        if not await self._budget.reserve(claimed.task.id, claimed.claim_id, now):
            await self._tasks.release(claimed)
            await self._notifications.create(
                "whatsapp",
                "Parei os trabalhos de fundo: o orçamento deste mês acabou ou falta o "
                "preço do modelo. Os lembretes continuam.",
                "normal",
                now,
                dedup_key=f"budget:{now:%Y-%m}",
            )
            return False
        task = claimed.task
        prompt = f"Tarefa agendada #{task.id}: {task.title}."
        if task.expected_result:
            prompt += f" Resultado esperado: {task.expected_result}."
        prompt += " Faça o trabalho e responda com o resultado, para o dono ler depois."
        try:
            result = await self._engine.run(
                UserMessage(
                    prompt,
                    session_id=claimed.session_id,
                    channel="task",
                    expected_result=task.expected_result,
                )
            )
        except Exception:
            logger.exception("tarefa %s falhou no engine de fundo", task.id)
            await self._fail(claimed, now, "engine_error")
            return True
        await self._budget.bind_run(claimed.claim_id, result.run_id)
        if result.status is RunStatus.FAILED:
            await self._fail(claimed, now, "run_failed", result.session_id)
            return True
        await self._notifications.create(
            "whatsapp",
            f"Tarefa #{task.id} ({task.title}):\n{result.text}",
            "normal",
            now,
            dedup_key=f"{_key(claimed)}:resultado",
            task_id=task.id,
        )
        await self._tasks.finish(
            claimed, self._next(claimed, now), session_id=result.session_id
        )
        return True

    async def _fail(
        self, claimed: Claimed, now: datetime, error: str, session: UUID | None = None
    ) -> None:
        if claimed.attempts < MAX_ATTEMPTS:
            await self._tasks.finish(claimed, now + RETRY, error, session_id=session)
            return
        await self._tasks.finish(
            claimed, claimed.scheduled, error, pause=True, session_id=session
        )
        await self._notifications.create(
            "whatsapp",
            f"Pausei a tarefa #{claimed.task.id} ({claimed.task.title}): falhou "
            f"{MAX_ATTEMPTS} vezes. Peça para retomá-la quando quiser.",
            "normal",
            now,
            dedup_key=f"{_key(claimed)}:pausa",
            task_id=claimed.task.id,
        )

    @staticmethod
    def _next(claimed: Claimed, now: datetime) -> datetime | None:
        # A partir de agora: depois de a Pi ficar desligada, não dispara as perdidas.
        after = max(now, claimed.scheduled)
        return next_run(parse_rule(claimed.task.rule), after, now.tzinfo or UTC)


def _key(claimed: Claimed) -> str:
    return f"task:{claimed.task.id}:{claimed.scheduled.astimezone(UTC).isoformat()}"
