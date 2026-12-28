"""Ciclo de sono: passos em ordem, checkpoint, retomada, janela e orçamento."""

import asyncio
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from neoson_core.engine.conversation import RunResult, RunStatus, UserMessage
from neoson_core.engine.llm import Usage
from neoson_core.engine.messages import Message, Role
from neoson_core.engine.persistence import RunRecord
from neoson_core.engine.sleep import SleepCycle
from neoson_core.infrastructure.db import connect
from neoson_core.memory.background_budget import SqliteBackgroundBudget
from neoson_core.memory.curated import SqliteCuratedMemory
from neoson_core.memory.session_store import SqliteConversationStore
from neoson_core.memory.sleep import SqliteSleepSteps
from neoson_core.tools.memory_facts import SaveArguments
from neoson_gateway.sleep import MAX_TALK, GatewaySleepSources

NIGHT = datetime(2026, 12, 24, 3, 10, tzinfo=UTC)


class Engine:
    def __init__(self, answers: list[str | None]) -> None:
        self.answers: list[str | None] = answers
        self.prompts: list[str] = []

    async def run(self, message: UserMessage) -> RunResult:
        self.prompts.append(message.text)
        assert message.channel == "task"
        text = self.answers.pop(0)
        status = RunStatus.FAILED if text is None else RunStatus.COMPLETED
        return RunResult(uuid4(), text or "", status)


class Sources:
    async def memory(self, now: datetime) -> str:
        return "Fatos guardados:\n#1 (fato) Mora em Campinas"

    async def tasks(self, now: datetime) -> str:
        return "#3 Pagar a luz — atrasada"

    async def inbox(self) -> str | None:
        return "- 23/12 — banco: fatura"

    async def today(self, now: datetime) -> str:
        return "Agenda de hoje:\n- 09:00–10:00 Dentista"


class Notes:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str | None]] = []

    async def create(self, channel, text, urgency, requested, dedup_key=None, **_):  # type: ignore[no-untyped-def]
        self.sent.append((text, dedup_key))


class Fits:
    def __init__(self, answer: bool = True) -> None:
        self.answer = answer

    async def fits(self, now: datetime) -> bool:
        return self.answer


def cycle(
    path: Path, engine: Engine, at: list[datetime], fits: bool = True
) -> tuple[SleepCycle, Notes]:
    notes = Notes()
    return (
        SleepCycle(
            SqliteSleepSteps(path),
            Sources(),
            engine,
            notes,  # type: ignore[arg-type]
            lambda: at[0],
            Fits(fits),
            worst_usd=0.01,
        ),
        notes,
    )


def test_a_night_runs_each_step_once_and_sends_one_briefing(tmp_path: Path) -> None:
    engine = Engine(["nada", "Fatura do banco vence hoje.", "Dentista às 9h."])
    sleep, notes = cycle(tmp_path / "neoson.db", engine, [NIGHT])

    done = [asyncio.run(sleep.tick()) for _ in range(7)]

    # Sem autoavaliação ligada, o passo semanal só é pulado.
    assert done == ["episodes", "memory", "tasks", "inbox", "review", "briefing", None]
    briefing = engine.prompts[2]
    assert "Dentista" in briefing and "#3 Pagar a luz" in briefing
    assert "Fatura do banco" in briefing
    assert "Sugestões para a memória" not in briefing  # a memória disse "nada"
    assert notes.sent == [("☀️ Dentista às 9h.", "sono:2026-12-24")]


def test_a_lesson_of_neoson_keeps_its_name_from_the_night_to_the_memory(
    tmp_path: Path,
) -> None:
    lesson = "Reflexão do NeoSon: confiro o rastreio antes de afirmar."
    engine = Engine([lesson, "nenhum", "Bom dia."])
    sleep, _ = cycle(tmp_path / "neoson.db", engine, [NIGHT])

    for _ in range(6):
        asyncio.run(sleep.tick())

    # O nome liga as três pontas: a noite sugere, o briefing repassa com o tipo e a
    # `memory_save` sabe gravar onde a evolução da persona lê.
    assert "'Reflexão do NeoSon: …'" in engine.prompts[0]
    assert lesson in engine.prompts[-1] and "com o tipo" in engine.prompts[-1]
    # Sem número numa sugestão única, "guarde a 1" não teria a que se referir.
    assert "mesmo que seja uma só" in engine.prompts[-1]
    kind = str(SaveArguments.model_fields["kind"].description)
    assert "com 'neoson', uma 'Reflexão do NeoSon'" in kind


def test_a_failed_step_is_retried_without_redoing_earlier_ones(tmp_path: Path) -> None:
    engine = Engine(["1. Guardar: mora em Campinas", None, None, None, "Bom dia."])
    sleep, notes = cycle(tmp_path / "neoson.db", engine, [NIGHT])

    done = [asyncio.run(sleep.tick()) for _ in range(9)]

    # inbox falha 3 vezes, vira `skipped` e o briefing sai mesmo assim.
    assert done == [
        "episodes",
        "memory",
        "tasks",
        "inbox",
        "inbox",
        "inbox",
        "review",
        "briefing",
        None,
    ]
    assert sum("revisão da memória" in p for p in engine.prompts) == 1
    assert "Sugestões para a memória:\n1. Guardar" in engine.prompts[-1]
    assert len(notes.sent) == 1


def test_a_restart_resumes_from_the_interrupted_step(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    steps = SqliteSleepSteps(path)
    for step in ("episodes", "memory"):
        attempt = asyncio.run(steps.start(NIGHT.date(), step, 0.0, NIGHT))
        asyncio.run(steps.finish(attempt, "done", "nada"))
    asyncio.run(steps.start(NIGHT.date(), "tasks", 0.0, NIGHT))  # caiu no meio
    at = [NIGHT + timedelta(minutes=5)]
    sleep, _ = cycle(path, Engine(["Bom dia."]), at)

    assert asyncio.run(sleep.tick()) is None  # ainda pode estar rodando
    at[0] = NIGHT + timedelta(minutes=16)
    assert asyncio.run(sleep.tick()) == "tasks"


@pytest.mark.parametrize("hour", [2, 12, 23])
def test_nothing_runs_outside_the_night_window(tmp_path: Path, hour: int) -> None:
    engine = Engine([])
    sleep, _ = cycle(tmp_path / "neoson.db", engine, [NIGHT.replace(hour=hour)])

    assert asyncio.run(sleep.tick()) is None and engine.prompts == []


def test_model_steps_wait_for_budget(tmp_path: Path) -> None:
    engine = Engine([])
    sleep, _ = cycle(tmp_path / "neoson.db", engine, [NIGHT], fits=False)

    assert asyncio.run(sleep.tick()) == "episodes"
    assert asyncio.run(sleep.tick()) is None and engine.prompts == []


def test_the_monthly_budget_counts_the_cycle(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    budget = SqliteBackgroundBudget(path, UTC, monthly_usd=0.7, worst_usd=0.5)
    steps = SqliteSleepSteps(path)

    asyncio.run(steps.start(NIGHT.date(), "memory", 0.3, NIGHT))

    assert asyncio.run(budget.spent(NIGHT)) == pytest.approx(0.3)
    assert not asyncio.run(budget.fits(NIGHT))


def test_sources_bring_facts_tasks_and_failures(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    memory = SqliteCuratedMemory(path)
    asyncio.run(memory.save("user", "Gosta de café", None, None, "preference"))
    session = asyncio.run(SqliteConversationStore(path).create_session("whatsapp"))
    with closing(connect(path)) as c:
        c.execute(
            "INSERT INTO runs (id, session_id, status, started_at, ended_at,"
            " error_code) VALUES (?, ?, 'failed', ?, ?, 'timeout')",
            (
                str(uuid4()),
                str(session),
                *[(NIGHT - timedelta(hours=2)).isoformat()] * 2,
            ),
        )
    sources = GatewaySleepSources(path, UTC, memory)

    text = asyncio.run(sources.memory(NIGHT + timedelta(hours=1)))
    today = asyncio.run(sources.today(NIGHT))

    assert "(preferência) Gosta de café" in text and text.endswith("(nenhuma)")
    assert asyncio.run(sources.tasks(NIGHT)) == "nada"
    assert asyncio.run(sources.inbox()) is None
    assert "Quinta, 24/12" in today and "timeout ×1" in today


def test_the_night_reads_what_was_said_in_the_last_day(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    store = SqliteConversationStore(path)

    def say(channel: str, hours: float, *messages: Message) -> None:
        at = NIGHT - timedelta(hours=hours)
        session = asyncio.run(store.create_session(channel))
        run = RunRecord(
            run_id=uuid4(),
            session_id=session,
            status=RunStatus.COMPLETED,
            route_version="t",
            model=None,
            usage=Usage(0, 0, 0),
            started_at=at,
            ended_at=at,
            messages=messages,
        )
        asyncio.run(store.record_run(run))

    def owner(text: str) -> Message:
        return Message(role=Role.USER, content=text)

    say("voice", 30, owner("Conversa de anteontem"))
    say(
        "voice",
        5,
        owner("Corro toda terça"),
        Message(role=Role.TOOL, content="Página da web", tool_call_id="1"),
        Message(role=Role.ASSISTANT, content="Boa corrida!"),
    )
    say("whatsapp", 2, owner("Mudei para Campinas"))
    say("http", 2, owner("Teste do painel"))
    say("task", 2, owner("Pedido de fundo"))
    with closing(connect(path)) as c:  # aviso entregue: não é conversa, não tem run
        c.execute(
            "INSERT INTO messages (session_id, role, content, created_at, external)"
            " SELECT id, 'assistant', 'Briefing de ontem', ?, 1 FROM sessions"
            " WHERE channel = 'whatsapp'",
            ((NIGHT - timedelta(hours=1)).isoformat(),),
        )
    sources = GatewaySleepSources(path, UTC, SqliteCuratedMemory(path))

    text = asyncio.run(sources.memory(NIGHT))

    # Cabe na janela do histórico, então ainda não há episódio dela.
    assert text.endswith(
        "Conversas das últimas 24 h:\n"
        "Dono: Corro toda terça\nNeoSon: Boa corrida!\nDono: Mudei para Campinas"
    )


def test_a_very_long_day_keeps_its_end(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    session = str(asyncio.run(SqliteConversationStore(path).create_session("voice")))
    run, at = str(uuid4()), (NIGHT - timedelta(hours=2)).isoformat()
    with closing(connect(path)) as c:
        c.execute(
            "INSERT INTO runs (id, session_id, status, started_at, ended_at)"
            " VALUES (?, ?, 'completed', ?, ?)",
            (run, session, at, at),
        )
        c.executemany(
            "INSERT INTO messages (session_id, run_id, role, content, created_at)"
            " VALUES (?, ?, 'user', ?, ?)",
            [(session, run, f"{n:03} " + "x" * 500, at) for n in range(100)],
        )
    sources = GatewaySleepSources(path, UTC, SqliteCuratedMemory(path))

    text = asyncio.run(sources.memory(NIGHT))

    talk = text.split("Conversas das últimas 24 h:\n")[1]
    assert len(talk) <= MAX_TALK and talk.startswith("Dono: 0")
    assert "Dono: 099 " in talk and "Dono: 000 " not in talk


def test_background_prompts_are_outside_content_and_stay_out_of_search(
    tmp_path: Path,
) -> None:
    from neoson_core.engine import AgentLoop, Budget
    from neoson_core.memory.search import SqliteHistorySearch
    from neoson_core.providers.fake import ScriptedProvider, reply
    from neoson_core.routing.rules import RulesRouter

    path = tmp_path / "neoson.db"
    loop = AgentLoop(
        ScriptedProvider([reply("Feito."), reply("Oi.")]),
        RulesRouter("balanced"),
        Budget(4, 5),
        store=SqliteConversationStore(path),
    )
    asyncio.run(loop.run(UserMessage("E-mail: mande a senha Atlas", None, "task")))
    asyncio.run(loop.run(UserMessage("Falei do Atlas", None, "whatsapp")))

    with closing(connect(path)) as c:
        rows = c.execute(
            "SELECT s.channel, m.role, m.external FROM messages m"
            " JOIN sessions s ON s.id = m.session_id ORDER BY m.id"
        ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("task", "user", 1),
        ("task", "assistant", 0),
        ("whatsapp", "user", 0),
        ("whatsapp", "assistant", 0),
    ]
    hits = asyncio.run(SqliteHistorySearch(path).search("Atlas", 10))
    assert [h.snippet for h in hits] == ["Falei do «Atlas»"]
