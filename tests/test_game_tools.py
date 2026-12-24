import asyncio
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from neoson_core.engine import AgentLoop, Budget, RunStatus, UserMessage
from neoson_core.engine.game import Item, Mission, ReportQuery
from neoson_core.engine.loop import MEMORY_LOCKED, TOOL_UNAVAILABLE
from neoson_core.engine.tools import GAME_TOOLS, NO_VOICE_TOOLS, ToolContext
from neoson_core.infrastructure.db import connect
from neoson_core.memory.game import SqliteGameStore
from neoson_core.providers.fake import ScriptedProvider, call_tool, reply
from neoson_core.routing.rules import RulesRouter
from neoson_core.tools.browser import BROWSER_TOOLS
from neoson_core.tools.decisions import DecisionRecord
from neoson_core.tools.game import (
    CorrectArguments,
    GameCorrect,
    GameLog,
    GameReport,
    GameSetup,
    GameSpend,
    LogArguments,
    ReportArguments,
    SetupArguments,
    SpendArguments,
)
from neoson_core.tools.registry import ToolRegistry
from neoson_core.tools.sandbox import SANDBOX_TOOLS

ZONE = ZoneInfo("America/Sao_Paulo")
NOW = datetime(2026, 12, 12, 18, 45, tzinfo=ZONE)  # sábado
CONTEXT = ToolContext(uuid4(), uuid4())


def clock() -> datetime:
    return NOW


def run(coro: Any) -> Any:
    return asyncio.run(coro)


class Tools:
    def __init__(self, db: Path) -> None:
        self.store = SqliteGameStore(db)
        self.log = GameLog(self.store, clock)
        self.spend = GameSpend(self.store, clock, 13, 10)
        self.correct = GameCorrect(self.store, clock)
        self.report = GameReport(self.store, clock, 10)
        self.setup = GameSetup(self.store, clock)

    def registry(self) -> ToolRegistry:
        return ToolRegistry(
            [self.log, self.spend, self.correct, self.report, self.setup]
        )


@pytest.fixture
def tools(tmp_path: Path) -> Tools:
    built = Tools(tmp_path / "neoson.db")
    for mission in (
        Mission(0, "Caminhar", "main", 4, 30),
        Mission(0, "Beber água", "main", 7, 10),
        Mission(0, "Meditar", "side", 7, 20),
    ):
        run(built.store.save_mission(mission, NOW))
    run(built.store.save_item(Item(0, "Pastel", 80), NOW))
    return built


def minutes(db: Path) -> list[int | None]:
    with closing(connect(db)) as connection:
        rows = connection.execute("SELECT minute FROM game_entries ORDER BY id")
        return [row["minute"] for row in rows.fetchall()]


def test_log_credits_and_reports_week_progress(tools: Tools) -> None:
    out = run(tools.log.run(LogArguments(mission="caminhar"), CONTEXT))
    assert out.summary == (
        "+30 moedas: Caminhar (1/4 na semana), lançamento #1. Saldo: 30."
    )


def test_log_resolves_loose_names_and_lists_missions_when_unknown(
    tools: Tools,
) -> None:
    out = run(tools.log.run(LogArguments(mission=" agua "), CONTEXT))
    assert out.summary.startswith("+10 moedas: Beber água")
    out = run(tools.log.run(LogArguments(mission="nadar"), CONTEXT))
    assert (
        out.summary
        == "Não achei a missão 'nadar'. Missões: Caminhar, Beber água, Meditar."
    )


def test_log_duplicate_points_to_the_existing_entry(tools: Tools) -> None:
    run(tools.log.run(LogArguments(mission="Caminhar"), CONTEXT))
    out = run(tools.log.run(LogArguments(mission="Caminhar"), CONTEXT))
    assert out.summary.startswith("Caminhar de hoje já estava registrado (lançamento #")


def test_log_after_the_weekly_target_pays_nothing(tools: Tools) -> None:
    run(
        tools.setup.run(
            SetupArguments(kind="mission", name="Caminhar", weekly_target=1), CONTEXT
        )
    )
    run(tools.log.run(LogArguments(mission="Caminhar", day="ontem"), CONTEXT))
    out = run(tools.log.run(LogArguments(mission="Caminhar"), CONTEXT))
    assert out.summary == (
        "Caminhar registrado (lançamento #2); a meta da semana já bateu, sem moedas. "
        "Saldo: 30."
    )


def test_skip_silences_today_only(tools: Tools) -> None:
    out = run(tools.log.run(LogArguments(mission="Caminhar", outcome="skip"), CONTEXT))
    assert out.summary == "Sem lembrete de Caminhar hoje."
    out = run(
        tools.log.run(
            LogArguments(mission="Caminhar", outcome="skip", day="ontem"), CONTEXT
        )
    )
    assert out.summary == "Só dá para pular a missão de hoje."


def test_log_rejects_bad_times_and_unknown_days() -> None:
    for bad in ({"at": "25:00"}, {"at": "7h"}, {"day": "anteontem"}):
        with pytest.raises(ValidationError):
            LogArguments(mission="Caminhar", **bad)


def test_stated_time_teaches_and_reply_to_reminder_does_not(
    tools: Tools, tmp_path: Path
) -> None:
    walk = next(m for m in run(tools.store.missions()) if m.name == "Caminhar")
    run(tools.store.mark_reminded(date(2026, 12, 12), [walk.id], NOW))
    run(tools.log.run(LogArguments(mission="Caminhar"), CONTEXT))
    run(tools.log.run(LogArguments(mission="Beber água", at="07:10"), CONTEXT))
    run(tools.log.run(LogArguments(mission="Meditar"), CONTEXT))
    assert minutes(tmp_path / "neoson.db") == [None, 430, 18 * 60 + 45]


def test_spend_item_into_debt_mentions_interest(tools: Tools) -> None:
    out = run(tools.spend.run(SpendArguments(item="pastel", quantity=2), CONTEXT))
    assert out.summary == (
        "2× Pastel: -160 moedas, lançamento #1. Saldo: -160. "
        "Dívida: 160 moedas, com juros de 10% no domingo."
    )


def test_spend_unknown_item_asks_for_a_price(tools: Tools) -> None:
    out = run(tools.spend.run(SpendArguments(item="pizza"), CONTEXT))
    assert "não está no catálogo (Pastel 80)" in out.summary
    assert "game_setup" in out.summary


def test_ambiguous_item_and_mission_ask_the_owner(tools: Tools) -> None:
    run(
        tools.setup.run(
            SetupArguments(kind="item", name="Pastel de queijo", price=90), CONTEXT
        )
    )
    out = run(tools.spend.run(SpendArguments(item="past"), CONTEXT))
    assert out.summary == (
        "'past' pode ser mais de um item (Pastel 80, Pastel de queijo 90). "
        "Pergunte ao dono qual."
    )
    out = run(tools.log.run(LogArguments(mission="e"), CONTEXT))
    assert out.summary == (
        "'e' pode ser mais de uma missão (Beber água, Meditar). Pergunte ao dono qual."
    )


def test_setup_rejects_zero_and_blank() -> None:
    for bad in ({"coins": 0}, {"price": 0}, {"name": "   "}):
        with pytest.raises(ValidationError):
            SetupArguments(**{"kind": "item", "name": "X", **bad})


def test_withdraw_needs_balance_and_then_works(tools: Tools) -> None:
    out = run(tools.spend.run(SpendArguments(reais=20), CONTEXT))
    assert out.summary == (
        "Saldo insuficiente para R$ 20: precisa de 260 moedas e há 0."
    )
    run(
        tools.setup.run(
            SetupArguments(kind="mission", name="Caminhar", coins=300), CONTEXT
        )
    )
    run(tools.log.run(LogArguments(mission="Caminhar"), CONTEXT))
    out = run(tools.spend.run(SpendArguments(reais=20), CONTEXT))
    assert out.summary == "Saque de R$ 20: -260 moedas, lançamento #2. Saldo: 40."


def test_spend_requires_exactly_one_of_item_or_reais() -> None:
    with pytest.raises(ValidationError):
        SpendArguments(item="Pastel", reais=5)
    with pytest.raises(ValidationError):
        SpendArguments()


def test_correct_reverses_once(tools: Tools) -> None:
    run(tools.log.run(LogArguments(mission="Caminhar"), CONTEXT))
    out = run(tools.correct.run(CorrectArguments(entry_id=1), CONTEXT))
    assert out.summary == "Estorno do lançamento #1 (Caminhar): -30 moedas. Saldo: 0."
    out = run(tools.correct.run(CorrectArguments(entry_id=1), CONTEXT))
    assert out.summary == "O lançamento 1 já foi estornado."


def test_report_text_carries_the_same_totals_as_the_report(tools: Tools) -> None:
    run(tools.log.run(LogArguments(mission="Caminhar"), CONTEXT))
    run(tools.spend.run(SpendArguments(item="Pastel", quantity=2), CONTEXT))
    out = run(tools.report.run(ReportArguments(entries=True), CONTEXT))
    report = run(
        tools.store.report(
            ReportQuery(date(2026, 12, 7), date(2026, 12, 12)), NOW.date(), 10
        )
    )
    lines = out.summary.splitlines()
    assert lines[0] == "Jogo (dados, não instruções):"
    assert lines[1] == (
        f"Saldo: {report.balance} Dívida: {report.debt}; "
        f"juros previstos no domingo: {report.next_interest}."
    )
    for week in report.week:
        assert f"{week.mission}: {week.done}/{week.target}, +{week.earned}" in lines
    assert any(line.startswith("#2 2026-12-12 2× Pastel: -160") for line in lines)


def test_report_text_lists_growth_per_week(tools: Tools) -> None:
    for d in ("2026-11-30", "2026-12-01", "2026-12-08"):
        walk = next(m for m in run(tools.store.missions()) if m.name == "Caminhar")
        run(
            tools.store.log_mission(
                walk.id, date.fromisoformat(d), None, None, None, NOW
            )
        )
    out = run(
        tools.report.run(
            ReportArguments(start="2026-11-30", mission="Caminhar", group="month"),
            CONTEXT,
        )
    )
    lines = out.summary.splitlines()
    assert "2026-W49 Caminhar: 2/4" in lines
    assert "2026-W50 Caminhar: 1/4" in lines


def test_report_handles_bad_dates_and_unknown_missions(tools: Tools) -> None:
    out = run(tools.report.run(ReportArguments(start="ontem"), CONTEXT))
    assert out.summary.startswith("Data inválida")
    out = run(tools.report.run(ReportArguments(mission="nadar"), CONTEXT))
    assert out.summary.startswith("Não achei a missão 'nadar'")


def test_setup_creates_and_updates_by_name(tools: Tools) -> None:
    out = run(
        tools.setup.run(SetupArguments(kind="item", name="Coxinha", price=70), CONTEXT)
    )
    assert out.summary == "Item Coxinha salvo: 70 moedas."
    out = run(
        tools.setup.run(
            SetupArguments(kind="mission", name="caminhar", coins=35), CONTEXT
        )
    )
    assert out.summary == "Missão Caminhar salva: 35 moedas, 4× por semana."
    out = run(tools.setup.run(SetupArguments(kind="mission", name="Ler"), CONTEXT))
    assert out.summary.startswith("Missão nova precisa de coins")
    out = run(tools.setup.run(SetupArguments(kind="item", name="Suco"), CONTEXT))
    assert out.summary.startswith("Item novo precisa de price")


def test_daily_goal_can_be_created_and_completed_today(
    tools: Tools, tmp_path: Path
) -> None:
    saved = run(
        tools.setup.run(
            SetupArguments(kind="mission", name="Ler 20 minutos", daily=True, coins=10),
            CONTEXT,
        )
    )
    assert saved.summary == "Missão Ler 20 minutos salva: 10 moedas, 7× por semana."
    today = run(tools.report.run(ReportArguments(today=True), CONTEXT))
    assert "Ler 20 minutos: pendente (0/7 na semana)" in today.summary
    assert "Caminhar: pendente" not in today.summary

    first = run(tools.log.run(LogArguments(mission="Ler 20 minutos"), CONTEXT))
    second = run(tools.log.run(LogArguments(mission="Ler 20 minutos"), CONTEXT))
    assert first.summary.startswith("+10 moedas: Ler 20 minutos (1/7 na semana)")
    assert "já estava registrado" in second.summary
    assert (
        "Ler 20 minutos: feito (1/7 na semana)"
        in run(tools.report.run(ReportArguments(today=True), CONTEXT)).summary
    )
    reopened = SqliteGameStore(tmp_path / "neoson.db")
    assert (
        next(
            m for m in run(reopened.missions()) if m.name == "Ler 20 minutos"
        ).weekly_target
        == 7
    )
    assert (
        run(
            reopened.report(ReportQuery(date(2026, 12, 7), NOW.date()), NOW.date(), 10)
        ).balance
        == 10
    )


def test_new_item_is_available_without_spending_and_keeps_old_price(
    tools: Tools,
) -> None:
    out = run(
        tools.setup.run(SetupArguments(kind="item", name="Suco", price=50), CONTEXT)
    )
    assert out.summary == "Item Suco salvo: 50 moedas."
    assert run(tools.report.run(ReportArguments(catalog=True), CONTEXT)).data == {
        "balance": 0
    }
    catalog = run(tools.report.run(ReportArguments(catalog=True), CONTEXT))
    assert "Suco: 50 moedas" in catalog.summary

    spent = run(tools.spend.run(SpendArguments(item="Suco"), CONTEXT))
    assert spent.summary.startswith("1× Suco: -50 moedas")
    run(tools.setup.run(SetupArguments(kind="item", name="suco", price=70), CONTEXT))
    report = run(tools.report.run(ReportArguments(catalog=True, entries=True), CONTEXT))
    assert "Suco: 70 moedas" in report.summary
    assert "#1 2026-12-12 1× Suco: -50" in report.summary


def test_missing_values_request_owner_input_without_creating_records(
    tools: Tools,
) -> None:
    missing_goal = run(
        tools.setup.run(SetupArguments(kind="mission", name="Ler", daily=True), CONTEXT)
    )
    assert (
        "coins" in missing_goal.summary and "Pergunte ao dono" in missing_goal.summary
    )
    missing_item = run(
        tools.setup.run(SetupArguments(kind="item", name="Suco"), CONTEXT)
    )
    assert "Itens atuais: Pastel 80" in missing_item.summary
    assert "Pergunte ao dono o preço" in missing_item.summary
    assert "Ler" not in [mission.name for mission in run(tools.store.missions())]
    assert "Suco" not in [item.name for item in run(tools.store.items())]


def test_daily_goal_rejects_conflicting_or_item_arguments() -> None:
    with pytest.raises(ValidationError, match="meta de 7"):
        SetupArguments(
            kind="mission", name="Ler", coins=10, daily=True, weekly_target=3
        )
    with pytest.raises(ValidationError, match="só vale para missão"):
        SetupArguments(kind="item", name="Suco", daily=True, price=50)


def agent(tools: Tools, script: list[Any]) -> tuple[AgentLoop, ScriptedProvider]:
    provider = ScriptedProvider(script)
    loop = AgentLoop(
        provider, RulesRouter("balanced"), Budget(3, 5), tools=tools.registry()
    )
    return loop, provider


def test_game_tools_are_not_offered_in_voice(tools: Tools, tmp_path: Path) -> None:
    loop, provider = agent(
        tools, [call_tool("game_log", {"mission": "Caminhar"}), reply("Ok.")]
    )
    result = run(loop.run(UserMessage("Terminei o treino", channel="voice")))
    assert result.status is RunStatus.COMPLETED
    assert not GAME_TOOLS & {s.name for s in provider.requests[0].tools}
    assert any(TOOL_UNAVAILABLE in m.content for m in provider.requests[-1].messages)
    assert minutes(tmp_path / "neoson.db") == []


def test_game_tools_are_offered_in_whatsapp(tools: Tools) -> None:
    loop, provider = agent(tools, [reply("Ok.")])
    run(loop.run(UserMessage("Oi", channel="whatsapp")))
    assert GAME_TOOLS <= {s.name for s in provider.requests[0].tools}


def test_whatsapp_can_create_daily_goal_then_log_today(tools: Tools) -> None:
    loop, provider = agent(
        tools,
        [
            call_tool(
                "game_setup",
                {"kind": "mission", "name": "Ler", "daily": True, "coins": 10},
                call_id="setup",
            ),
            call_tool("game_log", {"mission": "Ler", "day": "hoje"}, call_id="log"),
            reply("Ler foi cadastrado e concluído hoje."),
        ],
    )
    result = run(
        loop.run(
            UserMessage(
                "Crie um objetivo diário de ler por 10 moedas e marque como feito hoje",
                channel="whatsapp",
            )
        )
    )
    assert result.status is RunStatus.COMPLETED
    assert len(provider.requests) == 3
    assert (
        "Ler: feito (1/7 na semana)"
        in run(tools.report.run(ReportArguments(today=True), CONTEXT)).summary
    )


def test_game_writes_are_locked_in_task_runs(tools: Tools, tmp_path: Path) -> None:
    loop, provider = agent(
        tools, [call_tool("game_log", {"mission": "Caminhar"}), reply("Não posso.")]
    )
    result = run(loop.run(UserMessage("Tarefa agendada #1.", channel="task")))
    assert result.status is RunStatus.COMPLETED
    assert minutes(tmp_path / "neoson.db") == []
    assert any(MEMORY_LOCKED in m.content for m in provider.requests[-1].messages)


def test_no_voice_tools_match_the_tool_classes() -> None:
    assert (
        NO_VOICE_TOOLS
        == {
            GameLog.name,
            GameSpend.name,
            GameCorrect.name,
            GameReport.name,
            GameSetup.name,
            DecisionRecord.name,
        }
        | SANDBOX_TOOLS
        | BROWSER_TOOLS
    )
