"""Checkpoint do ciclo de sono em SQLite (implementa `SleepSteps`)."""

import asyncio
from collections.abc import Mapping
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from uuid import UUID

from neoson_core.engine.sleep import StepState
from neoson_core.infrastructure.db import connect, migrate, now_iso, transaction
from neoson_core.infrastructure.outbox import iso


class SqliteSleepSteps:
    def __init__(self, path: Path) -> None:
        self._path = path
        with closing(connect(path)) as connection:
            migrate(connection)

    async def latest(self, day: date) -> Mapping[str, StepState]:
        return await asyncio.to_thread(self._latest, day)

    async def start(self, day: date, step: str, reserved: float, now: datetime) -> int:
        return await asyncio.to_thread(self._start, day, step, reserved, now)

    async def finish(
        self,
        attempt: int,
        status: str,
        output: str | None = None,
        run_id: UUID | None = None,
        error: str | None = None,
    ) -> None:
        await asyncio.to_thread(self._finish, attempt, status, output, run_id, error)

    def _latest(self, day: date) -> dict[str, StepState]:
        with closing(connect(self._path)) as c:
            rows = c.execute(
                "SELECT step, status, output, started_at, n FROM ("
                " SELECT *, COUNT(*) OVER (PARTITION BY step) AS n,"
                " ROW_NUMBER() OVER (PARTITION BY step ORDER BY id DESC) AS r"
                " FROM sleep_steps WHERE day = ?) WHERE r = 1",
                (day.isoformat(),),
            ).fetchall()
        return {
            row["step"]: StepState(
                row["status"],
                row["n"],
                datetime.fromisoformat(row["started_at"]),
                row["output"],
            )
            for row in rows
        }

    def _start(self, day: date, step: str, reserved: float, now: datetime) -> int:
        with closing(connect(self._path)) as c, transaction(c):
            cursor = c.execute(
                "INSERT INTO sleep_steps (day, step, status, reserved_cost_usd,"
                " started_at) VALUES (?, ?, 'running', ?, ?)",
                (day.isoformat(), step, reserved, iso(now)),
            )
            return int(cursor.lastrowid or 0)

    def _finish(
        self,
        attempt: int,
        status: str,
        output: str | None,
        run_id: UUID | None,
        error: str | None,
    ) -> None:
        with closing(connect(self._path)) as c, transaction(c):
            c.execute(
                "UPDATE sleep_steps SET status = ?, output = ?, run_id = ?,"
                " error_code = ?, finished_at = ? WHERE id = ?",
                (
                    status,
                    output,
                    None if run_id is None else str(run_id),
                    error,
                    now_iso(),
                    attempt,
                ),
            )
