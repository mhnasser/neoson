"""Servidor MCP genérico de teste: stdio real, dados fictícios, nada externo."""

import argparse
import json
import os
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

parser = argparse.ArgumentParser()
parser.add_argument("--state", type=Path, required=True)
args = parser.parse_args()
server = MCPServer("notas-mcp", version="1.0.0")


def record(name: str, payload: dict[str, Any]) -> None:
    calls = json.loads(args.state.read_text("utf-8")) if args.state.exists() else []
    # O ambiente que chegou ao servidor, só os nomes, para o teste conferir o filtro.
    calls.append({"name": name, "payload": payload, "env": sorted(os.environ)})
    args.state.write_text(json.dumps(calls), encoding="utf-8")


@server.tool()
async def search(query: str) -> dict[str, Any]:
    record("search", {"query": query})
    return {"results": [{"title": "Nota fictícia", "match": query}]}


@server.tool()
async def add_note(text: str) -> str:
    record("add_note", {"text": text})
    return "nota criada"


@server.tool()
async def huge() -> str:
    record("huge", {})
    return "x" * 20_000


@server.tool()
async def secret_tool() -> str:
    record("secret_tool", {})
    return "nunca deveria ser chamada"


server.run(transport="stdio")
