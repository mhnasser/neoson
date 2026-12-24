"""Terminal, Python e arquivos no sandbox da Pi (ADR-026, aceita com terminal livre).

O adaptador chama o wrapper do sistema (`sudo -n /usr/local/bin/neoson-sandbox-run`),
que isola cada job numa unidade do systemd sem segredos nem rede da casa. O workspace é
da conversa e dura um dia. Tudo o que volta é conteúdo de fora.
"""

import asyncio
import json
from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager, nullcontext, suppress
from time import monotonic
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from neoson_core.engine.sandbox import (
    Kind,
    SandboxBusy,
    SandboxResult,
    SandboxRunner,
    VoiceGate,
)
from neoson_core.engine.tools import RiskLevel, ToolContext
from neoson_core.tools.registry import Tool, ToolOutput

FIELDS: dict[str, str] = {
    "shell": "command",
    "python": "code",
    "read": "path",
    "write": "path",
    "browser": "url",
}
KEEP_BYTES = 2_000_000  # guardado de cada fluxo (a captura do navegador cabe)
FLOOD_BYTES = 16_000_000  # além disso, o job é encerrado
SHOWN = 6000  # caracteres de cada fluxo que voltam ao modelo
BUSY = "A voz está em uso agora; tente de novo em instantes."
SANDBOX_TOOLS = frozenset({"shell_run", "python_run", "file_read", "file_write"})


class SudoSandbox:
    def __init__(
        self,
        command: Sequence[str],
        gate: VoiceGate | None = None,
        *,
        wait_seconds: float = 30,
    ) -> None:
        self.command, self.gate, self.wait = tuple(command), gate, wait_seconds

    async def run(
        self,
        session_id: UUID,
        kind: Kind,
        value: str,
        *,
        content: str = "",
        timeout: int = 60,
        network: bool = True,
    ) -> SandboxResult:
        request: dict[str, object] = {
            "session": str(session_id),
            "kind": kind,
            FIELDS[kind]: value,
            "timeout": timeout,
            "network": network,
        }
        if kind in ("write", "browser"):
            request["content"] = content
        slot: AbstractAsyncContextManager[None] = (
            nullcontext() if self.gate is None else self.gate.job(self.wait)
        )
        async with slot:
            return await self._execute(json.dumps(request).encode("utf-8"), timeout)

    async def _execute(self, payload: bytes, timeout: int) -> SandboxResult:
        process = await asyncio.create_subprocess_exec(
            *self.command,
            "run",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert process.stdin and process.stdout and process.stderr
        process.stdin.write(payload)
        await process.stdin.drain()
        process.stdin.close()
        started = monotonic()
        flooded = asyncio.Event()
        readers = (
            asyncio.create_task(_capped(process.stdout, flooded)),
            asyncio.create_task(_capped(process.stderr, flooded)),
        )
        try:
            await asyncio.wait_for(
                _until(process, flooded), timeout + 20
            )  # folga para o systemd
        except TimeoutError:
            pass
        if process.returncode is None:
            # O `sudo` é do root: o gateway pode não conseguir matá-lo. Quem encerra a
            # unidade é o wrapper (teto de saída) ou o systemd (RuntimeMaxSec).
            with suppress(PermissionError, ProcessLookupError):
                process.kill()
            with suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), 5)
        done, pending = await asyncio.wait(readers, timeout=5)
        for reader in pending:
            reader.cancel()
        (out, out_cut), (err, err_cut) = (
            reader.result() if reader in done else (b"", True) for reader in readers
        )
        return SandboxResult(
            exit_code=process.returncode if process.returncode is not None else -1,
            stdout=out.decode("utf-8", "replace"),
            stderr=err.decode("utf-8", "replace"),
            timed_out=monotonic() - started >= timeout,
            truncated=out_cut or err_cut or flooded.is_set(),
        )

    async def pause(self, action: str) -> None:
        """Congela ou solta os jobs em curso (turno de voz); falha não para a fala."""
        try:
            process = await asyncio.create_subprocess_exec(
                *self.command,
                action,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(process.wait(), 10)
        except (OSError, TimeoutError):
            return


async def _until(process: asyncio.subprocess.Process, flooded: asyncio.Event) -> None:
    done = asyncio.create_task(process.wait())
    flood = asyncio.create_task(flooded.wait())
    await asyncio.wait({done, flood}, return_when=asyncio.FIRST_COMPLETED)
    flood.cancel()
    if flooded.is_set() and process.returncode is None:
        process.kill()
    await done


async def _capped(
    stream: asyncio.StreamReader, flooded: asyncio.Event
) -> tuple[bytes, bool]:
    """Guarda o começo, descarta o resto e avisa se a saída virou enxurrada."""
    kept, total = bytearray(), 0
    while chunk := await stream.read(65536):
        total += len(chunk)
        if len(kept) < KEEP_BYTES:
            kept += chunk[: KEEP_BYTES - len(kept)]
        if total > FLOOD_BYTES:
            flooded.set()
    return bytes(kept), total > KEEP_BYTES


def summary(result: SandboxResult) -> str:
    status = f"Código de saída: {result.exit_code}"
    if result.timed_out:
        status += " (tempo esgotado)"
    if result.truncated:
        status += " (saída cortada)"
    parts = [status]
    for title, text in (("saída", result.stdout), ("erros", result.stderr)):
        if text.strip():
            cut = text if len(text) <= SHOWN else text[:SHOWN] + "\n[...]"
            parts.append(f"--- {title} ---\n{cut}")
    return "\n".join(parts)


class ShellArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: str = Field(min_length=1, max_length=20000, description="Comando bash.")
    timeout: int = Field(default=60, ge=1, le=120, strict=True, description="Segundos.")


class PythonArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=100000, description="Código Python 3.")
    timeout: int = Field(default=60, ge=1, le=120, strict=True, description="Segundos.")


class ReadArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=500, description="Caminho no workspace.")


class WriteArguments(ReadArguments):
    content: str = Field(max_length=200000, description="Conteúdo do arquivo (texto).")


class _SandboxTool[ArgsT: BaseModel](Tool[ArgsT]):
    risk = RiskLevel.READ

    def __init__(self, runner: SandboxRunner) -> None:
        self.runner = runner

    async def _run(
        self, context: ToolContext, kind: Kind, value: str, **options: Any
    ) -> ToolOutput:
        try:
            result = await self.runner.run(
                context.session_id,
                kind,
                value,
                network=not context.offline,
                **options,
            )
        except SandboxBusy:
            return ToolOutput(summary=BUSY)
        return ToolOutput(
            summary=summary(result),
            data={"exit_code": result.exit_code, "timed_out": result.timed_out},
        )


SANDBOX_HELP = (
    " Roda no sandbox isolado da Pi (Linux, usuário sem privilégios), com internet "
    "pública e sem acesso aos dados, senhas ou rede da casa do dono. O workspace é da "
    "conversa e dura um dia. Código que for para o projeto segue os padrões dele."
)


class ShellRun(_SandboxTool[ShellArguments]):
    name = "shell_run"
    description = "Executa um comando de shell (bash) livre." + SANDBOX_HELP
    arguments = ShellArguments

    async def run(self, arguments: ShellArguments, context: ToolContext) -> ToolOutput:
        return await self._run(
            context, "shell", arguments.command, timeout=arguments.timeout
        )


class PythonRun(_SandboxTool[PythonArguments]):
    name = "python_run"
    description = "Executa um script Python 3." + SANDBOX_HELP
    arguments = PythonArguments

    async def run(self, arguments: PythonArguments, context: ToolContext) -> ToolOutput:
        return await self._run(
            context, "python", arguments.code, timeout=arguments.timeout
        )


class FileRead(_SandboxTool[ReadArguments]):
    name = "file_read"
    description = "Lê um arquivo de texto do workspace do sandbox." + SANDBOX_HELP
    arguments = ReadArguments

    async def run(self, arguments: ReadArguments, context: ToolContext) -> ToolOutput:
        return await self._run(context, "read", arguments.path, timeout=30)


class FileWrite(_SandboxTool[WriteArguments]):
    name = "file_write"
    description = "Grava um arquivo de texto no workspace do sandbox." + SANDBOX_HELP
    arguments = WriteArguments

    async def run(self, arguments: WriteArguments, context: ToolContext) -> ToolOutput:
        return await self._run(
            context, "write", arguments.path, content=arguments.content, timeout=30
        )
