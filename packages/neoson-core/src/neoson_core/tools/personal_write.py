"""Compromisso sem convidados (criar/excluir) e rascunho; exige ação durável."""

from dataclasses import replace
from datetime import date, timedelta
from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from neoson_core.engine.integrations import (
    WEEKDAYS,
    CalendarWriter,
    EmailDraftWriter,
    IntegrationError,
    PersonalEffect,
    Recurrence,
)
from neoson_core.engine.llm import ToolSpec
from neoson_core.engine.tools import RiskLevel, ToolContext
from neoson_core.tools.personal_read import failed
from neoson_core.tools.registry import Tool, ToolOutput


def iso_time(value: object) -> object:
    if not isinstance(value, str) or "T" not in value:
        raise ValueError("Informe horário ISO8601 com offset explícito.")
    return value


IsoTime = Annotated[AwareDatetime, BeforeValidator(iso_time)]
Weekday = Literal[
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"
]


class RecurrenceArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    frequency: Literal["daily", "weekly", "monthly", "yearly"]
    interval: int = Field(1, ge=1, le=99, description="2 = a cada duas vezes.")
    days: tuple[Weekday, ...] = Field(
        (),
        max_length=7,
        description="Só weekly; inclui o dia do início. Vazio: o dia do início.",
    )
    until: date | None = Field(None, description="Última data, inclusive.")
    count: int | None = Field(None, ge=1, le=999, description="Total de vezes.")

    @model_validator(mode="after")
    def coherent(self) -> Self:
        if self.days and self.frequency != "weekly":
            raise ValueError("days só vale para frequency weekly.")
        if len(set(self.days)) != len(self.days):
            raise ValueError("Dias repetidos em days.")
        if self.until is not None and self.count is not None:
            raise ValueError("Use until ou count, não os dois.")
        return self


class EventArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=120)
    start: IsoTime
    end: IsoTime
    recurrence: RecurrenceArguments | None = Field(
        None, description="Omitir em evento único; sem until/count a série não acaba."
    )

    @field_validator("title")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Título não pode ficar vazio.")
        return value

    @model_validator(mode="after")
    def interval(self) -> Self:
        if not timedelta(0) < self.end - self.start <= timedelta(hours=24):
            raise ValueError("O intervalo deve ser positivo e de até24horas.")
        rule = self.recurrence
        if rule is not None:
            if rule.until is not None and rule.until < self.start.date():
                raise ValueError("until não pode ser antes do início.")
            if rule.days and WEEKDAYS[self.start.weekday()] not in rule.days:
                raise ValueError("days deve incluir o dia da semana do início.")
        return self


class RemovalArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: str = Field(
        min_length=1, max_length=1024, description="id vindo de calendar_list."
    )
    title: str = Field(min_length=1, max_length=1024)
    start: IsoTime
    end: IsoTime


class DraftArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipient: str = Field(min_length=3, max_length=254)
    subject: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=8000)

    @field_validator("subject", "body")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("O texto não pode ficar vazio.")
        return value

    @field_validator("recipient")
    @classmethod
    def single_address(cls, value: str) -> str:
        # Uma caixa ASCII simples; sem listas, display-name ou injeção de header.
        if (
            not value.isascii()
            or value.count("@") != 1
            or any(c.isspace() or c in '<>,;:"()[]\\' for c in value)
        ):
            raise ValueError("Informe um único destinatário válido.")
        local, domain = value.split("@")
        if not local or not domain or "." not in domain or domain.startswith("."):
            raise ValueError("Informe um único destinatário válido.")
        return value


def completed(effect: PersonalEffect, description: str) -> ToolOutput:
    prefix = "Simulação: " if effect.simulated else ""
    return ToolOutput(
        prefix + description,
        data={"id": effect.id, "simulated": effect.simulated},
    )


class CalendarCreate(Tool[EventArguments]):
    name = "calendar_create"
    description = (
        "Propõe compromisso de até24h sem convidados, único ou recorrente; "
        "exige revisão e aprovação."
    )
    risk = RiskLevel.SENSITIVE_WRITE
    arguments = EventArguments

    def __init__(self, writer: CalendarWriter, target: str = "adaptador local") -> None:
        self.writer = writer
        self.target = target

    def spec(self) -> ToolSpec:
        return replace(
            super().spec(), description=self.description + " Destino: " + self.target
        )

    async def run(self, arguments: EventArguments, context: ToolContext) -> ToolOutput:
        if context.action_id is None:
            return failed(IntegrationError("approval"))
        rule = arguments.recurrence
        recurrence = None if rule is None else Recurrence(**rule.model_dump())
        try:
            effect = await self.writer.create_event(
                arguments.title,
                arguments.start,
                arguments.end,
                context.action_id,
                recurrence,
            )
        except IntegrationError as error:
            return failed(error)
        kind = "recorrente " if recurrence else ""
        return completed(effect, f"Compromisso {kind}criado sem convidados.")


class CalendarDelete(Tool[RemovalArguments]):
    name = "calendar_delete"
    description = (
        "Propõe excluir um compromisso sem convidados e que não se repete, com id, "
        "título e horários exatos de calendar_list; exige revisão e aprovação."
    )
    risk = RiskLevel.SENSITIVE_WRITE
    arguments = RemovalArguments

    def __init__(self, writer: CalendarWriter, target: str = "adaptador local") -> None:
        self.writer = writer
        self.target = target

    def spec(self) -> ToolSpec:
        return replace(
            super().spec(), description=self.description + " Destino: " + self.target
        )

    async def run(
        self, arguments: RemovalArguments, context: ToolContext
    ) -> ToolOutput:
        if context.action_id is None:
            return failed(IntegrationError("approval"))
        try:
            effect = await self.writer.delete_event(
                arguments.event_id,
                arguments.title,
                arguments.start,
                arguments.end,
                context.action_id,
            )
        except IntegrationError as error:
            return failed(error)
        return completed(effect, "Compromisso excluído.")


class EmailDraft(Tool[DraftArguments]):
    name = "email_draft"
    description = (
        "Propõe rascunho em texto simples para um destinatário, sem envio; "
        "exige aprovação."
    )
    risk = RiskLevel.SENSITIVE_WRITE
    arguments = DraftArguments

    def __init__(
        self, writer: EmailDraftWriter, target: str = "adaptador local"
    ) -> None:
        self.writer = writer
        self.target = target

    def spec(self) -> ToolSpec:
        return replace(
            super().spec(), description=self.description + " Destino: " + self.target
        )

    async def run(self, arguments: DraftArguments, context: ToolContext) -> ToolOutput:
        if context.action_id is None:
            return failed(IntegrationError("approval"))
        try:
            effect = await self.writer.create_draft(
                arguments.recipient,
                arguments.subject,
                arguments.body,
                context.action_id,
            )
        except IntegrationError as error:
            return failed(error)
        return completed(effect, "Rascunho criado. Nenhum e-mail foi enviado.")
