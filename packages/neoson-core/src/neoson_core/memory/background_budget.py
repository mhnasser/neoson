"""Orçamento mensal do trabalho de fundo (ADR-023), com reserva de pior caso.

O gasto do mês, no fuso do dono, soma o custo real das execuções de tarefa (ou a
reserva, enquanto o worker não gravou o uso) com as reservas da curadoria e do grafo e
o custo dos resumos de episódios e do ciclo de sono.
"""

import asyncio
from contextlib import closing
from datetime import UTC, datetime, time, tzinfo
from pathlib import Path
from uuid import UUID

from neoson_core.infrastructure.db import connect, migrate, transaction
from neoson_core.infrastructure.outbox import iso


class SqliteBackgroundBudget:
    def __init__(
        self, path: Path, zone: tzinfo, monthly_usd: float, worst_usd: float | None
    ) -> None:
        """`worst_usd`: custo máximo de uma execução; `None` (sem preço) recusa tudo."""
        self._path, self._zone = path, zone
        self._monthly, self._worst = monthly_usd, worst_usd
        with closing(connect(path)) as connection:
            migrate(connection)

    async def spent(self, now: datetime) -> float:
        return await asyncio.to_thread(self._spent, now)

    @property
    def worst_usd(self) -> float | None:
        return self._worst

    async def fits(self, now: datetime) -> bool:
        """Cabe mais uma execução de pior caso no mês; `False` sem preço."""
        return await asyncio.to_thread(self._fits, now)

    async def reserve(self, task_id: int, claim_id: str, now: datetime) -> bool:
        """Reserva o pior caso se cabe no mês; `False` se não cabe ou não há preço."""
        return await asyncio.to_thread(self._reserve, task_id, claim_id, now)

    async def bind_run(self, claim_id: str, run_id: UUID) -> None:
        await asyncio.to_thread(self._bind_run, claim_id, run_id)

    def _month_start(self, now: datetime) -> str:
        local = now.astimezone(self._zone)
        return iso(datetime.combine(local.date().replace(day=1), time(), self._zone))

    def _spent(self, now: datetime) -> float:
        start = self._month_start(now)
        with closing(connect(self._path)) as c:
            tasks = c.execute(
                "SELECT COALESCE(SUM(COALESCE(u.cost_usd, a.reserved_cost_usd)), 0)"
                " FROM background_attempts a LEFT JOIN usage_records u"
                " ON u.run_id = a.run_id WHERE a.started_at >= ?",
                (start,),
            ).fetchone()[0]
            # Sem preço, curadoria, descoberta de skills e grafo reservam NULL; valem os
            # tetos diários deles.
            others = sum(
                c.execute(
                    f"SELECT COALESCE(SUM(reserved_cost_usd), 0) FROM {table}"
                    " WHERE started_at >= ?",
                    (start,),
                ).fetchone()[0]
                for table in (
                    "curation_attempts",
                    "skill_discoveries",
                    "graph_attempts",
                )
            )
            episodes = c.execute(
                "SELECT COALESCE(SUM(COALESCE(cost_usd, reserved_cost_usd)), 0)"
                " FROM episodes WHERE created_at >= ?",
                (start,),
            ).fetchone()[0]
            sleep = c.execute(
                "SELECT COALESCE(SUM(COALESCE(u.cost_usd, s.reserved_cost_usd)), 0)"
                " FROM sleep_steps s LEFT JOIN usage_records u ON u.run_id = s.run_id"
                " WHERE s.started_at >= ?",
                (start,),
            ).fetchone()[0]
        return float(tasks) + float(others) + float(episodes) + float(sleep)

    def _fits(self, now: datetime) -> bool:
        worst = self._worst
        return worst is not None and self._spent(now) + worst <= self._monthly

    def _reserve(self, task_id: int, claim_id: str, now: datetime) -> bool:
        if not self._fits(now):
            return False
        with closing(connect(self._path)) as connection, transaction(connection):
            connection.execute(
                "INSERT INTO background_attempts"
                " (claim_id, task_id, started_at, reserved_cost_usd)"
                " VALUES (?, ?, ?, ?)",
                (claim_id, task_id, iso(now.astimezone(UTC)), self._worst),
            )
        return True

    def _bind_run(self, claim_id: str, run_id: UUID) -> None:
        with closing(connect(self._path)) as connection, transaction(connection):
            connection.execute(
                "UPDATE background_attempts SET run_id = ? WHERE claim_id = ?",
                (str(run_id), claim_id),
            )
