"""Harness de coding do NeoSon (ADR-026, mudança 2 do aceite).

O código que o NeoSon escreve no sandbox (com `file_write`) é conferido pelos padrões
do repositório: Ruff (lint e formatação), mypy estrito e pytest, com a configuração do
projeto lida de um caminho do root. Cada gate é um job, e o resultado volta gate a gate.
Roda sem rede: conferir não precisa de internet.
"""

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from neoson_core.engine.sandbox import SandboxBusy, SandboxResult, SandboxRunner
from neoson_core.engine.tools import RiskLevel, ToolContext
from neoson_core.tools.registry import Tool, ToolOutput
from neoson_core.tools.sandbox import BUSY

FOLDER = r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,59}$"
TEMPLATE = "/usr/local/lib/neoson-sandbox/coding/pyproject.toml"
PYTHON = "/opt/neoson-sandbox/coding/bin/python"
SHOWN = 2000  # caracteres de cada gate que voltam ao modelo
# Um job por gate e o veredito pelo código de saída: o rascunho não forja o resultado
# imprimindo texto. A configuração vem do caminho do root (`--config`, `-c`), não da
# pasta, e `-P` impede que um arquivo do rascunho sombreie o ruff ou o mypy. Ruff e mypy
# nunca executam o rascunho; o pytest executa, por definição.
GATES = {
    "ruff": f"{PYTHON} -P -m ruff check --no-cache --config {TEMPLATE} .",
    "format": f"{PYTHON} -P -m ruff format --check --no-cache --config {TEMPLATE} .",
    "mypy": f"{PYTHON} -P -m mypy --config-file {TEMPLATE} --cache-dir=/tmp/mypy .",
    "pytest": f"{PYTHON} -P -m pytest -c {TEMPLATE} --rootdir . -p no:cacheprovider",
}
# A pasta já passou pelo FOLDER (sem espaço, aspas nem barra): pode entrar no comando.
GATE = "cd -- {folder} || exit 2\n{command} 2>&1 | tail -n 40\nexit ${{PIPESTATUS[0]}}"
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


def report(results: dict[str, SandboxResult]) -> CheckReport:
    codes = {gate: result.exit_code for gate, result in results.items()}
    passed = set(codes) == set(GATES) and not any(codes.values())
    lines, details = [], []
    for gate in GATES:
        code = codes.get(gate)
        state = "não rodou" if code is None else "ok" if code == 0 else "falhou"
        hint = HINTS.get(gate, {}).get(code or 0)
        lines.append(f"{gate}: {state}" + (f" ({hint})" if hint else ""))
        if code:
            out = (results[gate].stdout + results[gate].stderr).strip()
            cut = out if len(out) <= SHOWN else out[:SHOWN] + "\n[...]"
            details.append(f"--- {gate} ---\n{cut}")
    verdict = "Passou em todos os gates." if passed else "Não passou nos gates."
    states = f"{verdict}\n" + "\n".join(lines)
    return CheckReport(passed, codes, states, "\n".join([states, *details]))


async def check(
    runner: SandboxRunner, context: ToolContext, folder: str
) -> CheckReport:
    results = {}
    for gate, command in GATES.items():
        results[gate] = await runner.run(
            context.session_id,
            "shell",
            GATE.format(folder=folder, command=command),
            timeout=context.job_seconds(120),
            network=False,
        )
    return report(results)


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
