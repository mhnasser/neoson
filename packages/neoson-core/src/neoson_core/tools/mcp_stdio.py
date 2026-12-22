"""Sessão MCP local limitada; nenhum catálogo ou callback é entregue ao modelo."""

import asyncio
import json
import logging
import math
import os
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult

from neoson_core.engine.integrations import IntegrationError

MAX_RESPONSE_BYTES = 1024 * 1024
ENVIRONMENT = frozenset(
    {
        "DBUS_SESSION_BUS_ADDRESS",
        "XDG_RUNTIME_DIR",
        "XDG_CONFIG_HOME",
        "OUTLOOK_MCP_CONFIG_DIR",
        "OUTLOOK_MCP_READ_ONLY",
        "OUTLOOK_MCP_TIMEZONE",
        "OUTLOOK_MCP_TOOLSETS",
        "OUTLOOK_MCP_ALLOW_CATEGORIES",
        "OUTLOOK_MCP_ALLOW_UNENCRYPTED_TOKEN_CACHE",
    }
)


class _PrivateProtocolLog(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # O SDK inclui o payload inválido no ValidationError da leitura stdio.
        record.msg, record.args = "Falha no transporte MCP.", ()
        record.exc_info = record.exc_text = record.stack_info = None
        return True


_private_log = _PrivateProtocolLog()
for _name in tuple(logging.Logger.manager.loggerDict):
    if _name == "mcp" or _name.startswith("mcp."):
        logging.getLogger(_name).addFilter(_private_log)


def _failure(error: BaseException) -> str:
    if isinstance(error, IntegrationError):
        return error.code
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, BaseExceptionGroup):
        for child in error.exceptions:
            code = _failure(child)
            if code != "mcp_failure":
                return code
    return "mcp_failure"


class MCPConnection:
    def __init__(self, client: Client, allowed: frozenset[str], maximum: int) -> None:
        self.client, self.allowed, self.maximum = client, allowed, maximum

    async def _result(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        if name not in self.allowed:
            raise IntegrationError("mcp_tool")
        # A sessão de baixo nível não repete chamadas InputRequired automaticamente.
        result = await self.client.session.call_tool(name, arguments)
        if not isinstance(result, CallToolResult):
            raise IntegrationError("response")
        if len(result.model_dump_json().encode("utf-8")) > self.maximum:
            raise IntegrationError("response_size")
        if result.is_error:
            raise IntegrationError("mcp_failure")
        return result

    async def text(self, name: str, arguments: dict[str, Any]) -> str:
        """Resposta como texto: o conteúdo estruturado em JSON ou os blocos de texto."""
        result = await self._result(name, arguments)
        if result.structured_content is not None:
            return json.dumps(result.structured_content, ensure_ascii=False)
        return "".join(block.text for block in result.content if block.type == "text")

    async def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = await self._result(name, arguments)
        body: object = result.structured_content
        if body is None:
            parts = [block.text for block in result.content if block.type == "text"]
            try:
                body = json.loads("".join(parts))
            except (ValueError, TypeError):
                raise IntegrationError("response") from None
        if not isinstance(body, dict):
            raise IntegrationError("response")
        return body


class MCPStdioClient:
    def __init__(
        self,
        command: Sequence[str],
        allowed_tools: frozenset[str],
        *,
        expected_name: str,
        expected_version: str,
        environment: Mapping[str, str] | None = None,
        allowed_environment: frozenset[str] = ENVIRONMENT,
        timeout_seconds: float = 20,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        if not command or not Path(command[0]).is_absolute():
            raise ValueError("MCP exige executável com caminho absoluto.")
        if (
            not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
            or not 1 <= max_response_bytes <= MAX_RESPONSE_BYTES
        ):
            raise ValueError("Limites MCP inválidos.")
        if environment and not set(environment) <= allowed_environment:
            raise ValueError("Variável fora da allowlist MCP.")
        self.command, self.allowed = tuple(command), allowed_tools
        self.name, self.version = expected_name, expected_version
        self.timeout, self.maximum = timeout_seconds, max_response_bytes
        self.environment = {
            key: os.environ[key]
            for key in (
                "DBUS_SESSION_BUS_ADDRESS",
                "XDG_RUNTIME_DIR",
                "XDG_CONFIG_HOME",
            )
            if key in os.environ
        } | dict(environment or {})

    @asynccontextmanager
    async def session(self) -> AsyncIterator[MCPConnection]:
        parameters = StdioServerParameters(
            command=self.command[0],
            args=list(self.command[1:]),
            env=self.environment,
            encoding="utf-8",
        )
        try:
            async with asyncio.timeout(self.timeout):
                with open(os.devnull, "w", encoding="utf-8") as private_errors:
                    async with Client(
                        stdio_client(parameters, errlog=private_errors),
                        mode="legacy",
                        cache=None,
                        read_timeout_seconds=self.timeout,
                        input_required_max_rounds=0,
                    ) as client:
                        info = client.server_info
                        if (
                            info is None
                            or info.name != self.name
                            or info.version != self.version
                        ):
                            raise IntegrationError("mcp_version")
                        yield MCPConnection(client, self.allowed, self.maximum)
        except Exception as error:
            raise IntegrationError(_failure(error)) from None
