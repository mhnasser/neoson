"""Revisão da memória pelo painel: listar, esquecer e decidir fatos do grafo."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from neoson_core.engine.echo import EchoEngine
from neoson_core.engine.graph import (
    Entity,
    EntityKind,
    Fact,
    FactStatus,
    Provenance,
    Relation,
)
from neoson_core.memory.curated import SqliteCuratedMemory
from neoson_core.memory.graph import SqliteGraphStore
from neoson_core.memory.profile import SqliteOwnerProfile
from neoson_gateway.app import create_app
from neoson_gateway.memory import MemoryBackends
from neoson_gateway.queries import QueryConfig

TOKEN = "token-de-teste"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SEEN = datetime(2026, 12, 23, 9, tzinfo=UTC)


def setup(tmp_path: Path, graph: bool = False) -> tuple[TestClient, MemoryBackends]:
    db = tmp_path / "neoson.db"
    backends = MemoryBackends(
        SqliteCuratedMemory(db),
        SqliteOwnerProfile(db),
        SqliteGraphStore(db) if graph else None,
    )
    app = create_app(EchoEngine(), TOKEN, queries=QueryConfig(db, UTC), memory=backends)
    return TestClient(app), backends


def test_the_owner_lists_and_forgets_facts_and_profile_items(tmp_path: Path) -> None:
    api, backends = setup(tmp_path)
    fact = asyncio.run(
        backends.memory.save("user", "Gosta de café", None, None, "preference")
    )
    item = asyncio.run(backends.profile.add("rotina", "Corre às terças", None, None))

    assert api.get("/api/v1/memory").status_code == 401
    review = api.get("/api/v1/memory", headers=AUTH).json()
    assert review["facts"][0]["content"] == "Gosta de café"
    assert review["facts"][0]["kind"] == "preference"
    assert review["profile"][0]["content"] == "Corre às terças"
    assert review["graph_pending"] is None  # grafo desligado

    forget = api.post(f"/api/v1/memory/facts/{fact.id}/forget", headers=AUTH)
    remove = api.post(f"/api/v1/memory/profile/{item.id}/forget", headers=AUTH)
    assert (forget.status_code, remove.status_code) == (204, 204)
    review = api.get("/api/v1/memory", headers=AUTH).json()
    assert review["facts"] == [] and review["profile"] == []
    again = api.post(f"/api/v1/memory/facts/{fact.id}/forget", headers=AUTH)
    assert again.status_code == 404
    graph = api.post(
        "/api/v1/memory/graph/x/decision", json={"activate": True}, headers=AUTH
    )
    assert graph.status_code == 404


def test_the_owner_activates_or_retracts_pending_graph_facts(tmp_path: Path) -> None:
    api, backends = setup(tmp_path, graph=True)
    assert backends.graph is not None

    def pending(person: str) -> Fact:
        return Fact(
            Entity(EntityKind.PERSON, person),
            Relation.WORKS_ON,
            Entity(EntityKind.PROJECT, "Atlas"),
            Provenance("conversa:1", SEEN, 0.8),
            FactStatus.PENDING,
        )

    first, second = pending("Lia"), pending("Bruno")
    asyncio.run(backends.graph.upsert([first, second]))

    review = api.get("/api/v1/memory", headers=AUTH).json()
    assert {(g["subject"], g["object"]) for g in review["graph_pending"]} == {
        ("Lia", "Atlas"),
        ("Bruno", "Atlas"),
    }
    activate = api.post(
        f"/api/v1/memory/graph/{first.id}/decision",
        json={"activate": True},
        headers=AUTH,
    )
    retract = api.post(
        f"/api/v1/memory/graph/{second.id}/decision",
        json={"activate": False, "reason": "não é verdade"},
        headers=AUTH,
    )
    assert (activate.status_code, retract.status_code) == (204, 204)
    assert api.get("/api/v1/memory", headers=AUTH).json()["graph_pending"] == []
    missing = api.post(
        "/api/v1/memory/graph/nao-existe/decision",
        json={"activate": True},
        headers=AUTH,
    )
    assert missing.status_code == 409
    extra = api.post(
        f"/api/v1/memory/graph/{first.id}/decision",
        json={"activate": True, "x": 1},
        headers=AUTH,
    )
    assert extra.status_code in (400, 422)
