import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import pytest

from neoson_core.engine import AgentLoop, EchoEngine, Role, RunStatus, UserMessage
from neoson_core.engine.delegation import CHILD_TOOLS
from neoson_core.engine.tools import GAME_TOOLS
from neoson_core.infrastructure.config import ConfigError, load_settings
from neoson_core.providers.fake import ScriptedProvider, call_tool, reply
from neoson_core.skills.loader import load_skill
from neoson_core.skills.registry import SqliteSkillRegistry
from neoson_gateway.composition import (
    api_token,
    build_engine,
    build_notifications,
    build_signal_clock,
    build_tools,
    record_config,
)
from neoson_gateway.routing_runtime import runtime_hash


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in list(os.environ):
        if name.upper().startswith("NEOSON_") or name.upper() == "OPENAI_API_KEY":
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


def test_echo_provider_needs_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEOSON_LLM_PROVIDER", "echo")

    assert isinstance(build_engine(load_settings(env_file=None)), EchoEngine)


def test_openai_without_key_fails_with_a_clear_message() -> None:
    with pytest.raises(ConfigError, match="OPENAI_API_KEY"):
        build_engine(load_settings(env_file=None))


def test_openai_without_model_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "chave-ficticia")

    with pytest.raises(ConfigError, match="NEOSON_LLM_MODEL"):
        build_engine(load_settings(env_file=None))


def test_openai_with_key_and_model_builds_the_agent_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "chave-ficticia")
    monkeypatch.setenv("NEOSON_LLM_MODEL", "modelo-x")

    assert isinstance(build_engine(load_settings(env_file=None)), AgentLoop)


def test_gateway_connects_approved_skills_to_the_engine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "chave-ficticia")
    monkeypatch.setenv("NEOSON_LLM_MODEL", "modelo-x")
    monkeypatch.setenv("NEOSON_DB_PATH", str(tmp_path / "neoson.db"))
    settings = load_settings(env_file=None)
    source = Path(__file__).resolve().parents[1] / "skill_library" / "planejar_dia"
    SqliteSkillRegistry(settings.db_path).approve(load_skill(source))
    provider = ScriptedProvider(
        [
            call_tool("skill_load", {"skill_id": "planejar_dia", "version": "1.1.0"}),
            reply("Plano pronto."),
        ]
    )
    monkeypatch.setattr(
        "neoson_gateway.composition.OpenAIProvider.from_api_key",
        lambda **kwargs: provider,
    )
    result = asyncio.run(build_engine(settings).run(UserMessage("Planeje meu dia.")))
    assert result.status is RunStatus.COMPLETED
    assert "planejar_dia" in provider.requests[0].messages[0].content
    assert provider.requests[1].messages[-1].role is Role.SYSTEM


def test_persona_is_present_for_every_conversation_channel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "chave-ficticia")
    monkeypatch.setenv("NEOSON_LLM_MODEL", "modelo-x")
    monkeypatch.setenv("NEOSON_DB_PATH", str(tmp_path / "neoson.db"))
    provider = ScriptedProvider([reply("ok"), reply("ok"), reply("ok")])
    monkeypatch.setattr(
        "neoson_gateway.composition.OpenAIProvider.from_api_key",
        lambda **kwargs: provider,
    )
    engine = build_engine(load_settings(env_file=None))

    for channel in ("http", "whatsapp", "task"):
        assert (
            asyncio.run(engine.run(UserMessage("oi", channel=channel))).status
            is RunStatus.COMPLETED
        )

    assert all(
        "companheiro pessoal" in request.messages[0].content
        for request in provider.requests
    )
    assert "Canal desta conversa: WhatsApp." in provider.requests[1].messages[0].content
    assert (
        "Canal desta execução: tarefa de fundo."
        in provider.requests[2].messages[0].content
    )


def test_unknown_provider_is_rejected_by_the_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NEOSON_LLM_PROVIDER", "outro")

    with pytest.raises(ConfigError, match="NEOSON_LLM_PROVIDER"):
        load_settings(env_file=None)


def test_api_token_is_required() -> None:
    with pytest.raises(ConfigError, match="NEOSON_API_TOKEN"):
        api_token(load_settings(env_file=None))


def test_api_token_comes_from_the_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NEOSON_API_TOKEN", "segredo-do-gateway")

    assert api_token(load_settings(env_file=None)) == "segredo-do-gateway"


def test_openai_mode_creates_the_conversation_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "chave-ficticia")
    monkeypatch.setenv("NEOSON_LLM_MODEL", "modelo-x")
    monkeypatch.setenv("NEOSON_DB_PATH", str(tmp_path / "db" / "neoson.db"))

    build_engine(load_settings(env_file=None))

    assert (tmp_path / "db" / "neoson.db").exists()


def openai_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "chave-ficticia")
    monkeypatch.setenv("NEOSON_LLM_MODEL", "modelo-x")
    monkeypatch.setenv("NEOSON_DB_PATH", str(tmp_path / "neoson.db"))


def run_with(
    monkeypatch: pytest.MonkeyPatch, provider: ScriptedProvider, text: str
) -> RunStatus:
    monkeypatch.setattr(
        "neoson_gateway.composition.OpenAIProvider.from_api_key",
        lambda **kwargs: provider,
    )
    engine = build_engine(load_settings(env_file=None))
    return asyncio.run(engine.run(UserMessage(text))).status


def test_delegation_is_off_by_default_and_needs_explicit_opt_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    openai_env(monkeypatch, tmp_path)
    off = ScriptedProvider([reply("Oi.")])
    assert run_with(monkeypatch, off, "Oi.") is RunStatus.COMPLETED
    assert "delegate" not in {spec.name for spec in off.requests[0].tools}

    monkeypatch.setenv("NEOSON_DELEGATION_ENABLED", "true")
    monkeypatch.setenv("NEOSON_DELEGATION_MAX_OUTPUT_TOKENS", "300")
    arguments = {"task": "Resuma.", "context": "trecho escolhido"}
    on = ScriptedProvider(
        [call_tool("delegate", arguments), reply("Resumo."), reply("Final.")]
    )
    assert run_with(monkeypatch, on, "pedido-do-pai") is RunStatus.COMPLETED
    parent, child, _ = on.requests
    assert "delegate" in {spec.name for spec in parent.tools}
    # O filho só recebe ferramentas de leitura.
    assert {t.name for t in child.tools} <= CHILD_TOOLS
    assert child.max_output_tokens == 300
    assert child.model_profile == parent.model_profile
    assert "pedido-do-pai" not in str(child.messages)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("NEOSON_MAX_SUBAGENTS", "0"),
        ("NEOSON_DELEGATION_MAX_OUTPUT_TOKENS", "16000"),
    ],
)
def test_inconsistent_delegation_limits_are_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, value: str
) -> None:
    openai_env(monkeypatch, tmp_path)
    monkeypatch.setenv("NEOSON_DELEGATION_ENABLED", "true")
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match=name):
        build_engine(load_settings(env_file=None))


def test_runtime_hash_only_changes_when_delegation_is_enabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    openai_env(monkeypatch, tmp_path)
    disabled = runtime_hash(load_settings(env_file=None))
    monkeypatch.setenv("NEOSON_DELEGATION_TIMEOUT_SECONDS", "30")
    assert runtime_hash(load_settings(env_file=None)) == disabled

    monkeypatch.setenv("NEOSON_DELEGATION_ENABLED", "true")
    enabled = runtime_hash(load_settings(env_file=None))
    monkeypatch.setenv("NEOSON_MAX_SUBAGENTS", "1")
    assert len({disabled, enabled, runtime_hash(load_settings(env_file=None))}) == 3


def test_startup_records_which_config_parts_changed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "chave-ficticia")
    monkeypatch.setenv("NEOSON_LLM_MODEL", "modelo-x")
    first = record_config(load_settings(env_file=None))
    assert first is not None and "binding" in first and "chave-ficticia" not in first
    assert record_config(load_settings(env_file=None)) is None
    monkeypatch.setenv("NEOSON_MAX_AGENT_STEPS", "7")
    assert record_config(load_settings(env_file=None)) == ["steps"]
    monkeypatch.setenv("NEOSON_LLM_PROVIDER", "echo")
    assert record_config(load_settings(env_file=None)) is None


def test_game_tools_are_registered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEOSON_LLM_PROVIDER", "echo")
    tools = build_tools(load_settings(env_file=None), cast(Any, None), datetime.now)

    names = {spec.name for spec in tools.specs()}
    assert GAME_TOOLS <= names


def mcp_file(tmp_path: Path, risk: str = "read") -> Path:
    path = tmp_path / "mcp.json"
    server = {
        "name": "notas",
        "command": [sys.executable, "servidor.py"],
        "server_name": "notas-mcp",
        "server_version": "1.0.0",
        "tools": [{"name": "search", "description": "Busca.", "risk": risk}],
    }
    path.write_text(json.dumps([server]), encoding="utf-8")
    return path


def test_mcp_servers_file_adds_only_declared_tools(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("NEOSON_LLM_PROVIDER", "echo")
    names = {
        s.name
        for s in build_tools(
            load_settings(env_file=None), cast(Any, None), datetime.now
        ).specs()
    }
    assert not any(name.startswith("mcp_") for name in names)
    monkeypatch.setenv("NEOSON_MCP_SERVERS_FILE", str(mcp_file(tmp_path)))
    tools = build_tools(load_settings(env_file=None), cast(Any, None), datetime.now)
    assert {s.name for s in tools.specs()} - names == {"mcp_notas_search"}


def test_invalid_mcp_servers_file_fails_with_a_clear_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("NEOSON_LLM_PROVIDER", "echo")
    monkeypatch.setenv("NEOSON_MCP_SERVERS_FILE", str(mcp_file(tmp_path, "admin")))
    with pytest.raises(ConfigError, match="NEOSON_MCP_SERVERS_FILE"):
        build_tools(load_settings(env_file=None), cast(Any, None), datetime.now)


def test_runtime_hash_changes_with_the_mcp_servers_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    openai_env(monkeypatch, tmp_path)
    without = runtime_hash(load_settings(env_file=None))
    path = mcp_file(tmp_path)
    monkeypatch.setenv("NEOSON_MCP_SERVERS_FILE", str(path))
    first = runtime_hash(load_settings(env_file=None))
    mcp_file(tmp_path, "sensitive_write")
    assert len({without, first, runtime_hash(load_settings(env_file=None))}) == 3


def test_signal_clock_reads_the_agenda_only_with_a_personal_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("NEOSON_DB_PATH", str(tmp_path / "neoson.db"))
    settings = load_settings(env_file=None)
    notifications = build_notifications(settings)
    signals = build_signal_clock(settings, notifications)
    assert signals is not None and signals._calendar is None  # provedor desligado
    assert signals._health is not None
    monkeypatch.setenv("NEOSON_PERSONAL_PROVIDER", "fake")
    signals = build_signal_clock(load_settings(env_file=None), notifications)
    assert signals is not None and signals._calendar is not None
    monkeypatch.setenv("NEOSON_AGENDA_LEAD_MINUTES", "0")
    signals = build_signal_clock(load_settings(env_file=None), notifications)
    assert signals is not None and signals._calendar is None
    monkeypatch.setenv("NEOSON_CLOCK_ENABLED", "false")
    assert build_signal_clock(load_settings(env_file=None), notifications) is None
