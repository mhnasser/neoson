import base64
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx2
import pytest

from neoson_contracts.api.v1.actions import ActionResponse
from neoson_contracts.api.v1.messages import MessageResponse
from neoson_contracts.api.v1.voice import VoiceResponse
from neoson_contracts.events.v1.robot import RobotState, VoiceCompleted, VoiceEvent
from neoson_robot import face
from neoson_robot.approval_text import TOO_LONG, describe
from neoson_robot.client import GatewayError
from neoson_robot.fake_devices import FakeCapture, FakePlayback, silent_wav
from neoson_robot.touch_voice import (
    CHECKING,
    FETCH_FAILED,
    NOT_CONTINUED,
    NOTE_SECONDS,
    PANEL_SECONDS,
    REST_SECONDS,
    TAP_GUARD_SECONDS,
    ApprovalPanel,
    ContinuousRobot,
    StatusDisplay,
    gateway_ready,
)
from neoson_robot.voice_controller import Feedback, Outcome, VoiceController
from neoson_robot.wake import (
    FOLLOW_UP_FRAMES,
    NO_SPEECH_FRAMES,
    SpokenRequest,
    WakeListener,
)


class OfflineGateway:
    calls = 0

    def events(self, *args: Any) -> Iterator[VoiceEvent]:
        self.calls += 1
        raise GatewayError("Erro de teste", code="offline")
        yield


def runtime(
    ready: Callable[[], bool],
) -> tuple[ContinuousRobot, FakeCapture, OfflineGateway, list[Callable[[], None]]]:
    capture, play, display, gateway = (
        FakeCapture(),
        FakePlayback(),
        StatusDisplay(),
        OfflineGateway(),
    )
    control = VoiceController(capture, play, display, gateway)
    jobs: list[Callable[[], None]] = []
    return (
        ContinuousRobot(control, display, ready, start=jobs.append),
        capture,
        gateway,
        jobs,
    )


def test_backoff_is_bounded_and_recovery_does_not_send_voice() -> None:
    connected = [False]
    robot, capture, gateway, jobs = runtime(lambda: connected[0])
    assert [robot.check() for _ in range(8)] == [1, 2, 4, 8, 16, 30, 30, 30]
    assert not robot.activate()
    connected[0] = True
    assert robot.check() == 10
    assert robot.display.text() == ""  # em repouso o peito volta ao uso
    assert capture.calls == gateway.calls == len(jobs) == 0
    connected[0] = False
    assert robot.check() == 1


class Mic:
    def __init__(self, frames: int) -> None:
        self.frames, self.cleared = frames, 0

    def frame(self, timeout: float = 1.0) -> bytes | None:
        if not self.frames:
            return None
        self.frames -= 1
        return b"\0" * 2560

    def clear(self) -> None:
        self.cleared += 1


class Detector:
    last = 0.93

    def __init__(self) -> None:
        self.resets = 0

    def hit(self, frame: bytes) -> bool:
        return True  # toda escuta "ouviu" a wake word

    def reset(self) -> None:
        self.resets += 1


def listener(robot: ContinuousRobot) -> tuple[WakeListener, Mic, Detector]:
    mic, detector = Mic(10), Detector()
    return WakeListener(mic, detector, SpokenRequest(mic), robot), mic, detector


def test_one_turn_at_a_time_no_queue_and_no_retry_after_connection_loss() -> None:
    robot, capture, gateway, jobs = runtime(lambda: True)
    robot.check()
    wake, mic, detector = listener(robot)
    assert wake.step()
    assert len(jobs) == 1
    assert not wake.step()  # turno em andamento: a wake word não enfileira outro
    assert len(jobs) == 1
    jobs.pop()()
    assert capture.calls == gateway.calls == 1
    assert not robot.online.is_set()
    assert not wake.step()  # offline: ouvir a frase não grava nem reenvia
    assert not jobs and gateway.calls == 1
    robot.check()
    assert wake.step() and len(jobs) == 1
    # Depois de cada turno o que o microfone ouviu (inclusive a resposta) é jogado fora.
    assert mic.cleared == detector.resets == 2


def test_each_wake_leaves_one_line_with_the_score_only(
    capsys: pytest.CaptureFixture[str],
) -> None:
    robot, _, _, jobs = runtime(lambda: True)
    robot.check()
    wake, _, _ = listener(robot)

    assert wake.step()
    assert not wake.step()  # turno em andamento: não abriu pedido, não conta

    assert len(jobs) == 1
    assert capsys.readouterr().err == "neoson-robot: acordou; nota 0.93\n"


class Turns:
    """Controlador falso: cada turno devolve o próximo resultado do roteiro."""

    def __init__(self, request: SpokenRequest, *feedback: Feedback) -> None:
        self.request, self.feedback = request, list(feedback)
        self.patience: list[int] = []

    def interact(self, activated: bool, cancelled: Any = None) -> Outcome:
        self.patience.append(self.request.patience)
        return Outcome(RobotState.IDLE, self.feedback.pop(0))


def test_after_an_answer_it_keeps_listening_without_the_wake_word() -> None:
    mic, detector = Mic(10), Detector()
    request = SpokenRequest(mic)
    turns = Turns(request, Feedback.NONE, Feedback.NONE, Feedback.CANCELLED)
    robot = ContinuousRobot(turns, StatusDisplay(), lambda: True, start=lambda w: w())  # type: ignore[arg-type]
    robot.check()
    wake = WakeListener(mic, detector, request, robot)

    assert wake.step()

    # 1 pedido pela wake word, 2 pela janela de conversa; o 3º não ouviu ninguém.
    assert turns.patience == [NO_SPEECH_FRAMES, FOLLOW_UP_FRAMES, FOLLOW_UP_FRAMES]
    assert request.patience == NO_SPEECH_FRAMES and not robot.answered
    assert mic.cleared == detector.resets == 3  # a própria resposta nunca é ouvida

    # Falha ou pedido de aprovação não abrem a janela.
    for feedback in (Feedback.ERROR, Feedback.APPROVAL):
        turns.feedback = [feedback]
        assert wake.step() and not turns.feedback and not robot.answered


@pytest.mark.parametrize("tts_failed", [False, True])
def test_farewell_returns_to_wake_word_and_a_new_call_can_start_again(
    tts_failed: bool,
) -> None:
    response = VoiceResponse(
        run_id=uuid4(),
        session_id=uuid4(),
        text="Até mais!",
        status="completed",
        end_conversation=True,
        audio_status="synthesis_failed" if tts_failed else "ready",
        audio_base64=None if tts_failed else base64.b64encode(silent_wav()).decode(),
    )

    class Gateway:
        def events(self, *args: Any) -> Iterator[VoiceEvent]:
            yield VoiceCompleted(result=response)

    capture, playback, display = FakeCapture(), FakePlayback(), StatusDisplay()
    controller = VoiceController(capture, playback, display, Gateway())
    robot = ContinuousRobot(controller, display, lambda: True, start=lambda w: w())
    robot.check()
    wake, mic, detector = listener(robot)
    assert wake.step()
    assert capture.calls == 1 and playback.calls == (0 if tts_failed else 1)
    assert not robot.answered and robot.available() and not robot.stop.is_set()
    assert wake.request.patience == NO_SPEECH_FRAMES
    assert mic.cleared == detector.resets == 1
    assert controller.session_id == response.session_id
    # O próximo chamado mantém o histórico e pode abrir uma nova janela.
    response.end_conversation = False
    response.audio_status = "ready"
    response.audio_base64 = base64.b64encode(silent_wav()).decode()
    assert robot.activate() and robot.answered and capture.calls == 2


def test_screen_choice_of_the_answer_goes_to_the_window() -> None:
    response = VoiceResponse(
        run_id=uuid4(),
        session_id=uuid4(),
        text="Olha só.",
        status="completed",
        screen="camera",
        audio_base64=base64.b64encode(silent_wav()).decode(),
    )

    class Gateway:
        def events(self, *args: Any) -> Iterator[VoiceEvent]:
            yield VoiceCompleted(result=response)

    capture, playback, display = FakeCapture(), FakePlayback(), StatusDisplay()
    controller = VoiceController(capture, playback, display, Gateway())
    screen = face.ScreenControl()
    robot = ContinuousRobot(
        controller, display, lambda: True, start=lambda w: w(), screen=screen
    )
    robot.check()
    assert robot.activate()
    assert screen.requests.get_nowait() == "camera" and screen.requests.empty()


def test_offline_or_stopped_robot_never_wakes() -> None:
    robot, capture, gateway, jobs = runtime(lambda: False)
    wake, mic, detector = listener(robot)
    robot.check()
    assert not wake.step()
    robot.stop.set()
    wake.run()  # sai na hora, sem ler o microfone
    assert mic.frames == 9
    assert not jobs and capture.calls == gateway.calls == 0
    assert detector.resets == 0  # o detector não é zerado só por estar ocupado


@pytest.mark.parametrize("state", list(RobotState))
@pytest.mark.parametrize("feedback", list(Feedback))
def test_chest_gets_short_fixed_ascii_states_with_expiry(
    state: RobotState, feedback: Feedback, tmp_path: Path
) -> None:
    from neoson_robot.chest_display import WIDTH, encode, read_status

    path = tmp_path / "status"
    display = StatusDisplay(path, clock=lambda: 1000.0)
    display.show(state, feedback)
    text = display.text()
    assert text.isascii() and len(text) <= WIDTH and b"?" not in encode(text)
    if feedback is Feedback.APPROVAL:
        assert text == "Aprove na tela"
    shown = read_status(path, 1000.5)
    assert shown == (text or None)  # repouso: nada, o peito mostra o uso
    assert read_status(path, 1000.0 + 121) is None  # nenhum estado fica preso


def test_face_follows_each_state_for_as_long_as_the_chest_shows_it() -> None:
    calls: list[tuple[str, float]] = []
    display = StatusDisplay(face=lambda state, seconds: calls.append((state, seconds)))

    display.show(RobotState.LISTENING)
    display.show(RobotState.ERROR, Feedback.ERROR)
    display.show(RobotState.IDLE, Feedback.APPROVAL)  # aviso do peito, não do rosto

    assert calls == [("listening", 120.0), ("error", 5.0), ("idle", 0.0)]


def test_stop_cancels_pending_turn_without_capture() -> None:
    robot, capture, gateway, jobs = runtime(lambda: True)
    robot.check()
    robot.activate()
    robot.stop.set()
    jobs.pop()()
    assert capture.calls == gateway.calls == 0
    assert not robot.activate()


def test_tk_adapter_delivers_taps_and_draws_status_on_a_fake_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, canvas = Mock(), Mock()
    canvas.winfo_width.return_value = 800
    canvas.winfo_height.return_value = 480
    canvas.create_text.return_value = 99
    callbacks: list[Callable[[], None]] = []
    root.after.side_effect = lambda delay, work: callbacks.append(work)
    action, status = Mock(), Mock(return_value="Ouvindo")
    clock = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    canvas.coords.side_effect = lambda *args: clock.__setitem__(0, 100.005)

    def loop() -> None:
        bindings = {call.args[0]: call.args[1] for call in canvas.bind.call_args_list}
        bindings["<ButtonPress-1>"](SimpleNamespace(x=200, y=240))
        for x in (200, 440, 200, 440):  # esfregar com o mouse, em janela
            bindings["<B1-Motion>"](SimpleNamespace(x=x, y=240))
        bindings["<ButtonRelease-1>"](None)
        callbacks.pop(0)()

    root.mainloop.side_effect = loop
    monkeypatch.setitem(
        sys.modules,
        "tkinter",
        SimpleNamespace(
            Tk=lambda: root,
            Canvas=lambda *args, **kwargs: canvas,
            TclError=RuntimeError,
        ),
    )
    monkeypatch.setattr("neoson_robot.face.signal.signal", lambda *args: None)
    face.run_window(face.Animator(), 30, False, 0, on_action=action, status=status)
    assert action.call_args.args[0] == "carinho"
    canvas.itemconfigure.assert_any_call(99, text="Ouvindo")
    # Um quadro: o status e a espessura de cada traço (boca e três "z") por camada.
    assert canvas.itemconfigure.call_count == 1 + 4 * len(face.LAYERS)
    assert root.after.call_args.args[0] == 28  # 33 ms menos os 5 ms de desenho


def test_corner_tap_toggles_presence_and_the_mark_shows_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, canvas = Mock(), Mock()
    canvas.winfo_width.return_value = 800
    canvas.winfo_height.return_value = 480
    canvas.create_oval.return_value = 7
    callbacks: list[Callable[[], None]] = []
    root.after.side_effect = lambda delay, work: callbacks.append(work)

    class Switch:
        enabled = True

        def toggle(self) -> bool:
            self.enabled = not self.enabled
            return self.enabled

    switch = Switch()

    def loop() -> None:
        bindings = {call.args[0]: call.args[1] for call in canvas.bind.call_args_list}
        bindings["<ButtonPress-1>"](SimpleNamespace(x=780, y=20))  # canto do indicador
        bindings["<ButtonRelease-1>"](None)
        callbacks.pop(0)()

    root.mainloop.side_effect = loop
    monkeypatch.setitem(
        sys.modules,
        "tkinter",
        SimpleNamespace(
            Tk=lambda: root,
            Canvas=lambda *args, **kwargs: canvas,
            TclError=RuntimeError,
        ),
    )
    monkeypatch.setattr("neoson_robot.face.signal.signal", lambda *args: None)
    face.run_window(face.Animator(), 30, False, 0, presence=switch)
    assert switch.enabled is False
    canvas.itemconfigure.assert_any_call(7, fill=face.PAUSED)


@pytest.mark.parametrize(
    "content, status_code, expected",
    [
        (b'{"status":"ready"}', 200, True),
        (b'{"status":"ready"}', 503, False),
        (b"[]", 200, False),
        (b" " * 5000 + b'{"status":"ready"}', 200, False),
    ],
)
def test_health_response_is_bounded_and_does_not_send_audio(
    content: bytes,
    status_code: int,
    expected: bool,
) -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/v1/health/ready"
        assert not request.content
        return httpx2.Response(status_code, content=content)

    with httpx2.Client(
        base_url="http://gateway.test", transport=httpx2.MockTransport(reply)
    ) as http:
        assert gateway_ready(http) == expected


RUN = uuid4()


def pending_action(**changes: object) -> ActionResponse:
    data: dict[str, object] = {
        "id": uuid4(),
        "run_id": RUN,
        "session_id": uuid4(),
        "tool": "calendar_create",
        "arguments": {"title": "Dentista", "start": "2026-11-20T10:00:00+00:00"},
        "fingerprint": "f" * 64,
        "expires_at": datetime.now(UTC) + timedelta(minutes=10),
        "state": "pending",
        "tool_description": "Propõe compromisso sem convidados. Destino: sandbox",
    }
    data.update(changes)
    return ActionResponse.model_validate(data)


class FakeApprovals:
    def __init__(self, *actions: ActionResponse, failing: bool = False) -> None:
        self.actions = list(actions)
        self.failing = failing
        self.calls: list[object] = []

    def for_run(self, run_id: UUID) -> list[ActionResponse]:
        self.calls.append("for_run")
        if self.failing:
            raise GatewayError("Não foi possível falar com o gateway.", code="offline")
        return [a for a in self.actions if a.run_id == run_id]

    def decide(self, action_id: UUID, approve: bool) -> ActionResponse:
        self.calls.append(("decide", approve))
        (action,) = [a for a in self.actions if a.id == action_id]
        self.actions.remove(action)
        state = "approved" if approve else "denied"
        return action.model_copy(update={"state": state})

    def resume(self, action_id: UUID) -> ActionResponse:
        self.calls.append("resume")
        return pending_action(id=action_id, state="completed")

    def finish(self, action_id: UUID) -> MessageResponse:
        self.calls.append("finish")
        return MessageResponse(run_id=uuid4(), text="", status="completed")


def panel(
    client: FakeApprovals,
) -> tuple[ApprovalPanel, list[float], list[Callable[[], None]]]:
    clock = [0.0]
    jobs: list[Callable[[], None]] = []
    return ApprovalPanel(client, start=jobs.append, clock=lambda: clock[0]), clock, jobs


def test_panel_shows_the_request_and_an_approval_runs_once() -> None:
    client = FakeApprovals(pending_action())
    screen, clock, jobs = panel(client)
    assert screen.view() is None and not screen.active()
    screen.refresh(RUN)
    shown = screen.view()
    assert shown is not None and shown[1]
    for part in ("calendar_create", "Destino: sandbox", "title: Dentista", "Vale até"):
        assert part in shown[0]
    screen.choose(True)  # logo que aparece: toque acidental não decide
    assert not jobs
    clock[0] = 1.5
    screen.choose(True)
    screen.choose(True)
    screen.choose(False)
    assert len(jobs) == 1
    assert screen.view() == ("Enviando sua decisão…", False)
    jobs.pop()()
    assert client.calls == ["for_run", ("decide", True), "resume", "for_run", "finish"]
    assert screen.view() == ("Pronto, feito.", False)
    screen.choose(True)
    assert not jobs
    clock[0] = 10
    assert screen.view() is None


def test_deny_never_resumes_and_the_next_request_is_shown() -> None:
    first, second = pending_action(), pending_action(tool="email_draft")
    client = FakeApprovals(first, second)
    screen, clock, jobs = panel(client)
    screen.refresh(RUN)
    clock[0] = 2
    screen.choose(False)
    jobs.pop()()
    assert "resume" not in client.calls and ("decide", False) in client.calls
    # O desfecho não fica escondido atrás da próxima ação.
    assert screen.view() == ("Negado. Nada foi feito.", False)
    screen.choose(True)
    clock[0] += NOTE_SECONDS
    shown = screen.view()
    assert shown is not None and shown[1] and "email_draft" in shown[0]
    screen.choose(True)  # a próxima também espera o primeiro segundo
    assert not jobs
    clock[0] += 1
    screen.choose(True)
    assert len(jobs) == 1


@pytest.mark.parametrize(
    "result, expected",
    [
        ("Esse horário já passou.", "Esse horário já passou."),
        ("ordem\u202etrocada", "ordem\\u202etrocada"),
        ("palavra " * 100, "…"),
        (None, "Pronto, feito."),
    ],
)
def test_the_tool_tells_what_happened(result: str | None, expected: str) -> None:
    class Telling(FakeApprovals):
        def resume(self, action_id: UUID) -> ActionResponse:
            done = pending_action(id=action_id, state="completed")
            return done.model_copy(update={"result": result})

    screen, clock, jobs = panel(Telling(pending_action()))
    screen.refresh(RUN)
    clock[0] = 2
    screen.choose(True)
    jobs.pop()()
    shown = screen.view()
    assert shown is not None and shown[0].endswith(expected) and not shown[1]
    assert len(shown[0]) <= 300


def approve(client: FakeApprovals) -> tuple[ApprovalPanel, list[float]]:
    screen, clock, jobs = panel(client)
    screen.refresh(RUN)
    clock[0] = 2
    screen.choose(True)
    jobs.pop()()
    return screen, clock


def test_the_rest_of_the_request_is_answered_after_the_approval() -> None:
    seen: list[tuple[str, bool] | None] = []

    class More(FakeApprovals):
        def finish(self, action_id: UUID) -> MessageResponse:
            seen.append(screen.view())  # enquanto o modelo trabalha
            return MessageResponse(
                run_id=uuid4(), text="Dia 3 cai\nnum domingo.", status="completed"
            )

    screen, clock, jobs = panel(More(pending_action()))
    screen.refresh(RUN)
    clock[0] = 2
    screen.choose(True)
    jobs.pop()()

    assert seen == [(f"Pronto, feito.\n{CHECKING}", False)]
    assert screen.view() == ("Pronto, feito.\nDia 3 cai num domingo.", False)
    clock[0] += REST_SECONDS + 1
    assert not screen.active()


def test_the_rest_of_the_request_can_need_another_yes() -> None:
    other = uuid4()

    class Another(FakeApprovals):
        def finish(self, action_id: UUID) -> MessageResponse:
            if ("decide", False) in self.calls:  # negada: nada a continuar
                raise GatewayError("fechado", status_code=409)
            self.actions.append(pending_action(run_id=other))
            return MessageResponse(run_id=other, text="x", status="needs_approval")

    client = Another(pending_action())
    screen, clock = approve(client)

    assert screen.view() == ("Pronto, feito.", False)
    clock[0] += NOTE_SECONDS + 0.1
    shown = screen.view()
    assert shown is not None and shown[1]
    clock[0] += TAP_GUARD_SECONDS
    screen.start = lambda work: work()
    screen.choose(False)
    assert ("decide", False) in client.calls and not client.actions


@pytest.mark.parametrize(
    ("status", "note"), [(409, "Pronto, feito."), (404, "Pronto, feito."), (None, None)]
)
def test_the_outcome_stays_when_there_is_nothing_to_go_on_with(
    status: int | None, note: str | None
) -> None:
    class Closed(FakeApprovals):
        def finish(self, action_id: UUID) -> MessageResponse:
            raise GatewayError("fechado", status_code=status)

    screen, _ = approve(Closed(pending_action()))

    assert screen.view() == (note or f"Pronto, feito.\n{NOT_CONTINUED}", False)


def test_the_request_goes_on_only_after_its_last_action() -> None:
    client = FakeApprovals(pending_action(), pending_action())
    approve(client)
    assert "finish" not in client.calls


def test_long_expired_or_unreachable_requests_get_no_buttons() -> None:
    long = FakeApprovals(pending_action(arguments={"body": "x" * 2000}))
    screen, clock, jobs = panel(long)
    screen.refresh(RUN)
    clock[0] = 2
    assert screen.view() == (TOO_LONG, False)
    screen.choose(True)
    assert not jobs and long.calls == ["for_run"]
    clock[0] = 30  # sem botões, o painel sai logo: na tela, ele calaria a escuta
    assert not screen.active()

    gone = pending_action(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    screen, _, _ = panel(FakeApprovals(gone))
    screen.refresh(RUN)
    assert screen.view() is None

    screen, clock, _ = panel(FakeApprovals(failing=True))
    screen.refresh(RUN)
    assert screen.view() == (FETCH_FAILED, False)
    clock[0] = 10
    assert screen.view() is None


def test_an_unanswered_request_gives_the_ears_back() -> None:
    screen, clock, jobs = panel(FakeApprovals(pending_action()))
    screen.refresh(RUN)
    clock[0] = PANEL_SECONDS
    assert screen.active()
    clock[0] += 1
    assert not screen.active()
    screen.choose(True)
    assert not jobs


def at(hour: int, day: int = 31) -> str:
    # Sem fuso: o texto mostra o horário local da máquina, qualquer que seja ela.
    return datetime(2026, 12, day, hour).astimezone().isoformat()


EVENT = {"event_id": "A" * 136, "title": "Dentista", "start": at(14), "end": at(15)}
MAIL = {"message_id": "A" * 136, "sender": "Carlos", "subject": "Quinta às 10h?"}


@pytest.mark.parametrize(
    "tool, arguments, target, expected",
    [
        (
            "calendar_delete",
            EVENT,
            None,
            "excluir este compromisso?|Dentista|das 14:00",
        ),
        ("calendar_delete", EVENT | {"series": True}, None, "Todas as datas somem"),
        (
            "calendar_update",
            EVENT | {"new_start": at(16), "new_end": at(1, 1), "series": False},
            None,
            "alterar este compromisso?|das 14:00 às 15:00|Novo horário: quinta-feira",
        ),
        (
            "calendar_create",
            {
                "title": "Violão",
                "start": at(19),
                "end": at(20),
                "recurrence": {
                    "frequency": "weekly",
                    "days": ["tuesday"],
                    "until": "2199-02-23",
                },
            },
            None,
            "criar este compromisso?|Repete toda semana (ter), até 23/02/2199",
        ),
        (
            "email_reply_draft",
            MAIL | {"body": "Ótimo."},
            None,
            "Carlos|Resposta: Ótimo",
        ),
        ("email_flag", MAIL | {"flagged": False}, None, "deixar de sinalizar"),
        ("email_move", MAIL | {"folder": "archive"}, None, "a pasta archive?"),
        ("memory_save", {"content": "Café", "replaces": 3}, "Chá", "Café|do #3: Chá"),
        ("profile_forget", {"item_id": 2}, None, "não está mais no perfil"),
        (
            "note_save",
            {"category": "Ideias", "title": "T", "text": "x" * 290, "topics": ["a"]},
            None,
            "esta nota em Ideias?|Assuntos: a|xxx",
        ),
    ],
)
def test_known_actions_read_like_a_request_and_fit_the_screen(
    tool: str, arguments: dict[str, object], target: str | None, expected: str
) -> None:
    action = pending_action(
        tool=tool,
        arguments=arguments,
        target=target,
        tool_description="Texto longo para o modelo. " * 12 + "Destino: sandbox",
    )
    text, buttons = describe(action)
    assert buttons and "Destino: sandbox\nVale até" in text
    for part in expected.split("|"):
        assert part in text
    assert "A" * 136 not in text and tool not in text


@pytest.mark.parametrize(
    "arguments",
    [
        EVENT | {"location": "Sala 2"},  # argumento que a tela não conhece
        EVENT | {"start": "amanhã"},
        EVENT | {"start": "0001-01-01T00:00:00+14:00"},
        # O servidor converteria: "false" em False e 0 em 01/01/1970.
        EVENT | {"series": "false"},
        EVENT | {"series": None},
        {key: value for key, value in EVENT.items() if key != "end"},
    ],
)
def test_anything_unexpected_shows_every_value(arguments: dict[str, object]) -> None:
    long = "Texto para o modelo. " * 30
    text, buttons = describe(
        pending_action(
            tool="calendar_delete", arguments=arguments, tool_description=long
        )
    )
    assert buttons and "calendar_delete" in text and long not in text
    assert all(f"{key}: " in text for key in arguments)


@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("email_flag", MAIL | {"flagged": "false"}),
        ("calendar_update", EVENT | {"series": True, "until": 0}),
        ("calendar_update", EVENT | {"new_title": ""}),
        ("memory_save", {"content": "Café", "replaces": True}),
    ],
)
def test_coerced_values_are_never_reworded(
    tool: str, arguments: dict[str, object]
) -> None:
    text, _ = describe(
        pending_action(tool=tool, arguments=arguments, tool_description="Curta.")
    )
    assert text == TOO_LONG or all(f"{key}: " in text for key in arguments)
    assert "Posso" not in text


def test_only_the_spoken_request_is_shown() -> None:
    other = pending_action(run_id=uuid4(), tool="email_draft")
    screen, clock, jobs = panel(FakeApprovals(other))
    screen.refresh(RUN)
    assert screen.view() is None
    clock[0] = 2
    screen.choose(True)
    assert not jobs


def test_hidden_characters_are_escaped_and_wide_text_counts_double() -> None:
    tricky = pending_action(
        arguments={"title": "a\rb\u2028c\td\u202ee\u00a0f", "body": "linha 1\nlinha 2"}
    )
    text, buttons = describe(tricky)
    assert buttons
    assert "a\\u000db\\u2028c\\u0009d\\u202ee\\u00a0f" in text
    assert "body: linha 1\nlinha 2" in text
    assert describe(pending_action(arguments={"body": "a" * 300}))[1]
    forget = pending_action(arguments={"fact_id": 3}).model_copy(
        update={"target": "Gosta de café"}
    )
    assert describe(forget)[0].endswith("fact_id: 3\nTexto atual: Gosta de café")
    assert describe(pending_action(arguments={"body": "\u754c" * 300})) == (
        TOO_LONG,
        False,
    )


def test_gateway_error_on_decision_becomes_a_note() -> None:
    class Refusing(FakeApprovals):
        def resume(self, action_id: UUID) -> ActionResponse:
            raise GatewayError("Ação incompatível com as permissões atuais.")

    screen, clock, jobs = panel(Refusing(pending_action()))
    screen.refresh(RUN)
    clock[0] = 2
    screen.choose(True)
    jobs.pop()()
    shown = screen.view()
    assert shown is not None and "Ação incompatível" in shown[0] and not shown[1]
    assert "finish" not in screen.client.calls  # type: ignore[attr-defined]


def test_voice_is_blocked_while_the_panel_is_on_screen() -> None:
    robot, capture, gateway, jobs = runtime(lambda: True)
    screen, clock, _ = panel(FakeApprovals(pending_action()))
    robot.approvals = screen
    robot.check()
    screen.refresh(RUN)
    assert not robot.available() and not robot.activate()
    wake, _, _ = listener(robot)
    assert not wake.step() and not jobs
    screen._action = None
    assert robot.activate() and len(jobs) == 1


@pytest.mark.parametrize(
    "x, y, expected",
    [(600, 420, True), (200, 420, False), (400, 420, None), (600, 100, None)],
)
def test_buttons_are_large_and_separated(x: int, y: int, expected: bool | None) -> None:
    assert face.choice_at(x, y, 800, 480) is expected


@pytest.mark.parametrize("bottom, fits", [(200, True), (400, False)])
def test_tk_panel_takes_the_positioned_tap_and_blocks_gestures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bottom: int, fits: bool
) -> None:
    root, canvas = Mock(), Mock()
    canvas.winfo_width.return_value = 800
    canvas.winfo_height.return_value = 480
    canvas.bbox.return_value = (24, 24, 776, bottom)  # texto desenhado pelo Tk
    callbacks: list[Callable[[], None]] = []
    root.after.side_effect = lambda delay, work: callbacks.append(work)
    action, choice = Mock(), Mock()
    shown: list[tuple[str, bool] | None] = [("Pedido", True)]

    class SyncThread:
        def __init__(self, target: Callable[..., None], args: tuple[Any, ...]) -> None:
            self.target, self.args, self.daemon = target, args, False

        def start(self) -> None:
            self.target(*self.args)

    def taps(path: Path, sink: Callable[[float, bool], None]) -> None:
        sink(0.0, True)
        sink(0.1, False)

    def loop() -> None:
        bindings = {call.args[0]: call.args[1] for call in canvas.bind.call_args_list}
        callbacks.pop(0)()  # toque do evdev com o painel: não vira gesto
        bindings["<ButtonPress-1>"](SimpleNamespace(x=200, y=240))
        bindings["<ButtonRelease-1>"](SimpleNamespace(x=600, y=420))
        bindings["<ButtonRelease-1>"](SimpleNamespace(x=400, y=100))

    root.mainloop.side_effect = loop
    monkeypatch.setitem(
        sys.modules,
        "tkinter",
        SimpleNamespace(
            Tk=lambda: root,
            Canvas=lambda *args, **kwargs: canvas,
            TclError=RuntimeError,
        ),
    )
    monkeypatch.setattr("neoson_robot.face.signal.signal", lambda *args: None)
    monkeypatch.setattr("neoson_robot.face.read_touches", taps)
    monkeypatch.setattr("neoson_robot.face.threading.Thread", SyncThread)
    face.run_window(
        face.Animator(),
        30,
        False,
        0,
        touch=tmp_path / "event0",
        on_action=action,
        prompt=lambda: shown[0],
        on_choice=choice,
    )
    action.assert_not_called()
    states = [c.kwargs["state"] for c in canvas.itemconfigure.call_args_list[-4:]]
    if fits:
        choice.assert_called_once_with(True)
        assert states == ["normal"] * 4
    else:  # texto passou dos botões: sem botões e sem decisão
        choice.assert_not_called()
        assert states == ["hidden"] * 4
        canvas.itemconfigure.assert_any_call(
            canvas.create_text.return_value, text=face.TOO_TALL
        )


def test_abrupt_exit_keeps_the_code_and_the_message() -> None:
    # Sem os._exit, uma thread em código nativo aborta o processo; com ele, o buffer do
    # stdout e o código de saída precisam chegar ao systemd do mesmo jeito.
    done = subprocess.run(
        [sys.executable, "-m", "neoson_robot.touch_voice", "--gateway-url", "ftp://x"],
        capture_output=True,
        timeout=60,
    )
    assert done.returncode == 1
    assert b"interface de voz" in done.stdout
