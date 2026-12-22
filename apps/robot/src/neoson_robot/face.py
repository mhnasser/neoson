"""Rosto do robô na tela de 7": olhos animados e boca em traço, em tela cheia.

Em repouso, o rosto fica 30 min acordado (olhando para os lados e piscando, com a boca
em reta) e 1 h dormindo (sem boca, com "z" subindo), com transições suaves; depois
de uma conversa recomeça acordado. Durante
a conversa o rosto segue o estado do robô (escutando, pensando com três pontinhos,
falando com uma boca cheia em pílula abrindo e fechando, triste no erro, sonolento
sem servidor) e um
emoji da resposta muda a expressão por alguns segundos, com boca. Esfregar a tela
é carinho: os olhos viram arcos felizes e balançam enquanto o dedo se move. Três
toques rápidos (dedo parado) mostram a câmera em tela cheia e dois voltam ao rosto;
segurar 3 s com o dedo parado, ou Esc, fecha. Dedo que se move não conta como toque
nem como segurar, então os gestos não se confundem. A lógica (formas, linha do tempo,
cena em pixels e gestos) não depende de tela e é testada sem Tk; só `run_window`
desenha.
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
# Canto superior direito, em larguras de tela: o indicador da presença pela câmera,
# que um toque ali liga ou desliga.
CORNER = 0.12
CAPTURING = "#e5484d"  # vermelho de "gravando": a câmera olha a cada poucos segundos
PAUSED = "#5a6472"
ROOT = Path("/")
_EV_KEY, _BTN_TOUCH = 0x01, 0x14A  # linux/input-event-codes.h
_EV_ABS, _ABS_X, _ABS_Y = 0x03, 0x00, 0x01
_EV_SYN, _SYN_REPORT = 0x00, 0x00
_INPUT_EVENT = struct.Struct("llHHi")  # struct input_event (timeval, type, code, value)
_ABSINFO = struct.Struct("6i")  # struct input_absinfo (value, min, max, ...)
# Instantes (s) em que o rosto confere se está mesmo em tela cheia.
FULLSCREEN_CHECKS = (0.5, 1.0, 2.0, 3.0, 5.0, 8.0, 12.0, 20.0, 30.0, 45.0, 60.0)
DEFAULT_FPS = 30
CORNER_STEPS = 8

# Camadas de cada olho, de fora para dentro (quanto crescem além do olho): brilho
# externo, borda e miolo. As cores saem de uma cor base por `palette`.
LAYERS = (9.0, 4.0, 0.0)
DEFAULT_COLOR = "#0a50ff"  # azul saturado, no tom da luz de fundo do LCD do peito
BACKGROUND = "#000000"
Box = tuple[float, float, float, float]  # x0, y0, x1, y1
TOO_TALL = "O pedido não cabe nesta tela. Aprove ou negue pelo canal autenticado."


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


@dataclass(frozen=True)
class Eye:
    x: float  # centro
    y: float
    w: float
    h: float
    radius: float  # raio dos cantos; metade do menor lado = pílula ou círculo
    smile: float = 0.0  # 0..1: a pálpebra de baixo sobe e o olho vira um arco
    lid: float = 0.0  # 0..1: quanto da altura a pálpebra de cima cobre
    tilt: float = 0.0  # inclina a pálpebra de cima: > 0 baixa o lado de fora

    def moved(self, dx: float = 0.0, dy: float = 0.0) -> "Eye":
        return replace(self, x=self.x + dx, y=self.y + dy)

    def scaled(self, sx: float, sy: float | None = None) -> "Eye":
        sy = sx if sy is None else sy
        return replace(
            self, w=self.w * sx, h=self.h * sy, radius=self.radius * min(sx, sy)
        )


Point = tuple[float, float]
MOUTH_Y = 390.0
MOUTH_POINTS = 64  # pontos de toda boca em traço: ida e volta pelo mesmo caminho
MOUTH_WIDTH = 14.0  # espessura do traço da boca, sem o brilho


@dataclass(frozen=True)
class Stroke:
    """Traço de espessura igual e pontas redondas (bocas e "z"); width 0 = recolhido."""

    points: tuple[Point, ...]
    width: float

    def box(self) -> Box:
        xs, ys = [x for x, _ in self.points], [y for _, y in self.points]
        return min(xs), min(ys), max(xs), max(ys)

    def moved(self, dx: float = 0.0, dy: float = 0.0) -> "Stroke":
        return replace(self, points=tuple((x + dx, y + dy) for x, y in self.points))

    def scaled(self, sx: float, sy: float | None = None) -> "Stroke":
        """Estica em torno do centro da caixa; a espessura não muda."""
        sy = sx if sy is None else sy
        x0, y0, x1, y1 = self.box()
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        points = tuple((cx + (x - cx) * sx, cy + (y - cy) * sy) for x, y in self.points)
        return replace(self, points=points)


def curve(
    cx: float,
    cy: float,
    w: float,
    shape: Callable[[float], float],
    width: float = MOUTH_WIDTH,
) -> Stroke:
    """Traço aberto: x vai de uma ponta à outra e y = cy + shape(s), com s de 0 a 1.

    O caminho vai e volta pelos mesmos pontos, então qualquer boca se transforma em
    outra sem salto.
    """
    half = MOUTH_POINTS // 2
    there = [(cx - w / 2 + w * i / half, cy + shape(i / half)) for i in range(half + 1)]
    return Stroke(tuple(there + there[-2:0:-1]), width)


def _line(cx: float, w: float, cy: float = MOUTH_Y) -> Stroke:
    return curve(cx, cy, w, lambda _s: 0.0)


def _arc(w: float, depth: float, cy: float = MOUTH_Y) -> Stroke:
    """Sorriso (depth > 0: o meio desce) ou arco para baixo (depth < 0)."""
    return curve(DESIGN_W / 2, cy, w, lambda s: depth * (math.sin(math.pi * s) - 0.5))


# (s, y) do zigue-zague; os s caem em pontos da boca (múltiplos de 1/32), então os bicos
# aparecem inteiros.
_ZIGZAG: tuple[Point, ...] = (
    (0.0, 0.0),
    (6 / 32, 0.0),
    (10 / 32, -20.0),
    (17 / 32, 30.0),
    (24 / 32, -16.0),
    (1.0, -16.0),
)


def _zigzag(s: float) -> float:
    """Linha de "escutando": reta, sobe, desce fundo, sobe e segue reta mais alta."""
    keys = _ZIGZAG
    for (s0, y0), (s1, y1) in zip(keys, keys[1:], strict=False):
        if s <= s1:
            return lerp(y0, y1, (s - s0) / (s1 - s0))
    return keys[-1][1]


def zed(cx: float, cy: float, size: float, width: float) -> Stroke:
    """Um "z" de dormir: traço de 4 pontos."""
    h = size / 2
    corners = ((cx - h, cy - h), (cx + h, cy - h), (cx - h, cy + h), (cx + h, cy + h))
    return Stroke(corners, width)


# Partes recolhidas (sem tamanho) não aparecem: a boca some dormindo e processando, os
# pontinhos só crescem processando e os "z" só dormindo.
NO_MOUTH = Stroke(((DESIGN_W / 2, MOUTH_Y),) * MOUTH_POINTS, 0.0)
NO_DOTS = tuple(Eye(DESIGN_W / 2 + dx, MOUTH_Y, 0, 0, 0) for dx in (-52, 0, 52))
ZZZ_FROM, ZZZ_TO = (630.0, 230.0), (750.0, 45.0)  # cada "z" sobe nessa diagonal
ZZZ_PERIOD = 3.0  # s que um "z" leva para subir e sumir; nasce um a cada terço
NO_ZS = (zed(*ZZZ_FROM, 0.0, 0.0),) * 3
NO_PILL = Eye(DESIGN_W / 2, MOUTH_Y, 0, 0, 0)


@dataclass(frozen=True)
class Face:
    left: Eye
    right: Eye
    mouth: Stroke = NO_MOUTH
    dots: tuple[Eye, ...] = NO_DOTS  # três pontinhos de "pensando"
    zs: tuple[Stroke, ...] = NO_ZS  # "zzz" de dormindo
    pill: Eye = NO_PILL  # boca cheia de falar

    def each(self, change: Callable[[Eye], Eye]) -> "Face":
        """Muda só os olhos."""
        return replace(self, left=change(self.left), right=change(self.right))

    def shifted(self, dx: float = 0.0, dy: float = 0.0) -> "Face":
        """Move o rosto inteiro (olhos, bocas, pontinhos e "z")."""
        return Face(
            self.left.moved(dx, dy),
            self.right.moved(dx, dy),
            self.mouth.moved(dx, dy),
            tuple(dot.moved(dx, dy) for dot in self.dots),
            tuple(z.moved(dx, dy) for z in self.zs),
            self.pill.moved(dx, dy),
        )

    def parts(self) -> tuple[Eye, ...]:
        """Formas cheias: olhos, pontinhos e a boca de falar."""
        return (self.left, self.right, *self.dots, self.pill)

    def strokes(self) -> tuple[Stroke, ...]:
        """Traços: boca e os três "z"."""
        return (self.mouth, *self.zs)


def _pair(
    gap: float,
    y: float,
    w: float,
    h: float,
    radius: float,
    smile: float = 0.0,
    lid: float = 0.0,
    tilt: float = 0.0,
) -> Face:
    center = DESIGN_W / 2
    return Face(
        Eye(center - gap, y, w, h, radius, smile, lid, tilt),
        Eye(center + gap, y, w, h, radius, smile, lid, tilt),
    )


# Bocas cheias, no estilo dos olhos, ao falar e no susto: o dono não gostou do "o" em
# traço.
TALK = Eye(DESIGN_W / 2, MOUTH_Y, 100, 56, 28)
_HMM = (Eye(250, 220, 140, 140, 56, lid=0.35), Eye(550, 212, 150, 168, 60))

EXPRESSIONS: dict[str, Face] = {
    "neutro": replace(_pair(150, 240, 150, 180, 60), mouth=_line(400, 110)),
    "feliz": replace(_pair(155, 252, 176, 176, 88, smile=1.0), mouth=_arc(130, 34)),
    "surpreso": replace(
        _pair(160, 232, 196, 196, 98), pill=Eye(DESIGN_W / 2, MOUTH_Y + 2, 46, 52, 23)
    ),
    "carinho": replace(_pair(150, 256, 170, 170, 85, smile=1.0), mouth=_arc(110, 28)),
    # Estados do robô (e alguns emojis da resposta).
    "escutando": replace(
        _pair(150, 236, 164, 200, 72), mouth=curve(400, MOUTH_Y - 5, 150, _zigzag)
    ),
    # Olha para o alto, um olho meio fechado e a boca de lado: "hmm" (emoji 🤔).
    "pensando": Face(_HMM[0], _HMM[1], _line(436, 40)),
    # Enquanto processa: o mesmo "hmm" e três pontinhos no lugar da boca, que sobem
    # um depois do outro, como alguém digitando.
    "carregando": Face(
        _HMM[0],
        _HMM[1],
        dots=tuple(Eye(400 + dx, MOUTH_Y, 30, 30, 15) for dx in (-52, 0, 52)),
    ),
    "rindo": replace(_pair(155, 250, 184, 150, 75, smile=1.0), mouth=_arc(170, 48)),
    # Um olho aberto e o outro fechado num arco.
    "piscadela": Face(
        Eye(250, 240, 150, 180, 60),
        Eye(550, 254, 172, 172, 86, smile=1.0),
        _arc(120, 30),
    ),
    "empolgado": replace(_pair(160, 226, 200, 200, 100), mouth=_arc(160, 44)),
    # Olhos de tamanhos diferentes, um meio fechado e inclinado; boca ondulada e torta.
    "confuso": Face(
        Eye(250, 248, 128, 128, 50, lid=0.28, tilt=-0.3),
        Eye(550, 234, 172, 192, 70),
        curve(
            430,
            MOUTH_Y + 2,
            90,
            lambda s: 6 * math.sin(3 * math.pi * s) - 12 * (s - 0.5),
        ),
    ),
    # Pálpebras descem do lado de dentro (tilt < 0); boca num arco curto para baixo.
    "bravo": replace(
        _pair(150, 246, 160, 150, 56, lid=0.32, tilt=-0.5),
        mouth=_arc(100, -16, MOUTH_Y + 8),
    ),
    # Boca em pílula, que abre e fecha no ritmo da fala (`talking`).
    "falando": replace(_pair(150, 240, 150, 176, 60), pill=TALK),
    "triste": replace(
        _pair(150, 258, 150, 150, 58, lid=0.32, tilt=0.4),
        mouth=_arc(110, -30, MOUTH_Y + 12),
    ),
    "sonolento": replace(_pair(150, 256, 150, 170, 60, lid=0.55), mouth=_line(400, 70)),
    "dormindo": _pair(150, 262, 150, 14, 7),  # olhos fechados: dois traços
}
# Repouso: 30 min acordado (olhando para os lados e piscando) e 1 h dormindo.
PROGRAM: tuple[tuple[str, float], ...] = (
    ("neutro", 1800.0),
    ("dormindo", 3600.0),
)
NEUTRAL_LOOP = 8.0  # s: o olhar e as piscadas do neutro se repetem
# Expressão de cada estado do robô; estado fora daqui (repouso) é o loop.
STATE_FACES = {
    "listening": "escutando",
    "transcribing": "carregando",
    "thinking": "carregando",
    "using_tool": "carregando",
    "using_camera": "carregando",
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
    "carregando": (4.0, 3.0),
    "falando": (3.2, 1.5),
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


def palette(color: str) -> tuple[str, str, str]:
    """Cores das camadas a partir da cor base: brilho escuro, borda e miolo."""
    base = parse_color(color)

    def tone(target: int, amount: float) -> str:
        channels = (round(lerp(c, target, amount)) for c in base)
        return "#" + "".join(f"{c:02x}" for c in channels)

    return tone(0, 0.7), tone(0, 0.0), tone(255, 0.10)


DEFAULT_PALETTE = palette(DEFAULT_COLOR)


def ease(t: float) -> float:
    """Suaviza 0..1 (começa e termina devagar)."""
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def mix_eye(a: Eye, b: Eye, t: float) -> Eye:
    return Eye(
        lerp(a.x, b.x, t),
        lerp(a.y, b.y, t),
        lerp(a.w, b.w, t),
        lerp(a.h, b.h, t),
        lerp(a.radius, b.radius, t),
        lerp(a.smile, b.smile, t),
        lerp(a.lid, b.lid, t),
        lerp(a.tilt, b.tilt, t),
    )


def mix_stroke(a: Stroke, b: Stroke, t: float) -> Stroke:
    points = tuple(
        (lerp(ax, bx, t), lerp(ay, by, t))
        for (ax, ay), (bx, by) in zip(a.points, b.points, strict=True)
    )
    return Stroke(points, lerp(a.width, b.width, t))


def mix_face(a: Face, b: Face, t: float) -> Face:
    return Face(
        mix_eye(a.left, b.left, t),
        mix_eye(a.right, b.right, t),
        mix_stroke(a.mouth, b.mouth, t),
        tuple(mix_eye(x, y, t) for x, y in zip(a.dots, b.dots, strict=True)),
        tuple(mix_stroke(x, y, t) for x, y in zip(a.zs, b.zs, strict=True)),
        mix_eye(a.pill, b.pill, t),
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


def talking(face: Face, u: float) -> Face:
    """A boca abre e fecha umas 4 vezes por segundo, com força variando, como sílabas.

    Fala com a boca da expressão (emoji durante a fala), em traço ou cheia; sem boca,
    com a pílula do "falando".
    """
    opening = abs(math.sin(math.pi * 4.2 * u)) * (
        0.6 + 0.4 * math.sin(2 * math.pi * 0.8 * u)
    )
    # Aberta, a boca fica um pouco mais estreita; fechada, vira um traço largo.
    sx, sy = 1.08 - 0.16 * opening, 0.25 + 0.75 * opening
    if face.mouth.width > 0:
        return replace(face, mouth=face.mouth.scaled(sx, sy))
    pill = face.pill if face.pill.w > 0 else TALK
    return replace(face, pill=pill.scaled(sx, sy))


def snore(u: float, index: int) -> Stroke:
    """O "z" `index` no instante `u` do sono: sobe em diagonal crescendo e some."""
    phase = (u / ZZZ_PERIOD - index / 3) % 1.0
    x, y = (lerp(a, b, phase) for a, b in zip(ZZZ_FROM, ZZZ_TO, strict=True))
    fade = min(1.0, phase / 0.15, (1.0 - phase) / 0.25)
    return zed(x, y, lerp(22.0, 50.0, phase), 7.0 * fade)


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
        hop = abs(math.sin(math.pi * 2.2 * u)) * 12.0 * max(0.0, envelope)
        face = face.shifted(dy=-hop)
    elif name == "carinho":
        # Olhos fechados de gosto, balançando devagar de um lado para o outro.
        sway = math.sin(2 * math.pi * 0.8 * u) * 14.0
        face = face.shifted(dx=sway)
    elif name == "surpreso" and TRANSITION <= u < TRANSITION + 0.5:
        # Já redondos, os olhos dão um salto rápido e voltam ao tamanho.
        pop = 1.0 + 0.12 * math.sin(math.pi * (u - TRANSITION) / 0.5)
        face = face.each(lambda eye: eye.scaled(pop))
    elif name == "escutando":
        # Atento: sem olhar para os lados, os olhos "respiram" devagar e o
        # zigue-zague da boca pulsa.
        breath = 1.0 + 0.03 * math.sin(2 * math.pi * 0.6 * u)
        pulse = 0.85 + 0.15 * math.sin(2 * math.pi * 0.8 * u)
        face = replace(
            face.each(lambda eye: eye.scaled(breath)),
            mouth=face.mouth.scaled(1.0, pulse),
        )
    elif name in ("pensando", "carregando"):
        # Olhar para o alto, indo e voltando devagar para o lado.
        drift = 45.0 + 12.0 * math.sin(2 * math.pi * 0.25 * u)
        face = face.each(lambda eye: eye.moved(drift))
        if name == "carregando":
            # Cada pontinho sobe e volta, um depois do outro, e depois todos param.
            dots = []
            for i, dot in enumerate(face.dots):
                phase = (1.3 * u - 0.2 * i) % 1.0
                bump = math.sin(math.pi * phase / 0.4) if phase < 0.4 else 0.0
                dots.append(dot.moved(dy=-16.0 * bump).scaled(1.0 + 0.2 * bump))
            face = replace(face, dots=tuple(dots))
    elif name == "rindo":
        # Gargalhada: sacode rápido para cima e para baixo.
        shake = abs(math.sin(math.pi * 4.0 * u)) * 10.0
        face = face.shifted(dy=-shake)
    elif name == "empolgado":
        # Olhos grandes que pulsam e pulam.
        pulse = 1.0 + 0.08 * abs(math.sin(math.pi * 2.0 * u))
        hop = abs(math.sin(math.pi * 2.0 * u)) * 8.0
        face = face.each(lambda eye: eye.scaled(pulse)).shifted(dy=-hop)
    elif name == "confuso":
        # Cabeça inclinando de um lado para o outro.
        tilt = math.sin(2 * math.pi * 0.5 * u) * 10.0
        face = replace(
            face, left=face.left.moved(dy=tilt), right=face.right.moved(dy=-tilt)
        )
    elif name == "bravo":
        tremble = math.sin(2 * math.pi * 7.0 * u) * 2.0
        face = face.shifted(dx=tremble)
    elif name == "falando":
        # Pequenos saltos no ritmo da fala.
        bob = abs(math.sin(math.pi * 2.6 * u)) * 6.0
        face = talking(face.each(lambda eye: eye.moved(dy=-bob)), u)
    elif name == "sonolento":
        nod = math.sin(2 * math.pi * 0.15 * u) * 6.0  # cochilando
        face = face.each(lambda eye: eye.moved(dy=nod))
    elif name == "dormindo":
        breath = math.sin(2 * math.pi * 0.2 * u) * 4.0  # respiração lenta
        face = replace(
            face.each(lambda eye: eye.moved(dy=breath)),
            zs=tuple(snore(u, index) for index in range(len(face.zs))),
        )
    if name in _REPEAT:
        period, at = _REPEAT[name]
        factor = blink_factor(u % period, (at,))
    else:
        factor = blink_factor(u, _BLINKS.get(name, ()))
    if factor < 1.0:
        face = face.each(lambda eye: eye.scaled(1.0, factor))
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
                # Parte do último quadro da fase anterior (ex.: com os "z" no ar).
                before, lasted = program[index - 1]
                previous = behave(before, lasted, lasted)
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
        if self._mode == "falando":  # emoji durante a fala: a boca da emoção fala
            over = talking(over, t - self._since)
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


def rounded_rect(
    x0: float, y0: float, x1: float, y1: float, radius: float
) -> list[float]:
    """Contorno de um retângulo de cantos redondos, sempre com o mesmo nº de pontos."""
    r = max(0.0, min(radius, (x1 - x0) / 2, (y1 - y0) / 2))
    corners = (
        (x1 - r, y0 + r, -90.0),
        (x1 - r, y1 - r, 0.0),
        (x0 + r, y1 - r, 90.0),
        (x0 + r, y0 + r, 180.0),
    )
    points: list[float] = []
    for cx, cy, start in corners:
        for step in range(CORNER_STEPS + 1):
            angle = math.radians(start + 90.0 * step / CORNER_STEPS)
            points += [cx + r * math.cos(angle), cy + r * math.sin(angle)]
    return points


def _shown(eye: Eye) -> float:
    """1 para uma parte de verdade; vai a 0 quando ela se recolhe (sem tamanho), para
    o brilho e as pálpebras de um pontinho escondido não aparecerem."""
    return min(1.0, max(eye.w, eye.h) / 20.0)


def eye_outline(eye: Eye, grow: float = 0.0) -> list[float]:
    grow *= _shown(eye)
    half_w, half_h = eye.w / 2 + grow, eye.h / 2 + grow
    return rounded_rect(
        eye.x - half_w,
        eye.y - half_h,
        eye.x + half_w,
        eye.y + half_h,
        eye.radius + grow,
    )


def eyelid_box(eye: Eye) -> list[float]:
    """Pálpebra de baixo: oval preto do tamanho do brilho externo do olho.

    Em smile=0 fica logo abaixo do olho; em smile=1 sobe e recorta o olho redondo
    num arco de pontas finas, como "^".
    """
    outer = LAYERS[0] * _shown(eye)
    half_w, half_h = eye.w / 2 + outer, eye.h / 2 + outer
    hidden = eye.y + 2 * half_h
    smiling = eye.y + 0.43 * eye.h
    cy = lerp(hidden, smiling, eye.smile)
    return [eye.x - half_w, cy - half_h, eye.x + half_w, cy + half_h]


def upper_lid(eye: Eye) -> list[float]:
    """Pálpebra de cima: polígono preto do topo do brilho até uma linha no olho.

    `lid` diz quanto da altura fica coberto e `tilt` inclina a linha (> 0 baixa o
    lado de fora, como triste). Em lid=0 e tilt=0 fica toda acima do olho.
    """
    outer = LAYERS[0] * _shown(eye)
    x0, x1 = eye.x - eye.w / 2 - outer, eye.x + eye.w / 2 + outer
    top = eye.y - eye.h / 2 - outer
    base = top + eye.lid * (eye.h + 2 * outer)
    drop = eye.tilt * 0.5 * eye.h
    # O lado de fora do olho esquerdo é o da esquerda.
    if eye.x < DESIGN_W / 2:
        left, right = base + drop, base - drop
    else:
        left, right = base - drop, base + drop
    return [x0, top - 1, x1, top - 1, x1, right, x0, left]


def _placement(width: float, height: float) -> tuple[float, float, float]:
    """Escala e deslocamento que fazem o projeto de 800x480 caber centralizado."""
    scale = min(width / DESIGN_W, height / DESIGN_H)
    return scale, (width - DESIGN_W * scale) / 2, (height - DESIGN_H * scale) / 2


def scene(face: Face, width: float, height: float) -> list[list[float]]:
    """Coordenadas em pixels de cada forma cheia, na ordem de desenho.

    Por parte (olhos e os três pontinhos): as camadas de LAYERS (polígonos), a
    pálpebra de baixo (oval) e a de cima (polígono).
    """
    scale, ox, oy = _placement(width, height)

    def place(points: list[float]) -> list[float]:
        return [
            (ox if index % 2 == 0 else oy) + value * scale
            for index, value in enumerate(points)
        ]

    items: list[list[float]] = []
    for eye in face.parts():
        items += [place(eye_outline(eye, grow)) for grow in LAYERS]
        items.append(place(eyelid_box(eye)))
        items.append(place(upper_lid(eye)))
    return items


def stroke_scene(
    face: Face, width: float, height: float
) -> list[tuple[list[float], float]]:
    """Traços (boca e "z") em pixels, na ordem de desenho: por traço, uma linha por
    camada de LAYERS, com a espessura em pixels (o brilho engrossa a linha; 0 =
    recolhido, não desenhar)."""
    scale, ox, oy = _placement(width, height)
    lines: list[tuple[list[float], float]] = []
    for stroke in face.strokes():
        points = [v for x, y in stroke.points for v in (ox + x * scale, oy + y * scale)]
        shown = min(1.0, stroke.width / 6.0)
        for grow in LAYERS:
            lines.append((points, (stroke.width + 2 * grow * shown) * scale))
    return lines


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
    Com `corner_enabled`, um toque no CORNER do rosto = "presenca" (liga/desliga a
    câmera de presença) e não conta para a sequência de toques.
    """

    def __init__(
        self, camera_enabled: bool = True, corner_enabled: bool = False
    ) -> None:
        self.camera_enabled, self.corner_enabled = camera_enabled, corner_enabled
        self.camera = False
        # Último ponto conhecido: a tela não repete a posição se o dedo voltar ao
        # mesmo lugar, então ela não é esquecida a cada pressão.
        self._where: tuple[float, float] | None = None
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
        self._where = (x, y)
        if self._pressed_at is None:
            return None
        if self._last is not None:
            distance = math.hypot(x - self._last[0], y - self._last[1])
            # Não acumular o ruído de um dedo parado como caminho de carinho.
            if distance <= STILL:
                return None
            self._path += distance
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
        if (
            self.corner_enabled
            and not self.camera
            and self._where is not None
            and self._where[0] >= 1 - CORNER
            and self._where[1] <= CORNER
        ):
            self._taps = []
            return "presenca"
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

    def request(self, view: str) -> str | None:
        """Pedido da voz ("camera"/"rosto"): a mesma ação dos toques, se couber."""
        if view == "camera" and self.camera_enabled and not self.camera:
            self.camera = True
            return "camera"
        if view == "rosto" and self.camera:
            self.camera_closed()
            return "rosto"
        return None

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


def touch_changes(data: bytes) -> list[bool | tuple[int, int] | None]:
    """Eventos crus do evdev: pressão (True), soltura (False), (eixo, valor) da
    posição em ABS_X/ABS_Y e fim do quadro (None, SYN_REPORT)."""
    usable = len(data) - len(data) % _INPUT_EVENT.size
    changes: list[bool | tuple[int, int] | None] = []
    for _sec, _usec, kind, code, value in _INPUT_EVENT.iter_unpack(data[:usable]):
        if kind == _EV_KEY and code == _BTN_TOUCH and value in (0, 1):
            changes.append(value == 1)
        elif kind == _EV_ABS and code in (_ABS_X, _ABS_Y):
            changes.append((code, value))
        elif kind == _EV_SYN and code == _SYN_REPORT:
            changes.append(None)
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
    moved = False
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
                elif change is not None:
                    position[change[0]] = change[1]
                    moved = True
                elif moved and len(position) == 2:
                    # Só no fim do quadro: o toque novo manda o x antes do y, e o x
                    # novo com o y do toque anterior parecia um salto do dedo.
                    x, y = position[_ABS_X] / span, position[_ABS_Y] / span
                    sink(clock(), (x, y))
                    moved = False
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


class Switch(Protocol):
    """Captura de presença: `enabled` lido a cada quadro, `toggle` pelo gesto."""

    enabled: bool

    def toggle(self) -> bool: ...


class ScreenControl:
    """Pedidos da voz para a tela ("camera" ou "rosto"), atendidos pela janela no
    próximo quadro. `showing_camera` é escrito só pela janela."""

    def __init__(self) -> None:
        self.requests: queue.SimpleQueue[str] = queue.SimpleQueue()
        self.showing_camera = False
        self._resume = False

    def follow(self, state: str) -> None:
        """Estado do turno. Só a foto do servidor (`using_camera`) tira a prévia da
        tela, porque a câmera atende um programa por vez; ela volta no fim do turno.
        Escutar, pensar e falar não mexem na câmera."""
        if state == "using_camera" and self.showing_camera:
            self.requests.put("rosto")
            self._resume = True

    def answered(self, view: str | None) -> None:
        """Fim do turno, com a escolha da resposta (ou None se não houve)."""
        if view == "face":
            self.requests.put("rosto")
        elif view == "camera" or self._resume:
            self.requests.put("camera")
        self._resume = False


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
    screen: ScreenControl | None = None,
    presence: Switch | None = None,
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
    flat = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    items: list[int] = []
    for _ in EXPRESSIONS["neutro"].parts():
        for color in colors:
            items.append(canvas.create_polygon(*flat, fill=color, outline=""))
        items.append(canvas.create_oval(0, 0, 0, 0, fill=BACKGROUND, outline=""))
        items.append(canvas.create_polygon(*flat, fill=BACKGROUND, outline=""))
    lines: list[int] = []
    for _ in EXPRESSIONS["neutro"].strokes():
        for color in colors:
            lines.append(
                canvas.create_line(
                    0,
                    0,
                    0,
                    0,
                    fill=color,
                    capstyle="round",
                    joinstyle="round",
                    state="hidden",
                )
            )
    mark: list[int] = []
    if presence is not None:
        mark.append(canvas.create_oval(0, 0, 0, 0, outline=""))
        mark.append(canvas.create_line(0, 0, 0, 0, fill="white", state="hidden"))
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
    frame_interval = 1 / fps
    next_frame = start
    guard = FullscreenGuard() if fullscreen else None
    gestures = Gestures(
        camera_enabled=camera is not None and touch is not None,
        corner_enabled=presence is not None,
    )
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
        elif action == "presenca" and presence is not None:
            presence.toggle()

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

    def draw_mark(on: bool) -> None:
        """Ponto vermelho: a câmera olha. Cinza riscado: desligada pelo dono."""
        w = canvas.winfo_width()
        r, c = w * 0.02, w * CORNER / 2
        dot, slash = mark
        canvas.coords(dot, w - c - r, c - r, w - c + r, c + r)
        canvas.itemconfigure(dot, fill=CAPTURING if on else PAUSED)
        canvas.coords(slash, w - c - r, c + r, w - c + r, c - r)
        canvas.itemconfigure(
            slash, width=max(2.0, r / 4), state="hidden" if on else "normal"
        )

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
        nonlocal next_frame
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
        while screen is not None and not screen.requests.empty():
            view = screen.requests.get_nowait()
            # A câmera em tela cheia esconderia os botões de aprovação.
            if shown is None or view == "rosto":
                handle(gestures.request(view), t)
        follow_camera(t)
        if screen is not None:
            screen.showing_camera = gestures.camera
        if (seconds and t >= seconds) or gestures.held(t):
            close()
            return
        if guard is not None and guard.due(t):
            keep_fullscreen()
        face = animator.frame(t)
        w, h = canvas.winfo_width(), canvas.winfo_height()
        for item, points in zip(items, scene(face, w, h), strict=True):
            canvas.coords(item, points)
        for item, (points, thickness) in zip(
            lines, stroke_scene(face, w, h), strict=True
        ):
            canvas.coords(item, points)
            # O Tk desenha linha de espessura 0 com 1 px: recolhida, fica escondida.
            visible = "normal" if thickness >= 0.5 else "hidden"
            canvas.itemconfigure(item, width=thickness, state=visible)
        if label is not None and status is not None:
            canvas.coords(label, canvas.winfo_width() / 2, canvas.winfo_height() - 30)
            canvas.itemconfigure(label, text=status(t))
        if presence is not None:
            draw_mark(presence.enabled)
        if panel:
            draw_panel(shown)
        next_frame = max(next_frame + frame_interval, time.monotonic())
        root.after(max(1, round((next_frame - time.monotonic()) * 1000)), tick)

    def press(event: Any) -> None:
        if touch is None and (prompt is None or prompt() is None):
            span = max(1, canvas.winfo_width())
            gestures.press(now())
            gestures.move(now(), event.x / span, event.y / span)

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
        help="repete só essa expressão (padrão: 30 min acordado e 1 h dormindo)",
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
