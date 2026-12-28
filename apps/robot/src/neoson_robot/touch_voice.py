"""Rosto que acorda com "Ei NeoSon" e, depois de cada resposta, segue escutando por
~3 s sem a wake word; somente health é repetido, nunca um pedido.

O rosto não mostra texto: o estado (escutando, pensando, falando) vai para o
display do peito e muda a expressão dos olhos, assim como o emoji da frase falada.
O toque só faz o rosto reagir e abre a câmera; a tela só mostra texto no painel
de aprovação. Com o rosto do dono cadastrado, a câmera olha a cada ~10 s para saber
se ele está sozinho na frente do robô antes de falar um lembrete.
"""

import argparse
import json
import os
import signal
import sys
import threading
import time
import unicodedata
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from uuid import UUID

import httpx2

from neoson_contracts.api.v1.actions import ActionResponse
from neoson_contracts.events.v1.robot import RobotState
from neoson_robot.chest_display import default_status_file, write_status
from neoson_robot.client import ApprovalClient, GatewayError
from neoson_robot.config import api_token, gateway_url
from neoson_robot.face import (
    Animator,
    CameraView,
    ScreenControl,
    find_touchscreen,
    run_window,
)
from neoson_robot.pipewire import PipeWirePlayback
from neoson_robot.presence import FOLDER, Blind, Presence, load_presence
from neoson_robot.session_state import FileSessionState
from neoson_robot.voice_client import HttpNotifications, HttpVoiceGateway
from neoson_robot.voice_controller import Feedback, VoiceController
from neoson_robot.wake import (
    MAX_REQUEST_SECONDS,
    MicStream,
    SpokenRequest,
    WakeListener,
    load_wake_word,
)

# Texto do peito (LCD de 16 colunas, só ASCII) e por quantos segundos vale. A
# validade evita estado preso se o robô parar no meio de um turno.
ACTIVE, NOTICE, OFFLINE_SECONDS = 120.0, 5.0, 60.0
LABELS = {
    RobotState.IDLE: ("", 0.0),
    RobotState.LISTENING: ("Escutando...", ACTIVE),
    RobotState.TRANSCRIBING: ("Pensando...", ACTIVE),
    RobotState.THINKING: ("Pensando...", ACTIVE),
    RobotState.USING_TOOL: ("Consultando...", ACTIVE),
    RobotState.USING_CAMERA: ("Olhando...", ACTIVE),
    RobotState.SPEAKING: ("Falando...", ACTIVE),
    RobotState.ERROR: ("Nao consegui", NOTICE),
    RobotState.OFFLINE: ("Sem servidor", OFFLINE_SECONDS),
}
NOTES = {
    Feedback.APPROVAL: ("Aprove na tela", 10.0),
    Feedback.NO_AUDIO: ("Resposta sem som", NOTICE),
}


class StatusDisplay:
    """Estado do robô para o display do peito e para o rosto, nunca conteúdo da
    conversa. O rosto recebe o estado e por quanto tempo ele vale no peito."""

    def __init__(
        self,
        path: Path | None = None,
        clock: Callable[[], float] = time.time,
        face: Callable[[str, float], None] | None = None,
    ) -> None:
        self.path, self.clock, self.face = path, clock, face
        self._lock = threading.Lock()
        self._text = ""

    def show(self, state: RobotState, feedback: Feedback = Feedback.NONE) -> None:
        text, seconds = NOTES.get(feedback) or LABELS[state]
        with self._lock:
            self._text = text
            if self.path is not None:
                write_status(self.path, text, seconds, self.clock())
        if self.face is not None:
            self.face(state, LABELS[state][1])

    def text(self) -> str:
        with self._lock:
            return self._text


def background(work: Callable[[], None]) -> None:
    threading.Thread(target=work, daemon=True).start()


# Linhas que cabem acima dos botões na tela de 7" (fonte 16); maior que isso não
# ganha botões: a tela só aprova o que mostra inteiro.
PANEL_ROWS, PANEL_COLUMNS = 11, 60
TAP_GUARD_SECONDS = 1.0  # toque logo que o painel aparece não decide nada
NOTE_SECONDS = 5.0
TOO_LONG = (
    "O pedido é longo demais para revisar nesta tela. "
    "Aprove ou negue pelo canal autenticado."
)
FETCH_FAILED = "Não consegui buscar o pedido de aprovação."
UNSURE = "Não sei se concluiu. Confira no destino antes de pedir de novo."
RESULTS = {
    "completed": "Pronto, feito.",
    "denied": "Negado. Nada foi feito.",
    "unknown": UNSURE,
    "executing": UNSURE,
}
NOT_DONE = "Não executado: o pedido venceu ou não vale mais."


class Approvals(Protocol):
    def for_run(self, run_id: UUID) -> list[ActionResponse]: ...
    def decide(self, action_id: UUID, approve: bool) -> ActionResponse: ...
    def resume(self, action_id: UUID) -> ActionResponse: ...


def visible(text: str) -> str:
    """Escapa controles, formatação e separadores Unicode; só `\\n` quebra a linha."""
    return "".join(
        ch
        if ch == "\n" or unicodedata.category(ch)[0] not in "CZ" or ch == " "
        else f"\\u{ord(ch):04x}"
        for ch in text
    )


def columns(line: str) -> int:
    # Largos (CJK, emoji) ocupam duas colunas; na dúvida, estimar a mais é seguro.
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in line)


def describe(action: ActionResponse) -> tuple[str, bool]:
    """Texto do painel e se ele cabe inteiro na tela (só então há botões)."""
    lines = [
        "O NeoSon pede sua aprovação para:",
        f"{action.tool}: {action.tool_description or 'sem descrição disponível'}",
        f"Vale até {action.expires_at.astimezone():%H:%M}.",
        "",
    ]
    for key, value in action.arguments.items():
        if not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False)
        lines.append(f"{key}: {value}")
    if action.target is not None:
        lines.append(f"Texto atual: {action.target}")
    text = visible("\n".join(lines))
    rows = sum(max(1, -(-columns(line) // PANEL_COLUMNS)) for line in text.split("\n"))
    return (text, True) if rows <= PANEL_ROWS else (TOO_LONG, False)


class ApprovalPanel:
    """Ação pendente na tela; decide e retoma pela API, uma vez por toque válido."""

    def __init__(
        self,
        client: Approvals,
        *,
        start: Callable[[Callable[[], None]], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.client, self.clock = client, clock
        self.start = start or background
        self._lock = threading.Lock()
        self._run_id: UUID | None = None
        self._action: ActionResponse | None = None
        self._shown_at = 0.0
        self._busy = False
        self._note: tuple[str, float] | None = None

    def _pending(self, run_id: UUID | None) -> ActionResponse | None:
        # Só o pedido que acabou de ser falado; aprovadas sem execução ficam para o
        # canal autenticado.
        if run_id is None:
            return None
        actions = self.client.for_run(run_id)
        return next((a for a in actions if a.state == "pending"), None)

    def refresh(self, run_id: UUID) -> None:
        """Busca a ação pendente do pedido; roda na thread do turno, não na da tela."""
        with self._lock:
            self._run_id = run_id
        try:
            action, note = self._pending(run_id), None
        except GatewayError:
            action, note = None, (FETCH_FAILED, self.clock() + NOTE_SECONDS)
        with self._lock:
            self._action, self._shown_at, self._note = action, self.clock(), note

    def view(self) -> tuple[str, bool] | None:
        with self._lock:
            if self._busy:
                return "Enviando sua decisão…", False
            action = self._action
            if action is not None and action.expires_at <= datetime.now(UTC):
                action = self._action = None
            if action is not None:
                return describe(action)
            if self._note is not None and self.clock() < self._note[1]:
                return self._note[0], False
            return None

    def active(self) -> bool:
        return self.view() is not None

    def choose(self, approve: bool) -> None:
        with self._lock:
            action, run_id = self._action, self._run_id
            if (
                action is None
                or self._busy
                or self.clock() - self._shown_at < TAP_GUARD_SECONDS
                or not describe(action)[1]
            ):
                return
            self._busy = True
        try:
            self.start(lambda: self._send(action, run_id, approve))
        except Exception:
            with self._lock:
                self._busy = False
            raise

    def _send(self, action: ActionResponse, run_id: UUID | None, approve: bool) -> None:
        try:
            result = self.client.decide(action.id, approve)
            if approve:
                result = self.client.resume(action.id)
            note = RESULTS.get(result.state, NOT_DONE)
        except GatewayError as error:
            note = f"Não consegui concluir: {error}"
        try:
            following = self._pending(run_id)  # outra ação do mesmo pedido
        except GatewayError:
            following = None
        with self._lock:
            self._busy = False
            self._action, self._shown_at = following, self.clock()
            self._note = (note, self.clock() + NOTE_SECONDS)


def gateway_ready(http: httpx2.Client) -> bool:
    with http.stream("GET", "/api/v1/health/ready", timeout=3) as response:
        if response.status_code != 200:
            return False
        body = bytearray()
        for chunk in response.iter_bytes(chunk_size=4096):
            if len(body) + len(chunk) > 4096:
                return False
            body.extend(chunk)
        value = json.loads(body)
        return isinstance(value, dict) and value.get("status") == "ready"


class Notices(Protocol):
    def claim(self) -> list[tuple[UUID, bytes]]: ...
    def ack(self, notification_id: UUID, session_id: UUID | None) -> UUID: ...


# Sem rosto cadastrado: qualquer pedido respondido ou toque na tela.
# shortcut: aí qualquer pessoa conta como presente; trocar pela voz verificada do
# dono quando ela existir.
PRESENCE_SECONDS = 600.0


class OwnerWatch(Protocol):
    def owner_alone(self) -> bool: ...


class ContinuousRobot:
    def __init__(
        self,
        controller: VoiceController,
        display: StatusDisplay,
        ready: Callable[[], bool],
        *,
        start: Callable[[Callable[[], None]], None] = background,
        approvals: ApprovalPanel | None = None,
        screen: ScreenControl | None = None,
        notices: Notices | None = None,
        presence: OwnerWatch | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.controller, self.display, self.ready, self.start = (
            controller,
            display,
            ready,
            start,
        )
        self.approvals, self.screen = approvals, screen
        self.notices, self.presence, self.clock = notices, presence, clock
        self.stop = threading.Event()
        self.online = threading.Event()
        self.spoke = threading.Event()  # o WakeListener limpa o que ouviu
        self.answered = False  # abre a janela de conversa do WakeListener
        self._seen: float | None = None
        self._work = threading.Lock()
        self._delay = 1.0
        self.display.show(RobotState.OFFLINE)

    def check(self) -> float:
        if not self._work.acquire(blocking=False):
            return 1.0
        try:
            try:
                ok = self.ready()
            except Exception:
                ok = False
            if ok:
                was_online = self.online.is_set()
                self.online.set()
                self._delay = 1.0
                if not was_online:
                    self.display.show(RobotState.IDLE)
                self._announce()
                return 10.0
            self.online.clear()
            self.display.show(RobotState.OFFLINE)
            delay, self._delay = self._delay, min(30.0, self._delay * 2)
            return delay
        finally:
            self._work.release()

    def seen(self) -> None:
        """Alguém está perto: um pedido foi respondido ou a tela foi tocada."""
        self._seen = self.clock()

    def _present(self) -> bool:
        # Com cadastro, só a câmera decide: desligada pelo gesto ou com falha, os
        # lembretes vão pelo WhatsApp, e um toque na tela não basta.
        if self.presence is not None:
            return self.presence.owner_alone()
        return self._seen is not None and self.clock() - self._seen <= PRESENCE_SECONDS

    def busy(self) -> bool:
        """Turno de voz ou lembrete em andamento: a câmera de presença espera."""
        return self._work.locked()

    def _announce(self) -> None:
        """Fala os lembretes vencidos; roda segurando `_work`, então nenhum turno começa
        no meio. O que não for falado e confirmado a ponte manda pelo WhatsApp."""
        if self.notices is None or not self._present() or self._reviewing():
            return
        try:
            due = self.notices.claim()
        except GatewayError:
            return
        for notification_id, audio in due:
            if self.stop.is_set():
                return
            try:
                self.controller.announce(audio, self.stop.is_set)
            except Exception:
                continue  # sem ack: a ponte manda depois do prazo da voz
            finally:
                self.spoke.set()
            try:
                session = self.notices.ack(notification_id, self.controller.session_id)
            except GatewayError:
                continue
            self.controller.adopt(session)

    def monitor(self) -> None:
        while not self.stop.is_set():
            self.stop.wait(self.check())

    def _reviewing(self) -> bool:
        return self.approvals is not None and self.approvals.active()

    def available(self) -> bool:
        return (
            self.online.is_set()
            and not self.stop.is_set()
            and not self._work.locked()
            and not self._reviewing()
        )

    def activate(self) -> bool:
        if (
            self.stop.is_set()
            or not self.online.is_set()
            or self._reviewing()
            or not self._work.acquire(blocking=False)
        ):
            return False
        self.answered = False

        def turn() -> None:
            view = None
            try:
                outcome = self.controller.interact(True, self.stop.is_set)
                if outcome.response is not None:
                    view = outcome.response.screen
                    self.seen()
                self.answered = outcome.feedback is Feedback.NONE and not (
                    outcome.response is not None and outcome.response.end_conversation
                )
                if outcome.state == RobotState.OFFLINE:
                    self.online.clear()
                elif (
                    outcome.feedback == Feedback.APPROVAL
                    and outcome.response is not None
                    and self.approvals is not None
                ):
                    self.approvals.refresh(outcome.response.run_id)
            finally:
                if self.screen is not None:
                    self.screen.answered(view)
                self._work.release()

        try:
            self.start(turn)
        except Exception:
            self._work.release()
            raise
        return True


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway-url")
    parser.add_argument(
        "--seconds",
        type=float,
        default=12,
        help=f"limite do pedido depois da wake word, até {MAX_REQUEST_SECONDS:.0f} s",
    )
    parser.add_argument(
        "--wake-dir",
        type=Path,
        default=Path.home() / "neoson-wake",
        help="pasta com melspectrogram.onnx, embedding_model.onnx e ei_neoson.onnx",
    )
    parser.add_argument(
        "--wake-threshold",
        type=float,
        default=0.9,
        help="pontuação mínima para acordar (mais alto = menos disparos falsos)",
    )
    parser.add_argument(
        "--state-file", type=Path, default=Path("data/robot-session.json")
    )
    parser.add_argument(
        "--status-file",
        type=Path,
        default=default_status_file(),
        help="estado para o display do peito (padrão em $XDG_RUNTIME_DIR)",
    )
    parser.add_argument(
        "--presence-dir",
        type=Path,
        default=FOLDER,
        help="modelos YuNet/SFace e cadastro do dono (sem cadastro, desligada)",
    )
    parser.add_argument("--windowed", action="store_true")
    args = parser.parse_args(argv)
    runtime = None
    mic = MicStream()
    failed = threading.Event()
    try:
        url = gateway_url(args.gateway_url)
        detector = load_wake_word(args.wake_dir, args.wake_threshold)
        request = SpokenRequest(mic, args.seconds)
        animator = Animator()
        screen = ScreenControl()

        def follow(state: str, seconds: float) -> None:
            animator.follow(state, seconds)
            screen.follow(state)

        display = StatusDisplay(args.status_file, face=follow)
        presence: Presence | None = None
        watch: OwnerWatch | None = None
        try:
            presence = watch = load_presence(args.presence_dir)
        except Exception:
            watch = Blind()
            print(
                "Presença pela câmera com falha: lembretes só pelo WhatsApp."
                " Confira os modelos e o cadastro."
            )
        token = api_token()
        with httpx2.Client(base_url=url, timeout=35, follow_redirects=False) as http:
            controller = VoiceController(
                request,
                PipeWirePlayback(),
                display,
                HttpVoiceGateway(http, token),
                FileSessionState(args.state_file, url),
                on_expression=animator.express,
            )

            def ready() -> bool:
                return gateway_ready(http)

            approvals = ApprovalPanel(ApprovalClient(http, token))
            # O turno roda na thread da escuta, que só volta a ouvir depois dele.
            runtime = ContinuousRobot(
                controller,
                display,
                ready,
                start=lambda work: work(),
                approvals=approvals,
                screen=screen,
                notices=HttpNotifications(http, token),
                presence=watch,
            )
            listener = WakeListener(mic, detector, request, runtime)

            def touched(*_: object) -> None:
                runtime.seen()

            def choose(approve: bool) -> None:
                touched()
                approvals.choose(approve)

            def listen() -> None:
                try:
                    listener.run()
                except Exception:
                    # Microfone ou detector falhou: fecha o rosto e sai com erro
                    # para o systemd reiniciar o serviço.
                    failed.set()
                    os.kill(os.getpid(), signal.SIGTERM)

            mic.start()
            background(runtime.monitor)
            background(listen)
            if presence is not None:
                watcher = presence

                def busy() -> bool:
                    return runtime.busy() or screen.showing_camera

                background(lambda: watcher.run(runtime.stop, busy))
            touch = None if args.windowed else find_touchscreen()
            try:
                run_window(
                    animator,
                    60,
                    not args.windowed,
                    0,
                    touch=touch,
                    camera=CameraView() if touch else None,
                    on_action=touched,
                    prompt=approvals.view,
                    on_choice=choose,
                    screen=screen,
                    presence=presence,
                )
            finally:
                runtime.stop.set()
        if failed.is_set():
            print("A escuta parou: confira o microfone.")
            return 1
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception:
        print(
            "Não foi possível iniciar a interface de voz. "
            "Confira tela, áudio, modelos da wake word e configuração."
        )
        return 1
    finally:
        if runtime is not None:
            runtime.stop.set()
        mic.close()


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    # A escuta e a câmera podem estar em código nativo; fechar o interpretador com essas
    # threads vivas aborta o processo (SIGABRT), e o systemd registra uma falha.
    os._exit(code)
