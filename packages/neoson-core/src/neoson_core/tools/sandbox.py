"""Terminal, Python e arquivos no sandbox da Pi (ADR-026, aceita com terminal livre).

O adaptador fala com o wrapper do sistema pelo socket `/run/neoson-sandbox.sock`: uma
linha JSON de pedido, uma de resposta. O gateway roda com `NoNewPrivileges` e não usa
`sudo`; quem roda como root é o wrapper, ativado pelo systemd, e cada job fica numa
unidade sem segredos nem rede da casa. O workspace é da conversa e dura um dia. Tudo o
que volta é conteúdo de fora.
"""

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, nullcontext, suppress
from time import monotonic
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
SHOWN = 6000  # caracteres de cada fluxo que voltam ao modelo
BUSY = "A voz está em uso agora; tente de novo em instantes."
SANDBOX_TOOLS = frozenset({"shell_run", "python_run", "file_read", "file_write"})


Connect = Callable[[], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]
REPLY_LIMIT = 16_000_000  # bytes da linha de resposta (2 MB por saída, com escape)
NO_REPLY = "O sandbox não respondeu (o serviço neoson-sandbox.socket está ativo?)."


def unix_socket(path: str) -> Connect:
    async def connect() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if sys.platform == "win32":
            raise OSError("o socket do sandbox só existe na Pi (Linux)")
        return await asyncio.open_unix_connection(path, limit=REPLY_LIMIT)

    return connect


class SocketSandbox:
    def __init__(
        self,
        connect: Connect,
        gate: VoiceGate | None = None,
        *,
        wait_seconds: float = 30,
    ) -> None:
        self.connect, self.gate, self.wait = connect, gate, wait_seconds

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
            "op": "run",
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
            started = monotonic()
            reply = await self._call(request, timeout + 30)  # folga para o systemd
        if reply is None:
            return SandboxResult(-1, "", NO_REPLY, timed_out=True)
        return SandboxResult(
            exit_code=int(str(reply.get("exit", -1))),
            stdout=str(reply.get("stdout", "")),
            stderr=str(reply.get("stderr", "")),
            timed_out=monotonic() - started >= timeout,
            truncated=bool(reply.get("truncated")),
        )

    async def _call(
        self, request: dict[str, object], limit: float
    ) -> dict[str, object] | None:
        try:
            reader, writer = await asyncio.wait_for(self.connect(), 10)
        except (OSError, TimeoutError):
            return None
        try:
            writer.write(json.dumps(request).encode("utf-8") + b"\n")
            await writer.drain()
            line = await asyncio.wait_for(reader.readline(), limit)
        except (OSError, TimeoutError, ValueError):
            return None
        finally:
            writer.close()
            with suppress(OSError, TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), 5)
        try:
            reply = json.loads(line)
        except ValueError:
            return None
        return reply if isinstance(reply, dict) else None

    async def pause(self, action: str) -> None:
        """Congela ou solta os jobs em curso (turno de voz); falha não para a fala."""
        await self._call({"op": action}, 10)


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
        self,
        context: ToolContext,
        kind: Kind,
        value: str,
        *,
        timeout: int,
        content: str = "",
    ) -> ToolOutput:
        try:
            result = await self.runner.run(
                context.session_id,
                kind,
                value,
                content=content,
                timeout=context.job_seconds(timeout),
                network=not context.offline,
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
