"""Tarefas persistentes em SQLite; horários em UTC por `outbox.iso()`."""

import asyncio
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

from neoson_core.engine.tasks import (
    MAX_OPEN_TASKS,
    Claimed,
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

    async def claim_due(
        self, now: datetime, lease_seconds: float, include_agent: bool
    ) -> Claimed | None:
        return await asyncio.to_thread(
            self._claim_due, now, lease_seconds, include_agent
        )

    async def finish(
        self,
        claimed: Claimed,
        next_run_at: datetime | None,
        error: str | None = None,
        *,
        pause: bool = False,
        session_id: UUID | None = None,
    ) -> bool:
        return await asyncio.to_thread(
            self._finish, claimed, next_run_at, error, pause, session_id
        )

    async def release(self, claimed: Claimed) -> None:
        await asyncio.to_thread(self._release, claimed)

    def _claim_due(
        self, now: datetime, lease_seconds: float, include_agent: bool
    ) -> Claimed | None:
        stamp = iso(now)
        kinds = "('reminder', 'agent')" if include_agent else "('reminder')"
        with closing(connect(self._path)) as connection, transaction(connection):
            row = connection.execute(
                "SELECT * FROM tasks WHERE status = 'active' AND next_run_at <= ?"
                f" AND kind IN {kinds} AND (lease_until IS NULL OR lease_until <= ?)"
                " AND (depends_on IS NULL OR depends_on IN"
                " (SELECT id FROM tasks WHERE status = 'done'))"
                " ORDER BY next_run_at, id LIMIT 1",
                (stamp, stamp),
            ).fetchone()
            if row is None:
                return None
            claim_id = str(uuid4())
            connection.execute(
                "UPDATE tasks SET claim_id = ?, lease_until = ?,"
                " attempts = attempts + 1 WHERE id = ?",
                (claim_id, iso(now + timedelta(seconds=lease_seconds)), row["id"]),
            )
        task = task_from_row(row)
        return Claimed(
            task=task,
            claim_id=claim_id,
            scheduled=cast(datetime, task.next_run_at),
            attempts=row["attempts"] + 1,
            session_id=None if row["session_id"] is None else UUID(row["session_id"]),
        )

    def _finish(
        self,
        claimed: Claimed,
        next_run_at: datetime | None,
        error: str | None,
        pause: bool,
        session_id: UUID | None,
    ) -> bool:
        if next_run_at is None and not pause:
            status_sql = "CASE WHEN status = 'active' THEN 'done' ELSE status END"
        elif pause:
            status_sql = "CASE WHEN status = 'active' THEN 'paused' ELSE status END"
        else:
            status_sql = "status"
        with closing(connect(self._path)) as connection, transaction(connection):
            cursor = connection.execute(
                f"UPDATE tasks SET status = {status_sql}, next_run_at = ?,"
                " claim_id = NULL, lease_until = NULL, last_error = ?,"
                " attempts = CASE WHEN ? IS NULL THEN 0 ELSE attempts END,"
                " session_id = COALESCE(?, session_id), updated_at = ?"
                " WHERE id = ? AND claim_id = ?",
                (
                    # `done` e `cancelled` não guardam próxima execução.
                    _iso(next_run_at),
                    error,
                    error,
                    None if session_id is None else str(session_id),
                    iso(datetime.now(UTC)),
                    claimed.task.id,
                    claimed.claim_id,
                ),
            )
            connection.execute(
                "UPDATE tasks SET next_run_at = NULL"
                " WHERE id = ? AND status IN ('done', 'cancelled')",
                (claimed.task.id,),
            )
            return cursor.rowcount == 1

    def _release(self, claimed: Claimed) -> None:
        with closing(connect(self._path)) as connection, transaction(connection):
            connection.execute(
                "UPDATE tasks SET claim_id = NULL, lease_until = NULL,"
                " attempts = MAX(attempts - 1, 0) WHERE id = ? AND claim_id = ?",
                (claimed.task.id, claimed.claim_id),
            )

    def _create(self, task: Task, session_id: UUID | None, run_id: UUID | None) -> Task:
        now = iso(datetime.now(UTC))
        with closing(connect(self._path)) as connection, transaction(connection):
            count = connection.execute(f"SELECT COUNT(*) FROM tasks WHERE {_OPEN}")
            if count.fetchone()[0] >= MAX_OPEN_TASKS:
                raise TaskFull(f"Já há {MAX_OPEN_TASKS} tarefas abertas.")
            check_links(connection, None, task.goal_id, task.depends_on)
            cursor = connection.execute(
                "INSERT INTO tasks (kind, title, rule, next_run_at, status, priority,"
                " due_at, expected_result, source_session_id, source_run_id,"
                " created_at, updated_at, goal_id, depends_on)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                    task.goal_id,
                    task.depends_on,
                ),
            )
            task_id = int(cursor.lastrowid or 0)
        return replace(task, id=task_id)

    def _get(self, task_id: int) -> Task | None:
        with closing(connect(self._path)) as connection:
            row = connection.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
        return None if row is None else task_from_row(row)

    def _open_tasks(self) -> list[Task]:
        with closing(connect(self._path)) as connection:
            rows = connection.execute(
                f"SELECT * FROM tasks WHERE {_OPEN}"
                " ORDER BY status = 'paused', next_run_at, id"
            ).fetchall()
        return [task_from_row(row) for row in rows]

    def _save(self, task: Task) -> bool:
        with closing(connect(self._path)) as connection, transaction(connection):
            old = connection.execute(
                "SELECT goal_id, depends_on FROM tasks WHERE id = ?", (task.id,)
            ).fetchone()
            # Só confere o que mudou: pausar uma tarefa de objetivo já encerrado segue.
            if old is not None and (old["goal_id"], old["depends_on"]) != (
                task.goal_id,
                task.depends_on,
            ):
                check_links(
                    connection,
                    task.id,
                    task.goal_id if task.goal_id != old["goal_id"] else None,
                    task.depends_on,
                )
            cursor = connection.execute(
                "UPDATE tasks SET title = ?, rule = ?, next_run_at = ?, status = ?,"
                " priority = ?, due_at = ?, expected_result = ?, updated_at = ?,"
                f" goal_id = ?, depends_on = ? WHERE id = ? AND {_OPEN}",
                (
                    task.title,
                    task.rule,
                    _iso(task.next_run_at),
                    task.status,
                    task.priority,
                    _iso(task.due_at),
                    task.expected_result,
                    iso(datetime.now(UTC)),
                    task.goal_id,
                    task.depends_on,
                    task.id,
                ),
            )
            return cursor.rowcount == 1


def task_from_row(row: sqlite3.Row) -> Task:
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
        goal_id=row["goal_id"],
        depends_on=row["depends_on"],
    )


MAX_CHAIN = 20


def check_links(
    c: sqlite3.Connection,
    task_id: int | None,
    goal_id: int | None,
    depends_on: int | None,
) -> None:
    """ValueError, com texto para o dono, se o objetivo ou a dependência não servem."""
    if goal_id is not None:
        row = c.execute("SELECT status FROM goals WHERE id = ?", (goal_id,)).fetchone()
        if row is None or row["status"] != "active":
            raise ValueError(f"Objetivo #{goal_id} não existe ou já foi encerrado.")
    if depends_on is None:
        return
    if depends_on == task_id:
        raise ValueError("Uma tarefa não pode depender dela mesma.")
    current: int | None = depends_on
    for _ in range(MAX_CHAIN):
        row = c.execute(
            "SELECT status, depends_on FROM tasks WHERE id = ?", (current,)
        ).fetchone()
        if row is None or (current == depends_on and row["status"] == "cancelled"):
            raise ValueError(f"Tarefa #{depends_on} não existe ou foi cancelada.")
        current = row["depends_on"]
        if current is None:
            return
        if current == task_id:
            raise ValueError("Essa dependência faria um ciclo entre tarefas.")
    raise ValueError(f"Cadeia de dependências longa demais (máximo {MAX_CHAIN}).")


def _iso(moment: datetime | None) -> str | None:
    return None if moment is None else iso(moment)


def _moment(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text)
