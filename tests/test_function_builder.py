"""Construtor de funções: pedido com o sim do dono, passos do agente e publicação."""

import asyncio
import os
from contextlib import closing
from datetime import UTC
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from neoson_core.engine.autonomy import CATEGORY_TOOLS
from neoson_core.engine.echo import EchoEngine
from neoson_core.engine.loop import CONFIRMED_WRITES, INTERNAL_WRITE_TOOLS
from neoson_core.engine.tools import RiskLevel, ToolContext
from neoson_core.infrastructure.db import connect
from neoson_core.memory.functions import FunctionConflict, SqliteFunctionRequests
from neoson_core.tools.built import BUILT_TOOLS
from neoson_core.tools.functions import FunctionList, FunctionRequest
from neoson_gateway.app import create_app
from neoson_gateway.functions_main import main
from neoson_gateway.queries import QueryConfig

AUTH = {"Authorization": "Bearer t"}
PR = "https://github.com/exemplo/neoson/pull/1"
SPEC = {
    "name": "cotacao_dolar",
    "summary": "Diz a cotação do dólar comercial de hoje.",
    "inputs": "nenhuma",
    "output": "o valor em reais e a hora da cotação",
    "example": "quanto está o dólar hoje?",
    "external": False,
}


def request(path: Path) -> int:
    store = SqliteFunctionRequests(path)
    tool = FunctionRequest(store)
    out = asyncio.run(tool.run(tool.arguments(**SPEC), ToolContext(uuid4(), uuid4())))
    request_id = out.data["request_id"]
    assert isinstance(request_id, int)
    return request_id


def test_a_request_is_recorded_once_and_listed(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    store = SqliteFunctionRequests(path)
    first = request(path)
    again = FunctionRequest(store)

    repeated = asyncio.run(
        again.run(again.arguments(**SPEC), ToolContext(uuid4(), uuid4()))
    )
    listed = asyncio.run(
        FunctionList(store).run(FunctionList.arguments(), ToolContext(uuid4(), uuid4()))
    )

    assert first == 1 and "Já existe" in repeated.summary
    assert listed.summary == "#1 cotacao_dolar: pedida"


def test_the_request_follows_the_internal_write_rules() -> None:
    # Travada depois de conteúdo de fora; com histórico contaminado, pede o sim; o dono
    # pode exigir "perguntar antes" pela categoria de tarefas.
    assert "function_request" in INTERNAL_WRITE_TOOLS & CONFIRMED_WRITES
    assert CATEGORY_TOOLS["function_request"] == "tasks"
    assert FunctionRequest.risk is RiskLevel.READ


def test_only_the_owner_approves_and_the_agent_follows_the_order(
    tmp_path: Path,
) -> None:
    path = tmp_path / "neoson.db"
    store = SqliteFunctionRequests(path)
    rid = request(path)

    with pytest.raises(FunctionConflict, match="não é do agente"):
        asyncio.run(store.advance(rid, "approved"))
    with pytest.raises(FunctionConflict):
        asyncio.run(store.decide(rid, True))  # ainda não está pronta
    asyncio.run(store.advance(rid, "building"))
    with pytest.raises(FunctionConflict, match="link do PR"):
        asyncio.run(store.advance(rid, "review", "https://exemplo.com/pr"))
    with pytest.raises(FunctionConflict):
        asyncio.run(store.advance(rid, "published"))  # sem o sim do dono
    asyncio.run(store.advance(rid, "review", PR))
    approved = asyncio.run(store.decide(rid, True))
    published = asyncio.run(store.advance(rid, "published"))

    assert approved.status == "approved" and published.status == "published"
    assert published.pr_url == PR


def test_the_panel_lists_and_takes_the_publish_decision(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    rid = request(path)
    asyncio.run(SqliteFunctionRequests(path).advance(rid, "building"))
    api = TestClient(create_app(EchoEngine(), "t", queries=QueryConfig(path, UTC)))
    url = f"/api/v1/functions/{rid}/decision"

    assert api.post(url, json={"publish": True}, headers=AUTH).status_code == 409
    asyncio.run(SqliteFunctionRequests(path).advance(rid, "review", PR))
    (item,) = api.get("/api/v1/functions", headers=AUTH).json()["items"]
    assert item["status"] == "review" and item["pr_url"] == PR

    decided = api.post(url, json={"publish": False}, headers=AUTH).json()["items"]
    assert decided[0]["status"] == "rejected"
    assert api.post(url, json={"publish": True}, headers=AUTH).status_code == 409
    assert api.get("/api/v1/functions").status_code == 401


def test_every_built_function_asks_the_owner_on_each_use() -> None:
    for tool in BUILT_TOOLS:
        assert tool.risk is RiskLevel.SENSITIVE_WRITE, tool.name


def test_the_agent_cli_marks_review_and_tells_the_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in list(os.environ):
        if name.upper().startswith("NEOSON_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "neoson.db"
    monkeypatch.setenv("NEOSON_DB_PATH", str(path))
    rid = request(path)

    assert main(["show", str(rid)]) == 0
    assert "faz: Diz a cotação" in capsys.readouterr().out
    assert main(["review", str(rid), "--pr", PR]) == 1  # antes de "building"
    assert main(["building", str(rid)]) == 0
    assert main(["review", str(rid), "--pr", PR]) == 0
    assert "pronta, esperando o seu sim" in capsys.readouterr().out
    with closing(connect(path)) as c:
        (text,) = c.execute("SELECT text FROM notifications").fetchone()
    assert "cotacao_dolar" in text and "Publicar?" in text
    assert main(["published", str(rid)]) == 1  # o dono ainda não decidiu
