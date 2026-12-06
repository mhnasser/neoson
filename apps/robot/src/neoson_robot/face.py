"""Rosto do robô na tela de 7": olhos, boca e detalhes em neon sobre fundo preto.

Em repouso, o rosto fica 30 min acordado (olhando para os lados e piscando) e 30 min
dormindo, com transições suaves; depois de uma conversa recomeça acordado. Durante
a conversa o rosto segue o estado do robô (ouvindo com ondas de som, um anel de pontos
girando enquanto processa, barras de som na boca ao falar, triste no erro, sonolento
sem servidor) e um emoji da resposta muda a expressão por alguns segundos. Esfregar a
tela é carinho: olhos de coração que balançam enquanto o dedo se move. Três toques
rápidos (dedo parado) mostram a câmera em tela cheia e dois voltam ao rosto; segurar
3 s com o dedo parado, ou Esc, fecha. Dedo que se move não conta como toque nem como
segurar, então os gestos não se confundem. A lógica (formas, linha do tempo, cena em
pixels e gestos) não depende de tela e é testada sem Tk; só `run_window` desenha.
Usa só a biblioteca padrão, então também roda copiado sozinho para a Pi
(`python3 face.py`).
"""

import argparse
import math
import os
import queue
import signal
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from typing import Any, Protocol

DESIGN_W, DESIGN_H = 800.0, 480.0  # coordenadas de projeto, escaladas para a tela
TRANSITION = 0.5  # s para trocar de expressão
BLINK = 0.18  # s de uma piscada
REACTION = 2.5  # s de carinho depois do último movimento do dedo
MOOD = 4.0  # s que a expressão pedida por um emoji fica no rosto
TAP = 0.6  # toque mais curto que isso é "toque curto"
HOLD_TO_CLOSE = 3.0
# Caminho do dedo, em larguras de tela: STILL é o tremor de um dedo parado; cada
# PET_DISTANCE percorrida esfregando renova o carinho.
STILL = 0.03
PET_DISTANCE = 0.5
MULTI_TAP = 0.5  # s máximos entre dois toques da mesma sequência
CAMERA_TAPS = 3  # toques rápidos no rosto que abrem a câmera
FACE_TAPS = 2  # toques rápidos na câmera que voltam ao rosto
CAMERA_MAX = 300.0  # s: por segurança, a câmera volta sozinha ao rosto
CAMERA_COMMAND = ("rpicam-hello", "-t", "0", "--fullscreen", "--info-text", "")
ROOT = Path("/")
_EV_KEY, _BTN_TOUCH = 0x01, 0x14A  # linux/input-event-codes.h
_EV_ABS, _ABS_X, _ABS_Y = 0x03, 0x00, 0x01
_INPUT_EVENT = struct.Struct("llHHi")  # struct input_event (timeval, type, code, value)
_ABSINFO = struct.Struct("6i")  # struct input_absinfo (value, min, max, ...)
# Instantes (s) em que o rosto confere se está mesmo em tela cheia.
FULLSCREEN_CHECKS = (0.5, 1.0, 2.0, 3.0, 5.0, 8.0, 12.0, 20.0, 30.0, 45.0, 60.0)
DEFAULT_FPS = 30

# Camadas de cada forma, de fora para dentro (quanto crescem além dela): brilho
# externo, borda e miolo. As cores saem de uma cor base por `palette`.
LAYERS = (14.0, 6.0, 0.0)
DEFAULT_COLOR = "#0a50ff"  # azul saturado, no tom da luz de fundo do LCD do peito
PINK = "#ff3f8e"  # corações e bochechas
RED = "#ff2a10"  # bravo
BACKGROUND = "#000000"
Box = tuple[float, float, float, float]  # x0, y0, x1, y1
TOO_TALL = "O pedido não cabe nesta tela. Aprove ou negue pelo canal autenticado."

# Olhos e boca têm sempre N pontos: qualquer forma (círculo, arco, estrela, coração,
# espiral) se transforma em qualquer outra ponto a ponto, sem salto.
N = 96
CENTER = DESIGN_W / 2
EYE_X, EYE_Y, EYE_R = 125.0, 220.0, 70.0  # distância do centro, altura e raio
MOUTH_Y = 345.0
Point = tuple[float, float]
Points = tuple[float, ...]  # x0, y0, x1, y1, ...


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


@dataclass(frozen=True)
class Mark:
    """Forma preenchida, desenhada com o brilho em volta; `color` None = cor base."""

    points: Points
    color: str | None = None

    def center(self) -> Point:
        xs, ys = self.points[::2], self.points[1::2]
        return (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2

    def size(self) -> Point:
        xs, ys = self.points[::2], self.points[1::2]
        return max(xs) - min(xs), max(ys) - min(ys)

    @property
    def hidden(self) -> bool:
        return max(self.size()) < 1.0

    def moved(self, dx: float = 0.0, dy: float = 0.0) -> "Mark":
        shift = (dx, dy)
        return replace(
            self, points=tuple(v + shift[i % 2] for i, v in enumerate(self.points))
        )

    def scaled(self, sx: float, sy: float | None = None) -> "Mark":
        """Estica em volta do próprio centro (sy < 1 é piscar)."""
        sy = sx if sy is None else sy
        center, factor = self.center(), (sx, sy)
        return replace(
            self,
            points=tuple(
                center[i % 2] + (v - center[i % 2]) * factor[i % 2]
                for i, v in enumerate(self.points)
            ),
        )

    def turned(self, degrees: float) -> "Mark":
        (cx, cy), angle = self.center(), math.radians(degrees)
        cos, sin = math.cos(angle), math.sin(angle)
        xs, ys = self.points[::2], self.points[1::2]
        points: list[float] = []
        for x, y in zip(xs, ys, strict=True):
            points += [
                cx + (x - cx) * cos - (y - cy) * sin,
                cy + (x - cx) * sin + (y - cy) * cos,
            ]
        return replace(self, points=tuple(points))


@dataclass(frozen=True)
class Face:
    """Olhos e boca (que se transformam) e detalhes soltos (lágrimas, "zzz"...)."""

    left: Mark
    right: Mark
    mouth: Mark
    extras: tuple[Mark, ...] = ()

    def eyes(self, change: Callable[[Mark], Mark]) -> "Face":
        return replace(self, left=change(self.left), right=change(self.right))

    def moved(self, dx: float = 0.0, dy: float = 0.0) -> "Face":
        return Face(
            self.left.moved(dx, dy),
            self.right.moved(dx, dy),
            self.mouth.moved(dx, dy),
            tuple(mark.moved(dx, dy) for mark in self.extras),
        )


def outline(points: Sequence[Point], n: int | None = N) -> Points:
    """Contorno fechado no sentido horário da tela, começando no topo.

    Com `n`, os pontos são redistribuídos à mesma distância uns dos outros: duas formas
    quaisquer então se transformam sem girar nem se embolar.
    """
    out = list(points)
    if n is not None:
        ring = [*out, out[0]]
        steps = [math.dist(a, b) for a, b in zip(ring, ring[1:], strict=False)]
        total, index, walked = sum(steps), 0, 0.0
        out = []
        for k in range(n):
            target = total * k / n
            while index < len(steps) - 1 and walked + steps[index] < target:
                walked += steps[index]
                index += 1
            f = (target - walked) / steps[index] if steps[index] else 0.0
            (x0, y0), (x1, y1) = ring[index], ring[index + 1]
            out.append((lerp(x0, x1, f), lerp(y0, y1, f)))
    turns = zip(out, out[1:] + out[:1], strict=True)
    if sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in turns) < 0:
        out.reverse()
    cx = sum(x for x, _ in out) / len(out)
    cy = sum(y for _, y in out) / len(out)

    def off_top(point: Point) -> float:
        angle = math.atan2(point[1] - cy, point[0] - cx) + math.pi / 2
        return abs(math.atan2(math.sin(angle), math.cos(angle)))

    start = min(range(len(out)), key=lambda i: off_top(out[i]))
    return tuple(v for point in out[start:] + out[:start] for v in point)


def oval(
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    lid: float = 0.0,
    tilt: float = 0.0,
    n: int = N,
) -> Points:
    """Olho oval; `lid` é quanto da altura a pálpebra de cima cobre e `tilt` a inclina
    (> 0 baixa o lado de fora, como triste; < 0 o de dentro, como bravo)."""
    outer = -1.0 if cx < CENTER else 1.0  # o lado de fora do olho esquerdo é a esquerda
    top = cy - ry + lid * 2 * ry
    points = []
    for k in range(n):
        a = 2 * math.pi * k / n
        x, y = cx + rx * math.cos(a), cy + ry * math.sin(a)
        points.append((x, max(y, top + tilt * ry * outer * (x - cx) / rx)))
    return outline(points, n)


def arc(
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    start: float,
    end: float,
    steps: int = 24,
) -> list[Point]:
    """Pontos de um arco de elipse; graus, 0 à direita e 90 para baixo (tela)."""
    angles = (math.radians(lerp(start, end, k / steps)) for k in range(steps + 1))
    return [(cx + rx * math.cos(a), cy + ry * math.sin(a)) for a in angles]


def stroke(path: Sequence[Point], width: float, n: int | None = N) -> Points:
    """Traço de espessura `width` ao longo de um caminho aberto, como contorno."""
    half, left, right = width / 2, [], []
    for i, (x, y) in enumerate(path):
        (ax, ay), (bx, by) = path[max(i - 1, 0)], path[min(i + 1, len(path) - 1)]
        length = math.hypot(bx - ax, by - ay) or 1.0
        nx, ny = (ay - by) / length * half, (bx - ax) / length * half
        left.append((x + nx, y + ny))
        right.append((x - nx, y - ny))
    return outline(left + right[::-1], n)


def star(cx: float, cy: float, outer: float, inner: float) -> Points:
    corners = []
    for k in range(10):
        r, a = (outer, inner)[k % 2], math.radians(-90 + 36 * k)
        corners.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return outline(corners)


def heart(cx: float, cy: float, size: float) -> Points:
    points = []
    for k in range(N):
        t = 2 * math.pi * k / N
        x = 16 * math.sin(t) ** 3
        y = (
            13 * math.cos(t)
            - 5 * math.cos(2 * t)
            - 2 * math.cos(3 * t)
            - math.cos(4 * t)
        )
        points.append((cx + x * size / 16, cy + 2 - y * size / 16))
    return outline(points)


def _pair(
    make: Callable[[float, float], Points], color: str | None = None
) -> tuple[Mark, Mark]:
    """Os dois olhos; `make(x do centro, lado)` com lado -1 à esquerda e 1 à direita."""
    return (
        Mark(make(CENTER - EYE_X, -1.0), color),
        Mark(make(CENTER + EYE_X, 1.0), color),
    )


def _happy(cx: float, side: float) -> Points:
    """Olho fechado de alegria, em arco para cima: "^"."""
    return stroke(arc(cx, EYE_Y + 30, 64, 58, 205, 335), 22)


def _shut(cx: float, side: float) -> Points:
    """Olho fechado de sono, em arco para baixo: "◡"."""
    return stroke(arc(cx, EYE_Y - 10, 56, 36, 25, 155), 18)


def _chevron(cx: float, side: float) -> Points:
    """Olho apertado de riso: ">" à esquerda e "<" à direita."""
    arm, tip = cx + side * 34, cx - side * 30
    path = [(lerp(arm, tip, k / 8), lerp(EYE_Y - 36, EYE_Y, k / 8)) for k in range(8)]
    path += [(lerp(tip, arm, k / 8), lerp(EYE_Y, EYE_Y + 36, k / 8)) for k in range(9)]
    return stroke(path, 22)


def _spiral(cx: float, side: float, phase: float) -> Points:
    """Olho em espiral, "@", de tontura; cada olho gira para um lado."""
    path = []
    for k in range(49):
        r, a = 10 + 60 * k / 48, side * (phase + 2 * math.pi * 1.75 * k / 48)
        path.append((cx + r * math.cos(a), EYE_Y + r * math.sin(a)))
    return stroke(path, 14)


def _bar(x0: float, y0: float, x1: float, y1: float, width: float) -> Points:
    return stroke(((x0, y0), (x1, y1)), width, None)


def _blush(out: float = 0.0, y: float = EYE_Y + 66) -> tuple[Mark, ...]:
    """Bochechas: dois risquinhos rosa embaixo de cada olho, `out` para fora."""
    marks = []
    for side in (-1.0, 1.0):
        cx = CENTER + side * (EYE_X + out)
        for x in (cx - 14, cx + 14):
            marks.append(Mark(_bar(x - 6, y + 9, x + 6, y - 9, 8), PINK))
    return tuple(marks)


def _waves(u: float) -> tuple[Mark, ...]:
    """Ouvindo: dois arcos de som de cada lado, que pulsam para fora."""
    marks = []
    for side, (start, end) in ((-1.0, (150, 210)), (1.0, (-30, 30))):
        cx = CENTER + side * EYE_X
        for k, radius in enumerate((112.0, 146.0)):
            r = radius + 6 * math.sin(2 * math.pi * 1.1 * u - k)
            path = arc(cx, EYE_Y, r, r * 1.05, start, end, 12)
            marks.append(Mark(stroke(path, 10, None)))
    return tuple(marks)


def _bars(u: float) -> tuple[Mark, ...]:
    """Falando: barras de som na boca, a do meio mais alta, subindo e descendo."""
    marks = []
    for i, size in enumerate((0.35, 0.6, 0.85, 1.0, 0.85, 0.6, 0.35)):
        wave = (0.5 + 0.5 * math.sin(2 * math.pi * (2.1 * u + 0.6 * i))) * (
            0.5 + 0.5 * math.sin(2 * math.pi * (1.3 * u + 0.9 * i) + 1)
        )
        half = 70 * size * (0.25 + 0.75 * wave) / 2 + 2
        x = CENTER + (i - 3) * 30
        marks.append(Mark(_bar(x, MOUTH_Y - half, x, MOUTH_Y + half, 11)))
    return tuple(marks)


def _ring(u: float) -> tuple[Mark, ...]:
    """Carregando: oito pontos em círculo, girando, cada um menor que o da frente."""
    marks = []
    for k in range(8):
        a = 2 * math.pi * 0.9 * u - k * math.pi / 4
        x, y = CENTER + 86 * math.cos(a), DESIGN_H / 2 + 86 * math.sin(a)
        r = 6 + 12 * (1 - k / 8)
        marks.append(Mark(oval(x, y, r, r, n=20)))
    return tuple(marks)


def _thought(u: float) -> tuple[Mark, ...]:
    """Pensando: três pontos subindo até o canto, aparecendo um a um."""
    shown = int((u % 2.0) / 0.5)  # 0 a 3 pontos, a cada meio segundo
    dots = ((632.0, 128.0, 7.0), (664.0, 100.0, 10.0), (702.0, 68.0, 13.0))
    return tuple(Mark(oval(x, y, r, r, n=20)) for x, y, r in dots[:shown])


def _tears(u: float) -> tuple[Mark, ...]:
    """Triste: uma lágrima escorrendo de cada olho, pelo lado de fora."""
    marks = []
    for side, offset in ((-1.0, 0.0), (1.0, 0.5)):
        p = (u / 1.8 + offset) % 1.0
        r = 11 * min(1.0, 5 * p, 5 * (1 - p))
        if r < 1:
            continue
        cx, cy = CENTER + side * (EYE_X + 34), EYE_Y + 60 + 110 * p
        tip = [(cx, cy - 2.2 * r)]
        tip += arc(cx, cy, r, r, -60, 240, 20)
        marks.append(Mark(outline(tip, None)))
    return tuple(marks)


def _zee(cx: float, cy: float, size: float) -> tuple[Mark, ...]:
    """Um "Z" de três traços."""
    half, width = size / 2, max(3.0, size / 4)
    x0, x1, y0, y1 = cx - half, cx + half, cy - half, cy + half
    return tuple(
        Mark(_bar(*ends, width))
        for ends in ((x0, y0, x1, y0), (x1, y0, x0, y1), (x0, y1, x1, y1))
    )


def _zees(u: float, count: int = 3, biggest: float = 30.0) -> tuple[Mark, ...]:
    """Dormindo: "Z"s que sobem do lado do olho direito, crescendo e sumindo."""
    marks: tuple[Mark, ...] = ()
    for i in range(count):
        p = (u * 0.35 + i / count) % 1.0
        size = biggest * math.sin(math.pi * p)
        if size >= 4:
            marks += _zee(610 + 90 * p, 160 - 110 * p, size)
    return marks


def _vein(pulse: float) -> tuple[Mark, ...]:
    """Bravo: um "estalo" de raiva no canto, quatro risquinhos em cruz."""
    marks = []
    for k in range(4):
        a = math.radians(45 + 90 * k)
        near, far = 8 * pulse, 24 * pulse
        x0, y0 = 668 + near * math.cos(a), 92 + near * math.sin(a)
        x1, y1 = 668 + far * math.cos(a), 92 + far * math.sin(a)
        marks.append(Mark(_bar(x0, y0, x1, y1, 7), RED))
    return tuple(marks)


HIDDEN_EYE = Mark((CENTER, DESIGN_H / 2) * N)  # recolhido num ponto (carregando)
HIDDEN_MOUTH = Mark((CENTER, MOUTH_Y) * N)  # sem boca
SMILE = Mark(stroke(arc(CENTER, MOUTH_Y - 34, 56, 34, 25, 155), 14))
OPEN = Mark(oval(CENTER, MOUTH_Y - 16, 60, 44, lid=0.5))  # sorriso aberto, "D"
WAVY = Mark(
    stroke(
        [
            (CENTER - 60 + 5 * k, MOUTH_Y + 7 * math.sin(2 * math.pi * 1.5 * k / 24))
            for k in range(25)
        ],
        12,
    )
)


def _face(
    eyes: tuple[Mark, Mark], mouth: Mark = HIDDEN_MOUTH, extras: tuple[Mark, ...] = ()
) -> Face:
    return Face(eyes[0], eyes[1], mouth, extras)


EXPRESSIONS: dict[str, Face] = {
    "neutro": _face(_pair(lambda cx, side: oval(cx, EYE_Y, EYE_R, EYE_R))),
    "feliz": _face(_pair(_happy), extras=_blush()),
    "surpreso": _face(
        _pair(lambda cx, side: oval(cx, EYE_Y - 6, 84, 84)),
        Mark(oval(CENTER, MOUTH_Y, 20, 24)),
    ),
    "carinho": _face(
        _pair(lambda cx, side: heart(cx, EYE_Y - 8, 68), PINK),
        extras=_blush(62, EYE_Y + 60),
    ),
    # Estados do robô (e alguns emojis da resposta).
    "escutando": _face(
        _pair(lambda cx, side: oval(cx, EYE_Y, 76, 82)), extras=_waves(0.0)
    ),
    # Um olho desconfiado e o outro erguido, boca torta e pontinhos: "hmm" (🤔).
    "pensando": Face(
        Mark(oval(CENTER - EYE_X, EYE_Y + 8, 66, 66, lid=0.45, tilt=-0.15)),
        Mark(oval(CENTER + EYE_X, EYE_Y - 14, 72, 72)),
        Mark(stroke([(CENTER - 28, MOUTH_Y), (CENTER + 28, MOUTH_Y - 12)], 14)),
        _thought(1.9),
    ),
    # Enquanto processa: os olhos se recolhem e aparece um anel de pontos girando.
    "carregando": Face(HIDDEN_EYE, HIDDEN_EYE, HIDDEN_MOUTH, _ring(0.0)),
    "rindo": _face(_pair(_chevron), OPEN),
    # Um olho aberto e o outro fechado num arco, com sorriso.
    "piscadela": Face(
        Mark(oval(CENTER - EYE_X, EYE_Y, EYE_R, EYE_R)),
        Mark(_happy(CENTER + EYE_X, 1.0)),
        SMILE,
    ),
    "empolgado": _face(_pair(lambda cx, side: star(cx, EYE_Y, 90, 40)), OPEN),
    "confuso": _face(_pair(lambda cx, side: _spiral(cx, side, 0.0)), WAVY),
    # Pálpebras descem do lado de dentro (tilt < 0), em vermelho.
    "bravo": _face(
        _pair(lambda cx, side: oval(cx, EYE_Y + 6, 74, 66, lid=0.36, tilt=-0.6), RED),
        extras=_vein(1.0),
    ),
    "falando": _face(_pair(_happy), extras=_bars(0.0)),
    "triste": _face(
        _pair(lambda cx, side: oval(cx, EYE_Y + 10, 66, 64, lid=0.3, tilt=0.5)),
        extras=_tears(0.45),
    ),
    "sonolento": _face(
        _pair(lambda cx, side: oval(cx, EYE_Y + 12, 70, 60, lid=0.6, tilt=0.15)),
        extras=_zees(0.0, 2, 18.0),
    ),
    "dormindo": _face(
        _pair(_shut),
        Mark(stroke(arc(CENTER, MOUTH_Y - 24, 22, 10, 20, 160), 10)),
        _zees(0.0),
    ),
}
# Repouso: 30 min acordado (olhando para os lados e piscando) e 30 min dormindo.
PROGRAM: tuple[tuple[str, float], ...] = (
    ("neutro", 1800.0),
    ("dormindo", 1800.0),
)
NEUTRAL_LOOP = 8.0  # s: o olhar e as piscadas do neutro se repetem
# Expressão de cada estado do robô; estado fora daqui (repouso) é o loop.
STATE_FACES = {
    "listening": "escutando",
    "transcribing": "carregando",
    "thinking": "carregando",
    "using_tool": "carregando",
    "speaking": "falando",
    "error": "triste",
    "offline": "sonolento",
}

# Olhar para os lados na expressão neutra: (instante, deslocamento em x).
_GLANCE = (
    (0.0, 0.0),
    (1.6, 0.0),
    (2.0, -60.0),
    (3.3, -60.0),
    (3.7, 0.0),
    (4.6, 0.0),
    (5.0, 60.0),
    (6.1, 60.0),
    (6.5, 0.0),
)
_BLINKS = {"neutro": (1.0, 4.2, 6.9, 7.25), "surpreso": (2.4,)}
# Estados duram o quanto for preciso: piscada a cada período (s), no instante dado.
_REPEAT = {
    "escutando": (3.5, 2.0),
    "pensando": (4.0, 3.0),
    "triste": (4.5, 2.5),
    "sonolento": (6.0, 4.0),
}


def parse_color(value: str) -> tuple[int, int, int]:
    """`#rrggbb` em (r, g, b)."""
    text = value.strip()
    if len(text) != 7 or text[0] != "#":
        raise ValueError("cor no formato #rrggbb")
    red, green, blue = (int(text[i : i + 2], 16) for i in (1, 3, 5))
    return red, green, blue


@cache
def palette(color: str) -> tuple[str, str, str]:
    """Cores das camadas a partir da cor base: brilho escuro, borda e miolo."""
    base = parse_color(color)

    def tone(target: int, amount: float) -> str:
        channels = (round(lerp(c, target, amount)) for c in base)
        return "#" + "".join(f"{c:02x}" for c in channels)

    return tone(0, 0.72), tone(0, 0.0), tone(255, 0.3)


DEFAULT_PALETTE = palette(DEFAULT_COLOR)


def ease(t: float) -> float:
    """Suaviza 0..1 (começa e termina devagar)."""
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def mix_mark(a: Mark, b: Mark, t: float) -> Mark:
    points = tuple(lerp(x, y, t) for x, y in zip(a.points, b.points, strict=True))
    return Mark(points, b.color if t >= 0.5 else a.color)


def mix_face(a: Face, b: Face, t: float) -> Face:
    """Olhos e boca se transformam; os detalhes trocam no meio da transição."""
    return Face(
        mix_mark(a.left, b.left, t),
        mix_mark(a.right, b.right, t),
        mix_mark(a.mouth, b.mouth, t),
        b.extras if t >= 0.5 else a.extras,
    )


def blink_factor(u: float, times: Sequence[float]) -> float:
    """Altura relativa do olho: 1 aberto, até 0,08 no meio de uma piscada."""
    for start in times:
        k = (u - start) / BLINK
        if 0.0 <= k <= 1.0:
            return 1.0 - 0.92 * math.sin(math.pi * k)
    return 1.0


def track(u: float, keys: Sequence[tuple[float, float]]) -> float:
    """Valor entre quadros-chave (instante, valor), com transição suave."""
    if u <= keys[0][0]:
        return keys[0][1]
    for (t0, v0), (t1, v1) in zip(keys, keys[1:], strict=False):
        if u <= t1:
            return lerp(v0, v1, ease((u - t0) / (t1 - t0)))
    return keys[-1][1]


def behave(name: str, u: float, duration: float) -> Face:
    """Expressão `name` no instante `u` da sua fase, com seus movimentos."""
    face = EXPRESSIONS[name]
    if name == "neutro":
        u %= NEUTRAL_LOOP
        dx = track(u, _GLANCE)
        # O olho do lado para onde ele olha fica um pouco maior.
        lean = dx / 60.0 * 0.04
        face = replace(
            face,
            left=face.left.moved(dx).scaled(1.0, 1.0 - lean),
            right=face.right.moved(dx).scaled(1.0, 1.0 + lean),
        )
    elif name == "feliz":
        envelope = min(1.0, max(0.0, (u - TRANSITION) / 0.3), (duration - u) / 0.4)
        face = face.moved(
            dy=-abs(math.sin(math.pi * 2.2 * u)) * 12.0 * max(0.0, envelope)
        )
    elif name == "carinho":
        # Corações batendo, balançando devagar de um lado para o outro.
        beat = 1.0 + 0.07 * abs(math.sin(math.pi * 1.6 * u)) ** 3
        sway = math.sin(2 * math.pi * 0.8 * u) * 14.0
        face = face.eyes(lambda mark: mark.scaled(beat)).moved(dx=sway)
    elif name == "surpreso" and TRANSITION <= u < TRANSITION + 0.5:
        # Já redondos, os olhos dão um salto rápido e voltam ao tamanho.
        pop = 1.0 + 0.12 * math.sin(math.pi * (u - TRANSITION) / 0.5)
        face = face.eyes(lambda mark: mark.scaled(pop))
    elif name == "escutando":
        # Atento: sem olhar para os lados, os olhos "respiram" e o som pulsa.
        breath = 1.0 + 0.03 * math.sin(2 * math.pi * 0.6 * u)
        face = replace(face.eyes(lambda mark: mark.scaled(breath)), extras=_waves(u))
    elif name == "pensando":
        # Olhar indo e voltando devagar para o lado; os pontinhos surgem um a um.
        drift = 18.0 * math.sin(2 * math.pi * 0.25 * u)
        face = replace(face.eyes(lambda mark: mark.moved(drift)), extras=_thought(u))
    elif name == "carregando":
        face = replace(face, extras=_ring(u))
    elif name == "rindo":
        # Gargalhada: sacode rápido para cima e para baixo.
        face = face.moved(dy=-abs(math.sin(math.pi * 4.0 * u)) * 10.0)
    elif name == "empolgado":
        # Estrelas que pulsam, giram um pouco e pulam.
        pulse = 1.0 + 0.08 * abs(math.sin(math.pi * 2.0 * u))
        turn = 10.0 * math.sin(2 * math.pi * 0.7 * u)
        face = face.eyes(lambda mark: mark.scaled(pulse).turned(turn))
        face = face.moved(dy=-abs(math.sin(math.pi * 2.0 * u)) * 8.0)
    elif name == "confuso":
        # Espirais girando e a cabeça inclinando de um lado para o outro.
        tilt = math.sin(2 * math.pi * 0.5 * u) * 10.0
        left, right = _pair(lambda cx, side: _spiral(cx, side, 2 * math.pi * 0.6 * u))
        face = replace(face, left=left.moved(dy=tilt), right=right.moved(dy=-tilt))
    elif name == "bravo":
        tremble = math.sin(2 * math.pi * 7.0 * u) * 2.0
        pulse = 1.0 + 0.15 * abs(math.sin(math.pi * 1.5 * u))
        face = replace(face.eyes(lambda mark: mark.moved(tremble)), extras=_vein(pulse))
    elif name == "falando":
        # Pequenos saltos no ritmo da fala; as barras da boca sobem e descem.
        bob = abs(math.sin(math.pi * 2.6 * u)) * 6.0
        face = replace(face.eyes(lambda mark: mark.moved(dy=-bob)), extras=_bars(u))
    elif name == "triste":
        face = replace(face, extras=_tears(u))
    elif name == "sonolento":
        nod = math.sin(2 * math.pi * 0.15 * u) * 6.0  # cochilando
        face = replace(face, extras=_zees(u, 2, 18.0)).moved(dy=nod)
    elif name == "dormindo":
        breath = math.sin(2 * math.pi * 0.2 * u) * 4.0  # respiração lenta
        face = replace(face, extras=_zees(u)).moved(dy=breath)
    if name in _REPEAT:
        period, at = _REPEAT[name]
        factor = blink_factor(u % period, (at,))
    else:
        factor = blink_factor(u, _BLINKS.get(name, ()))
    if factor < 1.0:
        face = face.eyes(lambda mark: mark.scaled(1.0, factor))
    return face


def program_face(
    t: float, program: Sequence[tuple[str, float]] = PROGRAM
) -> tuple[str, Face]:
    """Expressão e rosto no instante `t` do programa em loop."""
    total = sum(duration for _, duration in program)
    t %= total
    start = 0.0
    for index, (name, duration) in enumerate(program):
        if t < start + duration or index == len(program) - 1:
            u = t - start
            face = behave(name, u, duration)
            if u < TRANSITION:
                previous = EXPRESSIONS[program[index - 1][0]]
                face = mix_face(previous, face, ease(u / TRANSITION))
            return name, face
        start += duration
    raise ValueError("programa vazio")


class Animator:
    """Linha do tempo do rosto, em camadas: o programa em loop; no lugar dele, a
    expressão do estado do robô enquanto ele vale; e por cima de tudo uma reação
    curta (carinho ao esfregar ou o emoji da frase falada).

    `follow` e `express` podem vir de outra thread: só guardam o pedido, que o
    próximo quadro aplica no tempo do rosto.
    """

    def __init__(self, program: Sequence[tuple[str, float]] = PROGRAM) -> None:
        if not program or any(duration <= TRANSITION for _, duration in program):
            raise ValueError(f"cada fase precisa de mais de {TRANSITION} s")
        self.program = tuple(program)
        self._reaction: float | None = None
        self._until = 0.0
        self._reacting = "carinho"
        self._asked: tuple[str | None, float] = (None, 0.0)
        self._applied: tuple[str | None, float] | None = None
        self._mood: str | None = None
        self._mode: str | None = None
        self._mode_until = self._since = 0.0
        self._from: Face | None = None
        self._base: Face | None = None
        self._epoch = 0.0  # início do programa de repouso

    def follow(self, state: str, seconds: float) -> None:
        """Expressão do estado do robô por até `seconds`; repouso volta ao loop."""
        self._asked = (STATE_FACES.get(state), seconds)

    def express(self, name: str) -> None:
        """Mostra a expressão `name` por MOOD s, por cima do estado."""
        if name in EXPRESSIONS:
            self._mood = name

    def react(self, t: float, name: str = "carinho", seconds: float = REACTION) -> None:
        """Começa a reação, ou a estende sem recomeçar se a mesma estiver na tela."""
        if (
            self._reaction is None
            or name != self._reacting
            or not self._reaction <= t < self._until
        ):
            self._reaction = t
        self._reacting, self._until = name, t + seconds

    def frame(self, t: float) -> Face:
        self._apply(t)
        if self._mode is None:
            face = program_face(t - self._epoch, self.program)[1]
        else:
            face = behave(self._mode, t - self._since, math.inf)
        if self._from is not None and t - self._since < TRANSITION:
            face = mix_face(self._from, face, ease((t - self._since) / TRANSITION))
        self._base = face
        if self._reaction is None:
            return face
        r, left = t - self._reaction, self._until - t
        if left <= 0 or r < 0:
            self._reaction = None
            return face
        weight = ease(min(1.0, r / 0.3, left / 0.4))
        over = behave(self._reacting, r + TRANSITION, self._until - self._reaction)
        return mix_face(face, over, weight)

    def _apply(self, t: float) -> None:
        asked = self._asked
        if asked is not self._applied:
            self._applied = asked
            mode, seconds = asked
            if mode != self._mode:  # mesmo estado: só renova a validade
                self._shift(t, mode)
            self._mode_until = t + seconds
        elif self._mode is not None and t >= self._mode_until:
            self._shift(t, None)  # estado venceu (ex.: aviso de erro)
        mood, self._mood = self._mood, None
        if mood is not None:
            self.react(t, mood, MOOD)

    def _shift(self, t: float, mode: str | None) -> None:
        """Troca de camada sem salto; depois de conversar, o repouso recomeça
        acordado (já passada a transição interna do programa)."""
        self._from, self._since, self._mode = self._base, t, mode
        if mode is None:
            self._epoch = t - TRANSITION


def scene(
    face: Face, width: float, height: float, colors: Sequence[str] = DEFAULT_PALETTE
) -> list[tuple[list[float], str, float]]:
    """Polígonos em pixels, na ordem de desenho: (pontos, cor, espessura do contorno).

    Cada forma visível sai uma vez por camada de LAYERS: primeiro o brilho de todas,
    depois a borda e por fim o miolo, para o brilho de uma não cobrir a outra. A camada
    cresce pelo contorno da mesma cor (no Tk, `width` com cantos redondos). O projeto de
    800x480 é escalado para caber na tela e centralizado.
    """
    scale = min(width / DESIGN_W, height / DESIGN_H)
    origin = ((width - DESIGN_W * scale) / 2, (height - DESIGN_H * scale) / 2)
    marks = [
        m for m in (face.left, face.right, face.mouth, *face.extras) if not m.hidden
    ]
    items = []
    for layer, grow in enumerate(LAYERS):
        for mark in marks:
            tones = colors if mark.color is None else palette(mark.color)
            points = [origin[i % 2] + v * scale for i, v in enumerate(mark.points)]
            items.append((points, tones[layer], 2 * grow * scale))
    return items


class FullscreenGuard:
    """Diz quando conferir se a tela cheia pegou.

    No boot, o rosto pode abrir antes de o gerenciador de janelas estar pronto, e o
    primeiro pedido de tela cheia se perde. Por isso o rosto confere algumas vezes no
    primeiro minuto (lista finita: com duas telas, a área total nunca bate com uma
    janela em tela cheia, e o pedido não pode ficar se repetindo para sempre).
    """

    def __init__(self, checks: Sequence[float] = FULLSCREEN_CHECKS) -> None:
        self._pending = sorted(checks)

    def due(self, t: float) -> bool:
        if not self._pending or t < self._pending[0]:
            return False
        while self._pending and t >= self._pending[0]:
            self._pending.pop(0)
        return True


class Gestures:
    """Transforma pressões, movimentos e solturas da tela em ações.

    No rosto: esfregar = "carinho" (a cada PET_DISTANCE de caminho do dedo);
    CAMERA_TAPS toques rápidos = "camera"; segurar parado (HOLD_TO_CLOSE) = fechar,
    conferido por `held`. Na câmera: FACE_TAPS toques rápidos = "rosto". Toque é curto
    e com o dedo parado (até STILL); toques são rápidos quando a soltura de um fica a
    até MULTI_TAP da soltura do anterior. Dedo que se move nunca é toque nem segurar.
    """

    def __init__(self, camera_enabled: bool = True) -> None:
        self.camera_enabled = camera_enabled
        self.camera = False
        self._pressed_at: float | None = None
        self._taps: list[float] = []
        self._last: tuple[float, float] | None = None
        self._path = 0.0
        self._pets = 0

    def press(self, t: float) -> None:
        self._pressed_at = t
        self._last, self._path, self._pets = None, 0.0, 0

    def move(self, t: float, x: float, y: float) -> str | None:
        """Posição do dedo em larguras de tela; devolve "carinho" ao esfregar."""
        if self._pressed_at is None:
            return None
        if self._last is not None:
            self._path += math.hypot(x - self._last[0], y - self._last[1])
        self._last = (x, y)
        if self.camera or self._path < (self._pets + 1) * PET_DISTANCE:
            return None
        self._pets += 1
        return "carinho"

    def release(self, t: float) -> str | None:
        start, self._pressed_at = self._pressed_at, None
        if self._path > STILL:  # esfregou: não entra numa sequência de toques
            self._taps = []
            return None
        if start is None or t - start >= TAP:
            return None
        if self._taps and t - self._taps[-1] > MULTI_TAP:
            self._taps = []
        self._taps.append(t)
        count = len(self._taps)
        if self.camera:
            if count >= FACE_TAPS:
                self.camera_closed()
                return "rosto"
            return None
        if self.camera_enabled and count >= CAMERA_TAPS:
            self._taps = []
            self.camera = True
            return "camera"
        return None

    def held(self, t: float) -> bool:
        """Dedo parado por HOLD_TO_CLOSE no rosto (na câmera, não fecha nada)."""
        pressed = self._pressed_at
        return (
            not self.camera
            and pressed is not None
            and self._path <= STILL
            and t - pressed >= HOLD_TO_CLOSE
        )

    def camera_closed(self) -> None:
        self.camera = False
        self._taps = []

    def reset(self) -> None:
        """Esquece toques em curso (ex.: enquanto um painel de aprovação aparece)."""
        self._pressed_at = None
        self._taps = []
        self._last, self._path, self._pets = None, 0.0, 0


def prompt_buttons(width: float, height: float) -> tuple[Box, Box]:
    """Negar à esquerda e Aprovar à direita, no rodapé, grandes para o dedo."""
    margin, w, h = width * 0.05, width * 0.38, max(64.0, height * 0.18)
    y0, y1 = height - margin - h, height - margin
    return (margin, y0, margin + w, y1), (width - margin - w, y0, width - margin, y1)


def choice_at(x: float, y: float, width: float, height: float) -> bool | None:
    """True = Aprovar, False = Negar, None = fora dos botões."""
    deny, approve = prompt_buttons(width, height)
    for (x0, y0, x1, y1), choice in ((approve, True), (deny, False)):
        if x0 <= x <= x1 and y0 <= y <= y1:
            return choice
    return None


def touch_changes(data: bytes) -> list[bool | tuple[int, int]]:
    """Eventos crus do evdev: pressão (True), soltura (False) e (eixo, valor) da
    posição em ABS_X/ABS_Y."""
    usable = len(data) - len(data) % _INPUT_EVENT.size
    changes: list[bool | tuple[int, int]] = []
    for _sec, _usec, kind, code, value in _INPUT_EVENT.iter_unpack(data[:usable]):
        if kind == _EV_KEY and code == _BTN_TOUCH and value in (0, 1):
            changes.append(value == 1)
        elif kind == _EV_ABS and code in (_ABS_X, _ABS_Y):
            changes.append((code, value))
    return changes


def axis_span(fd: int) -> float:
    """Largura do eixo X do touchscreen (EVIOCGABS); a do projeto se não ler."""
    if sys.platform == "win32":
        return DESIGN_W
    import fcntl

    request = (2 << 30) | (_ABSINFO.size << 16) | (ord("E") << 8) | (0x40 + _ABS_X)
    try:
        _value, low, high, *_ = _ABSINFO.unpack(
            fcntl.ioctl(fd, request, bytes(_ABSINFO.size))
        )
    except OSError:
        return DESIGN_W
    return float(high - low + 1) if high > low else DESIGN_W


def has_touch_button(capabilities: str) -> bool:
    """O `capabilities/key` do sysfs (hex, palavra mais alta primeiro) tem BTN_TOUCH."""
    bits = struct.calcsize("l") * 8
    words = capabilities.split()
    index = len(words) - 1 - _BTN_TOUCH // bits
    if index < 0:
        return False
    return bool(int(words[index], 16) >> (_BTN_TOUCH % bits) & 1)


def find_touchscreen(root: Path = ROOT) -> Path | None:
    """Primeiro `/dev/input/eventN` com botão de toque, ou None."""
    for event in sorted((root / "sys/class/input").glob("event*")):
        try:
            capabilities = (event / "device/capabilities/key").read_text("ascii")
        except (OSError, ValueError):
            continue
        if has_touch_button(capabilities):
            return root / "dev/input" / event.name
    return None


TouchEvent = bool | tuple[float, float]  # pressionou/soltou, ou posição (x, y)


def read_touches(
    path: Path,
    sink: Callable[[float, TouchEvent], None],
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Lê o dispositivo até o fim ou um erro, entregando (instante, evento).

    O evento é True/False (pressionou/soltou) ou a posição do dedo em larguras de
    tela. Não toma o dispositivo para si: a sessão gráfica continua recebendo os
    toques.
    """
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    span = axis_span(fd)
    position: dict[int, int] = {}
    pending = b""
    try:
        while True:
            try:
                chunk = os.read(fd, _INPUT_EVENT.size * 16)
            except OSError:
                return
            if not chunk:
                return
            pending += chunk
            usable = len(pending) - len(pending) % _INPUT_EVENT.size
            for change in touch_changes(pending[:usable]):
                if isinstance(change, bool):
                    sink(clock(), change)
                    continue
                position[change[0]] = change[1]
                if len(position) == 2:
                    x, y = position[_ABS_X] / span, position[_ABS_Y] / span
                    sink(clock(), (x, y))
            pending = pending[usable:]
    finally:
        os.close(fd)


class Process(Protocol):
    def poll(self) -> int | None: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...
    def wait(self, timeout: float | None = None) -> int: ...


def _spawn(args: Sequence[str]) -> Process:
    return subprocess.Popen(
        list(args),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


class CameraView:
    """Imagem ao vivo da câmera em tela cheia, por cima do rosto (`rpicam-hello`)."""

    def __init__(
        self,
        command: Sequence[str] = CAMERA_COMMAND,
        spawn: Callable[[Sequence[str]], Process] = _spawn,
    ) -> None:
        self._command, self._spawn = tuple(command), spawn
        self._process: Process | None = None

    def open(self) -> bool:
        if self.running():
            return True
        try:
            self._process = self._spawn(self._command)
        except OSError:
            self._process = None
            return False
        return True

    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def close(self) -> None:
        process, self._process = self._process, None
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def needs_fullscreen(width: int, height: int, screen_w: int, screen_h: int) -> bool:
    """A janela está visivelmente menor que a tela (tolerância de 5%)."""
    return width < screen_w * 0.95 or height < screen_h * 0.95


def run_window(
    animator: Animator,
    fps: int,
    fullscreen: bool,
    seconds: float,
    colors: Sequence[str] = DEFAULT_PALETTE,
    touch: Path | None = None,
    camera: CameraView | None = None,
    on_action: Callable[[str, float], None] | None = None,
    status: Callable[[float], str] | None = None,
    prompt: Callable[[], tuple[str, bool] | None] | None = None,
    on_choice: Callable[[bool], None] | None = None,
) -> None:
    """Desenha o rosto em Tk até Esc, toque longo ou `seconds` (0 = sem fim).

    Com `touch` (o `/dev/input/eventN` da tela), os toques são lidos direto do
    dispositivo, inclusive quando a câmera está na frente do rosto; sem ele, vêm
    do Tk, e os gestos da câmera ficam desligados. Quando `prompt` devolve
    (texto, botões), um painel cobre o rosto; com botões, o toque do Tk (que traz a
    posição) chama `on_choice`, e nenhum toque vira gesto enquanto o painel aparece.
    """
    import tkinter

    try:
        root = tkinter.Tk()
    except tkinter.TclError as error:
        raise RuntimeError("sem tela gráfica disponível.") from error
    root.title("NeoSon")
    root.configure(background=BACKGROUND, cursor="none")
    if fullscreen:
        # Já do tamanho da tela: se o pedido de tela cheia se perder, a janela
        # ainda abre grande até o FullscreenGuard refazer o pedido.
        width, height = root.winfo_screenwidth(), root.winfo_screenheight()
        root.geometry(f"{width}x{height}+0+0")
        root.attributes("-fullscreen", True)
    else:
        root.geometry(f"{DESIGN_W:.0f}x{DESIGN_H:.0f}")
    canvas = tkinter.Canvas(
        root, background=BACKGROUND, highlightthickness=0, cursor="none"
    )
    canvas.pack(fill="both", expand=True)
    label = (
        canvas.create_text(0, 0, fill="white", font=("sans", 22)) if status else None
    )
    drawn: list[int] = []
    look: list[tuple[str, float]] = []

    def paint(items: list[tuple[list[float], str, float]]) -> None:
        """Move os polígonos do quadro anterior; só os recria quando muda o que há na
        tela (uma lágrima que some, a boca que aparece, outra cor)."""
        wanted = [(color, width) for _, color, width in items]
        if wanted == look:
            for item, (points, _, _) in zip(drawn, items, strict=True):
                canvas.coords(item, points)
            return
        canvas.delete("face")
        drawn[:] = [
            canvas.create_polygon(
                *points,
                fill=color,
                outline=color if width else "",
                width=width,
                joinstyle="round",
                tags="face",
            )
            for points, color, width in items
        ]
        canvas.tag_lower("face")  # embaixo do status e do painel de aprovação
        look[:] = wanted

    panel: list[int] = []
    if prompt is not None:
        # Criados por último: ficam por cima do rosto e do status.
        panel.append(
            canvas.create_rectangle(0, 0, 0, 0, fill=BACKGROUND, state="hidden")
        )
        panel.append(
            canvas.create_text(
                0, 0, fill="white", font=("sans", 16), anchor="n", state="hidden"
            )
        )
        for color, text in (("#8b1e1e", "Negar"), ("#1e6b34", "Aprovar")):
            panel.append(
                canvas.create_rectangle(0, 0, 0, 0, fill=color, state="hidden")
            )
            panel.append(
                canvas.create_text(
                    0,
                    0,
                    text=text,
                    fill="white",
                    font=("sans", 26, "bold"),
                    state="hidden",
                )
            )

    start = time.monotonic()
    delay = max(1, round(1000 / fps))
    guard = FullscreenGuard() if fullscreen else None
    gestures = Gestures(camera_enabled=camera is not None and touch is not None)
    touches: queue.SimpleQueue[tuple[float, TouchEvent]] = queue.SimpleQueue()
    camera_since: list[float] = []
    if touch is not None:

        def deliver(at: float, event: TouchEvent) -> None:
            touches.put((at - start, event))

        reader = threading.Thread(target=read_touches, args=(touch, deliver))
        reader.daemon = True
        reader.start()

    def now() -> float:
        return time.monotonic() - start

    def close() -> None:
        if camera is not None:
            camera.close()
        root.destroy()

    def handle(action: str | None, t: float) -> None:
        if action is not None and on_action is not None:
            on_action(action, t)
        if action == "carinho":
            animator.react(t)
        elif action == "camera":
            if camera is not None and camera.open():
                camera_since[:] = [t]
            else:
                gestures.camera_closed()
        elif action == "rosto" and camera is not None:
            camera.close()

    def follow_camera(t: float) -> None:
        """Volta ao rosto se a câmera parou sozinha ou passou do tempo máximo."""
        if not gestures.camera:
            return
        expired = bool(camera_since) and t - camera_since[0] >= CAMERA_MAX
        if camera is None or expired or not camera.running():
            if camera is not None:
                camera.close()
            gestures.camera_closed()

    def keep_fullscreen() -> None:
        size = (root.winfo_width(), root.winfo_height())
        screen = (root.winfo_screenwidth(), root.winfo_screenheight())
        if needs_fullscreen(*size, *screen):
            # Desligar e ligar de novo: o Tk só reenvia o pedido se o estado mudar.
            root.attributes("-fullscreen", False)
            root.attributes("-fullscreen", True)
            root.lift()

    # Botões só valem se o texto desenhado terminou acima deles no último quadro.
    buttons_visible = [False]

    def draw_panel(shown: tuple[str, bool] | None) -> None:
        w, h = canvas.winfo_width(), canvas.winfo_height()
        back, text, deny, deny_label, approve, approve_label = panel
        boxes = prompt_buttons(w, h)
        on = "hidden" if shown is None else "normal"
        canvas.coords(back, 0, 0, w, h)
        canvas.itemconfigure(back, state=on)
        canvas.coords(text, w / 2, 24)
        canvas.itemconfigure(
            text, state=on, text=shown[0] if shown else "", width=max(1, w - 48)
        )
        fits = False
        if shown is not None and shown[1]:
            drawn = canvas.bbox(text)
            fits = drawn is not None and drawn[3] <= boxes[0][1] - 8
            if not fits:
                canvas.itemconfigure(text, text=TOO_TALL)
        buttons_visible[0] = fits
        buttons = "normal" if fits else "hidden"
        for (box, label), (x0, y0, x1, y1) in zip(
            ((deny, deny_label), (approve, approve_label)),
            boxes,
            strict=True,
        ):
            canvas.coords(box, x0, y0, x1, y1)
            canvas.coords(label, (x0 + x1) / 2, (y0 + y1) / 2)
            canvas.itemconfigure(box, state=buttons)
            canvas.itemconfigure(label, state=buttons)

    def tick() -> None:
        t = now()
        shown = prompt() if prompt is not None else None
        if shown is not None:
            gestures.reset()
        while not touches.empty():
            at, event = touches.get_nowait()
            if shown is not None:
                continue  # o painel usa o toque com posição, vindo do Tk
            if event is True:
                gestures.press(at)
            elif event is False:
                handle(gestures.release(at), at)
            else:
                handle(gestures.move(at, *event), at)
        follow_camera(t)
        if (seconds and t >= seconds) or gestures.held(t):
            close()
            return
        if guard is not None and guard.due(t):
            keep_fullscreen()
        size = (canvas.winfo_width(), canvas.winfo_height())
        paint(scene(animator.frame(t), *size, colors))
        if label is not None and status is not None:
            canvas.coords(label, canvas.winfo_width() / 2, canvas.winfo_height() - 30)
            canvas.itemconfigure(label, text=status(t))
        if panel:
            draw_panel(shown)
        root.after(delay, tick)

    def press(_event: object) -> None:
        if touch is None and (prompt is None or prompt() is None):
            gestures.press(now())

    def release(event: Any) -> None:
        shown = prompt() if prompt is not None else None
        if shown is not None:
            if shown[1] and buttons_visible[0] and on_choice is not None:
                choice = choice_at(
                    event.x, event.y, canvas.winfo_width(), canvas.winfo_height()
                )
                if choice is not None:
                    on_choice(choice)
            return
        if touch is None:
            handle(gestures.release(now()), now())

    def motion(event: Any) -> None:
        # Sem touchscreen lido direto (ex.: em janela), o mouse também faz carinho.
        if touch is None and (prompt is None or prompt() is None):
            span = max(1, canvas.winfo_width())
            handle(gestures.move(now(), event.x / span, event.y / span), now())

    canvas.bind("<ButtonPress-1>", press)
    canvas.bind("<ButtonRelease-1>", release)
    canvas.bind("<B1-Motion>", motion)
    root.bind("<Escape>", lambda _event: close())
    # SIGTERM (ex.: systemctl stop) também fecha a câmera antes de sair.
    signal.signal(signal.SIGTERM, lambda _signum, _frame: root.after(0, close))
    root.after(0, tick)
    root.mainloop()


def _fps(value: str) -> int:
    fps = int(value)
    if not 5 <= fps <= 60:
        raise argparse.ArgumentTypeError("fps entre 5 e 60")
    return fps


def _color(value: str) -> str:
    try:
        parse_color(value)
    except ValueError:
        raise argparse.ArgumentTypeError("cor no formato #rrggbb") from None
    return value.strip().lower()


def _seconds(value: str) -> float:
    seconds = float(value)
    if seconds < 0:
        raise argparse.ArgumentTypeError("tempo não pode ser negativo")
    return seconds


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="neoson-face",
        description="Mostra o rosto animado do robô em tela cheia.",
    )
    parser.add_argument(
        "--expression",
        choices=sorted(EXPRESSIONS),
        help="repete só essa expressão (padrão: 30 min acordado e 30 min dormindo)",
    )
    parser.add_argument("--fps", type=_fps, default=DEFAULT_FPS)
    parser.add_argument(
        "--color",
        type=_color,
        default=DEFAULT_COLOR,
        help=f"cor base dos olhos, #rrggbb (padrão {DEFAULT_COLOR})",
    )
    parser.add_argument(
        "--seconds", type=_seconds, default=0.0, help="fecha depois de N s (0 = nunca)"
    )
    parser.add_argument(
        "--windowed", action="store_true", help="janela de 800x480 em vez de tela cheia"
    )
    args = parser.parse_args(argv)
    program = ((args.expression, 6.0),) if args.expression else PROGRAM
    # Os gestos da câmera precisam do touchscreen lido direto (a janela da câmera
    # fica na frente do rosto); em janela, para testes, ficam desligados.
    touch = None if args.windowed else find_touchscreen()
    try:
        run_window(
            Animator(program),
            args.fps,
            not args.windowed,
            args.seconds,
            palette(args.color),
            touch=touch,
            camera=CameraView() if touch is not None else None,
        )
    except RuntimeError as error:
        print(f"neoson-face: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
