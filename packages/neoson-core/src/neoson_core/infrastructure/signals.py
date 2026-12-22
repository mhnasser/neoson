"""Leituras da saúde do sistema e das alterações de agenda feitas pelo NeoSon."""

import asyncio
import re
import subprocess
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from neoson_core.engine.signals import Health
from neoson_core.infrastructure.backup import MANIFEST
from neoson_core.infrastructure.db import connect
from neoson_core.infrastructure.outbox import iso

# Só `failed`: o systemd reinicia o serviço que cai; falhou é o que não voltou.
FAILED = (
    "systemctl",
    "--user",
    "list-units",
    "neoson-*.service",
    "--state=failed",
    "--plain",
    "--no-legend",
    "--no-pager",
)
SERVICE = re.compile(r"(neoson-[a-z0-9-]{1,40})\.service")
CALENDAR_WRITES = ("calendar_create", "calendar_update", "calendar_delete")


def failed_services() -> tuple[str, ...]:
    try:
        output = subprocess.run(
            FAILED, capture_output=True, text=True, timeout=10, check=False
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ()  # sem systemd (ex.: desenvolvimento no Windows)
    names = {
        match[1]
        for line in output.splitlines()
        if line.split() and (match := SERVICE.fullmatch(line.split()[0]))
    }
    return tuple(sorted(names))


def newest_backup(folder: Path) -> datetime | None:
    """Quando terminou o backup mais novo (o manifesto é gravado por último)."""
    stamps = [manifest.stat().st_mtime for manifest in folder.glob(f"*/{MANIFEST}")]
    return datetime.fromtimestamp(max(stamps), UTC) if stamps else None


class SystemHealth:
    def __init__(
        self,
        db_path: Path,
        backups: Path,
        failed: Callable[[], tuple[str, ...]] = failed_services,
    ) -> None:
        self._db, self._backups, self._failed = db_path, backups, failed

    async def read(self) -> Health:
        return await asyncio.to_thread(self._read)

    def _read(self) -> Health:
        with closing(connect(self._db)) as connection:
            count, newest = connection.execute(
                "SELECT COUNT(*), (SELECT id FROM outbox_events"
                " WHERE status = 'dead_letter' ORDER BY occurred_at DESC, id DESC"
                " LIMIT 1) FROM outbox_events WHERE status = 'dead_letter'"
            ).fetchone()
        return Health(self._failed(), count, newest, newest_backup(self._backups))


class SqliteCalendarWrites:
    def __init__(self, db_path: Path) -> None:
        self._db = db_path

    async def since(self, moment: datetime) -> bool:
        return await asyncio.to_thread(self._since, moment)

    def _since(self, moment: datetime) -> bool:
        with closing(connect(self._db)) as connection:
            row = connection.execute(
                "SELECT 1 FROM pending_actions WHERE state = 'completed'"
                " AND updated_at >= ? AND json_extract(payload, '$.call.name')"
                " IN (?, ?, ?) LIMIT 1",
                (iso(moment), *CALENDAR_WRITES),
            ).fetchone()
        return row is not None
