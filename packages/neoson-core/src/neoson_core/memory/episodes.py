"""Episódios em SQLite (implementa `EpisodeReader` e `EpisodeStore`)."""

import asyncio
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

from neoson_core.engine.episodes import Chunk
from neoson_core.engine.llm import Usage
from neoson_core.engine.recall import Episode
from neoson_core.infrastructure.db import connect, migrate, transaction
from neoson_core.infrastructure.outbox import iso
from neoson_core.memory.session_store import message_from_row, window_start
from neoson_core.telemetry.pricing import Price, cost_usd, price_for

MIN_CHUNK = 8  # menos que isso fica para o próximo ciclo
# shortcut: só as últimas 40 mensagens fora da janela viram episódio; o que é mais
# antigo (ex.: a conversa de antes da migração) fica na busca, sem resumo. Resumir
# o passado inteiro só se fizer falta.
MAX_CHUNK = 40
ACTIVE = timedelta(days=7)
RETRY = timedelta(hours=1)
MAX_DAILY = 30
MAX_SESSIONS = 10


class SqliteEpisodeStore:
    def __init__(
        self,
        path: Path,
        prices: Mapping[str, Price] | None = None,
        model: str | None = None,
    ) -> None:
        """`model` e `prices`: só para resumir; sem preço, nenhum resumo começa."""
        self._path, self._prices, self._model = path, dict(prices or {}), model
        with closing(connect(path)) as connection:
            migrate(connection)

    async def recent(self, session_id: UUID, limit: int) -> tuple[Episode, ...]:
        return await asyncio.to_thread(self._recent, session_id, limit)

    async def since(self, moment: datetime, limit: int) -> tuple[Episode, ...]:
        """Episódios prontos de todas as sessões desde `moment`, do mais antigo."""
        return await asyncio.to_thread(self._since, moment, limit)

    async def pending(self, window: int, now: datetime) -> list[Chunk]:
        return await asyncio.to_thread(self._pending, window, now)

    async def start(
        self, chunk: Chunk, external: bool, reserved_tokens: int, now: datetime
    ) -> int | None:
        return await asyncio.to_thread(
            self._start, chunk, external, reserved_tokens, now
        )

    async def finish(
        self,
        episode_id: int,
        summary: str | None,
        importance: int | None,
        usage: Usage | None,
        model: str | None,
        error: str | None,
    ) -> None:
        await asyncio.to_thread(
            self._finish, episode_id, summary, importance, usage, model, error
        )

    def _recent(self, session_id: UUID, limit: int) -> tuple[Episode, ...]:
        with closing(connect(self._path)) as c:
            rows = c.execute(
                "SELECT id, summary, importance, ended_at, external FROM episodes"
                " WHERE session_id = ? AND status = 'done' ORDER BY id DESC LIMIT ?",
                (str(session_id), limit),
            ).fetchall()
        return tuple(_episode(row) for row in reversed(rows))

    def _since(self, moment: datetime, limit: int) -> tuple[Episode, ...]:
        with closing(connect(self._path)) as c:
            rows = c.execute(
                "SELECT id, summary, importance, ended_at, external FROM episodes"
                " WHERE status = 'done' AND ended_at >= ? ORDER BY id DESC LIMIT ?",
                (iso(moment), limit),
            ).fetchall()
        return tuple(_episode(row) for row in reversed(rows))

    def _pending(self, window: int, now: datetime) -> list[Chunk]:
        chunks = []
        with closing(connect(self._path)) as c:
            sessions = c.execute(
                "SELECT s.id FROM sessions s WHERE s.updated_at >= ?"
                " AND (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) >= ?"
                " ORDER BY s.updated_at DESC LIMIT ?",
                (iso(now - ACTIVE), window + MIN_CHUNK, MAX_SESSIONS),
            ).fetchall()
            for (sid,) in sessions:
                last = c.execute(
                    "SELECT status, created_at FROM episodes WHERE session_id = ?"
                    " ORDER BY id DESC LIMIT 1",
                    (sid,),
                ).fetchone()
                if (
                    last is not None
                    and last["status"] != "done"
                    and last["created_at"] > iso(now - RETRY)
                ):
                    continue
                covered = c.execute(
                    "SELECT COALESCE(MAX(last_message_id), 0) FROM episodes"
                    " WHERE session_id = ? AND status = 'done'",
                    (sid,),
                ).fetchone()[0]
                rows = c.execute(
                    "SELECT id, role, content, tool_calls, tool_call_id, external,"
                    " derived, created_at FROM messages"
                    " WHERE session_id = ? AND id > ? AND id < ?"
                    " ORDER BY id DESC LIMIT ?",
                    (sid, covered, window_start(c, sid, window), MAX_CHUNK),
                ).fetchall()[::-1]
                # Começa numa mensagem do dono, como a janela: sem resultado órfão.
                while rows and rows[0]["role"] != "user":
                    rows.pop(0)
                if len(rows) >= MIN_CHUNK:
                    chunks.append(
                        Chunk(
                            session_id=UUID(sid),
                            first_id=rows[0]["id"],
                            last_id=rows[-1]["id"],
                            ended_at=datetime.fromisoformat(rows[-1]["created_at"]),
                            messages=tuple(message_from_row(row) for row in rows),
                        )
                    )
        return chunks

    def _start(
        self, chunk: Chunk, external: bool, reserved_tokens: int, now: datetime
    ) -> int | None:
        price = price_for(self._model, self._prices)
        if price is None:
            return None
        reserved = (
            reserved_tokens * max(price.input, price.output, price.cached_input or 0)
        ) / 1e6
        with closing(connect(self._path)) as c, transaction(c):
            today = c.execute(
                "SELECT COUNT(*) FROM episodes WHERE created_at >= ?",
                (iso(now - timedelta(days=1)),),
            ).fetchone()[0]
            if today >= MAX_DAILY:
                return None
            cursor = c.execute(
                "INSERT INTO episodes (session_id, first_message_id, last_message_id,"
                " ended_at, status, external, created_at, reserved_cost_usd)"
                " VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)",
                (
                    str(chunk.session_id),
                    chunk.first_id,
                    chunk.last_id,
                    iso(chunk.ended_at),
                    int(external),
                    iso(now),
                    reserved,
                ),
            )
            return int(cursor.lastrowid or 0)

    def _finish(
        self,
        episode_id: int,
        summary: str | None,
        importance: int | None,
        usage: Usage | None,
        model: str | None,
        error: str | None,
    ) -> None:
        valid = usage is not None and usage.is_valid
        cost = (
            cost_usd(
                model,
                usage.input_tokens,
                usage.output_tokens,
                usage.cached_tokens,
                self._prices,
            )
            if valid and usage is not None
            else None
        )
        done = error is None and summary is not None and importance is not None
        with closing(connect(self._path)) as c, transaction(c):
            c.execute(
                "UPDATE episodes SET status = ?, summary = ?, importance = ?,"
                " model = ?, input_tokens = ?, output_tokens = ?, cached_tokens = ?,"
                " cost_usd = ?, error_code = ? WHERE id = ? AND status = 'pending'",
                (
                    "done" if done else "failed",
                    summary if done else None,
                    importance if done else None,
                    model,
                    usage.input_tokens if valid and usage else None,
                    usage.output_tokens if valid and usage else None,
                    usage.cached_tokens if valid and usage else None,
                    cost,
                    None if done else (error or "invalid_output"),
                    episode_id,
                ),
            )


def _episode(row: sqlite3.Row) -> Episode:
    return Episode(
        id=row["id"],
        summary=row["summary"],
        importance=row["importance"],
        ended_at=datetime.fromisoformat(row["ended_at"]),
        external=bool(row["external"]),
    )
