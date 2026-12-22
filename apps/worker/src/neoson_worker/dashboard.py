"""Painel do sistema: a Pi serve no Wi-Fi a página com os números dela.

Além do hardware: serviços, avisos e erros do journal, uso do NeoSon (as contas do
vault) e a página do jogo pessoal (ADR-025). Tudo só leitura.
"""

import argparse
import json
import logging
import re
import socket
import sqlite3
import threading
import time
from collections import deque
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

from neoson_core.engine.game import EntryKind, GameError, Group, ReportQuery, week_start
from neoson_core.infrastructure.config import ConfigError, load_settings
from neoson_core.infrastructure.logs import configure_logging
from neoson_core.memory.game import report_view
from neoson_core.telemetry.metrics import recent_days, system_metrics
from neoson_worker.system_stats import LogLine, Stats, StatsReader, alerts, read_logs

logger = logging.getLogger("neoson_worker.dashboard")
PI_SAMPLE_SECONDS = 2.0  # Vários navegadores abertos não encurtam a medida da CPU.
SLOW_SECONDS = 30.0  # Journal de 24 h e contas do banco: lidos no máximo a cada 30 s.
HISTORY_SECONDS = 60.0
HISTORY_POINTS = 24 * 60  # 24 h de minuto em minuto; some quando o painel reinicia
HOT_C = 75.0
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
SYSTEM_ROUTES = {*FILES, "/api/estado", "/api/historico"}
GAME_ROUTES = {*GAME_FILES, "/api/jogo"}
PAGES = {"/", "/jogo"}
GAME_UNAVAILABLE = "Jogo indisponível."
WRONG_HOST = (
    "Abra o painel pelo endereço configurado em NEOSON_DASHBOARD_URL"
    " (ou pelo nome .local da Pi)."
)
# Nome do cabeçalho Host: [IPv6] ou nome/IPv4, porta opcional; nada de @, / etc.
HOST = re.compile(r"(?:\[([0-9a-f:.]+)\]|([a-z0-9._-]+))(?::[0-9]{1,5})?")
Reply = tuple[int, dict[str, str], bytes]
GameReader = Callable[[Mapping[str, str]], tuple[int, dict[str, object]]]
UsageReader = Callable[[], dict[str, object] | None]


def view(stats: Stats) -> dict[str, object]:
    """Números da Pi com os avisos e o limite de temperatura que a página pinta."""
    return {**stats.model_dump(), "alerts": alerts(stats, HOT_C), "hot_c": HOT_C}


class History:
    """CPU e RAM (%) de minuto em minuto, só na memória do painel."""

    def __init__(self) -> None:
        self._points: deque[tuple[int, float, float]] = deque(maxlen=HISTORY_POINTS)
        self._lock = threading.Lock()

    def add(self, when: float, stats: Stats) -> None:
        cpu = sum(stats.cpu) / len(stats.cpu)
        ram = 100 * stats.memory_used / stats.memory_total if stats.memory_total else 0
        with self._lock:
            self._points.append((round(when), round(cpu, 1), round(ram, 1)))

    def points(self) -> list[tuple[int, float, float]]:
        with self._lock:
            return list(self._points)


def record_forever(
    history: History, sample: Callable[[], Stats], interval: float = HISTORY_SECONDS
) -> None:
    """Com leitor próprio, a CPU de cada ponto é a média do minuto."""
    healthy = True
    while True:
        time.sleep(interval)
        try:
            history.add(time.time(), sample())
            healthy = True
        except (OSError, ValueError) as error:
            if healthy:  # Só a mudança de estado vai para o log.
                logger.warning("Falha no histórico (%s).", type(error).__name__)
            healthy = False


def _host_name(header: str) -> str:
    """Nome no cabeçalho Host, sem porta nem colchetes; vazio se for inválido."""
    match = HOST.fullmatch(header.strip().lower())
    return (match.group(1) or match.group(2)).rstrip(".") if match else ""


def allowed_hosts(url: str | None) -> frozenset[str]:
    """Nomes pelos quais o painel responde: o da Pi na rede, o local e o loopback."""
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


def _read_only(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(
        f"file:{quote(db.as_posix(), safe='/:')}?mode=ro",
        uri=True,
        isolation_level=None,
    )


def usage_reader(db: Path, zone: tzinfo) -> UsageReader:
    """Uso do NeoSon (hoje, 7 dias e a fila do worker) com as contas do vault."""

    def read() -> dict[str, object] | None:
        try:
            with closing(_read_only(db)) as connection:
                days = recent_days(connection, datetime.now(zone).date(), zone, 7)
                system = system_metrics(connection)
        except sqlite3.Error as error:
            logger.warning("Uso do NeoSon indisponível (%s).", type(error).__name__)
            return None
        costs = [day.cost_usd for day in days if day.cost_usd is not None]
        files = (db, db.with_name(f"{db.name}-wal"))
        return {
            "today": asdict(days[0], dict_factory=_iso),
            "week_runs": sum(day.runs_total for day in days),
            "week_cost_usd": round(sum(costs), 6) if costs else None,
            "outbox": dict(system.outbox),
            "retrying": system.retrying,
            "lag_s": system.avg_lag_seconds,
            "last_run_at": system.last_run_at.timestamp()
            if system.last_run_at
            else None,
            "db_bytes": sum(path.stat().st_size for path in files if path.exists()),
        }

    return read


def game_reader(db: Path, zone: tzinfo, interest_pct: int) -> GameReader:
    """Relatório do jogo (o mesmo da conversa) lido do banco em modo só leitura."""

    def read(params: Mapping[str, str]) -> tuple[int, dict[str, object]]:
        today = datetime.now(zone).date()
        try:
            query = _game_query(params, today)
            with closing(_read_only(db)) as connection:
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
    """Respostas HTTP sem socket; os números da Pi são lidos na hora."""

    def __init__(
        self,
        sample: Callable[[], Stats],
        clock: Callable[[], float] = time.monotonic,
        game: GameReader | None = None,
        allowed_hosts: frozenset[str] | None = None,
        usage: UsageReader = lambda: None,
        logs: Callable[[], list[LogLine]] = list,
        history: History | None = None,
    ) -> None:
        self._sample, self._clock = sample, clock
        self._game, self._hosts = game, allowed_hosts
        self._usage, self._logs, self._history = usage, logs, history
        self._lock = threading.Lock()
        self._pi: tuple[Stats, float] | None = None
        self._slow: tuple[dict[str, object] | None, list[LogLine], float] | None = None

    def respond(
        self, method: str, path: str, headers: Mapping[str, str], body: bytes
    ) -> Reply:
        url = urlsplit(path)
        path = url.path
        headers = {k.lower(): v for k, v in headers.items()}
        routes = SYSTEM_ROUTES | (GAME_ROUTES if self._game is not None else set())
        if method != "GET" or path not in routes:
            return self._json(404, {"erro": "Não encontrado."})
        # DNS rebinding: um site aberto por uma visita, apontado para o IP da Pi,
        # leria logs, uso e jogo como se fosse daqui; só os nomes da Pi respondem.
        if self._hosts is not None and (
            _host_name(headers.get("host", "")) not in self._hosts
        ):
            if path in PAGES:
                return self._reply(
                    421, WRONG_HOST.encode(), "text/plain; charset=utf-8", GAME_HEADERS
                )
            return self._json(421, {"erro": "Host não permitido."}, GAME_HEADERS)
        if path in FILES:
            return self._file(*FILES[path], GAME_HEADERS)
        if path == "/api/estado":
            return self._json(200, self.state())
        if path == "/api/historico":
            points = self._history.points() if self._history else []
            return self._json(200, {"interval_s": HISTORY_SECONDS, "points": points})
        if path in GAME_FILES:
            return self._file(*GAME_FILES[path], GAME_HEADERS)
        assert self._game is not None  # só /api/jogo sobra nas rotas
        return self._json(*self._game(dict(parse_qsl(url.query))), GAME_HEADERS)

    def state(self) -> dict[str, object]:
        with self._lock:
            now = self._clock()
            if self._pi is None or now - self._pi[1] >= PI_SAMPLE_SECONDS:
                self._pi = (self._sample(), now)
            if self._slow is None or now - self._slow[2] >= SLOW_SECONDS:
                self._slow = (self._usage(), self._logs(), now)
            pi, (usage, logs, _) = self._pi[0], self._slow
        return {
            "pi": view(pi),
            "neoson": usage,
            "logs": [asdict(line) for line in logs],
        }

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
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        # Opcional: diz por qual endereço o painel responde (além dos nomes da Pi).
        url = dashboard_url(settings.dashboard_url) if settings.dashboard_url else ""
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
    history = History()
    threading.Thread(
        target=record_forever, args=(history, StatsReader().sample), daemon=True
    ).start()
    try:
        zone = ZoneInfo(settings.timezone)
        game = game_reader(settings.db_path, zone, settings.game_interest_pct)
        board = Dashboard(
            reader.sample,
            game=game,
            allowed_hosts=allowed_hosts(url),
            usage=usage_reader(settings.db_path, zone),
            logs=read_logs,
            history=history,
        )
        server = ThreadingHTTPServer((args.host, args.port), handler_for(board))
        logger.info("Painel do sistema em http://%s:%s", args.host, args.port)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
