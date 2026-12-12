import asyncio
from contextlib import closing
from datetime import UTC, datetime, time
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from neoson_core.engine.echo import EchoEngine
from neoson_core.engine.notifications import Quiet, after_quiet
from neoson_core.infrastructure.db import connect
from neoson_core.memory.notifications import SqliteNotificationStore
from neoson_core.memory.session_store import SqliteConversationStore
from neoson_gateway.app import create_app

SP = ZoneInfo("America/Sao_Paulo")
QUIET = Quiet(time(22, 0), time(7, 0))
TOKEN = "token-de-teste"


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=SP)


def store(tmp_path: Path, limit: int = 10) -> SqliteNotificationStore:
    return SqliteNotificationStore(tmp_path / "neoson.db", SP, QUIET, limit)


def messages(db: Path, session: str) -> list[tuple[str, str]]:
    with closing(connect(db)) as connection:
        rows = connection.execute(
            "SELECT role, content FROM messages WHERE session_id = ? ORDER BY id",
            (session,),
        ).fetchall()
    return [tuple(row) for row in rows]


def test_quiet_hours_cross_midnight_and_can_be_disabled() -> None:
    assert after_quiet(at("2026-12-11 23:00"), QUIET, SP) == at("2026-12-12 07:00")
    assert after_quiet(at("2026-12-12 03:00"), QUIET, SP) == at("2026-12-12 07:00")
    assert after_quiet(at("2026-12-12 07:00"), QUIET, SP) == at("2026-12-12 07:00")
    assert after_quiet(at("2026-12-12 21:59"), QUIET, SP) == at("2026-12-12 21:59")
    lunch = Quiet(time(12, 0), time(13, 0))
    assert after_quiet(at("2026-12-12 12:30"), lunch, SP) == at("2026-12-12 13:00")
    off = Quiet(time(7, 0), time(7, 0))
    assert after_quiet(at("2026-12-12 03:00"), off, SP) == at("2026-12-12 03:00")


def test_reminders_ignore_quiet_and_limit_others_wait(tmp_path: Path) -> None:
    notes = store(tmp_path, limit=2)
    night = at("2026-12-11 23:30")
    high = asyncio.run(notes.create("whatsapp", "Lembrete: remédio", "high", night))
    assert high is not None and high.deliver_after == night
    first = asyncio.run(notes.create("whatsapp", "Resumo", "normal", night))
    assert first is not None and first.deliver_after == at("2026-12-12 07:00")
    second = asyncio.run(
        notes.create("whatsapp", "Outro", "low", at("2026-12-12 10:00"))
    )
    assert second is not None and second.deliver_after == at("2026-12-12 10:00")
    # O dia 12 já tem duas comuns: a terceira passa para o dia seguinte.
    third = asyncio.run(
        notes.create("whatsapp", "Mais um", "normal", at("2026-12-12 11:00"))
    )
    assert third is not None and third.deliver_after == at("2026-12-13 07:00")
    with pytest.raises(ValueError):
        asyncio.run(notes.create("whatsapp", "   ", "high", night))


def test_dedup_key_creates_once(tmp_path: Path) -> None:
    notes = store(tmp_path)
    moment = at("2026-12-12 15:00")
    assert asyncio.run(notes.create("whatsapp", "A", "high", moment, "task:1:x"))
    assert (
        asyncio.run(notes.create("whatsapp", "A", "high", moment, "task:1:x")) is None
    )


def test_claim_returns_due_until_acked_and_ack_is_idempotent(tmp_path: Path) -> None:
    notes = store(tmp_path)
    db = tmp_path / "neoson.db"
    due = asyncio.run(
        notes.create(
            "whatsapp", "Ligar para o dentista", "high", at("2026-12-12 15:00")
        )
    )
    asyncio.run(notes.create("whatsapp", "Depois", "high", at("2026-12-12 18:00")))
    assert due is not None
    now = at("2026-12-12 15:00")
    assert [n.id for n in asyncio.run(notes.claim("whatsapp", now))] == [due.id]
    # Sem ack (a ponte caiu), a mesma notificação volta: a ponte deduplica pelo id.
    assert [n.id for n in asyncio.run(notes.claim("whatsapp", now))] == [due.id]
    session = asyncio.run(notes.ack(due.id, None))
    assert session is not None
    assert messages(db, str(session)) == [("assistant", "Ligar para o dentista")]
    assert asyncio.run(notes.ack(due.id, uuid4())) == session
    assert messages(db, str(session)) == [("assistant", "Ligar para o dentista")]
    assert asyncio.run(notes.claim("whatsapp", now)) == []
    with closing(connect(db)) as connection:
        row = connection.execute(
            "SELECT attempts, acked_at FROM notifications WHERE id = ?", (str(due.id),)
        ).fetchone()
    assert row["attempts"] == 2 and row["acked_at"] is not None
    assert asyncio.run(notes.ack(uuid4(), None)) is None


def test_ack_uses_the_channel_session_only(tmp_path: Path) -> None:
    notes = store(tmp_path)
    db = tmp_path / "neoson.db"
    conversations = SqliteConversationStore(db)
    whatsapp = asyncio.run(conversations.create_session("whatsapp"))
    voice = asyncio.run(conversations.create_session("voice"))
    moment = at("2026-12-12 15:00")
    one = asyncio.run(notes.create("whatsapp", "Um", "high", moment))
    two = asyncio.run(notes.create("whatsapp", "Dois", "high", moment))
    assert one is not None and two is not None
    assert asyncio.run(notes.ack(one.id, whatsapp)) == whatsapp
    other = asyncio.run(notes.ack(two.id, voice))
    assert other not in (None, voice)
    assert messages(db, str(voice)) == []


def test_routes_require_the_owner_token(tmp_path: Path) -> None:
    notes = store(tmp_path)
    created = asyncio.run(
        notes.create("whatsapp", "Teste proativo", "high", datetime.now(UTC))
    )
    assert created is not None
    client = TestClient(create_app(EchoEngine(), TOKEN, notifications=notes))
    body = {"protocol_version": 1, "channel": "whatsapp"}
    assert client.post("/api/v1/notifications/claim", json=body).status_code == 401
    auth = {"Authorization": f"Bearer {TOKEN}"}
    claimed = client.post("/api/v1/notifications/claim", json=body, headers=auth)
    assert claimed.status_code == 200
    (item,) = claimed.json()["items"]
    assert item["id"] == str(created.id) and item["text"] == "Teste proativo"
    acked = client.post(
        f"/api/v1/notifications/{item['id']}/ack",
        json={"protocol_version": 1},
        headers=auth,
    )
    assert acked.status_code == 200 and acked.json()["session_id"]
    missing = client.post(
        f"/api/v1/notifications/{uuid4()}/ack",
        json={"protocol_version": 1},
        headers=auth,
    )
    assert missing.status_code == 404
    wrong = client.post(
        "/api/v1/notifications/claim",
        json={"protocol_version": 1, "channel": "sms"},
        headers=auth,
    )
    assert wrong.status_code == 422


def test_same_day_drops_a_notification_the_daily_limit_would_push_to_tomorrow(
    tmp_path: Path,
) -> None:
    notes = store(tmp_path, limit=1)
    now = at("2026-12-12 10:00")
    assert asyncio.run(notes.create("whatsapp", "primeira", "normal", now)) is not None
    dropped = asyncio.run(
        notes.create("whatsapp", "hoje", "normal", now, dedup_key="a", same_day=True)
    )
    assert dropped is None
    with closing(connect(tmp_path / "neoson.db")) as connection:
        assert (
            connection.execute("SELECT COUNT(*) FROM notifications").fetchone()[0] == 1
        )
    # sem same_day, segue para o dia seguinte; e a dedup_key não ficou gasta
    later = asyncio.run(notes.create("whatsapp", "hoje", "normal", now, dedup_key="a"))
    assert later is not None and later.deliver_after == at("2026-12-13 07:00")
