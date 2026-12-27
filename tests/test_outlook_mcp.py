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

from neoson_core.engine.integrations import (
    EventChange,
    IntegrationError,
    PersonalEffect,
    Recurrence,
)
from neoson_core.tools.outlook_mcp import (
    OutlookMCP,
    graph_recurrence,
    keyring_locked,
)
from neoson_core.tools.personal_read import ERRORS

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
    assert events.items[0].series  # ocorrência de série
    assert events.items[0].busy and not events.items[0].all_day
    assert events.items[1].all_day and not events.items[1].busy  # recusado
    assert not events.items[2].busy  # convite sem resposta: qualquer um manda
    calls = json.loads((tmp_path / "calls.json").read_text(encoding="utf-8"))["calls"]
    assert next(c["payload"] for c in calls if c["name"] == "calendar")[
        "after"
    ].endswith("-03:00")
    asyncio.run(client.list_events(date(2026, 11, 28), 5, days=7))
    calls = json.loads((tmp_path / "calls.json").read_text(encoding="utf-8"))["calls"]
    week = [c["payload"] for c in calls if c["name"] == "calendar"][-1]
    assert (week["after"], week["before"]) == (
        "2026-11-28T00:00:00-03:00",
        "2026-12-05T00:00:00-03:00",
    )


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
        ({"type": "seriesMaster"}, "event_protected"),
    ],
)
def test_delete_refuses_changed_or_protected_event(
    tmp_path: Path, change: dict[str, object], code: str
) -> None:
    with pytest.raises(IntegrationError, match=code):
        delete(seeded(tmp_path, **change))
    assert deletions(tmp_path) == 0


SP = ZoneInfo("America/Sao_Paulo")
# Série das segundas às 07:00; a data aprovada é a ocorrência de 30/11.
MASTER: dict[str, Any] = {
    "id": "master-1",
    "subject": "Academia",
    "start": "2026-11-23T10:00:00.0000000 (UTC)",
    "end": "2026-11-23T11:00:00.0000000 (UTC)",
    "attendees": [],
    "type": "seriesMaster",
    "key": "series-key",
    # Formato devolvido pelo servidor real (sonda de 2026-12-11).
    "recurrence": {
        "pattern": {
            "type": "weekly",
            "interval": 1,
            "month": 0,
            "dayOfMonth": 0,
            "daysOfWeek": ["monday", "wednesday", "friday"],
            "firstDayOfWeek": "sunday",
            "index": "first",
        },
        "range": {"type": "noEnd", "startDate": "2026-11-23", "endDate": "0001-01-01"},
    },
}
OCCURRENCE = {
    **MASTER,
    "id": "occ-1",
    "start": "2026-11-30T10:00:00.0000000 (UTC)",
    "end": "2026-11-30T11:00:00.0000000 (UTC)",
    "type": "occurrence",
}
OCC_START = datetime(2026, 11, 30, 7, tzinfo=SP)


def series(tmp_path: Path, mode: str = "ok", /, **events: dict[str, Any]) -> OutlookMCP:
    """`find_event_by_key` do servidor falso devolve o evento guardado nessa chave."""
    state = {"calls": [], "events": events or {"series-key": MASTER, "o": OCCURRENCE}}
    (tmp_path / "calls.json").write_text(json.dumps(state), encoding="utf-8")
    return adapter(tmp_path, mode, write=True)


def calls(tmp_path: Path, name: str) -> list[dict[str, Any]]:
    state = json.loads((tmp_path / "calls.json").read_text(encoding="utf-8"))
    return [call["payload"] for call in state["calls"] if call["name"] == name]


def drop(writer: OutlookMCP, *, whole: bool) -> PersonalEffect:
    end = OCC_START + timedelta(hours=1)
    return asyncio.run(
        writer.delete_event("occ-1", "Academia", OCC_START, end, uuid4(), whole)
    )


def edit(writer: OutlookMCP, change: EventChange, *, whole: bool) -> PersonalEffect:
    end = OCC_START + timedelta(hours=1)
    return asyncio.run(
        writer.update_event("occ-1", "Academia", OCC_START, end, change, uuid4(), whole)
    )


def test_delete_one_occurrence_or_the_whole_series(tmp_path: Path) -> None:
    assert drop(series(tmp_path), whole=False).id == "occ-1"
    assert calls(tmp_path, "delete_event") == [{"event_id": "occ-1"}]
    assert drop(series(tmp_path), whole=True).id == "master-1"
    assert calls(tmp_path, "delete_event") == [{"event_id": "master-1"}]
    assert calls(tmp_path, "find") == [{"key": "series-key"}]


def test_series_created_in_outlook_is_found_by_title_in_the_window(
    tmp_path: Path,
) -> None:
    plain = {key: value for key, value in MASTER.items() if key != "key"}
    other = {**plain, "id": "master-2", "subject": "Outra série"}
    occurrence = {key: value for key, value in OCCURRENCE.items() if key != "key"}
    writer = series(tmp_path, m=plain, x=other, o=occurrence)
    assert drop(writer, whole=True).id == "master-1"
    window = calls(tmp_path, "delta")
    assert window == [
        {"start": OCC_START.isoformat(), "end": "2026-11-30T08:00:00-03:00"}
    ]
    # Duas séries com o mesmo título na janela: nada é apagado.
    writer = series(tmp_path, m=plain, x={**plain, "id": "master-2"}, o=occurrence)
    with pytest.raises(IntegrationError, match="series_unknown"):
        drop(writer, whole=True)
    assert calls(tmp_path, "delete_event") == []


@pytest.mark.parametrize(
    "events,code",
    [
        ({"one": {**OCCURRENCE, "type": "singleInstance"}}, "series_unknown"),
        (
            {"series-key": {**MASTER, "attendees": [{"name": "x"}]}, "o": OCCURRENCE},
            "event_protected",
        ),
        (
            {"series-key": {**MASTER, "type": "singleInstance"}, "o": OCCURRENCE},
            "series_unknown",
        ),
    ],
)
def test_series_needs_a_guestless_master(
    tmp_path: Path, events: dict[str, Any], code: str
) -> None:
    with pytest.raises(IntegrationError, match=code):
        drop(series(tmp_path, **events), whole=True)
    with pytest.raises(IntegrationError, match=code):
        edit(series(tmp_path, **events), EventChange(title="Nova"), whole=True)
    assert calls(tmp_path, "delete_event") == calls(tmp_path, "update_event") == []


def test_update_occurrence_patches_only_that_date(tmp_path: Path) -> None:
    moved = datetime(2026, 11, 30, 9, tzinfo=SP)
    change = EventChange("Treino", moved, moved + timedelta(minutes=30))
    assert edit(series(tmp_path), change, whole=False).id == "occ-1"
    assert calls(tmp_path, "update_event") == [
        {
            "event_id": "occ-1",
            "subject": "Treino",
            "start": "2026-11-30T09:00:00-03:00",
            "end": "2026-11-30T09:30:00-03:00",
        }
    ]


def test_update_series_shifts_the_master_and_replaces_the_rule(
    tmp_path: Path,
) -> None:
    moved = datetime(2026, 11, 30, 8, tzinfo=SP)
    rule = Recurrence("weekly", days=("monday", "thursday"), until=date(2027, 3, 1))
    change = EventChange(None, moved, moved + timedelta(hours=1), rule)
    assert edit(series(tmp_path), change, whole=True).id == "master-1"
    # A primeira data (23/11) anda uma hora, como a data aprovada.
    assert calls(tmp_path, "update_event") == [
        {
            "event_id": "master-1",
            "start": "2026-11-23T08:00:00-03:00",
            "end": "2026-11-23T09:00:00-03:00",
            "recurrence": {
                "pattern": {
                    "type": "weekly",
                    "interval": 1,
                    "daysOfWeek": ["monday", "thursday"],
                },
                "range": {"type": "endDate", "endDate": "2027-03-01"},
            },
        }
    ]


def test_until_ends_the_series_and_keeps_its_days(tmp_path: Path) -> None:
    edit(series(tmp_path), EventChange(until=date(2027, 2, 26)), whole=True)
    assert calls(tmp_path, "update_event") == [
        {
            "event_id": "master-1",
            "recurrence": {
                "pattern": {
                    "type": "weekly",
                    "interval": 1,
                    "daysOfWeek": ["monday", "wednesday", "friday"],
                    "firstDayOfWeek": "sunday",
                    "index": "first",
                },
                "range": {"type": "endDate", "endDate": "2027-02-26"},
            },
        }
    ]
    plain = {k: v for k, v in MASTER.items() if k != "recurrence"}
    with pytest.raises(IntegrationError, match="series_refused"):
        edit(
            series(tmp_path, **{"series-key": plain, "o": OCCURRENCE}),
            EventChange(until=date(2027, 2, 26)),
            whole=True,
        )


def test_series_rule_must_keep_the_first_day_and_server_refusals_are_named(
    tmp_path: Path,
) -> None:
    tuesday = EventChange(recurrence=Recurrence("weekly", days=("tuesday",)))
    with pytest.raises(IntegrationError, match="series_refused"):
        edit(series(tmp_path), tuesday, whole=True)
    assert calls(tmp_path, "update_event") == []
    until = EventChange(recurrence=Recurrence("weekly", until=date(2026, 12, 31)))
    with pytest.raises(IntegrationError, match="series_refused"):
        edit(series(tmp_path, "refuse"), until, whole=True)
    # Só título: a recusa não é da forma da série e segue como falha do servidor.
    with pytest.raises(IntegrationError, match="mcp_failure"):
        edit(series(tmp_path, "refuse"), EventChange(title="Nova"), whole=True)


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


@pytest.mark.parametrize(
    ("mode", "locked", "code"),
    [
        ("timeout", True, "keyring_locked"),
        ("unauth", True, "keyring_locked"),
        ("timeout", False, "timeout"),
        ("unauth", False, "credentials"),
    ],
)
def test_failure_names_the_locked_keyring_only_when_it_is_locked(
    tmp_path: Path, monkeypatch: Any, mode: str, locked: bool, code: str
) -> None:
    async def state() -> bool:
        return locked

    monkeypatch.setattr("neoson_core.tools.outlook_mcp.keyring_locked", state)
    client = adapter(tmp_path, mode)
    client.client.timeout = 2 if mode == "timeout" else 20
    with pytest.raises(IntegrationError) as caught:
        asyncio.run(client.list_mail(1))
    assert caught.value.code == code and code in ERRORS


@pytest.mark.skipif(sys.platform == "win32", reason="executável POSIX")
@pytest.mark.parametrize(
    ("answer", "locked"), [("b true", True), ("b false", False), ("", False)]
)
def test_keyring_state_comes_from_the_secret_service(
    tmp_path: Path, monkeypatch: Any, answer: str, locked: bool
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    assert not asyncio.run(keyring_locked())  # sem busctl
    command = tmp_path / "busctl"
    command.write_text(f"#!/bin/sh\necho '{answer}'\n", encoding="utf-8")
    command.chmod(0o755)
    assert asyncio.run(keyring_locked()) is locked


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
