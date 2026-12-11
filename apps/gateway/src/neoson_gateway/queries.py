"""Consultas autenticadas: execução, sessão e resumo do dia (§12)."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from pathlib import Path
from typing import cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from neoson_contracts.api.v1.messages import MessageStatus
from neoson_contracts.api.v1.queries import (
    ApprovalCount,
    ConfigChange,
    DayStats,
    FailureCount,
    MetricsSummary,
    ObservabilityResponse,
    Percentiles,
    RunListItem,
    RunPage,
    RunResponse,
    RunSpan,
    RunUsage,
    SessionMessage,
    SessionResponse,
    SkillVersion,
    ToolStats,
)
from neoson_core.memory.queries import (
    NotFound,
    observability,
    run_page,
    run_view,
    session_page,
    summary,
)


@dataclass(frozen=True, slots=True)
class QueryConfig:
    db: Path
    zone: tzinfo


def queries_router(
    config: QueryConfig, auth: Callable[..., Awaitable[None]]
) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["queries"], dependencies=[Depends(auth)])

    @router.get("/runs", response_model=RunPage)
    async def list_runs(
        response: Response,
        before: str | None = Query(default=None, max_length=40),
        limit: int = Query(default=40, ge=1, le=100),
    ) -> RunPage:
        response.headers["Cache-Control"] = "no-store"
        try:
            page = await asyncio.to_thread(
                run_page, config.db, before=before, limit=limit
            )
        except ValueError:
            raise HTTPException(422, "Parâmetro before inválido.") from None
        return RunPage(
            items=[
                RunListItem(
                    run_id=r.run_id,
                    session_id=r.session_id,
                    channel=r.channel,
                    status=cast(MessageStatus, r.status),
                    model=r.model,
                    error_code=r.error_code,
                    started_at=r.started_at,
                    ended_at=r.ended_at,
                    duration_ms=r.duration_ms,
                    total_tokens=r.total_tokens,
                    cost_usd=r.cost_usd,
                )
                for r in page.items
            ],
            next_before=page.next_before,
        )

    @router.get("/observability", response_model=ObservabilityResponse)
    async def get_observability(
        response: Response, days: int = Query(default=7, ge=1, le=31)
    ) -> ObservabilityResponse:
        response.headers["Cache-Control"] = "no-store"
        today = datetime.now(config.zone).date()
        o = await asyncio.to_thread(observability, config.db, today, config.zone, days)
        return ObservabilityResponse(
            days=[
                DayStats(
                    day=d.day,
                    runs_total=d.runs_total,
                    failed=d.failed,
                    waiting_approval=d.waiting_approval,
                    tokens=d.input_tokens + d.output_tokens,
                    cost_usd=d.cost_usd,
                    runs_without_cost=d.runs_without_cost,
                )
                for d in o.days
            ],
            run_latency=Percentiles(
                p50_ms=o.run_latency.p50_ms,
                p95_ms=o.run_latency.p95_ms,
                count=o.run_latency.count,
            ),
            voice_first_audio=Percentiles(
                p50_ms=o.voice_first_audio.p50_ms,
                p95_ms=o.voice_first_audio.p95_ms,
                count=o.voice_first_audio.count,
            ),
            failures=[FailureCount(code=c, count=n) for c, n in o.failures],
            tools=[
                ToolStats(name=name, calls=calls, errors=errors, avg_ms=avg)
                for name, calls, errors, avg in o.tools
            ],
            approvals=[ApprovalCount(state=s, count=n) for s, n in o.approvals],
            skills=[
                SkillVersion(id=i, version=v, status=st, approved_at=at)
                for i, v, st, at in o.skills
            ],
            config_changes=[
                ConfigChange(changed_at=at, keys=keys) for at, keys in o.config_changes
            ],
            outbox_pending=o.outbox_pending,
            outbox_dead_letter=o.outbox_dead_letter,
        )

    @router.get("/runs/{run_id}", response_model=RunResponse)
    async def get_run(run_id: UUID, response: Response) -> RunResponse:
        response.headers["Cache-Control"] = "no-store"
        try:
            view = await asyncio.to_thread(run_view, config.db, run_id)
        except NotFound:
            raise HTTPException(404, "Execução não encontrada.") from None
        return RunResponse(
            run_id=view.run_id,
            session_id=view.session_id,
            status=cast(MessageStatus, view.status),
            text=view.text,
            model=view.model,
            started_at=view.started_at,
            ended_at=view.ended_at,
            usage=RunUsage(
                input_tokens=view.input_tokens,
                output_tokens=view.output_tokens,
                cached_tokens=view.cached_tokens,
            ),
            channel=view.channel,
            error_code=view.error_code,
            cost_usd=view.cost_usd,
            spans=[
                RunSpan(
                    seq=s.seq,
                    kind=s.kind,
                    name=s.name,
                    status=s.status,
                    started_at=s.started_at,
                    duration_ms=s.duration_ms,
                    tokens=s.tokens,
                    error_code=s.error_code,
                    detail=s.detail,
                )
                for s in view.spans
            ],
        )

    @router.get("/sessions/{session_id}", response_model=SessionResponse)
    async def get_session(
        session_id: UUID,
        response: Response,
        before: int | None = Query(default=None, ge=1),
        limit: int = Query(default=50, ge=1, le=100),
    ) -> SessionResponse:
        response.headers["Cache-Control"] = "no-store"
        try:
            page = await asyncio.to_thread(
                session_page, config.db, session_id, before=before, limit=limit
            )
        except NotFound:
            raise HTTPException(404, "Sessão não encontrada.") from None
        return SessionResponse(
            session_id=page.session_id,
            channel=page.channel,
            created_at=page.created_at,
            messages=[
                SessionMessage(
                    id=m.id,
                    role="user" if m.role == "user" else "assistant",
                    content=m.content,
                    created_at=m.created_at,
                    run_id=m.run_id,
                )
                for m in page.messages
            ],
            next_before=page.next_before,
        )

    @router.get("/metrics/summary", response_model=MetricsSummary)
    async def metrics_summary(day: date | None = None) -> MetricsSummary:
        target = day or datetime.now(config.zone).date()
        result = await asyncio.to_thread(summary, config.db, target, config.zone)
        m = result.metrics
        return MetricsSummary(
            day=m.day,
            runs_total=m.runs_total,
            completed=m.completed,
            failed=m.failed,
            waiting_approval=m.waiting_approval,
            input_tokens=m.input_tokens,
            output_tokens=m.output_tokens,
            cached_tokens=m.cached_tokens,
            cost_usd=m.cost_usd,
            runs_without_cost=m.runs_without_cost,
            outbox_pending=result.outbox_pending,
            outbox_dead_letter=result.outbox_dead_letter,
        )

    return router
