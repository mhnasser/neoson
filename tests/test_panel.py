"""Painel web e consultas de observabilidade: proteção, paginação, trace e agregados."""

import re
from contextlib import closing
from datetime import UTC
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from neoson_core.engine import (
    AgentLoop,
    Budget,
    LLMError,
    RiskLevel,
    ToolCall,
    ToolContext,
    ToolResult,
    ToolResultStatus,
    ToolSpec,
)
from neoson_core.infrastructure.config_changes import record_config_change
from neoson_core.infrastructure.db import connect
from neoson_core.memory.session_store import SqliteConversationStore
from neoson_core.providers.fake import ScriptedProvider, call_tool, reply
from neoson_core.routing.rules import RulesRouter
from neoson_gateway.app import create_app
from neoson_gateway.queries import QueryConfig

TOKEN = "token-de-teste"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class Catalog:
    def specs(self) -> tuple[ToolSpec, ...]:
        return (ToolSpec("ver", "ver", {"type": "object"}),)

    def check(self, call: ToolCall) -> RiskLevel:
        return RiskLevel.READ

    async def execute(self, call: ToolCall, context: ToolContext) -> ToolResult:
        return ToolResult(call.id, ToolResultStatus.OK, "dado")


def client(tmp_path: Path, script: list[Any]) -> tuple[TestClient, Path]:
    db = tmp_path / "neoson.db"
    engine = AgentLoop(
        ScriptedProvider(script),
        RulesRouter("balanced"),
        Budget(4, 5),
        tools=Catalog(),
        store=SqliteConversationStore(db),
    )
    return TestClient(create_app(engine, TOKEN, queries=QueryConfig(db, UTC))), db


def send(api: TestClient, text: str = "Olá") -> str:
    response = api.post("/api/v1/messages", json={"text": text}, headers=AUTH)
    return str(response.json()["run_id"])


def test_panel_files_have_csp_and_no_auth_but_data_needs_the_token(
    tmp_path: Path,
) -> None:
    api, _ = client(tmp_path, [])
    page = api.get("/painel")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert (
        "frame-ancestors app://obsidian.md" in page.headers["content-security-policy"]
    )
    assert page.headers["x-content-type-options"] == "nosniff"
    assert "javascript" in api.get("/painel/panel.js").headers["content-type"]
    assert api.get("/painel/panel.css").status_code == 200
    assert api.get("/painel/..%2Fapp.py").status_code == 404
    assert api.get("/painel/segredo.txt").status_code == 404
    assert api.get("/api/v1/runs").status_code == 401
    assert api.get("/api/v1/observability").status_code == 401


def test_panel_never_injects_html_or_inline_code() -> None:
    folder = files("neoson_gateway") / "panel"
    script = (folder / "panel.js").read_text(encoding="utf-8")
    page = (folder / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|eval\(", script)
    assert "<script>" not in page and "style=" not in page and "onclick" not in page


def test_panel_has_ux_controls_for_filters_and_overview() -> None:
    folder = files("neoson_gateway") / "panel"
    script = (folder / "panel.js").read_text(encoding="utf-8")
    page = (folder / "index.html").read_text(encoding="utf-8")
    stylesheet = (folder / "panel.css").read_text(encoding="utf-8")
    assert all(
        control in page
        for control in (
            "run-search",
            "channel-filter",
            "status-filter",
            "clear-filters",
        )
    )
    assert all(
        control in script
        for control in ("overview-range", "Ritmo de execuções", "metric(")
    )
    assert all(
        selector in stylesheet
        for selector in (".filters", ".kpis", ".chart-card", ".empty-state")
    )
    assert 'el("caption"' in script and 'scope: "row"' in script
    assert "style:" not in script  # CSP não permite atributos style inline.
    assert "Confira os argumentos antes de decidir" in script
    assert "Ver argumentos" not in script


def test_runs_are_listed_newest_first_with_pagination(tmp_path: Path) -> None:
    api, _ = client(tmp_path, [reply("um"), reply("dois"), reply("três")])
    ids = [send(api) for _ in range(3)]
    first = api.get("/api/v1/runs?limit=2", headers=AUTH).json()
    assert [item["run_id"] for item in first["items"]] == ids[:0:-1]
    assert first["items"][0]["channel"] == "http"
    assert first["next_before"]
    rest = api.get(
        "/api/v1/runs",
        params={"limit": 2, "before": first["next_before"]},
        headers=AUTH,
    ).json()
    assert [item["run_id"] for item in rest["items"]] == ids[:1]
    assert rest["next_before"] is None
    assert api.get("/api/v1/runs?before=ontem", headers=AUTH).status_code == 422


def test_run_detail_has_trace_steps(tmp_path: Path) -> None:
    api, _ = client(tmp_path, [call_tool("ver"), reply("Pronto.")])
    run = api.get(f"/api/v1/runs/{send(api)}", headers=AUTH).json()
    assert [(s["kind"], s["name"], s["status"]) for s in run["spans"]] == [
        ("route", "rules-v1", "ok"),
        ("model_call", "fake-model", "ok"),
        ("tool_call", "ver", "ok"),
        ("model_call", "fake-model", "ok"),
    ]
    assert run["channel"] == "http" and run["error_code"] is None


def test_observability_aggregates_failures_tools_and_config(tmp_path: Path) -> None:
    api, db = client(
        tmp_path,
        [
            call_tool("ver"),
            reply("ok"),
            LLMError("detalhe do fornecedor", retryable=True),
        ],
    )
    send(api)
    send(api)
    record_config_change(db, "h1", {"binding": "d1"})
    with closing(connect(db)) as connection:
        connection.execute(
            "INSERT INTO skills"
            " (id, version, checksum, files_json, status, approved_at)"
            " VALUES ('planejar_dia', '1.0.0', 'x', '{}', 'active',"
            " '2026-12-01T10:00:00+00:00')"
        )
        connection.commit()
    body = api.get("/api/v1/observability?days=7", headers=AUTH).json()
    assert len(body["days"]) == 7 and body["days"][0]["runs_total"] == 2
    assert body["days"][0]["failed"] == 1
    assert body["failures"] == [{"code": "llm_error", "count": 1}]
    assert body["tools"][0]["name"] == "ver" and body["tools"][0]["calls"] == 1
    assert body["run_latency"]["count"] == 2
    assert body["voice_first_audio"] == {"p50_ms": None, "p95_ms": None, "count": 0}
    assert body["skills"][0]["id"] == "planejar_dia"
    assert body["config_changes"][0]["keys"] == ["binding"]
    assert "detalhe do fornecedor" not in str(body)
    assert api.get("/api/v1/observability?days=99", headers=AUTH).status_code == 422


def test_panel_script_parses() -> None:
    # Um erro de sintaxe (ex.: `const` declarada duas vezes) apaga o painel inteiro,
    # inclusive as autorizações.
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node ausente")
    script = (
        Path(__file__).parents[1] / "apps/gateway/src/neoson_gateway/panel/panel.js"
    )
    result = subprocess.run([node, "--check", str(script)], capture_output=True)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
