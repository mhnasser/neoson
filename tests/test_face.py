import math
import struct
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from neoson_robot import face as face_module
from neoson_robot.face import (
    BLINK,
    CAMERA_COMMAND,
    DEFAULT_PALETTE,
    DESIGN_H,
    DESIGN_W,
    EXPRESSIONS,
    HOLD_TO_CLOSE,
    LAYERS,
    MOOD,
    PET_DISTANCE,
    PINK,
    PROGRAM,
    REACTION,
    RED,
    TAP,
    TRANSITION,
    Animator,
    CameraView,
    Face,
    FullscreenGuard,
    Gestures,
    Mark,
    N,
    behave,
    blink_factor,
    find_touchscreen,
    has_touch_button,
    needs_fullscreen,
    outline,
    oval,
    palette,
    parse_color,
    program_face,
    read_touches,
    scene,
    touch_changes,
)

CYCLE = sum(duration for _, duration in PROGRAM)


def gap(a: Face, b: Face) -> float:
    """Maior distância entre os pontos dos olhos e da boca de dois rostos."""
    pairs = zip(
        a.left.points + a.right.points + a.mouth.points,
        b.left.points + b.right.points + b.mouth.points,
        strict=True,
    )
    return float(max(abs(x - y) for x, y in pairs))


def height(mark: Mark) -> float:
    return mark.size()[1]


def lid_tops(mark: Mark) -> tuple[float, float]:
    """Topo do olho na parte da esquerda e na da direita (y cresce para baixo)."""
    cx = mark.center()[0]
    pairs = list(zip(mark.points[::2], mark.points[1::2], strict=True))
    return (
        min(y for x, y in pairs if x < cx - 20),
        min(y for x, y in pairs if x > cx + 20),
    )


def test_every_expression_morphs_point_by_point_and_fits_the_screen() -> None:
    glow = LAYERS[0]
    for name in EXPRESSIONS:
        for u in (0.0, 0.7, 1.3, 2.9):
            face = behave(name, u, math.inf)
            for mark in (face.left, face.right, face.mouth):
                assert len(mark.points) == 2 * N, name
            for mark in (face.left, face.right, face.mouth, *face.extras):
                xs, ys = mark.points[::2], mark.points[1::2]
                assert glow <= min(xs) and max(xs) <= DESIGN_W - glow, name
                assert glow <= min(ys) and max(ys) <= DESIGN_H - glow, name


def test_outline_spaces_points_evenly_clockwise_from_the_top() -> None:
    counterclockwise = [(0.0, 0.0), (0.0, 100.0), (100.0, 100.0), (100.0, 0.0)]
    points = outline(counterclockwise, 8)
    pairs = list(zip(points[::2], points[1::2], strict=True))
    assert pairs[0] == pytest.approx((50.0, 0.0))  # meio do lado de cima
    assert pairs[1] == pytest.approx((100.0, 0.0))  # e segue para a direita
    steps = zip(pairs, pairs[1:] + pairs[:1], strict=True)
    assert {round(math.dist(a, b), 6) for a, b in steps} == {50.0}


def test_lids_droop_outside_when_sad_and_inside_when_angry() -> None:
    half = oval(400, 240, 50, 50, lid=0.5)
    assert min(half[1::2]) == pytest.approx(240)  # pálpebra cobre a metade de cima
    sad, angry = EXPRESSIONS["triste"], EXPRESSIONS["bravo"]
    left, right = lid_tops(sad.left)
    assert left > right + 10  # olho esquerdo: o lado de fora é a esquerda
    left, right = lid_tops(sad.right)
    assert right > left + 10
    left, right = lid_tops(angry.left)
    assert right > left + 10  # bravo: desce do lado de dentro
    left, right = lid_tops(angry.right)
    assert left > right + 10
    assert angry.left.color == angry.right.color == RED


def test_rest_alternates_awake_and_asleep_for_half_an_hour_each() -> None:
    assert PROGRAM == (("neutro", 1800.0), ("dormindo", 1800.0))
    assert program_face(3.0)[0] == "neutro"
    name, asleep = program_face(1800.0 + 60)
    assert name == "dormindo"
    assert height(asleep.left) < 40  # olhos fechados em arco
    assert asleep.extras  # "Z"s subindo
    assert program_face(CYCLE + 3.0)[0] == "neutro"
    # Acordado, repete o olhar e as piscadas a cada 8 s; só olhos, sem susto.
    again = program_face(8.0 * 100 + 2.8)[1].left.points
    assert again == pytest.approx(program_face(2.8)[1].left.points)
    awake = [program_face(TRANSITION + i * 2.99)[1] for i in range(600)]  # ~30 min
    assert all(face.mouth.hidden and not face.extras for face in awake)
    widest = max(face.left.size()[0] for face in awake)
    assert widest < EXPRESSIONS["surpreso"].left.size()[0]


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
    assert height(start) == pytest.approx(height(calm))
    assert height(asleep) + 10 < height(middle) < height(calm) - 10
    assert height(end) == pytest.approx(height(asleep))


def test_blinks_close_the_eyes_briefly() -> None:
    assert blink_factor(1.0 + BLINK / 2, (1.0,)) == pytest.approx(0.08)
    assert blink_factor(0.5, (1.0,)) == 1.0
    open_eye = program_face(0.6)[1].left
    blinking = program_face(1.0 + BLINK / 2)[1].left
    assert height(blinking) == pytest.approx(height(open_eye) * 0.08, rel=0.01)


def test_neutral_face_glances_to_both_sides() -> None:
    base = EXPRESSIONS["neutro"]
    left = program_face(2.8)[1]
    right = program_face(5.5)[1]
    assert left.left.center()[0] == pytest.approx(base.left.center()[0] - 60)
    assert right.right.center()[0] == pytest.approx(base.right.center()[0] + 60)
    assert height(left.left) > height(left.right)  # o olho do lado do olhar cresce


def test_petting_shows_swaying_hearts_and_surprised_face_pops() -> None:
    base = EXPRESSIONS["carinho"].left.center()
    animator = Animator()
    animator.react(1.0)
    eyes = [animator.frame(1.6 + i * 0.05).left for i in range(20)]
    assert all(eye.color == PINK for eye in eyes)
    xs = [eye.center()[0] for eye in eyes]
    assert min(xs) < base[0] - 5 and max(xs) > base[0] + 5  # balança de lado
    assert all(eye.center()[1] == pytest.approx(base[1]) for eye in eyes)  # sem pulo

    surprised = EXPRESSIONS["surpreso"].left
    popped = behave("surpreso", TRANSITION + 0.25, 4.5).left
    assert popped.size()[0] > surprised.size()[0] * 1.05


def test_petting_lasts_while_rubbing_without_restarting() -> None:
    animator = Animator()
    animator.react(2.0)
    assert animator.frame(2.0 + 1.0).left.color == PINK
    animator.react(3.0)  # ainda esfregando: estende, sem voltar ao começo
    assert animator.frame(3.05).left.color == PINK
    assert animator.frame(2.0 + REACTION + 0.1).left.color == PINK
    assert animator.frame(3.0 + REACTION + 0.1).left.color is None
    assert animator.frame(3.5).left.color is None  # reação já terminou


def test_face_follows_robot_states_smoothly_and_returns_to_the_loop() -> None:
    animator = Animator()
    animator.frame(1.0)
    animator.follow("listening", 10.0)
    frames = [animator.frame(1.0 + i * 0.02) for i in range(1, 60)]
    assert max(gap(a, b) for a, b in zip(frames, frames[1:], strict=False)) < 10
    listening = EXPRESSIONS["escutando"].left.size()[0]
    assert frames[-1].left.size()[0] == pytest.approx(listening, rel=0.05)
    assert frames[-1].extras  # ondas de som dos lados

    animator.follow("thinking", 120.0)
    animator.frame(3.0)
    # Processando, os olhos se recolhem e um anel de pontos gira.
    loading = animator.frame(3.0 + TRANSITION)
    assert loading.left.hidden and loading.right.hidden
    assert len(loading.extras) == 8
    animator.follow("idle", 0.0)
    animator.frame(4.0)
    # Depois de conversar, o repouso recomeça acordado (não volta a dormir na hora).
    awake = program_face(2 * TRANSITION)[1]
    assert gap(animator.frame(4.0 + TRANSITION), awake) < 1e-9

    # Erro some sozinho, como o aviso do peito: o rosto não fica triste para sempre.
    animator.follow("error", 5.0)
    animator.frame(10.0)
    sad = animator.frame(10.0 + 1.0)
    outer, inner = lid_tops(sad.left)
    assert outer > inner and sad.extras  # pálpebra caída e lágrimas
    animator.frame(10.0 + 5.0)
    assert gap(animator.frame(10.0 + 5.0 + TRANSITION), awake) < 1e-9


def test_talking_while_asleep_wakes_the_rest_program_up() -> None:
    animator = Animator()
    animator.frame(1900.0)
    assert height(animator.frame(1901.0).left) < 40  # dormindo
    animator.follow("listening", 120.0)
    animator.frame(1902.0)
    animator.follow("idle", 0.0)
    animator.frame(1910.0)
    assert height(animator.frame(1912.0).left) > 100  # acordado de novo


def test_emoji_expression_shows_for_a_while_over_the_state() -> None:
    def blushing(face: Face) -> bool:
        return any(mark.color == PINK for mark in face.extras)

    animator = Animator()
    animator.follow("speaking", 120.0)
    animator.express("feliz")
    animator.express("zangado")  # desconhecida: ignorada, a anterior continua
    animator.frame(2.0)
    assert blushing(animator.frame(2.0 + 1.0))
    talking = animator.frame(2.0 + MOOD + 0.1)
    assert not blushing(talking) and len(talking.extras) == 7  # barras da fala


def test_every_robot_state_and_server_expression_exists_on_the_face() -> None:
    from typing import get_args

    from neoson_contracts.events.v1.robot import Expression, RobotState

    assert set(get_args(Expression)) <= set(EXPRESSIONS)
    for state in RobotState:
        animator = Animator()
        animator.follow(state, 5.0)
        animator.frame(1.0)


def test_loading_ring_spins_around_the_center() -> None:
    for u in (0.0, 0.3, 0.7):
        ring = behave("carregando", u, math.inf)
        assert ring.left.hidden and ring.right.hidden and ring.mouth.hidden
        for mark in ring.extras:
            x, y = mark.center()
            assert math.hypot(x - 400, y - 240) == pytest.approx(86.0, abs=0.5)
    head = behave("carregando", 0.0, math.inf).extras[0]
    later = behave("carregando", 0.1, math.inf).extras[0]
    assert head.center() != pytest.approx(later.center())
    sizes = [mark.size()[0] for mark in behave("carregando", 0.0, math.inf).extras]
    assert sizes == sorted(sizes, reverse=True)  # cada ponto menor que o da frente


def test_wink_and_laughter_shapes() -> None:
    wink = EXPRESSIONS["piscadela"]
    assert height(wink.left) > 2 * height(wink.right)  # um aberto, outro em arco
    assert not wink.mouth.hidden
    laugh = EXPRESSIONS["rindo"]
    # ">" à esquerda e "<" à direita: a ponta aponta para o meio.
    left_tip = max(laugh.left.points[::2])
    assert left_tip - laugh.left.center()[0] > 20
    assert laugh.right.center()[0] - min(laugh.right.points[::2]) > 20


def test_animator_rejects_phases_shorter_than_the_transition() -> None:
    with pytest.raises(ValueError):
        Animator((("neutro", TRANSITION),))
    with pytest.raises(ValueError):
        Animator(())


def test_scene_layers_scale_and_center_on_any_screen() -> None:
    calm = EXPRESSIONS["neutro"]
    items = scene(calm, 800, 480)
    # Dois olhos (a boca escondida não sai), brilho de todos, depois borda e miolo.
    assert [width for _, _, width in items] == [28, 28, 12, 12, 0, 0]
    assert [color for _, color, _ in items] == [
        c for c in DEFAULT_PALETTE for _ in "lr"
    ]
    assert items[4][0] == pytest.approx(list(calm.left.points))

    double = scene(calm, 1600, 960)
    assert double[4][0] == pytest.approx([2 * value for value in items[4][0]])
    assert double[0][2] == 2 * items[0][2]

    wide = scene(calm, 1024, 480)  # sobra largura: centraliza
    assert wide[4][0][0] == pytest.approx(items[4][0][0] + 112)
    assert wide[4][0][1] == pytest.approx(items[4][0][1])

    hearts = scene(EXPRESSIONS["carinho"], 800, 480, palette("#ff8800"))
    assert hearts[-1][1] == palette(PINK)[2]  # corações rosa em qualquer cor base


def test_palette_derives_glow_rim_and_core_from_one_color() -> None:
    assert parse_color(" #1F66FF ") == (31, 102, 255)
    outer, rim, core = palette("#1f66ff")
    assert rim == "#1f66ff"
    assert outer == "#091d47"  # 28% da cor: brilho escuro
    assert core == "#6294ff"  # 30% em direção ao branco: miolo mais claro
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
    expected = [True, (0, 400), (1, 240), False]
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
        + input_event(1, 0x14A, 0)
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
