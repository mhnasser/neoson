"""Relógio do jogo pessoal: lembretes das missões e fechamento de domingo.

Sem modelo: o texto é montado aqui e sai pelo WhatsApp como notificação `normal`.
"""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta

from neoson_core.engine.game import (
    GROUP_WINDOW,
    Closing,
    GameStore,
    last_close,
    plan_reminder,
)
from neoson_core.engine.notifications import NotificationStore, Quiet

logger = logging.getLogger(__name__)

LATE = timedelta(hours=1)


class GameClock:
    def __init__(
        self,
        store: GameStore,
        notifications: NotificationStore,
        clock: Callable[[], datetime],
        quiet: Quiet,
        close_at: time,
        interest_pct: int,
    ) -> None:
        self._store, self._notifications, self._clock = store, notifications, clock
        self._quiet, self._close_at, self._interest = quiet, close_at, interest_pct

    async def run(self, interval_seconds: float) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                logger.exception("relógio do jogo falhou neste ciclo")
            await asyncio.sleep(interval_seconds)

    async def tick(self) -> None:
        now = self._clock()
        await self._remind(now)
        await self._close(now)

    async def _remind(self, now: datetime) -> None:
        today, zone = now.date(), now.tzinfo or UTC
        states = await self._store.day_states(today)
        plans = {
            s.mission.id: plan_reminder(s, today, self._quiet, zone) for s in states
        }
        if not any(at is not None and at <= now for at in plans.values()):
            return
        group = [
            s.mission
            for s in states
            if (at := plans[s.mission.id]) is not None and at <= now + GROUP_WINDOW
        ]
        # Marca antes de avisar: uma queda no meio perde um lembrete, nunca repete.
        new = await self._store.mark_reminded(today, [m.id for m in group], now)
        if not new:
            return
        names = ", ".join(m.name for m in group if m.id in new)
        await self._notifications.create(
            "whatsapp",
            f"🎮 Faltam hoje: {names}. Fez?",
            "normal",
            now,
            dedup_key=f"game:remind:{today}:{'-'.join(map(str, new))}",
            same_day=True,
        )

    async def _close(self, now: datetime) -> None:
        week, moment = last_close(now, self._close_at)
        if await self._store.closed(week):
            return
        closing = await self._store.close_week(week, self._interest, now)
        if closing is None or (closing.entries == 0 and closing.balance == 0):
            return
        text = _summary(closing)
        if now - moment > LATE:
            text = "(atrasado) " + text
        await self._notifications.create(
            "whatsapp", text, "normal", now, dedup_key=f"game:close:{week}"
        )


def _summary(closing: Closing) -> str:
    year, number = int(closing.week[:4]), int(closing.week[6:])
    monday = date.fromisocalendar(year, number, 1)
    sunday = date.fromisocalendar(year, number, 7)
    lines = [f"🎮 Fechamento da semana de {monday:%d/%m} a {sunday:%d/%m}"]
    lines += [
        f"{line.mission}: {line.done}/{line.target}, +{line.earned}"
        for line in closing.lines
    ]
    lines.append(
        f"Ganhos: {closing.earned} · Gastos: {closing.spent}"
        f" · Juros: {closing.interest}"
    )
    lines.append(f"Saldo: {closing.balance}")
    return "\n".join(lines)
