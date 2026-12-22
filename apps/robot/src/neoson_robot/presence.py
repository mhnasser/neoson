"""Presença do dono pela câmera: uma foto a cada ~10 s, só na memória.

O robô só fala um lembrete se o dono foi visto sozinho na frente da câmera há pouco
tempo. A foto passa pelo detector (YuNet) e pelo reconhecimento (SFace) e é
descartada; do cadastro fica só o embedding do rosto, num arquivo 0600 fora do Git,
do banco e dos backups.

    python -m neoson_robot.presence enroll   # cadastra o rosto do dono
    python -m neoson_robot.presence check    # uma foto: quantos rostos e a semelhança
    python -m neoson_robot.presence forget   # apaga o cadastro
"""

import argparse
import json
import math
import os
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np
import numpy.typing as npt

Vector = npt.NDArray[np.float32]

FOLDER = Path.home() / "neoson-presence"
DETECTOR = "face_detection_yunet_2023mar.onnx"
RECOGNIZER = "face_recognition_sface_2021dec.onnx"
OWNER_FILE = "owner.json"
OFF_FILE = "off"  # existe enquanto o dono deixar a captura desligada pelo gesto
INTERVAL = 10.0
WINDOW = 120.0  # s: dono visto sozinho há até isso conta como presente
THRESHOLD = 0.363  # cosseno do SFace sugerido pelo OpenCV; recalibrar com `check`
DETECT_SCORE = 0.8
EMBEDDING_SIZE = 128
MAX_JPEG_BYTES = 1_000_000
# A foto sai pelo stdout ("-o -"): nunca passa pelo disco.
CAPTURE = (
    "rpicam-still",
    "-n",
    "-t",
    "500",
    "--width",
    "640",
    "--height",
    "480",
    "--encoding",
    "jpg",
    "-o",
    "-",
)


def capture_jpeg() -> bytes | None:
    """Uma foto em memória, ou None (câmera ocupada, ausente ou foto inválida)."""
    try:
        done = subprocess.run(
            CAPTURE,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    photo = done.stdout
    if (
        done.returncode != 0
        or len(photo) > MAX_JPEG_BYTES
        or not photo.startswith(b"\xff\xd8")
        or not photo.endswith(b"\xff\xd9")
    ):
        return None
    return photo


def unit(vector: npt.ArrayLike) -> Vector:
    flat = np.asarray(vector, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(flat))
    if flat.size != EMBEDDING_SIZE or not math.isfinite(norm) or norm == 0:
        raise ValueError("Embedding inválido.")
    return flat / norm


class Faces(Protocol):
    def embeddings(self, jpeg: bytes) -> list[Vector]: ...


class OpenCVFaces:
    """Um embedding normalizado por rosto encontrado na foto."""

    def __init__(self, folder: Path) -> None:
        import cv2  # só aqui: um OpenCV quebrado não pode derrubar a voz do robô

        cv2.setNumThreads(1)  # a voz e o rosto animado têm prioridade na CPU
        self._detector = cv2.FaceDetectorYN.create(
            str(folder / DETECTOR), "", (640, 480), DETECT_SCORE
        )
        self._recognizer = cv2.FaceRecognizerSF.create(str(folder / RECOGNIZER), "")

    def embeddings(self, jpeg: bytes) -> list[Vector]:
        import cv2

        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            return []
        self._detector.setInputSize((image.shape[1], image.shape[0]))
        _, faces = self._detector.detect(image)
        if faces is None:
            return []
        return [
            unit(self._recognizer.feature(self._recognizer.alignCrop(image, face)))
            for face in faces
        ]


@dataclass(frozen=True)
class Owner:
    embedding: Vector
    threshold: float = THRESHOLD

    def similarity(self, face: Vector) -> float:
        return float(np.dot(self.embedding, face))

    def matches(self, face: Vector) -> bool:
        return self.similarity(face) >= self.threshold


def save_owner(path: Path, owner: Owner) -> None:
    data = {
        "level": "owner",
        "model": RECOGNIZER,
        "threshold": owner.threshold,
        "embedding": [float(x) for x in owner.embedding],
    }
    temporary = path.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(data, file)
    os.replace(temporary, path)


def load_owner(path: Path) -> Owner:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("model") != RECOGNIZER:
        raise ValueError("Cadastro de rosto de outro modelo.")
    threshold = data.get("threshold")
    if not isinstance(threshold, float) or not 0 < threshold < 1:
        raise ValueError("Limiar inválido no cadastro.")
    embedding = data.get("embedding")
    if not isinstance(embedding, list):
        raise ValueError("Embedding ausente no cadastro.")
    return Owner(unit(embedding), threshold)


class Presence:
    """Dono sozinho na frente da câmera, visto há até WINDOW segundos."""

    def __init__(
        self,
        folder: Path,
        faces: Faces,
        owner: Owner,
        *,
        capture: Callable[[], bytes | None] = capture_jpeg,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._off = folder / OFF_FILE
        self.enabled = not self._off.exists()
        self.faces, self.owner, self.capture, self.clock = faces, owner, capture, clock
        self._alone: float | None = None
        self._failing = False

    def toggle(self) -> bool:
        """Gesto na tela: liga ou desliga a captura, e lembra depois de reiniciar."""
        self.enabled = not self.enabled
        if self.enabled:
            self._off.unlink(missing_ok=True)
        else:
            self._off.touch()
            self._alone = None
        return self.enabled

    def look(self) -> None:
        photo = self.capture()
        if photo is None:
            return  # câmera ocupada (foto do gateway, prévia ao vivo): fica o que era
        seen = self.faces.embeddings(photo)
        if len(seen) == 1 and self.owner.matches(seen[0]):
            self._alone = self.clock()
        elif seen:
            self._alone = None  # outra pessoa, ou mais de um rosto, na frente
        # Nenhum rosto: o dono pode só ter olhado para o lado; vale a janela.

    def owner_alone(self) -> bool:
        return (
            self.enabled
            and self._alone is not None
            and self.clock() - self._alone <= WINDOW
        )

    def run(
        self,
        stop: threading.Event,
        busy: Callable[[], bool],
        interval: float = INTERVAL,
    ) -> None:
        """Uma foto a cada `interval`, nunca durante um turno de voz (`busy`)."""
        while not stop.wait(interval):
            if not self.enabled or busy():
                continue
            try:
                self.look()
            except Exception:
                if not self._failing:
                    print(
                        "Presença pela câmera: falha ao reconhecer; tentando de novo."
                    )
                self._failing = True
            else:
                self._failing = False


class Blind:
    """Cadastro que não carregou: nunca vê o dono, e nenhum lembrete é falado."""

    def owner_alone(self) -> bool:
        return False


def load_presence(folder: Path = FOLDER) -> Presence | None:
    """None sem cadastro: o robô usa a regra antiga (pedido respondido ou toque)."""
    owner = folder / OWNER_FILE
    if not owner.exists():
        return None
    return Presence(folder, OpenCVFaces(folder), load_owner(owner))


def enroll(
    folder: Path,
    faces: Faces,
    capture: Callable[[], bytes | None] = capture_jpeg,
    *,
    photos: int = 5,
    pause: float = 1.0,
    threshold: float = THRESHOLD,
) -> bool:
    """Média de `photos` fotos com exatamente um rosto; outras fotos são ignoradas."""
    found: list[Vector] = []
    for _ in range(photos * 3):
        photo = capture()
        seen = faces.embeddings(photo) if photo is not None else []
        if len(seen) == 1:
            found.append(seen[0])
            if len(found) == photos:
                save_owner(
                    folder / OWNER_FILE, Owner(unit(np.mean(found, axis=0)), threshold)
                )
                return True
        time.sleep(pause)
    return False


def check(folder: Path, faces: Faces, capture: Callable[[], bytes | None]) -> str:
    photo = capture()
    if photo is None:
        return "Sem foto: a câmera está ocupada ou ausente."
    seen = faces.embeddings(photo)
    path = folder / OWNER_FILE
    if not seen or not path.exists():
        return f"Rostos na foto: {len(seen)}."
    owner = load_owner(path)
    scores = ", ".join(f"{owner.similarity(face):.3f}" for face in seen)
    return (
        f"Rostos na foto: {len(seen)}. Semelhança com o dono: {scores}"
        f" (limiar {owner.threshold:.3f})."
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m neoson_robot.presence", description=__doc__.splitlines()[0]
    )
    parser.add_argument("command", choices=("enroll", "check", "forget"))
    parser.add_argument("--dir", type=Path, default=FOLDER, help="modelos e cadastro")
    parser.add_argument("--threshold", type=float, default=THRESHOLD)
    args = parser.parse_args(argv)
    folder: Path = args.dir
    if args.command == "forget":
        (folder / OWNER_FILE).unlink(missing_ok=True)
        print("Cadastro do rosto apagado. Reinicie o robô.")
        return 0
    if not 0 < args.threshold < 1:
        parser.error("limiar entre 0 e 1")
    try:
        faces = OpenCVFaces(folder)
    except Exception:
        print(f"Modelos ausentes em {folder}: {DETECTOR} e {RECOGNIZER}.")
        return 1
    if args.command == "check":
        print(check(folder, faces, capture_jpeg))
        return 0
    print("Fique sozinho de frente para a câmera por uns 10 segundos.")
    if not enroll(folder, faces, threshold=args.threshold):
        print("Não deu para cadastrar: precisa de um rosto só na foto. Tente de novo.")
        return 1
    print("Rosto do dono cadastrado. Reinicie o robô para usar.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
