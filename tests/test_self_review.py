"""Autoavaliação semanal: métricas dos traces, propostas, nova medição e decisão."""

import asyncio
import json
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from neoson_core.engine.conversation import RunResult, RunStatus, UserMessage
from neoson_core.engine.echo import EchoEngine
from neoson_core.engine.self_review import parse_proposals, verdict
from neoson_core.engine.sleep import SleepCycle
from neoson_core.infrastructure.db import connect
from neoson_core.infrastructure.outbox import iso
from neoson_core.memory.self_review import SqliteSelfReview, week_metrics
from neoson_core.memory.sleep import SqliteSleepSteps
from neoson_gateway.app import create_app
from neoson_gateway.queries import QueryConfig

MONDAY = datetime(2026, 12, 28, 3, 10, tzinfo=UTC)
AUTH = {"Authorization": "Bearer t"}


def seed(path: Path, at: datetime, *, failed: bool = False, tool: str = "ok") -> None:
    """Uma execução com uma chamada de `web_fetch`, gravada em `at`."""
    SqliteSelfReview(path, UTC)  # aplica as migrações
    run, session = str(uuid4()), str(uuid4())
    with closing(connect(path)) as c, c:
        c.execute(
            "INSERT INTO sessions (id, channel, created_at, updated_at)"
            " VALUES (?, 'whatsapp', ?, ?)",
            (session, iso(at), iso(at)),
        )
        c.execute(
            "INSERT INTO runs (id, session_id, status, started_at, ended_at,"
            " error_code) VALUES (?, ?, ?, ?, ?, ?)",
            (
                run,
                session,
                "failed" if failed else "completed",
                iso(at),
                iso(at + timedelta(seconds=2)),
                "tool_error" if failed else None,
            ),
        )
        c.execute(
            "INSERT INTO run_spans (run_id, seq, kind, name, status, started_at,"
            " duration_ms) VALUES (?, 0, 'tool_call', 'web_fetch', ?, ?, 100)",
            (run, tool, iso(at)),
        )


def answer(*proposals: dict[str, str]) -> str:
    return "```json\n" + json.dumps({"proposals": list(proposals)}) + "\n```"


FETCH = {
    "kind": "prompt",
    "title": "Pedir só páginas em https",
    "evidence": "web_fetch falhou em 2 de 4",
    "metric": "tool_failure_rate:web_fetch",
    "direction": "down",
}


class Engine:
    def __init__(self, answers: list[str]) -> None:
        self.answers = answers
        self.prompts: list[str] = []

    async def run(self, message: UserMessage) -> RunResult:
        self.prompts.append(message.text)
        return RunResult(uuid4(), self.answers.pop(0), RunStatus.COMPLETED)


class Notes:
    async def create(self, *_, **__):  # type: ignore[no-untyped-def]
        return None


class Fits:
    async def fits(self, now: datetime) -> bool:
        return True


def cycle(path: Path, engine: Engine, at: datetime) -> SleepCycle:
    return SleepCycle(
        SqliteSleepSteps(path),
        Sources(),
        engine,
        Notes(),  # type: ignore[arg-type]
        lambda: at,
        Fits(),
        worst_usd=0.01,
        review=SqliteSelfReview(path, UTC),
    )


class Sources:
    async def memory(self, now: datetime) -> str:
        return "Fatos guardados:\n(nenhum)"

    async def tasks(self, now: datetime) -> str:
        return "nada"

    async def inbox(self) -> str | None:
        return None

    async def today(self, now: datetime) -> str:
        return "Hoje: segunda-feira."


def night(sleep: SleepCycle) -> list[str | None]:
    return [asyncio.run(sleep.tick()) for _ in range(7)]


def test_proposals_must_be_valid_json_tied_to_a_measured_metric() -> None:
    metrics = {"failure_rate": 4.0, "tool_failure_rate:web_fetch": 50.0}
    text = answer(
        FETCH,
        {**FETCH, "title": "Repetida", "kind": "config"},  # mesma métrica
        {**FETCH, "metric": "inventada"},
        {**FETCH, "kind": "code", "metric": "failure_rate"},
        {**FETCH, "metric": "failure_rate", "title": "  Menos   falhas  "},
    )

    drafts = parse_proposals(text, metrics)

    assert [(d.metric, d.title) for d in drafts] == [
        ("tool_failure_rate:web_fetch", "Pedir só páginas em https"),
        ("failure_rate", "Menos falhas"),
    ]
    assert parse_proposals("não é JSON", metrics) == []
    assert parse_proposals('{"proposals": "x"}', metrics) == []
    assert verdict(50, 10, "down") == "melhorou" and verdict(5, 9, "down") == "piorou"


def test_week_metrics_count_only_the_seven_days_before(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    for day in (1, 2, 3):
        seed(path, MONDAY - timedelta(days=day))
    seed(path, MONDAY - timedelta(days=4), failed=True, tool="error")
    seed(path, MONDAY - timedelta(days=9), failed=True, tool="error")  # semana anterior
    seed(path, MONDAY + timedelta(minutes=5))  # hoje fica de fora

    metrics = week_metrics(path, MONDAY.date(), UTC)

    assert metrics["runs"] == 4 and metrics["failure_rate"] == 25.0
    assert metrics["errors:tool_error"] == 1
    assert metrics["tool_failure_rate:web_fetch"] == 25.0
    assert metrics["reply_p95_ms"] == 2000
    assert "not_useful_share" not in metrics  # sem feedback na semana


def test_images_and_replaced_skill_versions_stay_out_of_the_numbers(
    tmp_path: Path,
) -> None:
    path = tmp_path / "neoson.db"
    for day in range(1, 7):
        seed(path, MONDAY - timedelta(days=day))
    with closing(connect(path)) as c, c:
        runs = [r[0] for r in c.execute("SELECT id FROM runs ORDER BY started_at")]
        c.execute("UPDATE runs SET ended_at = ? WHERE id = ?", (iso(MONDAY), runs[0]))
        c.execute(
            "UPDATE run_spans SET name = 'photo_studio' WHERE run_id = ?", (runs[0],)
        )
        for version, status in (("1.0.0", "approved"), ("1.1.0", "active")):
            c.execute(
                "INSERT INTO skills (id, version, checksum, files_json,"
                " status, approved_at) VALUES ('pesquisa', ?, 'x', '{}', ?, ?)",
                (version, status, iso(MONDAY)),
            )
        for n, run in enumerate(runs):
            old = n < 3
            c.execute(
                "INSERT INTO skill_executions (run_id, skill_id, skill_version,"
                " outcome) VALUES (?, 'pesquisa', ?, ?)",
                (run, "1.0.0" if old else "1.1.0", "failed" if old else "completed"),
            )

    metrics = week_metrics(path, MONDAY.date(), UTC)

    assert metrics["runs"] == 6 and metrics["reply_p95_ms"] == 2000
    assert metrics["skill_failure_rate:pesquisa"] == 0


def test_monday_report_saves_proposals_and_the_next_week_measures_them(
    tmp_path: Path,
) -> None:
    path = tmp_path / "neoson.db"
    for day in (1, 2):
        seed(path, MONDAY - timedelta(days=day), failed=True, tool="error")
    for day in (3, 4):
        seed(path, MONDAY - timedelta(days=day))
    engine = Engine(["nada", answer(FETCH), "Bom dia."])

    assert night(cycle(path, engine, MONDAY)) == [
        "episodes",
        "memory",
        "tasks",
        "inbox",
        "review",
        "briefing",
        None,
    ]

    review = engine.prompts[1]
    assert "tool_failure_rate:web_fetch = 50%" in review
    assert "Conversa" not in review and "Fatos" not in review  # só números
    assert "Autoavaliação da semana:\n" in engine.prompts[-1]
    (proposal,) = asyncio.run(SqliteSelfReview(path, UTC).proposals())
    assert proposal.baseline == 50.0 and proposal.status == "pending"

    # A semana seguinte sem falhas: a proposta é medida de novo.
    later = MONDAY + timedelta(days=7)
    for day in (1, 2, 3):
        seed(path, later - timedelta(days=day))
    engine = Engine(["nada", answer(), "Bom dia."])
    night(cycle(path, engine, later))

    assert "50% → 0% (melhorou)" in engine.prompts[1]
    report = asyncio.run(SqliteSelfReview(path, UTC).latest_report())
    assert report is not None and report[0] == later.date()
    assert "Nenhuma proposta nova." in report[1] and "(melhorou)" in report[1]


def test_other_days_skip_the_review_without_the_model(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    engine = Engine(["nada", "Bom dia."])

    night(cycle(path, engine, MONDAY + timedelta(days=1)))

    assert not any("autoavaliação semanal" in p for p in engine.prompts)
    assert asyncio.run(SqliteSelfReview(path, UTC).latest_report()) is None


def test_a_retried_review_does_not_duplicate_proposals(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    seed(path, MONDAY - timedelta(days=1), failed=True, tool="error")
    for day in (2, 3):
        seed(path, MONDAY - timedelta(days=day))
    review = SqliteSelfReview(path, UTC)

    for _ in range(2):
        asyncio.run(review.save(answer(FETCH), uuid4(), MONDAY))

    assert len(asyncio.run(review.proposals())) == 1


def test_the_panel_shows_the_report_and_takes_one_decision(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    for day in (1, 2):
        seed(path, MONDAY - timedelta(days=day), failed=True, tool="error")
    seed(path, MONDAY - timedelta(days=3))
    night(cycle(path, Engine(["nada", answer(FETCH), "Bom dia."]), MONDAY))
    api = TestClient(create_app(EchoEngine(), "t", queries=QueryConfig(path, UTC)))

    board = api.get("/api/v1/self-review", headers=AUTH).json()
    assert board["report_day"] == "2026-12-28" and "#1" in board["report"]
    (item,) = board["proposals"]
    assert item["metric"] == "tool_failure_rate:web_fetch" and item["latest"] is None

    url = f"/api/v1/self-review/proposals/{item['id']}/decision"
    assert api.post(url, json={"accept": True}, headers=AUTH).status_code == 204
    assert api.post(url, json={"accept": False}, headers=AUTH).status_code == 409
    after = api.get("/api/v1/self-review", headers=AUTH).json()["proposals"][0]
    assert after["status"] == "accepted" and after["decided_at"]
    assert api.get("/api/v1/self-review").status_code == 401
