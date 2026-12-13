"""Painel do sistema: a Pi serve a página no Wi-Fi e o notebook envia os números.

Além dos números do hardware, serve a página do jogo pessoal, só leitura (ADR-025).
"""

import argparse
import json
import logging
import re
import secrets
import socket
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import asdict
from datetime import date, datetime, tzinfo
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from typing import cast, get_args
from urllib.parse import parse_qsl, quote, urlsplit
from zoneinfo import ZoneInfo

import httpx2
from pydantic import ValidationError

from neoson_core.engine.game import EntryKind, GameError, Group, ReportQuery, week_start
from neoson_core.infrastructure.config import ConfigError, load_settings
from neoson_core.infrastructure.logs import configure_logging
from neoson_core.memory.game import report_view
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
GAME_FILES = {
    "/jogo": ("jogo.html", "text/html; charset=utf-8"),
    "/jogo.js": ("jogo.js", "text/javascript; charset=utf-8"),
    "/jogo.css": ("jogo.css", "text/css; charset=utf-8"),
    "/PressStart2P-Regular.ttf": ("PressStart2P-Regular.ttf", "font/ttf"),
}
# Nada inline nem de fora; sem botões. Dados do NeoSon, só o jogo, e só leitura.
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; base-uri 'none';"
    " form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
# As páginas (sistema e jogo) também abrem dentro do Obsidian; a API do sistema não.
GAME_HEADERS = {
    **HEADERS,
    "Content-Security-Policy": HEADERS["Content-Security-Policy"].replace(
        "frame-ancestors 'none'", "frame-ancestors app://obsidian.md"
    ),
}
GAME_ROUTES = {*GAME_FILES, "/api/jogo"}
GAME_UNAVAILABLE = "Jogo indisponível."
WRONG_HOST = (
    "Abra o jogo pelo endereço configurado em NEOSON_DASHBOARD_URL"
    " (ou pelo nome .local da Pi)."
)
# Nome do cabeçalho Host: [IPv6] ou nome/IPv4, porta opcional; nada de @, / etc.
HOST = re.compile(r"(?:\[([0-9a-f:.]+)\]|([a-z0-9._-]+))(?::[0-9]{1,5})?")
Reply = tuple[int, dict[str, str], bytes]
GameReader = Callable[[Mapping[str, str]], tuple[int, dict[str, object]]]


def view(stats: Stats, machine: str) -> dict[str, object]:
    """Números da máquina com os avisos e o limite de temperatura que a página pinta."""
    hot = HOT_C[machine]
    return {**stats.model_dump(), "alerts": alerts(stats, hot), "hot_c": hot}


def _host_name(header: str) -> str:
    """Nome no cabeçalho Host, sem porta nem colchetes; vazio se for inválido."""
    match = HOST.fullmatch(header.strip().lower())
    return (match.group(1) or match.group(2)).rstrip(".") if match else ""


def allowed_hosts(url: str | None) -> frozenset[str]:
    """Nomes pelos quais o jogo responde: o da Pi na rede, o local e o loopback."""
    name = socket.gethostname().lower()
    hosts = {"localhost", "127.0.0.1", "::1", name, f"{name}.local"}
    if url:
        hosts.add(urlsplit(url).hostname or "")
    return frozenset(hosts - {""})


def _day(text: str | None, default: date) -> date:
    if text is None:
        return default
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise GameError(f"Data inválida: '{text}'. Use AAAA-MM-DD.") from None


def _game_query(params: Mapping[str, str], today: date) -> ReportQuery:
    """Filtros da página; chegam de qualquer aparelho do Wi-Fi e são conferidos aqui."""
    group = params.get("agrupar", "week")
    if group not in get_args(Group):
        raise GameError("Agrupamento inválido: use day, week ou month.")
    kind = params.get("tipo")
    if kind is not None and kind not in get_args(EntryKind):
        raise GameError(f"Tipo inválido: use {', '.join(get_args(EntryKind))}.")
    mission = params.get("missao")
    # Só dígitos ASCII e no máximo 18: cabe no INTEGER do SQLite.
    if mission is not None and not re.fullmatch(r"[1-9][0-9]{0,17}", mission):
        raise GameError("Missão inválida: use o número da missão.")
    return ReportQuery(
        start=_day(params.get("de"), week_start(today)),
        end=_day(params.get("ate"), today),
        mission_id=None if mission is None else int(mission),
        kind=cast(EntryKind | None, kind),
        group=cast(Group, group),
    )


def _iso(items: list[tuple[str, object]]) -> dict[str, object]:
    return {k: v.isoformat() if isinstance(v, date) else v for k, v in items}


def game_reader(db: Path, zone: tzinfo, interest_pct: int) -> GameReader:
    """Relatório do jogo (o mesmo da conversa) lido do banco em modo só leitura."""

    def read(params: Mapping[str, str]) -> tuple[int, dict[str, object]]:
        today = datetime.now(zone).date()
        try:
            query = _game_query(params, today)
            with closing(
                sqlite3.connect(
                    f"file:{quote(db.as_posix(), safe='/:')}?mode=ro",
                    uri=True,
                    isolation_level=None,
                )
            ) as connection:
                connection.row_factory = sqlite3.Row
                report = report_view(connection, query, today, interest_pct)
                missions = [  # filtros e a meta da semana (moedas × vezes)
                    dict(row)
                    for row in connection.execute(
                        "SELECT id, name, kind, weekly_target, coins, active"
                        " FROM game_missions ORDER BY id"
                    )
                ]
        except GameError as error:
            return 400, {"erro": str(error)}
        except sqlite3.Error as error:  # banco ausente, sem as tabelas ou corrompido
            logger.warning("Jogo indisponível (%s).", type(error).__name__)
            return 503, {"erro": GAME_UNAVAILABLE}
        return 200, {
            **asdict(report, dict_factory=_iso),
            "query": asdict(query, dict_factory=_iso),
            "missions": missions,
        }

    return read


class Dashboard:
    """Respostas HTTP sem socket: a Pi lida na hora e o último envio do notebook."""

    def __init__(
        self,
        sample: Callable[[], Stats],
        key: str,
        clock: Callable[[], float] = time.monotonic,
        game: GameReader | None = None,
        allowed_hosts: frozenset[str] | None = None,
    ) -> None:
        self._sample, self._key, self._clock = sample, key.encode(), clock
        self._game, self._hosts = game, allowed_hosts
        self._lock = threading.Lock()
        self._pi: tuple[Stats, float] | None = None
        self._notebook: tuple[Stats, float] | None = None

    def respond(
        self, method: str, path: str, headers: Mapping[str, str], body: bytes
    ) -> Reply:
        url = urlsplit(path)
        path = url.path
        headers = {k.lower(): v for k, v in headers.items()}
        if method == "GET" and path in FILES:
            return self._file(*FILES[path], GAME_HEADERS)
        if method == "GET" and path == "/api/estado":
            return self._json(200, self.state())
        if method == "POST" and path == "/api/notebook":
            return self._receive(headers, body)
        if self._game is not None and method == "GET" and path in GAME_ROUTES:
            # DNS rebinding: um site aberto por uma visita, apontado para o IP da Pi,
            # leria o jogo como se fosse daqui; só os nomes da própria Pi respondem.
            if self._hosts is not None and (
                _host_name(headers.get("host", "")) not in self._hosts
            ):
                if path == "/jogo":
                    return self._reply(
                        421,
                        WRONG_HOST.encode(),
                        "text/plain; charset=utf-8",
                        GAME_HEADERS,
                    )
                return self._json(421, {"erro": "Host não permitido."}, GAME_HEADERS)
            if path in GAME_FILES:
                return self._file(*GAME_FILES[path], GAME_HEADERS)
            return self._json(*self._game(dict(parse_qsl(url.query))), GAME_HEADERS)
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

    def _file(self, name: str, media: str, headers: Mapping[str, str]) -> Reply:
        content = (files("neoson_worker") / "dashboard" / name).read_bytes()
        return self._reply(200, content, media, headers)

    def _json(
        self, status: int, data: object, headers: Mapping[str, str] = HEADERS
    ) -> Reply:
        content = json.dumps(data, ensure_ascii=False).encode()
        return self._reply(status, content, "application/json; charset=utf-8", headers)

    @staticmethod
    def _reply(
        status: int, content: bytes, media: str, headers: Mapping[str, str] = HEADERS
    ) -> Reply:
        return status, {**headers, "Content-Type": media}, content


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
        or url.path not in ("", "/")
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
        # Na Pi a URL é opcional: diz por qual endereço a página do jogo responde.
        url = (
            dashboard_url(settings.dashboard_url)
            if args.command == "send" or settings.dashboard_url
            else ""
        )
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
        game = game_reader(
            settings.db_path, ZoneInfo(settings.timezone), settings.game_interest_pct
        )
        server = ThreadingHTTPServer(
            (args.host, args.port),
            handler_for(
                Dashboard(
                    reader.sample, key, game=game, allowed_hosts=allowed_hosts(url)
                )
            ),
        )
        logger.info("Painel do sistema em http://%s:%s", args.host, args.port)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
