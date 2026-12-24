"""Sandbox local persistente, com chave de efeito única por ação aprovada."""

from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import UUID

from neoson_core.engine.actions import canonical, checksum
from neoson_core.engine.integrations import (
    EventChange,
    IntegrationError,
    MailRef,
    PersonalEffect,
    Recurrence,
)
from neoson_core.infrastructure.db import connect, transaction


class DisabledPersonalWriter:
    async def create_event(
        self,
        title: str,
        start: datetime,
        end: datetime,
        action_id: UUID,
        recurrence: Recurrence | None = None,
    ) -> PersonalEffect:
        raise IntegrationError("disabled")

    async def delete_event(
        self,
        event_id: str,
        title: str,
        start: datetime,
        end: datetime,
        action_id: UUID,
        series: bool = False,
    ) -> PersonalEffect:
        raise IntegrationError("disabled")

    async def update_event(
        self,
        event_id: str,
        title: str,
        start: datetime,
        end: datetime,
        change: EventChange,
        action_id: UUID,
        series: bool = False,
    ) -> PersonalEffect:
        raise IntegrationError("disabled")

    async def create_draft(
        self,
        recipient: str,
        subject: str,
        body: str,
        action_id: UUID,
    ) -> PersonalEffect:
        raise IntegrationError("disabled")

    async def reply_draft(
        self, mail: MailRef, body: str, reply_all: bool, action_id: UUID
    ) -> PersonalEffect:
        raise IntegrationError("disabled")

    async def flag(
        self, mail: MailRef, flagged: bool, action_id: UUID
    ) -> PersonalEffect:
        raise IntegrationError("disabled")

    async def move(self, mail: MailRef, folder: str, action_id: UUID) -> PersonalEffect:
        raise IntegrationError("disabled")


class SqlitePersonalSandbox:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _create(
        self, action_id: UUID, kind: str, payload: dict[str, str]
    ) -> PersonalEffect:
        value = canonical({"kind": kind, "payload": payload})
        seal = checksum(value)
        with closing(connect(self.path)) as connection, transaction(connection):
            connection.execute(
                "CREATE TABLE IF NOT EXISTS sandbox_effects ("
                "action_id TEXT PRIMARY KEY,kind TEXT NOT NULL,"
                "fingerprint TEXT NOT NULL,payload TEXT NOT NULL)"
            )
            row = connection.execute(
                "SELECT fingerprint FROM sandbox_effects WHERE action_id=?",
                (str(action_id),),
            ).fetchone()
            if row is not None:
                if row[0] != seal:
                    raise IntegrationError("idempotency")
            else:
                connection.execute(
                    "INSERT INTO sandbox_effects VALUES(?,?,?,?)",
                    (str(action_id), kind, seal, value),
                )
        return PersonalEffect("sandbox-" + str(action_id), simulated=True)

    async def create_event(
        self,
        title: str,
        start: datetime,
        end: datetime,
        action_id: UUID,
        recurrence: Recurrence | None = None,
    ) -> PersonalEffect:
        payload = {"title": title, "start": start.isoformat(), "end": end.isoformat()}
        if recurrence is not None:
            payload["recurrence"] = repr(recurrence)
        return self._create(action_id, "calendar", payload)

    async def delete_event(
        self,
        event_id: str,
        title: str,
        start: datetime,
        end: datetime,
        action_id: UUID,
        series: bool = False,
    ) -> PersonalEffect:
        payload = {
            "event_id": event_id,
            "title": title,
            "start": start.isoformat(),
            "end": end.isoformat(),
        }
        if series:
            payload["series"] = "true"
        return self._create(action_id, "calendar_delete", payload)

    async def update_event(
        self,
        event_id: str,
        title: str,
        start: datetime,
        end: datetime,
        change: EventChange,
        action_id: UUID,
        series: bool = False,
    ) -> PersonalEffect:
        return self._create(
            action_id,
            "calendar_update",
            {
                "event_id": event_id,
                "title": title,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "change": repr(change),
                "series": str(series).lower(),
            },
        )

    async def reply_draft(
        self, mail: MailRef, body: str, reply_all: bool, action_id: UUID
    ) -> PersonalEffect:
        payload = {"message_id": mail.id, "subject": mail.subject, "body": body}
        payload["reply_all"] = str(reply_all).lower()
        return self._create(action_id, "mail_reply_draft", payload)

    async def flag(
        self, mail: MailRef, flagged: bool, action_id: UUID
    ) -> PersonalEffect:
        payload = {"message_id": mail.id, "flagged": str(flagged).lower()}
        return self._create(action_id, "mail_flag", payload)

    async def move(self, mail: MailRef, folder: str, action_id: UUID) -> PersonalEffect:
        payload = {"message_id": mail.id, "folder": folder}
        return self._create(action_id, "mail_move", payload)

    async def create_draft(
        self,
        recipient: str,
        subject: str,
        body: str,
        action_id: UUID,
    ) -> PersonalEffect:
        return self._create(
            action_id,
            "draft",
            {
                "recipient": recipient,
                "subject": subject,
                "body": body,
            },
        )
