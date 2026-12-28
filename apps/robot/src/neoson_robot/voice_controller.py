"""Captura explícita; display recebe somente estados e avisos fixos."""

import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from threading import Lock
from time import monotonic
from typing import Protocol
from uuid import UUID

from neoson_contracts.api.v1.voice import VoiceResponse
from neoson_contracts.events.v1.robot import (
    RobotState,
    VoiceCompleted,
    VoiceEvent,
    VoiceFailed,
    VoiceProgress,
    VoiceSpeech,
)
from neoson_robot.client import GatewayError
from neoson_robot.voice_client import check_audio, response_audio, speech_audio


class Feedback(StrEnum):
    NONE = "none"
    APPROVAL = "approval_required"
    NO_AUDIO = "audio_unavailable"
    CANCELLED = "cancelled"
    ERROR = "error"
    SIMULATED = "simulated"


class Capture(Protocol):
    simulated: bool

    def record(self, cancelled: Callable[[], bool]) -> bytes: ...
    def stop(self) -> None: ...


class Playback(Protocol):
    def play(self, audio: bytes, cancelled: Callable[[], bool]) -> None: ...
    def stop(self) -> None: ...


class Display(Protocol):
    def show(self, state: RobotState, feedback: Feedback = Feedback.NONE) -> None: ...


class VoiceGateway(Protocol):
    def events(
        self, audio: bytes, session_id: UUID | None, simulated_capture: bool
    ) -> Iterator[VoiceEvent]: ...


class SessionState(Protocol):
    def load(self) -> UUID | None: ...
    def save(self, session_id: UUID) -> None: ...


class Cancelled(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Outcome:
    state: RobotState
    feedback: Feedback
    response: VoiceResponse | None = field(default=None, repr=False)


class VoiceController:
    def __init__(
        self,
        capture: Capture,
        playback: Playback,
        display: Display,
        gateway: VoiceGateway,
        sessions: SessionState | None = None,
        on_expression: Callable[[str], None] | None = None,
    ) -> None:
        self.capture, self.playback, self.display, self.gateway = (
            capture,
            playback,
            display,
            gateway,
        )
        self.sessions = sessions
        # Expressão do rosto pedida por um emoji da frase que vai tocar.
        self.on_expression = on_expression
        self.session_id = sessions.load() if sessions is not None else None
        self.state = RobotState.IDLE
        self._lock = Lock()
        self._stream: Iterator[VoiceEvent] | None = None
        self._show(RobotState.IDLE)

    def _show(self, state: RobotState, feedback: Feedback = Feedback.NONE) -> None:
        self.state = state
        self.display.show(state, feedback)

    def announce(self, audio: bytes, cancelled: Callable[[], bool]) -> None:
        """Fala algo que o NeoSon começou (um lembrete), fora de um turno."""
        self._show(RobotState.SPEAKING)
        try:
            self.playback.play(audio, cancelled)
        finally:
            self.playback.stop()
            self._show(RobotState.IDLE)

    def adopt(self, session_id: UUID) -> None:
        """Conversa em que o lembrete foi gravado: o próximo pedido segue nela."""
        self.session_id = session_id
        if self.sessions is not None:
            self.sessions.save(session_id)

    def interact(
        self, activated: bool, cancelled: Callable[[], bool] | None = None
    ) -> Outcome:
        if not activated:
            return Outcome(self.state, Feedback.NONE)
        if not self._lock.acquire(blocking=False):
            return Outcome(self.state, Feedback.ERROR)
        self._stream = None
        failed = False
        outcome = Outcome(RobotState.ERROR, Feedback.ERROR)
        try:
            outcome = self._interact(cancelled)
        except Exception:
            self.state = RobotState.ERROR
            try:
                self._show(RobotState.ERROR, Feedback.ERROR)
            except Exception:
                pass
        finally:
            try:
                actions = [self.capture.stop, self.playback.stop]
                if self._stream is not None and hasattr(self._stream, "close"):
                    actions.append(self._stream.close)
                for action in actions:
                    try:
                        action()
                    except Exception:
                        failed = True
            finally:
                self._stream = None
                self._lock.release()
        if failed:
            self.state = RobotState.ERROR
            try:
                self._show(RobotState.ERROR, Feedback.ERROR)
            except Exception:
                pass
            return Outcome(RobotState.ERROR, Feedback.ERROR, outcome.response)
        return outcome

    def _interact(self, cancelled: Callable[[], bool] | None) -> Outcome:
        stop = cancelled or (lambda: False)
        result: VoiceResponse | None = None
        heard, first, sentences, slack = 0.0, 0.0, 0, 0.0

        def play(audio: bytes) -> None:
            nonlocal first, sentences, slack
            started = monotonic()
            first = first or started
            self.playback.play(audio, stop)
            sentences += 1
            # Tempo do player além do próprio áudio (WAV 16 kHz mono de 16 bits).
            slack += max(0.0, monotonic() - started - (len(audio) - 44) / 32000)

        try:
            if stop():
                raise Cancelled
            # Falha do indicador impede abrir a captura.
            self._show(RobotState.LISTENING)
            try:
                audio = self.capture.record(stop)
            finally:
                self.capture.stop()
            heard = monotonic()
            if stop():
                raise Cancelled
            check_audio(audio)
            self._show(RobotState.THINKING)
            self._stream = self.gateway.events(
                audio, self.session_id, self.capture.simulated
            )
            played = False
            working: RobotState | None = None  # ferramenta ainda em andamento
            for event in self._stream:
                if stop():
                    raise Cancelled
                if isinstance(event, VoiceProgress):
                    state = RobotState(event.state)
                    tools = (RobotState.USING_TOOL, RobotState.USING_CAMERA)
                    working = state if state in tools else None
                    self._show(state)
                elif isinstance(event, VoiceSpeech):
                    # Toca já; o servidor segue sintetizando as próximas frases.
                    sentence = speech_audio(event)
                    self._show(RobotState.SPEAKING)
                    if event.expression and self.on_expression:
                        self.on_expression(event.expression)
                    play(sentence)
                    played = True
                    if working is not None:
                        self._show(working)  # aviso dito; a boca para até o resultado
                elif isinstance(event, VoiceFailed):
                    if event.error.message == "invalid_transcription":
                        raise Cancelled  # só ruído: ninguém pediu nada
                    raise GatewayError(
                        "Falha no processamento de voz.", event.status_code
                    )
                elif isinstance(event, VoiceCompleted):
                    if result is not None:
                        raise GatewayError("Resultado de voz duplicado.")
                    result = event.result
            if result is None:
                raise GatewayError("Resultado de voz ausente.")
            if result.session_id is not None:
                self.session_id = result.session_id
                if self.sessions:
                    self.sessions.save(result.session_id)
            if stop():
                raise Cancelled
            media = response_audio(result)
            if media is not None:
                self._show(RobotState.SPEAKING)
                play(media)
            if stop():
                raise Cancelled
            if sentences:
                print(
                    f"neoson-robot: fim da fala -> 1º áudio "
                    f"{round((first - heard) * 1000)} ms; frases {sentences}; "
                    f"sobra da reprodução {round(slack * 1000)} ms",
                    file=sys.stderr,
                    flush=True,
                )
            feedback = (
                Feedback.APPROVAL
                if result.status == "needs_approval"
                else Feedback.ERROR
                if result.status == "failed"
                else Feedback.NO_AUDIO
                if not (played or media is not None)
                or result.audio_status not in ("ready", "streamed")
                else Feedback.SIMULATED
                if result.simulated
                else Feedback.NONE
            )
            state = RobotState.ERROR if result.status == "failed" else RobotState.IDLE
            self._show(state, feedback)
            return Outcome(state, feedback, result)
        except (Cancelled, KeyboardInterrupt):
            self._show(RobotState.IDLE, Feedback.CANCELLED)
            return Outcome(RobotState.IDLE, Feedback.CANCELLED, result)
        except Exception as error:
            state = (
                RobotState.OFFLINE
                if isinstance(error, GatewayError) and error.code == "offline"
                else RobotState.ERROR
            )
            # Falha de dispositivo/display é ERROR, não evidência de rede offline.
            if not isinstance(error, GatewayError):
                state = RobotState.ERROR
            self.state = state
            try:
                self._show(state, Feedback.ERROR)
            except Exception:
                pass
            return Outcome(state, Feedback.ERROR, result)
