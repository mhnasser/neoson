"""Objetivos em SQLite (implementa `GoalStore`)."""

import asyncio
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import cast

from neoson_core.engine.goals import Goal, GoalStatus, Horizon
from neoson_core.infrastructure.db import connect, migrate, transaction
from neoson_core.infrastructure.outbox import iso

MAX_ACTIVE = 30
_COUNTS = (
    "SELECT g.*,"
    " (SELECT COUNT(*) FROM tasks t WHERE t.goal_id = g.id AND t.status = 'done')"
    " AS done,"
    " (SELECT COUNT(*) FROM tasks t WHERE t.goal_id = g.id"
    " AND t.status IN ('active', 'paused')) AS open,"
    " (SELECT COUNT(*) FROM tasks t WHERE t.goal_id = g.id"
    " AND t.status IN ('active', 'paused') AND t.depends_on IS NOT NULL"
    " AND t.depends_on NOT IN (SELECT id FROM tasks WHERE status = 'done'))"
    " AS blocked FROM goals g"
)


class SqliteGoalStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        with closing(connect(path)) as connection:
            migrate(connection)

    async def create(self, goal: Goal) -> Goal:
        return await asyncio.to_thread(self._create, goal)

    async def get(self, goal_id: int) -> Goal | None:
        return await asyncio.to_thread(self._get, goal_id)

    async def save(self, goal: Goal) -> bool:
        return await asyncio.to_thread(self._save, goal)

    async def goals(self, include_closed: bool = False) -> Sequence[Goal]:
        return await asyncio.to_thread(self._goals, include_closed)

    def _create(self, goal: Goal) -> Goal:
        now = iso(datetime.now(UTC))
        with closing(connect(self._path)) as c, transaction(c):
            active = c.execute(
                "SELECT COUNT(*) FROM goals WHERE status = 'active'"
            ).fetchone()[0]
            if active >= MAX_ACTIVE:
                raise ValueError(f"Já há {MAX_ACTIVE} objetivos ativos.")
            cursor = c.execute(
                "INSERT INTO goals (title, horizon, status, progress, blocker,"
                " target_date, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    goal.title,
                    goal.horizon,
                    goal.status,
                    goal.progress,
                    goal.blocker,
                    _day(goal.target_date),
                    now,
                    now,
                ),
            )
        return replace(goal, id=int(cursor.lastrowid or 0))

    def _get(self, goal_id: int) -> Goal | None:
        with closing(connect(self._path)) as c:
            row = c.execute(f"{_COUNTS} WHERE g.id = ?", (goal_id,)).fetchone()
        return None if row is None else _goal(row)

    def _save(self, goal: Goal) -> bool:
        with closing(connect(self._path)) as c, transaction(c):
            cursor = c.execute(
                "UPDATE goals SET title = ?, status = ?, progress = ?, blocker = ?,"
                " target_date = ?, updated_at = ? WHERE id = ?",
                (
                    goal.title,
                    goal.status,
                    goal.progress,
                    goal.blocker,
                    _day(goal.target_date),
                    iso(datetime.now(UTC)),
                    goal.id,
                ),
            )
            return cursor.rowcount == 1

    def _goals(self, include_closed: bool) -> list[Goal]:
        where = "" if include_closed else " WHERE g.status = 'active'"
        with closing(connect(self._path)) as c:
            rows = c.execute(
                f"{_COUNTS}{where} ORDER BY g.status = 'active' DESC,"
                " CASE g.horizon WHEN 'short' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,"
                " g.id"
            ).fetchall()
        return [_goal(row) for row in rows]


def _goal(row: sqlite3.Row) -> Goal:
    return Goal(
        id=row["id"],
        title=row["title"],
        horizon=cast(Horizon, row["horizon"]),
        status=cast(GoalStatus, row["status"]),
        progress=row["progress"],
        blocker=row["blocker"],
        target_date=None
        if row["target_date"] is None
        else date.fromisoformat(row["target_date"]),
        tasks_done=row["done"],
        tasks_open=row["open"],
        tasks_blocked=row["blocked"],
    )


def _day(value: date | None) -> str | None:
    return None if value is None else value.isoformat()
