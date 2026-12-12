"""Notificações proativas (ADR-023): o NeoSon inicia a conversa num canal.

Urgência `high` (lembrete marcado pelo dono, aviso crítico) sai no horário pedido. As
demais respeitam o horário de silêncio e o limite diário do canal.

Voz: com o dono perto, o robô busca lembretes vencidos há até `VOICE_WINDOW`; enquanto
ele busca, a ponte espera esse tempo, e cada lembrete buscado pela voz fica com ela por
`VOICE_HOLD`. Sem ack nesse prazo, a ponte manda.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta, tzinfo
from typing import Literal, Protocol
from uuid import UUID

Channel = Literal["whatsapp"]
Via = Literal["whatsapp", "voice"]
Urgency = Literal["low", "normal", "high"]
VOICE_WINDOW = timedelta(minutes=3)
VOICE_HOLD = timedelta(minutes=2)
# A voz está buscando se buscou há menos que isto (o robô busca a cada ~10 s).
VOICE_LIVE = timedelta(seconds=30)


@dataclass(frozen=True, slots=True)
class Quiet:
    """Horário de silêncio local; `start == end` desliga. Pode cruzar a meia-noite."""

    start: time
    end: time

    def contains(self, moment: time) -> bool:
        if self.start == self.end:
            return False
        if self.start < self.end:
            return self.start <= moment < self.end
        return moment >= self.start or moment < self.end


def after_quiet(moment: datetime, quiet: Quiet, zone: tzinfo) -> datetime:
    """`moment`, ou o fim do silêncio seguinte se ele cair dentro do silêncio."""
    local = moment.astimezone(zone)
    if not quiet.contains(local.time()):
        return moment
    day = local.date() if local.time() < quiet.end else local.date() + timedelta(days=1)
    return datetime.combine(day, quiet.end, zone)


@dataclass(frozen=True, slots=True)
class Notification:
    id: UUID
    channel: Channel
    text: str
    urgency: Urgency
    deliver_after: datetime
    created_at: datetime


class NotificationStore(Protocol):
    async def create(
        self,
        channel: Channel,
        text: str,
        urgency: Urgency,
        requested: datetime,
        dedup_key: str | None = None,
        task_id: int | None = None,
        same_day: bool = False,
    ) -> Notification | None:
        """`None` se já existe notificação com a mesma `dedup_key`.

        Com `same_day`, também `None` (nada gravado) se a entrega cair noutro dia local.
        """
        ...

    async def claim(
        self, channel: Channel, now: datetime, limit: int = 10
    ) -> Sequence[Notification]:
        """Vencidas e sem ack; voltam até o ack, e a ponte deduplica pelo id."""
        ...

    async def claim_voice(
        self, now: datetime, limit: int = 3
    ) -> Sequence[Notification]:
        """Lembretes vencidos há até `VOICE_WINDOW`, nunca buscados pela ponte."""
        ...

    async def release_voice(self, notification_id: UUID) -> None:
        """A voz não vai falar: a ponte pode mandar já."""
        ...

    async def ack(
        self, notification_id: UUID, session_id: UUID | None, via: Via = "whatsapp"
    ) -> UUID | None:
        """Grava a mensagem na sessão de `via` e a devolve; `None` se não existe."""
        ...
