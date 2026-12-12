import json
import re
import threading
from http.server import ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path

import httpx2
import pytest

from neoson_core.infrastructure.config import ConfigError
from neoson_worker.dashboard import (
    MAX_BODY,
    Dashboard,
    dashboard_url,
    handler_for,
    main,
    send_once,
)
from neoson_worker.system_stats import Stats

KEY = "chave-de-teste-123456"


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
        assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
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
    for bad in (None, "", "ftp://x", "http://u:p@x", "http://x/?q=1", "http://x/#a"):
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
