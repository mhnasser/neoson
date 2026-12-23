"""Leituras para a API: execução, página de sessão, prontidão e resumo do dia."""

import json
import math
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path
from uuid import UUID

from neoson_core.engine.tasks import Task
from neoson_core.infrastructure.db import connect, migrations, schema_version
from neoson_core.memory.tasks import task_from_row
from neoson_core.telemetry.metrics import (
    DailyMetrics,
    daily_metrics,
    recent_days,
    system_metrics,
)

MAX_PAGE = 100


class NotFound(LookupError):
    pass


@dataclass(frozen=True, slots=True)
class RunView:
    run_id: UUID
    session_id: UUID
    status: str
    text: str | None
    model: str | None
    started_at: datetime
    ended_at: datetime
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    channel: str | None = None
    error_code: str | None = None
    cost_usd: float | None = None
    spans: list["SpanView"] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class SpanView:
    seq: int
    kind: str
    name: str
    status: str
    started_at: datetime
    duration_ms: int
    tokens: int | None
    error_code: str | None
    detail: str | None


@dataclass(frozen=True, slots=True)
class MessageView:
    id: int
    role: str
    content: str
    created_at: datetime
    run_id: UUID | None


@dataclass(frozen=True, slots=True)
class SessionPage:
    session_id: UUID
    channel: str
    created_at: datetime
    messages: list[MessageView]
    next_before: int | None


@dataclass(frozen=True, slots=True)
class Summary:
    metrics: DailyMetrics
    outbox_pending: int
    outbox_dead_letter: int


def run_view(db: Path, run_id: UUID) -> RunView:
    with closing(connect(db)) as c:
        row = c.execute(
            "SELECT r.*, s.channel, u.cost_usd FROM runs r"
            " JOIN sessions s ON s.id = r.session_id"
            " LEFT JOIN usage_records u ON u.run_id = r.id WHERE r.id = ?",
            (str(run_id),),
        ).fetchone()
        if row is None:
            raise NotFound
        spans = [
            SpanView(
                s["seq"],
                s["kind"],
                s["name"],
                s["status"],
                datetime.fromisoformat(s["started_at"]),
                s["duration_ms"],
                s["tokens"],
                s["error_code"],
                s["detail"],
            )
            for s in c.execute(
                "SELECT * FROM run_spans WHERE run_id = ? ORDER BY seq", (str(run_id),)
            )
        ]
        # O resultado é a última resposta do assistente gravada na execução.
        text = c.execute(
            "SELECT content FROM messages WHERE run_id = ? AND role = 'assistant'"
            " AND content <> '' ORDER BY id DESC LIMIT 1",
            (str(run_id),),
        ).fetchone()
    return RunView(
        UUID(row["id"]),
        UUID(row["session_id"]),
        row["status"],
        None if text is None else text[0],
        row["model"],
        datetime.fromisoformat(row["started_at"]),
        datetime.fromisoformat(row["ended_at"]),
        row["input_tokens"],
        row["output_tokens"],
        row["cached_tokens"],
        row["channel"],
        row["error_code"],
        row["cost_usd"],
        spans,
    )


def session_page(
    db: Path, session_id: UUID, *, before: int | None = None, limit: int = 50
) -> SessionPage:
    """Só mensagens do usuário e do assistente, mais recentes primeiro."""
    if type(limit) is not int or not 1 <= limit <= MAX_PAGE:
        raise ValueError(f"limit deve estar entre 1 e {MAX_PAGE}.")
    with closing(connect(db)) as c:
        session = c.execute(
            "SELECT * FROM sessions WHERE id = ?", (str(session_id),)
        ).fetchone()
        if session is None:
            raise NotFound
        rows = c.execute(
            "SELECT id, role, content, created_at, run_id FROM messages"
            " WHERE session_id = ? AND role IN ('user', 'assistant') AND content <> ''"
            " AND (? IS NULL OR id < ?) ORDER BY id DESC LIMIT ?",
            (str(session_id), before, before, limit + 1),
        ).fetchall()
    page = rows[:limit]
    return SessionPage(
        session_id,
        session["channel"],
        datetime.fromisoformat(session["created_at"]),
        [
            MessageView(
                r["id"],
                r["role"],
                r["content"],
                datetime.fromisoformat(r["created_at"]),
                None if r["run_id"] is None else UUID(r["run_id"]),
            )
            for r in page
        ],
        page[-1]["id"] if len(rows) > limit else None,
    )


def readiness(db: Path) -> dict[str, bool]:
    """Banco abre, responde e está na versão das migrações deste código."""
    checks = {"database": False, "migrations": False}
    if not db.is_file():  # não criar um banco vazio só para responder
        return checks
    try:
        with closing(connect(db)) as c:
            c.execute("SELECT 1").fetchone()
            checks["database"] = True
            latest = max((m.version for m in migrations()), default=0)
            checks["migrations"] = schema_version(c) == latest
    except sqlite3.Error:
        pass
    return checks


def summary(db: Path, day: date, zone: tzinfo) -> Summary:
    with closing(connect(db)) as c:
        metrics = daily_metrics(c, day, zone)
        system = system_metrics(c)
    return Summary(metrics, system.outbox.get("pending", 0), system.dead_letters)


@dataclass(frozen=True, slots=True)
class RunItem:
    run_id: UUID
    session_id: UUID
    channel: str
    status: str
    model: str | None
    error_code: str | None
    started_at: datetime
    ended_at: datetime
    duration_ms: int
    total_tokens: int
    cost_usd: float | None


@dataclass(frozen=True, slots=True)
class RunPage:
    items: list[RunItem]
    next_before: str | None


def run_page(db: Path, *, before: str | None = None, limit: int = 40) -> RunPage:
    """Execuções mais recentes primeiro; `before` é o `started_at` da última vista."""
    if type(limit) is not int or not 1 <= limit <= MAX_PAGE:
        raise ValueError(f"limit deve estar entre 1 e {MAX_PAGE}.")
    if before is not None:
        datetime.fromisoformat(before)  # ValueError se não for data
    with closing(connect(db)) as c:
        rows = c.execute(
            "SELECT r.id, r.session_id, s.channel, r.status, r.model, r.error_code,"
            " r.started_at, r.ended_at, r.input_tokens + r.output_tokens AS tokens,"
            " u.cost_usd FROM runs r JOIN sessions s ON s.id = r.session_id"
            " LEFT JOIN usage_records u ON u.run_id = r.id"
            " WHERE (? IS NULL OR r.started_at < ?)"
            " ORDER BY r.started_at DESC LIMIT ?",
            (before, before, limit + 1),
        ).fetchall()
    items = []
    for r in rows[:limit]:
        started, ended = (
            datetime.fromisoformat(r[k]) for k in ("started_at", "ended_at")
        )
        items.append(
            RunItem(
                UUID(r["id"]),
                UUID(r["session_id"]),
                r["channel"],
                r["status"],
                r["model"],
                r["error_code"],
                started,
                ended,
                max(round((ended - started).total_seconds() * 1000), 0),
                r["tokens"],
                r["cost_usd"],
            )
        )
    return RunPage(items, rows[limit - 1]["started_at"] if len(rows) > limit else None)


@dataclass(frozen=True, slots=True)
class Percentiles:
    p50_ms: int | None
    p95_ms: int | None
    count: int


@dataclass(frozen=True, slots=True)
class Observability:
    days: list[DailyMetrics]
    run_latency: Percentiles
    voice_first_audio: Percentiles
    failures: list[tuple[str, int]]
    tools: list[tuple[str, int, int, int]]  # nome, usos, sem sucesso, média em ms
    approvals: list[tuple[str, int]]
    skills: list[tuple[str, str, str, datetime]]
    config_changes: list[tuple[datetime, list[str]]]
    outbox_pending: int
    outbox_dead_letter: int


def observability(db: Path, today: date, zone: tzinfo, days: int = 7) -> Observability:
    """O que o painel mostra do período: custos, latência, falhas e ferramentas."""
    if type(days) is not int or not 1 <= days <= 31:
        raise ValueError("days deve estar entre 1 e 31.")
    since = (
        datetime.combine(today - timedelta(days=days - 1), time.min, zone)
        .astimezone(UTC)
        .isoformat()
    )
    with closing(connect(db)) as c:
        durations = [
            (datetime.fromisoformat(end) - datetime.fromisoformat(start))
            / timedelta(milliseconds=1)
            for start, end in c.execute(
                "SELECT started_at, ended_at FROM runs WHERE started_at >= ?", (since,)
            )
        ]
        first_audio = [
            row[0]
            for row in c.execute(
                "SELECT v.first_audio_ms FROM speech_usage_records v"
                " JOIN runs r ON r.id = v.run_id"
                " WHERE r.started_at >= ? AND v.first_audio_ms IS NOT NULL",
                (since,),
            )
        ]
        failures = [
            (row[0], row[1])
            for row in c.execute(
                "SELECT error_code, COUNT(*) FROM runs WHERE started_at >= ?"
                " AND error_code IS NOT NULL GROUP BY error_code ORDER BY 2 DESC, 1",
                (since,),
            )
        ]
        tools = [
            (row[0], row[1], row[2], round(row[3]))
            for row in c.execute(
                "SELECT s.name, COUNT(*), SUM(s.status <> 'ok'), AVG(s.duration_ms)"
                " FROM run_spans s JOIN runs r ON r.id = s.run_id"
                " WHERE s.kind = 'tool_call' AND r.started_at >= ?"
                " GROUP BY s.name ORDER BY 2 DESC, 1",
                (since,),
            )
        ]
        approvals = [
            (row[0], row[1])
            for row in c.execute(
                "SELECT a.state, COUNT(*) FROM pending_actions a"
                " JOIN runs r ON r.id = a.run_id WHERE r.started_at >= ?"
                " GROUP BY a.state ORDER BY 2 DESC, 1",
                (since,),
            )
        ]
        skills = [
            (row[0], row[1], row[2], datetime.fromisoformat(row[3]))
            for row in c.execute(
                "SELECT id, version, status, approved_at FROM skills"
                " ORDER BY approved_at DESC LIMIT 30"
            )
        ]
        changes = [
            (datetime.fromisoformat(row[0]), json.loads(row[1]))
            for row in c.execute(
                "SELECT changed_at, keys_json FROM config_changes"
                " ORDER BY id DESC LIMIT 20"
            )
        ]
        recent = recent_days(c, today, zone, days)
        system = system_metrics(c)
    return Observability(
        recent,
        _percentiles(durations),
        _percentiles(first_audio),
        failures,
        tools,
        approvals,
        skills,
        changes,
        system.outbox.get("pending", 0),
        system.dead_letters,
    )


def _percentiles(values: list[float] | list[int]) -> Percentiles:
    """Ordem mais próxima: p95 é um valor que de fato aconteceu."""
    ordered = sorted(values)
    if not ordered:
        return Percentiles(None, None, 0)

    def rank(share: float) -> int:
        return round(ordered[max(math.ceil(share * len(ordered)) - 1, 0)])

    return Percentiles(rank(0.5), rank(0.95), len(ordered))


@dataclass(frozen=True, slots=True)
class TaskView:
    task: Task
    last_error: str | None
    updated_at: datetime


def task_board(db: Path, closed_limit: int = 20) -> list[TaskView]:
    """Abertas pela próxima execução, depois as últimas encerradas."""
    with closing(connect(db)) as c:
        rows = c.execute(
            "SELECT * FROM tasks WHERE status IN ('active', 'paused')"
            " ORDER BY status = 'paused', next_run_at, id"
        ).fetchall()
        rows += c.execute(
            "SELECT * FROM tasks WHERE status IN ('done', 'cancelled')"
            " ORDER BY updated_at DESC, id DESC LIMIT ?",
            (closed_limit,),
        ).fetchall()
    return [
        TaskView(
            task_from_row(r), r["last_error"], datetime.fromisoformat(r["updated_at"])
        )
        for r in rows
    ]


@dataclass(frozen=True, slots=True)
class NotificationView:
    id: UUID
    channel: str
    text: str
    urgency: str
    task_id: int | None
    created_at: datetime
    deliver_after: datetime
    acked_at: datetime | None
    state: str  # scheduled, queued, sending ou delivered
    feedback: str | None = None  # useful ou not_useful, dado pelo dono


def notification_history(
    db: Path, now: datetime, limit: int = 50
) -> list[NotificationView]:
    """Mais recentes primeiro; `sending` foi buscada pela ponte e ainda sem ack."""
    if type(limit) is not int or not 1 <= limit <= MAX_PAGE:
        raise ValueError(f"limit deve estar entre 1 e {MAX_PAGE}.")
    with closing(connect(db)) as c:
        rows = c.execute(
            "SELECT * FROM notifications ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
    items = []
    for r in rows:
        deliver_after = datetime.fromisoformat(r["deliver_after"])
        acked = None if r["acked_at"] is None else datetime.fromisoformat(r["acked_at"])
        if acked is not None:
            state = "delivered"
        elif r["claimed_at"] is not None:
            state = "sending"
        else:
            state = "scheduled" if deliver_after > now else "queued"
        items.append(
            NotificationView(
                UUID(r["id"]),
                r["channel"],
                r["text"],
                r["urgency"],
                r["task_id"],
                datetime.fromisoformat(r["created_at"]),
                deliver_after,
                acked,
                state,
                r["feedback"],
            )
        )
    return items
