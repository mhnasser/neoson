import argparse
import logging
import os
import signal
import socket
import threading
from collections.abc import Sequence
from contextlib import closing
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from neoson_core.infrastructure.config import (
    ConfigError,
    ServerSettings,
    load_settings,
)
from neoson_core.infrastructure.db import connect, migrate
from neoson_core.infrastructure.logs import configure_logging
from neoson_core.infrastructure.speech_usage import SPEECH_USAGE_EVENT
from neoson_core.memory import curated, graph_extraction, vault_export
from neoson_core.skills import curation
from neoson_core.telemetry import (
    proposal_metrics,
    router_metrics,
    router_vault,
    skill_metrics,
    usage,
    vault,
)
from neoson_core.telemetry.pricing import Price
from neoson_worker.curation_main import limits_for
from neoson_worker.dashboard import dashboard_url
from neoson_worker.worker import Handler, RetryPolicy, Worker


def _game_url(settings: ServerSettings) -> str | None:
    if not settings.dashboard_url:
        return None
    try:
        return dashboard_url(settings.dashboard_url)
    except ConfigError:
        # Nota opcional: endereço ruim não pode parar o registro de uso.
        logging.getLogger("neoson_worker").warning(
            "NEOSON_DASHBOARD_URL inválido; a nota do jogo fica sem a página."
        )
        return None


def build_handlers(settings: ServerSettings | None = None) -> dict[str, list[Handler]]:
    """Uso e custo primeiro; depois o vault, que já lê o custo desta execução."""
    prices = {
        model: Price(p.input, p.output, p.cached_input)
        for model, p in (settings.llm_prices if settings else {}).items()
    }
    handlers = [Handler(usage.HANDLER_NAME, usage.UsageRecorder(prices))]
    memory_handlers = []
    skill_handlers = []
    router_handlers = []
    speech_handlers = []
    if settings is not None and settings.metrics_export_enabled:
        zone = ZoneInfo(settings.timezone)
        exporter = vault.VaultExporter(settings.vault_path, zone, _game_url(settings))
        handlers.append(Handler(vault.HANDLER_NAME, exporter))
        skill_handlers.append(Handler(vault.HANDLER_NAME, exporter))
        speech_handlers.append(Handler(vault.HANDLER_NAME, exporter))
        memory_exporter = vault_export.MemoryVaultExporter(settings.vault_path, zone)
        memory_handlers.append(Handler(vault_export.HANDLER_NAME, memory_exporter))
        router_handlers.append(
            Handler(
                router_vault.HANDLER_NAME,
                router_vault.RouterVaultExporter(
                    settings.vault_path, settings.db_path, settings.router_lab_db_path
                ),
            )
        )
    routes = {event_type: list(handlers) for event_type in usage.EVENT_TYPES}
    routes[curated.EVENT_TYPE] = memory_handlers
    routes[SPEECH_USAGE_EVENT] = speech_handlers
    routes.update({kind: list(router_handlers) for kind in router_metrics.EVENT_TYPES})
    routes.update(
        {event_type: list(skill_handlers) for event_type in skill_metrics.EVENT_TYPES}
    )
    routes.update(
        {
            event_type: list(skill_handlers)
            for event_type in proposal_metrics.EVENT_TYPES
        }
    )
    if settings is not None and settings.memory_graph_enabled:
        routes[curated.EVENT_TYPE].append(
            Handler(graph_extraction.HANDLER_NAME, graph_extraction.GraphScheduler())
        )
    if settings is not None and settings.curation_enabled:
        scheduler = Handler(
            curation.HANDLER_NAME, curation.Scheduler(limits_for(settings))
        )
        for kind in curation.EVENT_TYPES:
            routes.setdefault(kind, []).append(scheduler)
    return routes


def export_vault(settings: ServerSettings, days: int = 7) -> int:
    zone = ZoneInfo(settings.timezone)
    exporter = vault.VaultExporter(settings.vault_path, zone, _game_url(settings))
    memory_exporter = vault_export.MemoryVaultExporter(settings.vault_path, zone)
    today = datetime.now(zone).date()
    with closing(connect(settings.db_path)) as connection:
        migrate(connection)
        changed = {
            path
            for offset in range(days)
            for path in exporter.export(connection, today - timedelta(days=offset))
        }
        changed.update(memory_exporter.export(connection))
    if router_vault.RouterVaultExporter(
        settings.vault_path, settings.db_path, settings.router_lab_db_path
    ).export():
        changed.add(settings.vault_path / router_vault.PANEL)
    logging.getLogger("neoson_worker").info(
        "vault em %s: %d arquivo(s) atualizado(s)", settings.vault_path, len(changed)
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="neoson-worker", description="Consome os eventos da outbox do NeoSon."
    )
    parser.add_argument(
        "--once", action="store_true", help="processa o que estiver pronto e sai"
    )
    parser.add_argument(
        "--export-vault",
        action="store_true",
        help="regera no vault as notas dos últimos 7 dias e os dashboards, e sai",
    )
    parser.add_argument(
        "--router-lab",
        action="store_true",
        help="consome a outbox do banco de laboratório configurado",
    )
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as error:
        raise SystemExit(str(error)) from None
    configure_logging(
        settings.log_level,
        "worker",
        fmt=settings.log_format,
        file=settings.log_file,
        max_bytes=settings.log_max_bytes,
        backups=settings.log_backups,
    )

    if args.export_vault:
        return export_vault(settings)

    database = settings.router_lab_db_path if args.router_lab else settings.db_path
    if args.router_lab and not database.exists():
        logging.getLogger("neoson_worker").info(
            "Laboratório ausente; nenhum banco criado."
        )
        return 0

    worker = Worker(
        db_path=database,
        handlers=build_handlers(settings),
        worker_id=f"{socket.gethostname()}:{os.getpid()}",
        lease_seconds=settings.worker_lease_seconds,
        retry=RetryPolicy(max_attempts=settings.worker_max_attempts),
    )
    if args.once:
        processed = worker.run_once()
        logging.getLogger("neoson_worker").info("%d evento(s) reservado(s)", processed)
        return 0

    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    worker.run_forever(stop, settings.worker_poll_seconds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
