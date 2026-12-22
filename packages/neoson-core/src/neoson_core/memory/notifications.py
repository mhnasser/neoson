"""Notificações em SQLite; horários em UTC por `outbox.iso()`."""

import asyncio
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime, time, timedelta, tzinfo
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

from neoson_core.engine.notifications import (
    VOICE_HOLD,
    VOICE_LIVE,
    VOICE_WINDOW,
    Channel,
    Notification,
    Quiet,
    Urgency,
    Via,
    after_quiet,
)
from neoson_core.infrastructure.db import connect, migrate, transaction
from neoson_core.infrastructure.outbox import iso

MAX_TEXT = 4000
# Dias procurados à frente quando o limite diário está cheio.
MAX_DAYS_AHEAD = 31


class SqliteNotificationStore:
    def __init__(
        self, path: Path, zone: tzinfo, quiet: Quiet, daily_limit: int
    ) -> None:
        if daily_limit < 1:
            raise ValueError("O limite diário de notificações precisa ser positivo.")
        self._path, self._zone = path, zone
        self._quiet, self._limit = quiet, daily_limit
        # Última busca da voz; só neste processo: reiniciar o gateway solta a espera.
        self._voice_seen: datetime | None = None
        with closing(connect(path)) as connection:
            migrate(connection)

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
        return await asyncio.to_thread(
            self._create,
            channel,
            text,
            urgency,
            requested,
            dedup_key,
            task_id,
            same_day,
        )

    async def claim(
        self, channel: Channel, now: datetime, limit: int = 10
    ) -> Sequence[Notification]:
        return await asyncio.to_thread(self._claim, channel, now, limit)

    async def claim_voice(
        self, now: datetime, limit: int = 3
    ) -> Sequence[Notification]:
        self._voice_seen = now
        return await asyncio.to_thread(self._claim_voice, now, limit)

    async def release_voice(self, notification_id: UUID) -> None:
        await asyncio.to_thread(self._release_voice, notification_id)

    async def ack(
        self, notification_id: UUID, session_id: UUID | None, via: Via = "whatsapp"
    ) -> UUID | None:
        return await asyncio.to_thread(self._ack, notification_id, session_id, via)

    def _create(
        self,
        channel: Channel,
        text: str,
        urgency: Urgency,
        requested: datetime,
        dedup_key: str | None,
        task_id: int | None,
        same_day: bool,
    ) -> Notification | None:
        text = text.strip()
        if not text or len(text) > MAX_TEXT:
            raise ValueError(f"Notificação precisa de 1 a {MAX_TEXT} caracteres.")
        created = datetime.now(UTC)
        notification_id = uuid4()
        with closing(connect(self._path)) as connection, transaction(connection):
            if (
                dedup_key is not None
                and connection.execute(
                    "SELECT 1 FROM notifications WHERE dedup_key = ?", (dedup_key,)
                ).fetchone()
            ):
                return None
            deliver = (
                requested
                if urgency == "high"
                else self._schedule(connection, channel, requested)
            )
            if (
                same_day
                and deliver.astimezone(self._zone).date()
                != requested.astimezone(self._zone).date()
            ):
                return None
            connection.execute(
                "INSERT INTO notifications (id, channel, text, urgency, dedup_key,"
                " deliver_after, task_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(notification_id),
                    channel,
                    text,
                    urgency,
                    dedup_key,
                    iso(deliver),
                    task_id,
                    iso(created),
                ),
            )
        return Notification(notification_id, channel, text, urgency, deliver, created)

    def _schedule(
        self, connection: sqlite3.Connection, channel: Channel, requested: datetime
    ) -> datetime:
        """Fora do silêncio e num dia que ainda não atingiu o limite do canal."""
        moment = requested
        for _ in range(MAX_DAYS_AHEAD):
            moment = after_quiet(moment, self._quiet, self._zone)
            day = moment.astimezone(self._zone).date()
            start = datetime.combine(day, time(), self._zone)
            end = datetime.combine(day + timedelta(days=1), time(), self._zone)
            used = connection.execute(
                "SELECT COUNT(*) FROM notifications WHERE channel = ?"
                " AND urgency != 'high' AND deliver_after >= ? AND deliver_after < ?",
                (channel, iso(start), iso(end)),
            ).fetchone()[0]
            if used < self._limit:
                return moment
            next_day = day + timedelta(days=1)
            moment = datetime.combine(next_day, self._quiet.end, self._zone)
        return moment

    def _claim(self, channel: Channel, now: datetime, limit: int) -> list[Notification]:
        live = self._voice_seen is not None and now - self._voice_seen < VOICE_LIVE
        # Com a voz buscando, lembretes ainda não oferecidos a ela esperam a janela.
        waiting = iso(now - VOICE_WINDOW) if live else None
        with closing(connect(self._path)) as connection, transaction(connection):
            rows = connection.execute(
                "SELECT * FROM notifications WHERE channel = ? AND acked_at IS NULL"
                " AND deliver_after <= ? AND (voice_until IS NULL OR voice_until <= ?)"
                " AND NOT (? IS NOT NULL AND urgency = 'high' AND claimed_at IS NULL"
                " AND deliver_after > ?)"
                " ORDER BY deliver_after, created_at LIMIT ?",
                (channel, iso(now), iso(now), waiting, waiting, limit),
            ).fetchall()
            connection.executemany(
                "UPDATE notifications SET claimed_at = ?, attempts = attempts + 1"
                " WHERE id = ?",
                [(iso(now), row["id"]) for row in rows],
            )
        return [_notification(row) for row in rows]

    def _claim_voice(self, now: datetime, limit: int) -> list[Notification]:
        with closing(connect(self._path)) as connection, transaction(connection):
            rows = connection.execute(
                "SELECT * FROM notifications WHERE acked_at IS NULL"
                " AND claimed_at IS NULL AND urgency = 'high'"
                " AND deliver_after <= ? AND deliver_after > ?"
                " ORDER BY deliver_after, created_at LIMIT ?",
                (iso(now), iso(now - VOICE_WINDOW), limit),
            ).fetchall()
            connection.executemany(
                "UPDATE notifications SET claimed_at = ?, voice_until = ?,"
                " attempts = attempts + 1 WHERE id = ?",
                [(iso(now), iso(now + VOICE_HOLD), row["id"]) for row in rows],
            )
        return [_notification(row) for row in rows]

    def _release_voice(self, notification_id: UUID) -> None:
        with closing(connect(self._path)) as connection, transaction(connection):
            connection.execute(
                "UPDATE notifications SET voice_until = NULL"
                " WHERE id = ? AND acked_at IS NULL",
                (str(notification_id),),
            )

    def _ack(
        self, notification_id: UUID, session_id: UUID | None, via: Via
    ) -> UUID | None:
        now = iso(datetime.now(UTC))
        with closing(connect(self._path)) as connection, transaction(connection):
            row = connection.execute(
                "SELECT channel, text, acked_at, session_id FROM notifications"
                " WHERE id = ?",
                (str(notification_id),),
            ).fetchone()
            if row is None:
                return None
            if row["acked_at"] is not None:
                return UUID(row["session_id"])
            session = None
            if session_id is not None:
                found = connection.execute(
                    "SELECT channel FROM sessions WHERE id = ?", (str(session_id),)
                ).fetchone()
                # Só a sessão do canal que entregou: nunca cai em outra conversa.
                if found is not None and found["channel"] == via:
                    session = str(session_id)
            if session is None:
                session = str(uuid4())
                connection.execute(
                    "INSERT INTO sessions (id, channel, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?)",
                    (session, via, now, now),
                )
            # Como o desfecho das ações: sem a mensagem no histórico, a resposta do dono
            # ("feito!") chegaria ao modelo sem contexto.
            # Pode trazer saída de tarefa de fundo ou título da agenda: texto de fora.
            connection.execute(
                "INSERT INTO messages (session_id, role, content, created_at, external)"
                " VALUES (?, 'assistant', ?, ?, 1)",
                (session, row["text"], now),
            )
            connection.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session)
            )
            connection.execute(
                "UPDATE notifications SET acked_at = ?, session_id = ? WHERE id = ?",
                (now, session, str(notification_id)),
            )
        return UUID(session)


def _notification(row: sqlite3.Row) -> Notification:
    return Notification(
        id=UUID(row["id"]),
        channel=cast(Channel, row["channel"]),
        text=row["text"],
        urgency=cast(Urgency, row["urgency"]),
        deliver_after=datetime.fromisoformat(row["deliver_after"]),
        created_at=datetime.fromisoformat(row["created_at"]),
    )
