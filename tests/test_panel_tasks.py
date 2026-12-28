"""Quadro de tarefas e histórico de notificações do painel."""

import asyncio
from datetime import UTC, datetime, time, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from neoson_core.engine.echo import EchoEngine
from neoson_core.engine.goals import Goal
from neoson_core.engine.notifications import Quiet
from neoson_core.memory.goals import SqliteGoalStore
from neoson_core.memory.notifications import SqliteNotificationStore
from neoson_core.memory.tasks import SqliteTaskStore
from neoson_core.tools.tasks import CreateArguments, create_task
from neoson_gateway.app import create_app
from neoson_gateway.queries import QueryConfig

TOKEN = "token-de-teste"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def client(tmp_path: Path) -> tuple[TestClient, Path]:
    db = tmp_path / "neoson.db"
    app = create_app(
        EchoEngine(), TOKEN, queries=QueryConfig(db, UTC), tasks=SqliteTaskStore(db)
    )
    return TestClient(app), db


def board(api: TestClient) -> list[dict[str, Any]]:
    response = api.get("/api/v1/tasks", headers=AUTH)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return list(response.json()["items"])


def create(api: TestClient, **body: Any) -> Any:
    return api.post("/api/v1/tasks", json=body, headers=AUTH)


def status(api: TestClient, task_id: int, value: str) -> Any:
    return api.post(
        f"/api/v1/tasks/{task_id}/status", json={"status": value}, headers=AUTH
    )


def test_routes_need_the_owner_token(tmp_path: Path) -> None:
    api, _ = client(tmp_path)
    assert api.get("/api/v1/tasks").status_code == 401
    assert (
        api.post("/api/v1/tasks", json={"title": "x", "rule": "y"}).status_code == 401
    )
    assert (
        api.post("/api/v1/tasks/1/status", json={"status": "paused"}).status_code == 401
    )
    assert api.get("/api/v1/notifications").status_code == 401


def test_board_creates_pauses_resumes_and_cancels(tmp_path: Path) -> None:
    api, _ = client(tmp_path)
    assert board(api) == []
    made = create(api, title="  Beber   água ", rule="daily 08:00", priority="high")
    assert made.status_code == 201
    [water] = made.json()["items"]
    assert water["title"] == "Beber água" and water["schedule"] == "todo dia às 08:00"
    assert water["status"] == "active" and water["kind"] == "reminder"
    assert datetime.fromisoformat(water["next_run_at"]) > datetime.now(UTC)
    both = create(
        api,
        title="Resumo das notícias",
        rule="weekly mon,thu 07:30",
        kind="agent",
        expected_result="Cinco manchetes",
    ).json()["items"]
    runs = [t["next_run_at"] for t in both]
    assert len(both) == 2 and runs == sorted(runs)
    news = next(t for t in both if t["kind"] == "agent")
    assert news["schedule"] == "toda seg e qui às 07:30"
    assert news["expected_result"] == "Cinco manchetes"

    paused = status(api, water["id"], "paused").json()["items"]
    assert paused[-1]["id"] == water["id"] and paused[-1]["status"] == "paused"
    resumed = {t["id"]: t for t in status(api, water["id"], "active").json()["items"]}
    assert resumed[water["id"]]["status"] == "active"
    assert resumed[water["id"]]["next_run_at"] is not None

    cancelled = status(api, water["id"], "cancelled").json()["items"]
    assert [t["status"] for t in cancelled] == ["active", "cancelled"]
    assert cancelled[-1]["next_run_at"] is None
    again = status(api, water["id"], "cancelled")
    assert (
        again.status_code == 404 and "Não há tarefa aberta" in again.json()["message"]
    )
    assert status(api, water["id"], "active").status_code == 404
    assert status(api, 0, "paused").status_code == 422


def test_the_owner_finishes_an_undated_goal_step(tmp_path: Path) -> None:
    api, db = client(tmp_path)
    asyncio.run(SqliteGoalStore(db).create(Goal(0, "Correr 10 km", "medium")))
    step = CreateArguments(title="Comprar tênis", goal_id=1)
    asyncio.run(create_task(SqliteTaskStore(db), datetime.now(UTC), step))
    [item] = board(api)
    assert (item["schedule"], item["next_run_at"]) == ("sem data", None)

    finished = status(api, item["id"], "done")

    assert finished.status_code == 200
    assert finished.json()["items"][0]["status"] == "done"


def test_invalid_requests_say_why_and_change_nothing(tmp_path: Path) -> None:
    api, _ = client(tmp_path)
    wrong = create(api, title="Ligar", rule="amanhã às 15h")
    assert wrong.status_code == 422 and "Regra inválida" in wrong.json()["message"]
    past = create(api, title="Ligar", rule="once 2020-01-01 08:00")
    assert past.status_code == 422 and "já passou" in past.json()["message"]
    blank = create(api, title="    ", rule="daily 08:00")
    assert blank.status_code == 422 and "Escreva" in blank.json()["message"]
    extra = create(api, title="Ligar", rule="daily 08:00", owner="outro")
    assert extra.status_code == 422
    assert status(api, 1, "feita").status_code == 422
    assert board(api) == []


def test_notification_history_shows_each_state_newest_first(tmp_path: Path) -> None:
    api, db = client(tmp_path)
    notes = SqliteNotificationStore(db, UTC, Quiet(time(7, 0), time(7, 0)), 10)
    now = datetime.now(UTC)

    async def fill() -> None:
        await notes.create("whatsapp", "Entregue", "high", now - timedelta(minutes=2))
        [sent] = await notes.claim("whatsapp", now)
        await notes.ack(sent.id, None)
        await notes.create("whatsapp", "Enviando", "normal", now - timedelta(minutes=1))
        await notes.claim("whatsapp", now)
        await notes.create("whatsapp", "Na fila", "low", now - timedelta(minutes=1))
        await notes.create("whatsapp", "Agendada", "normal", now + timedelta(hours=1))

    asyncio.run(fill())
    response = api.get("/api/v1/notifications", headers=AUTH)
    assert response.status_code == 200
    items = response.json()["items"]
    assert [(n["text"], n["state"]) for n in items] == [
        ("Agendada", "scheduled"),
        ("Na fila", "queued"),
        ("Enviando", "sending"),
        ("Entregue", "delivered"),
    ]
    assert items[-1]["acked_at"] is not None and items[0]["acked_at"] is None
    one = api.get("/api/v1/notifications?limit=1", headers=AUTH).json()["items"]
    assert [n["text"] for n in one] == ["Agendada"]
    assert api.get("/api/v1/notifications?limit=0", headers=AUTH).status_code == 422


def test_panel_has_the_tasks_tab_with_a_guarded_cancel() -> None:
    folder = files("neoson_gateway") / "panel"
    page = (folder / "index.html").read_text(encoding="utf-8")
    script = (folder / "panel.js").read_text(encoding="utf-8")
    assert 'data-tab="tasks"' in page and 'id="task-form"' in page
    assert 'id="notification-list"' in page
    assert "Confirmar cancelamento" in script and "/notifications?limit=" in script
