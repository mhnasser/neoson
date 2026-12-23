"""Revisão da memória pelo painel: esquecer fatos e itens do perfil, decidir o grafo.

Só o dono (token do gateway) chega aqui. Esquecer é mudar o estado, nunca apagar; o
grafo só muda por decisão explícita (`graph_review.decide`), como na CLI.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from fastapi import APIRouter, Depends, HTTPException, Path

from neoson_contracts.api.v1.memory import (
    GraphDecision,
    GraphPendingItem,
    MemoryFactItem,
    MemoryReview,
    ProfileEntry,
)
from neoson_core.engine.curated import CuratedMemory
from neoson_core.engine.graph import GraphStore
from neoson_core.engine.profile import OwnerProfile
from neoson_core.memory.graph_review import decide, pending_facts

MAX_FACTS = 200
MAX_PENDING = 50


@dataclass(frozen=True, slots=True)
class MemoryBackends:
    memory: CuratedMemory
    profile: OwnerProfile
    graph: GraphStore | None = None


def memory_router(
    backends: MemoryBackends, auth: Callable[..., Awaitable[None]]
) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/memory", tags=["memory"], dependencies=[Depends(auth)]
    )

    @router.get("", response_model=MemoryReview)
    async def review() -> MemoryReview:
        facts = await backends.memory.active(MAX_FACTS)
        items = await backends.profile.items()
        graph = backends.graph
        pending = None if graph is None else await pending_facts(graph, MAX_PENDING)
        return MemoryReview(
            facts=[
                MemoryFactItem(
                    id=f.id,
                    namespace=f.namespace,
                    kind=f.kind,
                    content=f.content,
                    evidence=f.evidence,
                    confidence=f.confidence,
                    created_at=f.created_at,
                )
                for f in facts
            ],
            profile=[
                ProfileEntry(
                    id=i.id,
                    section=i.section,
                    content=i.content,
                    created_at=i.created_at,
                )
                for i in items
            ],
            graph_pending=None
            if pending is None
            else [
                GraphPendingItem(
                    id=p.fact.id,
                    subject=p.fact.subject.name,
                    relation=p.fact.relation.value,
                    object=p.fact.object.name,
                    confirmed=p.confirmed,
                    rejected=p.rejected,
                )
                for p in pending
            ],
        )

    @router.post("/facts/{fact_id}/forget", status_code=204)
    async def forget_fact(fact_id: int = Path(ge=1)) -> None:
        if not await backends.memory.forget(fact_id):
            raise HTTPException(404, "Fato não encontrado ou já esquecido.")

    @router.post("/profile/{item_id}/forget", status_code=204)
    async def forget_item(item_id: int = Path(ge=1)) -> None:
        if not await backends.profile.remove(item_id):
            raise HTTPException(404, "Item do perfil não encontrado.")

    @router.post("/graph/{fact_id}/decision", status_code=204)
    async def decide_fact(
        body: GraphDecision, fact_id: str = Path(min_length=1, max_length=200)
    ) -> None:
        if backends.graph is None:
            raise HTTPException(404, "Grafo de conhecimento desligado.")
        result = await decide(backends.graph, [fact_id], body.activate, body.reason)
        if not result.get(fact_id):
            raise HTTPException(409, "Fato ausente ou já decidido.")

    return router
