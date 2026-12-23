"""Níveis de autonomia, decisões e feedback das iniciativas em SQLite.

Implementa `AutonomySettings` (lido pelo laço) e `InitiativeLog` (ferramentas e painel).
"""

import asyncio
import json
import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import UUID

from neoson_core.engine.autonomy import (
    CATEGORIES,
    LEVELS,
    Alternative,
    Category,
    Decision,
    Feedback,
    Level,
    Urgency,
)
from neoson_core.infrastructure.db import connect, migrate, transaction
from neoson_core.infrastructure.outbox import iso

MAX_DECISIONS = 100


class SqliteAutonomy:
    def __init__(self, path: Path) -> None:
        self._path = path
        with closing(connect(path)) as connection:
            migrate(connection)

    async def levels(self) -> Mapping[Category, Level]:
        return await asyncio.to_thread(self._levels)

    async def set_level(self, category: Category, level: Level) -> None:
        if category not in CATEGORIES or level not in LEVELS:
            raise ValueError("Categoria ou nível desconhecido.")
        await asyncio.to_thread(self._set_level, category, level)

    async def record(self, decision: Decision, run_id: UUID, session_id: UUID) -> int:
        return await asyncio.to_thread(self._record, decision, run_id, session_id)

    async def decisions(self, limit: int = MAX_DECISIONS) -> Sequence[Decision]:
        return await asyncio.to_thread(self._decisions, min(limit, MAX_DECISIONS))

    async def rate_decision(
        self, decision_id: int, feedback: Feedback, note: str | None
    ) -> bool:
        return await asyncio.to_thread(
            self._rate, "decisions", "id = ?", (decision_id,), feedback, note
        )

    async def rate_notification(
        self, notification_id: UUID, feedback: Feedback, note: str | None
    ) -> bool:
        """Só avisos já entregues: o dono avalia o que leu ou ouviu."""
        return await asyncio.to_thread(
            self._rate,
            "notifications",
            "id = ? AND acked_at IS NOT NULL",
            (str(notification_id),),
            feedback,
            note,
        )

    async def rate_last_notice(
        self, session_id: UUID, since: datetime, feedback: Feedback, note: str | None
    ) -> bool:
        return await asyncio.to_thread(
            self._rate,
            "notifications",
            "id = (SELECT id FROM notifications WHERE session_id = ?"
            " AND acked_at >= ? ORDER BY acked_at DESC, rowid DESC LIMIT 1)",
            (str(session_id), iso(since)),
            feedback,
            note,
        )

    def _levels(self) -> dict[Category, Level]:
        with closing(connect(self._path)) as c:
            rows = c.execute("SELECT category, level FROM autonomy_levels").fetchall()
        return {cast(Category, r["category"]): cast(Level, r["level"]) for r in rows}

    def _set_level(self, category: Category, level: Level) -> None:
        with closing(connect(self._path)) as c, transaction(c):
            c.execute(
                "INSERT INTO autonomy_levels (category, level, updated_at)"
                " VALUES (?, ?, ?) ON CONFLICT (category) DO UPDATE"
                " SET level = excluded.level, updated_at = excluded.updated_at",
                (category, level, iso(datetime.now(UTC))),
            )

    def _record(self, decision: Decision, run_id: UUID, session_id: UUID) -> int:
        alternatives = json.dumps(
            [
                {
                    "option": a.option,
                    "risk": a.risk,
                    "cost": a.cost,
                    "benefit": a.benefit,
                    "reversible": a.reversible,
                }
                for a in decision.alternatives
            ],
            ensure_ascii=False,
        )
        with closing(connect(self._path)) as c, transaction(c):
            cursor = c.execute(
                "INSERT INTO decisions (run_id, session_id, title, alternatives,"
                " chosen, urgency, confidence, reason, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(run_id),
                    str(session_id),
                    decision.title,
                    alternatives,
                    decision.chosen,
                    decision.urgency,
                    decision.confidence,
                    decision.reason,
                    iso(datetime.now(UTC)),
                ),
            )
            return cast(int, cursor.lastrowid)

    def _decisions(self, limit: int) -> list[Decision]:
        with closing(connect(self._path)) as c:
            rows = c.execute(
                "SELECT d.*, s.channel FROM decisions d"
                " LEFT JOIN sessions s ON s.id = d.session_id"
                " ORDER BY d.created_at DESC, d.id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_decision(r) for r in rows]

    def _rate(
        self,
        table: str,
        where: str,
        params: tuple[object, ...],
        feedback: Feedback,
        note: str | None,
    ) -> bool:
        # `table` e `where` são constantes deste módulo, nunca vêm de fora.
        with closing(connect(self._path)) as c, transaction(c):
            cursor = c.execute(
                f"UPDATE {table} SET feedback = ?, feedback_note = ?, feedback_at = ?"
                f" WHERE {where}",
                (feedback, note, iso(datetime.now(UTC)), *params),
            )
            return cursor.rowcount > 0


def _decision(row: sqlite3.Row) -> Decision:
    return Decision(
        title=row["title"],
        alternatives=tuple(
            Alternative(
                a["option"], a["risk"], a["cost"], a["benefit"], bool(a["reversible"])
            )
            for a in json.loads(row["alternatives"])
        ),
        chosen=row["chosen"],
        urgency=cast(Urgency, row["urgency"]),
        confidence=row["confidence"],
        reason=row["reason"],
        id=row["id"],
        created_at=datetime.fromisoformat(row["created_at"]),
        channel=row["channel"],
        feedback=cast(Feedback | None, row["feedback"]),
        feedback_note=row["feedback_note"],
    )
