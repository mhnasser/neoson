"""Presença do dono pela câmera: dono sozinho, liga/desliga e nenhuma foto no disco."""

import os
import subprocess
import threading
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from neoson_robot.face import CORNER, Gestures
from neoson_robot.presence import (
    CAPTURE,
    OFF_FILE,
    OWNER_FILE,
    RECOGNIZER,
    WINDOW,
    Owner,
    Presence,
    Vector,
    capture_jpeg,
    check,
    enroll,
    load_owner,
    save_owner,
    unit,
)

JPEG = b"\xff\xd8 foto \xff\xd9"


def axis(i: int) -> Vector:
    v = np.zeros(128, dtype=np.float32)
    v[i] = 1.0
    return v


OWNER, OTHER = axis(0), axis(1)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class Faces:
    """Rostos de cada foto, na ordem; a foto em si é ignorada."""

    def __init__(self, *photos: list[Vector]) -> None:
        self.photos = list(photos)

    def embeddings(self, jpeg: bytes) -> list[Vector]:
        assert jpeg == JPEG
        return self.photos.pop(0)


def watcher(tmp_path: Path, *photos: list[Vector]) -> tuple[Presence, Clock]:
    clock = Clock()
    seen = Presence(
        tmp_path, Faces(*photos), Owner(OWNER), capture=lambda: JPEG, clock=clock
    )
    return seen, clock


def test_only_the_owner_alone_counts_and_it_fades(tmp_path: Path) -> None:
    seen, clock = watcher(
        tmp_path, [OWNER], [], [OWNER, OTHER], [OWNER], [OTHER], [OWNER]
    )
    assert not seen.owner_alone()
    seen.look()
    assert seen.owner_alone()
    clock.now += WINDOW - 1
    seen.look()  # nenhum rosto: olhou para o lado, ainda conta
    assert seen.owner_alone()
    seen.look()  # o dono com mais alguém: não fala lembrete na frente dos outros
    assert not seen.owner_alone()
    seen.look()
    assert seen.owner_alone()
    seen.look()  # só outra pessoa
    assert not seen.owner_alone()
    seen.look()
    clock.now += WINDOW + 1  # saiu: passa a janela
    assert not seen.owner_alone()


def test_a_busy_camera_keeps_what_was_seen(tmp_path: Path) -> None:
    photos = [JPEG, None]
    clock = Clock()
    seen = Presence(
        tmp_path,
        Faces([OWNER]),
        Owner(OWNER),
        capture=lambda: photos.pop(0),
        clock=clock,
    )
    seen.look()
    seen.look()  # a foto do gateway ou a prévia ao vivo ocupam a câmera
    assert seen.owner_alone()


def test_gesture_off_is_remembered_after_a_restart(tmp_path: Path) -> None:
    seen, _ = watcher(tmp_path, [OWNER])
    seen.look()
    assert seen.toggle() is False
    assert (tmp_path / OFF_FILE).exists()
    assert not seen.owner_alone()
    again, _ = watcher(tmp_path, [OWNER])
    assert not again.enabled
    assert again.toggle() is True
    assert not (tmp_path / OFF_FILE).exists()


class Stop(threading.Event):
    """Para depois de `rounds` esperas, sem esperar de verdade."""

    def __init__(self, rounds: int) -> None:
        super().__init__()
        self.rounds = rounds

    def wait(self, timeout: float | None = None) -> bool:
        self.rounds -= 1
        return self.rounds < 0


def test_loop_pauses_during_voice_turns_and_survives_failures(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shots: list[int] = []

    def capture() -> bytes:
        shots.append(1)
        if len(shots) <= 2:
            raise RuntimeError("modelo quebrado")
        return JPEG

    seen = Presence(tmp_path, Faces([OWNER]), Owner(OWNER), capture=capture)
    turns = iter([True, False, False, True, False])
    seen.run(Stop(5), lambda: next(turns), interval=0)
    assert len(shots) == 3  # duas rodadas com turno de voz: nenhuma foto
    assert seen.owner_alone()
    assert capsys.readouterr().out.count("falha") == 1
    seen.toggle()
    seen.run(Stop(3), lambda: False, interval=0)
    assert len(shots) == 3  # desligada: não olha


def test_photo_never_touches_the_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert CAPTURE[-2:] == ("-o", "-") and "-n" in CAPTURE  # stdout, sem prévia
    calls: list[tuple[Any, ...]] = []

    def run(args: Any, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(tuple(args))
        return subprocess.CompletedProcess(args, 0, stdout=JPEG, stderr=b"")

    monkeypatch.setattr("neoson_robot.presence.subprocess.run", run)
    monkeypatch.chdir(tmp_path)
    seen = Presence(tmp_path, Faces([OWNER]), Owner(OWNER))
    seen.look()
    assert calls == [CAPTURE]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("code", "stdout"),
    [
        (255, b""),
        (0, b"\xff\xd8 cortada"),
        (0, b"\xff\xd8" + b"x" * 1_000_001 + b"\xff\xd9"),
    ],
    ids=["ocupada", "cortada", "grande"],
)
def test_bad_photos_are_dropped(
    monkeypatch: pytest.MonkeyPatch, code: int, stdout: bytes
) -> None:
    def run(args: Any, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(args, code, stdout=stdout, stderr=b"")

    monkeypatch.setattr("neoson_robot.presence.subprocess.run", run)
    assert capture_jpeg() is None


def test_owner_file_is_private_and_checked(tmp_path: Path) -> None:
    path = tmp_path / OWNER_FILE
    save_owner(path, Owner(OWNER, 0.5))
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    owner = load_owner(path)
    assert owner.threshold == 0.5 and owner.matches(OWNER) and not owner.matches(OTHER)
    path.write_text(
        f'{{"model": "outro.onnx", "threshold": 0.5, "embedding": {[1.0] * 128}}}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_owner(path)
    path.write_text(
        f'{{"model": "{RECOGNIZER}", "threshold": 0.5, "embedding": [1.0]}}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_owner(path)


def test_enroll_averages_photos_with_exactly_one_face(tmp_path: Path) -> None:
    near = unit(OWNER + 0.2 * OTHER)
    faces = Faces([OWNER], [], [OWNER, OTHER], [near])
    assert enroll(tmp_path, faces, lambda: JPEG, photos=2, pause=0)
    owner = load_owner(tmp_path / OWNER_FILE)
    assert np.allclose(owner.embedding, unit(OWNER + near))
    assert "Semelhança com o dono: 1.000" in check(
        tmp_path, Faces([owner.embedding]), lambda: JPEG
    )


def test_enroll_gives_up_without_saving(tmp_path: Path) -> None:
    faces = Faces(*([[OWNER, OTHER]] * 6))
    assert not enroll(tmp_path, faces, lambda: JPEG, photos=2, pause=0)
    assert list(tmp_path.iterdir()) == []


def corner_tap(
    gestures: Gestures, t: float, x: float = 0.95, y: float = 0.05
) -> str | None:
    gestures.press(t)
    gestures.move(t + 0.02, x, y)
    return gestures.release(t + 0.1)


def test_corner_tap_toggles_presence_without_opening_the_camera() -> None:
    gestures = Gestures(corner_enabled=True)
    assert [corner_tap(gestures, t) for t in (1.0, 1.3, 1.6)] == ["presenca"] * 3
    assert not gestures.camera
    # A tela não repete a posição se o dedo volta ao mesmo ponto: vale a última.
    gestures.press(3.0)
    assert gestures.release(3.1) == "presenca"
    assert corner_tap(gestures, 5.0, x=1 - CORNER - 0.01) is None
    assert corner_tap(Gestures(), 7.0) is None  # sem câmera de presença, toque comum
    camera = Gestures(corner_enabled=True)
    for t in (9.0, 9.3, 9.6):
        corner_tap(camera, t, x=0.5, y=0.3)
    assert camera.camera
    assert corner_tap(camera, 11.0) is None  # na prévia ao vivo o canto não existe
