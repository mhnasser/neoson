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
    series: bool = False  # ocorrência de compromisso que se repete
    all_day: bool = False
    # Ocupa o dono (ver `occupies`). Falso por padrão: leitor que não sabe não gera
    # lembrete nem conflito.
    busy: bool = False


ACCEPTED = ("organizer", "accepted", "tentativelyaccepted")


def occupies(show_as: object, response: object) -> bool:
    """O dono organizou ou aceitou, e não marcou como livre. Convite sem resposta (que
    qualquer pessoa manda) não conta."""
    return show_as != "free" and str(response).replace("_", "").lower() in ACCEPTED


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
    async def list_events(
        self, day: date, limit: int, days: int = 1
    ) -> ReadPage[CalendarItem]: ...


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


@dataclass(frozen=True, slots=True)
class EventChange:
    """Só os campos preenchidos mudam; `start` e `end` vêm juntos."""

    title: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    recurrence: Recurrence | None = None
    until: date | None = None  # encerra a série e mantém a regra atual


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
        series: bool = False,
    ) -> PersonalEffect: ...

    async def update_event(
        self,
        event_id: str,
        title: str,
        start: datetime,
        end: datetime,
        change: EventChange,
        action_id: UUID,
        series: bool = False,
    ) -> PersonalEffect: ...


@dataclass(frozen=True, slots=True)
class MailRef:
    """A mensagem como o dono a vê no cartão de aprovação (id, assunto e remetente da
    lista). A escrita confere os três no fornecedor antes de agir."""

    id: str
    subject: str
    sender: str


class MailTriageWriter(Protocol):
    """Triagem sem envio: rascunho de resposta, sinalizar e mover (ADR-012)."""

    async def reply_draft(
        self, mail: MailRef, body: str, action_id: UUID
    ) -> PersonalEffect:
        """Só para o remetente: sem responder a todos nem seguir outro Reply-To."""
        ...

    async def flag(
        self, mail: MailRef, flagged: bool, action_id: UUID
    ) -> PersonalEffect: ...

    async def move(
        self, mail: MailRef, folder: str, action_id: UUID
    ) -> PersonalEffect: ...


class EmailDraftWriter(Protocol):
    async def create_draft(
        self,
        recipient: str,
        subject: str,
        body: str,
        action_id: UUID,
    ) -> PersonalEffect: ...


class MailWriter(EmailDraftWriter, MailTriageWriter, Protocol):
    """O escritor de e-mail de cada fornecedor: rascunho novo e triagem."""
