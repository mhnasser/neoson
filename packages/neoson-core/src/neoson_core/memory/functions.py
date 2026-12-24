"""Pedidos de função em SQLite (implementa `FunctionRequests`)."""

import asyncio
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import UUID

from neoson_core.engine.functions import (
    AGENT_STEPS,
    FunctionRequest,
    FunctionSpec,
    Status,
)
from neoson_core.infrastructure.db import connect, migrate, transaction
from neoson_core.infrastructure.outbox import iso

PR_PREFIX = "https://github.com/"


class FunctionConflict(ValueError):
    """Pedido inexistente ou passo fora da ordem."""


class SqliteFunctionRequests:
    def __init__(self, path: Path) -> None:
        self._path = path
        with closing(connect(path)) as connection:
            migrate(connection)

    async def create(
        self,
        spec: FunctionSpec,
        run_id: UUID,
        session_id: UUID,
        draft: str | None = None,
    ) -> FunctionRequest | None:
        return await asyncio.to_thread(self._create, spec, run_id, session_id, draft)

    async def requests(self) -> Sequence[FunctionRequest]:
        return await asyncio.to_thread(self._requests)

    async def decide(self, request_id: int, publish: bool) -> FunctionRequest:
        """Só o dono: publicar ou recusar o que o agente marcou para revisão."""
        status = "approved" if publish else "rejected"
        return await asyncio.to_thread(
            self._move, request_id, ("review",), status, None
        )

    async def advance(
        self, request_id: int, status: Status, pr_url: str | None = None
    ) -> FunctionRequest:
        """Passos do agente de código; nunca `approved`, que é a decisão do dono."""
        if status == "review" and not (pr_url or "").startswith(PR_PREFIX):
            raise FunctionConflict("A revisão exige o link do PR no GitHub.")
        allowed = tuple(f for f, nexts in AGENT_STEPS.items() if status in nexts)
        if not allowed:
            raise FunctionConflict("Esse passo não é do agente de código.")
        return await asyncio.to_thread(self._move, request_id, allowed, status, pr_url)

    def _create(
        self,
        spec: FunctionSpec,
        run_id: UUID,
        session_id: UUID,
        draft: str | None,
    ) -> FunctionRequest | None:
        now = iso(datetime.now(UTC))
        with closing(connect(self._path)) as c, transaction(c):
            cursor = c.execute(
                "INSERT OR IGNORE INTO function_requests (name, summary, inputs,"
                " output, example, external, run_id, session_id, created_at,"
                " updated_at, draft)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    spec.name,
                    spec.summary,
                    spec.inputs,
                    spec.output,
                    spec.example,
                    int(spec.external),
                    str(run_id),
                    str(session_id),
                    now,
                    now,
                    draft,
                ),
            )
            if not cursor.rowcount:
                return None
            return _get(c, cast(int, cursor.lastrowid))

    def _requests(self) -> list[FunctionRequest]:
        with closing(connect(self._path)) as c:
            rows = c.execute("SELECT * FROM function_requests ORDER BY id").fetchall()
        return [_request(r) for r in rows]

    def _move(
        self,
        request_id: int,
        allowed: tuple[str, ...],
        status: str,
        pr_url: str | None,
    ) -> FunctionRequest:
        with closing(connect(self._path)) as c, transaction(c):
            cursor = c.execute(
                "UPDATE function_requests SET status = ?, updated_at = ?,"
                " pr_url = COALESCE(?, pr_url)"
                f" WHERE id = ? AND status IN ({','.join('?' * len(allowed))})",
                (status, iso(datetime.now(UTC)), pr_url, request_id, *allowed),
            )
            if not cursor.rowcount:
                raise FunctionConflict("Pedido inexistente ou fora dessa etapa.")
            return _get(c, request_id)


def _get(c: sqlite3.Connection, request_id: int) -> FunctionRequest:
    row = c.execute(
        "SELECT * FROM function_requests WHERE id = ?", (request_id,)
    ).fetchone()
    if row is None:
        raise FunctionConflict("Pedido inexistente.")
    return _request(row)


def _request(row: sqlite3.Row) -> FunctionRequest:
    return FunctionRequest(
        id=row["id"],
        spec=FunctionSpec(
            row["name"],
            row["summary"],
            row["inputs"],
            row["output"],
            row["example"],
            bool(row["external"]),
        ),
        status=row["status"],
        pr_url=row["pr_url"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
        draft=row["draft"],
    )
