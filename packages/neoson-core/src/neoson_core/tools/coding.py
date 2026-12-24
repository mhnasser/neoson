"""Harness de coding do NeoSon (ADR-026, mudança 2 do aceite).

O código que o NeoSon escreve no sandbox (com `file_write`) é conferido pelos padrões
do repositório: Ruff (lint e formatação), mypy estrito e pytest. A configuração do
projeto é copiada por cima da pasta antes de cada conferência, e o resultado volta gate
a gate. Roda sem rede: conferir não precisa de internet.
"""

import re
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from neoson_core.engine.sandbox import SandboxBusy, SandboxResult, SandboxRunner
from neoson_core.engine.tools import RiskLevel, ToolContext
from neoson_core.tools.registry import Tool, ToolOutput
from neoson_core.tools.sandbox import BUSY

GATES = ("ruff", "format", "mypy", "pytest")
FOLDER = r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,59}$"
TEMPLATE = "/usr/local/lib/neoson-sandbox/coding/pyproject.toml"
PYTHON = "/opt/neoson-sandbox/coding/bin/python"
SHOWN = 8000
MARK = re.compile(r"^=== (ruff|format|mypy|pytest): (-?\d+)$", re.M)
# A pasta já passou pelo FOLDER (sem espaço, aspas nem barra): pode entrar no comando.
CHECK = (
    "cd -- {folder} 2>/dev/null || "
    '{{ echo "pasta não encontrada: {folder}"; exit 2; }}\n'
    f"cp -f {TEMPLATE} pyproject.toml\n"
    'gate() {{ name=$1; shift; out=$("$@" 2>&1); code=$?; echo "=== $name: $code"; '
    "printf '%s\\n' \"$out\" | tail -n 40; }}\n"
    f"gate ruff {PYTHON} -m ruff check --no-cache .\n"
    f"gate format {PYTHON} -m ruff format --check --no-cache .\n"
    f"gate mypy {PYTHON} -m mypy --cache-dir=/tmp/mypy .\n"
    f"gate pytest {PYTHON} -m pytest\n"
)
# Junta os arquivos Python do rascunho, para o pedido de função levar o código.
COLLECT = (
    "cd -- {folder} && find . -name '*.py' -not -path './.*' | sort | "
    'while read -r f; do echo "### $f"; cat -- "$f"; done'
)
HINTS = {"pytest": {5: "nenhum teste; o padrão do projeto pede testes"}}


@dataclass(frozen=True, slots=True)
class CheckReport:
    passed: bool
    codes: dict[str, int]
    states: str  # só o estado de cada gate, sem nada da saída do sandbox
    text: str


def report(result: SandboxResult) -> CheckReport:
    codes = {m.group(1): int(m.group(2)) for m in MARK.finditer(result.stdout)}
    passed = len(codes) == len(GATES) and not any(codes.values())
    lines = []
    for gate in GATES:
        code = codes.get(gate)
        state = "não rodou" if code is None else "ok" if code == 0 else "falhou"
        hint = HINTS.get(gate, {}).get(code or 0)
        lines.append(f"{gate}: {state}" + (f" ({hint})" if hint else ""))
    errors = f"\n--- erros ---\n{result.stderr}" if result.stderr else ""
    detail = result.stdout + errors
    cut = detail if len(detail) <= SHOWN else detail[:SHOWN] + "\n[...]"
    verdict = "Passou em todos os gates." if passed else "Não passou nos gates."
    states = f"{verdict}\n" + "\n".join(lines)
    return CheckReport(passed, codes, states, f"{states}\n{cut}")


async def check(
    runner: SandboxRunner, context: ToolContext, folder: str
) -> CheckReport:
    result = await runner.run(
        context.session_id,
        "shell",
        CHECK.format(folder=folder),
        timeout=120,
        network=False,
    )
    return report(result)


async def collect(runner: SandboxRunner, context: ToolContext, folder: str) -> str:
    result = await runner.run(
        context.session_id,
        "shell",
        COLLECT.format(folder=folder),
        timeout=30,
        network=False,
    )
    return result.stdout


class CheckArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    folder: str = Field(
        pattern=FOLDER, description="Pasta do workspace com o código e os testes."
    )


class CodeCheck(Tool[CheckArguments]):
    name = "code_check"
    description = (
        "Confere o código Python de uma pasta do workspace do sandbox pelos padrões "
        "do NeoSon: Ruff (lint e formatação), mypy estrito e pytest, com a "
        "configuração do projeto. Escreva o código e os testes com file_write, rode "
        "isto e corrija até passar. Python 3.13, tipos em tudo; pode importar "
        "neoson_core e pydantic."
    )
    risk = RiskLevel.READ
    arguments = CheckArguments

    def __init__(self, runner: SandboxRunner) -> None:
        self.runner = runner

    async def run(self, arguments: CheckArguments, context: ToolContext) -> ToolOutput:
        try:
            found = await check(self.runner, context, arguments.folder)
        except SandboxBusy:
            return ToolOutput(summary=BUSY)
        return ToolOutput(
            summary=found.text, data={"passed": found.passed, "gates": found.codes}
        )
