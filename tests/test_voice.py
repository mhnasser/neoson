import asyncio
import base64
import io
import time
import wave
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from neoson_contracts.api.v1.voice import VoiceResponse
from neoson_contracts.events.v1.robot import VOICE_EVENT, VoiceCompleted
from neoson_core.engine import (
    AgentLoop,
    Budget,
    EchoEngine,
    RiskLevel,
    RunResult,
    RunStatus,
    ToolContext,
    UserMessage,
)
from neoson_core.engine.persistence import SessionNotFound
from neoson_core.engine.voice import (
    SPEECH_TIMES,
    WAV_HEADER_BYTES,
    AudioClip,
    InvalidAudio,
    SpeechUnavailable,
    SpeechUsage,
    VoiceLimits,
    VoicePipeline,
    pcm_wav,
    read_wav,
)
from neoson_core.infrastructure.actions import SqliteActionStore
from neoson_core.infrastructure.config import ConfigError, ServerSettings
from neoson_core.infrastructure.db import connect
from neoson_core.memory.session_store import SqliteConversationStore
from neoson_core.providers.fake import ScriptedProvider, call_tool, reply
from neoson_core.routing.rules import RulesRouter
from neoson_core.tools.conversation import EndConversation, ScreenView
from neoson_core.tools.registry import Tool, ToolOutput, ToolRegistry
from neoson_gateway.app import create_app
from neoson_gateway.composition import NOTE_LIMITS, build_voice, build_voice_notes
from neoson_worker.main import export_vault

PRIVATE = "fala-privada-nao-exportar"
WAV = pcm_wav(b"\x01\x00" * 1600)
HEADERS = {
    "Authorization": "Bearer test-only",
    "Content-Type": "audio/wav",
    "X-Neoson-Activation": "explicit",
}


class Speech:
    def __init__(self) -> None:
        self.inputs: list[AudioClip] = []
        self.outputs: list[str] = []
        self.text = PRIVATE
        self.output = WAV
        self.fault: str | None = None

    async def transcribe(self, audio: AudioClip) -> str:
        self.inputs.append(audio)
        if self.fault == "stt":
            raise RuntimeError(PRIVATE)
        if self.fault == "stt_slow":
            await asyncio.sleep(1)
        return self.text

    async def synthesize(self, text: str) -> bytes:
        self.outputs.append(text)
        if self.fault == "tts":
            raise RuntimeError(PRIVATE)
        if self.fault == "tts_slow":
            await asyncio.sleep(1)
        return self.output


class Engine:
    def __init__(self) -> None:
        self.received: list[UserMessage] = []
        self.result = RunResult(
            uuid4(), "Resposta privada", RunStatus.COMPLETED, session_id=uuid4()
        )
        self.fault: str | None = None

    async def run(self, message: UserMessage) -> RunResult:
        self.received.append(message)
        if self.fault == "missing":
            raise SessionNotFound
        if self.fault == "slow":
            await asyncio.sleep(1)
        if self.fault == "error":
            raise RuntimeError(PRIVATE)
        return self.result


@pytest.fixture
def parts() -> tuple[Engine, Speech, VoicePipeline]:
    engine, speech = Engine(), Speech()
    return engine, speech, VoicePipeline(engine, speech, speech)


def client(pipeline: VoicePipeline) -> TestClient:
    return TestClient(
        create_app(pipeline.engine, "test-only", voice=pipeline), headers=HEADERS
    )


async def audio() -> bytes:
    return WAV


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("tts_failed", [False, True])
def test_farewell_tool_reaches_voice_result_even_if_synthesis_fails(
    stream: bool,
    tts_failed: bool,
) -> None:
    provider = ScriptedProvider([call_tool("end_conversation"), reply("Até mais!")])
    engine = AgentLoop(
        provider,
        RulesRouter("balanced"),
        Budget(3, 5),
        tools=ToolRegistry([EndConversation()]),
    )
    speech = Speech()
    speech.text = "Por hoje é só, até mais!"
    speech.fault = "tts" if tts_failed else None
    pipeline = VoicePipeline(engine, speech, speech)
    with client(pipeline) as http:
        response = http.post(
            "/api/v1/voice/stream" if stream else "/api/v1/voice",
            content=WAV,
            headers={"X-Neoson-Speech": "stream"} if stream else {},
        )
    assert response.status_code == 200
    if stream:
        event = VOICE_EVENT.validate_json(response.content.splitlines()[-1])
        assert isinstance(event, VoiceCompleted)
        value = event.result
    else:
        value = VoiceResponse.model_validate(response.json())
    assert value.end_conversation and value.text == "Até mais!"
    assert value.audio_status == (
        "synthesis_failed" if tts_failed else "streamed" if stream else "ready"
    )


def test_screen_choice_reaches_the_robot_in_the_voice_result() -> None:
    provider = ScriptedProvider(
        [call_tool("screen_view", {"view": "face"}), reply("Voltei.")]
    )
    engine = AgentLoop(
        provider,
        RulesRouter("balanced"),
        Budget(3, 5),
        tools=ToolRegistry([ScreenView()]),
    )
    speech = Speech()
    with client(VoicePipeline(engine, speech, speech)) as http:
        response = http.post("/api/v1/voice", content=WAV)
    assert response.status_code == 200 and response.json()["screen"] == "face"


@pytest.mark.parametrize(("provider", "calls"), [("piper", ["Oi."]), ("openai", [])])
def test_startup_warms_only_local_speech(provider: str, calls: list[str]) -> None:
    speech = Speech()
    pipeline = VoicePipeline(Engine(), speech, speech, tts_provider=provider)

    with client(pipeline):
        deadline = time.monotonic() + 0.5
        while not speech.outputs and time.monotonic() < deadline:
            time.sleep(0.01)  # o aquecimento roda em segundo plano

    # Voz paga (OpenAI) nunca é chamada só para aquecer.
    assert speech.outputs == calls


def test_http_roundtrip_preserves_identity_session_and_audio(
    parts: tuple[Engine, Speech, VoicePipeline],
) -> None:
    engine, speech, pipeline = parts
    session = uuid4()
    response = client(pipeline).post(
        "/api/v1/voice", params={"session_id": str(session)}, content=WAV
    )
    assert response.status_code == 200
    value = VoiceResponse.model_validate(response.json())
    assert (
        value.run_id == engine.result.run_id
        and value.session_id == engine.result.session_id
    )
    assert value.text == engine.result.text and value.audio_status == "ready"
    assert value.protocol_version == 1 and not value.simulated
    assert response.headers["cache-control"] == "no-store"
    assert value.audio_base64 and base64.b64decode(value.audio_base64) == WAV
    assert engine.received == [
        UserMessage(PRIVATE, session, "voice", "http-owner", spoken=True)
    ]
    assert speech.outputs == [engine.result.text]


@pytest.mark.parametrize(
    "headers,status",
    [
        (
            {
                "Authorization": "",
                "Content-Type": "audio/wav",
                "X-Neoson-Activation": "explicit",
            },
            401,
        ),
        (
            {
                "Authorization": "Bearer wrong",
                "Content-Type": "audio/wav",
                "X-Neoson-Activation": "explicit",
            },
            401,
        ),
        ({"X-Neoson-Activation": ""}, 400),
        ({"Content-Type": "audio/mpeg"}, 415),
        ({"Content-Encoding": "gzip"}, 415),
        ({"Content-Length": "-1"}, 400),
        ({"Content-Length": "not-a-number"}, 400),
        ({"Content-Length": "9" * 50}, 413),
    ],
)
def test_rejects_headers_before_provider(
    parts: tuple[Engine, Speech, VoicePipeline], headers: dict[str, str], status: int
) -> None:
    engine, speech, pipeline = parts
    response = client(pipeline).post("/api/v1/voice", content=WAV, headers=headers)
    assert response.status_code == status and not speech.inputs and not engine.received
    assert PRIVATE not in response.text


@pytest.mark.parametrize(
    "data", [b"", b"not wav", WAV[:-2], WAV + b"padding", pcm_wav(b"")]
)
def test_invalid_audio_never_reaches_provider(
    parts: tuple[Engine, Speech, VoicePipeline], data: bytes
) -> None:
    engine, speech, pipeline = parts
    response = client(pipeline).post("/api/v1/voice", content=data)
    assert response.status_code == 422 and not speech.inputs and not engine.received


@pytest.mark.parametrize(
    "channels,width,rate", [(2, 2, 16000), (1, 1, 16000), (1, 2, 8000)]
)
def test_wrong_pcm_format_rejected(channels: int, width: int, rate: int) -> None:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(width)
        out.setframerate(rate)
        out.writeframes(b"\0" * 1600)
    with pytest.raises(InvalidAudio):
        read_wav(buffer.getvalue(), VoiceLimits())


def test_duration_and_stream_size_are_enforced(
    parts: tuple[Engine, Speech, VoicePipeline],
) -> None:
    engine, speech, _ = parts
    pipeline = VoicePipeline(engine, speech, speech, VoiceLimits(max_seconds=0.05))
    assert client(pipeline).post("/api/v1/voice", content=WAV).status_code == 422
    pipeline = VoicePipeline(engine, speech, speech, VoiceLimits(max_bytes=100))
    # No Content-Length: count streamed chunks instead of trusting a declaration.
    response = client(pipeline).post(
        "/api/v1/voice", content=iter([WAV[:50], WAV[50:]])
    )
    assert response.status_code == 413 and not speech.inputs and not engine.received


def test_metadata_is_removed_before_transcription() -> None:
    payload = PRIVATE.encode()
    chunk = (
        b"JUNK"
        + len(payload).to_bytes(4, "little")
        + payload
        + b"\0" * (len(payload) % 2)
    )
    augmented = WAV + chunk
    augmented = (
        augmented[:4] + (len(augmented) - 8).to_bytes(4, "little") + augmented[8:]
    )
    assert read_wav(augmented, VoiceLimits()).wav == WAV
    assert PRIVATE not in repr(read_wav(augmented, VoiceLimits()))


@pytest.mark.parametrize("text", ["", "   ", "a" * 8001])
def test_invalid_transcription_prevents_engine(
    parts: tuple[Engine, Speech, VoicePipeline], text: str, caplog: Any
) -> None:
    engine, speech, pipeline = parts
    speech.text = text
    response = client(pipeline).post("/api/v1/voice", content=WAV)
    assert response.status_code == 503 and not engine.received and not speech.outputs
    assert "Voz falhou: invalid_transcription" in caplog.text


@pytest.mark.parametrize(
    "fault,logged",
    [
        ("stt", "speech_unavailable (RuntimeError)"),
        ("stt_slow", "transcription_timeout"),
        ("error", "voice_execution_failed (RuntimeError)"),
        ("slow", "voice_execution_timeout"),
        ("missing", None),
    ],
)
def test_pre_result_errors_are_safe(
    parts: tuple[Engine, Speech, VoicePipeline],
    fault: str,
    logged: str | None,
    caplog: Any,
) -> None:
    engine, speech, _ = parts
    if fault.startswith("stt"):
        speech.fault = fault
    else:
        engine.fault = fault
    timeout = 0.05 if fault in ("stt_slow", "slow") else 2
    pipeline = VoicePipeline(
        engine, speech, speech, VoiceLimits(timeout_seconds=timeout)
    )
    response = client(pipeline).post("/api/v1/voice", content=WAV)
    assert response.status_code == (404 if fault == "missing" else 503)
    assert PRIVATE not in response.text and PRIVATE not in caplog.text
    assert not speech.outputs
    # Motivo no log do gateway (código e tipo do erro, nunca o conteúdo).
    if logged is not None:
        assert f"Voz falhou: {logged}" in caplog.text


@pytest.mark.parametrize(
    "fault,status",
    [
        ("tts", "synthesis_failed"),
        ("tts_slow", "synthesis_timeout"),
        ("bad_audio", "synthesis_failed"),
    ],
)
def test_tts_failure_keeps_result_without_rerunning_engine(
    parts: tuple[Engine, Speech, VoicePipeline], fault: str, status: str
) -> None:
    engine, speech, _ = parts
    speech.fault = fault
    if fault == "bad_audio":
        speech.output = b"invalid"
    pipeline = VoicePipeline(
        engine,
        speech,
        speech,
        VoiceLimits(timeout_seconds=0.05 if fault == "tts_slow" else 2),
    )
    response = client(pipeline).post("/api/v1/voice", content=WAV)
    assert response.status_code == 200
    data = response.json()
    assert (
        data["run_id"] == str(engine.result.run_id) and data["audio_status"] == status
    )
    assert data["text"] == engine.result.text and data["audio_base64"] is None
    assert len(engine.received) == 1


def test_speech_pronounces_the_name_but_the_text_keeps_the_spelling(
    parts: tuple[Engine, Speech, VoicePipeline],
) -> None:
    engine, speech, pipeline = parts
    text = "Oi, eu sou o NeoSon. NEOSON, neoson e Neo Son; não NeoSonar."
    engine.result = replace(engine.result, text=text)
    response = client(pipeline).post("/api/v1/voice", content=WAV)
    assert response.status_code == 200 and response.json()["text"] == text
    assert speech.outputs == [
        "Oi, eu sou o Néusson. Néusson, Néusson e Néusson; não NeoSonar."
    ]


def test_approval_and_failed_status_remain_explicit(
    parts: tuple[Engine, Speech, VoicePipeline],
) -> None:
    engine, _, pipeline = parts
    for state, expected in (
        (RunStatus.NEEDS_APPROVAL, "needs_approval"),
        (RunStatus.FAILED, "failed"),
    ):
        engine.result = replace(engine.result, status=state)
        response = client(pipeline).post("/api/v1/voice", content=WAV)
        assert response.json()["status"] == expected


def test_busy_rejects_before_read_and_cancellation_releases_slot(
    parts: tuple[Engine, Speech, VoicePipeline],
) -> None:
    engine, _, _ = parts

    async def scenario() -> None:
        entered = asyncio.Event()

        class Waiting(Speech):
            async def transcribe(self, audio: AudioClip) -> str:
                entered.set()
                await asyncio.Event().wait()
                return "unreachable"

        speech = Waiting()
        pipeline = VoicePipeline(engine, speech, speech)
        first = asyncio.create_task(pipeline.process(audio, None, "owner"))
        await entered.wait()

        async def forbidden_load() -> bytes:
            raise AssertionError("busy request must not load audio")

        with pytest.raises(SpeechUnavailable, match="voice_busy"):
            await pipeline.process(forbidden_load, None, "owner")
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        pipeline.transcriber = Speech()
        assert (await pipeline.process(audio, None, "owner")).audio is not None

    asyncio.run(scenario())


def test_upload_timeout_releases_admission(
    parts: tuple[Engine, Speech, VoicePipeline],
) -> None:
    engine, speech, _ = parts
    pipeline = VoicePipeline(engine, speech, speech, VoiceLimits(timeout_seconds=0.1))

    async def slow() -> bytes:
        await asyncio.sleep(1)
        return WAV

    with pytest.raises(SpeechUnavailable, match="voice_upload_timeout"):
        asyncio.run(pipeline.process(slow, None, "owner"))
    assert asyncio.run(pipeline.process(audio, None, "owner")).audio


def test_fake_configuration_is_explicit_and_safe(tmp_path: Path) -> None:
    settings = ServerSettings(
        _env_file=None, llm_provider="echo", env="test", db_path=tmp_path / "db"
    )
    assert build_voice(settings, EchoEngine()) is None
    settings = settings.model_copy(update={"voice_provider": "fake"})
    pipeline = build_voice(settings, EchoEngine())
    assert pipeline is not None
    response = client(pipeline).post("/api/v1/voice", content=WAV)
    assert response.status_code == 200 and response.json()["simulated"] is True
    assert response.json()["text"] == "Teste simulado de voz."
    for change in ({"llm_provider": "openai"}, {"env": "production"}):
        with pytest.raises(ConfigError):
            build_voice(settings.model_copy(update=change), EchoEngine())
    assert not settings.db_path.exists()


def test_disabled_route_does_not_affect_messages() -> None:
    c = TestClient(create_app(EchoEngine(), "test-only"), headers=HEADERS)
    assert c.post("/api/v1/voice", content=WAV).status_code == 404
    assert (
        c.post(
            "/api/v1/messages",
            json={"text": "oi"},
            headers={"Content-Type": "application/json"},
        ).status_code
        == 200
    )


@pytest.mark.parametrize(
    "kind", ["byte_rate", "alignment", "odd_frame", "duplicate_data", "chunk_size"]
)
def test_inconsistent_wav_headers_and_chunks_are_rejected(kind: str) -> None:
    data = bytearray(WAV)
    if kind == "byte_rate":
        data[28:32] = (1).to_bytes(4, "little")
    elif kind == "alignment":
        data[32:34] = (4).to_bytes(2, "little")
    elif kind == "odd_frame":
        data = bytearray(pcm_wav(b"\0" * 3))
    elif kind == "duplicate_data":
        data.extend(b"data" + (2).to_bytes(4, "little") + b"\0\0")
        data[4:8] = (len(data) - 8).to_bytes(4, "little")
    else:
        data[40:44] = (2**32 - 1).to_bytes(4, "little")
    with pytest.raises(InvalidAudio):
        read_wav(bytes(data), VoiceLimits())


def test_voice_keeps_approval_and_privacy_with_real_loop(
    tmp_path: Path, caplog: Any
) -> None:
    class Arguments(BaseModel):
        text: str

    class FakeWrite(Tool[Arguments]):
        name = "fake_write"
        description = "Somente para teste."
        risk = RiskLevel.SENSITIVE_WRITE
        arguments = Arguments

        async def run(self, arguments: Arguments, context: ToolContext) -> ToolOutput:
            raise AssertionError("A fala não é uma concessão de autorização.")

    db = tmp_path / "voice.db"
    engine = AgentLoop(
        ScriptedProvider([call_tool("fake_write", {"text": PRIVATE})]),
        RulesRouter("balanced"),
        Budget(3, 5),
        tools=ToolRegistry([FakeWrite()]),
        store=SqliteConversationStore(db),
        approval_runtime="test-runtime",
    )
    speech = Speech()
    speech.text = "Sim, pode executar. " + PRIVATE
    pipeline = VoicePipeline(engine, speech, speech)
    response = client(pipeline).post("/api/v1/voice", content=WAV)
    assert response.status_code == 200 and response.json()["status"] == "needs_approval"
    pending = SqliteActionStore(db).for_run(
        UUID(response.json()["run_id"]), "http-owner"
    )
    assert len(pending) == 1 and pending[0].state == "pending"
    with closing(connect(db)) as c:
        messages = [row[0] for row in c.execute("SELECT content FROM messages")]
        assert speech.text in messages
        assert all(base64.b64encode(WAV).decode() not in text for text in messages)
        assert all(
            PRIVATE not in row[0]
            for row in c.execute("SELECT payload FROM outbox_events")
        )
    settings = ServerSettings(
        _env_file=None,
        db_path=db,
        vault_path=tmp_path / "vault",
        router_lab_db_path=tmp_path / "missing-lab.db",
    )
    export_vault(settings)
    assert all(
        PRIVATE not in path.read_text(encoding="utf-8")
        for path in settings.vault_path.rglob("*.md")
    )
    assert PRIVATE not in caplog.text


TEXT_LIMITS = VoiceLimits(
    max_bytes=6291456, max_seconds=180, timeout_seconds=120, max_output_seconds=180
)


def test_text_channel_pipeline_accepts_three_minutes() -> None:
    engine, speech = Engine(), Speech()
    pipeline = VoicePipeline(engine, speech, speech, TEXT_LIMITS, channel="http")
    long_audio = pcm_wav(b"\0\0" * 16000 * 180)

    async def load() -> bytes:
        return long_audio

    asyncio.run(pipeline.process(load, None, "owner"))
    assert engine.received[0].channel == "http"
    assert speech.inputs[0].seconds == 180


def test_long_speech_joins_sentences_into_one_clip() -> None:
    engine, speech = Engine(), Speech()
    engine.result = replace(
        engine.result,
        text="Primeira frase longa o bastante. Segunda frase também longa.",
    )
    pipeline = VoicePipeline(
        engine, speech, speech, TEXT_LIMITS, max_speech_chars=1500, long_speech=True
    )
    result = asyncio.run(pipeline.process(audio, None, "owner"))
    assert len(speech.outputs) == 2
    assert result.audio is not None
    assert result.audio.seconds == pytest.approx(0.2)
    assert result.audio_status == "ready"


def test_long_speech_too_long_is_text_only() -> None:
    engine, speech = Engine(), Speech()
    engine.result = replace(engine.result, text="Frase curta. " * 200)
    pipeline = VoicePipeline(
        engine, speech, speech, TEXT_LIMITS, max_speech_chars=1500, long_speech=True
    )
    result = asyncio.run(pipeline.process(audio, None, "owner"))
    assert result.audio is None
    assert result.audio_status == "text_too_long"
    assert speech.outputs == []


def test_long_speech_too_long_still_records_complete_usage() -> None:
    engine, speech = Engine(), Speech()
    engine.result = replace(engine.result, text="Frase curta. " * 200)
    pipeline = VoicePipeline(
        engine, speech, speech, TEXT_LIMITS, max_speech_chars=1500, long_speech=True
    )
    usage: list[SpeechUsage] = []
    replace_usage(pipeline, usage)
    asyncio.run(pipeline.process(audio, None, "owner"))
    assert [u.complete for u in usage] == [True]


def test_long_speech_strips_markdown_and_links_before_synthesis() -> None:
    engine, speech = Engine(), Speech()
    engine.result = replace(
        engine.result,
        text="**Agenda**\n- Pediatra às 13h\n- Veja https://exemplo.com/x\n"
        "Seu filho é Theo (#3, #7).",
    )
    pipeline = VoicePipeline(
        engine, speech, speech, TEXT_LIMITS, max_speech_chars=1500, long_speech=True
    )
    asyncio.run(pipeline.process(audio, None, "owner"))
    sent = " ".join(speech.outputs)
    assert "o link" in sent and "Pediatra às 13h" in sent
    assert not any(mark in sent for mark in ("*", "#", "http")) and "- " not in sent
    assert "Seu filho é Theo." in sent and "7" not in sent


def test_long_speech_failure_on_later_sentence_sends_no_audio() -> None:
    class FailsSecond(Speech):
        async def synthesize(self, text: str) -> bytes:
            if self.outputs:
                raise RuntimeError(PRIVATE)
            return await super().synthesize(text)

    engine, speech = Engine(), FailsSecond()
    engine.result = replace(
        engine.result, text="Primeira frase longa o bastante. Segunda frase também."
    )
    pipeline = VoicePipeline(
        engine, speech, speech, TEXT_LIMITS, max_speech_chars=1500, long_speech=True
    )
    result = asyncio.run(pipeline.process(audio, None, "owner"))
    assert len(speech.outputs) == 1
    assert result.audio is None
    assert result.audio_status == "synthesis_failed"


def test_limits_ceilings() -> None:
    for invalid in (
        {"max_seconds": 181},
        {"max_bytes": 6291457},
        {"max_output_seconds": 181},
    ):
        with pytest.raises(ValueError):
            VoiceLimits(**invalid)
    SpeechUsage("openai", "piper", 180, 0, True)
    with pytest.raises(ValueError):
        SpeechUsage("openai", "piper", 181, 0, True)


def test_transcribe_only_never_runs_engine(
    parts: tuple[Engine, Speech, VoicePipeline],
) -> None:
    engine, speech, pipeline = parts

    async def scenario() -> None:
        assert await pipeline.transcribe(audio) == PRIVATE
        assert engine.received == []
        await pipeline._slots.acquire()
        with pytest.raises(SpeechUnavailable) as busy:
            await pipeline.transcribe(audio)
        assert busy.value.code == "voice_busy"

    asyncio.run(scenario())


def test_long_speech_ignores_extra_wav_chunks() -> None:
    pcm = b"\x01\x00" * 1600
    extra = b"LIST" + (4).to_bytes(4, "little") + b"abcd"
    body = WAV[8:36] + extra + WAV[36:]
    noisy = b"RIFF" + (len(body)).to_bytes(4, "little") + body
    assert read_wav(noisy, VoiceLimits()).wav[WAV_HEADER_BYTES:] == pcm
    engine, speech = Engine(), Speech()
    speech.output = noisy
    engine.result = replace(engine.result, text="Primeira frase longa. Segunda frase.")
    pipeline = VoicePipeline(engine, speech, speech, long_speech=True)
    result = asyncio.run(pipeline.process(audio, None, "owner"))
    assert result.audio is not None
    assert result.audio.wav == pcm_wav(pcm * 2)


def notes_client(
    voice: VoicePipeline, notes: VoicePipeline | None = None
) -> tuple[TestClient, VoicePipeline]:
    notes = notes or build_voice_notes(voice)
    app = create_app(voice.engine, "test-only", voice=voice, voice_notes=notes)
    return TestClient(app, headers=HEADERS), notes


def test_voice_note_route_answers_with_joined_audio(
    parts: tuple[Engine, Speech, VoicePipeline],
) -> None:
    engine, _, voice = parts
    engine.result = replace(
        engine.result,
        text="Primeira frase longa o bastante. Segunda frase também longa.",
    )
    http, _ = notes_client(voice)
    response = http.post("/api/v1/voice/notes", content=WAV)
    assert response.status_code == 200
    value = VoiceResponse.model_validate(response.json())
    assert value.audio_seconds == pytest.approx(0.2)
    assert value.audio_base64 and base64.b64decode(value.audio_base64)[:4] == b"RIFF"
    assert engine.received[0].channel == "http" and engine.received[0].spoken
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("voice_reply", [True, False])
def test_typed_message_goes_as_audio_only_when_the_model_chose_it(
    parts: tuple[Engine, Speech, VoicePipeline], voice_reply: bool
) -> None:
    engine, _, voice = parts
    engine.result = replace(
        engine.result, text="Olá, pessoal!", voice_reply=voice_reply
    )
    http, _ = notes_client(voice)
    response = http.post(
        "/api/v1/messages",
        json={"text": "Me manda um áudio", "channel": "whatsapp"},
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["text"] == "Olá, pessoal!" and not engine.received[0].spoken
    if voice_reply:
        assert base64.b64decode(body["audio_base64"])[:4] == b"RIFF"
        assert body["audio_seconds"] == pytest.approx(0.1)
    else:
        assert body["audio_base64"] is None and body["audio_seconds"] is None


def test_voice_note_long_text_returns_text_only(
    parts: tuple[Engine, Speech, VoicePipeline],
) -> None:
    engine, _, voice = parts
    engine.result = replace(engine.result, text="Frase curta. " * 200)
    http, _ = notes_client(voice)
    value = VoiceResponse.model_validate(
        http.post("/api/v1/voice/notes", content=WAV).json()
    )
    assert value.audio_base64 is None and value.audio_status == "text_too_long"


def test_transcription_route_returns_text_only(
    parts: tuple[Engine, Speech, VoicePipeline],
) -> None:
    engine, _, voice = parts
    usage: list[SpeechUsage] = []
    notes = replace_usage(build_voice_notes(voice), usage)
    http, _ = notes_client(voice, notes)
    response = http.post("/api/v1/voice/transcriptions", content=WAV)
    assert response.status_code == 200
    assert response.json() == {"text": PRIVATE}
    assert response.headers["cache-control"] == "no-store"
    assert engine.received == [] and usage == []


def replace_usage(pipeline: VoicePipeline, usage: list[SpeechUsage]) -> VoicePipeline:
    async def record(run_id: UUID, value: SpeechUsage) -> None:
        usage.append(value)

    pipeline.record_usage = record
    return pipeline


def test_voice_notes_have_own_slot_and_share_adapters(
    parts: tuple[Engine, Speech, VoicePipeline],
) -> None:
    _, _, voice = parts
    notes = build_voice_notes(voice)
    assert notes.transcriber is voice.transcriber
    assert notes.synthesizer is voice.synthesizer
    assert notes._slots is not voice._slots
    assert notes.channel == "http"
    http, _ = notes_client(voice, notes)

    async def hold() -> None:
        await voice._slots.acquire()

    asyncio.run(hold())
    assert http.post("/api/v1/voice/notes", content=WAV).status_code == 200


def test_voice_notes_can_use_the_whatsapp_channel(
    parts: tuple[Engine, Speech, VoicePipeline],
) -> None:
    engine, _, voice = parts
    notes = build_voice_notes(voice, channel="whatsapp")
    http, _ = notes_client(voice, notes)

    assert http.post("/api/v1/voice/notes", content=WAV).status_code == 200
    assert engine.received[0].channel == "whatsapp"


def test_voice_notes_require_explicit_activation_and_wav(
    parts: tuple[Engine, Speech, VoicePipeline],
) -> None:
    http, _ = notes_client(parts[2])
    for path in ("/api/v1/voice/notes", "/api/v1/voice/transcriptions"):
        assert (
            http.post(
                path, content=WAV, headers={"X-Neoson-Activation": ""}
            ).status_code
            == 400
        )
        assert (
            http.post(
                path, content=WAV, headers={"Content-Type": "audio/ogg"}
            ).status_code
            == 415
        )
        big = b"\0" * (NOTE_LIMITS.max_bytes + 1)
        assert http.post(path, content=big).status_code == 413


def test_usage_carries_turn_times() -> None:
    engine, speech = Engine(), Speech()
    pipeline = VoicePipeline(engine, speech, speech, TEXT_LIMITS)
    usage: list[SpeechUsage] = []
    replace_usage(pipeline, usage)
    asyncio.run(pipeline.process(audio, None, "owner"))
    (value,) = usage
    assert set(value.times) == set(SPEECH_TIMES)
    assert value.times["stt_ms"] is not None and value.times["answer_ms"] is not None
