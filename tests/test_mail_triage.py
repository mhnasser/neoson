"""Triagem de e-mail sem envio: rascunho de resposta, sinalizar e mover."""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from neoson_core.engine.integrations import IntegrationError, MailRef
from neoson_core.engine.tools import RiskLevel, ToolContext
from neoson_core.tools.mail_triage import EmailFlag, EmailMove, EmailReplyDraft
from neoson_core.tools.outlook_mcp import OutlookMCP
from neoson_core.tools.personal_sandbox import (
    DisabledPersonalWriter,
    SqlitePersonalSandbox,
)
from neoson_core.tools.registry import Tool

SERVER = Path(__file__).parent / "fixtures/outlook_mcp_server.py"
SENDER = "sender" + chr(64) + "example.test"
MAIL = MailRef("mail-1", "Atlas", SENDER)
ARGS = {"message_id": "mail-1", "subject": "Atlas", "sender": SENDER}


def adapter(tmp_path: Path, mode: str = "ok") -> OutlookMCP:
    return OutlookMCP(
        [sys.executable, str(SERVER), "--mode", mode, "--state", str(tmp_path / "s")],
        ZoneInfo("America/Sao_Paulo"),
        account_id="test-account",
        write=True,
    )


def calls(tmp_path: Path) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = json.loads(
        (tmp_path / "s").read_text(encoding="utf-8")
    )["calls"]
    return found


def test_every_triage_tool_needs_a_concrete_approval(tmp_path: Path) -> None:
    sandbox = SqlitePersonalSandbox(tmp_path / "sandbox.db")
    tools: tuple[tuple[Tool[Any], dict[str, object]], ...] = (
        (EmailReplyDraft(sandbox), {**ARGS, "body": "Obrigado!"}),
        (EmailFlag(sandbox), {**ARGS, "flagged": True}),
        (EmailMove(sandbox), {**ARGS, "folder": "archive"}),
    )
    for tool, arguments in tools:
        assert tool.risk is RiskLevel.SENSITIVE_WRITE
        parsed = tool.arguments(**arguments)
        refused = asyncio.run(tool.run(parsed, ToolContext(uuid4(), uuid4())))
        assert "aprovada" in refused.summary
        done = asyncio.run(tool.run(parsed, ToolContext(uuid4(), uuid4(), uuid4())))
        assert done.summary.startswith("Simulação: ")


def test_disabled_writer_refuses_triage() -> None:
    with pytest.raises(IntegrationError, match="disabled"):
        asyncio.run(DisabledPersonalWriter().flag(MAIL, True, uuid4()))


def test_mcp_checks_the_message_then_drafts_flags_and_moves(tmp_path: Path) -> None:
    writer = adapter(tmp_path)

    draft = asyncio.run(writer.reply_draft(MAIL, "Obrigado!", uuid4()))
    asyncio.run(writer.flag(MAIL, True, uuid4()))
    asyncio.run(writer.move(MAIL, "archive", uuid4()))

    assert draft.id == "reply-draft"
    names = [c["name"] for c in calls(tmp_path) if c["name"] != "auth"]
    assert names == ["read_message", "reply_draft"] + ["read_message", "flag"] + [
        "read_message",
        "move",
    ]
    payloads = {c["name"]: c["payload"] for c in calls(tmp_path)}
    assert payloads["reply_draft"]["reply_to_message_id"] == "mail-1"
    assert payloads["flag"]["status"] == "flagged"
    assert payloads["move"]["folder"] == "archive"
    # Nunca envia: nem resposta direta nem envio de rascunho.
    assert not {"reply", "send_draft", "send_message"} & set(names)


def test_a_changed_message_is_left_alone(tmp_path: Path) -> None:
    writer = adapter(tmp_path, "changed")

    with pytest.raises(IntegrationError, match="mail_changed"):
        asyncio.run(writer.move(MAIL, "archive", uuid4()))
    assert "move" not in [c["name"] for c in calls(tmp_path)]
    other = MailRef("mail-1", "Atlas", "outro" + chr(64) + "example.test")
    with pytest.raises(IntegrationError, match="mail_changed"):
        asyncio.run(adapter(tmp_path).flag(other, True, uuid4()))


def test_readonly_adapter_cannot_triage(tmp_path: Path) -> None:
    reader = OutlookMCP(
        [sys.executable, str(SERVER), "--state", str(tmp_path / "s")],
        ZoneInfo("America/Sao_Paulo"),
        account_id="test-account",
    )
    with pytest.raises(IntegrationError, match="approval"):
        asyncio.run(reader.flag(MAIL, True, uuid4()))


def test_a_reply_routed_elsewhere_is_undone(tmp_path: Path) -> None:
    writer = adapter(tmp_path, "redirect")

    with pytest.raises(IntegrationError, match="reply_recipients"):
        asyncio.run(writer.reply_draft(MAIL, "Obrigado!", uuid4()))
    deleted = [c["payload"] for c in calls(tmp_path) if c["name"] == "delete_draft"]
    assert deleted == [{"draft_id": "reply-draft"}]


def test_an_unconfirmed_cleanup_says_the_draft_is_still_there(tmp_path: Path) -> None:
    writer = adapter(tmp_path, "redirect_kept")

    with pytest.raises(IntegrationError, match="reply_recipients_kept"):
        asyncio.run(writer.reply_draft(MAIL, "Obrigado!", uuid4()))


@pytest.mark.parametrize(
    "folder",
    [
        "deleteditems",
        "Itens Excluídos",
        "  LIXEIRA ",
        "Lixo Eletrônico",
        "JunkEmail",
        "Deleted   Items",
        "Lixo  eletrônico",
        "Inbox/Itens Excluídos",
        "Projetos\\Spam",
        "AAMkAGI2THVSAAA" + "x" * 30 + "==",
        "AAMkAGI2THVS/AAAxxxxxxxx/xxxxxxxxxxxxx/xxx==",  # id com "/", partes curtas
    ],
)
def test_moving_to_trash_or_by_raw_id_is_refused(folder: str) -> None:
    with pytest.raises(ValueError):
        EmailMove.arguments(**ARGS, folder=folder)
    assert EmailMove.arguments(**ARGS, folder=" Projetos ").folder == "Projetos"


def test_triage_category_is_requested_only_when_turned_on(tmp_path: Path) -> None:
    def categories(write: bool = False, triage: bool = False) -> list[str]:
        mcp = OutlookMCP(
            [sys.executable, str(SERVER)],
            ZoneInfo("America/Sao_Paulo"),
            account_id="test-account",
            write=write,
            triage=triage,
        )
        found: list[str] = json.loads(
            mcp.client.environment["OUTLOOK_MCP_ALLOW_CATEGORIES"]
        )
        return found

    # O servidor recusa subir se o ambiente pede categoria ausente no config.json.
    assert categories() == ["calendar_write", "mail_drafts"]
    assert categories(write=True) == ["calendar_write", "mail_drafts"]
    assert "mail_triage" in categories(write=True, triage=True)
