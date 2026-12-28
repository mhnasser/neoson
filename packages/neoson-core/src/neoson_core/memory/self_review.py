"""Autoavaliação semanal em SQLite: métricas da semana, propostas e decisão do dono.

Implementa `SelfReview` (ciclo de sono) e serve o painel. As métricas são só números
agregados dos traces: nenhum texto de conversa vai para o modelo.
"""

import asyncio
import math
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path
from uuid import UUID

from neoson_core.engine.self_review import (
    KINDS,
    Direction,
    Kind,
    parse_proposals,
    verdict,
)
from neoson_core.infrastructure.db import connect, migrate, transaction
from neoson_core.infrastructure.outbox import iso
from neoson_core.telemetry.metrics import recent_days

WEEK = 7
# Ferramenta ou skill com menos usos que isto não vira métrica: uma falha em duas não
# diz nada.
MIN_USES = 3
# Proposta em aberto é medida por até 8 semanas; depois sai do relatório.
OPEN_WEEKS = 8
MAX_LISTED = 30
# Gerar imagem leva de 30 a 60 s no fornecedor: no tempo das respostas, esconderia o
# que o NeoSon pode melhorar.
IMAGE_TOOLS = ("sticker_create", "sticker_batch", "photo_studio")


@dataclass(frozen=True, slots=True)
class Proposal:
    id: int
    week: date
    kind: Kind
    title: str
    evidence: str
    metric: str
    direction: Direction
    baseline: float
    latest: float | None
    latest_at: datetime | None
    status: str  # pending | accepted | rejected
    decided_at: datetime | None
    note: str | None
    created_at: datetime


def week_metrics(db: Path, day: date, zone: tzinfo) -> dict[str, float]:
    """Os 7 dias locais antes de `day` (o próprio dia fica de fora)."""
    start = datetime.combine(day - timedelta(days=WEEK), time.min, zone)
    end = datetime.combine(day, time.min, zone)
    bounds = (iso(start), iso(end))
    metrics: dict[str, float] = {}
    with closing(connect(db)) as c:
        days = recent_days(c, day - timedelta(days=1), zone, WEEK)
        runs = sum(d.runs_total for d in days)
        metrics["runs"] = runs
        if runs:
            metrics["failure_rate"] = _pct(sum(d.failed for d in days), runs)
        costs = [d.cost_usd for d in days if d.cost_usd is not None]
        if costs:
            metrics["cost_usd"] = round(sum(costs), 4)
        tokens = sum(d.input_tokens for d in days)
        if tokens:
            metrics["cache_rate"] = _pct(sum(d.cached_tokens for d in days), tokens)
        durations = [
            (datetime.fromisoformat(b) - datetime.fromisoformat(a))
            / timedelta(milliseconds=1)
            for a, b in c.execute(
                "SELECT started_at, ended_at FROM runs"
                " WHERE started_at >= ? AND started_at < ? AND NOT EXISTS ("
                " SELECT 1 FROM run_spans s WHERE s.run_id = runs.id"
                " AND s.kind = 'tool_call' AND s.name IN (?, ?, ?))",
                (*bounds, *IMAGE_TOOLS),
            )
        ]
        if durations:
            metrics["reply_p95_ms"] = _p95(durations)
        audio = [
            row[0]
            for row in c.execute(
                "SELECT v.first_audio_ms FROM speech_usage_records v"
                " JOIN runs r ON r.id = v.run_id WHERE r.started_at >= ?"
                " AND r.started_at < ? AND v.first_audio_ms IS NOT NULL",
                bounds,
            )
        ]
        if audio:
            metrics["voice_first_audio_p95_ms"] = _p95(audio)
        for code, count in c.execute(
            "SELECT error_code, COUNT(*) FROM runs WHERE started_at >= ?"
            " AND started_at < ? AND error_code IS NOT NULL GROUP BY 1",
            bounds,
        ):
            metrics[f"errors:{code}"] = count
        for name, uses, bad in c.execute(
            "SELECT s.name, COUNT(*), SUM(s.status <> 'ok') FROM run_spans s"
            " JOIN runs r ON r.id = s.run_id WHERE s.kind = 'tool_call'"
            " AND r.started_at >= ? AND r.started_at < ? GROUP BY s.name",
            bounds,
        ):
            if uses >= MIN_USES:
                metrics[f"tool_failure_rate:{name}"] = _pct(bad, uses)
        # Só a versão em uso: a falha que uma versão nova corrigiu não volta a contar.
        for skill, uses, bad in c.execute(
            "SELECT x.skill_id, COUNT(*), SUM(x.outcome = 'failed')"
            " FROM skill_executions x JOIN runs r ON r.id = x.run_id"
            " JOIN skills k ON k.id = x.skill_id AND k.version = x.skill_version"
            " AND k.status = 'active'"
            " WHERE r.started_at >= ? AND r.started_at < ? GROUP BY x.skill_id",
            bounds,
        ):
            if uses >= MIN_USES:
                metrics[f"skill_failure_rate:{skill}"] = _pct(bad, uses)
        denied = c.execute(
            "SELECT COUNT(*) FROM pending_actions a JOIN runs r ON r.id = a.run_id"
            " WHERE r.started_at >= ? AND r.started_at < ? AND a.state = 'denied'",
            bounds,
        ).fetchone()[0]
        metrics["approvals_denied"] = denied
        rated, bad = c.execute(
            "SELECT COUNT(*), SUM(feedback = 'not_useful') FROM ("
            " SELECT feedback, feedback_at FROM decisions UNION ALL"
            " SELECT feedback, feedback_at FROM notifications)"
            " WHERE feedback_at >= ? AND feedback_at < ?",
            bounds,
        ).fetchone()
        if rated:
            metrics["not_useful_share"] = _pct(bad, rated)
    return metrics


def _pct(part: int, whole: int) -> float:
    return round(100 * part / whole, 1)


def _p95(values: Sequence[float]) -> float:
    ordered = sorted(values)
    return round(ordered[max(math.ceil(0.95 * len(ordered)) - 1, 0)])


def _value(metric: str, value: float) -> str:
    if "rate" in metric or metric.endswith("_share"):
        return f"{value:g}%"
    if metric.endswith("_ms"):
        return f"{value / 1000:.1f} s"
    if metric == "cost_usd":
        return f"US$ {value:.4f}"
    return f"{value:g}"


class SqliteSelfReview:
    def __init__(self, path: Path, zone: tzinfo) -> None:
        self._path, self._zone = path, zone
        with closing(connect(path)) as connection:
            migrate(connection)

    async def data(self, now: datetime) -> str:
        return await asyncio.to_thread(self._data, now)

    async def save(self, output: str, run_id: UUID, now: datetime) -> str:
        return await asyncio.to_thread(self._save, output, run_id, now)

    async def proposals(self, limit: int = MAX_LISTED) -> Sequence[Proposal]:
        return await asyncio.to_thread(self._proposals, min(limit, MAX_LISTED))

    async def decide(self, proposal_id: int, accept: bool, note: str | None) -> bool:
        """`False` se a proposta não existe ou já foi decidida."""
        return await asyncio.to_thread(self._decide, proposal_id, accept, note)

    async def latest_report(self) -> tuple[date, str] | None:
        return await asyncio.to_thread(self._latest_report)

    def _data(self, now: datetime) -> str:
        today = now.astimezone(self._zone).date()
        current = week_metrics(self._path, today, self._zone)
        previous = week_metrics(self._path, today - timedelta(days=WEEK), self._zone)
        lines = ["Métricas da semana (nome = valor [semana anterior]):"]
        for name in sorted(current):
            before = previous.get(name)
            old = "" if before is None else f" [{_value(name, before)}]"
            lines.append(f"- {name} = {_value(name, current[name])}{old}")
        measured = self._measure(current, now)
        if measured:
            lines += ["", "Propostas em aberto (medidas de novo):", *measured]
        return "\n".join(lines)

    def _measure(self, metrics: dict[str, float], now: datetime) -> list[str]:
        """Grava a medição nova de cada proposta em aberto e devolve as linhas."""
        lines = []
        week = now.astimezone(self._zone).date()
        with closing(connect(self._path)) as c, transaction(c):
            for p in self._open(c, week):
                value = metrics.get(p.metric)
                if value is None or p.week >= week:
                    continue
                c.execute(
                    "UPDATE improvement_proposals SET latest = ?, latest_at = ?"
                    " WHERE id = ?",
                    (value, iso(now), p.id),
                )
                lines.append(_measured(p, value))
        return lines

    def _save(self, output: str, run_id: UUID, now: datetime) -> str:
        week = now.astimezone(self._zone).date()
        metrics = week_metrics(self._path, week, self._zone)
        stamp = iso(now)
        with closing(connect(self._path)) as c, transaction(c):
            for draft in parse_proposals(output, metrics):
                # Mesma métrica na mesma semana: a nova tentativa do passo não duplica.
                c.execute(
                    "INSERT OR IGNORE INTO improvement_proposals (run_id, week, kind,"
                    " title, evidence, metric, direction, baseline, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(run_id),
                        week.isoformat(),
                        draft.kind,
                        draft.title,
                        draft.evidence,
                        draft.metric,
                        draft.direction,
                        metrics[draft.metric],
                        stamp,
                    ),
                )
            open_ = self._open(c, week)
            # A curadoria propõe skills melhores sozinha; o dono revê pela CLI.
            skills = c.execute(
                "SELECT COUNT(*) FROM skill_proposals"
                " WHERE status IN ('pending', 'evaluated')"
            ).fetchone()[0]
        new = [p for p in open_ if p.week == week]
        old = [p for p in open_ if p.week < week and p.latest is not None]
        summary = ", ".join(
            f"{name} {_value(name, metrics[name])}"
            for name in ("runs", "failure_rate", "reply_p95_ms", "cost_usd")
            if name in metrics
        )
        lines = [f"Autoavaliação da semana até {week - timedelta(days=1):%d/%m}."]
        lines.append(f"Números: {summary}." if summary else "Sem execuções na semana.")
        if new:
            lines.append("Propostas novas (decida no painel, aba Decisões):")
            lines += [
                f"- #{p.id} [{KINDS[p.kind]}] {p.title} ({p.evidence})" for p in new
            ]
        else:
            lines.append("Nenhuma proposta nova.")
        if old:
            lines.append("Propostas anteriores:")
            lines += [_measured(p, p.latest or 0.0) for p in old]
        if skills:
            lines.append(
                f"Skills propostas pela curadoria esperando revisão: {skills}."
            )
        return "\n".join(lines)

    def _open(self, c: sqlite3.Connection, week: date) -> list[Proposal]:
        since = (week - timedelta(weeks=OPEN_WEEKS)).isoformat()
        rows = c.execute(
            "SELECT * FROM improvement_proposals WHERE status <> 'rejected'"
            " AND week >= ? ORDER BY id",
            (since,),
        ).fetchall()
        return [_proposal(r) for r in rows]

    def _proposals(self, limit: int) -> list[Proposal]:
        with closing(connect(self._path)) as c:
            rows = c.execute(
                "SELECT * FROM improvement_proposals ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_proposal(r) for r in rows]

    def _decide(self, proposal_id: int, accept: bool, note: str | None) -> bool:
        with closing(connect(self._path)) as c, transaction(c):
            cursor = c.execute(
                "UPDATE improvement_proposals SET status = ?, decided_at = ?, note = ?"
                " WHERE id = ? AND status = 'pending'",
                (
                    "accepted" if accept else "rejected",
                    iso(datetime.now(UTC)),
                    note,
                    proposal_id,
                ),
            )
            return cursor.rowcount > 0

    def _latest_report(self) -> tuple[date, str] | None:
        with closing(connect(self._path)) as c:
            row = c.execute(
                "SELECT day, output FROM sleep_steps WHERE step = 'review'"
                " AND status = 'done' AND output IS NOT NULL ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return None if row is None else (date.fromisoformat(row[0]), row[1])


def _measured(p: Proposal, value: float) -> str:
    state = {"pending": "esperando decisão", "accepted": "aceita"}.get(p.status, "")
    return (
        f"- #{p.id} ({state}) {p.title}: {p.metric} {_value(p.metric, p.baseline)}"
        f" → {_value(p.metric, value)} ({verdict(p.baseline, value, p.direction)})"
    )


def _proposal(row: sqlite3.Row) -> Proposal:
    def moment(value: str | None) -> datetime | None:
        return None if value is None else datetime.fromisoformat(value)

    return Proposal(
        id=row["id"],
        week=date.fromisoformat(row["week"]),
        kind=row["kind"],
        title=row["title"],
        evidence=row["evidence"],
        metric=row["metric"],
        direction=row["direction"],
        baseline=row["baseline"],
        latest=row["latest"],
        latest_at=moment(row["latest_at"]),
        status=row["status"],
        decided_at=moment(row["decided_at"]),
        note=row["note"],
        created_at=datetime.fromisoformat(row["created_at"]),
    )
