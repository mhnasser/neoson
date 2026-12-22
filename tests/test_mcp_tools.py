import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from neoson_core.engine import AgentLoop, Budget, RunStatus, ToolCall, UserMessage
from neoson_core.engine.loop import MEMORY_LOCKED
from neoson_core.engine.messages import ToolResultStatus
from neoson_core.engine.tools import (
    PolicyEngine,
    RiskLevel,
    ToolContext,
    ToolRejected,
    Verdict,
)
from neoson_core.memory.tasks import SqliteTaskStore
from neoson_core.providers.fake import ScriptedProvider, call_tool, reply
from neoson_core.routing.rules import RulesRouter
from neoson_core.tools.mcp_tools import MAX_OUTPUT_CHARS, load_servers, mcp_tools
from neoson_core.tools.registry import ToolRegistry
from neoson_core.tools.tasks import TaskCreate

SERVER = Path(__file__).parent / "fixtures/notes_mcp_server.py"
CONTEXT = ToolContext(run_id=uuid4(), session_id=uuid4())


def config(tmp_path: Path, **changes: Any) -> dict[str, Any]:
    server: dict[str, Any] = {
        "name": "notas",
        "command": [
            sys.executable,
            str(SERVER),
            "--state",
            str(tmp_path / "calls.json"),
        ],
        "server_name": "notas-mcp",
        "server_version": "1.0.0",
        "env": ["NOTES_TOKEN"],
        "tools": [
            {
                "name": "search",
                "description": "Busca nas notas do dono.",
                "risk": "read",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string", "maxLength": 200}},
                    "required": ["query"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "add_note",
                "description": "Cria uma nota.",
                "risk": "sensitive_write",
                "parameters": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                    "additionalProperties": False,
                },
            },
            {"name": "huge", "description": "Resposta grande.", "risk": "read"},
        ],
    }
    server.update(changes)
    return server


def tool_list(tmp_path: Path, **changes: Any) -> list[Any]:
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps([config(tmp_path, **changes)]), encoding="utf-8")
    return mcp_tools(load_servers(path))


def registry(tmp_path: Path, **changes: Any) -> ToolRegistry:
    return ToolRegistry(tool_list(tmp_path, **changes))


def calls(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "calls.json"
    if not path.exists():
        return []
    result: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    return result


def test_only_declared_tools_reach_the_model(tmp_path: Path) -> None:
    tools = registry(tmp_path)
    specs = {spec.name: spec for spec in tools.specs()}
    assert set(specs) == {"mcp_notas_search", "mcp_notas_add_note", "mcp_notas_huge"}
    # Descrição e esquema são os do dono, nunca os do servidor.
    assert specs["mcp_notas_search"].description == "Busca nas notas do dono."
    assert specs["mcp_notas_search"].parameters["required"] == ["query"]
    hidden = ToolCall(id="x", name="mcp_notas_secret_tool", arguments={})
    with pytest.raises(ToolRejected):
        tools.check(hidden)
    assert calls(tmp_path) == []


def test_read_tool_returns_the_server_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOTES_TOKEN", "token-das-notas")
    monkeypatch.setenv("OPENAI_API_KEY", "PRIVATE_KEY")
    monkeypatch.setenv("NEOSON_API_TOKEN", "PRIVATE_TOKEN")
    tools = registry(tmp_path)
    call = ToolCall(id="a", name="mcp_notas_search", arguments={"query": "dentista"})
    assert tools.check(call) is RiskLevel.READ
    result = asyncio.run(tools.execute(call, CONTEXT))
    assert result.status is ToolResultStatus.OK
    assert "Nota fictícia" in result.summary and "dentista" in result.summary
    (seen,) = calls(tmp_path)
    assert seen["payload"] == {"query": "dentista"}
    # Só a variável declarada chega ao servidor; os segredos do NeoSon, não.
    assert "NOTES_TOKEN" in seen["env"]
    assert not {"OPENAI_API_KEY", "NEOSON_API_TOKEN"} & set(seen["env"])


def test_write_tool_waits_for_approval(tmp_path: Path) -> None:
    tools = registry(tmp_path)
    call = ToolCall(
        id="b", name="mcp_notas_add_note", arguments={"text": "comprar pão"}
    )
    risk = tools.check(call)
    assert risk is RiskLevel.SENSITIVE_WRITE
    assert PolicyEngine().evaluate(call, risk) is Verdict.REQUIRE_APPROVAL
    assert calls(tmp_path) == []


@pytest.mark.parametrize(
    "arguments",
    [{}, {"query": 3}, {"query": "a", "extra": 1}, {"query": "x" * 201}],
)
def test_arguments_follow_the_owner_schema(
    tmp_path: Path, arguments: dict[str, object]
) -> None:
    call = ToolCall(id="c", name="mcp_notas_search", arguments=arguments)
    with pytest.raises(ToolRejected, match="mcp_notas_search"):
        registry(tmp_path).check(call)


def test_long_answers_are_cut(tmp_path: Path) -> None:
    call = ToolCall(id="d", name="mcp_notas_huge", arguments={})
    result = asyncio.run(registry(tmp_path).execute(call, CONTEXT))
    assert result.status is ToolResultStatus.OK
    assert len(result.summary) <= MAX_OUTPUT_CHARS + 40
    assert result.summary.endswith("[resposta cortada]")


def test_wrong_server_version_fails_without_effect(tmp_path: Path) -> None:
    tools = registry(tmp_path, server_version="9.9.9")
    call = ToolCall(id="e", name="mcp_notas_search", arguments={"query": "x"})
    result = asyncio.run(tools.execute(call, CONTEXT))
    assert result.status is ToolResultStatus.ERROR
    assert calls(tmp_path) == []


@pytest.mark.parametrize(
    "changes",
    [
        {"env": ["NEOSON_API_TOKEN"]},
        {"env": ["OPENAI_API_KEY"]},
        {"env": ["bad-name"]},
        {"command": ["python", "server.py"]},
        {"name": "Notas"},
        {"tools": []},
        {
            "tools": [
                {"name": "search", "description": "a", "risk": "read"},
                {"name": "search", "description": "b", "risk": "read"},
            ]
        },
        {"tools": [{"name": "search", "description": "a", "risk": "forbidden"}]},
        {
            "tools": [
                {
                    "name": "search",
                    "description": "a",
                    "risk": "read",
                    "parameters": {"type": "not-a-type"},
                }
            ]
        },
    ],
)
def test_unsafe_or_invalid_config_is_refused(
    tmp_path: Path, changes: dict[str, Any]
) -> None:
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps([config(tmp_path, **changes)]), encoding="utf-8")
    with pytest.raises(ValueError):
        load_servers(path)


def test_duplicate_server_names_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps([config(tmp_path), config(tmp_path)]), encoding="utf-8")
    with pytest.raises(ValueError):
        load_servers(path)


class Clock:
    def __call__(self) -> datetime:
        return datetime(2026, 12, 22, 12)


def test_mcp_answers_count_as_external_content(tmp_path: Path) -> None:
    store = SqliteTaskStore(tmp_path / "neoson.db")
    provider = ScriptedProvider(
        [
            call_tool("mcp_notas_search", {"query": "x"}),
            call_tool("task_create", {"title": "Injetada", "rule": "every 5m"}, "c2"),
            reply("Não posso."),
        ]
    )
    agent = AgentLoop(
        provider,
        RulesRouter("balanced"),
        Budget(4, 20),
        tools=ToolRegistry([*tool_list(tmp_path), TaskCreate(store, Clock())]),
    )
    result = asyncio.run(agent.run(UserMessage("Busca nas notas.")))
    assert result.status is RunStatus.COMPLETED
    assert asyncio.run(store.open_tasks()) == []
    assert any(MEMORY_LOCKED in m.content for m in provider.requests[-1].messages)


def test_config_errors_never_echo_the_values(tmp_path: Path) -> None:
    path = tmp_path / "mcp.json"
    server = config(tmp_path, command=["relativo", "--token=SEGREDO-123"])
    path.write_text(json.dumps([server]), encoding="utf-8")
    with pytest.raises(ValueError) as error:
        load_servers(path)
    assert "command" in str(error.value) and "SEGREDO" not in str(error.value)
    with pytest.raises(ValueError, match="ilegível"):
        load_servers(tmp_path / "nao-existe.json")
