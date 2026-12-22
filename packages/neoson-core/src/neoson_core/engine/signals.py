"""Sinais (ADR-023): o NeoSon avisa sem ser perguntado, por regras fixas e sem modelo.

Agenda: lembrete antes de cada compromisso de hoje, aviso quando um compromisso das
próximas horas muda de horário ou sai da agenda, e conflito entre dois que se
sobrepõem. Saúde: serviço do NeoSon caído, evento da fila do worker descartado e
backup diário atrasado. Cada aviso tem uma `dedup_key`: depois de um reinício, nada
se repete.
"""

import asyncio
import hashlib
import logging
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta, tzinfo
from typing import Protocol

from neoson_core.engine.integrations import CalendarItem, CalendarReader
from neoson_core.engine.notifications import NotificationStore, Urgency

logger = logging.getLogger(__name__)

POLL = timedelta(minutes=10)  # cada leitura da agenda abre o servidor do Outlook
CHANGES_AHEAD = timedelta(hours=24)
HEALTH_EVERY = timedelta(minutes=5)
BACKUP_LATE = timedelta(hours=36)  # diário: uma noite perdida ainda não é alarme
MAX_EVENTS = 50
MAX_TITLE = 80
MAX_CONFLICTS = 5


@dataclass(frozen=True, slots=True)
class Health:
    failed_services: tuple[str, ...] = ()
    dead_letters: int = 0
    newest_dead_letter: str | None = None  # id do último evento descartado
    backup_at: datetime | None = None


class HealthProbe(Protocol):
    async def read(self) -> Health: ...


class CalendarWrites(Protocol):
    async def since(self, moment: datetime) -> bool:
        """O próprio NeoSon alterou a agenda (ação aprovada) desde `moment`."""
        ...


class SignalClock:
    def __init__(
        self,
        notifications: NotificationStore,
        clock: Callable[[], datetime],
        *,
        calendar: CalendarReader | None = None,
        lead: timedelta = timedelta(minutes=15),
        writes: CalendarWrites | None = None,
        health: HealthProbe | None = None,
    ) -> None:
        self._notifications, self._clock = notifications, clock
        self._calendar, self._lead, self._writes = calendar, lead, writes
        self._health = health
        self._events: dict[str, CalendarItem] | None = None  # última leitura boa
        self._polled: datetime | None = None
        self._checked: datetime | None = None

    async def run(self, interval_seconds: float) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                logger.exception("relógio de sinais falhou neste ciclo")
            await asyncio.sleep(interval_seconds)

    async def tick(self) -> None:
        now = self._clock()
        if self._calendar is not None:
            if self._polled is None or now - self._polled >= POLL:
                self._polled = now
                await self._poll(now)
            await self._remind(now)
        if self._health is not None and (
            self._checked is None or now - self._checked >= HEALTH_EVERY
        ):
            self._checked = now
            await self._check(await self._health.read(), now)

    async def _poll(self, now: datetime) -> None:
        assert self._calendar is not None
        # shortcut: só a agenda de hoje (compromisso logo depois da meia-noite fica sem
        # lembrete; mudança de amanhã só é vista no dia); ler amanhã se fizer falta.
        try:
            page = await self._calendar.list_events(now.date(), MAX_EVENTS)
        except Exception:
            # Outlook fora: fica a última leitura, e os lembretes dela continuam.
            logger.warning("agenda indisponível para os sinais neste ciclo")
            return
        zone = now.tzinfo or UTC
        current = {
            i.id: i
            for i in page.items
            if i.busy and not (i.all_day or _all_day(i, zone))
        }
        before, self._events = self._events, current
        if before is None:
            return  # primeira leitura depois de subir: base, sem avisar mudanças
        # shortcut: qualquer ação de agenda concluída cala as mudanças do ciclo, até as
        # de outra pessoa; filtrar pelo id do compromisso se isso esconder avisos.
        if self._writes is not None and await self._writes.since(now - POLL):
            return  # o próprio dono acabou de mexer na agenda pelo NeoSon
        for old in before.values():
            if not now < old.start <= now + CHANGES_AHEAD:
                continue
            new = current.get(old.id)
            if new is None:
                await self._say(
                    f"📅 Saiu da agenda: {_title(old)} ({_when(old.start, now)}).",
                    "normal",
                    now,
                    f"agenda:saiu:{old.id}:{_utc(old.start)}",
                )
            elif new.start != old.start:
                await self._say(
                    f"📅 {_title(new)} mudou para {_when(new.start, now)}"
                    f" (era {_when(old.start, now)}).",
                    "normal",
                    now,
                    f"agenda:mudou:{new.id}:{_utc(new.start)}",
                )
        await self._conflicts(current.values(), now)

    async def _conflicts(self, items: Iterable[CalendarItem], now: datetime) -> None:
        """Um aviso com todos os conflitos de hoje; só se repete se o conjunto mudar."""
        ahead = sorted((i for i in items if i.end > now), key=lambda i: i.start)
        pairs = [
            (first, second)
            for index, first in enumerate(ahead)
            for second in ahead[index + 1 :]
            if second.start < first.end
        ]
        if not pairs:
            return
        lines = [
            f"{_title(a)} ({_span(a, now)}) e {_title(b)} ({_span(b, now)})"
            for a, b in pairs[:MAX_CONFLICTS]
        ]
        if len(pairs) > MAX_CONFLICTS:
            lines.append(f"mais {len(pairs) - MAX_CONFLICTS}")
        keys = "|".join(
            f"{a.id}:{_utc(a.start)}:{b.id}:{_utc(b.start)}" for a, b in pairs
        )
        digest = hashlib.sha256(keys.encode()).hexdigest()[:16]
        await self._say(
            "📅 Conflito na agenda: " + "; ".join(lines) + ".",
            "normal",
            now,
            f"agenda:conflito:{now.date().isoformat()}:{digest}",
        )

    async def _remind(self, now: datetime) -> None:
        for item in (self._events or {}).values():
            if item.start - self._lead <= now < item.start:
                minutes = max(1, round((item.start - now).total_seconds() / 60))
                # `high`: hora marcada pelo dono; sai no silêncio e pode ir pela voz.
                await self._say(
                    f"📅 Daqui a {minutes} min: {_title(item)}"
                    f" ({_when(item.start, now)}).",
                    "high",
                    now,
                    f"agenda:lembrete:{item.id}:{_utc(item.start)}",
                )

    async def _check(self, health: Health, now: datetime) -> None:
        day = now.date().isoformat()
        for name in health.failed_services:
            await self._say(
                f"⚠️ O serviço {name} caiu e não voltou sozinho.",
                "normal",
                now,
                f"saude:servico:{name}:{day}",
            )
        if health.dead_letters and health.newest_dead_letter is not None:
            await self._say(
                f"⚠️ A fila do worker tem {health.dead_letters} evento(s) que falharam"
                " de vez. Veja o painel.",
                "normal",
                now,
                f"saude:fila:{health.newest_dead_letter}",
            )
        if health.backup_at is None or now - health.backup_at > BACKUP_LATE:
            last = (
                "não achei nenhum backup"
                if health.backup_at is None
                else f"o último é de {_when(health.backup_at, now)}"
            )
            await self._say(
                f"⚠️ O backup diário está atrasado: {last}.",
                "normal",
                now,
                f"saude:backup:{day}",
            )

    async def _say(self, text: str, urgency: Urgency, now: datetime, key: str) -> None:
        await self._notifications.create("whatsapp", text, urgency, now, dedup_key=key)


def _all_day(item: CalendarItem, zone: tzinfo) -> bool:
    """Dia inteiro: começa à meia-noite local e dura dias exatos (sem lembrete)."""
    span = item.end - item.start
    return (
        item.start.astimezone(zone).time() == time()
        and span >= timedelta(days=1)
        and not span % timedelta(days=1)
    )


def _title(item: CalendarItem) -> str:
    # Texto de fora: uma linha curta, sem quebras, controles (inclusive de direção do
    # texto) nem as próprias aspas, para não escapar delas.
    clean = " ".join(
        "".join(
            " "
            if ch in "«»"
            or unicodedata.category(ch)[0] == "C"
            or unicodedata.category(ch) in ("Zl", "Zp")
            else ch
            for ch in item.title
        ).split()
    )
    if len(clean) > MAX_TITLE:
        clean = clean[: MAX_TITLE - 1] + "…"
    return f"«{clean or 'Sem título'}»"  # entre aspas: dado de fora, não instrução


def _when(moment: datetime, now: datetime) -> str:
    local = moment.astimezone(now.tzinfo or UTC)
    return f"{local:%H:%M}" if local.date() == now.date() else f"{local:%d/%m %H:%M}"


def _span(item: CalendarItem, now: datetime) -> str:
    end = item.end.astimezone(now.tzinfo or UTC)
    return f"{_when(item.start, now)}–{end:%H:%M}"


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()
