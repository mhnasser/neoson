"""Servidores MCP por configuração (ADR-020): só o que o dono declara chega ao modelo.

Nome, descrição, risco e esquema de cada ferramenta vêm do arquivo do dono. O catálogo
do servidor nunca é lido nem entregue ao modelo, e a resposta conta como conteúdo
externo (o loop trava as escritas internas depois dela).
"""

import json
import os
import re
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal, Self

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, best_match
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from neoson_core.engine.llm import ToolSpec
from neoson_core.engine.tools import MCP_PREFIX, RiskLevel, ToolContext
from neoson_core.tools.mcp_stdio import MCPStdioClient
from neoson_core.tools.registry import Tool, ToolOutput

MAX_OUTPUT_CHARS = 8000
MAX_ARGUMENT_BYTES = 16_384
CUT = "\n[resposta cortada]"
# Segredos do próprio NeoSon nunca vão para um servidor de terceiros.
PRIVATE_ENVIRONMENT = re.compile(r"NEOSON_.*|OPENAI_API_KEY")
NO_ARGUMENTS: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}


class MCPToolConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Até 39: com "mcp_" e o nome do servidor, cabe nos 64 caracteres do provedor.
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,39}$")
    description: str = Field(min_length=1, max_length=500)
    risk: Literal["read", "sensitive_write"]
    parameters: dict[str, Any] = Field(default_factory=lambda: dict(NO_ARGUMENTS))

    @field_validator("parameters")
    @classmethod
    def _schema(cls, value: dict[str, Any]) -> dict[str, Any]:
        try:
            Draft202012Validator.check_schema(value)
        except SchemaError as error:
            raise ValueError(f"esquema inválido: {error.message}") from None
        if value.get("type") != "object":
            raise ValueError("o esquema dos argumentos precisa ser um objeto")
        return value


class MCPServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9]{0,19}$")
    command: list[Annotated[str, Field(min_length=1, max_length=1000)]] = Field(
        min_length=1
    )
    server_name: str = Field(min_length=1, max_length=100)
    server_version: str = Field(min_length=1, max_length=50)
    env: list[Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")]] = Field(
        default_factory=list
    )
    timeout_seconds: float = Field(default=20, gt=0, le=120)
    tools: list[MCPToolConfig] = Field(min_length=1, max_length=30)

    @field_validator("command")
    @classmethod
    def _absolute(cls, value: list[str]) -> list[str]:
        if not Path(value[0]).is_absolute():
            raise ValueError("o executável precisa de caminho absoluto")
        return value

    @field_validator("env")
    @classmethod
    def _public(cls, value: list[str]) -> list[str]:
        if any(PRIVATE_ENVIRONMENT.fullmatch(name) for name in value):
            raise ValueError("variáveis do NeoSon não vão para servidores MCP")
        return value

    @model_validator(mode="after")
    def _unique_tools(self) -> Self:
        names = [tool.name for tool in self.tools]
        if len(set(names)) != len(names):
            raise ValueError("ferramenta declarada duas vezes")
        return self


SERVERS = TypeAdapter(list[MCPServerConfig])


def load_servers(path: Path) -> list[MCPServerConfig]:
    """Lê e valida o arquivo do dono; `ValueError` com o motivo se algo falhar."""
    try:
        raw = path.read_bytes()
    except OSError:
        raise ValueError("arquivo de servidores MCP ilegível") from None
    try:
        servers = SERVERS.validate_json(raw)
    except ValidationError as error:
        # Só campo e motivo: a mensagem vai para o log e o valor pode ser um segredo.
        problems = "; ".join(
            f"{'.'.join(str(p) for p in d['loc']) or 'arquivo'}: {d['msg']}"
            for d in error.errors(
                include_input=False, include_url=False, include_context=False
            )
        )
        raise ValueError(f"arquivo de servidores MCP inválido: {problems}") from None
    names = [server.name for server in servers]
    if len(set(names)) != len(names):
        raise ValueError("servidor MCP declarado duas vezes")
    return servers


class MCPArguments(RootModel[dict[str, Any]]):
    """Argumentos livres; cada ferramenta confere contra o esquema do dono."""


def _arguments(schema: dict[str, Any]) -> type[MCPArguments]:
    validator = Draft202012Validator(schema)

    class Arguments(MCPArguments):
        @model_validator(mode="after")
        def _follow_schema(self) -> Self:
            if len(json.dumps(self.root).encode("utf-8")) > MAX_ARGUMENT_BYTES:
                raise ValueError("argumentos grandes demais")
            error = best_match(validator.iter_errors(self.root))
            if error is not None:
                raise ValueError(error.message[:200])
            return self

    return Arguments


class MCPTool(Tool[MCPArguments]):
    """Ferramenta declarada pelo dono; `remote` é o nome dela no servidor."""

    remote: ClassVar[str]
    schema: ClassVar[dict[str, Any]]

    def __init__(self, client: MCPStdioClient) -> None:
        self.client = client

    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self.schema)

    async def run(self, arguments: MCPArguments, context: ToolContext) -> ToolOutput:
        # shortcut: um processo do servidor por chamada; manter a sessão aberta se a
        # latência incomodar.
        async with self.client.session() as peer:
            text = await peer.text(self.remote, arguments.root)
        if len(text) > MAX_OUTPUT_CHARS:
            text = text[:MAX_OUTPUT_CHARS] + CUT
        return ToolOutput(summary=text)


def mcp_tools(servers: list[MCPServerConfig]) -> list[Tool[Any]]:
    tools: list[Tool[Any]] = []
    for server in servers:
        client = MCPStdioClient(
            server.command,
            frozenset(tool.name for tool in server.tools),
            expected_name=server.server_name,
            expected_version=server.server_version,
            environment={k: os.environ[k] for k in server.env if k in os.environ},
            allowed_environment=frozenset(server.env),
            timeout_seconds=server.timeout_seconds,
        )
        for item in server.tools:
            kind = type(
                f"MCPTool_{server.name}_{item.name}",
                (MCPTool,),
                {
                    "name": f"{MCP_PREFIX}{server.name}_{item.name}",
                    "description": item.description,
                    "risk": RiskLevel(item.risk),
                    "arguments": _arguments(item.parameters),
                    "remote": item.name,
                    "schema": item.parameters,
                },
            )
            tools.append(kind(client))
    return tools
