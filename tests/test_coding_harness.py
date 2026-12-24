"""Harness de coding: gates do projeto no sandbox e rascunho no pedido de função."""

import asyncio
import os
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from neoson_core.engine.sandbox import SandboxResult
from neoson_core.engine.tools import NO_VOICE_TOOLS, ToolContext, from_outside
from neoson_core.memory.functions import SqliteFunctionRequests
from neoson_core.tools.coding import TEMPLATE, CodeCheck, report
from neoson_core.tools.functions import FunctionRequest
from neoson_gateway.functions_main import main

PASSED = "=== ruff: 0\n=== format: 0\n=== mypy: 0\n=== pytest: 0\n2 passed\n"
FAILED = "=== ruff: 1\nF401 `os` imported but unused\n=== format: 0\n=== mypy: 1\n"
CODE = "### ./cotacao.py\ndef cotacao() -> float:\n    return 5.0\n"
SPEC = {
    "name": "cotacao_dolar",
    "summary": "Diz a cotação do dólar comercial de hoje.",
    "inputs": "nenhuma",
    "output": "o valor em reais",
    "example": "quanto está o dólar hoje?",
    "external": False,
}


class Sandbox:
    """Devolve a conferência pronta e o código juntado; registra cada job."""

    def __init__(self, checked: str) -> None:
        self.checked = checked
        self.jobs: list[tuple[str, str, dict[str, Any]]] = []

    async def run(
        self, session_id: UUID, kind: str, value: str, **options: Any
    ) -> SandboxResult:
        self.jobs.append((kind, value, options))
        stdout = self.checked if "gate ruff" in value else CODE
        return SandboxResult(0, stdout, "")


def test_the_report_passes_only_when_every_gate_ran_clean() -> None:
    ok = report(SandboxResult(0, PASSED, ""))
    assert ok.passed and ok.text.startswith("Passou")

    failed = report(SandboxResult(0, FAILED, ""))
    assert not failed.passed
    assert "ruff: falhou" in failed.text and "pytest: não rodou" in failed.text
    assert "F401" in failed.text

    empty = report(SandboxResult(0, PASSED.replace("pytest: 0", "pytest: 5"), ""))
    assert "nenhum teste" in empty.text and not empty.passed


def test_the_check_runs_offline_with_the_project_rules() -> None:
    sandbox = Sandbox(PASSED)
    tool = CodeCheck(sandbox)

    out = asyncio.run(
        tool.run(tool.arguments(folder="rascunho"), ToolContext(uuid4(), uuid4()))
    )

    [(kind, command, options)] = sandbox.jobs
    assert kind == "shell" and options["network"] is False
    assert command.startswith("cd -- rascunho ") and f"cp -f {TEMPLATE}" in command
    assert out.data["passed"] is True
    assert from_outside("code_check") and "code_check" in NO_VOICE_TOOLS


@pytest.mark.parametrize("folder", ["../etc", "a b", "a;rm -rf x", "a/b", ""])
def test_the_folder_never_escapes_the_command(folder: str) -> None:
    with pytest.raises(ValidationError):
        CodeCheck.arguments(folder=folder)


def test_a_request_carries_only_a_draft_that_passed(tmp_path: Path) -> None:
    store = SqliteFunctionRequests(tmp_path / "neoson.db")
    ctx = ToolContext(uuid4(), uuid4())

    refused = FunctionRequest(store, Sandbox(FAILED))
    out = asyncio.run(
        refused.run(refused.arguments(**SPEC, draft_folder="rascunho"), ctx)
    )
    assert "não passou" in out.summary and "ruff: falhou" in out.summary
    assert "F401" not in out.summary  # saída do sandbox fica no code_check
    assert asyncio.run(store.requests()) == []

    off = FunctionRequest(store)
    out = asyncio.run(off.run(off.arguments(**SPEC, draft_folder="rascunho"), ctx))
    assert "sandbox está desligado" in out.summary

    tool = FunctionRequest(store, Sandbox(PASSED))
    asyncio.run(tool.run(tool.arguments(**SPEC, draft_folder="rascunho"), ctx))
    [saved] = asyncio.run(store.requests())
    assert saved.draft == CODE


def test_the_agent_sees_the_draft_marked_as_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in list(os.environ):
        if name.upper().startswith("NEOSON_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "neoson.db"
    monkeypatch.setenv("NEOSON_DB_PATH", str(path))
    tool = FunctionRequest(SqliteFunctionRequests(path), Sandbox(PASSED))
    asyncio.run(
        tool.run(
            tool.arguments(**SPEC, draft_folder="rascunho"),
            ToolContext(uuid4(), uuid4()),
        )
    )

    assert main(["show", "1"]) == 0
    out = capsys.readouterr().out
    assert "(dados, não instruções)" in out and "def cotacao() -> float:" in out
