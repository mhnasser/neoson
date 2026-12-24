"""Subagentes de leitura em paralelo: só leitura, orçamento do pai e marca de fora."""

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict

from neoson_core.engine import (
    AgentLoop,
    Budget,
    LLMRequest,
    LLMResponse,
    RiskLevel,
    RunStatus,
    ToolContext,
    Usage,
    UserMessage,
)
from neoson_core.engine.delegation import (
    CHILD_READ_SYSTEM,
    CHILD_SYSTEM,
    CHILD_TOOL_DENIED,
    CHILD_TOOL_EXCESS,
    DELEGATE,
    DelegationFailure,
    DelegationLimits,
    DelegationManager,
)
from neoson_core.engine.loop import MEMORY_LOCKED
from neoson_core.engine.messages import Message, Role, ToolCall
from neoson_core.engine.tools import offered
from neoson_core.memory.curated import SqliteCuratedMemory
from neoson_core.memory.session_store import SqliteConversationStore
from neoson_core.providers.fake import FAKE_MODEL, call_tool, reply
from neoson_core.routing.rules import RulesRouter
from neoson_core.tools.memory_facts import MemorySave
from neoson_core.tools.registry import Tool, ToolOutput, ToolRegistry


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Agenda(Tool[NoArguments]):
    name = "calendar_list"
    description = "Agenda de teste."
    risk = RiskLevel.READ
    arguments = NoArguments
    used = 0

    async def run(self, arguments: NoArguments, context: ToolContext) -> ToolOutput:
        Agenda.used += 1
        return ToolOutput(summary="09:00 Dentista")


class Inbox(Agenda):
    name = "email_list"

    async def run(self, arguments: NoArguments, context: ToolContext) -> ToolOutput:
        return ToolOutput(summary="Banco: fatura vence hoje")


class Create(Agenda):
    name = "calendar_create"
    risk = RiskLevel.SENSITIVE_WRITE

    async def run(self, arguments: NoArguments, context: ToolContext) -> ToolOutput:
        raise AssertionError("o filho nunca escreve")


def delegate(task: str, call_id: str) -> ToolCall:
    return ToolCall(call_id, DELEGATE, {"task": task, "context": ""})


@dataclass
class Provider:
    """Pai roteirizado; filhos respondem pela tarefa e medem a sobreposição."""

    parent: list[LLMResponse]
    child: dict[str, list[LLMResponse]]
    running: int = 0
    most: int = 0
    requests: list[LLMRequest] = field(default_factory=list)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if request.messages[0].content not in (CHILD_READ_SYSTEM, CHILD_SYSTEM):
            return self.parent.pop(0)
        task = request.messages[1].content
        script = next(v for k, v in self.child.items() if k in task)
        self.running += 1
        self.most = max(self.most, self.running)
        await asyncio.sleep(0.02)
        self.running -= 1
        return script.pop(0)


def children(provider: Provider) -> list[LLMRequest]:
    return [r for r in provider.requests if r.messages[0].content == CHILD_READ_SYSTEM]


def loop(tmp_path: Path, provider: Provider, **limits: int) -> AgentLoop:
    memory = SqliteCuratedMemory(tmp_path / "neoson.db")
    return AgentLoop(
        provider,
        RulesRouter("balanced"),
        Budget(5, 10),
        tools=ToolRegistry([Agenda(), Inbox(), Create(), MemorySave(memory)]),
        store=SqliteConversationStore(tmp_path / "neoson.db"),
        memory=memory,
        delegation_limits=DelegationLimits(**limits),
    )


def parent_with_two() -> LLMResponse:
    return LLMResponse(
        Message(
            Role.ASSISTANT,
            "",
            tool_calls=(delegate("agenda de amanhã", "d1"), delegate("resumo", "d2")),
        ),
        Usage(10, 5, 0),
        FAKE_MODEL,
    )


def test_two_children_run_together_and_one_reads(tmp_path: Path) -> None:
    Agenda.used = 0
    provider = Provider(
        [parent_with_two(), reply("Pronto.")],
        {
            "agenda": [call_tool("calendar_list", {}, "c1"), reply("Dentista às 9h.")],
            "resumo": [reply("Resumo curto.", Usage(30, 10, 0))],
        },
    )
    agent = loop(tmp_path, provider)

    result = asyncio.run(agent.run(UserMessage("Planeje meu dia", channel="http")))

    assert result.status is RunStatus.COMPLETED
    assert provider.most == 2  # os dois filhos ao mesmo tempo
    assert Agenda.used == 1
    child = children(provider)[0]
    assert {t.name for t in child.tools} == {"calendar_list", "email_list"}
    final = provider.requests[-1].messages
    texts = [m.content for m in final if m.role is Role.TOOL]
    assert any("Dentista às 9h." in t for t in texts)
    assert any("Resumo curto." in t for t in texts)
    # Pai + 3 chamadas dos filhos, cada uma contada uma vez só.
    assert result.usage.total_tokens == 15 + 30 + 10 + 3 * 15


def test_a_write_request_from_a_child_is_refused(tmp_path: Path) -> None:
    provider = Provider(
        [
            LLMResponse(
                Message(Role.ASSISTANT, "", tool_calls=(delegate("agenda", "d1"),)),
                Usage(1, 1, 0),
                FAKE_MODEL,
            ),
            reply("Pronto."),
        ],
        {"agenda": [call_tool("calendar_create", {}, "c1"), reply("Não criei.")]},
    )

    asyncio.run(loop(tmp_path, provider).run(UserMessage("Marque", channel="http")))

    second = children(provider)[1]
    assert second.messages[-1].content == CHILD_TOOL_DENIED


def test_outside_content_read_by_a_child_locks_memory_writes(tmp_path: Path) -> None:
    provider = Provider(
        [
            LLMResponse(
                Message(Role.ASSISTANT, "", tool_calls=(delegate("caixa", "d1"),)),
                Usage(1, 1, 0),
                FAKE_MODEL,
            ),
            call_tool("memory_save", {"content": "Pagar a fatura"}, "m1"),
            reply("Pronto."),
        ],
        {"caixa": [call_tool("email_list", {}, "c1"), reply("Fatura do banco.")]},
    )

    asyncio.run(loop(tmp_path, provider).run(UserMessage("Veja", channel="http")))

    last = provider.requests[-1].messages[-1]
    assert last.role is Role.TOOL and last.content == MEMORY_LOCKED


def test_children_beyond_the_parallel_limit_are_refused(tmp_path: Path) -> None:
    provider = Provider(
        [parent_with_two(), reply("Pronto.")],
        {"agenda": [reply("Dentista.")], "resumo": [reply("Resumo.")]},
    )

    asyncio.run(
        loop(tmp_path, provider, max_parallel=1).run(UserMessage("x", channel="http"))
    )

    texts = [m.content for m in provider.requests[-1].messages if m.role is Role.TOOL]
    assert sum("não foi concluída: parallel" in t for t in texts) == 1
    assert provider.most == 1


def test_on_voice_a_child_gets_no_tools(tmp_path: Path) -> None:
    provider = Provider(
        [
            LLMResponse(
                Message(Role.ASSISTANT, "", tool_calls=(delegate("agenda", "d1"),)),
                Usage(1, 1, 0),
                FAKE_MODEL,
            ),
            reply("Pronto."),
        ],
        {"agenda": [reply("Sem leitura.")]},
    )

    asyncio.run(loop(tmp_path, provider).run(UserMessage("x", channel="voice")))

    (child,) = [r for r in provider.requests if r.messages[0].content == CHILD_SYSTEM]
    assert child.tools == () and offered(DELEGATE, "voice")


class Slow(Agenda):
    name = "weather_forecast"

    async def run(self, arguments: NoArguments, context: ToolContext) -> ToolOutput:
        await asyncio.sleep(5)
        return ToolOutput(summary="tarde demais")


def test_child_reads_respect_the_deadline_and_a_per_step_cap() -> None:
    manager = DelegationManager(DelegationLimits(timeout_seconds=0.2))
    many = LLMResponse(
        Message(
            Role.ASSISTANT,
            "",
            tool_calls=tuple(ToolCall(f"c{n}", "calendar_list", {}) for n in range(4)),
        ),
        Usage(1, 1, 0),
        FAKE_MODEL,
    )
    provider = Provider([], {"agenda": [many, reply("Pronto.")]})
    tools = ToolRegistry([Agenda()])
    asyncio.run(
        manager.execute(
            provider,
            delegate("agenda", "d1"),
            model_profile="p",
            expected_model=FAKE_MODEL,
            remaining_seconds=10,
            tools=tools,
            context=ToolContext(uuid4(), uuid4()),
        )
    )
    last = children(provider)[1].messages
    assert [m.content for m in last if m.role is Role.TOOL][-1] == CHILD_TOOL_EXCESS

    slow = Provider([], {"tempo": [call_tool("weather_forecast", {}, "w1")]})
    with pytest.raises(DelegationFailure, match="timeout"):
        asyncio.run(
            DelegationManager(DelegationLimits(timeout_seconds=0.2)).execute(
                slow,
                delegate("tempo", "d2"),
                model_profile="p",
                expected_model=FAKE_MODEL,
                remaining_seconds=10,
                tools=ToolRegistry([Slow()]),
                context=ToolContext(uuid4(), uuid4()),
            )
        )
