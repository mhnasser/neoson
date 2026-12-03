"""API opt-in: I/O de documentos roda fora do laço da conversa por voz."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from pydantic import BaseModel

from neoson_contracts.api.v1.compute import (
    ClaimRequest,
    CompleteRequest,
    ComputeJob,
    LeaseIdentity,
)
from neoson_core.engine.compute import ComputeConflict, ComputeQueue
from neoson_core.memory.documents import DocumentRejected

JobId = Annotated[str, Path(pattern=r"^[a-f0-9]{64}$")]


async def _body[T: BaseModel](request: Request, model: type[T], limit: int) -> T:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, "Resultado acima do limite.")
        body.extend(chunk)
    try:
        return model.model_validate_json(body)
    except ValueError:
        raise HTTPException(422, "Contrato de processamento inválido.") from None


def compute_router(
    queue: ComputeQueue,
    auth: Callable[..., Awaitable[None]],
) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/compute", tags=["compute"], dependencies=[Depends(auth)]
    )

    @router.post("/claim", response_model=ComputeJob, responses={204: {}})
    async def claim(request: Request, response: Response) -> ComputeJob | Response:
        response.headers["Cache-Control"] = "no-store"
        value = await _body(request, ClaimRequest, 1024)
        lease = await asyncio.to_thread(queue.claim, tuple(value.capabilities))
        if lease is None:
            return Response(status_code=204, headers={"Cache-Control": "no-store"})
        return ComputeJob(
            job_id=lease.job_id,
            lease_id=lease.lease_id,
            source_sha256=lease.source_sha256,
            expires_at=lease.expires_at,
            kind=lease.kind,
            size_bytes=lease.size_bytes,
            limits=dict(lease.limits),
        )

    @router.post("/jobs/{job_id}/input")
    async def read_input(job_id: JobId, request: Request) -> Response:
        value = await _body(request, LeaseIdentity, 1024)
        try:
            data = await asyncio.to_thread(
                queue.read_input,
                job_id,
                value.lease_id,
                value.source_sha256,
            )
        except ComputeConflict:
            raise HTTPException(409, "Reserva ou fonte indisponível.") from None
        return Response(
            data,
            media_type="application/octet-stream",
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/jobs/{job_id}/complete", status_code=204)
    async def complete(job_id: JobId, request: Request) -> Response:
        value = await _body(request, CompleteRequest, queue.max_result_bytes)
        try:
            await asyncio.to_thread(
                queue.complete,
                job_id,
                value.lease_id,
                value.source_sha256,
                [page.model_dump() for page in value.pages],
                value.error,
            )
        except ComputeConflict:
            raise HTTPException(409, "Reserva ou fonte indisponível.") from None
        except DocumentRejected:
            raise HTTPException(422, "Resultado de extração inválido.") from None
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    return router
