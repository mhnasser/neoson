"""Depois de uma ação aprovada, o NeoSon termina o resto do pedido original."""

import asyncio
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from neoson_core.engine import (
    AgentLoop,
    Budget,
    LLMResponse,
    Message,
    PolicyEngine,
    RiskLevel,
    Role,
    RunResult,
    RunStatus,
    ToolContext,
    Usage,
    UserMessage,
)
from neoson_core.engine.actions import (
    ActionConflict,
    ActionNotFound,
    ActionService,
    action_context,
)
from neoson_core.infrastructure.actions import SqliteActionStore
from neoson_core.infrastructure.db import connect
from neoson_core.memory.session_store import SqliteConversationStore
from neoson_core.providers.fake import ScriptedProvider, call_tool, reply
from neoson_core.routing.rules import RulesRouter
from neoson_core.tools.registry import Tool, ToolOutput, ToolRegistry
from neoson_gateway.app import create_app

OWNER = "http-owner"
AUTH = {"Authorization": "Bearer t"}
ASK = "crie o objetivo e as tarefas"


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str


class Write(Tool[Arguments]):
    name = "fake_write"
    description = "Grava, só com aprovação."
    risk = RiskLevel.SENSITIVE_WRITE
    arguments = Arguments

    async def run(self, arguments: Arguments, context: ToolContext) -> ToolOutput:
        return ToolOutput(f"Gravado: {arguments.text}.")


class Points(Tool[Arguments]):
    name = "fake_points"
    description = "Soma pontos, sem aprovação."
    risk = RiskLevel.READ
    arguments = Arguments

    async def run(self, arguments: Arguments, context: ToolContext) -> ToolOutput:
        return ToolOutput(arguments.text * 600)


class Chat:
    """Conversa pelo WhatsApp com banco e ferramentas reais e respostas roteirizadas."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.tools = ToolRegistry([Write(), Points()])
        self.session: UUID | None = None
        self.service = ActionService(
            SqliteActionStore(path),
            self.tools,
            PolicyEngine(),
            action_context("r", PolicyEngine(), self.tools),
            5,
        )

    def loop(self, script: Sequence[LLMResponse]) -> AgentLoop:
        provider = ScriptedProvider(list(script))
        self.provider = provider
        return AgentLoop(
            provider,
            RulesRouter("balanced"),
            Budget(5, 5),
            tools=self.tools,
            store=SqliteConversationStore(self.path),
            approval_runtime="r",
        )

    def say(self, text: str, *script: LLMResponse) -> RunResult:
        result = asyncio.run(
            self.loop(script).run(
                UserMessage(text, self.session, "whatsapp", principal=OWNER)
            )
        )
        self.session = result.session_id
        return result

    def actions(self, run: RunResult) -> list[UUID]:
        return [v.action.id for v in self.service.store.for_run(run.run_id, OWNER)]

    def approve(self, action: UUID) -> None:
        self.service.store.decide(action, OWNER, True)
        asyncio.run(self.service.resume(action, OWNER))

    def finish(self, action: UUID, *script: LLMResponse) -> RunResult:
        message = self.service.unfinished(action, OWNER)
        return asyncio.run(self.loop(script).run(message))

    def stored(self) -> list[tuple[str, str]]:
        with closing(connect(self.path)) as c:
            return [
                (r["role"], r["content"])
                for r in c.execute("SELECT role, content FROM messages ORDER BY id")
            ]


@pytest.fixture
def chat(tmp_path: Path) -> Chat:
    return Chat(tmp_path / "finish.db")


def write(text: str, call_id: str = "w1") -> LLMResponse:
    return call_tool("fake_write", {"text": text}, call_id)


def test_the_rest_of_the_request_is_done_without_new_words_from_the_owner(
    chat: Chat,
) -> None:
    (action,) = chat.actions(chat.say(ASK, write("objetivo")))
    chat.approve(action)

    rest = chat.finish(action, reply("As tarefas são duas."))

    assert (rest.status, rest.text) == (RunStatus.COMPLETED, "As tarefas são duas.")
    assert rest.session_id == chat.session
    seen = chat.provider.requests[0].messages
    asked = [m.content for m in seen if m.role is Role.USER]
    # O pedido vem do histórico; a instrução final é do sistema, não do dono.
    assert asked == [ASK] and seen[-1].role is Role.SYSTEM
    assert any("Resultado: Gravado: objetivo." in m.content for m in seen)
    assert [r for r, _ in chat.stored()].count("user") == 1
    assert chat.stored()[-1] == ("assistant", "As tarefas são duas.")


@pytest.mark.parametrize("answer", ["NADA", "Nada.", "**NADA**"])
def test_nothing_left_says_nothing_and_stays_out_of_the_history(
    chat: Chat, answer: str
) -> None:
    (action,) = chat.actions(chat.say(ASK, write("objetivo")))
    chat.approve(action)
    before = chat.stored()

    rest = chat.finish(action, reply(answer))

    assert (rest.status, rest.text) == (RunStatus.COMPLETED, "")
    assert chat.stored() == before


def test_a_silent_end_after_using_a_tool_still_tells_the_owner(chat: Chat) -> None:
    (action,) = chat.actions(chat.say(ASK, write("objetivo")))
    chat.approve(action)

    rest = chat.finish(
        action, call_tool("fake_points", {"text": "p"}, "p1"), reply("NADA")
    )

    assert rest.text == "Pronto."
    assert chat.stored()[-1] == ("assistant", "Pronto.")


def test_each_new_write_asks_again_and_the_chain_goes_on(chat: Chat) -> None:
    (goal,) = chat.actions(chat.say(ASK, write("objetivo")))
    chat.approve(goal)

    second = chat.finish(goal, write("tarefa", "w2"))

    assert second.status is RunStatus.NEEDS_APPROVAL
    (task,) = chat.actions(second)
    assert chat.service.store.get(task, OWNER).state == "pending"
    chat.approve(task)
    # O segundo elo continua do mesmo pedido, que não foi gravado de novo.
    assert chat.service.unfinished(task, OWNER).text == ASK
    assert chat.finish(task, reply("NADA")).text == ""


def test_an_action_already_answered_is_never_proposed_again(chat: Chat) -> None:
    (goal,) = chat.actions(chat.say(ASK, write("objetivo")))
    chat.approve(goal)

    # Repetir a mesma ação criaria um lembrete em dobro; a recusa interna é silenciosa.
    assert chat.finish(goal, write("objetivo", "w9"), reply("NADA")).text == ""
    assert [r for r, _ in chat.stored()] == ["user", "assistant", "assistant"]


def test_the_whole_chain_of_answered_actions_is_blocked(chat: Chat) -> None:
    (goal,) = chat.actions(chat.say(ASK, write("objetivo")))
    chat.approve(goal)
    (task,) = chat.actions(chat.finish(goal, write("tarefa", "w2")))
    chat.approve(task)

    message = chat.service.unfinished(task, OWNER)
    assert [c.arguments["text"] for c in message.finishing] == ["objetivo", "tarefa"]
    assert chat.finish(task, write("objetivo", "w3"), reply("NADA")).text == ""


def test_what_already_ran_before_the_approval_is_kept_whole(chat: Chat) -> None:
    # Sem isso, a continuação somaria os pontos outra vez.
    paused = chat.say(
        ASK, call_tool("fake_points", {"text": "p"}, "p1"), write("objetivo", "w1")
    )
    (action,) = chat.actions(paused)
    chat.approve(action)

    chat.finish(action, reply("NADA"))

    seen = chat.provider.requests[0].messages
    assert [c.name for m in seen for c in m.tool_calls] == ["fake_points"]
    # A nota da aprovação não faz a última leitura virar "resultado antigo".
    assert [m.content for m in seen if m.role is Role.TOOL] == ["p" * 600]


def test_only_a_request_stopped_at_a_done_approval_goes_on(chat: Chat) -> None:
    both = chat.say(
        ASK,
        LLMResponse(
            Message(
                role=Role.ASSISTANT,
                content="",
                tool_calls=(
                    *write("a", "w1").message.tool_calls,
                    *write("b", "w2").message.tool_calls,
                ),
            ),
            usage=Usage(),
            model="fake-model",
        ),
    )
    first, second = chat.actions(both)
    chat.approve(first)
    with pytest.raises(ActionConflict):  # a outra ainda espera resposta
        chat.service.unfinished(second, OWNER)
    chat.service.store.decide(second, OWNER, False)
    with pytest.raises(ActionNotFound):
        chat.service.unfinished(first, "other-owner")
    message = chat.service.unfinished(first, OWNER)
    assert (message.text, message.session_id, message.channel, message.principal) == (
        ASK,
        chat.session,
        "whatsapp",
        OWNER,
    )

    chat.finish(first, reply("NADA"))
    with pytest.raises(ActionConflict):  # uma vez só
        chat.service.unfinished(first, OWNER)


def test_a_refused_request_or_a_conversation_that_moved_on_stops_there(
    chat: Chat,
) -> None:
    (refused,) = chat.actions(chat.say(ASK, write("objetivo")))
    chat.service.store.decide(refused, OWNER, False)
    with pytest.raises(ActionConflict):
        chat.service.unfinished(refused, OWNER)

    (late,) = chat.actions(chat.say(ASK, write("objetivo")))
    chat.say("outra coisa", reply("Certo."))
    chat.approve(late)
    with pytest.raises(ActionConflict):
        chat.service.unfinished(late, OWNER)


def test_the_route_answers_like_a_message(chat: Chat) -> None:
    (action,) = chat.actions(chat.say(ASK, write("objetivo")))
    api = TestClient(create_app(chat.loop([reply("Feito.")]), "t", chat.service))
    url = f"/api/v1/actions/{action}/finish"

    assert api.post(url).status_code == 401
    assert api.post(url, headers=AUTH).status_code == 409
    unknown = url.replace(str(action), str(uuid4()))
    assert api.post(unknown, headers=AUTH).status_code == 404
    chat.approve(action)
    done = api.post(url, headers=AUTH)

    assert done.status_code == 200
    assert (done.json()["status"], done.json()["text"]) == ("completed", "Feito.")
    assert done.json()["session_id"] == str(chat.session)
    assert api.post(url, headers=AUTH).status_code == 409
