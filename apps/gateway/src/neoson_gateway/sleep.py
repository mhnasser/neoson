"""Fontes do ciclo de sono: leem os dados que os passos com modelo recebem no pedido."""

import asyncio
import logging
from contextlib import closing
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from uuid import uuid4

from neoson_core.engine.curated import KIND_LABELS, CuratedMemory
from neoson_core.engine.goals import goal_line
from neoson_core.engine.integrations import CalendarReader, EmailReader
from neoson_core.engine.tasks import UNDATED
from neoson_core.engine.tools import ToolContext
from neoson_core.infrastructure.db import connect
from neoson_core.infrastructure.outbox import iso
from neoson_core.memory.episodes import SqliteEpisodeStore
from neoson_core.memory.goals import SqliteGoalStore
from neoson_core.memory.queries import task_board
from neoson_core.tools.weather import WEEKDAYS, WeatherArguments, WeatherForecast

logger = logging.getLogger(__name__)

MAX_FACTS = 60
MAX_EPISODES = 20
MAX_MAIL = 15
MAX_EVENTS = 20
DAY = timedelta(hours=24)


class GatewaySleepSources:
    def __init__(
        self,
        db: Path,
        zone: tzinfo,
        memory: CuratedMemory,
        *,
        calendar: CalendarReader | None = None,
        email: EmailReader | None = None,
        weather: WeatherForecast | None = None,
    ) -> None:
        self._db, self._zone, self._memory = db, zone, memory
        self._episodes = SqliteEpisodeStore(db)
        self._goals = SqliteGoalStore(db)
        self._calendar, self._email, self._weather = calendar, email, weather

    async def memory(self, now: datetime) -> str:
        facts = await self._memory.active(MAX_FACTS)
        episodes = await self._episodes.since(now - DAY, MAX_EPISODES)
        return "\n".join(
            [
                "Fatos guardados:",
                *(f"#{f.id} ({KIND_LABELS[f.kind]}) {f.content}" for f in facts),
                *([] if facts else ["(nenhum)"]),
                "",
                "Conversas das últimas 24 h:",
                *(
                    f"- até {e.ended_at.astimezone(self._zone):%d/%m %H:%M}: "
                    + e.summary
                    for e in episodes
                ),
                *([] if episodes else ["(nenhuma)"]),
            ]
        )

    async def tasks(self, now: datetime) -> str:
        board = await asyncio.to_thread(task_board, self._db)
        lines = []
        for view in board:
            task = view.task
            if task.status not in ("active", "paused") or task.rule == UNDATED:
                continue
            notes = []
            if task.status == "paused":
                notes.append("pausada")
            if view.last_error:
                notes.append(f"último erro: {view.last_error}")
            when = task.next_run_at
            if when is not None and when < now:
                notes.append("atrasada")
            if notes or (when is not None and when - now < DAY):
                at = (
                    ""
                    if when is None
                    else f" ({when.astimezone(self._zone):%d/%m %H:%M})"
                )
                extra = f" — {', '.join(notes)}" if notes else ""
                lines.append(f"#{task.id} {task.title}{at}{extra}")
        return "\n".join(lines) if lines else "nada"

    async def inbox(self) -> str | None:
        if self._email is None:
            return None
        page = await self._email.list_mail(MAX_MAIL)
        return (
            "\n".join(
                f"- {m.received_at.astimezone(self._zone):%d/%m %H:%M} — {m.sender}: "
                f"{m.subject}"
                for m in page.items
            )
            or "(caixa vazia)"
        )

    async def today(self, now: datetime) -> str:
        parts = [f"Hoje: {WEEKDAYS[now.weekday()]}, {now:%d/%m}."]
        if self._calendar is not None:
            try:
                page = await self._calendar.list_events(now.date(), MAX_EVENTS)
                events = [
                    f"- dia inteiro: {e.title}"
                    if e.all_day
                    else f"- {e.start.astimezone(self._zone):%H:%M}–"
                    f"{e.end.astimezone(self._zone):%H:%M} {e.title}"
                    for e in page.items
                ]
                parts.append("Agenda de hoje:\n" + ("\n".join(events) or "(vazia)"))
            except Exception:
                logger.warning("agenda indisponível para o briefing")
                parts.append("Agenda de hoje: indisponível.")
        if self._weather is not None:
            try:
                context = ToolContext(run_id=uuid4(), session_id=uuid4())
                output = await self._weather.run(WeatherArguments(days=1), context)
                parts.append(f"Tempo: {output.summary}")
            except Exception:
                logger.warning("previsão do tempo indisponível para o briefing")
        if now.weekday() == 0:  # segunda: revisão da semana
            goals = await self._goals.goals()
            if goals:
                parts.append(
                    "Objetivos (revisão da semana):\n"
                    + "\n".join(f"- {goal_line(g)}" for g in goals)
                )
        failures = await asyncio.to_thread(self._failures, now)
        if failures:
            parts.append(f"Falhas do NeoSon nas últimas 24 h: {failures}.")
        return "\n\n".join(parts)

    def _failures(self, now: datetime) -> str:
        with closing(connect(self._db)) as c:
            rows = c.execute(
                "SELECT COALESCE(error_code, 'sem código'), COUNT(*) FROM runs"
                " WHERE status = 'failed' AND started_at >= ?"
                " GROUP BY 1 ORDER BY 2 DESC LIMIT 5",
                (iso(now - DAY),),
            ).fetchall()
        return ", ".join(f"{code} ×{n}" for code, n in rows)
