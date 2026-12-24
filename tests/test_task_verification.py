"""Verificação do resultado nas tarefas de fundo: aprova, refaz uma vez ou falha."""

import asyncio
import json
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from neoson_core.engine import (
    AgentLoop,
    Budget,
    RunResult,
    RunStatus,
    Usage,
    UserMessage,
)
from neoson_core.engine.loop import VERIFY_FAILED, VERIFY_SYSTEM
from neoson_core.engine.notifications import Quiet
from neoson_core.engine.task_clock import TaskClock
from neoson_core.engine.tasks import Task
from neoson_core.infrastructure.db import connect
from neoson_core.memory.background_budget import SqliteBackgroundBudget
from neoson_core.memory.notifications import SqliteNotificationStore
from neoson_core.memory.session_store import SqliteConversationStore
from neoson_core.memory.tasks import SqliteTaskStore
from neoson_core.providers.fake import ScriptedProvider, reply
from neoson_core.routing.rules import RulesRouter

EXPECTED = "três manchetes com a fonte de cada uma"


def verdict(ok: bool, reason: str = "") -> str:
    return json.dumps({"ok": ok, "reason": reason})


def run(
    tmp_path: Path, answers: list[str], *, channel: str = "task", expected: str | None
) -> tuple[ScriptedProvider, Path, RunResult]:
    provider = ScriptedProvider([reply(a, Usage(10, 5, 0)) for a in answers])
    db = tmp_path / "neoson.db"
    loop = AgentLoop(
        provider,
        RulesRouter("balanced"),
        Budget(6, 10),
        store=SqliteConversationStore(db),
    )
    result = asyncio.run(
        loop.run(UserMessage("Manchetes", channel=channel, expected_result=expected))
    )
    return provider, db, result


def spans(db: Path) -> list[tuple[str, str]]:
    with closing(connect(db)) as c:
        return [
            (r[0], r[1])
            for r in c.execute(
                "SELECT kind, status FROM run_spans WHERE kind = 'verify' ORDER BY seq"
            )
        ]


def test_an_approved_result_completes_and_costs_the_check(tmp_path: Path) -> None:
    provider, db, result = run(
        tmp_path, ["1. A (fonte X)...", verdict(True)], expected=EXPECTED
    )

    assert result.status is RunStatus.COMPLETED
    assert result.text == "1. A (fonte X)..."
    assert result.usage == Usage(20, 10, 0)
    check = provider.requests[1]
    assert check.messages[0].content == VERIFY_SYSTEM and check.tools == ()
    assert EXPECTED in check.messages[1].content
    assert spans(db) == [("verify", "ok")]


def test_one_rejection_is_redone_with_the_reason(tmp_path: Path) -> None:
    provider, db, result = run(
        tmp_path,
        [
            "1. A",
            verdict(False, "faltou a fonte."),
            "1. A (fonte X)",
            "```json\n" + verdict(True) + "\n```",
        ],
        expected=EXPECTED,
    )

    assert result.status is RunStatus.COMPLETED
    assert result.text == "1. A (fonte X)"
    retry = provider.requests[2].messages[-1]
    assert "faltou a fonte." in retry.content and retry.external
    assert spans(db) == [("verify", "rejected"), ("verify", "ok")]


def test_two_rejections_fail_the_run(tmp_path: Path) -> None:
    _, db, result = run(
        tmp_path,
        ["1. A", verdict(False, "faltou a fonte."), "1. A", "não é JSON"],
        expected=EXPECTED,
    )

    assert result.status is RunStatus.FAILED
    assert result.text == VERIFY_FAILED
    with closing(connect(db)) as c:
        (code,) = c.execute("SELECT error_code FROM runs").fetchone()
    assert code == "verify_failed"
    assert spans(db) == [("verify", "rejected"), ("verify", "rejected")]


def test_without_expected_result_or_outside_tasks_nothing_is_checked(
    tmp_path: Path,
) -> None:
    plain, _, _ = run(tmp_path, ["Pronto."], expected=None)
    talk, _, _ = run(tmp_path / "http", ["Pronto."], channel="http", expected=EXPECTED)

    assert len(plain.requests) == len(talk.requests) == 1


class Engine:
    def __init__(self, db: Path) -> None:
        self.db = db
        self.messages: list[UserMessage] = []

    async def run(self, message: UserMessage) -> RunResult:
        self.messages.append(message)
        loop = AgentLoop(
            ScriptedProvider([reply("Feito."), reply(verdict(True))]),
            RulesRouter("balanced"),
            Budget(6, 10),
            store=SqliteConversationStore(self.db),
        )
        return await loop.run(message)


def test_the_clock_sends_the_task_expected_result(tmp_path: Path) -> None:
    db = tmp_path / "neoson.db"
    zone = UTC
    now = datetime(2026, 12, 24, 9, 0, tzinfo=zone)
    tasks = SqliteTaskStore(db)
    engine = Engine(db)
    clock = TaskClock(
        tasks,
        SqliteNotificationStore(db, zone, Quiet(now.time(), now.time()), 10),
        lambda: now,
        lease_seconds=60,
        engine=engine,
        budget=SqliteBackgroundBudget(db, zone, 15.0, 0.01),
    )
    due = datetime(2026, 12, 24, 8, 0, tzinfo=zone)
    task = Task(
        0, "agent", "Manchetes", "once 2026-12-24 08:00", "active", "normal", due
    )
    asyncio.run(tasks.create(replace(task, expected_result=EXPECTED), None, None))

    asyncio.run(clock.tick())

    (message,) = engine.messages
    assert message.channel == "task" and message.expected_result == EXPECTED
