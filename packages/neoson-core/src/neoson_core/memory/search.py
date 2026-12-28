"""Busca FTS5 no histórico de mensagens (implementa `HistorySearch`)."""

import asyncio
import re
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

from neoson_core.engine import Role
from neoson_core.engine.recall import HistoryHit
from neoson_core.infrastructure.db import connect, migrate
from neoson_core.infrastructure.outbox import iso
from neoson_core.memory.session_store import window_start

_WORD = re.compile(r"\w{3,}", re.UNICODE)
MAX_TERMS = 12
MAX_WHOLE = 600  # mensagem até este tamanho volta inteira; maior, só o melhor trecho
MAX_NEAR = 200
# Frase repetida todo dia ("li hoje") conta uma vez; sem folga, tomaria todas as vagas.
MAX_CANDIDATES = 200
NEAR = timedelta(days=1)  # mensagem mais distante que isto já é outro assunto


def fts_query(text: str) -> str | None:
    """Consulta FTS5 segura: palavras de 3+ letras entre aspas, unidas por OR.

    Operadores e pontuação do texto original nunca chegam ao FTS5.
    """
    terms = list(dict.fromkeys(word.casefold() for word in _WORD.findall(text)))
    if not terms:
        return None
    return " OR ".join(f'"{term}"' for term in terms[:MAX_TERMS])


class SqliteHistorySearch:
    def __init__(self, path: Path, window: int = 40) -> None:
        """`window`: a janela do histórico; da sessão excluída, só ela fica de fora."""
        self._path, self._window = path, window
        with self._connection() as connection:
            migrate(connection)

    async def search(
        self, query: str, limit: int, exclude_session: UUID | None = None
    ) -> Sequence[HistoryHit]:
        return await asyncio.to_thread(self._search, query, limit, exclude_session)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = connect(self._path)
        try:
            yield connection
        finally:
            connection.close()

    def _search(
        self, query: str, limit: int, exclude_session: UUID | None
    ) -> list[HistoryHit]:
        match = fts_query(query)
        if match is None:
            return []
        with self._connection() as connection:
            sid = None if exclude_session is None else str(exclude_session)
            # O que já está no prompt não volta; o que saiu da janela, sim.
            start = 0 if sid is None else window_start(connection, sid, self._window)
            rows = connection.execute(
                "SELECT m.id, m.session_id, m.role, m.content, m.created_at,"
                " CASE WHEN length(m.content) <= ?"
                " THEN highlight(messages_fts, 0, '«', '»')"
                " ELSE snippet(messages_fts, 0, '«', '»', '…', 64) END AS snippet"
                " FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid"
                " JOIN sessions s ON s.id = m.session_id"
                # Execuções de fundo não são conversa com o dono: o pedido delas leva
                # dados de fora e sairia na busca como se o dono tivesse dito.
                " WHERE messages_fts MATCH ? AND s.channel != 'task'"
                " AND NOT (m.session_id IS ? AND m.id >= ?)"
                " ORDER BY bm25(messages_fts), m.id DESC LIMIT ?",
                (MAX_WHOLE, match, sid, start, MAX_CANDIDATES),
            ).fetchall()
            unique: dict[str, sqlite3.Row] = {}
            for row in rows:
                unique.setdefault(row["content"].casefold().strip(), row)
            return [
                HistoryHit(
                    session_id=UUID(row["session_id"]),
                    role=Role(row["role"]),
                    created_at=datetime.fromisoformat(row["created_at"]),
                    snippet=row["snippet"],
                    before=_near(connection, row, after=False),
                    after=_near(connection, row, after=True),
                )
                for row in list(unique.values())[:limit]
            ]


def _near(
    connection: sqlite3.Connection, row: sqlite3.Row, *, after: bool
) -> tuple[Role, str] | None:
    at = datetime.fromisoformat(row["created_at"])
    side = "id > ? AND created_at <= ?" if after else "id < ? AND created_at >= ?"
    found = connection.execute(
        "SELECT role, content FROM messages WHERE session_id = ?"
        f" AND {side} AND role IN ('user', 'assistant') AND content <> ''"
        f" ORDER BY id {'ASC' if after else 'DESC'} LIMIT 1",
        (row["session_id"], row["id"], iso(at + NEAR if after else at - NEAR)),
    ).fetchone()
    if found is None:
        return None
    text = found["content"]
    return Role(found["role"]), text[:MAX_NEAR] + "…" * (len(text) > MAX_NEAR)
