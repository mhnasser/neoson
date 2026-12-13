import asyncio
import json
import re
import socket
import threading
from datetime import date, datetime, timedelta
from http.server import ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx2
import pytest

import neoson_worker.dashboard as dashboard_module
from neoson_core.engine.game import Item, Mission, week_start
from neoson_core.infrastructure.config import ConfigError
from neoson_core.memory.game import SqliteGameStore
from neoson_worker.dashboard import (
    MAX_BODY,
    Dashboard,
    dashboard_url,
    game_reader,
    handler_for,
    main,
    send_once,
)
from neoson_worker.system_stats import Stats

KEY = "chave-de-teste-123456"
ZONE = ZoneInfo("America/Sao_Paulo")
NOW = datetime(2026, 12, 12, 18, 0, tzinfo=ZONE)
MON = date(2026, 12, 7)
GAME_FILES = ("/jogo", "/jogo.js", "/jogo.css", "/PressStart2P-Regular.ttf")
OBSIDIAN = "frame-ancestors app://obsidian.md"


def stats(**changes: object) -> Stats:
    values: dict[str, object] = {
        "cpu": [45.0, 70.0],
        "memory_used": 2,
        "memory_total": 8,
        "disk_used": 41,
        "disk_total": 100,
        "cpu_mhz": 1800.0,
        "cpu_max_mhz": 2400.0,
        "battery_percent": None,
        "on_battery": None,
        "temperature_c": 80.0,
        "uptime_s": 3600.0,
        "load1": 0.9,
        "processes": 218,
        "threads": 412,
        "services_down": [],
        "throttled": 0,
    }
    values.update(changes)
    return Stats.model_validate(values)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Sampler:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> Stats:
        self.calls += 1
        return stats()

    def sample(self) -> Stats:
        return self()


def dashboard(clock: Clock | None = None, sampler: Sampler | None = None) -> Dashboard:
    return Dashboard(sampler or Sampler(), KEY, clock=clock or Clock())


def post(board: Dashboard, body: bytes, key: str | None = KEY) -> int:
    headers = {"Content-Length": str(len(body))}
    if key is not None:
        headers["X-Dashboard-Key"] = key
    return board.respond("POST", "/api/notebook", headers, body)[0]


def state(board: Dashboard) -> dict[str, object]:
    status, headers, body = board.respond("GET", "/api/estado", {}, b"")
    assert status == 200 and headers["Content-Type"].startswith("application/json")
    result: dict[str, object] = json.loads(body)
    return result


def test_page_and_assets_have_security_headers() -> None:
    board = dashboard()
    for path in ("/", "/dashboard.js", "/dashboard.css", "/?atualizar=1"):
        status, headers, body = board.respond("GET", path, {}, b"")
        assert status == 200 and body
        assert "default-src 'self'" in headers["Content-Security-Policy"]
        assert OBSIDIAN in headers["Content-Security-Policy"]
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Cache-Control"] == "no-store"
    for path in ("/../dashboard.py", "/segredo.txt", "/dashboard"):
        assert board.respond("GET", path, {}, b"")[0] == 404


def test_state_without_notebook() -> None:
    result = state(dashboard())
    pi = result["pi"]
    assert isinstance(pi, dict)
    # A Pi usa o limite de 75 °C: 80 °C já é aviso.
    assert pi["alerts"] == ["Temperatura alta: 80 °C"] and pi["cpu"] == [45.0, 70.0]
    assert pi["hot_c"] == 75.0
    assert result["notebook"] is None


def test_notebook_post_requires_key_size_and_valid_json() -> None:
    board = dashboard()
    good = stats().model_dump_json().encode()
    assert post(board, good, key=None) == 401
    assert post(board, good, key="chave-errada-000000") == 401
    too_big = {"Content-Length": str(MAX_BODY + 1), "X-Dashboard-Key": KEY}
    assert board.respond("POST", "/api/notebook", too_big, b"")[0] == 413
    assert post(board, b"{nao e json") == 422
    assert post(board, b'{"cpu": [500]}') == 422
    assert board.respond("GET", "/api/notebook", {}, b"")[0] == 404
    assert state(board)["notebook"] is None


def test_notebook_post_then_stale_after_30s() -> None:
    clock = Clock()
    board = dashboard(clock)
    assert post(board, stats().model_dump_json().encode()) == 204
    notebook = state(board)["notebook"]
    assert isinstance(notebook, dict)
    # O notebook usa o limite de 85 °C: 80 °C não é aviso.
    assert notebook["alerts"] == [] and notebook["age_s"] == 0
    assert notebook["hot_c"] == 85.0
    assert notebook["stale"] is False and notebook["threads"] == 412
    clock.now += 31
    assert state(board)["notebook"] == {"stale": True, "age_s": 31.0}


def test_state_reuses_pi_sample_within_two_seconds() -> None:
    clock, sampler = Clock(), Sampler()
    board = dashboard(clock, sampler)
    state(board)
    clock.now += 1
    state(board)
    assert sampler.calls == 1
    clock.now += 1
    state(board)
    assert sampler.calls == 2


def test_page_never_injects_html_or_inline_code() -> None:
    folder = files("neoson_worker") / "dashboard"
    script = (folder / "dashboard.js").read_text(encoding="utf-8")
    page = (folder / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|eval\(", script)
    assert "<script>" not in page and "style=" not in page and "onclick" not in page
    assert "style:" not in script and ".style" not in script


def test_clock_is_not_announced_on_every_refresh() -> None:
    page = (files("neoson_worker") / "dashboard" / "index.html").read_text("utf-8")
    clock = re.search(r'<p[^>]*id="relogio"[^>]*>', page)
    assert clock is not None
    # A hora muda a cada 5 s: região viva faria o leitor de tela falar sem parar.
    assert "role=" not in clock.group(0) and "aria-live" not in clock.group(0)


def test_send_once_posts_stats_with_key() -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(204)

    with httpx2.Client(
        base_url="http://neoson-pi.local:8090", transport=httpx2.MockTransport(handle)
    ) as http:
        send_once(http, stats, KEY)
    (request,) = seen
    assert request.method == "POST" and request.url.path == "/api/notebook"
    assert request.headers["X-Dashboard-Key"] == KEY
    assert Stats.model_validate_json(request.content) == stats()


def test_send_once_raises_on_refusal() -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(401)

    with (
        httpx2.Client(
            base_url="http://neoson-pi.local:8090",
            transport=httpx2.MockTransport(handle),
        ) as http,
        pytest.raises(httpx2.HTTPStatusError),
    ):
        send_once(http, stats, KEY)


def test_dashboard_url_rejects_credentials_and_bad_scheme() -> None:
    assert (
        dashboard_url("http://neoson-pi.local:8090/") == "http://neoson-pi.local:8090"
    )
    assert dashboard_url("http://x:8090") == "http://x:8090"
    bad_urls = (None, "", "ftp://x", "http://u:p@x", "http://x/?q=1", "http://x/#a")
    for bad in (*bad_urls, "http://x:8090/painel"):
        with pytest.raises(ConfigError):
            dashboard_url(bad)


@pytest.mark.parametrize("key", [None, "curta"])
def test_main_refuses_missing_or_short_key(
    key: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # Nenhum neoson.env real entra no teste.
    monkeypatch.delenv("NEOSON_DASHBOARD_KEY", raising=False)
    if key is not None:
        monkeypatch.setenv("NEOSON_DASHBOARD_KEY", key)
    with pytest.raises(SystemExit, match="NEOSON_DASHBOARD_KEY"):
        main(["serve"])


def test_main_send_requires_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NEOSON_DASHBOARD_KEY", KEY)
    monkeypatch.delenv("NEOSON_DASHBOARD_URL", raising=False)
    with pytest.raises(SystemExit, match="NEOSON_DASHBOARD_URL"):
        main(["send"])


def test_http_server_round_trip() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(dashboard()))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with httpx2.Client(base_url=base, timeout=5) as http:
            send_once(http, stats, KEY)
            refused = http.post(
                "/api/notebook",
                content=b"x" * (MAX_BODY + 1),
                headers={"X-Dashboard-Key": KEY},
            )
            assert refused.status_code == 413
            reply = http.get("/api/estado")
            assert reply.status_code == 200
            assert reply.json()["notebook"]["processes"] == 218
            assert "frame-ancestors 'none'" in reply.headers["Content-Security-Policy"]
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def game_db(tmp_path: Path) -> Path:
    """Semana fictícia: 3× Caminhar, 1× Beber água e 2× Pastel (saldo -60)."""
    path = tmp_path / "neoson.db"
    store = SqliteGameStore(path)
    run = asyncio.run
    walk = run(store.save_mission(Mission(0, "Caminhar", "main", 4, 30), NOW))
    water = run(store.save_mission(Mission(0, "Beber água", "main", 7, 10), NOW))
    run(store.save_mission(Mission(0, "Meditar", "side", 7, 20), NOW))
    pastel = run(store.save_item(Item(0, "Pastel", 80), NOW))
    for n in range(3):
        run(store.log_mission(walk.id, MON + timedelta(n), None, None, None, NOW))
    run(store.log_mission(water.id, MON, None, None, None, NOW))
    run(store.consume(pastel.id, 2, MON + timedelta(2), None, None, NOW))
    return path


@pytest.fixture
def game_board(game_db: Path) -> Dashboard:
    return Dashboard(Sampler(), KEY, clock=Clock(), game=game_reader(game_db, ZONE, 10))


def game(board: Dashboard, query: str = "") -> tuple[int, dict[str, object]]:
    status, headers, body = board.respond("GET", f"/api/jogo{query}", {}, b"")
    assert headers["Content-Type"].startswith("application/json")
    assert OBSIDIAN in headers["Content-Security-Policy"]
    assert headers["Cache-Control"] == "no-store"
    data: dict[str, object] = json.loads(body)
    return status, data


def test_game_page_and_data_open_without_key(game_board: Dashboard) -> None:
    media = ("text/html", "text/javascript", "text/css", "font/ttf")
    for path, kind in zip(GAME_FILES, media, strict=True):
        status, headers, body = game_board.respond("GET", path, {}, b"")
        assert status == 200 and body and headers["Content-Type"].startswith(kind)
        assert OBSIDIAN in headers["Content-Security-Policy"]
        assert "default-src 'self'" in headers["Content-Security-Policy"]
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Cache-Control"] == "no-store"
    status, data = game(game_board, "?de=2026-12-07&ate=2026-12-13")
    entries = data["entries"]
    assert status == 200 and isinstance(entries, list)
    assert data["balance"] == sum(e["amount"] for e in entries) == -60
    assert (data["debt"], data["next_interest"]) == (60, 6)
    assert data["history"] == [
        {"start": "2026-12-07", "earned": 100, "spent": 160, "interest": 0, "net": -60}
    ]
    assert data["query"] == {
        "start": "2026-12-07",
        "end": "2026-12-13",
        "mission_id": None,
        "kind": None,
        "group": "week",
        "entries_limit": 200,
    }
    for name, keys in {
        "week": ("mission", "kind", "done", "target", "earned"),
        "growth": ("week", "mission", "done", "target"),
        "entries": ("id", "day", "kind", "label", "quantity", "amount", "reversed"),
        "history": ("start", "earned", "spent", "interest", "net"),
        "missions": ("id", "name", "kind"),
    }.items():
        rows = data[name]
        assert isinstance(rows, list) and rows, name
        assert set(keys) <= set(rows[0]), name
    missions = data["missions"]
    assert isinstance(missions, list)
    assert [
        (m["name"], m["kind"], m["weekly_target"], m["coins"], m["active"])
        for m in missions
    ] == [
        ("Caminhar", "main", 4, 30, 1),
        ("Beber água", "main", 7, 10, 1),
        ("Meditar", "side", 7, 20, 1),
    ]


def test_game_defaults_to_this_week_until_today(game_board: Dashboard) -> None:
    status, data = game(game_board)
    today = datetime.now(ZONE).date()
    query = data["query"]
    assert status == 200 and isinstance(query, dict)
    assert query["start"] == week_start(today).isoformat()
    assert query["end"] == today.isoformat() and query["group"] == "week"


def test_game_filters_by_mission_kind_and_group(game_board: Dashboard) -> None:
    _, everything = game(game_board, "?de=2026-12-07&ate=2026-12-13")
    missions = everything["missions"]
    assert isinstance(missions, list)
    walk = next(m["id"] for m in missions if m["name"] == "Caminhar")
    status, data = game(game_board, f"?de=2026-12-07&ate=2026-12-13&missao={walk}")
    entries = data["entries"]
    assert status == 200 and isinstance(entries, list)
    assert {e["label"] for e in entries} == {"Caminhar"} and len(entries) == 3
    status, data = game(game_board, "?de=2026-12-07&ate=2026-12-13&tipo=consume")
    entries = data["entries"]
    assert status == 200 and isinstance(entries, list)
    assert [(e["label"], e["amount"]) for e in entries] == [("2× Pastel", -160)]
    status, data = game(game_board, "?de=2026-12-07&ate=2026-12-13&agrupar=day")
    history = data["history"]
    assert status == 200 and isinstance(history, list)
    assert [b["start"] for b in history] == ["2026-12-07", "2026-12-08", "2026-12-09"]


@pytest.mark.parametrize(
    "query",
    [
        "?agrupar=ano",
        "?tipo=presente",
        "?missao=0",
        "?missao=-1",
        "?missao=abc",
        "?missao=%EF%BC%91",  # dígito "1" de largura total
        "?missao=99999999999999999999999",
        "?de=2026-13-01",
        "?ate=ontem",
    ],
)
def test_bad_parameters_are_a_400(game_board: Dashboard, query: str) -> None:
    status, data = game(game_board, query)
    assert status == 400 and isinstance(data["erro"], str) and data["erro"]


def test_bad_period_is_a_400_with_the_message(game_board: Dashboard) -> None:
    status, data = game(game_board, "?de=2026-12-13&ate=2026-12-07")
    assert status == 400 and "Período inválido" in str(data["erro"])


def test_game_api_is_read_only(game_board: Dashboard) -> None:
    for method in ("POST", "PUT", "DELETE"):
        assert game_board.respond(method, "/api/jogo", {}, b"{}")[0] == 404


def test_game_without_database_is_a_503(tmp_path: Path) -> None:
    empty = tmp_path / "vazio.db"
    empty.touch()  # arquivo sem as tabelas do jogo
    for path in (tmp_path / "nao-existe.db", empty):
        board = Dashboard(Sampler(), KEY, game=game_reader(path, ZONE, 10))
        assert game(board) == (503, {"erro": "Jogo indisponível."})
    assert not (tmp_path / "nao-existe.db").exists()  # só leitura: nada é criado


def test_system_page_opens_in_obsidian_but_its_data_refuses_frames(
    game_board: Dashboard,
) -> None:
    csp = game_board.respond("GET", "/", {}, b"")[1]["Content-Security-Policy"]
    assert OBSIDIAN in csp
    csp = game_board.respond("GET", "/api/estado", {}, b"")[1][
        "Content-Security-Policy"
    ]
    assert "frame-ancestors 'none'" in csp


def test_without_game_the_routes_do_not_exist() -> None:
    for path in (*GAME_FILES, "/api/jogo"):
        assert dashboard().respond("GET", path, {}, b"")[0] == 404


def test_every_page_has_the_menu() -> None:
    for name in ("index.html", "jogo.html"):
        html = (files("neoson_worker") / "dashboard" / name).read_text(encoding="utf-8")
        assert 'href="/"' in html and 'href="/jogo"' in html
        assert 'href="http://127.0.0.1:8000/painel"' in html
        assert "só no notebook, com o túnel" in html


def test_game_page_has_no_inline_or_remote_code() -> None:
    folder = files("neoson_worker") / "dashboard"
    page = (folder / "jogo.html").read_text(encoding="utf-8")
    script = (folder / "jogo.js").read_text(encoding="utf-8")
    style = (folder / "jogo.css").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", page)
    assert "style=" not in page and "onclick" not in page
    assert page.replace('href="http://127.0.0.1:8000/painel"', "").count("http") == 0
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|eval\(", script)
    assert "style:" not in script and ".style" not in script
    assert "http" not in script and "http" not in style and "@import" not in style


def test_font_ships_as_truetype_with_its_license() -> None:
    folder = files("neoson_worker") / "dashboard"
    font = (folder / "PressStart2P-Regular.ttf").read_bytes()
    assert font[:4] == b"\x00\x01\x00\x00" and len(font) > 10_000
    license_text = (folder / "OFL.txt").read_text(encoding="utf-8")
    assert "SIL OPEN FONT LICENSE" in license_text.upper()


def serve_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str | None
) -> tuple[list[tuple[object, ...]], list[Dashboard]]:
    """Roda `main serve` sem rede nem /proc; devolve as chamadas e o painel montado."""
    seen: list[tuple[object, ...]] = []
    boards: list[Dashboard] = []

    class Server:
        def __init__(self, *args: object) -> None:
            pass

        def serve_forever(self) -> None:
            raise KeyboardInterrupt

    def reader(*args: object) -> object:
        seen.append(args)
        return lambda params: (200, {})

    def handler(board: Dashboard) -> object:
        boards.append(board)
        return object()

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NEOSON_DASHBOARD_KEY", KEY)
    monkeypatch.setenv("NEOSON_DB_PATH", str(tmp_path / "jogo.db"))
    monkeypatch.setenv("NEOSON_TIMEZONE", "America/Sao_Paulo")
    monkeypatch.setenv("NEOSON_GAME_INTEREST_PCT", "10")
    if url is None:
        monkeypatch.delenv("NEOSON_DASHBOARD_URL", raising=False)
    else:
        monkeypatch.setenv("NEOSON_DASHBOARD_URL", url)
    monkeypatch.setattr(dashboard_module, "ThreadingHTTPServer", Server)
    monkeypatch.setattr(dashboard_module, "game_reader", reader)
    monkeypatch.setattr(dashboard_module, "handler_for", handler)
    monkeypatch.setattr(dashboard_module, "configure_logging", lambda *a, **k: None)
    monkeypatch.setattr(dashboard_module, "StatsReader", lambda: Sampler())
    monkeypatch.setattr(socket, "gethostname", lambda: "Neoson-Pi")
    assert main(["serve", "--port", "0"]) == 0
    return seen, boards


def test_main_serve_reads_the_game_from_the_configured_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen, _ = serve_main(tmp_path, monkeypatch, None)
    assert seen == [(tmp_path / "jogo.db", ZONE, 10)]


def test_main_serve_answers_the_game_only_on_its_own_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (board,) = serve_main(tmp_path, monkeypatch, "http://192.0.2.10:8090")
    for host in ("192.0.2.10:8090", "neoson-pi", "neoson-pi.local:8090", "localhost"):
        assert board.respond("GET", "/api/jogo", {"Host": host}, b"")[0] == 200
    for host in ("evil.example", "evil.example:8090", ""):
        assert board.respond("GET", "/api/jogo", {"Host": host}, b"")[0] == 421


def test_main_serve_refuses_a_bad_dashboard_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(SystemExit, match="NEOSON_DASHBOARD_URL"):
        serve_main(tmp_path, monkeypatch, "ftp://192.0.2.10")


def test_game_only_answers_on_allowed_hosts(game_db: Path) -> None:
    """Contra DNS rebinding: um site de fora apontado para a Pi não lê o jogo."""
    board = Dashboard(
        Sampler(),
        KEY,
        game=game_reader(game_db, ZONE, 10),
        allowed_hosts=frozenset({"neoson-pi.local", "192.0.2.10", "::1"}),
    )
    for host in ("neoson-pi.local", "NEOSON-PI.local:8090", "192.0.2.10:8090", "[::1]"):
        for path in ("/jogo", "/api/jogo"):
            assert board.respond("GET", path, {"Host": host}, b"")[0] == 200, host
    refused = (
        "evil.example",
        "evil.example:8090",
        "neoson-pi.local.evil.example",
        "evil.example@neoson-pi.local",
        "neoson-pi.local/x",
        "[::1",
        "",
    )
    for host in refused:
        for path in (*GAME_FILES, "/api/jogo"):
            status, headers, body = board.respond("GET", path, {"host": host}, b"")
            assert status == 421, (host, path)
            if path == "/jogo":
                assert headers["Content-Type"].startswith("text/plain")
                assert b"NEOSON_DASHBOARD_URL" in body
            else:
                assert json.loads(body) == {"erro": "Host não permitido."}
            assert OBSIDIAN in headers["Content-Security-Policy"]
    assert board.respond("GET", "/api/jogo", {}, b"")[0] == 421  # sem Host
    # A página do sistema não muda: só números do hardware, por qualquer nome.
    assert board.respond("GET", "/", {"Host": "evil.example"}, b"")[0] == 200


def test_database_path_with_special_characters_stays_read_only(tmp_path: Path) -> None:
    folder = tmp_path / "a#b"
    folder.mkdir()
    path = folder / "neoson.db"
    store = SqliteGameStore(path)
    asyncio.run(store.save_mission(Mission(0, "Caminhar", "main", 4, 30), NOW))
    board = Dashboard(Sampler(), KEY, game=game_reader(path, ZONE, 10))
    assert game(board)[0] == 200
    assert {p.name for p in tmp_path.iterdir()} == {"a#b"}  # nenhum "a" criado ao lado
    assert {p.name.split(".db")[0] for p in folder.iterdir()} == {"neoson"}
