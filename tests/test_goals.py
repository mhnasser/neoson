"""Objetivos: dependências entre tarefas, progresso, painel e revisão semanal."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from neoson_core.engine.echo import EchoEngine
from neoson_core.engine.loop import CONFIRMED_WRITES, INTERNAL_WRITE_TOOLS
from neoson_core.engine.tools import ToolContext
from neoson_core.memory.curated import SqliteCuratedMemory
from neoson_core.memory.goals import SqliteGoalStore
from neoson_core.memory.tasks import SqliteTaskStore
from neoson_core.tools.goals import (
    GoalCreate,
    GoalCreateArguments,
    GoalList,
    GoalListArguments,
    GoalUpdate,
    GoalUpdateArguments,
)
from neoson_core.tools.tasks import (
    CreateArguments,
    ListArguments,
    TaskCreate,
    TaskList,
    TaskUpdate,
    UpdateArguments,
    create_task,
)
from neoson_gateway.app import create_app
from neoson_gateway.queries import QueryConfig
from neoson_gateway.sleep import GatewaySleepSources

NOW = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)  # segunda-feira
CTX = ToolContext(run_id=uuid4(), session_id=uuid4())


def task(store: SqliteTaskStore, title: str, **links: int) -> int:
    arguments = CreateArguments(title=title, rule="once 2026-12-28 10:00", **links)
    return asyncio.run(create_task(store, NOW, arguments)).id


def goal(store: SqliteGoalStore, title: str = "Correr 10 km") -> int:
    out = asyncio.run(
        GoalCreate(store).run(GoalCreateArguments(title=title, horizon="medium"), CTX)
    )
    assert out.data is not None
    goal_id = out.data["goal_id"]
    assert isinstance(goal_id, int)
    return goal_id


def test_a_task_waits_for_the_one_it_depends_on(tmp_path: Path) -> None:
    store = SqliteTaskStore(tmp_path / "neoson.db")
    first = task(store, "Comprar tênis")
    second = task(store, "Primeiro treino", depends_on=first)
    later = NOW + timedelta(hours=2)

    claimed = asyncio.run(store.claim_due(later, 60, False))
    assert claimed is not None and claimed.task.id == first
    assert asyncio.run(store.claim_due(later, 60, False)) is None  # espera a 1ª
    asyncio.run(store.finish(claimed, None))  # lembrete de uma vez: concluído

    after = asyncio.run(store.claim_due(later, 60, False))
    assert after is not None and after.task.id == second


def test_dependencies_refuse_self_cycles_missing_and_closed_goals(
    tmp_path: Path,
) -> None:
    path = tmp_path / "neoson.db"
    store, goals = SqliteTaskStore(path), SqliteGoalStore(path)
    first = task(store, "Tarefa A")
    second = task(store, "Tarefa B", depends_on=first)

    with pytest.raises(ValueError, match="não existe"):
        task(store, "Tarefa C", depends_on=999)
    a = asyncio.run(store.get(first))
    assert a is not None
    with pytest.raises(ValueError, match="ela mesma"):
        asyncio.run(store.save(replace(a, depends_on=first)))
    with pytest.raises(ValueError, match="ciclo"):
        asyncio.run(store.save(replace(a, depends_on=second)))
    closed = goal(goals, "Antigo")
    asyncio.run(
        GoalUpdate(goals).run(GoalUpdateArguments(goal_id=closed, status="done"), CTX)
    )
    with pytest.raises(ValueError, match="encerrado"):
        task(store, "Tarefa D", goal_id=closed)
    # Pausar uma tarefa já ligada a um objetivo encerrado continua possível.
    linked = task(store, "Tarefa E", goal_id=goal(goals))
    asyncio.run(
        GoalUpdate(goals).run(GoalUpdateArguments(goal_id=2, status="dropped"), CTX)
    )
    e = asyncio.run(store.get(linked))
    assert e is not None and asyncio.run(store.save(replace(e, status="paused")))


def test_a_goal_tracks_progress_blockers_and_linked_tasks(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    store, goals = SqliteTaskStore(path), SqliteGoalStore(path)
    target = goal(goals)
    first = task(store, "Comprar tênis", goal_id=target)
    task(store, "Primeiro treino", goal_id=target, depends_on=first)
    update = GoalUpdate(goals)

    out = asyncio.run(
        update.run(
            GoalUpdateArguments(goal_id=target, progress=20, blocker="joelho dolorido"),
            CTX,
        )
    )
    assert "20%" in out.summary and "impedimento: joelho dolorido" in out.summary
    assert "0 de 2 concluídas, 1 esperando outra" in out.summary
    cleared = asyncio.run(
        update.run(GoalUpdateArguments(goal_id=target, blocker=""), CTX)
    )
    assert "impedimento" not in cleared.summary
    done = asyncio.run(
        update.run(GoalUpdateArguments(goal_id=target, status="done"), CTX)
    )
    assert "100%" in done.summary and "concluído" in done.summary
    listed = asyncio.run(GoalList(goals).run(GoalListArguments(), CTX))
    assert listed.summary == "Nenhum objetivo cadastrado."
    everything = asyncio.run(
        GoalList(goals).run(GoalListArguments(include_closed=True), CTX)
    )
    assert "Correr 10 km" in everything.summary
    # Gravações que ficam depois da conversa: mesma regra das tarefas.
    assert {"goal_create", "goal_update"} <= CONFIRMED_WRITES & INTERNAL_WRITE_TOOLS


def test_the_panel_lists_goals(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    goals = SqliteGoalStore(path)
    target = goal(goals)
    task(SqliteTaskStore(path), "Comprar tênis", goal_id=target)
    api = TestClient(
        create_app(
            EchoEngine(),
            "t",
            queries=QueryConfig(path, UTC),
            tasks=SqliteTaskStore(path),
        )
    )

    items = api.get("/api/v1/goals", headers={"Authorization": "Bearer t"}).json()[
        "items"
    ]

    assert items[0]["title"] == "Correr 10 km" and items[0]["tasks_open"] == 1
    assert api.get("/api/v1/goals").status_code == 401


def test_the_monday_briefing_reviews_goals(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    goal(SqliteGoalStore(path))
    sources = GatewaySleepSources(path, UTC, SqliteCuratedMemory(path))

    monday = asyncio.run(sources.today(NOW))
    tuesday = asyncio.run(sources.today(NOW + timedelta(days=1)))

    assert "Objetivos (revisão da semana):\n- #1 Correr 10 km" in monday
    assert "Objetivos" not in tuesday


def step(store: SqliteTaskStore, title: str, **links: int) -> str:
    out = asyncio.run(
        TaskCreate(store, lambda: NOW).run(CreateArguments(title=title, **links), CTX)
    )
    return out.summary


def change(store: SqliteTaskStore, **arguments: object) -> str:
    out = asyncio.run(
        TaskUpdate(store, lambda: NOW).run(
            UpdateArguments.model_validate(arguments), CTX
        )
    )
    return out.summary


def test_a_goal_step_needs_no_date(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    store, goals = SqliteTaskStore(path), SqliteGoalStore(path)
    target = goal(goals)

    made = step(store, "Comprar tênis", goal_id=target)

    assert "Passo #1 anotado: Comprar tênis; sem data" in made
    assert "WhatsApp" not in made  # nada vai tocar
    listed = asyncio.run(TaskList(store, lambda: NOW).run(ListArguments(), CTX))
    assert "#1 [aberta] Comprar tênis; sem data; objetivo #1" in listed.summary
    assert asyncio.run(store.claim_due(NOW + timedelta(days=400), 60, True)) is None


def test_only_a_goal_step_goes_without_a_date(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    store, goals = SqliteTaskStore(path), SqliteGoalStore(path)
    target = goal(goals)

    assert "Pergunte quando" in step(store, "Ligar para o dentista")
    work = CreateArguments(title="Pesquisar planos", kind="agent", goal_id=target)
    refused = asyncio.run(TaskCreate(store, lambda: NOW).run(work, CTX))
    assert "Pergunte quando" in refused.summary
    assert asyncio.run(store.open_tasks()) == []


def test_finishing_a_step_counts_for_the_goal_and_frees_the_next(
    tmp_path: Path,
) -> None:
    path = tmp_path / "neoson.db"
    store, goals = SqliteTaskStore(path), SqliteGoalStore(path)
    target = goal(goals)
    step(store, "Comprar tênis", goal_id=target)
    second = task(store, "Primeiro treino", goal_id=target, depends_on=1)
    later = NOW + timedelta(hours=2)
    assert asyncio.run(store.claim_due(later, 60, False)) is None

    assert "[concluída] Comprar tênis" in change(store, task_id=1, status="done")

    counted = asyncio.run(goals.get(target))
    assert counted is not None
    assert (counted.tasks_done, counted.tasks_open, counted.tasks_blocked) == (1, 1, 0)
    freed = asyncio.run(store.claim_due(later, 60, False))
    assert freed is not None and freed.task.id == second


def test_a_step_gets_its_date_later(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    store, goals = SqliteTaskStore(path), SqliteGoalStore(path)
    step(store, "Primeiro treino", goal_id=goal(goals))

    assert "não tem data" in change(store, task_id=1, status="active")
    dated = change(store, task_id=1, rule="once 2026-12-30 07:00")

    assert "#1 [ativa] Primeiro treino" in dated and "próxima em 30/12 07:00" in dated


def test_the_briefing_does_not_repeat_undated_steps(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    step(SqliteTaskStore(path), "Comprar tênis", goal_id=goal(SqliteGoalStore(path)))
    sources = GatewaySleepSources(path, UTC, SqliteCuratedMemory(path))

    assert asyncio.run(sources.tasks(NOW)) == "nada"
