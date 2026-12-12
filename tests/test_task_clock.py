import asyncio
from contextlib import closing
from dataclasses import replace
from datetime import datetime, time, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from neoson_core.engine import RunResult, RunStatus, UserMessage
from neoson_core.engine.echo import EchoEngine
from neoson_core.engine.notifications import Quiet
from neoson_core.engine.task_clock import TaskClock
from neoson_core.engine.tasks import Task
from neoson_core.infrastructure.db import connect
from neoson_core.memory.background_budget import SqliteBackgroundBudget
from neoson_core.memory.notifications import SqliteNotificationStore
from neoson_core.memory.session_store import SqliteConversationStore
from neoson_core.memory.tasks import SqliteTaskStore
from neoson_gateway.app import create_app

SP = ZoneInfo("America/Sao_Paulo")


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=SP)


class Clock:
    def __init__(self, now: str) -> None:
        self.now = at(now)

    def __call__(self) -> datetime:
        return self.now


class FakeEngine:
    """Como o AgentLoop: cria a sessão `task` no banco na primeira execução."""

    def __init__(self, fail: bool = False) -> None:
        self.messages: list[UserMessage] = []
        self.session: UUID | None = None
        self.db: Path | None = None
        self.fail = fail

    async def run(self, message: UserMessage) -> RunResult:
        self.messages.append(message)
        if self.fail:
            raise RuntimeError("modelo fora do ar")
        if self.session is None:
            assert self.db is not None
            store = SqliteConversationStore(self.db)
            self.session = await store.create_session("task")
        return RunResult(
            run_id=uuid4(),
            text="Três manchetes de hoje.",
            status=RunStatus.COMPLETED,
            session_id=self.session,
        )


class Env:
    def __init__(
        self,
        tmp_path: Path,
        now: str,
        engine: FakeEngine | None = None,
        monthly: float = 15.0,
        worst: float | None = 0.5,
    ) -> None:
        self.db = tmp_path / "neoson.db"
        self.tasks = SqliteTaskStore(self.db)
        self.notes = SqliteNotificationStore(self.db, SP, Quiet(time(22), time(7)), 10)
        self.clock = Clock(now)
        self.engine = engine
        if engine is not None:
            engine.db = self.db
        self.budget = SqliteBackgroundBudget(self.db, SP, monthly, worst)
        self.ticker = TaskClock(
            self.tasks,
            self.notes,
            self.clock,
            lease_seconds=60,
            engine=engine,
            budget=self.budget if engine else None,
        )

    def add(self, title: str, rule: str, due: str, kind: str = "reminder") -> Task:
        task = Task(0, kind, title, rule, "active", "normal", at(due))  # type: ignore[arg-type]
        return asyncio.run(self.tasks.create(task, None, None))

    def tick(self) -> int:
        return asyncio.run(self.ticker.tick())

    def sent(self) -> list[str]:
        """Todas as notificações já vencidas, como a ponte as receberia."""
        far = self.clock.now + timedelta(days=60)
        found = asyncio.run(self.notes.claim("whatsapp", far, 100))
        for notification in found:
            asyncio.run(self.notes.ack(notification.id, None))
        return [n.text for n in found]

    def task(self, task_id: int) -> Task:
        found = asyncio.run(self.tasks.get(task_id))
        assert found is not None
        return found

    def row(self, task_id: int) -> tuple[object, ...]:
        with closing(connect(self.db)) as connection:
            return tuple(
                connection.execute(
                    "SELECT attempts, last_error, claim_id, session_id FROM tasks"
                    " WHERE id = ?",
                    (task_id,),
                ).fetchone()
            )


def test_reminder_fires_on_time_once_and_recurring_advances(tmp_path: Path) -> None:
    env = Env(tmp_path, "2026-12-12 14:59")
    once = env.add("Ligar para o dentista", "once 2026-12-12 15:00", "2026-12-12 15:00")
    daily = env.add("Tomar o remédio", "daily 15:00", "2026-12-12 15:00")
    assert env.tick() == 0
    env.clock.now = at("2026-12-12 15:00")
    assert env.tick() == 2
    assert sorted(env.sent()) == [
        "⏰ Lembrete: Ligar para o dentista",
        "⏰ Lembrete: Tomar o remédio",
    ]
    assert env.task(once.id).status == "done" and env.task(once.id).next_run_at is None
    assert env.task(daily.id).next_run_at == at("2026-12-13 15:00")
    assert env.tick() == 0


def test_after_a_restart_late_reminders_fire_once_without_a_burst(
    tmp_path: Path,
) -> None:
    env = Env(tmp_path, "2026-12-12 18:00")  # a Pi ficou desligada das 15h às 18h
    water = env.add("Beber água", "every 30m", "2026-12-12 15:00")
    env.add("Ligar para o dentista", "once 2026-12-12 15:00", "2026-12-12 15:00")
    assert env.tick() == 2
    assert sorted(env.sent()) == [
        "⏰ Lembrete: Beber água (era para 12/12 15:00)",
        "⏰ Lembrete: Ligar para o dentista (era para 12/12 15:00)",
    ]
    assert env.task(water.id).next_run_at == at("2026-12-12 18:30")


def test_a_crash_never_repeats_the_reminder(tmp_path: Path) -> None:
    env = Env(tmp_path, "2026-12-12 15:00")
    task = env.add("Ligar para o dentista", "daily 15:00", "2026-12-12 15:00")
    # Caiu depois de reservar e de criar a notificação, antes de concluir.
    claimed = asyncio.run(env.tasks.claim_due(env.clock.now, 60, False))
    assert claimed is not None
    asyncio.run(
        env.notes.create(
            "whatsapp",
            "x",
            "high",
            claimed.scheduled,
            dedup_key=f"task:{task.id}:{claimed.scheduled.astimezone(ZoneInfo('UTC')).isoformat()}",
        )
    )
    assert env.tick() == 0  # lease ainda válido
    env.clock.now = at("2026-12-12 15:01")
    assert env.tick() == 1
    assert env.sent() == ["x"]
    assert env.task(task.id).next_run_at == at("2026-12-13 15:00")


def test_paused_and_cancelled_tasks_wait_and_pause_during_a_run_holds(
    tmp_path: Path,
) -> None:
    env = Env(tmp_path, "2026-12-12 15:00")
    paused = env.add("Pausada", "daily 15:00", "2026-12-12 15:00")
    asyncio.run(env.tasks.save(replace(paused, status="paused")))
    cancelled = env.add("Cancelada", "daily 15:00", "2026-12-12 15:00")
    asyncio.run(
        env.tasks.save(replace(cancelled, status="cancelled", next_run_at=None))
    )
    running = env.add("Em execução", "daily 15:00", "2026-12-12 15:00")
    claimed = asyncio.run(env.tasks.claim_due(env.clock.now, 60, False))
    assert claimed is not None and claimed.task.id == running.id
    asyncio.run(env.tasks.save(replace(running, status="paused")))
    assert asyncio.run(env.tasks.finish(claimed, at("2026-12-13 15:00")))
    assert env.task(running.id).status == "paused"
    assert env.tick() == 0 and env.sent() == []


def test_agent_task_runs_in_the_background_without_principal(tmp_path: Path) -> None:
    engine = FakeEngine()
    env = Env(tmp_path, "2026-12-12 08:00", engine)
    task = env.add("Resumo das notícias", "weekdays 08:00", "2026-12-12 08:00", "agent")
    assert env.tick() == 1
    (message,) = engine.messages
    assert message.channel == "task" and message.principal is None
    assert message.session_id is None and "Resumo das notícias" in message.text
    assert env.sent() == ["Tarefa #1 (Resumo das notícias):\nTrês manchetes de hoje."]
    assert env.row(task.id)[3] == str(engine.session)
    assert env.task(task.id).next_run_at == at("2026-12-14 08:00")
    env.clock.now = at("2026-12-14 08:00")
    env.tick()
    assert engine.messages[1].session_id == engine.session  # continua da mesma sessão
    with closing(connect(env.db)) as connection:
        rows = connection.execute(
            "SELECT run_id IS NOT NULL, reserved_cost_usd FROM background_attempts"
        ).fetchall()
    assert [tuple(r) for r in rows] == [(1, 0.5), (1, 0.5)]


def test_monthly_budget_ceiling_stops_agents_but_not_reminders(tmp_path: Path) -> None:
    engine = FakeEngine()
    env = Env(tmp_path, "2026-12-12 08:00", engine, monthly=1.0, worst=0.6)
    first = env.add("Primeiro trabalho", "daily 08:00", "2026-12-12 08:00", "agent")
    second = env.add("Segundo trabalho", "daily 08:00", "2026-12-12 08:00", "agent")
    env.add("Lembrete", "once 2026-12-12 08:00", "2026-12-12 08:00")
    assert env.tick() == 3
    assert len(engine.messages) == 1  # 0,6 + 0,6 passaria de US$ 1
    sent = env.sent()
    assert "⏰ Lembrete: Lembrete" in sent
    assert sum("orçamento deste mês acabou" in text for text in sent) == 1
    # A recusada não conta tentativa e continua vencida para o próximo mês.
    assert env.row(second.id)[:3] == (0, None, None)
    assert env.task(second.id).next_run_at == at("2026-12-12 08:00")
    env.tick()
    assert len(engine.messages) == 1
    assert sum("orçamento" in text for text in env.sent()) == 0  # avisa uma vez por mês
    # No mês seguinte a reserva antiga não conta: roda a mais antiga, a recusada antes.
    env.clock.now = at("2027-01-01 08:00")
    env.tick()
    assert len(engine.messages) == 2 and "Segundo trabalho" in engine.messages[1].text
    assert env.task(second.id).next_run_at == at("2027-01-02 08:00")
    assert env.task(first.id).next_run_at == at("2026-12-13 08:00")


def test_without_a_price_agents_never_run(tmp_path: Path) -> None:
    engine = FakeEngine()
    env = Env(tmp_path, "2026-12-12 08:00", engine, worst=None)
    env.add("Trabalho", "daily 08:00", "2026-12-12 08:00", "agent")
    env.tick()
    assert engine.messages == []


def test_repeated_failures_retry_then_pause_and_tell_the_owner(tmp_path: Path) -> None:
    engine = FakeEngine(fail=True)
    env = Env(tmp_path, "2026-12-12 08:00", engine)
    task = env.add("Trabalho", "daily 08:00", "2026-12-12 08:00", "agent")
    for minutes in (0, 5, 10):
        env.clock.now = at("2026-12-12 08:00") + timedelta(minutes=minutes)
        assert env.tick() == 1
    assert len(engine.messages) == 3
    assert env.task(task.id).status == "paused"
    assert env.row(task.id)[1] == "engine_error"
    assert any("Pausei a tarefa #1" in text for text in env.sent())


class StartedClock:
    def __init__(self) -> None:
        self.interval: float | None = None

    async def run(self, interval_seconds: float) -> None:
        self.interval = interval_seconds
        await asyncio.Event().wait()


def test_gateway_lifespan_starts_and_stops_the_clock() -> None:
    clock = StartedClock()
    app = create_app(EchoEngine(), "token", clock=clock, clock_interval_seconds=12)  # type: ignore[arg-type]
    with TestClient(app) as client:
        client.get("/api/v1/health")  # devolve a vez ao laço, onde o relógio começa
    assert clock.interval == 12


def test_gateway_lifespan_starts_and_stops_the_game_clock() -> None:
    clock = StartedClock()
    app = create_app(
        EchoEngine(),
        "token",
        game_clock=clock,  # type: ignore[arg-type]
        clock_interval_seconds=7,
    )
    with TestClient(app) as client:
        client.get("/api/v1/health")
    assert clock.interval == 7
