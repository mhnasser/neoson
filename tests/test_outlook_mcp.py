import asyncio
import json
import logging
import sys
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from neoson_core.engine.integrations import IntegrationError, PersonalEffect, Recurrence
from neoson_core.tools.outlook_mcp import OutlookMCP, graph_recurrence

SERVER = Path(__file__).parent / "fixtures/outlook_mcp_server.py"


def adapter(tmp_path: Path, mode: str = "ok", *, write: bool = False) -> OutlookMCP:
    return OutlookMCP(
        [
            sys.executable,
            str(SERVER),
            "--mode",
            mode,
            "--state",
            str(tmp_path / "calls.json"),
        ],
        ZoneInfo("America/Sao_Paulo"),
        account_id="test-account",
        write=write,
    )


def test_stdio_reads_project_metadata_and_preserve_timezones(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "PRIVATE_KEY")
    monkeypatch.setenv("NEOSON_API_TOKEN", "PRIVATE_TOKEN")
    client = adapter(tmp_path)
    mail = asyncio.run(client.list_mail(5))
    assert mail.items[0].subject == "Atlas" and "PRIVATE" not in repr(asdict(mail))
    events = asyncio.run(client.list_events(date(2026, 11, 28), 5))
    assert events.truncated and events.items[0].start == datetime(
        2026, 11, 28, 9, tzinfo=UTC
    )
    calls = json.loads((tmp_path / "calls.json").read_text(encoding="utf-8"))["calls"]
    assert next(c["payload"] for c in calls if c["name"] == "calendar")[
        "after"
    ].endswith("-03:00")


@pytest.mark.parametrize(
    ("mode", "code"),
    [
        ("version", "mcp_version"),
        ("account", "account_binding"),
        ("unauth", "credentials"),
        ("oversize", "response_size"),
        ("exit", "mcp_failure"),
        ("error", "mcp_failure"),
    ],
)
def test_server_failures_are_safe_codes(tmp_path: Path, mode: str, code: str) -> None:
    with pytest.raises(IntegrationError) as caught:
        asyncio.run(adapter(tmp_path, mode).list_mail(1))
    assert caught.value.code == code and "PRIVATE" not in str(caught.value)


def test_unknown_tools_are_refused(tmp_path: Path) -> None:
    async def run() -> None:
        async with adapter(tmp_path).client.session() as peer:
            await peer.call("outlook_send_message", {})

    with pytest.raises(IntegrationError) as caught:
        asyncio.run(run())
    assert caught.value.code == "mcp_tool"
    assert not (tmp_path / "calls.json").exists()


def test_event_key_preflight_reuses_same_effect(tmp_path: Path) -> None:
    writer = adapter(tmp_path, write=True)
    action = uuid4()
    start = datetime(2026, 11, 28, 9, tzinfo=UTC)
    first = asyncio.run(
        writer.create_event("Atlas", start, start + timedelta(hours=1), action)
    )
    again = asyncio.run(
        writer.create_event("Atlas", start, start + timedelta(hours=1), action)
    )
    assert first == again and first.id == "created-event"
    calls = json.loads((tmp_path / "calls.json").read_text(encoding="utf-8"))["calls"]
    assert sum(c["name"] == "create_event" for c in calls) == 1
    with pytest.raises(IntegrationError, match="idempotency"):
        asyncio.run(
            writer.create_event("Changed", start, start + timedelta(hours=1), action)
        )


def test_recurring_event_sends_graph_rule_in_local_zone(tmp_path: Path) -> None:
    writer = adapter(tmp_path, write=True)
    action = uuid4()
    # 01:30 UTC de sábado ainda é sexta-feira em São Paulo.
    start = datetime(2026, 11, 28, 1, 30, tzinfo=UTC)
    end = start + timedelta(hours=1)
    rule = Recurrence("weekly", interval=2, until=date(2027, 3, 1))
    first = asyncio.run(writer.create_event("Atlas", start, end, action, rule))
    assert asyncio.run(writer.create_event("Atlas", start, end, action, rule)) == first
    calls = json.loads((tmp_path / "calls.json").read_text(encoding="utf-8"))["calls"]
    created = [c["payload"] for c in calls if c["name"] == "create_event"]
    assert len(created) == 1 and created[0]["recurrence"] == {
        "pattern": {"type": "weekly", "interval": 2, "daysOfWeek": ["friday"]},
        "range": {"type": "endDate", "endDate": "2027-03-01"},
    }
    # A mesma ação sem a regra não aceita a série já criada como efeito.
    with pytest.raises(IntegrationError, match="idempotency"):
        asyncio.run(writer.create_event("Atlas", start, end, action))


@pytest.mark.parametrize(
    ("rule", "expected"),
    [
        (
            Recurrence("monthly", count=6),
            {
                "pattern": {"type": "absoluteMonthly", "interval": 1, "dayOfMonth": 27},
                "range": {"type": "numbered", "numberOfOccurrences": 6},
            },
        ),
        (
            Recurrence("yearly"),
            {
                "pattern": {
                    "type": "absoluteYearly",
                    "interval": 1,
                    "dayOfMonth": 27,
                    "month": 11,
                },
                "range": {"type": "noEnd"},
            },
        ),
        (
            Recurrence("weekly", days=("monday", "friday")),
            {
                "pattern": {
                    "type": "weekly",
                    "interval": 1,
                    "daysOfWeek": ["monday", "friday"],
                },
                "range": {"type": "noEnd"},
            },
        ),
    ],
)
def test_recurrence_shapes(rule: Recurrence, expected: dict[str, object]) -> None:
    assert graph_recurrence(rule, date(2026, 11, 27)) == expected


STORED: dict[str, Any] = {
    "id": "event-1",
    "subject": "Pediatra",
    "start": "2026-11-28T12:00:00 (UTC)",
    "end": "2026-11-28T13:00:00 (UTC)",
    "attendees": [],
    "type": "singleInstance",
}
# Mesmo instante do evento guardado, em outro fuso.
LOCAL_START = datetime(2026, 11, 28, 9, tzinfo=ZoneInfo("America/Sao_Paulo"))


def seeded(tmp_path: Path, **change: object) -> OutlookMCP:
    state = {"calls": [], "events": {"key": {**STORED, **change}}}
    (tmp_path / "calls.json").write_text(json.dumps(state), encoding="utf-8")
    return adapter(tmp_path, write=True)


def deletions(tmp_path: Path) -> int:
    calls = json.loads((tmp_path / "calls.json").read_text(encoding="utf-8"))["calls"]
    return sum(call["name"] == "delete_event" for call in calls)


def delete(writer: OutlookMCP, event_id: str = "event-1") -> PersonalEffect:
    return asyncio.run(
        writer.delete_event(
            event_id, "Pediatra", LOCAL_START, LOCAL_START + timedelta(hours=1), uuid4()
        )
    )


def test_delete_rereads_and_deletes_matching_event(tmp_path: Path) -> None:
    effect = delete(seeded(tmp_path))
    assert effect.id == "event-1" and deletions(tmp_path) == 1


@pytest.mark.parametrize(
    "change,code",
    [
        ({"subject": "Pediatra "}, "event_changed"),
        ({"start": "2026-11-28T12:30:00 (UTC)"}, "event_changed"),
        ({"attendees": [{"name": "Outra pessoa"}]}, "event_protected"),
        ({"type": "occurrence"}, "event_protected"),
        ({"type": "seriesMaster"}, "event_protected"),
    ],
)
def test_delete_refuses_changed_or_protected_event(
    tmp_path: Path, change: dict[str, object], code: str
) -> None:
    with pytest.raises(IntegrationError, match=code):
        delete(seeded(tmp_path, **change))
    assert deletions(tmp_path) == 0


def test_delete_requires_write_and_an_existing_event(tmp_path: Path) -> None:
    writer = seeded(tmp_path)
    with pytest.raises(IntegrationError, match="approval"):
        delete(adapter(tmp_path))
    with pytest.raises(IntegrationError, match="event_changed"):
        delete(writer, "missing")
    assert deletions(tmp_path) == 0


def test_draft_has_only_one_recipient_and_no_send(tmp_path: Path) -> None:
    recipient = "recipient" + chr(64) + "example.test"
    effect = asyncio.run(
        adapter(tmp_path, write=True).create_draft(recipient, "Atlas", "Body", uuid4())
    )
    assert effect.id == "created-draft"
    calls = json.loads((tmp_path / "calls.json").read_text(encoding="utf-8"))["calls"]
    assert {call["name"] for call in calls} == {"auth", "create_draft"}


def test_readonly_connection_cannot_write(tmp_path: Path) -> None:
    with pytest.raises(IntegrationError, match="permissions"):
        asyncio.run(
            adapter(tmp_path, "readonly", write=True).create_draft(
                "a", "b", "c", uuid4()
            )
        )
    with pytest.raises(IntegrationError, match="approval"):
        asyncio.run(adapter(tmp_path).create_draft("a", "b", "c", uuid4()))


def test_malformed_protocol_does_not_leak_private_payload(
    tmp_path: Path, caplog: Any
) -> None:
    caplog.set_level(logging.DEBUG)
    with pytest.raises(IntegrationError):
        asyncio.run(adapter(tmp_path, "malformed").list_mail(1))
    assert "PRIVATE_PROTOCOL_BODY" not in caplog.text


def test_operation_timeout_is_bounded(tmp_path: Path) -> None:
    client = adapter(tmp_path, "timeout")
    client.client.timeout = 2
    with pytest.raises(IntegrationError, match="timeout"):
        asyncio.run(client.list_mail(1))


@pytest.mark.parametrize("mode", ["ok", "uncertain", "deny"])
def test_durable_approval_is_required_and_reopening_never_repeats_draft(
    tmp_path: Path, mode: str
) -> None:
    from neoson_core.engine import AgentLoop, Budget, PolicyEngine, UserMessage
    from neoson_core.engine.actions import ActionConflict, ActionService, action_context
    from neoson_core.infrastructure.actions import SqliteActionStore
    from neoson_core.memory.session_store import SqliteConversationStore
    from neoson_core.providers.fake import ScriptedProvider, call_tool
    from neoson_core.routing.rules import RulesRouter
    from neoson_core.tools.personal_write import EmailDraft
    from neoson_core.tools.registry import ToolRegistry

    writer = adapter(tmp_path, "uncertain" if mode == "uncertain" else "ok", write=True)
    tools = ToolRegistry([EmailDraft(writer)])
    database = tmp_path / "actions.db"
    policy = PolicyEngine()
    engine = AgentLoop(
        ScriptedProvider(
            [
                call_tool(
                    "email_draft",
                    {
                        "recipient": "person" + chr(64) + "example.test",
                        "subject": "Atlas",
                        "body": "Body",
                    },
                )
            ]
        ),
        RulesRouter("balanced"),
        Budget(3, 20),
        tools=tools,
        store=SqliteConversationStore(database),
        approval_runtime="mcp-test",
    )
    result = asyncio.run(engine.run(UserMessage("Pedido", principal="http-owner")))
    action = SqliteActionStore(database).for_run(result.run_id, "http-owner")[0].action
    assert not (tmp_path / "calls.json").exists()

    def service() -> ActionService:
        return ActionService(
            store=SqliteActionStore(database),
            tools=tools,
            policy=policy,
            context=action_context("mcp-test", policy, tools),
            timeout_seconds=20,
        )

    with pytest.raises(ActionConflict):
        asyncio.run(service().resume(action.id, "http-owner"))
    service().store.decide(action.id, "http-owner", mode != "deny")
    if mode == "deny":
        with pytest.raises(ActionConflict):
            asyncio.run(service().resume(action.id, "http-owner"))
        assert not (tmp_path / "calls.json").exists()
        return
    effect = asyncio.run(service().resume(action.id, "http-owner"))
    assert effect.state == ("unknown" if mode == "uncertain" else "completed")
    if mode == "uncertain":
        with pytest.raises(ActionConflict):
            asyncio.run(service().resume(action.id, "http-owner"))
    else:
        assert (
            asyncio.run(service().resume(action.id, "http-owner")).state == "completed"
        )
    calls = json.loads((tmp_path / "calls.json").read_text(encoding="utf-8"))["calls"]
    assert sum(call["name"] == "create_draft" for call in calls) == 1


def test_selected_provider_configuration_and_runtime_binding(tmp_path: Path) -> None:
    from neoson_core.infrastructure.config import ConfigError, ServerSettings
    from neoson_gateway.composition import (
        outlook_personal,
        personal_readers,
        personal_writers,
    )
    from neoson_gateway.routing_runtime import runtime_hash

    base = ServerSettings(_env_file=None, llm_provider="openai", llm_model="model-test")
    changed = base.model_copy(update={"outlook_mcp_account_id": "other"})
    assert runtime_hash(base) == runtime_hash(changed)
    selected = base.model_copy(
        update={
            "personal_provider": "outlook_mcp",
            "personal_write_provider": "outlook_mcp",
            "outlook_mcp_account_id": "test-account",
            "outlook_mcp_command": [sys.executable, str(SERVER)],
        }
    )
    assert runtime_hash(selected) != runtime_hash(
        selected.model_copy(update={"outlook_mcp_account_id": "other"})
    )
    _, reader = personal_readers(selected, lambda: datetime.now(UTC))
    writer, _ = personal_writers(selected)
    assert asyncio.run(reader.list_mail(1)).items
    assert isinstance(writer, OutlookMCP) and writer.write
    with pytest.raises(ConfigError, match="ACCOUNT_ID"):
        outlook_personal(selected.model_copy(update={"outlook_mcp_account_id": None}))


def test_status_and_sdk_debug_logs_do_not_expose_account_or_content(
    tmp_path: Path, caplog: Any, monkeypatch: Any, capsys: Any
) -> None:
    from neoson_core.infrastructure.config import ServerSettings
    from neoson_gateway import personal_main

    caplog.set_level(logging.DEBUG)
    assert asyncio.run(adapter(tmp_path).list_mail(1)).items
    settings = ServerSettings(
        _env_file=None, outlook_mcp_command=[sys.executable, str(SERVER)]
    )
    monkeypatch.setattr(personal_main, "load_settings", lambda: settings)
    asyncio.run(personal_main.mcp_status())
    output = capsys.readouterr().out
    assert "test-account" in output and "PRIVATE" not in output + caplog.text
