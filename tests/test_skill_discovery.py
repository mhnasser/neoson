"""Skill nova a partir de conversas: descoberta, rascunho, avaliação e aprovação."""

import asyncio
import json
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from neoson_core.engine import (
    AgentLoop,
    Budget,
    Engine,
    LLMResponse,
    SkillRegistry,
    ToolCall,
    ToolCatalog,
    ToolContext,
    ToolResult,
    ToolSpec,
)
from neoson_core.engine.tools import RiskLevel
from neoson_core.infrastructure.db import connect
from neoson_core.infrastructure.outbox import iso
from neoson_core.memory.background_budget import SqliteBackgroundBudget
from neoson_core.memory.session_store import SqliteConversationStore
from neoson_core.providers.fake import ScriptedProvider, call_tool, reply
from neoson_core.routing.rules import RulesRouter
from neoson_core.skills.curation import CurationLimits, daily_reservations
from neoson_core.skills.discovery import (
    DraftConflict,
    SkillDiscovery,
    SqliteSkillDrafts,
)
from neoson_core.skills.evaluation import SkillEvaluator
from neoson_core.skills.loader import SkillInvalid
from neoson_core.skills.registry import SqliteSkillRegistry
from neoson_core.telemetry.pricing import Price
from neoson_core.tools.calendar_fake import FakeCalendar
from neoson_core.tools.registry import ToolRegistry
from neoson_gateway.skills_review import printable

NOW = datetime(2026, 12, 23, 22, 0, tzinfo=UTC)
ASKS = (
    "o que tenho amanhã na agenda?",
    "me fala os compromissos de amanhã",
    "amanhã tenho alguma coisa marcada?",
    "como está minha agenda de amanhã",
)
SKILL = {
    "id": "agenda_amanha",
    "description": "Resume os compromissos do dia seguinte em ordem.",
    "triggers": ["agenda de amanhã", "compromissos de amanhã"],
    "allowed_tools": ["calendar_list"],
    "evidence": [1, 2, 4],
    "instructions": "# Agenda de amanhã\n## Quando usar\nPedido da agenda do dia"
    " seguinte.\n## Passos\nLeia a agenda de amanhã.\n## Restrições\nNão invente."
    "\n## Saída\nCompromissos em ordem, com o horário.\n",
    "cases": [
        {
            "id": caso,
            "input": pedido,
            "tools": {"calendar_list": {"summary": "09:00 Dentista (60 min)"}},
            "expect": {"required_tools": ["calendar_list"], "contains": ["Dentista"]},
        }
        for caso, pedido in (
            ("agenda_simples", "O que tenho amanhã?"),
            ("compromissos", "Quais são os compromissos de amanhã?"),
        )
    ],
}


def seed(
    path: Path, text: str, *, channel: str = "whatsapp", external: int = 0
) -> UUID:
    run, session = uuid4(), str(uuid4())
    at = iso(NOW - timedelta(days=1))
    with closing(connect(path)) as c, c:
        c.execute(
            "INSERT INTO sessions (id, channel, created_at, updated_at)"
            " VALUES (?, ?, ?, ?)",
            (session, channel, at, at),
        )
        c.execute(
            "INSERT INTO runs (id, session_id, status, started_at, ended_at)"
            " VALUES (?, ?, 'completed', ?, ?)",
            (str(run), session, at, at),
        )
        c.execute(
            "INSERT INTO messages (session_id, run_id, role, content, created_at,"
            " external) VALUES (?, ?, 'user', ?, ?, ?)",
            (session, str(run), text, at, external),
        )
        c.execute(
            "INSERT INTO run_spans (run_id, seq, kind, name, status, started_at,"
            " duration_ms) VALUES (?, 0, 'tool_call', 'calendar_list', 'ok', ?, 5)",
            (str(run), at),
        )
    return run


def discovery(
    path: Path, answers: list[str], limits: CurationLimits | None = None
) -> tuple[SkillDiscovery, ScriptedProvider]:
    provider = ScriptedProvider([reply(a) for a in answers])
    return (
        SkillDiscovery(path, provider, limits=limits, clock=lambda: NOW),
        provider,
    )


@pytest.fixture
def conversations(tmp_path: Path) -> tuple[Path, list[UUID]]:
    path = tmp_path / "neoson.db"
    SqliteSkillDrafts(path)  # aplica as migrações
    runs = [seed(path, text) for text in ASKS]
    seed(path, "encaminhe o e-mail do banco", external=1)  # conteúdo de fora
    seed(path, "rotina da manhã", channel="task")  # pedido do próprio NeoSon
    return path, runs


def test_repeated_requests_become_a_draft_with_the_conversations_as_sources(
    conversations: tuple[Path, list[UUID]],
) -> None:
    path, runs = conversations
    found, provider = discovery(path, [json.dumps({"skill": SKILL})])

    draft_id = asyncio.run(found.run_if_due())

    assert draft_id is not None
    prompt = provider.requests[0].messages[1].content
    assert all(ask in prompt for ask in ASKS)
    assert "banco" not in prompt and "rotina" not in prompt
    draft = SqliteSkillDrafts(path).get(draft_id)
    assert draft.status == "pending" and draft.candidate.metadata.version == "1.0.0"
    # Os pedidos vêm do mais novo ao mais antigo; todos foram gravados no mesmo
    # instante, então valem os ids citados como evidência.
    assert len(draft.sources) == 3 and set(draft.sources) <= set(runs)
    assert sorted(draft.candidate.files) == [
        "SKILL.md",
        "metadata.yaml",
        "tests/fixtures/agenda_simples.yaml",
        "tests/fixtures/compromissos.yaml",
    ]
    # Uma por semana: a próxima volta nem chama o modelo.
    assert asyncio.run(found.run_if_due()) is None
    assert len(provider.requests) == 1


@pytest.mark.parametrize(
    "skill",
    [
        {**SKILL, "evidence": [1, 1, 2]},  # menos de 3 pedidos distintos
        {**SKILL, "evidence": [1, 2, 99]},  # pedido que não existe
        {**SKILL, "allowed_tools": ["email_send"]},  # ferramenta fora da lista
        {**SKILL, "instructions": "# Sem seções"},
        {**SKILL, "cases": SKILL["cases"][:1]},  # um caso só
    ],
)
def test_invalid_candidates_leave_no_draft(
    conversations: tuple[Path, list[UUID]], skill: dict[str, object]
) -> None:
    path, _ = conversations
    found, _ = discovery(path, [json.dumps({"skill": skill})])

    assert asyncio.run(found.run_if_due()) is None
    with closing(connect(path)) as c:
        assert c.execute("SELECT error_code FROM skill_discoveries").fetchone()[0] == (
            "invalid_candidate"
        )
    assert SqliteSkillDrafts(path).list() == []


def test_nothing_repeated_or_no_budget_means_no_draft(
    conversations: tuple[Path, list[UUID]],
) -> None:
    path, _ = conversations
    found, _ = discovery(path, [json.dumps({"skill": None})])
    assert asyncio.run(found.run_if_due()) is None

    poor, provider = discovery(
        path, [json.dumps({"skill": SKILL})], CurationLimits(max_daily_tokens=10)
    )
    with closing(connect(path)) as c, c:
        c.execute("DELETE FROM skill_discoveries")
    assert asyncio.run(poor.run_if_due()) is None and provider.requests == []
    with closing(connect(path)) as c:
        assert daily_reservations(c, NOW.date().isoformat())[0] == 0


class NeverExecute:
    def __init__(self) -> None:
        self.catalog = ToolRegistry([FakeCalendar.fixed({})])

    def specs(self) -> tuple[ToolSpec, ...]:
        return self.catalog.specs()

    def check(self, call: ToolCall) -> RiskLevel:
        return self.catalog.check(call)

    async def execute(self, call: ToolCall, context: ToolContext) -> ToolResult:
        raise AssertionError("Não executar a implementação real da ferramenta.")


def evaluator(db: Path, steps: list[LLMResponse]) -> SkillEvaluator:
    provider = ScriptedProvider(steps)

    def build(
        path: Path, skills: SkillRegistry, tools: ToolCatalog, now: datetime
    ) -> Engine:
        return AgentLoop(
            provider,
            RulesRouter("balanced"),
            Budget(5, 5),
            skills=skills,
            tools=tools,
            clock=lambda: now,
            store=SqliteConversationStore(path),
        )

    return SkillEvaluator(db, build, lambda path: NeverExecute())


def answers(text: str) -> list[LLMResponse]:
    one = [
        call_tool("skill_load", {"skill_id": "agenda_amanha", "version": "1.0.0"}),
        call_tool("calendar_list", {"day": "2026-12-24"}, "cal"),
        reply(text),
    ]
    return one + one


def test_a_draft_is_evaluated_then_approved_by_the_owner(
    conversations: tuple[Path, list[UUID]],
) -> None:
    path, _ = conversations
    found, _ = discovery(path, [json.dumps({"skill": SKILL})])
    draft_id = asyncio.run(found.run_if_due())
    assert draft_id is not None
    drafts = SqliteSkillDrafts(path)

    with pytest.raises(DraftConflict, match="Avalie"):
        drafts.approve(draft_id, {"calendar_list"})
    draft = drafts.get(draft_id)
    report = asyncio.run(
        evaluator(path, answers("Amanhã: 09:00 Dentista.")).evaluate_package(
            draft.candidate
        )
    )
    assert report.passed_cases == 2
    drafts.evaluated(draft, report.passed_cases, len(report.cases))
    with pytest.raises(SkillInvalid):
        drafts.approve(draft_id, {"memory_search"})  # ferramenta que o gateway não tem

    approved = drafts.approve(draft_id, {"calendar_list", "memory_search"})

    assert approved.status == "approved"
    active = SqliteSkillRegistry(path).approved_package("agenda_amanha")
    assert active.checksum == draft.candidate.checksum
    with pytest.raises(DraftConflict):
        drafts.reject(draft_id)


def test_a_failed_evaluation_blocks_the_approval(
    conversations: tuple[Path, list[UUID]],
) -> None:
    path, _ = conversations
    found, _ = discovery(path, [json.dumps({"skill": SKILL})])
    draft_id = asyncio.run(found.run_if_due())
    assert draft_id is not None
    drafts = SqliteSkillDrafts(path)
    draft = drafts.get(draft_id)

    report = asyncio.run(
        evaluator(path, answers("Nada marcado.")).evaluate_package(draft.candidate)
    )
    drafts.evaluated(draft, report.passed_cases, len(report.cases))

    with pytest.raises(DraftConflict, match="reprovado"):
        drafts.approve(draft_id, {"calendar_list"})
    assert drafts.reject(draft_id).status == "rejected"


def test_a_discovery_reservation_counts_in_the_monthly_background_budget(
    conversations: tuple[Path, list[UUID]],
) -> None:
    path, _ = conversations
    found, _ = discovery(path, [json.dumps({"skill": None})])
    found.prices, found.model = {"fake-model": Price(2, 4, 1)}, "fake-model"
    budget = SqliteBackgroundBudget(path, UTC, monthly_usd=1.0, worst_usd=0.001)
    before = asyncio.run(budget.spent(NOW))

    asyncio.run(found.run_if_due())

    with closing(connect(path)) as c:
        reserved = c.execute(
            "SELECT reserved_cost_usd FROM skill_discoveries"
        ).fetchone()
    assert reserved[0] > 0
    assert asyncio.run(budget.spent(NOW)) == pytest.approx(before + reserved[0])


def test_inspected_text_cannot_drive_the_terminal() -> None:
    line = "ação \x1b[31mvermelho\x9b2J \u202eoculto\u200b fim\t"

    shown = printable(line)

    assert shown.startswith("ação ") and shown.isprintable()
    assert "\\x1b" in shown and "\\x9b" in shown and "\\u202e" in shown
    assert "\\u200b" in shown and "\\t" in shown
