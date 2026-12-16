import math
import struct
import subprocess
from collections.abc import Sequence
from dataclasses import astuple
from pathlib import Path

import pytest

from neoson_robot import face as face_module
from neoson_robot.face import (
    BLINK,
    CAMERA_COMMAND,
    CORNER_STEPS,
    DEFAULT_PALETTE,
    EXPRESSIONS,
    HOLD_TO_CLOSE,
    LAYERS,
    MOOD,
    MOUTH_POINTS,
    MOUTH_WIDTH,
    PET_DISTANCE,
    PROGRAM,
    REACTION,
    TAP,
    TRANSITION,
    Animator,
    CameraView,
    Eye,
    Face,
    FullscreenGuard,
    Gestures,
    ScreenControl,
    Stroke,
    TouchEvent,
    behave,
    blink_factor,
    eye_outline,
    eyelid_box,
    find_touchscreen,
    has_touch_button,
    needs_fullscreen,
    palette,
    parse_color,
    program_face,
    read_touches,
    rounded_rect,
    scene,
    stroke_scene,
    touch_changes,
)

CYCLE = sum(duration for _, duration in PROGRAM)


def bounds(points: list[float]) -> tuple[float, float, float, float]:
    xs, ys = points[::2], points[1::2]
    return min(xs), min(ys), max(xs), max(ys)


def gap(a: Face, b: Face) -> float:
    """Maior diferença entre parâmetros de dois rostos (olhos, pontinhos e traços).

    Traço invisível nos dois (espessura < 0,5) não conta: ali a posição não aparece.
    """
    pairs = list(
        zip(
            [v for eye in a.parts() for v in astuple(eye)],
            [v for eye in b.parts() for v in astuple(eye)],
            strict=True,
        )
    )
    for x, y in zip(a.strokes(), b.strokes(), strict=True):
        pairs.append((x.width, y.width))
        if max(x.width, y.width) >= 0.5:
            pairs += zip(
                [c for point in x.points for c in point],
                [c for point in y.points for c in point],
                strict=True,
            )
    return float(max(abs(x - y) for x, y in pairs))


def height(stroke: Stroke) -> float:
    return stroke.box()[3] - stroke.box()[1]


def ends_and_middle(stroke: Stroke) -> tuple[float, float, float]:
    """y da ponta esquerda, do meio e da ponta direita (na ida do traço)."""
    there = stroke.points[: MOUTH_POINTS // 2 + 1]
    return there[0][1], there[len(there) // 2][1], there[-1][1]


def smiles(stroke: Stroke) -> bool:
    left, middle, right = ends_and_middle(stroke)
    return middle > max(left, right) + 1  # meio abaixo das pontas


def frowns(stroke: Stroke) -> bool:
    left, middle, right = ends_and_middle(stroke)
    return middle < min(left, right) - 1


def test_rounded_rect_keeps_point_count_and_bounds() -> None:
    for radius in (0.0, 20.0, 1000.0):  # 1000: vira pílula sem sair da caixa
        points = rounded_rect(10, 20, 110, 220, radius)
        assert len(points) == 2 * 4 * (CORNER_STEPS + 1)
        assert bounds(points) == pytest.approx((10, 20, 110, 220))


def test_glow_layers_grow_around_the_eye() -> None:
    eye = Eye(400, 240, 150, 180, 46)
    core = bounds(eye_outline(eye))
    outer = bounds(eye_outline(eye, LAYERS[0]))
    assert core == pytest.approx((325, 150, 475, 330))
    assert outer == pytest.approx((316, 141, 484, 339))


def test_eyelid_hides_below_eye_until_it_smiles() -> None:
    eye = Eye(400, 240, 176, 176, 88)
    lid_top = eyelid_box(eye)[1]
    glow_bottom = bounds(eye_outline(eye, LAYERS[0]))[3]
    assert lid_top >= glow_bottom - 1e-9

    happy = eyelid_box(Eye(400, 240, 176, 176, 88, smile=1.0))
    eye_top = 240 - 88
    assert eye_top < happy[1] < 240  # sobra só o arco de cima do olho
    assert (
        happy[0] < 400 - 88 and happy[2] > 400 + 88
    )  # cobre o olho inteiro na largura


def test_rest_is_half_an_hour_awake_and_an_hour_asleep() -> None:
    assert PROGRAM == (("neutro", 1800.0), ("dormindo", 3600.0))
    assert program_face(3.0)[0] == "neutro"
    assert program_face(1800.0 + 60)[0] == "dormindo"
    assert program_face(1800.0 + 3540)[0] == "dormindo"
    assert program_face(1800.0 + 60)[1].left.h < 30  # olhos fechados
    assert program_face(CYCLE + 3.0)[0] == "neutro"
    # Acordado, repete o olhar e as piscadas a cada 8 s; nunca sorri nem se assusta.
    assert program_face(8.0 * 100 + 2.8)[1].left.x == program_face(2.8)[1].left.x
    awake = [program_face(i * 0.37)[1].left for i in range(4865)]  # ~30 min
    assert max(eye.smile for eye in awake) == 0.0
    assert max(eye.w for eye in awake) < EXPRESSIONS["surpreso"].left.w


def test_no_jumps_between_expressions_or_when_the_loop_restarts() -> None:
    boundaries = [0.0, 8.0, 16.0, 1800.0, CYCLE, CYCLE + 1800.0]
    epsilon = 1e-4
    for boundary in boundaries:
        before = program_face(boundary - epsilon)[1]
        after = program_face(boundary + epsilon)[1]
        assert gap(before, after) < 0.5, boundary


def test_transition_eases_into_the_next_expression() -> None:
    calm, asleep = EXPRESSIONS["neutro"].left, EXPRESSIONS["dormindo"].left
    start = program_face(1800.0)[1].left
    middle = program_face(1800.0 + TRANSITION / 2)[1].left
    end = program_face(1800.0 + TRANSITION)[1].left
    assert start.h == pytest.approx(calm.h)
    assert asleep.h + 10 < middle.h < calm.h - 10
    assert end.h == pytest.approx(asleep.h)


def test_blinks_close_the_eyes_briefly() -> None:
    assert blink_factor(1.0 + BLINK / 2, (1.0,)) == pytest.approx(0.08)
    assert blink_factor(0.5, (1.0,)) == 1.0
    open_eye = program_face(0.6)[1].left
    blinking = program_face(1.0 + BLINK / 2)[1].left
    assert blinking.h == pytest.approx(open_eye.h * 0.08, rel=0.01)


def test_neutral_face_glances_to_both_sides() -> None:
    base = EXPRESSIONS["neutro"]
    left = program_face(2.8)[1]
    right = program_face(5.5)[1]
    assert left.left.x == pytest.approx(base.left.x - 60)
    assert right.right.x == pytest.approx(base.right.x + 60)
    assert left.left.h > left.right.h  # o olho do lado do olhar cresce


def test_petting_closes_the_eyes_happily_and_surprised_face_pops() -> None:
    base = EXPRESSIONS["carinho"].left
    animator = Animator()
    animator.react(1.0)
    eyes = [animator.frame(1.6 + i * 0.05).left for i in range(20)]
    assert all(eye.smile == pytest.approx(1.0) for eye in eyes)
    xs = [eye.x for eye in eyes]
    assert min(xs) < base.x - 5 and max(xs) > base.x + 5  # balança de lado
    assert all(eye.y == pytest.approx(base.y) for eye in eyes)  # sem pulo

    surprised = EXPRESSIONS["surpreso"].left
    popped = behave("surpreso", TRANSITION + 0.25, 4.5).left
    assert popped.w > surprised.w * 1.05


def test_petting_lasts_while_rubbing_without_restarting() -> None:
    animator = Animator()
    animator.react(2.0)
    assert animator.frame(2.0 + 1.0).left.smile == pytest.approx(1.0)
    animator.react(3.0)  # ainda esfregando: estende, sem voltar ao começo
    assert animator.frame(3.05).left.smile == pytest.approx(1.0)
    assert animator.frame(2.0 + REACTION + 0.1).left.smile == pytest.approx(1.0)
    assert animator.frame(3.0 + REACTION + 0.1).left.smile == 0.0
    assert animator.frame(3.5).left.smile == 0.0  # reação já terminou


def test_face_follows_robot_states_smoothly_and_returns_to_the_loop() -> None:
    animator = Animator()
    animator.frame(1.0)
    animator.follow("listening", 10.0)
    frames = [animator.frame(1.0 + i * 0.02) for i in range(1, 60)]
    assert max(gap(a, b) for a, b in zip(frames, frames[1:], strict=False)) < 10
    assert frames[-1].left.w == pytest.approx(EXPRESSIONS["escutando"].left.w, rel=0.05)

    animator.follow("thinking", 120.0)
    animator.frame(3.0)
    # Processando, os olhos viram os pontos do "carregando".
    assert animator.frame(3.0 + TRANSITION).left.w == pytest.approx(
        EXPRESSIONS["carregando"].left.w
    )
    animator.follow("idle", 0.0)
    animator.frame(4.0)
    # Depois de conversar, o repouso recomeça acordado (não volta a dormir na hora).
    awake = program_face(2 * TRANSITION)[1]
    assert gap(animator.frame(4.0 + TRANSITION), awake) < 1e-9

    # Erro some sozinho, como o aviso do peito: o rosto não fica triste para sempre.
    animator.follow("error", 5.0)
    animator.frame(10.0)
    assert animator.frame(10.0 + 1.0).left.tilt > 0
    animator.frame(10.0 + 5.0)
    assert gap(animator.frame(10.0 + 5.0 + TRANSITION), awake) < 1e-9


def test_talking_while_asleep_wakes_the_rest_program_up() -> None:
    animator = Animator()
    animator.frame(1900.0)
    assert animator.frame(1901.0).left.h < 30  # dormindo
    animator.follow("listening", 120.0)
    animator.frame(1902.0)
    animator.follow("idle", 0.0)
    animator.frame(1910.0)
    assert animator.frame(1912.0).left.h > 100  # acordado de novo


def test_emoji_expression_shows_for_a_while_over_the_state() -> None:
    animator = Animator()
    animator.follow("speaking", 120.0)
    animator.express("feliz")
    animator.express("zangado")  # desconhecida: ignorada, a anterior continua
    animator.frame(2.0)
    assert animator.frame(2.0 + 1.0).left.smile == pytest.approx(1.0)
    assert animator.frame(2.0 + MOOD + 0.1).left.smile == 0.0


def test_every_robot_state_and_server_expression_exists_on_the_face() -> None:
    from typing import get_args

    from neoson_contracts.events.v1.robot import Expression, RobotState

    assert set(get_args(Expression)) <= set(EXPRESSIONS)
    for state in RobotState:
        animator = Animator()
        animator.follow(state, 5.0)
        animator.frame(1.0)


def test_upper_lid_droops_on_the_outer_side_when_sad() -> None:
    per_eye = len(LAYERS) + 2
    sad = scene(EXPRESSIONS["triste"], 800, 480)
    # Pálpebra: (x0, topo), (x1, topo), (x1, y à direita), (x0, y à esquerda).
    left, right = sad[per_eye - 1], sad[2 * per_eye - 1]
    assert left[7] > left[5]  # olho esquerdo: o lado de fora é o da esquerda
    assert right[5] > right[7]
    calm = scene(EXPRESSIONS["neutro"], 800, 480)
    glow_top = bounds(calm[0])[1]
    assert max(calm[per_eye - 1][1::2]) <= glow_top  # neutro: toda acima do olho


def test_thinking_shows_three_dots_rising_one_after_another() -> None:
    rest = [dot.y for dot in EXPRESSIONS["carregando"].dots]
    assert EXPRESSIONS["carregando"].mouth.width == 0  # pontinhos no lugar da boca
    raised = []  # qual pontinho está mais alto, ao longo de uma volta
    for k in range(40):
        dots = behave("carregando", k / 40 / 1.3, math.inf).dots
        lift = [base - dot.y for base, dot in zip(rest, dots, strict=True)]
        assert all(0.0 <= value <= 16.0 + 1e-9 for value in lift)
        if max(lift) > 1.0:
            raised.append(lift.index(max(lift)))
    # Sobem da esquerda para a direita e depois todos param juntos.
    assert raised == sorted(raised) and set(raised) == {0, 1, 2}
    # Fora do "pensando", os pontinhos ficam recolhidos e não desenham nada.
    assert all(dot.w == 0 for dot in EXPRESSIONS["neutro"].dots)


def test_mouth_talks_while_speaking_and_keeps_talking_with_an_emoji() -> None:
    animator = Animator()
    animator.follow("speaking", 120.0)
    animator.frame(1.0)
    faces = [animator.frame(2.0 + i / 30) for i in range(60)]
    assert all(face.mouth.width == 0 for face in faces)  # sem o "o" em traço
    heights = [face.pill.h for face in faces]  # pílula cheia, como os olhos
    assert min(heights) < 0.4 * max(heights)  # abre e fecha
    assert max(heights) == pytest.approx(EXPRESSIONS["falando"].pill.h, rel=0.1)
    animator.express("feliz")
    animator.frame(5.0)
    mouths = [animator.frame(6.0 + i / 30).mouth for i in range(30)]
    assert all(smiles(mouth) for mouth in mouths)  # sorriso
    assert len({round(height(mouth)) for mouth in mouths}) > 5  # que continua falando


def test_every_mouth_is_a_stroke_with_the_same_number_of_points() -> None:
    # Mesmo número de pontos: qualquer expressão se transforma em qualquer outra.
    for name, face in EXPRESSIONS.items():
        assert len(face.mouth.points) == MOUTH_POINTS, name
        assert [len(z.points) for z in face.zs] == [4, 4, 4], name


def test_mouths_are_strokes_in_the_new_shapes() -> None:
    mouths = {name: face.mouth for name, face in EXPRESSIONS.items()}
    calm = mouths["neutro"]
    assert calm.width == MOUTH_WIDTH and height(calm) == 0  # reta
    assert calm.box()[2] - calm.box()[0] > 80
    assert all(smiles(mouths[name]) for name in ("feliz", "carinho", "rindo"))
    assert frowns(mouths["triste"]) and frowns(mouths["bravo"])
    assert mouths["surpreso"].width == 0  # susto: boca cheia, não traço
    assert height(mouths["escutando"]) > 40  # zigue-zague
    assert mouths["carregando"].width == 0  # processando: só os pontinhos
    assert mouths["dormindo"].width == 0


def test_no_mouth_is_a_hollow_o() -> None:
    # Preferência do dono: "o" em traço é desagradável; falar e susto usam boca cheia.
    for name, face in EXPRESSIONS.items():
        points = face.mouth.points  # traço aberto: a volta repete a ida
        assert all(points[i] == points[-i] for i in range(1, MOUTH_POINTS // 2)), name
    assert EXPRESSIONS["surpreso"].pill.w > 0
    assert EXPRESSIONS["falando"].pill.w > 0


def test_awake_rest_always_shows_the_mouth_and_sleep_shows_zzz() -> None:
    # Acordado (com olhares e piscadas), a boca nunca some nem muda; sem zzz.
    awake = [program_face(TRANSITION + i * 0.37)[1] for i in range(4864)]
    assert all(face.mouth.width == MOUTH_WIDTH for face in awake)
    assert all(z.width == 0 for face in awake for z in face.zs)
    assert len({face.mouth.points for face in awake}) == 1
    asleep = [program_face(1800.0 + TRANSITION + i * 0.21)[1] for i in range(100)]
    assert all(face.mouth.width == 0 for face in asleep)
    assert all(sum(z.width > 0 for z in face.zs) >= 2 for face in asleep)
    # Cada Z sobe ao longo da sua fase, crescendo.
    tops = [
        behave("dormindo", 0.3 + k * 0.5, math.inf).zs[0].box()[1] for k in range(5)
    ]
    assert tops == sorted(tops, reverse=True)


def test_wink_closes_one_eye_and_anger_lowers_the_inner_lids() -> None:
    wink = EXPRESSIONS["piscadela"]
    assert (wink.left.smile, wink.right.smile) == (0.0, 1.0)
    per_eye = len(LAYERS) + 2
    angry = scene(EXPRESSIONS["bravo"], 800, 480)
    left, right = angry[per_eye - 1], angry[2 * per_eye - 1]
    assert left[5] > left[7]  # olho esquerdo: o lado de dentro é o da direita
    assert right[7] > right[5]


def test_animator_rejects_phases_shorter_than_the_transition() -> None:
    with pytest.raises(ValueError):
        Animator((("neutro", TRANSITION),))
    with pytest.raises(ValueError):
        Animator(())


def test_scene_scales_and_centers_on_any_screen() -> None:
    calm = EXPRESSIONS["neutro"]
    items = scene(calm, 800, 480)
    # Olhos, três pontinhos e a boca de falar, cada um com camadas e as duas pálpebras.
    per_part = len(LAYERS) + 2
    assert len(items) == 6 * per_part
    hidden = items[2 * per_part :]  # pontinhos e boca de falar recolhidos: sem área
    assert all(len({round(v, 6) for v in points[::2]}) == 1 for points in hidden)
    assert bounds(items[2]) == pytest.approx(bounds(eye_outline(calm.left)))

    double = scene(calm, 1600, 960)
    assert double[2] == pytest.approx([2 * value for value in items[2]])

    wide = scene(calm, 1024, 480)  # sobra largura: centraliza
    assert wide[2][0] == pytest.approx(items[2][0] + 112)
    assert wide[2][1] == pytest.approx(items[2][1])

    # Traços (boca e três "z"), uma linha por camada; o brilho engrossa o traço.
    lines = stroke_scene(calm, 800, 480)
    assert len(lines) == 4 * len(LAYERS)
    mouth = [w for _, w in lines[: len(LAYERS)]]
    assert mouth == pytest.approx([MOUTH_WIDTH + 2 * grow for grow in LAYERS])
    assert all(w == 0 for _, w in lines[len(LAYERS) :])  # zzz recolhidos
    big = stroke_scene(calm, 1600, 960)
    assert big[2][1] == pytest.approx(2 * lines[2][1])
    assert big[2][0] == pytest.approx([2 * value for value in lines[2][0]])


def test_palette_derives_glow_rim_and_core_from_one_color() -> None:
    assert parse_color(" #1F66FF ") == (31, 102, 255)
    outer, rim, core = palette("#1f66ff")
    assert rim == "#1f66ff"
    assert outer == "#091f4c"  # 30% da cor: brilho escuro
    assert core == "#3575ff"  # 10% em direção ao branco: miolo um pouco mais claro
    assert DEFAULT_PALETTE == palette("#0a50ff")
    for bad in ("1f66ff", "#1f66f", "#1f66fz"):
        with pytest.raises(ValueError):
            parse_color(bad)


def test_cli_runs_window_with_chosen_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[object, ...]] = []

    def fake_run(
        animator: Animator,
        fps: int,
        fullscreen: bool,
        seconds: float,
        colors: tuple[str, str, str],
        touch: Path | None = None,
        camera: CameraView | None = None,
    ) -> None:
        has_camera = camera is not None
        calls.append(
            (animator.program, fps, fullscreen, seconds, colors, touch, has_camera)
        )

    screen = tmp_path / "event7"
    monkeypatch.setattr(face_module, "run_window", fake_run)
    monkeypatch.setattr(face_module, "find_touchscreen", lambda: screen)
    assert face_module.main([]) == 0
    options = [
        "--expression",
        "feliz",
        "--fps",
        "20",
        "--windowed",
        "--color",
        "#FF8800",
    ]
    assert face_module.main(options) == 0
    monkeypatch.setattr(face_module, "find_touchscreen", lambda: None)
    assert face_module.main([]) == 0
    assert calls == [
        (PROGRAM, 30, True, 0.0, DEFAULT_PALETTE, screen, True),
        ((("feliz", 6.0),), 20, False, 0.0, palette("#ff8800"), None, False),
        (PROGRAM, 30, True, 0.0, DEFAULT_PALETTE, None, False),
    ]


def test_cli_without_display_and_bad_options(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_display(
        animator: Animator,
        fps: int,
        fullscreen: bool,
        seconds: float,
        colors: tuple[str, str, str],
        touch: Path | None = None,
        camera: CameraView | None = None,
    ) -> None:
        raise RuntimeError("sem tela gráfica disponível.")

    monkeypatch.setattr(face_module, "run_window", no_display)
    monkeypatch.setattr(face_module, "find_touchscreen", lambda: None)
    assert face_module.main(["--seconds", "1"]) == 1
    assert "sem tela gráfica" in capsys.readouterr().err

    bad_options = (
        ["--fps", "2"],
        ["--seconds", "-1"],
        ["--expression", "zangado"],
        ["--color", "azul"],
        ["--color", "#12345"],
        ["--color", "#gg0000"],
    )
    for bad in bad_options:
        with pytest.raises(SystemExit) as error:
            face_module.main(bad)
        assert error.value.code == 2


def test_fullscreen_guard_checks_a_few_times_then_stops() -> None:
    guard = FullscreenGuard((0.5, 1.0, 2.0))
    assert not guard.due(0.2)
    assert guard.due(0.6)
    assert not guard.due(0.7)  # cada instante vale uma vez só
    assert guard.due(5.0)  # atrasado: junta os instantes vencidos numa conferência
    assert not guard.due(100.0)  # lista esgotada: nunca mais


def test_needs_fullscreen_only_when_window_is_clearly_smaller() -> None:
    assert needs_fullscreen(376, 290, 800, 480)  # janela do boot que falhou
    assert not needs_fullscreen(800, 480, 800, 480)
    assert not needs_fullscreen(790, 470, 800, 480)  # tolerância de 5%
    assert needs_fullscreen(800, 400, 800, 480)


def tap(gestures: Gestures, t: float) -> str | None:
    gestures.press(t)
    gestures.move(t + 0.02, 0.5, 0.5)
    gestures.move(t + 0.05, 0.51, 0.5)  # tremor de dedo parado
    return gestures.release(t + 0.1)


def rub(gestures: Gestures, t: float, strokes: int) -> list[str | None]:
    """Esfrega de um lado ao outro (0,3 de largura por vez) sem soltar."""
    gestures.press(t)
    actions = [gestures.move(t, 0.3, 0.4)]
    for i in range(1, strokes + 1):
        actions.append(gestures.move(t + 0.15 * i, 0.3 + 0.3 * (i % 2), 0.4))
    return [a for a in actions if a is not None]


def test_single_tap_does_nothing_and_rubbing_is_petting() -> None:
    gestures = Gestures()
    assert tap(gestures, 1.0) is None
    assert rub(gestures, 3.0, 1) == []  # deslizar pouco ainda não é carinho
    assert rub(gestures, 6.0, 4) == ["carinho"] * int(4 * 0.3 / PET_DISTANCE)
    assert gestures.release(7.0) is None
    assert gestures.move(7.5, 0.9, 0.9) is None  # dedo solto não esfrega


def test_three_quick_taps_open_camera_and_two_close_it() -> None:
    gestures = Gestures()
    assert [tap(gestures, t) for t in (1.0, 1.3, 1.6)] == [None, None, "camera"]
    assert gestures.camera
    assert rub(gestures, 3.0, 6) == []  # esfregar na câmera não faz nada
    gestures.release(4.0)
    assert tap(gestures, 5.0) is None  # um toque só não volta
    assert tap(gestures, 5.3) == "rosto"
    assert not gestures.camera
    assert tap(gestures, 8.0) is None


def test_gestures_never_overlap() -> None:
    gestures = Gestures()
    # Esfregar entre toques quebra a sequência: não abre a câmera.
    tap(gestures, 1.0)
    rub(gestures, 1.2, 4)
    gestures.release(1.4)
    assert [tap(gestures, t) for t in (1.6, 1.9)] == [None, None]
    assert not gestures.camera
    # Esfregar por mais de 3 s não fecha o rosto; segurar parado fecha.
    rub(gestures, 10.0, 30)
    assert not gestures.held(10.0 + HOLD_TO_CLOSE + 2)
    assert gestures.release(15.0) is None  # nem conta como toque
    gestures.press(20.0)
    gestures.move(20.5, 0.5, 0.5)
    gestures.move(21.0, 0.51, 0.51)
    assert gestures.held(20.0 + HOLD_TO_CLOSE)


def test_slow_taps_and_long_presses_are_not_a_sequence() -> None:
    gestures = Gestures()
    assert [tap(gestures, t) for t in (1.0, 2.0, 3.0)] == [None] * 3
    assert not gestures.camera
    gestures.press(10.0)
    assert gestures.release(10.0 + TAP + 0.05) is None  # não é toque curto
    gestures.press(20.0)
    assert not gestures.held(22.0)
    assert gestures.held(20.0 + HOLD_TO_CLOSE)


def test_long_press_tolerates_touchscreen_jitter_without_petting() -> None:
    gestures = Gestures()
    gestures.press(10.0)
    gestures.move(10.0, 0.5, 0.3)
    for i in range(1, 181):
        offset = 0.005 if i % 2 else -0.005
        assert gestures.move(10.0 + i / 60, 0.5 + offset, 0.3 - offset) is None
    assert not gestures.held(10.0 + HOLD_TO_CLOSE - 0.01)
    assert gestures.held(10.0 + HOLD_TO_CLOSE)
    assert gestures.release(14.0) is None
    assert not gestures.held(14.0)


def test_slow_drag_still_cancels_long_press() -> None:
    gestures = Gestures()
    gestures.press(10.0)
    gestures.move(10.0, 0.5, 0.3)
    for i in range(1, 61):
        gestures.move(10.0 + i / 20, 0.5 + i * 0.001, 0.3)
    assert not gestures.held(10.0 + HOLD_TO_CLOSE)
    assert gestures.release(14.0) is None


def test_camera_gestures_can_be_off_and_long_press_on_camera_keeps_it() -> None:
    off = Gestures(camera_enabled=False)
    assert [tap(off, t) for t in (1.0, 1.3, 1.6)] == [None, None, None]
    assert not off.camera

    on = Gestures()
    for t in (1.0, 1.3, 1.6):
        tap(on, t)
    on.press(5.0)
    assert not on.held(5.0 + 10 * HOLD_TO_CLOSE)
    on.camera_closed()
    assert not on.camera


def test_voice_requests_use_the_same_camera_actions_as_taps() -> None:
    off = Gestures(camera_enabled=False)
    assert off.request("camera") is None and not off.camera

    on = Gestures()
    assert on.request("rosto") is None
    assert on.request("camera") == "camera" and on.camera
    assert on.request("camera") is None  # já aberta
    assert on.request("rosto") == "rosto" and not on.camera
    assert on.request("tv") is None


def test_screen_control_lends_the_camera_only_for_a_photo() -> None:
    def drained(screen: ScreenControl) -> list[str]:
        views = []
        while not screen.requests.empty():
            views.append(screen.requests.get_nowait())
        return views

    screen = ScreenControl()
    screen.follow("using_camera")  # nada aberto: nada a liberar
    screen.answered("camera")
    assert drained(screen) == ["camera"]

    # Com a câmera na tela, escutar, pensar e falar não trazem o rosto de volta,
    # nem num turno que termina sem escolha (ruído ouvido na janela de conversa).
    screen.showing_camera = True
    for state in ("listening", "transcribing", "thinking", "using_tool", "speaking"):
        screen.follow(state)
    screen.answered(None)
    assert drained(screen) == []

    # A câmera é de um programa por vez: libera para a foto e volta depois,
    # inclusive quando o turno falha sem resposta.
    screen.follow("using_camera")
    assert drained(screen) == ["rosto"]
    screen.showing_camera = False
    screen.answered(None)
    assert drained(screen) == ["camera"]

    # Pedido de voltar ao rosto vence a volta automática.
    screen.showing_camera = True
    screen.follow("using_camera")
    screen.showing_camera = False
    screen.answered("face")
    assert drained(screen) == ["rosto", "rosto"]
    screen.answered(None)
    assert drained(screen) == []


def input_event(kind: int, code: int, value: int) -> bytes:
    return struct.pack("llHHi", 0, 0, kind, code, value)


def touch_caps() -> str:
    bits = struct.calcsize("l") * 8
    return f"{1 << (0x14A % bits):x}" + " 0" * (0x14A // bits)


def test_touch_changes_reads_the_touch_button_and_position() -> None:
    data = (
        input_event(1, 0x14A, 1)  # BTN_TOUCH pressionado
        + input_event(3, 0x35, 120)  # posição multitoque (ignorada)
        + input_event(3, 0x00, 400)  # ABS_X
        + input_event(3, 0x01, 240)  # ABS_Y
        + input_event(0, 0, 0)  # SYN
        + input_event(1, 0x14A, 0)  # BTN_TOUCH solto
        + input_event(1, 0x110, 1)  # outro botão
        + input_event(1, 0x14A, 2)  # repetição
    )
    expected = [True, (0, 400), (1, 240), None, False]  # None = fim do quadro (SYN)
    assert touch_changes(data) == expected
    assert touch_changes(data[:-5]) == expected  # evento cortado no fim


def test_touch_button_capability_bits() -> None:
    assert has_touch_button(touch_caps())
    assert not has_touch_button(" ".join(["0"] * 11))
    assert not has_touch_button("ffff")  # poucas palavras: o bit nem existe
    if struct.calcsize("l") == 8:
        assert has_touch_button("400 0 0 0 0 0")  # a tela de 7" da Pi


def test_find_touchscreen_picks_the_device_with_touch_button(tmp_path: Path) -> None:
    base = tmp_path / "sys/class/input"
    for name, caps in (("event5", None), ("event6", "3 0"), ("event7", touch_caps())):
        folder = base / name / "device" / "capabilities"
        folder.mkdir(parents=True)
        if caps is not None:
            (folder / "key").write_text(caps + "\n")
    assert find_touchscreen(tmp_path) == tmp_path / "dev/input/event7"
    (base / "event7/device/capabilities/key").write_text("0\n")
    assert find_touchscreen(tmp_path) is None


def test_read_touches_streams_presses_and_positions_until_the_end(
    tmp_path: Path,
) -> None:
    device = tmp_path / "event7"
    device.write_bytes(
        input_event(1, 0x14A, 1)
        + input_event(3, 0x00, 400)  # só x: ainda sem posição completa
        + input_event(3, 0x01, 240)
        + input_event(0, 0, 0)
        + input_event(3, 0x00, 600)
        + input_event(0, 0, 0)
        + input_event(1, 0x14A, 0)
        + input_event(0, 0, 0)
    )
    seen: list[tuple[float, object]] = []
    read_touches(device, lambda t, event: seen.append((t, event)), clock=lambda: 7.0)
    # Arquivo comum não tem eixo do evdev: escala pela largura de projeto (800).
    assert seen == [(7.0, True), (7.0, (0.5, 0.3)), (7.0, (0.75, 0.3)), (7.0, False)]
    read_touches(tmp_path / "nada", lambda t, event: seen.append((t, event)))
    assert len(seen) == 4


class FakeProcess:
    def __init__(self, stubborn: bool = False) -> None:
        self.code: int | None = None
        self.stubborn = stubborn
        self.calls: list[str] = []

    def poll(self) -> int | None:
        return self.code

    def terminate(self) -> None:
        self.calls.append("terminate")
        if not self.stubborn:
            self.code = -15

    def kill(self) -> None:
        self.calls.append("kill")
        self.code = -9

    def wait(self, timeout: float | None = None) -> int:
        self.calls.append("wait")
        if self.code is None:
            raise subprocess.TimeoutExpired("rpicam-hello", timeout or 0.0)
        return self.code


def test_camera_view_opens_once_and_closes_the_process() -> None:
    spawned: list[tuple[tuple[str, ...], FakeProcess]] = []

    def spawn(args: Sequence[str]) -> FakeProcess:
        spawned.append((tuple(args), FakeProcess()))
        return spawned[-1][1]

    camera = CameraView(spawn=spawn)
    assert not camera.running()
    assert camera.open() and camera.open()
    assert [args for args, _ in spawned] == [CAMERA_COMMAND]
    assert camera.running()
    camera.close()
    assert spawned[0][1].calls == ["terminate", "wait"]
    assert not camera.running()
    camera.close()  # de novo: nada a fazer
    assert spawned[0][1].calls == ["terminate", "wait"]


def test_camera_view_kills_stubborn_process_and_handles_missing_camera() -> None:
    stubborn = FakeProcess(stubborn=True)
    camera = CameraView(spawn=lambda args: stubborn)
    camera.open()
    camera.close()
    assert stubborn.calls == ["terminate", "wait", "kill", "wait"]

    def missing(args: Sequence[str]) -> FakeProcess:
        raise FileNotFoundError("rpicam-hello")

    assert not CameraView(spawn=missing).open()

    ended = FakeProcess()
    camera = CameraView(spawn=lambda args: ended)
    camera.open()
    ended.code = 1  # o rpicam-hello saiu sozinho (ex.: câmera desconectada)
    assert not camera.running()


def test_hold_after_a_touch_elsewhere_is_not_a_jump(tmp_path: Path) -> None:
    # No toque novo, a tela manda o x antes do y: juntar o x novo com o y do toque
    # anterior parecia um salto do dedo e cancelava o segurar.
    device = tmp_path / "event7"
    device.write_bytes(
        input_event(1, 0x14A, 1)
        + input_event(3, 0x00, 100)
        + input_event(3, 0x01, 100)
        + input_event(0, 0, 0)
        + input_event(1, 0x14A, 0)
        + input_event(0, 0, 0)
        + input_event(1, 0x14A, 1)  # segura parado em outro lugar
        + input_event(3, 0x00, 500)
        + input_event(3, 0x01, 300)
        + input_event(0, 0, 0)
    )
    seen: list[TouchEvent] = []
    read_touches(device, lambda _t, event: seen.append(event))
    assert seen == [True, (0.125, 0.125), False, True, (0.625, 0.375)]
    gestures = Gestures()
    for event in seen:
        if event is True:
            gestures.press(1.0)
        elif event is False:
            gestures.release(1.1)
        else:
            gestures.move(1.0, *event)
    assert gestures.held(1.0 + HOLD_TO_CLOSE)
