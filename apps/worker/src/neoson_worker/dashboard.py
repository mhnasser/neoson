"""Painel do sistema: a Pi serve a página no Wi-Fi e o notebook envia os números."""

import argparse
import json
import logging
import secrets
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import urlsplit

import httpx2
from pydantic import ValidationError

from neoson_core.infrastructure.config import ConfigError, load_settings
from neoson_core.infrastructure.logs import configure_logging
from neoson_worker.system_stats import Stats, StatsReader, alerts

logger = logging.getLogger("neoson_worker.dashboard")
MAX_BODY = 16384
STALE_SECONDS = 30.0
PI_SAMPLE_SECONDS = 2.0  # Vários navegadores abertos não encurtam a medida da CPU.
HOT_C = {"pi": 75.0, "notebook": 85.0}
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
    "/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
}
# Nada inline nem de fora; só números do hardware, sem botões nem dados do NeoSon.
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; base-uri 'none';"
    " form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
Reply = tuple[int, dict[str, str], bytes]


def view(stats: Stats, machine: str) -> dict[str, object]:
    """Números da máquina com os avisos e o limite de temperatura que a página pinta."""
    hot = HOT_C[machine]
    return {**stats.model_dump(), "alerts": alerts(stats, hot), "hot_c": hot}


class Dashboard:
    """Respostas HTTP sem socket: a Pi lida na hora e o último envio do notebook."""

    def __init__(
        self,
        sample: Callable[[], Stats],
        key: str,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._sample, self._key, self._clock = sample, key.encode(), clock
        self._lock = threading.Lock()
        self._pi: tuple[Stats, float] | None = None
        self._notebook: tuple[Stats, float] | None = None

    def respond(
        self, method: str, path: str, headers: Mapping[str, str], body: bytes
    ) -> Reply:
        path = urlsplit(path).path
        if method == "GET" and path in FILES:
            name, media = FILES[path]
            return self._reply(
                200, (files("neoson_worker") / "dashboard" / name).read_bytes(), media
            )
        if method == "GET" and path == "/api/estado":
            return self._json(200, self.state())
        if method == "POST" and path == "/api/notebook":
            return self._receive({k.lower(): v for k, v in headers.items()}, body)
        return self._json(404, {"erro": "Não encontrado."})

    def state(self) -> dict[str, object]:
        with self._lock:
            now = self._clock()
            if self._pi is None or now - self._pi[1] >= PI_SAMPLE_SECONDS:
                self._pi = (self._sample(), now)
            pi, notebook = self._pi[0], self._notebook
        return {
            "pi": view(pi, "pi"),
            "notebook": None
            if notebook is None
            else self._notebook_view(*notebook, now),
        }

    def _notebook_view(
        self, stats: Stats, received: float, now: float
    ) -> dict[str, object]:
        age = round(max(0.0, now - received), 1)
        if age > STALE_SECONDS:
            return {"stale": True, "age_s": age}
        return {**view(stats, "notebook"), "age_s": age, "stale": False}

    def _receive(self, headers: Mapping[str, str], body: bytes) -> Reply:
        given = headers.get("x-dashboard-key", "").encode()
        if not secrets.compare_digest(given, self._key):
            return self._json(401, {"erro": "Chave inválida."})
        try:
            length = int(headers.get("content-length", "0"))
        except ValueError:
            length = -1
        if length > MAX_BODY or len(body) > MAX_BODY:
            return self._json(413, {"erro": "Envio grande demais."})
        try:
            stats = Stats.model_validate_json(body)
        except ValidationError:
            return self._json(422, {"erro": "Números inválidos."})
        with self._lock:
            self._notebook = (stats, self._clock())
        return self._reply(204, b"", "text/plain; charset=utf-8")

    def _json(self, status: int, data: object) -> Reply:
        content = json.dumps(data, ensure_ascii=False).encode()
        return self._reply(status, content, "application/json; charset=utf-8")

    @staticmethod
    def _reply(status: int, content: bytes, media: str) -> Reply:
        return status, {**HEADERS, "Content-Type": media}, content


def handler_for(dashboard: Dashboard) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # Conexão parada não prende uma thread para sempre.

        def do_GET(self) -> None:
            self._answer(b"")

        def do_POST(self) -> None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            # Corpo grande não é lido: a resposta 413 sai e a conexão fecha.
            self._answer(self.rfile.read(length) if 0 <= length <= MAX_BODY else b"")

        def _answer(self, body: bytes) -> None:
            try:
                status, headers, content = dashboard.respond(
                    self.command, self.path, dict(self.headers.items()), body
                )
            except (OSError, ValueError) as error:
                logger.warning("Falha ao ler a máquina (%s).", type(error).__name__)
                status, headers, content = 500, dict(HEADERS), b""
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format: str, *args: object) -> None:
            pass  # Uma linha por requisição a cada 5 s só encheria o journal.

    return Handler


def send_once(http: httpx2.Client, sample: Callable[[], Stats], key: str) -> None:
    reply = http.post(
        "/api/notebook",
        content=sample().model_dump_json(),
        headers={"Content-Type": "application/json", "X-Dashboard-Key": key},
    )
    reply.raise_for_status()


def send_forever(
    url: str, key: str, sample: Callable[[], Stats], interval: float
) -> int:
    healthy = True
    with httpx2.Client(base_url=url, timeout=10) as http:
        while True:
            try:
                send_once(http, sample, key)
                if not healthy:
                    logger.info("O painel da Pi voltou a receber os números.")
                healthy = True
            except (httpx2.HTTPError, OSError, ValueError) as error:
                if healthy:  # Só a mudança de estado vai para o log.
                    logger.warning(
                        "Falha ao enviar ao painel (%s).", type(error).__name__
                    )
                healthy = False
            time.sleep(interval)


def dashboard_url(value: str | None) -> str:
    url = urlsplit(value or "")
    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ConfigError(
            "NEOSON_DASHBOARD_URL precisa ser http(s)://<ip-da-pi>:8090,"
            " sem credenciais."
        )
    return (value or "").rstrip("/")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="neoson-dashboard", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Pi: serve a página na rede de casa")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8090)
    send = commands.add_parser("send", help="notebook: envia os números para a Pi")
    send.add_argument("--interval", type=float, default=5.0)
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        secret = settings.dashboard_key
        key = secret.get_secret_value() if secret else ""
        if len(key) < 16:
            raise ConfigError(
                "NEOSON_DASHBOARD_KEY precisa de pelo menos 16 caracteres."
            )
        url = dashboard_url(settings.dashboard_url) if args.command == "send" else ""
    except ConfigError as error:
        raise SystemExit(str(error)) from None
    configure_logging(
        settings.log_level,
        "dashboard",
        fmt=settings.log_format,
        file=settings.log_file,
        max_bytes=settings.log_max_bytes,
        backups=settings.log_backups,
    )
    reader = StatsReader()
    try:
        if args.command == "send":
            return send_forever(url, key, reader.sample, max(args.interval, 1.0))
        server = ThreadingHTTPServer(
            (args.host, args.port), handler_for(Dashboard(reader.sample, key))
        )
        logger.info("Painel do sistema em http://%s:%s", args.host, args.port)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
