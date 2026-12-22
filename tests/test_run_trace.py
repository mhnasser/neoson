"""Trace por passo: o que cada execução fez, sem argumentos nem textos privados."""

import asyncio
import json
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from neoson_core.engine import (
    AgentLoop,
    Budget,
    LLMError,
    LLMResponse,
    RunStatus,
    UserMessage,
)
from neoson_core.engine.loop import _recall_detail
from neoson_core.engine.tools import RiskLevel, ToolContext
from neoson_core.infrastructure.config_changes import record_config_change
from neoson_core.infrastructure.db import connect
from neoson_core.memory.curated import SqliteCuratedMemory
from neoson_core.memory.session_store import SqliteConversationStore
from neoson_core.providers.fake import ScriptedProvider, call_tool, reply
from neoson_core.routing.rules import RulesRouter
from neoson_core.tools.registry import Tool, ToolOutput, ToolRegistry

PRIVATE = "argumento-privado-123"


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str


class Lookup(Tool[Arguments]):
    name = "lookup"
    description = "Consulta de teste."
    risk = RiskLevel.READ
    arguments = Arguments

    async def run(self, arguments: Arguments, context: ToolContext) -> ToolOutput:
        return ToolOutput("Consulta feita.")


class Forbidden(Lookup):
    name = "forbidden_tool"
    risk = RiskLevel.FORBIDDEN


class Write(Lookup):
    name = "write"
    risk = RiskLevel.SENSITIVE_WRITE


def engine(
    path: Path,
    script: list[LLMResponse | LLMError],
    *,
    steps: int = 3,
    memory: SqliteCuratedMemory | None = None,
) -> AgentLoop:
    return AgentLoop(
        ScriptedProvider(script),
        RulesRouter("balanced"),
        Budget(steps, 5),
        tools=ToolRegistry([Lookup(), Forbidden(), Write()]),
        store=SqliteConversationStore(path),
        memory=memory,
        approval_runtime="runtime-v1",
    )


def run(agent: AgentLoop, principal: str | None = None) -> tuple[RunStatus, UUID]:
    result = asyncio.run(agent.run(UserMessage("Pedido", principal=principal)))
    return result.status, result.run_id


def spans(path: Path, run_id: UUID) -> list[dict[str, Any]]:
    with closing(connect(path)) as connection:
        return [
            dict(row)
            for row in connection.execute(
                "SELECT kind, name, status, tokens, error_code, detail"
                " FROM run_spans WHERE run_id = ? ORDER BY seq",
                (str(run_id),),
            )
        ]


def error_code(path: Path, run_id: UUID) -> str | None:
    with closing(connect(path)) as connection:
        row = connection.execute(
            "SELECT error_code FROM runs WHERE id = ?", (str(run_id),)
        ).fetchone()
    return None if row is None else row[0]


def test_trace_has_route_recall_model_and_tool_steps_in_order(tmp_path: Path) -> None:
    path = tmp_path / "trace.db"
    memory = SqliteCuratedMemory(path)
    fact = asyncio.run(memory.save("user", "Prefere respostas curtas", None, None))
    agent = engine(
        path,
        [call_tool("lookup", {"text": PRIVATE}), reply("Pronto.")],
        memory=memory,
    )

    status, run_id = run(agent)

    trace = spans(path, run_id)
    assert status is RunStatus.COMPLETED and error_code(path, run_id) is None
    assert [(s["kind"], s["name"], s["status"]) for s in trace] == [
        ("route", "rules-v1", "ok"),
        ("recall", "curated_memory", "ok"),
        ("recall", "related_memory", "ok"),
        ("model_call", "fake-model", "ok"),
        ("tool_call", "lookup", "ok"),
        ("model_call", "fake-model", "ok"),
    ]
    assert "intent=" in trace[0]["detail"] and "rationale=" in trace[0]["detail"]
    assert trace[1]["detail"] == f"fatos: #{fact.id}"
    assert trace[2]["detail"] == "fatos: nenhum"  # o único fato já foi no início
    assert trace[3]["tokens"] == 15
    assert PRIVATE not in json.dumps(trace)


def test_denied_and_invalid_calls_are_traced(tmp_path: Path) -> None:
    path = tmp_path / "trace.db"
    agent = engine(
        path,
        [
            call_tool("forbidden_tool", {"text": "x"}),
            call_tool("lookup", {"wrong": 1}, call_id="call-2"),
            reply("Feito."),
        ],
    )

    _, run_id = run(agent)

    tools = [(s["name"], s["status"]) for s in spans(path, run_id)]
    assert ("forbidden_tool", "denied") in tools
    assert ("lookup", "rejected") in tools


def test_pending_approval_is_traced_without_arguments(tmp_path: Path) -> None:
    path = tmp_path / "trace.db"
    agent = engine(path, [call_tool("write", {"text": PRIVATE})])

    status, run_id = run(agent, principal="http-owner")

    trace = spans(path, run_id)
    assert status is RunStatus.NEEDS_APPROVAL
    assert (trace[-1]["kind"], trace[-1]["name"], trace[-1]["status"]) == (
        "approval",
        "write",
        "pending",
    )
    assert PRIVATE not in json.dumps(trace)


def test_stopped_run_keeps_tool_calls_in_the_trace(tmp_path: Path) -> None:
    path = tmp_path / "trace.db"
    agent = engine(
        path,
        [
            call_tool("lookup", {"text": "a"}),
            call_tool("lookup", {"text": "b"}, call_id="call-2"),
        ],
        steps=2,
    )

    status, run_id = run(agent)

    assert status is RunStatus.FAILED and error_code(path, run_id) == "max_steps"
    # O histórico só guarda pedido e resposta; o trace mantém as chamadas.
    assert [s["name"] for s in spans(path, run_id) if s["kind"] == "tool_call"] == [
        "lookup",
        "lookup",
    ]


def test_model_error_code_is_stored_without_provider_text(tmp_path: Path) -> None:
    path = tmp_path / "trace.db"
    agent = engine(path, [LLMError("detalhe interno do fornecedor", retryable=True)])

    status, run_id = run(agent)

    trace = spans(path, run_id)
    assert status is RunStatus.FAILED and error_code(path, run_id) == "llm_error"
    assert (trace[-1]["kind"], trace[-1]["status"], trace[-1]["error_code"]) == (
        "model_call",
        "error",
        "retryable",
    )
    with closing(connect(path)) as connection:
        stored = [
            dict(row)
            for table in ("runs", "run_spans")
            for row in connection.execute(f"SELECT * FROM {table}")  # noqa: S608
        ]
    assert "detalhe interno" not in json.dumps(stored)


def test_memory_search_detail_has_counts_and_ids_only() -> None:
    detail = _recall_detail(
        {
            "hits": [{"snippet": PRIVATE}, {"snippet": PRIVATE}],
            "facts": [{"id": 7, "subject": {"name": PRIVATE}}],
            "documents": [{"source_id": "doc-1", "snippet": PRIVATE}, {"x": 1}],
        }
    )
    assert detail == "conversas: 2; fatos: #7; documentos: #doc-1"


def test_config_changes_record_only_changed_key_names(tmp_path: Path) -> None:
    db = tmp_path / "config.db"
    assert record_config_change(db, "h1", {"binding": "d1", "prices": "d2"}) == [
        "binding",
        "prices",
    ]
    assert record_config_change(db, "h1", {"binding": "d1", "prices": "d2"}) is None
    changed = record_config_change(
        db, "h2", {"binding": "d1", "prices": "d3", "weather": "d4"}
    )
    assert changed == ["prices", "weather"]
    with closing(connect(db)) as connection:
        rows = connection.execute(
            "SELECT runtime_hash, keys_json FROM config_changes ORDER BY id"
        ).fetchall()
    assert [(r[0], json.loads(r[1])) for r in rows] == [
        ("h1", ["binding", "prices"]),
        ("h2", ["prices", "weather"]),
    ]
