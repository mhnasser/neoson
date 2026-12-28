"""Robô fala lembretes sozinho: só com alguém perto, sem travar a wake word."""

import asyncio
import threading
from contextlib import closing
from datetime import UTC, datetime, time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from neoson_contracts.events.v1.robot import RobotState
from neoson_core.engine.echo import EchoEngine
from neoson_core.engine.notifications import Quiet
from neoson_core.engine.voice import VoicePipeline
from neoson_core.infrastructure.db import connect
from neoson_core.memory.notifications import SqliteNotificationStore
from neoson_core.providers.fake_speech import FakeSpeech
from neoson_gateway.app import create_app
from neoson_robot.client import GatewayError
from neoson_robot.fake_devices import FakeCapture, FakeDisplay, FakePlayback, silent_wav
from neoson_robot.presence import Blind
from neoson_robot.session_state import FileSessionState
from neoson_robot.touch_voice import PRESENCE_SECONDS, ContinuousRobot
from neoson_robot.voice_client import HttpNotifications
from neoson_robot.voice_controller import VoiceController
from neoson_robot.wake import SpokenRequest, WakeListener

TOKEN = "token-de-teste"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Gateway:
    def events(self, *args: Any) -> Any:
        raise AssertionError("nenhum turno de voz neste teste")


def robot_with(
    notices: Any, tmp_path: Path, playback: Any = None, presence: Any = None
) -> tuple[ContinuousRobot, VoiceController, FakeDisplay, Clock]:
    display, clock = FakeDisplay(), Clock()
    sessions = FileSessionState(tmp_path / "robot-session.json", "http://gateway.test")
    controller = VoiceController(
        FakeCapture(), playback or FakePlayback(), display, Gateway(), sessions
    )
    robot = ContinuousRobot(
        controller,
        display,  # type: ignore[arg-type]
        lambda: True,
        start=lambda work: work(),
        notices=notices,
        presence=presence,
        clock=clock,
    )
    return robot, controller, display, clock


def test_present_robot_speaks_reminders_from_the_gateway(tmp_path: Path) -> None:
    db = tmp_path / "neoson.db"
    notes = SqliteNotificationStore(db, UTC, Quiet(time(7, 0), time(7, 0)), 10)
    speech = FakeSpeech()
    app = create_app(
        EchoEngine(),
        TOKEN,
        voice=VoicePipeline(EchoEngine(), speech, speech),
        notifications=notes,
    )
    notices = HttpNotifications(TestClient(app), TOKEN)
    robot, controller, display, clock = robot_with(notices, tmp_path)
    playback = controller.playback
    for text in ("⏰ Lembrete: remédio", "⏰ Lembrete: água"):
        asyncio.run(notes.create("whatsapp", text, "high", datetime.now(UTC)))

    robot.check()  # ninguém por perto: nada é buscado nem falado
    assert playback.calls == 0  # type: ignore[attr-defined]
    robot.seen()
    robot.check()
    assert playback.calls == 2  # type: ignore[attr-defined]
    assert robot.spoke.is_set()
    states = [state for state, _ in display.frames]
    assert states[-4:] == [
        RobotState.SPEAKING,
        RobotState.IDLE,
        RobotState.SPEAKING,
        RobotState.IDLE,
    ]
    # Os dois lembretes ficam na conversa de voz que o robô passa a usar.
    session = controller.session_id
    assert session is not None
    assert (
        FileSessionState(tmp_path / "robot-session.json", "http://gateway.test").load()
        == session
    )
    with closing(connect(db)) as connection:
        said = connection.execute(
            "SELECT s.channel, m.content FROM messages m"
            " JOIN sessions s ON s.id = m.session_id WHERE s.id = ? ORDER BY m.id",
            (str(session),),
        ).fetchall()
    assert [tuple(row) for row in said] == [
        ("voice", "⏰ Lembrete: remédio"),
        ("voice", "⏰ Lembrete: água"),
    ]
    # Confirmados pela voz, nunca vão também pelo WhatsApp.
    assert asyncio.run(notes.claim("whatsapp", datetime.now(UTC))) == []
    robot.check()
    assert playback.calls == 2  # type: ignore[attr-defined]


class Notices:
    def __init__(self, *batches: list[tuple[UUID, bytes]]) -> None:
        self.batches, self.claims = list(batches), 0
        self.acked: list[tuple[UUID, UUID | None]] = []
        self.session = uuid4()
        self.fail_ack = False

    def claim(self) -> list[tuple[UUID, bytes]]:
        self.claims += 1
        if not self.batches:
            raise GatewayError("fora do ar", code="offline")
        return self.batches.pop(0)

    def ack(self, notification_id: UUID, session_id: UUID | None) -> UUID:
        if self.fail_ack:
            raise GatewayError("fora do ar", code="offline")
        self.acked.append((notification_id, session_id))
        return self.session


def test_presence_expires_and_failures_never_ack(tmp_path: Path) -> None:
    first, second = uuid4(), uuid4()

    class Broken(FakePlayback):
        def play(self, audio: bytes, cancelled: Any) -> None:
            raise OSError("sem saída de áudio")

    notices = Notices([(first, silent_wav())])
    robot, controller, _, clock = robot_with(notices, tmp_path, Broken())
    robot.seen()
    robot.check()
    assert notices.acked == []  # não tocou: a ponte manda depois do prazo da voz
    assert robot.spoke.is_set() and controller.state == RobotState.IDLE
    robot.check()  # gateway fora do ar: segue em frente
    assert notices.claims == 2

    notices = Notices([(second, silent_wav())])
    robot, controller, _, clock = robot_with(notices, tmp_path)
    robot.seen()
    clock.now += PRESENCE_SECONDS + 1
    robot.check()
    assert notices.claims == 0  # ninguém perto há mais de 10 min
    robot.seen()
    notices.fail_ack = True
    robot.check()
    assert notices.claims == 1 and controller.session_id is None


def test_wake_word_keeps_running_while_the_robot_speaks(tmp_path: Path) -> None:
    speaking, done = threading.Event(), threading.Event()

    class Slow(FakePlayback):
        def play(self, audio: bytes, cancelled: Any) -> None:
            super().play(audio, cancelled)
            speaking.set()
            assert done.wait(5)

    class Mic:
        def __init__(self) -> None:
            self.read = self.cleared = 0

        def frame(self, timeout: float = 1.0) -> bytes:
            self.read += 1
            return b"\0" * 2560

        def clear(self) -> None:
            self.cleared += 1

    class Detector:
        last = 1.0
        resets = 0

        def hit(self, frame: bytes) -> bool:
            return True  # a própria voz do robô "soa" como a wake word

        def reset(self) -> None:
            self.resets += 1

    notices = Notices([(uuid4(), silent_wav())])
    robot, controller, _, _ = robot_with(notices, tmp_path, Slow())
    turns: list[bool] = []

    def activate() -> bool:
        turns.append(True)
        return True

    robot.activate = activate  # type: ignore[method-assign]
    mic, detector = Mic(), Detector()
    listener = WakeListener(mic, detector, SpokenRequest(mic), robot)
    robot.seen()
    monitor = threading.Thread(target=robot.check)
    monitor.start()
    assert speaking.wait(5)
    # Falando: a escuta segue lendo o microfone e não abre pedido nem espera.
    for _ in range(5):
        assert not listener.step()
    assert mic.read == 5 and not turns
    done.set()
    monitor.join(5)
    assert not monitor.is_alive() and robot.spoke.is_set()
    # Depois da fala, o que foi ouvido é descartado antes de qualquer pedido.
    listener.step()
    assert mic.cleared >= 1 and detector.resets >= 1 and not robot.spoke.is_set()
    assert turns  # a wake word voltou a funcionar


class Camera:
    def __init__(self) -> None:
        self.alone = False

    def owner_alone(self) -> bool:
        return self.alone


def test_with_the_camera_only_the_owner_alone_hears_reminders(tmp_path: Path) -> None:
    note = uuid4()
    notices, camera = Notices([(note, silent_wav())], []), Camera()
    robot, _, _, _ = robot_with(notices, tmp_path, presence=camera)
    robot.seen()  # alguém respondeu ou tocou, mas a câmera não viu o dono sozinho
    robot.check()
    assert notices.claims == 0
    camera.alone = True
    robot.check()
    assert notices.acked == [(note, None)]
    camera.alone = False  # desligada pelo gesto: um toque não basta, vai pelo WhatsApp
    robot.seen()
    robot.check()
    assert notices.claims == 1
    assert not robot.busy()


def test_enrollment_that_fails_to_load_never_speaks(tmp_path: Path) -> None:
    notices = Notices([(uuid4(), silent_wav())])
    robot, _, _, _ = robot_with(notices, tmp_path, presence=Blind())
    robot.seen()
    robot.check()
    assert notices.claims == 0
