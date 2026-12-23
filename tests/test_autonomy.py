"""Autonomia por categoria, registro de decisões e feedback das iniciativas."""

import asyncio
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, time
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from neoson_core.engine import (
    AgentLoop,
    Budget,
    LLMResponse,
    PolicyEngine,
    RiskLevel,
    RunResult,
    RunStatus,
    ToolCall,
    ToolContext,
    ToolRejected,
    UserMessage,
)
from neoson_core.engine.actions import ActionService, action_context
from neoson_core.engine.autonomy import CATEGORY_TOOLS, notice
from neoson_core.engine.echo import EchoEngine
from neoson_core.engine.loop import CONFIRMED_WRITES, INTERNAL_WRITE_TOOLS
from neoson_core.engine.notifications import Quiet
from neoson_core.engine.tools import offered
from neoson_core.infrastructure.actions import SqliteActionStore
from neoson_core.infrastructure.db import connect
from neoson_core.memory.autonomy import SqliteAutonomy
from neoson_core.memory.curated import SqliteCuratedMemory
from neoson_core.memory.notifications import SqliteNotificationStore
from neoson_core.memory.session_store import SqliteConversationStore
from neoson_core.memory.tasks import SqliteTaskStore
from neoson_core.providers.fake import ScriptedProvider, call_tool, reply
from neoson_core.routing.rules import RulesRouter
from neoson_core.tools.decisions import DecisionRecord, InitiativeFeedback
from neoson_core.tools.memory_facts import MemorySave
from neoson_core.tools.registry import Tool, ToolOutput, ToolRegistry
from neoson_gateway.app import create_app
from neoson_gateway.queries import QueryConfig

OWNER = "http-owner"
NOW = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
SAVE = call_tool("memory_save", {"content": "Gosta de café sem açúcar"}, "s1")
AUTH = {"Authorization": "Bearer t"}


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FakePage(Tool[NoArguments]):
    name = "web_fetch"
    description = "Página de teste."
    risk = RiskLevel.READ
    arguments = NoArguments

    async def run(self, arguments: NoArguments, context: ToolContext) -> ToolOutput:
        return ToolOutput(summary="Texto de uma página.")


class FakeSend(Tool[NoArguments]):
    name = "email_send"
    description = "Escrita externa de teste."
    risk = RiskLevel.SENSITIVE_WRITE
    arguments = NoArguments

    async def run(self, arguments: NoArguments, context: ToolContext) -> ToolOutput:
        return ToolOutput(summary="Enviado.")


def setup(
    tmp_path: Path, script: list[LLMResponse]
) -> tuple[AgentLoop, SqliteCuratedMemory, SqliteAutonomy, ActionService]:
    path = tmp_path / "neoson.db"
    memory = SqliteCuratedMemory(path)
    autonomy = SqliteAutonomy(path)
    catalog = ToolRegistry(
        [FakePage(), FakeSend(), MemorySave(memory), DecisionRecord(autonomy)]
    )
    loop = AgentLoop(
        ScriptedProvider(script),
        RulesRouter("balanced"),
        Budget(4, 5),
        tools=catalog,
        store=SqliteConversationStore(path),
        memory=memory,
        approval_runtime="runtime-v1",
        autonomy=autonomy,
    )
    service = ActionService(
        SqliteActionStore(path),
        catalog,
        PolicyEngine(),
        action_context("runtime-v1", PolicyEngine(), catalog),
        5,
    )
    return loop, memory, autonomy, service


def turn(
    loop: AgentLoop,
    text: str,
    session: UUID | None = None,
    channel: str = "http",
    on_text: Callable[[str], None] | None = None,
) -> RunResult:
    return asyncio.run(
        loop.run(UserMessage(text, session, channel, OWNER, on_text=on_text))
    )


# --- política ---


def test_every_internal_write_has_a_category_and_external_writes_have_none() -> None:
    internal = INTERNAL_WRITE_TOOLS - {"initiative_feedback"}
    assert set(CATEGORY_TOOLS) == internal
    assert CONFIRMED_WRITES <= set(CATEGORY_TOOLS)
    for external in ("calendar_create", "calendar_update", "calendar_delete"):
        assert external not in CATEGORY_TOOLS


def test_silent_is_the_default_and_saves_without_a_notice(tmp_path: Path) -> None:
    loop, memory, _, _ = setup(tmp_path, [SAVE, reply("Anotado.")])

    result = turn(loop, "Lembra que gosto de café sem açúcar")

    assert result.status is RunStatus.COMPLETED and result.text == "Anotado."
    assert len(asyncio.run(memory.active(10))) == 1


def test_notify_saves_and_appends_a_fixed_notice_also_to_the_stream(
    tmp_path: Path,
) -> None:
    loop, memory, autonomy, _ = setup(tmp_path, [SAVE, reply("Anotado.")])
    asyncio.run(autonomy.set_level("memory", "notify"))
    streamed: list[str] = []

    result = turn(loop, "Lembra do café", on_text=streamed.append)

    told = notice(["memory"])
    assert told == "Aviso: alterei a memória sem perguntar."
    assert result.text == f"Anotado.\n\n{told}"
    assert told + "\n" in streamed
    assert len(asyncio.run(memory.active(10))) == 1


def test_ask_waits_for_the_owner_and_the_approval_executes(tmp_path: Path) -> None:
    loop, memory, autonomy, service = setup(tmp_path, [SAVE])
    asyncio.run(autonomy.set_level("memory", "ask"))

    result = turn(loop, "Lembra do café")

    assert result.status is RunStatus.NEEDS_APPROVAL
    assert asyncio.run(memory.active(10)) == []
    (view,) = service.store.for_run(result.run_id, OWNER)
    service.store.decide(view.action.id, OWNER, True)
    assert asyncio.run(service.resume(view.action.id, OWNER)).state == "completed"
    assert len(asyncio.run(memory.active(10))) == 1


def test_levels_never_loosen_external_writes_or_outside_content(tmp_path: Path) -> None:
    loop, memory, autonomy, _ = setup(
        tmp_path,
        [
            call_tool("email_send", {}, "e1"),
            call_tool("web_fetch", {}, "w1"),
            reply("Li."),
            SAVE,
        ],
    )
    for category in ("memory", "profile", "tasks", "documents", "game"):
        asyncio.run(autonomy.set_level(category, "silent"))

    assert turn(loop, "Mande o e-mail").status is RunStatus.NEEDS_APPROVAL
    read = turn(loop, "Leia a página")
    # Histórico com conteúdo de fora: gravar volta a pedir o sim, mesmo em silencioso.
    assert turn(loop, "ok", read.session_id).status is RunStatus.NEEDS_APPROVAL
    assert asyncio.run(memory.active(10)) == []


def test_a_background_task_still_never_writes_memory(tmp_path: Path) -> None:
    loop, memory, autonomy, _ = setup(tmp_path, [SAVE, reply("Feito.")])
    asyncio.run(autonomy.set_level("memory", "notify"))

    result = turn(loop, "Rotina", channel="task")

    assert asyncio.run(memory.active(10)) == []
    assert "Aviso:" not in result.text


def test_a_decision_is_recorded_and_not_offered_on_voice(tmp_path: Path) -> None:
    decision = call_tool(
        "decision_record",
        {
            "title": "Adiar o resumo para depois da reunião",
            "alternatives": [
                {
                    "option": "Mandar agora",
                    "risk": "low",
                    "cost": "low",
                    "benefit": "medium",
                    "reversible": False,
                },
                {
                    "option": "Mandar às 11h",
                    "risk": "low",
                    "cost": "low",
                    "benefit": "high",
                    "reversible": True,
                },
            ],
            "chosen": 2,
            "urgency": "normal",
            "confidence": 0.8,
            "reason": "O dono está em reunião.",
        },
        "d1",
    )
    loop, _, autonomy, _ = setup(tmp_path, [decision, reply("Ok.")])

    turn(loop, "Rotina", channel="task")

    (recorded,) = asyncio.run(autonomy.decisions())
    assert recorded.chosen == 1 and recorded.channel == "task"
    assert recorded.alternatives[1].option == "Mandar às 11h"
    assert not offered("decision_record", "voice")
    assert offered("decision_record", "whatsapp")


def test_a_decision_must_choose_an_existing_alternative(tmp_path: Path) -> None:
    autonomy = SqliteAutonomy(tmp_path / "neoson.db")
    registry = ToolRegistry([DecisionRecord(autonomy)])
    bad = ToolCall(
        "d1",
        "decision_record",
        {
            "title": "Algo",
            "alternatives": [
                {
                    "option": f"Opção {n}",
                    "risk": "low",
                    "cost": "low",
                    "benefit": "low",
                    "reversible": True,
                }
                for n in (1, 2)
            ],
            "chosen": 3,
            "urgency": "low",
            "confidence": 0.5,
        },
    )
    with pytest.raises(ToolRejected):
        registry.check(bad)


# --- feedback ---


def delivered(path: Path, session: UUID | None) -> tuple[UUID, UUID]:
    store = SqliteNotificationStore(path, UTC, Quiet(time(0), time(0)), 8)
    note = asyncio.run(store.create("whatsapp", "Resumo da manhã", "normal", NOW))
    assert note is not None
    acked = asyncio.run(store.ack(note.id, session))
    assert acked is not None
    return note.id, acked


def test_feedback_goes_to_the_last_notice_of_this_conversation(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    autonomy = SqliteAutonomy(path)
    tool = InitiativeFeedback(autonomy, lambda: datetime.now(UTC))
    note_id, session = delivered(path, None)
    arguments = tool.arguments(useful=False, note="  longo   demais ")

    other = asyncio.run(tool.run(arguments, ToolContext(uuid4(), uuid4())))
    done = asyncio.run(tool.run(arguments, ToolContext(uuid4(), session)))

    assert other.summary == "Não achei aviso recente nesta conversa."
    assert done.summary == "Feedback do último aviso guardado."
    with closing(connect(path)) as c:
        row = c.execute(
            "SELECT feedback, feedback_note FROM notifications WHERE id = ?",
            (str(note_id),),
        ).fetchone()
    assert tuple(row) == ("not_useful", "longo demais")


def test_feedback_is_locked_after_outside_content_in_the_same_run() -> None:
    assert "initiative_feedback" in INTERNAL_WRITE_TOOLS
    # O aviso entregue fica no histórico como conteúdo de fora: confirmar o feedback
    # depois dele pediria aprovação a cada "foi útil".
    assert "initiative_feedback" not in CONFIRMED_WRITES


# --- painel ---


def test_the_panel_sets_levels_lists_decisions_and_takes_feedback(
    tmp_path: Path,
) -> None:
    path = tmp_path / "neoson.db"
    autonomy = SqliteAutonomy(path)
    session = asyncio.run(SqliteConversationStore(path).create_session("whatsapp"))
    asyncio.run(
        DecisionRecord(autonomy).run(
            DecisionRecord.arguments.model_validate(
                {
                    "title": "Criar lembrete do remédio",
                    "alternatives": [
                        {
                            "option": "Criar",
                            "risk": "low",
                            "cost": "low",
                            "benefit": "high",
                            "reversible": True,
                        },
                        {
                            "option": "Perguntar antes",
                            "risk": "low",
                            "cost": "low",
                            "benefit": "medium",
                            "reversible": True,
                        },
                    ],
                    "chosen": 1,
                    "urgency": "high",
                    "confidence": 0.9,
                }
            ),
            ToolContext(uuid4(), session),
        )
    )
    note_id, _ = delivered(path, None)
    api = TestClient(
        create_app(
            EchoEngine(),
            "t",
            queries=QueryConfig(path, UTC),
            tasks=SqliteTaskStore(path),
        )
    )

    board = api.get("/api/v1/autonomy", headers=AUTH).json()
    assert {item["level"] for item in board["levels"]} == {"silent"}
    (decision,) = board["decisions"]
    assert decision["channel"] == "whatsapp" and decision["chosen"] == 0

    changed = api.put("/api/v1/autonomy/profile", json={"level": "ask"}, headers=AUTH)
    assert {"category": "profile", "level": "ask"} in changed.json()["levels"]
    assert asyncio.run(autonomy.levels()) == {"profile": "ask"}
    assert (
        api.put("/api/v1/autonomy/email", json={"level": "silent"}, headers=AUTH)
    ).status_code == 422

    rated = api.post(
        f"/api/v1/decisions/{decision['id']}/feedback",
        json={"useful": True},
        headers=AUTH,
    )
    assert rated.status_code == 204
    after = api.get("/api/v1/autonomy", headers=AUTH).json()["decisions"][0]
    assert after["feedback"] == "useful"
    assert (
        api.post("/api/v1/decisions/99/feedback", json={"useful": True}, headers=AUTH)
    ).status_code == 404
    assert (
        api.post(
            f"/api/v1/notifications/{note_id}/feedback",
            json={"useful": False},
            headers=AUTH,
        )
    ).status_code == 204
    notes = api.get("/api/v1/notifications", headers=AUTH).json()["items"]
    assert notes[0]["feedback"] == "not_useful"
    assert api.get("/api/v1/autonomy").status_code == 401


def test_undelivered_notices_cannot_be_rated(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    store = SqliteNotificationStore(path, UTC, Quiet(time(0), time(0)), 8)
    note = asyncio.run(store.create("whatsapp", "Lembrete", "high", NOW))
    assert note is not None

    rated = asyncio.run(SqliteAutonomy(path).rate_notification(note.id, "useful", None))

    assert rated is False
