"""Histórico de sessões e transactional outbox em SQLite (ADR-002)."""

import asyncio
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from neoson_core.engine import Message, Role, ToolCall
from neoson_core.engine.persistence import RunRecord, SessionNotFound
from neoson_core.infrastructure import outbox
from neoson_core.infrastructure.actions import insert as insert_action
from neoson_core.infrastructure.db import connect, migrate, now_iso, transaction

# Uma pesquisa na web soma ~110 mil caracteres, reenviados em toda chamada até sair
# da janela; só a última execução vai inteira, para perguntas de continuação.
OLD_TOOL_CHARS = 500


class SqliteConversationStore:
    """Implementa `ConversationStore`. Aplica as migrations ao ser criado."""

    def __init__(self, path: Path) -> None:
        self._path = path
        with self._connection() as connection:
            migrate(connection)

    async def create_session(self, channel: str) -> UUID:
        return await asyncio.to_thread(self._create_session, channel)

    async def session_exists(self, session_id: UUID) -> bool:
        return await asyncio.to_thread(self._session_exists, session_id)

    async def load_history(
        self, session_id: UUID, max_messages: int
    ) -> tuple[Message, ...]:
        return await asyncio.to_thread(self._load_history, session_id, max_messages)

    async def record_run(self, record: RunRecord) -> None:
        await asyncio.to_thread(self._record_run, record)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = connect(self._path)
        try:
            yield connection
        finally:
            connection.close()

    def _create_session(self, channel: str) -> UUID:
        session_id = uuid4()
        now = now_iso()
        with self._connection() as connection, transaction(connection):
            connection.execute(
                "INSERT INTO sessions (id, channel, created_at, updated_at)"
                " VALUES (?, ?, ?, ?)",
                (str(session_id), channel, now, now),
            )
        return session_id

    def _session_exists(self, session_id: UUID) -> bool:
        with self._connection() as connection:
            return _exists(connection, session_id)

    def _load_history(self, session_id: UUID, max_messages: int) -> tuple[Message, ...]:
        sid = str(session_id)
        with self._connection() as connection:
            if not _exists(connection, session_id):
                raise SessionNotFound(sid)
            start = window_start(connection, sid, max_messages)
            rows = connection.execute(
                "SELECT role, content, tool_calls, tool_call_id, external, derived,"
                " run_id FROM messages"
                " WHERE session_id = ? AND id >= ? ORDER BY id",
                (sid, start),
            ).fetchall()
        # Avisos e desfechos de ações não têm execução: não envelhecem a última leitura.
        last_run = next((r["run_id"] for r in reversed(rows) if r["run_id"]), None)
        messages = [
            message_from_row(row)
            if row["run_id"] == last_run
            else _shorten(message_from_row(row))
            for row in rows
        ]
        # Um aviso pode abrir a sessão, e a resposta do dono depende dele: do começo só
        # saem pedidos e resultados de ferramenta que perderam a troca.
        while messages and (messages[0].role is Role.TOOL or messages[0].tool_calls):
            messages.pop(0)
        return tuple(messages)

    def _record_run(self, record: RunRecord) -> None:
        with self._connection() as connection, transaction(connection):
            if not _exists(connection, record.session_id):
                raise SessionNotFound(str(record.session_id))
            connection.execute(
                "INSERT INTO runs (id, session_id, status, route_version, model,"
                " input_tokens, output_tokens, cached_tokens, started_at, ended_at,"
                " error_code)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(record.run_id),
                    str(record.session_id),
                    record.status.value,
                    record.route_version,
                    record.model,
                    record.usage.input_tokens,
                    record.usage.output_tokens,
                    record.usage.cached_tokens,
                    record.started_at.isoformat(),
                    record.ended_at.isoformat(),
                    record.error_code,
                ),
            )
            connection.executemany(
                "INSERT INTO run_spans (run_id, seq, kind, name, status, started_at,"
                " duration_ms, tokens, error_code, detail)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        str(record.run_id),
                        seq,
                        span.kind,
                        span.name,
                        span.status,
                        span.started_at.isoformat(),
                        span.duration_ms,
                        span.tokens,
                        span.error_code,
                        span.detail,
                    )
                    for seq, span in enumerate(record.spans)
                ],
            )
            for message in record.messages:
                connection.execute(
                    "INSERT INTO messages (session_id, run_id, role, content,"
                    " tool_calls, tool_call_id, created_at, derived, external)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(record.session_id),
                        str(record.run_id),
                        message.role.value,
                        message.content,
                        _tool_calls_json(message),
                        message.tool_call_id,
                        record.ended_at.isoformat(),
                        0 if message.role is Role.USER else record.derived,
                        int(message.external),
                    ),
                )
            for skill in record.skills:
                connection.execute(
                    "INSERT INTO skill_executions"
                    " (run_id, skill_id, skill_version, outcome)"
                    " VALUES (?, ?, ?, ?)",
                    (str(record.run_id), skill.id, skill.version, record.status.value),
                )
            for event in record.events:
                outbox.insert(connection, event)
            for action in record.pending_actions:
                if (
                    action.run_id != record.run_id
                    or action.session_id != record.session_id
                ):
                    raise ValueError("Ação não corresponde à execução.")
                insert_action(connection, action)
            connection.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (record.ended_at.isoformat(), str(record.session_id)),
            )


def window_start(connection: sqlite3.Connection, sid: str, max_messages: int) -> int:
    """Id da primeira mensagem da janela do histórico (0: a sessão inteira cabe)."""
    oldest = connection.execute(
        "SELECT id FROM messages WHERE session_id = ?"
        " ORDER BY id DESC LIMIT 1 OFFSET ?",
        (sid, max(max_messages, 1) - 1),
    ).fetchone()
    if oldest is None:
        return 0
    # Recua até a mensagem do usuário que abriu a troca, para não deixar pedidos ou
    # resultados de ferramenta órfãos (pode passar do limite).
    user = connection.execute(
        "SELECT MAX(id) FROM messages"
        " WHERE session_id = ? AND role = 'user' AND id <= ?",
        (sid, oldest["id"]),
    ).fetchone()[0]
    return int(user if user is not None else oldest["id"])


def _exists(connection: sqlite3.Connection, session_id: UUID) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sessions WHERE id = ?", (str(session_id),)
    ).fetchone()
    return row is not None


def _tool_calls_json(message: Message) -> str | None:
    if not message.tool_calls:
        return None
    return json.dumps(
        [
            {"id": c.id, "name": c.name, "arguments": dict(c.arguments)}
            for c in message.tool_calls
        ],
        ensure_ascii=False,
    )


def _shorten(message: Message) -> Message:
    """Encurta a saída de ferramenta antiga: a resposta daquela troca já a resumiu."""
    if message.role is not Role.TOOL or len(message.content) <= OLD_TOOL_CHARS:
        return message
    return replace(
        message,
        content=message.content[:OLD_TOOL_CHARS] + "… [resultado antigo encurtado]",
    )


def message_from_row(row: sqlite3.Row) -> Message:
    calls = tuple(
        ToolCall(id=c["id"], name=c["name"], arguments=c["arguments"])
        for c in json.loads(row["tool_calls"] or "[]")
    )
    return Message(
        role=Role(row["role"]),
        content=row["content"],
        tool_calls=calls,
        tool_call_id=row["tool_call_id"],
        external=bool(row["external"]),
        derived=int(row["derived"]),
    )
