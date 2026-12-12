"""Lembretes falados pelo robô: a voz vem primeiro e a ponte cobre o resto."""

import asyncio
import base64
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from uuid import UUID

from fastapi.testclient import TestClient

from neoson_core.engine.echo import EchoEngine
from neoson_core.engine.notifications import Notification, Quiet, Urgency
from neoson_core.engine.voice import VoicePipeline
from neoson_core.infrastructure.db import connect
from neoson_core.memory.notifications import SqliteNotificationStore
from neoson_core.providers.fake_speech import FakeSpeech
from neoson_gateway.app import create_app

TOKEN = "token-de-teste"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
OFF = Quiet(time(7, 0), time(7, 0))


def store(tmp_path: Path) -> SqliteNotificationStore:
    return SqliteNotificationStore(tmp_path / "neoson.db", UTC, OFF, 10)


def make(
    notes: SqliteNotificationStore, text: str, urgency: Urgency, at: datetime
) -> UUID:
    made = asyncio.run(notes.create("whatsapp", text, urgency, at))
    assert made is not None
    return made.id


def texts(found: Sequence[Notification]) -> list[str]:
    return [n.text for n in found]


def whatsapp(notes: SqliteNotificationStore, now: datetime) -> list[str]:
    return texts(asyncio.run(notes.claim("whatsapp", now)))


def voice(notes: SqliteNotificationStore, now: datetime) -> list[Notification]:
    return list(asyncio.run(notes.claim_voice(now)))


def test_voice_goes_first_and_whatsapp_covers_what_it_misses(tmp_path: Path) -> None:
    notes = store(tmp_path)
    t0 = datetime.now(UTC)
    first = make(notes, "Lembrete: remédio", "high", t0)
    summary = make(notes, "Resumo do dia", "normal", t0)
    # Só lembretes vão para a voz; o resumo segue pela ponte.
    assert texts(voice(notes, t0 + timedelta(seconds=5))) == ["Lembrete: remédio"]
    assert whatsapp(notes, t0 + timedelta(seconds=10)) == ["Resumo do dia"]
    asyncio.run(notes.ack(summary, None))
    # Com a voz buscando, um lembrete novo espera por ela em vez de ir à ponte.
    make(notes, "Lembrete: água", "high", t0 + timedelta(seconds=20))
    assert whatsapp(notes, t0 + timedelta(seconds=25)) == []
    # A voz parou de buscar (dono saiu): a ponte manda o que ela não pegou.
    assert whatsapp(notes, t0 + timedelta(seconds=60)) == ["Lembrete: água"]
    # Buscado pela voz e sem ack depois do prazo: a ponte manda também.
    assert whatsapp(notes, t0 + timedelta(seconds=130)) == [
        "Lembrete: remédio",
        "Lembrete: água",
    ]
    assert voice(notes, t0 + timedelta(seconds=135)) == []  # nunca fala duas vezes
    old = make(notes, "Lembrete antigo", "high", t0)
    assert voice(notes, t0 + timedelta(minutes=4)) == []  # passou da janela da voz
    assert "Lembrete antigo" in whatsapp(notes, t0 + timedelta(minutes=4))
    assert asyncio.run(notes.ack(old, None)) is not None
    assert asyncio.run(notes.ack(first, None, "voice")) is not None


def test_released_reminder_goes_to_whatsapp_at_once(tmp_path: Path) -> None:
    notes = store(tmp_path)
    t0 = datetime.now(UTC)
    make(notes, "Lembrete: reunião", "high", t0)
    (claimed,) = voice(notes, t0 + timedelta(seconds=1))
    assert whatsapp(notes, t0 + timedelta(seconds=2)) == []
    asyncio.run(notes.release_voice(claimed.id))
    assert whatsapp(notes, t0 + timedelta(seconds=3)) == ["Lembrete: reunião"]


def test_voice_ack_writes_into_the_robot_voice_session(tmp_path: Path) -> None:
    notes = store(tmp_path)
    t0 = datetime.now(UTC)
    reminder = make(notes, "Lembrete: alongar", "high", t0)
    session = asyncio.run(notes.ack(reminder, None, "voice"))
    assert session is not None
    again = make(notes, "Lembrete: beber água", "high", t0)
    assert asyncio.run(notes.ack(again, session, "voice")) == session
    with closing(connect(tmp_path / "neoson.db")) as connection:
        channel = connection.execute(
            "SELECT channel FROM sessions WHERE id = ?", (str(session),)
        ).fetchone()[0]
        said = connection.execute(
            "SELECT content FROM messages WHERE session_id = ? ORDER BY id",
            (str(session),),
        ).fetchall()
    assert channel == "voice"
    assert [row[0] for row in said] == ["Lembrete: alongar", "Lembrete: beber água"]


class Mute(FakeSpeech):
    async def synthesize(self, text: str) -> bytes:
        raise RuntimeError("piper parado")


def test_route_returns_wav_and_releases_when_synthesis_fails(tmp_path: Path) -> None:
    notes = store(tmp_path)
    speech = FakeSpeech()
    app = create_app(
        EchoEngine(),
        TOKEN,
        voice=VoicePipeline(EchoEngine(), speech, speech),
        notifications=notes,
    )
    client = TestClient(app)
    assert client.post("/api/v1/notifications/voice/claim").status_code == 401
    reminder = make(
        notes, "⏰ Lembrete: ligar para o dentista", "high", datetime.now(UTC)
    )
    response = client.post("/api/v1/notifications/voice/claim", headers=AUTH)
    assert response.status_code == 200
    (item,) = response.json()["items"]
    assert item["id"] == str(reminder) and item["audio_seconds"] > 0
    assert base64.b64decode(item["audio_base64"])[:4] == b"RIFF"
    again = client.post("/api/v1/notifications/voice/claim", headers=AUTH)
    assert again.json()["items"] == []
    acked = client.post(
        f"/api/v1/notifications/{reminder}/ack",
        json={"protocol_version": 1, "channel": "voice"},
        headers=AUTH,
    )
    assert acked.status_code == 200

    mute = store(tmp_path / "mudo")
    silent = TestClient(
        create_app(
            EchoEngine(),
            TOKEN,
            voice=VoicePipeline(EchoEngine(), speech, Mute()),
            notifications=mute,
        )
    )
    make(mute, "Lembrete: sair", "high", datetime.now(UTC))
    failed = silent.post("/api/v1/notifications/voice/claim", headers=AUTH)
    assert failed.status_code == 200 and failed.json()["items"] == []
    assert whatsapp(mute, datetime.now(UTC)) == ["Lembrete: sair"]


def test_no_voice_route_without_speech(tmp_path: Path) -> None:
    client = TestClient(create_app(EchoEngine(), TOKEN, notifications=store(tmp_path)))
    response = client.post("/api/v1/notifications/voice/claim", headers=AUTH)
    assert response.status_code in (404, 405)
