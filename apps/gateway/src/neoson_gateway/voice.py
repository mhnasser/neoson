"""Áudio limitado, com resultado JSON ou eventos NDJSON sem conteúdo em progresso."""

import asyncio
import base64
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

from neoson_contracts.api.v1.errors import ErrorResponse
from neoson_contracts.api.v1.messages import MessageStatus
from neoson_contracts.api.v1.voice import TranscriptionResponse, VoiceResponse
from neoson_contracts.events.v1.robot import (
    VOICE_EVENT,
    VoiceCompleted,
    VoiceFailed,
    VoiceProgress,
    VoiceSpeech,
)
from neoson_core.engine import RunStatus
from neoson_core.engine.persistence import SessionNotFound
from neoson_core.engine.voice import (
    InvalidAudio,
    SpeechSink,
    SpeechUnavailable,
    VoiceActivity,
    VoicePipeline,
    VoiceResult,
)
from neoson_gateway.actions import HTTP_OWNER
from neoson_gateway.sandbox import GATE
from neoson_gateway.voice_replay import VoiceReplayGuard

logger = logging.getLogger(__name__)


async def warm_speech(pipeline: VoicePipeline) -> None:
    """Carrega a voz local antes da 1ª fala; voz paga nunca é chamada só para isso."""
    if pipeline.tts_provider != "piper":
        return
    try:
        await pipeline.synthesizer.synthesize("Oi.")
    except Exception:
        logger.warning("Aquecimento da voz falhou.")


def _headers(request: Request, pipeline: VoicePipeline) -> None:
    if request.headers.get("x-neoson-activation") != "explicit":
        raise HTTPException(400, "Ativação explícita obrigatória.")
    if request.headers.get("x-neoson-simulated") == "true" and not pipeline.simulated:
        raise HTTPException(400, "Captura simulada exige servidor simulado.")
    if request.headers.get("content-type", "").lower() != "audio/wav":
        raise HTTPException(415, "Use Content-Type: audio/wav.")
    if request.headers.get("content-encoding", "identity").lower() != "identity":
        raise HTTPException(415, "Áudio comprimido no transporte não é aceito.")
    length = request.headers.get("content-length")
    if length is not None:
        if not length.isascii() or not length.isdecimal():
            raise HTTPException(400, "Tamanho inválido.")
        if len(length) > 10 or int(length) > pipeline.limits.max_bytes:
            raise HTTPException(413, "Áudio acima do limite.")


def _loader(
    pipeline: VoicePipeline, request: Request
) -> Callable[[], Awaitable[bytes]]:
    async def load() -> bytes:
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > pipeline.limits.max_bytes:
                raise HTTPException(413, "Áudio acima do limite.")
            data.extend(chunk)
        return bytes(data)

    return load


async def _process(
    pipeline: VoicePipeline,
    request: Request,
    session: UUID | None,
    activity: Callable[[VoiceActivity], None] | None = None,
    on_speech: SpeechSink | None = None,
) -> VoiceResult:
    load = _loader(pipeline, request)
    # O sandbox não disputa a Pi com a fala: jobs novos esperam, os em curso congelam.
    async with GATE.voice_turn():
        with _speech_errors():
            return await pipeline.process(
                load, session, HTTP_OWNER, activity, on_speech
            )


@contextmanager
def _speech_errors() -> Iterator[None]:
    try:
        yield
    except InvalidAudio:
        raise HTTPException(422, "Áudio inválido ou fora dos limites.") from None
    except SessionNotFound:
        raise HTTPException(404, "Sessão não encontrada.") from None
    except SpeechUnavailable as error:
        # Só o código e o tipo da causa: a mensagem pode trazer a fala do usuário.
        cause = error.__context__
        logger.warning(
            "Voz falhou: %s%s",
            error.code,
            "" if cause is None else f" ({type(cause).__name__})",
        )
        raise HTTPException(503, error.code) from None


def notes_router(
    pipeline: VoicePipeline, auth: Callable[..., Awaitable[None]]
) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["voice"], dependencies=[Depends(auth)])

    @router.post("/voice/notes", response_model=VoiceResponse)
    async def note(
        request: Request, response: Response, session_id: UUID | None = None
    ) -> VoiceResponse:
        _headers(request, pipeline)
        value = await _process(pipeline, request, session_id)
        response.headers["Cache-Control"] = "no-store"
        return _response(value, pipeline)

    @router.post("/voice/transcriptions", response_model=TranscriptionResponse)
    async def transcription(
        request: Request, response: Response
    ) -> TranscriptionResponse:
        _headers(request, pipeline)
        with _speech_errors():
            text = await pipeline.transcribe(_loader(pipeline, request))
        response.headers["Cache-Control"] = "no-store"
        return TranscriptionResponse(text=text)

    return router


def _response(value: VoiceResult, pipeline: VoicePipeline) -> VoiceResponse:
    result = value.result
    statuses: dict[RunStatus, MessageStatus] = {
        RunStatus.COMPLETED: "completed",
        RunStatus.NEEDS_APPROVAL: "needs_approval",
        RunStatus.FAILED: "failed",
    }
    return VoiceResponse(
        run_id=result.run_id,
        session_id=result.session_id,
        text=result.text,
        status=statuses[result.status],
        end_conversation=result.end_conversation,
        screen=result.screen,
        audio_base64=None
        if value.audio is None
        else base64.b64encode(value.audio.wav).decode("ascii"),
        audio_seconds=None if value.audio is None else value.audio.seconds,
        audio_status=value.audio_status,
        simulated=pipeline.simulated,
    )


def voice_router(
    pipeline: VoicePipeline,
    auth: Callable[..., Awaitable[None]],
    replay: VoiceReplayGuard | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["voice"], dependencies=[Depends(auth)])

    async def claim(request: Request) -> None:
        _headers(request, pipeline)
        if replay is not None:
            await asyncio.to_thread(
                replay.claim,
                request.headers.get("x-neoson-request-id"),
                request.headers.get("x-neoson-request-time"),
            )

    @router.post("/voice", response_model=VoiceResponse)
    async def voice(
        request: Request, response: Response, session_id: UUID | None = None
    ) -> VoiceResponse:
        await claim(request)
        value = await _process(pipeline, request, session_id)
        response.headers["Cache-Control"] = "no-store"
        return _response(value, pipeline)

    @router.post("/voice/stream")
    async def stream(
        request: Request, session_id: UUID | None = None
    ) -> StreamingResponse:
        await claim(request)
        queue: asyncio.Queue[
            VoiceProgress | VoiceSpeech | VoiceCompleted | HTTPException
        ] = asyncio.Queue(16)

        def activity(state: VoiceActivity) -> None:
            if not queue.full():
                queue.put_nowait(VoiceProgress(state=state))

        async def speak(index: int, wav: bytes, face: str | None) -> None:
            # Fala nunca é descartada, ao contrário do progresso: espera vaga na fila.
            audio = base64.b64encode(wav).decode("ascii")
            await queue.put(
                VoiceSpeech.model_validate(
                    {"index": index, "audio_base64": audio, "expression": face}
                )
            )

        # Opt-in do cliente: sem o cabeçalho, o stream é o de antes (áudio no fim).
        sink = speak if request.headers.get("x-neoson-speech") == "stream" else None

        async def run() -> None:
            try:
                value = await _process(pipeline, request, session_id, activity, sink)
                await queue.put(VoiceCompleted(result=_response(value, pipeline)))
            except HTTPException as error:
                await queue.put(error)
            except Exception:
                await queue.put(HTTPException(500, "Falha no processamento de voz."))

        task = asyncio.create_task(run())
        try:
            # Valida/admite o corpo antes dos headers 200; erros iniciais mantêm HTTP.
            first = await queue.get()
            if isinstance(first, HTTPException):
                raise first
        except BaseException:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            raise

        async def body() -> AsyncIterator[bytes]:
            current: VoiceProgress | VoiceSpeech | VoiceCompleted | HTTPException = (
                first
            )
            try:
                while True:
                    if isinstance(current, HTTPException):
                        failure = VoiceFailed(
                            status_code=current.status_code,
                            error=ErrorResponse(
                                code="voice_failed", message=str(current.detail)
                            ),
                        )
                        yield VOICE_EVENT.dump_json(failure) + b"\n"
                        break
                    yield VOICE_EVENT.dump_json(current) + b"\n"
                    if isinstance(current, VoiceCompleted):
                        break
                    current = await queue.get()
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

        return StreamingResponse(
            body(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    return router
