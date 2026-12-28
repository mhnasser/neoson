"""Tarefas persistentes (ADR-023): regra de recorrência própria e porta do store.

A regra é um texto curto no horário local do dono, guardado na forma normalizada:
`once 2026-12-12 15:00`, `daily 09:00`, `weekdays 09:00` (segunda a sexta),
`weekly mon,thu 09:00` ou `every 30m` (a cada N minutos). `someday` é o passo
de objetivo sem data: `paused`, sem próxima execução, até ganhar data ou terminar.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Literal, Protocol
from uuid import UUID

TaskKind = Literal["reminder", "agent"]
TaskStatus = Literal["active", "paused", "done", "cancelled"]
Priority = Literal["low", "normal", "high"]
RuleKind = Literal["once", "daily", "weekdays", "weekly", "every", "someday"]
UNDATED = "someday"
OPEN_STATUSES: tuple[TaskStatus, ...] = ("active", "paused")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_NAMES = ("seg", "ter", "qua", "qui", "sex", "sáb", "dom")
MIN_INTERVAL, MAX_INTERVAL = 5, 1440
MAX_OPEN_TASKS = 200
RULE_FORMATS = (
    "'once AAAA-MM-DD HH:MM', 'daily HH:MM', 'weekdays HH:MM', "
    f"'weekly mon,thu HH:MM' ou 'every Nm' (N de {MIN_INTERVAL} a {MAX_INTERVAL})"
)

_CLOCK = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")


@dataclass(frozen=True, slots=True)
class Rule:
    kind: RuleKind
    at: time | None = None
    on: date | None = None
    days: tuple[int, ...] = ()
    minutes: int = 0

    def __str__(self) -> str:
        clock = f"{self.at:%H:%M}" if self.at else ""
        match self.kind:
            case "once":
                return f"once {self.on} {clock}"
            case "weekly":
                return f"weekly {','.join(DAYS[d] for d in self.days)} {clock}"
            case "every":
                return f"every {self.minutes}m"
            case "someday":
                return UNDATED
            case _:
                return f"{self.kind} {clock}"


def parse_rule(text: str) -> Rule:
    try:
        match text.lower().split():
            case ["someday"]:
                return Rule("someday")
            case ["once", day, clock]:
                return Rule("once", _clock(clock), date.fromisoformat(day))
            case ["daily" | "weekdays" as kind, clock]:
                return Rule(kind, _clock(clock))
            case ["weekly", days, clock]:
                return Rule("weekly", _clock(clock), days=_days(days))
            case ["every", interval] if re.fullmatch(r"\d{1,4}m", interval):
                minutes = int(interval[:-1])
                if MIN_INTERVAL <= minutes <= MAX_INTERVAL:
                    return Rule("every", minutes=minutes)
    except ValueError:
        pass
    raise ValueError(f"Regra inválida: {text!r}. Use {RULE_FORMATS}.")


def parse_local(text: str, zone: tzinfo) -> datetime:
    """`AAAA-MM-DD HH:MM` no horário local do dono."""
    match text.split():
        case [day, clock]:
            return datetime.combine(date.fromisoformat(day), _clock(clock), zone)
    raise ValueError(f"Data inválida: {text!r}. Use 'AAAA-MM-DD HH:MM'.")


def next_run(rule: Rule, after: datetime, zone: tzinfo) -> datetime | None:
    """Primeira ocorrência estritamente depois de `after`; `None` se não houver mais.

    Um horário que não existe na mudança de horário de verão cai no mesmo dia.
    """
    if rule.kind == "every":
        # Em UTC: a cada N minutos de verdade, mesmo na mudança de horário.
        return after.astimezone(UTC) + timedelta(minutes=rule.minutes)
    if rule.at is None:
        raise ValueError("Regra sem horário.")
    if rule.kind == "once":
        if rule.on is None:
            raise ValueError("Regra sem data.")
        moment = datetime.combine(rule.on, rule.at, zone)
        return moment if moment > after else None
    start = after.astimezone(zone).date()
    for offset in range(8):
        day = start + timedelta(days=offset)
        moment = datetime.combine(day, rule.at, zone)
        if moment > after and _runs_on(rule, day.weekday()):
            return moment
    raise ValueError("Regra semanal sem dia.")


def describe(rule: Rule) -> str:
    clock = f"{rule.at:%H:%M}" if rule.at else ""
    match rule.kind:
        case "someday":
            return "sem data"
        case "once":
            return f"uma vez, em {rule.on:%d/%m/%Y} às {clock}"
        case "daily":
            return f"todo dia às {clock}"
        case "weekdays":
            return f"de segunda a sexta às {clock}"
        case "weekly":
            names = [DAY_NAMES[d] for d in rule.days]
            listed = (
                ", ".join(names[:-1]) + " e " + names[-1]
                if len(names) > 1
                else names[0]
            )
            return f"toda {listed} às {clock}"
        case _:
            return f"a cada {rule.minutes} min"


@dataclass(frozen=True, slots=True)
class Task:
    id: int
    kind: TaskKind
    title: str
    rule: str
    status: TaskStatus
    priority: Priority
    next_run_at: datetime | None
    due_at: datetime | None = None
    expected_result: str | None = None
    goal_id: int | None = None
    depends_on: int | None = None  # só roda depois que esta tarefa estiver concluída


class TaskFull(ValueError):
    """Há tarefas abertas demais."""


class TaskStore(Protocol):
    async def create(
        self, task: Task, session_id: UUID | None, run_id: UUID | None
    ) -> Task:
        """Grava uma tarefa nova; o `id` recebido é ignorado e o gravado é devolvido."""
        ...

    async def get(self, task_id: int) -> Task | None: ...

    async def open_tasks(self) -> Sequence[Task]:
        """Ativas e pausadas, as ativas primeiro, pela próxima execução."""
        ...

    async def save(self, task: Task) -> bool:
        """Grava as mudanças; `False` se a tarefa não existe ou já não está aberta."""
        ...


@dataclass(frozen=True, slots=True)
class Claimed:
    """Tarefa vencida reservada para o relógio; `scheduled` é a execução que venceu."""

    task: Task
    claim_id: str
    scheduled: datetime
    attempts: int
    session_id: UUID | None


class TaskQueue(Protocol):
    async def claim_due(
        self, now: datetime, lease_seconds: float, include_agent: bool
    ) -> Claimed | None:
        """A ativa vencida mais antiga, sem lease válido; `None` se não houver."""
        ...

    async def finish(
        self,
        claimed: Claimed,
        next_run_at: datetime | None,
        error: str | None = None,
        *,
        pause: bool = False,
        session_id: UUID | None = None,
    ) -> bool:
        """Conclui a execução; sem próxima, a tarefa vira `done`. Pausa e cancelamento
        feitos durante a execução são mantidos. `False` se o claim já não vale."""
        ...

    async def release(self, claimed: Claimed) -> None:
        """Devolve a tarefa sem contar a tentativa (ex.: orçamento esgotado)."""
        ...


def _clock(text: str) -> time:
    match = _CLOCK.fullmatch(text)
    if match is None:
        raise ValueError(f"Horário inválido: {text!r}.")
    return time(int(match[1]), int(match[2]))


def _days(text: str) -> tuple[int, ...]:
    names = text.split(",")
    if not all(name in DAYS for name in names):
        raise ValueError(f"Dias inválidos: {text!r}.")
    return tuple(sorted({DAYS.index(name) for name in names}))


def _runs_on(rule: Rule, weekday: int) -> bool:
    if rule.kind == "weekdays":
        return weekday < 5
    if rule.kind == "weekly":
        return weekday in rule.days
    return True
