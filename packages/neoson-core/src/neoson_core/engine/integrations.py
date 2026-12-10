"""Portas de leitura pessoal; fornecedores e credenciais ficam nos adaptadores."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol
from uuid import UUID


class IntegrationError(Exception):
    """Código estável; não transportar corpo HTTP, conteúdo ou credenciais."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class CalendarItem:
    id: str
    title: str
    start: datetime
    end: datetime


@dataclass(frozen=True, slots=True)
class MailItem:
    id: str
    subject: str
    sender: str
    received_at: datetime


@dataclass(frozen=True, slots=True)
class ReadPage[T]:
    items: tuple[T, ...]
    truncated: bool = False
    simulated: bool = False


class CalendarReader(Protocol):
    async def list_events(self, day: date, limit: int) -> ReadPage[CalendarItem]: ...


class EmailReader(Protocol):
    async def list_mail(self, limit: int) -> ReadPage[MailItem]: ...


@dataclass(frozen=True, slots=True)
class PersonalEffect:
    id: str
    simulated: bool = False


WEEKDAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


@dataclass(frozen=True, slots=True)
class Recurrence:
    """Regra já validada pela ferramenta; sem `until` nem `count`, não tem fim."""

    frequency: str  # daily | weekly | monthly | yearly
    interval: int = 1
    days: tuple[str, ...] = ()  # monday..sunday, só em weekly
    until: date | None = None
    count: int | None = None


class CalendarWriter(Protocol):
    async def create_event(
        self,
        title: str,
        start: datetime,
        end: datetime,
        action_id: UUID,
        recurrence: Recurrence | None = None,
    ) -> PersonalEffect: ...

    async def delete_event(
        self,
        event_id: str,
        title: str,
        start: datetime,
        end: datetime,
        action_id: UUID,
    ) -> PersonalEffect: ...


class EmailDraftWriter(Protocol):
    async def create_draft(
        self,
        recipient: str,
        subject: str,
        body: str,
        action_id: UUID,
    ) -> PersonalEffect: ...
