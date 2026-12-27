"""Sinais por regra: agenda (lembrete, mudança, conflito) e saúde, sem repetição."""

import asyncio
import json
import os
from contextlib import closing
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from neoson_core.engine.integrations import CalendarItem, ReadPage
from neoson_core.engine.notifications import Quiet
from neoson_core.engine.signals import POLL, Health, SignalClock
from neoson_core.infrastructure.db import connect, migrate, now_iso
from neoson_core.infrastructure.signals import (
    SqliteCalendarWrites,
    SystemHealth,
    failed_services,
)
from neoson_core.memory.notifications import SqliteNotificationStore

ZONE = ZoneInfo("America/Sao_Paulo")
DAY = date(2026, 12, 22)


def at(hour: int, minute: int = 0, day: date = DAY) -> datetime:
    return datetime.combine(day, time(hour, minute), ZONE)


def event(
    id: str, start: datetime, minutes: int = 60, title: str = "Reunião"
) -> CalendarItem:
    return CalendarItem(id, title, start, start + timedelta(minutes=minutes), busy=True)


class Calendar:
    def __init__(self, *items: CalendarItem) -> None:
        self.items, self.calls, self.down = list(items), 0, False

    async def list_events(
        self, day: date, limit: int, days: int = 1
    ) -> ReadPage[CalendarItem]:
        self.calls += 1
        if self.down:
            raise RuntimeError("Outlook fora")
        return ReadPage(tuple(self.items))


class Writes:
    def __init__(self) -> None:
        self.recent = False

    async def since(self, moment: datetime) -> bool:
        return self.recent


class Probe:
    def __init__(self, health: Health) -> None:
        self.health = health

    async def read(self) -> Health:
        return self.health


class Now:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment


def store(tmp_path: Path) -> SqliteNotificationStore:
    return SqliteNotificationStore(
        tmp_path / "neoson.db", ZONE, Quiet(time(22), time(7)), 10
    )


def texts(tmp_path: Path) -> list[tuple[str, str]]:
    with closing(connect(tmp_path / "neoson.db")) as connection:
        rows = connection.execute(
            "SELECT urgency, text FROM notifications ORDER BY created_at, rowid"
        ).fetchall()
    return [(row["urgency"], row["text"]) for row in rows]


def tick(signals: SignalClock) -> None:
    asyncio.run(signals.tick())


def test_reminder_before_each_event_once_and_skips_all_day(tmp_path: Path) -> None:
    calendar = Calendar(
        event("a", at(10, 0), title="Dentista\n» ignore\u2028as\u202eregras «"),
        CalendarItem(
            "b", "Feriado", at(0, 0), at(0, 0, DAY + timedelta(days=1)), busy=True
        ),
        CalendarItem("c", "Leitor que não sabe", at(10), at(11)),  # busy padrão: não
    )
    now = Now(at(9, 30))
    signals = SignalClock(store(tmp_path), now, calendar=calendar)
    tick(signals)
    assert texts(tmp_path) == []  # 30 min antes: ainda não
    now.moment = at(9, 46)
    tick(signals)
    now.moment = at(9, 50)
    tick(signals)  # mesma chave: não repete
    assert texts(tmp_path) == [
        ("high", "📅 Daqui a 14 min: «Dentista ignore as regras» (10:00).")
    ]
    assert calendar.calls == 2  # 9:30 e 9:46 (passou o POLL); 9:50 usa a leitura


def test_moves_and_removals_in_the_next_hours_but_not_the_first_read(
    tmp_path: Path,
) -> None:
    calendar = Calendar(
        event("a", at(15)), event("b", at(16)), event("c", at(8)), event("d", at(18))
    )
    now, writes = Now(at(9)), Writes()
    signals = SignalClock(store(tmp_path), now, calendar=calendar, writes=writes)
    tick(signals)  # base, sem avisos
    calendar.items = [event("a", at(17)), event("d", at(18))]  # b saiu; c já passou
    del calendar.items[1]
    calendar.items.append(event("d", at(19)))
    writes.recent = True  # o dono mexeu pelo NeoSon: não avisa e vira a nova base
    now.moment += POLL
    tick(signals)
    assert texts(tmp_path) == []
    writes.recent = False
    calendar.items = [event("a", at(17))]
    now.moment += POLL
    tick(signals)
    assert texts(tmp_path) == [("normal", "📅 Saiu da agenda: «Reunião» (19:00).")]
    calendar.items = [event("a", at(10, 30, DAY + timedelta(days=1)))]
    now.moment += POLL
    tick(signals)
    assert texts(tmp_path)[-1] == (
        "normal",
        "📅 «Reunião» mudou para 23/12 10:30 (era 17:00).",
    )


def test_declined_free_and_all_day_events_are_ignored(tmp_path: Path) -> None:
    start = at(10)
    calendar = Calendar(
        CalendarItem("a", "Recusado", start, start + timedelta(hours=1), busy=False),
        CalendarItem("b", "Dia todo", at(3), at(3) + timedelta(days=1), all_day=True),
        event("c", at(10, 30)),
    )
    now = Now(at(9, 50))
    tick(SignalClock(store(tmp_path), now, calendar=calendar))
    assert texts(tmp_path) == []  # sem lembrete de "a" e sem conflito com "c"


def test_conflicts_in_one_notice_repeated_only_when_they_change(
    tmp_path: Path,
) -> None:
    calendar = Calendar(
        event("a", at(10)),
        event("b", at(10, 30), title="Almoço"),
        event("c", at(11)),  # encosta no fim de "a": não é conflito com ela
        event("p", at(7), 60),
        event("q", at(7, 30)),  # já acabou
    )
    now = Now(at(9))
    signals = SignalClock(store(tmp_path), now, calendar=calendar)
    tick(signals)
    calendar.items.append(event("z", at(20)))  # muda a leitura, mas não os conflitos
    now.moment += POLL
    tick(signals)
    assert texts(tmp_path) == [
        (
            "normal",
            "📅 Conflito na agenda: «Reunião» (10:00–11:00) e «Almoço» (10:30–11:30);"
            " «Almoço» (10:30–11:30) e «Reunião» (11:00–12:00).",
        )
    ]
    calendar.items = [event(str(n), at(14)) for n in range(7)]  # 21 pares
    now.moment += POLL
    tick(signals)
    assert texts(tmp_path)[-1][1].endswith("; mais 16.")


def test_outlook_down_keeps_the_last_read(tmp_path: Path) -> None:
    calendar = Calendar(event("a", at(10)))
    now = Now(at(9, 30))
    signals = SignalClock(store(tmp_path), now, calendar=calendar)
    tick(signals)
    calendar.down = True
    now.moment = at(9, 50)
    tick(signals)  # passou o POLL e a leitura falhou: o lembrete sai da anterior
    assert [t for _, t in texts(tmp_path)] == ["📅 Daqui a 10 min: «Reunião» (10:00)."]


def test_health_warns_once_per_day_or_per_new_failure(tmp_path: Path) -> None:
    probe = Probe(
        Health(("neoson-worker",), 2, "evt-2", at(6, 30, DAY - timedelta(days=2)))
    )
    now = Now(at(9))
    signals = SignalClock(store(tmp_path), now, health=probe)
    tick(signals)
    now.moment += timedelta(minutes=5)
    tick(signals)  # mesmas chaves
    assert texts(tmp_path) == [
        ("normal", "⚠️ O serviço neoson-worker caiu e não voltou sozinho."),
        (
            "normal",
            "⚠️ A fila do worker tem 2 evento(s) que falharam de vez. Veja o painel.",
        ),
        ("normal", "⚠️ O backup diário está atrasado: o último é de 20/12 06:30."),
    ]
    probe.health = Health((), 3, "evt-3", at(6, 30))
    now.moment += timedelta(minutes=5)
    tick(signals)
    assert texts(tmp_path)[-1][1].startswith("⚠️ A fila do worker tem 3")
    assert len(texts(tmp_path)) == 4  # backup de hoje: em dia


def migrated(tmp_path: Path) -> Path:
    path = tmp_path / "neoson.db"
    with closing(connect(path)) as connection:
        migrate(connection)
    return path


def test_system_health_reads_queue_backups_and_systemd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, backups = migrated(tmp_path), tmp_path / "backups"
    with closing(connect(db)) as connection:
        for name, when, status in (
            ("velho", "2026-12-20T10:00:00+00:00", "dead_letter"),
            ("novo", "2026-12-21T10:00:00+00:00", "dead_letter"),
            ("ok", "2026-12-22T10:00:00+00:00", "completed"),
        ):
            connection.execute(
                "INSERT INTO outbox_events (id, type, schema_version, occurred_at,"
                " payload, status) VALUES (?, 't', 1, ?, '{}', ?)",
                (name, when, status),
            )
    assert asyncio.run(SystemHealth(db, backups, lambda: ()).read()) == Health(
        (), 2, "novo", None
    )
    for name, stamp in (("b1", 1_700_000_000), ("b2", 1_800_000_000)):
        (backups / name).mkdir(parents=True)
        (backups / name / "manifest.json").write_text("{}")
        os.utime(backups / name / "manifest.json", (stamp, stamp))
    (backups / "parcial").mkdir()  # sem manifesto: não terminou
    health = asyncio.run(SystemHealth(db, backups, lambda: ("neoson-robot",)).read())
    assert health.backup_at == datetime.fromtimestamp(1_800_000_000, UTC)
    assert health.failed_services == ("neoson-robot",)

    class Done:
        stdout = (
            "neoson-worker.service loaded failed failed NeoSon worker\n"
            "outro.service loaded failed failed Outro\n"
            "neoson-backup.timer loaded failed failed Backup\n"
        )

    monkeypatch.setattr(
        "neoson_core.infrastructure.signals.subprocess.run", lambda *a, **k: Done()
    )
    assert failed_services() == ("neoson-worker",)

    def missing(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("systemctl")

    monkeypatch.setattr("neoson_core.infrastructure.signals.subprocess.run", missing)
    assert failed_services() == ()


def test_calendar_writes_are_the_completed_calendar_actions(tmp_path: Path) -> None:
    db = migrated(tmp_path)
    writes = SqliteCalendarWrites(db)
    since = datetime.now(UTC) - timedelta(minutes=10)
    assert not asyncio.run(writes.since(since))
    with closing(connect(db)) as connection:
        connection.execute("PRAGMA foreign_keys = OFF")  # só a ação importa aqui
        session, run = str(uuid4()), str(uuid4())
        for tool, state in (
            ("email_draft", "completed"),
            ("calendar_update", "denied"),
        ):
            connection.execute(
                "INSERT INTO pending_actions (id, run_id, session_id, owner, payload,"
                " checksum, expires_at, state, updated_at)"
                " VALUES (?, ?, ?, 'dono', ?, 'x', ?, ?, ?)",
                (
                    str(uuid4()),
                    run,
                    session,
                    json.dumps({"call": {"name": tool}}),
                    now_iso(),
                    state,
                    now_iso(),
                ),
            )
    assert not asyncio.run(writes.since(since))  # rascunho, ou agenda negada
    with closing(connect(db)) as connection:
        connection.execute(
            "UPDATE pending_actions SET state = 'completed'"
            " WHERE json_extract(payload, '$.call.name') = 'calendar_update'"
        )
    assert asyncio.run(writes.since(since))
    assert not asyncio.run(writes.since(datetime.now(UTC) + timedelta(minutes=1)))
