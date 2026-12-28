"""Memória curada em SQLite: cada mudança grava também `neoson.memory.updated`."""

import asyncio
import json
import sqlite3
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from uuid import UUID

from neoson_core.engine import OutboxEvent
from neoson_core.engine.curated import (
    STANDING_KINDS,
    FactKind,
    MemoryFact,
    Namespace,
)
from neoson_core.infrastructure import outbox
from neoson_core.infrastructure.db import connect, migrate, now_iso, transaction
from neoson_core.memory.search import fts_query

EVENT_TYPE = "neoson.memory.updated"
_STANDING = ", ".join(f"'{kind}'" for kind in STANDING_KINDS)


class SqliteCuratedMemory:
    def __init__(self, path: Path) -> None:
        self._path = path
        with self._connection() as connection:
            migrate(connection)

    async def save(
        self,
        namespace: Namespace,
        content: str,
        session_id: UUID | None,
        run_id: UUID | None,
        kind: FactKind = "fact",
        confidence: float = 1.0,
        replaces: int | None = None,
    ) -> MemoryFact:
        return await asyncio.to_thread(
            self._save,
            namespace,
            content,
            session_id,
            run_id,
            kind,
            confidence,
            replaces,
        )

    async def forget(self, fact_id: int) -> bool:
        return await asyncio.to_thread(self._forget, fact_id)

    async def active(self, limit: int) -> Sequence[MemoryFact]:
        return await asyncio.to_thread(self._active, limit)

    async def related(
        self, text: str, exclude: Collection[int], limit: int
    ) -> Sequence[MemoryFact]:
        return await asyncio.to_thread(self._related, text, tuple(exclude), limit)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = connect(self._path)
        try:
            yield connection
        finally:
            connection.close()

    def _save(
        self,
        namespace: Namespace,
        content: str,
        session_id: UUID | None,
        run_id: UUID | None,
        kind: FactKind,
        confidence: float,
        replaces: int | None,
    ) -> MemoryFact:
        text = " ".join(content.split())
        if not text:
            raise ValueError("Fato vazio.")
        if not 0 < confidence <= 1:
            raise ValueError("Confiança fora de (0, 1].")
        now = now_iso()
        with self._connection() as connection, transaction(connection):
            same = connection.execute(
                "SELECT id FROM memory_facts WHERE namespace = ? AND status = 'active'"
                " AND content = ? COLLATE NOCASE",
                (namespace, text),
            ).fetchone()
            if same is None:
                cursor = connection.execute(
                    "INSERT INTO memory_facts (namespace, content, source_session_id,"
                    " source_run_id, created_at, kind, confidence, confirmed_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        namespace,
                        text,
                        _text(session_id),
                        _text(run_id),
                        now,
                        kind,
                        confidence,
                        now,
                    ),
                )
                fact_id, action = int(cursor.lastrowid or 0), "saved"
            else:
                # O tipo dito por último vale; a confiança não cai por repetição.
                fact_id, action = same["id"], "confirmed"
                connection.execute(
                    "UPDATE memory_facts SET evidence_count = evidence_count + 1,"
                    " confirmed_at = ?, kind = ?, confidence = MAX(confidence, ?)"
                    " WHERE id = ?",
                    (now, kind, confidence, fact_id),
                )
            if replaces is not None and replaces != fact_id:
                _forget(connection, replaces)
            outbox.insert(
                connection,
                # Sem `session_id` no evento: a origem fica no fato, e a sessão pode
                # não estar no banco (motor sem armazenamento de conversa).
                OutboxEvent(
                    type=EVENT_TYPE,
                    payload={"action": action, "fact_id": fact_id},
                ),
            )
            row = connection.execute(
                "SELECT * FROM memory_facts WHERE id = ?", (fact_id,)
            ).fetchone()
        return fact_from_row(row)

    def _forget(self, fact_id: int) -> bool:
        with self._connection() as connection, transaction(connection):
            return _forget(connection, fact_id)

    def _active(self, limit: int) -> list[MemoryFact]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM memory_facts WHERE status = 'active'"
                f" ORDER BY kind IN ({_STANDING}) DESC, confirmed_at DESC, id DESC"
                " LIMIT ?",
                (limit,),
            ).fetchall()
        return [fact_from_row(row) for row in rows]

    def _related(
        self, text: str, exclude: tuple[int, ...], limit: int
    ) -> list[MemoryFact]:
        match = fts_query(text)
        if match is None or limit < 1:
            return []
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT f.* FROM memory_facts_fts"
                " JOIN memory_facts f ON f.id = memory_facts_fts.rowid"
                " WHERE memory_facts_fts MATCH ? AND f.status = 'active'"
                " AND f.id NOT IN (SELECT value FROM json_each(?))"
                " ORDER BY bm25(memory_facts_fts), f.id DESC LIMIT ?",
                (match, json.dumps(exclude), limit),
            ).fetchall()
        return [fact_from_row(row) for row in rows]


def _forget(connection: sqlite3.Connection, fact_id: int) -> bool:
    cursor = connection.execute(
        "UPDATE memory_facts SET status = 'forgotten', forgotten_at = ?"
        " WHERE id = ? AND status = 'active'",
        (now_iso(), fact_id),
    )
    if cursor.rowcount != 1:
        return False
    outbox.insert(
        connection,
        OutboxEvent(
            type=EVENT_TYPE, payload={"action": "forgotten", "fact_id": fact_id}
        ),
    )
    return True


def fact_from_row(row: sqlite3.Row) -> MemoryFact:
    return MemoryFact(
        id=row["id"],
        namespace=row["namespace"],
        content=row["content"],
        created_at=datetime.fromisoformat(row["created_at"]),
        source_session_id=_uuid(row["source_session_id"]),
        source_run_id=_uuid(row["source_run_id"]),
        kind=row["kind"],
        confidence=row["confidence"],
        evidence=row["evidence_count"],
    )


def _text(value: UUID | None) -> str | None:
    return None if value is None else str(value)


def _uuid(value: str | None) -> UUID | None:
    return None if value is None else UUID(value)
