"""Jogo pessoal: regras puras e porta do extrato. Só biblioteca padrão."""

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Literal, Protocol
from uuid import UUID

MissionKind = Literal["main", "side"]
ReminderMode = Literal["learn", "evening"]
EntryKind = Literal["mission", "consume", "withdraw", "interest", "reversal"]
Group = Literal["day", "week", "month"]
DayWord = Literal["hoje", "ontem"]

LEARN_AFTER = 5  # registros que ensinam antes de o lembrete usar o horário típico
LEARN_WINDOW = 10  # últimos horários considerados
USUAL_WEEKS = 4  # semanas olhadas para os dias habituais


class GameError(ValueError):
    """A mensagem vai pronta para o dono."""


@dataclass(frozen=True, slots=True)
class Mission:
    id: int
    name: str
    kind: MissionKind
    weekly_target: int
    coins: int
    reminder: ReminderMode = "learn"
    active: bool = True


@dataclass(frozen=True, slots=True)
class Item:
    id: int
    name: str
    price: int
    active: bool = True


@dataclass(frozen=True, slots=True)
class Logged:
    entry_id: int
    amount: int
    duplicate: bool
    week_done: int
    balance: int


@dataclass(frozen=True, slots=True)
class Spent:
    entry_id: int
    amount: int
    balance: int
    label: str = ""  # só no estorno: descreve o lançamento estornado


@dataclass(frozen=True, slots=True)
class WeekLine:
    mission: str
    kind: MissionKind
    done: int
    target: int
    earned: int


@dataclass(frozen=True, slots=True)
class Bucket:
    start: date
    earned: int
    spent: int
    interest: int
    net: int


@dataclass(frozen=True, slots=True)
class GrowthLine:
    week: str
    mission: str
    done: int
    target: int


@dataclass(frozen=True, slots=True)
class EntryLine:
    id: int
    day: date
    kind: EntryKind
    label: str
    quantity: int | None
    amount: int
    reversed: bool


@dataclass(frozen=True, slots=True)
class ReportQuery:
    start: date
    end: date
    mission_id: int | None = None
    kind: EntryKind | None = None
    group: Group = "week"
    entries_limit: int = 200


@dataclass(frozen=True, slots=True)
class Report:
    balance: int
    debt: int
    next_interest: int
    week: tuple[WeekLine, ...]
    history: tuple[Bucket, ...]
    growth: tuple[GrowthLine, ...]
    entries: tuple[EntryLine, ...]


@dataclass(frozen=True, slots=True)
class MissionDay:
    mission: Mission
    done_today: bool
    skipped_today: bool
    reminded_today: bool
    week_done: int
    minutes: tuple[int, ...]
    done_days: tuple[date, ...]


@dataclass(frozen=True, slots=True)
class Closing:
    week: str
    lines: tuple[WeekLine, ...]
    earned: int
    spent: int
    interest: int
    balance: int
    entries: int


def name_key(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text)
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return " ".join(plain.casefold().split())


def week_of(day: date) -> str:
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def activity_day(word: DayWord, today: date) -> date:
    return today if word == "hoje" else today - timedelta(days=1)


def interest_for(balance: int, pct: int) -> int:
    """Juros arredondados para cima, só sobre dívida."""
    return 0 if balance >= 0 else (-balance * pct + 99) // 100


def teaching_minute(
    day: date, now: datetime, stated: time | None, reminded: bool
) -> int | None:
    """Minuto do dia que o registro ensina; `None` se não ensina nada."""
    if stated is not None:
        return stated.hour * 60 + stated.minute
    if day == now.date() and not reminded:
        return now.hour * 60 + now.minute
    return None


class GameStore(Protocol):
    async def missions(self) -> Sequence[Mission]: ...

    async def items(self) -> Sequence[Item]: ...

    async def save_mission(self, mission: Mission, now: datetime) -> Mission: ...

    async def save_item(self, item: Item, now: datetime) -> Item: ...

    async def log_mission(
        self,
        mission_id: int,
        day: date,
        minute: int | None,
        session_id: UUID | None,
        run_id: UUID | None,
        now: datetime,
    ) -> Logged: ...

    async def skip(self, mission_id: int, day: date) -> None: ...

    async def consume(
        self,
        item_id: int,
        quantity: int,
        day: date,
        session_id: UUID | None,
        run_id: UUID | None,
        now: datetime,
    ) -> Spent: ...

    async def withdraw(
        self,
        reais: int,
        coins_per_real: int,
        day: date,
        session_id: UUID | None,
        run_id: UUID | None,
        now: datetime,
    ) -> Spent: ...

    async def reverse(self, entry_id: int, now: datetime) -> Spent: ...

    async def report(
        self, query: ReportQuery, today: date, interest_pct: int
    ) -> Report: ...

    async def closed(self, week: str) -> bool: ...

    async def close_week(
        self, week: str, interest_pct: int, now: datetime
    ) -> Closing | None: ...

    async def day_states(self, today: date) -> Sequence[MissionDay]: ...

    async def mark_reminded(
        self, day: date, mission_ids: Sequence[int], now: datetime
    ) -> tuple[int, ...]: ...
