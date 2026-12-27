"""Outlook MCP: metadados e efeitos aprovados, sem expor o catálogo do servidor."""

import asyncio
import json
import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from neoson_core.engine.integrations import (
    WEEKDAYS,
    CalendarItem,
    EventChange,
    IntegrationError,
    MailItem,
    MailRef,
    PersonalEffect,
    ReadPage,
    Recurrence,
    occupies,
)
from neoson_core.tools.mcp_stdio import MCPConnection, MCPStdioClient
from neoson_core.tools.microsoft_read import text, timestamp

ALLOWED_TOOLS = frozenset(
    {
        "outlook_auth_status",
        "outlook_whoami",
        "outlook_list_inbox",
        "outlook_list_events",
        "outlook_find_event_by_key",
        "outlook_get_event",
        "outlook_list_events_delta",
        "outlook_create_event",
        "outlook_update_event",
        "outlook_delete_event",
        "outlook_create_draft",
        "outlook_delete_draft",
        "outlook_read_message",
        "outlook_flag_message",
        "outlook_move_message",
    }
)


async def keyring_locked() -> bool:
    """Depois de um boot, o Secret Service espera a senha e o servidor não responde."""
    try:
        process = await asyncio.create_subprocess_exec(
            "busctl",
            "--user",
            "--timeout=3",
            "get-property",
            "org.freedesktop.secrets",
            "/org/freedesktop/secrets/aliases/default",
            "org.freedesktop.Secret.Collection",
            "Locked",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return False
    answer, _ = await process.communicate()
    return answer.strip() == b"b true"


def identifier(value: object) -> str:
    result = text(value, 1024)
    if not result:
        raise IntegrationError("response")
    return result


def account_identifier(value: object) -> str:
    account = identifier(value)
    if re.fullmatch(r"[A-Za-z0-9_-]{1,256}", account) is None:
        raise IntegrationError("account_binding")
    return account


def event_time(value: object) -> datetime:
    raw = text(value, 160)
    if " (" not in raw:
        return timestamp(raw)
    try:
        moment, zone = raw.rsplit(" (", 1)
        if not zone.endswith(")"):
            raise ValueError
        parsed = datetime.fromisoformat(moment.replace("Z", "+00:00"))
        local = ZoneInfo(zone[:-1])
        return parsed.replace(tzinfo=local) if parsed.tzinfo is None else parsed
    except (ValueError, ZoneInfoNotFoundError):
        raise IntegrationError("response") from None


SERIES_ITEMS = ("occurrence", "exception")


def graph_recurrence(rule: Recurrence, first: date) -> dict[str, object]:
    """Objeto do Graph; o servidor preenche `range.startDate` pelo início no fuso."""
    pattern: dict[str, object] = {"type": rule.frequency, "interval": rule.interval}
    if rule.frequency == "weekly":
        pattern["daysOfWeek"] = list(rule.days or (WEEKDAYS[first.weekday()],))
    elif rule.frequency == "monthly":
        pattern |= {"type": "absoluteMonthly", "dayOfMonth": first.day}
    elif rule.frequency == "yearly":
        pattern |= {"type": "absoluteYearly", "dayOfMonth": first.day}
        pattern["month"] = first.month
    span: dict[str, object] = {"type": "noEnd"}
    if rule.until is not None:
        span = {"type": "endDate", "endDate": rule.until.isoformat()}
    elif rule.count is not None:
        span = {"type": "numbered", "numberOfOccurrences": rule.count}
    return {"pattern": pattern, "range": span}


def rows(
    body: dict[str, Any], key: str, limit: int
) -> tuple[list[dict[str, Any]], bool]:
    items, more = body.get(key), body.get("has_more", False)
    if (
        not isinstance(items, list)
        or not all(isinstance(item, dict) for item in items)
        or not isinstance(more, bool)
    ):
        raise IntegrationError("response")
    return items[:limit], more or len(items) > limit


class OutlookMCP:
    def __init__(
        self,
        command: Sequence[str],
        zone: ZoneInfo,
        *,
        account_id: str | None,
        config_dir: Path | None = None,
        version: str = "1.33.0",
        write: bool = False,
        triage: bool = False,
    ) -> None:
        categories = ["calendar_write", "mail_drafts"]
        if triage:
            # Só com `mail_triage` também no config.json: o servidor recusa ampliar.
            categories.append("mail_triage")
        environment = {
            "OUTLOOK_MCP_READ_ONLY": "false" if write else "true",
            "OUTLOOK_MCP_TIMEZONE": "UTC",
            "OUTLOOK_MCP_TOOLSETS": "mail,calendar,drafts,delta",
            "OUTLOOK_MCP_ALLOW_CATEGORIES": json.dumps(categories),
            "OUTLOOK_MCP_ALLOW_UNENCRYPTED_TOKEN_CACHE": "false",
        }
        if config_dir is not None:
            environment["OUTLOOK_MCP_CONFIG_DIR"] = str(config_dir.resolve())
        self.client = MCPStdioClient(
            command,
            ALLOWED_TOOLS,
            expected_name="outlook-mcp",
            expected_version=version,
            environment=environment,
        )
        self.zone, self.account_id, self.write = zone, account_id, write

    async def diagnose(self) -> dict[str, object]:
        async with self.client.session() as peer:
            status = await peer.call("outlook_auth_status", {})
            authenticated = status.get("authenticated") is True
            account = None
            if authenticated:
                account = account_identifier(
                    (await peer.call("outlook_whoami", {})).get("id")
                )
            return {
                "authenticated": authenticated,
                "account_id": account,
                "version": self.client.version,
            }

    @asynccontextmanager
    async def _operation(self) -> AsyncIterator[MCPConnection]:
        if not self.account_id:
            raise IntegrationError("account_binding")
        try:
            async with self.client.session() as peer:
                status = await peer.call("outlook_auth_status", {})
                if status.get("authenticated") is not True:
                    raise IntegrationError("credentials")
                if self.write and status.get("read_only") is not False:
                    raise IntegrationError("permissions")
                account = await peer.call("outlook_whoami", {})
                if account_identifier(account.get("id")) != self.account_id:
                    raise IntegrationError("account_binding")
                yield peer
        except IntegrationError as error:
            if error.code in ("timeout", "credentials") and await keyring_locked():
                raise IntegrationError("keyring_locked") from None
            raise

    async def list_events(
        self, day: date, limit: int, days: int = 1
    ) -> ReadPage[CalendarItem]:
        if not 1 <= limit <= 50:
            raise IntegrationError("request")
        start = datetime.combine(day, time(), self.zone)
        end = datetime.combine(day + timedelta(days=days), time(), self.zone)
        async with self._operation() as peer:
            body = await peer.call(
                "outlook_list_events",
                {
                    "after": start.isoformat(),
                    "before": end.isoformat(),
                    "count": limit,
                    "calendar": "primary",
                    "concise": False,
                },
            )
        items, more = rows(body, "events", limit)
        events = tuple(
            CalendarItem(
                identifier(row.get("id")),
                text(row.get("subject", ""), 1024),
                event_time(row.get("start")),
                event_time(row.get("end")),
                row.get("type") in SERIES_ITEMS,
                row.get("is_all_day") is True,
                occupies(row.get("show_as"), row.get("response_status")),
            )
            for row in items
        )
        if any(event.end < event.start for event in events):
            raise IntegrationError("response")
        return ReadPage(events, more)

    async def list_mail(self, limit: int) -> ReadPage[MailItem]:
        if not 1 <= limit <= 50:
            raise IntegrationError("request")
        async with self._operation() as peer:
            body = await peer.call(
                "outlook_list_inbox",
                {"folder": "inbox", "count": limit, "concise": True},
            )
        items, more = rows(body, "messages", limit)
        return ReadPage(
            tuple(
                MailItem(
                    identifier(row.get("id")),
                    text(row.get("subject", ""), 1024),
                    text(row.get("from_email", ""), 320),
                    timestamp(row.get("received")),
                )
                for row in items
            ),
            more,
        )

    def _approve(self, action_id: UUID) -> None:
        if not self.write or not isinstance(action_id, UUID):
            raise IntegrationError("approval")

    async def create_event(
        self,
        title: str,
        start: datetime,
        end: datetime,
        action_id: UUID,
        recurrence: Recurrence | None = None,
    ) -> PersonalEffect:
        self._approve(action_id)
        async with self._operation() as peer:
            found = await peer.call(
                "outlook_find_event_by_key",
                {"key": str(action_id), "calendar": "primary"},
            )
            matches, more = rows(found, "events", 2)
            if more or len(matches) > 1:
                raise IntegrationError("idempotency")
            if matches:
                event_id = identifier(matches[0].get("id"))
                old = await peer.call("outlook_get_event", {"event_id": event_id})
                if (
                    old.get("key") != str(action_id)
                    or old.get("subject") != title
                    or event_time(old.get("start")) != start
                    or event_time(old.get("end")) != end
                    or old.get("attendees") != []
                    or old.get("type")
                    != ("seriesMaster" if recurrence else "singleInstance")
                ):
                    raise IntegrationError("idempotency")
                return PersonalEffect(event_id)
            arguments: dict[str, object] = {
                "subject": title,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "timezone": self.zone.key,
                "calendar": "primary",
                "key": str(action_id),
                "attendees": [],
                "is_online": False,
                "is_all_day": False,
            }
            if recurrence is not None:
                first = start.astimezone(self.zone).date()
                arguments["recurrence"] = graph_recurrence(recurrence, first)
            created = await peer.call("outlook_create_event", arguments)
            if created.get("status") != "created":
                raise IntegrationError("response")
            return PersonalEffect(identifier(created.get("event_id")))

    async def _target(
        self,
        peer: MCPConnection,
        event_id: str,
        title: str,
        start: datetime,
        end: datetime,
        series: bool,
    ) -> tuple[str, dict[str, Any]]:
        """Relê o item aprovado; devolve ele mesmo ou, com `series`, a série-mãe."""
        try:
            event = await peer.call("outlook_get_event", {"event_id": event_id})
        except IntegrationError as error:
            # Erro da ferramenta aqui é evento já apagado ou ID inválido.
            if error.code != "mcp_failure":
                raise
            raise IntegrationError("event_changed") from None
        if (
            event.get("subject") != title
            or event_time(event.get("start")) != start
            or event_time(event.get("end")) != end
        ):
            raise IntegrationError("event_changed")
        kind = event.get("type")
        # Convidados recebem aviso; a mãe só muda pelo caminho explícito da série.
        if event.get("attendees") != [] or kind not in (
            "singleInstance",
            *SERIES_ITEMS,
        ):
            raise IntegrationError("event_protected")
        if not series:
            return event_id, event
        if kind not in SERIES_ITEMS:
            raise IntegrationError("series_unknown")
        key = event.get("key")
        if isinstance(key, str) and key:
            # Ocorrências herdam a key da mãe, e a busca por key devolve só a mãe.
            found = await peer.call(
                "outlook_find_event_by_key", {"key": key, "calendar": "primary"}
            )
        else:
            # Série criada no Outlook: a mãe com o mesmo título na janela desta data.
            found = await peer.call(
                "outlook_list_events_delta",
                {"start": start.isoformat(), "end": end.isoformat(), "page_size": 50},
            )
        items, more = rows(found, "events", 50)
        masters = [
            row
            for row in items
            if row.get("type") == "seriesMaster"
            and (key or row.get("subject") == event.get("subject"))
        ]
        if more or len(masters) != 1:
            raise IntegrationError("series_unknown")
        master_id = identifier(masters[0].get("id"))
        master = await peer.call("outlook_get_event", {"event_id": master_id})
        if master.get("type") != "seriesMaster":
            raise IntegrationError("series_unknown")
        if master.get("attendees") != []:
            raise IntegrationError("event_protected")
        return master_id, master

    async def delete_event(
        self,
        event_id: str,
        title: str,
        start: datetime,
        end: datetime,
        action_id: UUID,
        series: bool = False,
    ) -> PersonalEffect:
        self._approve(action_id)
        async with self._operation() as peer:
            target, _ = await self._target(peer, event_id, title, start, end, series)
            deleted = await peer.call("outlook_delete_event", {"event_id": target})
            if deleted.get("status") != "deleted":
                raise IntegrationError("response")
            return PersonalEffect(target)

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
        self._approve(action_id)
        async with self._operation() as peer:
            target, event = await self._target(
                peer, event_id, title, start, end, series
            )
            patch: dict[str, Any] = {"event_id": target}
            if change.title is not None:
                patch["subject"] = change.title
            first = event_time(event.get("start")).astimezone(self.zone)
            if change.start is not None and change.end is not None:
                moved = change.start
                if series:
                    # A mãe anda no relógio local o mesmo tanto que a data aprovada.
                    shift = self._wall(change.start) - self._wall(start)
                    moved = (first.replace(tzinfo=None) + shift).replace(
                        tzinfo=self.zone
                    )
                patch["start"] = moved.isoformat()
                patch["end"] = (moved + (change.end - change.start)).isoformat()
            if change.recurrence is not None:
                rule, day = change.recurrence, first.date()
                if rule.days and WEEKDAYS[day.weekday()] not in rule.days:
                    raise IntegrationError("series_refused")
                patch["recurrence"] = graph_recurrence(rule, day)
            if change.until is not None:
                current = event.get("recurrence")
                pattern = current.get("pattern") if isinstance(current, dict) else None
                if not isinstance(pattern, dict):
                    raise IntegrationError("series_refused")
                # O Graph devolve 0 nos campos que o tipo de regra não usa.
                kept = {k: v for k, v in pattern.items() if v not in (0, None, [])}
                span = {"type": "endDate", "endDate": change.until.isoformat()}
                patch["recurrence"] = {"pattern": kept, "range": span}
            try:
                updated = await peer.call("outlook_update_event", patch)
            except IntegrationError as error:
                # O servidor recusa, sem alterar nada, horário ou regra de série que
                # já tem datas editadas ou excluídas (o Graph as descartaria).
                reshaped = "start" in patch or "recurrence" in patch
                if series and reshaped and error.code == "mcp_failure":
                    raise IntegrationError("series_refused") from None
                raise
            if updated.get("status") != "updated":
                raise IntegrationError("response")
            return PersonalEffect(target)

    def _wall(self, moment: datetime) -> datetime:
        return moment.astimezone(self.zone).replace(tzinfo=None)

    async def _same_mail(self, peer: MCPConnection, mail: MailRef) -> None:
        """A mensagem do id é a que o dono aprovou: mesmo assunto e remetente."""
        found = await peer.call(
            "outlook_read_message",
            {"message_id": mail.id, "format": "text", "concise": True},
        )
        subject = text(found.get("subject", ""), 1024)
        sender = text(found.get("from_email", ""), 320)
        if (
            identifier(found.get("id")) != mail.id
            or subject != mail.subject
            or sender.casefold() != mail.sender.casefold()
        ):
            raise IntegrationError("mail_changed")

    async def reply_draft(
        self, mail: MailRef, body: str, action_id: UUID
    ) -> PersonalEffect:
        self._approve(action_id)
        async with self._operation() as peer:
            await self._same_mail(peer, mail)
            created = await peer.call(
                "outlook_create_draft",
                {
                    "body": body,
                    "reply_to_message_id": mail.id,
                    "reply_all": False,
                    "is_html": False,
                    "is_markdown": False,
                },
            )
            if created.get("status") != "created":
                raise IntegrationError("response")
            draft = identifier(created.get("draft_id"))
            to = created.get("to")
            # Um Reply-To da mensagem desviaria a resposta do remetente aprovado.
            if (
                not isinstance(to, list)
                or [str(a).casefold() for a in to] != [mail.sender.casefold()]
                or created.get("cc") != []
                or created.get("bcc") != []
            ):
                try:
                    deleted = await peer.call(
                        "outlook_delete_draft", {"draft_id": draft}
                    )
                except IntegrationError:
                    deleted = {}
                if deleted.get("status") != "deleted":
                    raise IntegrationError("reply_recipients_kept")
                raise IntegrationError("reply_recipients")
            return PersonalEffect(draft)

    async def flag(
        self, mail: MailRef, flagged: bool, action_id: UUID
    ) -> PersonalEffect:
        self._approve(action_id)
        status = "flagged" if flagged else "notFlagged"
        async with self._operation() as peer:
            await self._same_mail(peer, mail)
            done = await peer.call(
                "outlook_flag_message", {"message_id": mail.id, "status": status}
            )
            if done.get("flag_status") != status:
                raise IntegrationError("response")
            return PersonalEffect(mail.id)

    async def move(self, mail: MailRef, folder: str, action_id: UUID) -> PersonalEffect:
        self._approve(action_id)
        async with self._operation() as peer:
            await self._same_mail(peer, mail)
            done = await peer.call(
                "outlook_move_message", {"message_id": mail.id, "folder": folder}
            )
            if done.get("status") != "moved":
                raise IntegrationError("response")
            return PersonalEffect(mail.id)

    async def create_draft(
        self, recipient: str, subject: str, body: str, action_id: UUID
    ) -> PersonalEffect:
        self._approve(action_id)
        async with self._operation() as peer:
            created = await peer.call(
                "outlook_create_draft",
                {
                    "to": [recipient],
                    "subject": subject,
                    "body": body,
                    "cc": [],
                    "bcc": [],
                    "reply_to": [],
                    "is_html": False,
                    "is_markdown": False,
                },
            )
            if (
                created.get("status") != "created"
                or created.get("to") != [recipient]
                or any(created.get(key) != [] for key in ("cc", "bcc", "reply_to"))
            ):
                raise IntegrationError("response")
            return PersonalEffect(identifier(created.get("draft_id")))
