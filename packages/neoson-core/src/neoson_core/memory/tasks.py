"""Tarefas persistentes em SQLite; horários em UTC por `outbox.iso()`."""

import asyncio
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import UUID

from neoson_core.engine.tasks import (
    MAX_OPEN_TASKS,
    Priority,
    Task,
    TaskFull,
    TaskKind,
    TaskStatus,
)
from neoson_core.infrastructure.db import connect, migrate, transaction
from neoson_core.infrastructure.outbox import iso

_OPEN = "status IN ('active', 'paused')"


class SqliteTaskStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        with closing(connect(path)) as connection:
            migrate(connection)

    async def create(
        self, task: Task, session_id: UUID | None, run_id: UUID | None
    ) -> Task:
        return await asyncio.to_thread(self._create, task, session_id, run_id)

    async def get(self, task_id: int) -> Task | None:
        return await asyncio.to_thread(self._get, task_id)

    async def open_tasks(self) -> Sequence[Task]:
        return await asyncio.to_thread(self._open_tasks)

    async def save(self, task: Task) -> bool:
        return await asyncio.to_thread(self._save, task)

    def _create(self, task: Task, session_id: UUID | None, run_id: UUID | None) -> Task:
        now = iso(datetime.now(UTC))
        with closing(connect(self._path)) as connection, transaction(connection):
            count = connection.execute(f"SELECT COUNT(*) FROM tasks WHERE {_OPEN}")
            if count.fetchone()[0] >= MAX_OPEN_TASKS:
                raise TaskFull(f"Já há {MAX_OPEN_TASKS} tarefas abertas.")
            cursor = connection.execute(
                "INSERT INTO tasks (kind, title, rule, next_run_at, status, priority,"
                " due_at, expected_result, source_session_id, source_run_id,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    task.kind,
                    task.title,
                    task.rule,
                    _iso(task.next_run_at),
                    task.status,
                    task.priority,
                    _iso(task.due_at),
                    task.expected_result,
                    None if session_id is None else str(session_id),
                    None if run_id is None else str(run_id),
                    now,
                    now,
                ),
            )
            task_id = int(cursor.lastrowid or 0)
        return replace(task, id=task_id)

    def _get(self, task_id: int) -> Task | None:
        with closing(connect(self._path)) as connection:
            row = connection.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
        return None if row is None else _task(row)

    def _open_tasks(self) -> list[Task]:
        with closing(connect(self._path)) as connection:
            rows = connection.execute(
                f"SELECT * FROM tasks WHERE {_OPEN}"
                " ORDER BY status = 'paused', next_run_at, id"
            ).fetchall()
        return [_task(row) for row in rows]

    def _save(self, task: Task) -> bool:
        with closing(connect(self._path)) as connection, transaction(connection):
            cursor = connection.execute(
                "UPDATE tasks SET title = ?, rule = ?, next_run_at = ?, status = ?,"
                " priority = ?, due_at = ?, expected_result = ?, updated_at = ?"
                f" WHERE id = ? AND {_OPEN}",
                (
                    task.title,
                    task.rule,
                    _iso(task.next_run_at),
                    task.status,
                    task.priority,
                    _iso(task.due_at),
                    task.expected_result,
                    iso(datetime.now(UTC)),
                    task.id,
                ),
            )
            return cursor.rowcount == 1


def _task(row: sqlite3.Row) -> Task:
    return Task(
        id=row["id"],
        kind=cast(TaskKind, row["kind"]),
        title=row["title"],
        rule=row["rule"],
        status=cast(TaskStatus, row["status"]),
        priority=cast(Priority, row["priority"]),
        next_run_at=_moment(row["next_run_at"]),
        due_at=_moment(row["due_at"]),
        expected_result=row["expected_result"],
    )


def _iso(moment: datetime | None) -> str | None:
    return None if moment is None else iso(moment)


def _moment(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text)
