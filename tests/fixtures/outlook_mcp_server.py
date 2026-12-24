"""Servidor MCP de teste: stdio real, dados fictícios, nenhuma API externa."""

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

parser = argparse.ArgumentParser()
parser.add_argument("--mode", default="ok")
parser.add_argument("--state", type=Path)
args = parser.parse_args()
assert "OPENAI_API_KEY" not in os.environ and "NEOSON_API_TOKEN" not in os.environ
if args.mode == "malformed":
    print("PRIVATE_PROTOCOL_BODY", flush=True)
    raise SystemExit(0)
server = MCPServer("outlook-mcp", version="bad" if args.mode == "version" else "1.33.0")


def record(name: str, payload: dict[str, Any]) -> dict[str, Any]:
    state: dict[str, Any] = {"calls": [], "events": {}}
    if args.state and args.state.exists():
        state = json.loads(args.state.read_text(encoding="utf-8"))
    state["calls"].append({"name": name, "payload": payload})
    if args.state:
        args.state.write_text(json.dumps(state), encoding="utf-8")
    return state


@server.tool()
async def outlook_auth_status() -> dict[str, Any]:
    record("auth", {})
    return {
        "authenticated": args.mode != "unauth",
        "read_only": args.mode == "readonly"
        or os.environ.get("OUTLOOK_MCP_READ_ONLY") == "true",
    }


@server.tool()
async def outlook_whoami() -> dict[str, Any]:
    return {
        "id": "other" if args.mode == "account" else "test-account",
        "email": "PRIVATE_ACCOUNT",
    }


@server.tool()
async def outlook_list_inbox(folder: str, count: int, concise: bool) -> dict[str, Any]:
    record("mail", {"folder": folder, "count": count, "concise": concise})
    if args.mode == "timeout":
        await asyncio.sleep(60)
    if args.mode == "exit":
        os._exit(1)
    if args.mode == "error":
        raise ValueError("PRIVATE_SERVER_ERROR")
    if args.mode == "oversize":
        return {"messages": [], "body": "X" * (1024 * 1024)}
    return {
        "messages": [
            {
                "id": "mail-1",
                "subject": "Atlas",
                "from_email": "sender" + chr(64) + "example.test",
                "received": "2026-11-28T09:00:00Z",
                "body": "PRIVATE_BODY",
                "body_preview": "PRIVATE_PREVIEW",
            }
        ],
        "has_more": False,
    }


@server.tool()
async def outlook_list_events(
    after: str, before: str, count: int, calendar: str, concise: bool
) -> dict[str, Any]:
    record(
        "calendar",
        {"after": after, "before": before, "count": count, "calendar": calendar},
    )
    return {
        "events": [
            {
                "id": "event-1",
                "subject": "Atlas",
                "start": "2026-11-28T09:00:00 (UTC)",
                "end": "2026-11-28T10:00:00 (UTC)",
                "body": "PRIVATE_BODY",
                "type": "occurrence",
                "is_all_day": False,
                "show_as": "busy",
                "response_status": "organizer",
            },
            {
                "id": "event-2",
                "subject": "Convite recusado",
                "start": "2026-11-28T03:00:00 (UTC)",
                "end": "2026-11-29T03:00:00 (UTC)",
                "type": "singleInstance",
                "is_all_day": True,
                "show_as": "busy",
                "response_status": "declined",
            },
            {
                "id": "event-3",
                "subject": "Convite de qualquer um",
                "start": "2026-11-28T12:00:00 (UTC)",
                "end": "2026-11-28T13:00:00 (UTC)",
                "type": "singleInstance",
                "is_all_day": False,
                "show_as": "tentative",
                "response_status": "not_responded",
            },
        ],
        "has_more": True,
    }


@server.tool()
async def outlook_find_event_by_key(key: str, calendar: str) -> dict[str, Any]:
    state = record("find", {"key": key})
    event = state["events"].get(key)
    return {"events": [event] if event else [], "has_more": False}


@server.tool()
async def outlook_get_event(event_id: str) -> dict[str, Any]:
    state = record("get", {"event_id": event_id})
    return next(event for event in state["events"].values() if event["id"] == event_id)


@server.tool()
async def outlook_create_event(
    subject: str,
    start: str,
    end: str,
    timezone: str,
    calendar: str,
    key: str,
    attendees: list[str],
    is_online: bool,
    is_all_day: bool,
    recurrence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {
        "subject": subject,
        "start": start,
        "end": end,
        "attendees": attendees,
        "key": key,
        "id": "created-event",
        "type": "seriesMaster" if recurrence else "singleInstance",
        "recurrence": recurrence,
    }
    state = record("create_event", payload)
    state["events"][key] = payload
    if args.state:
        args.state.write_text(json.dumps(state), encoding="utf-8")
    return {"event_id": "created-event", "status": "created"}


@server.tool()
async def outlook_list_events_delta(
    start: str, end: str, page_size: int
) -> dict[str, Any]:
    state = record("delta", {"start": start, "end": end})
    return {"events": list(state["events"].values()), "has_more": False}


@server.tool()
async def outlook_update_event(
    event_id: str,
    subject: str | None = None,
    start: str | None = None,
    end: str | None = None,
    recurrence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"event_id": event_id, "subject": subject}
    payload |= {"start": start, "end": end, "recurrence": recurrence}
    record("update_event", {k: v for k, v in payload.items() if v is not None})
    if args.mode == "refuse":
        raise ValueError("would discard edited occurrences; nothing was modified")
    return {"status": "updated", "event_id": event_id}


@server.tool()
async def outlook_delete_event(event_id: str) -> dict[str, Any]:
    state = record("delete_event", {"event_id": event_id})
    state["events"] = {
        key: event for key, event in state["events"].items() if event["id"] != event_id
    }
    if args.state:
        args.state.write_text(json.dumps(state), encoding="utf-8")
    return {"status": "deleted", "event_id": event_id}


@server.tool()
async def outlook_create_draft(
    body: str,
    is_html: bool,
    is_markdown: bool,
    to: list[str] | None = None,
    subject: str | None = None,
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    reply_to: list[str] | None = None,
    reply_to_message_id: str | None = None,
    reply_all: bool = False,
) -> dict[str, Any]:
    if reply_to_message_id is not None:
        reply = {"body": body, "reply_to_message_id": reply_to_message_id}
        record("reply_draft", reply | {"reply_all": reply_all})
        # Com Reply-To, o Graph endereça a resposta a outro lugar.
        user = "outro" if args.mode.startswith("redirect") else "sender"
        return {
            "status": "created",
            "draft_id": "reply-draft",
            "to": [user + chr(64) + "example.test"],
            "cc": [],
            "bcc": [],
            "reply_to": [],
        }
    payload = {
        "to": to,
        "subject": subject,
        "body": body,
        "cc": cc,
        "bcc": bcc,
        "reply_to": reply_to,
    }
    record("create_draft", payload)
    if args.mode == "uncertain":
        raise ValueError("PRIVATE_AFTER_EFFECT")
    return {"status": "created", "draft_id": "created-draft", **payload}


@server.tool()
async def outlook_delete_draft(draft_id: str) -> dict[str, Any]:
    record("delete_draft", {"draft_id": draft_id})
    if args.mode == "redirect_kept":
        raise ValueError("PRIVATE_DELETE_FAILED")
    return {"status": "deleted", "draft_id": draft_id}


@server.tool()
async def outlook_read_message(
    message_id: str, format: str, concise: bool
) -> dict[str, Any]:
    record("read_message", {"message_id": message_id})
    subject = "Outro assunto" if args.mode == "changed" else "Atlas"
    sender = "Sender" + chr(64) + "Example.test"  # a caixa difere da lista
    return {"id": message_id, "subject": subject, "from_email": sender}


@server.tool()
async def outlook_flag_message(message_id: str, status: str) -> dict[str, Any]:
    record("flag", {"message_id": message_id, "status": status})
    return {"status": "flagged", "flag_status": status}


@server.tool()
async def outlook_move_message(message_id: str, folder: str) -> dict[str, Any]:
    record("move", {"message_id": message_id, "folder": folder})
    return {"status": "moved", "folder": folder}


server.run(transport="stdio")
