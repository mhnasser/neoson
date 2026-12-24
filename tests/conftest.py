import asyncio
import logging
import os
import shutil
import socketserver
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO, cast

import pytest

from infra import sandbox_run
from neoson_core.infrastructure.logs import QUIET
from neoson_core.tools.sandbox import REPLY_LIMIT, SocketSandbox


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    """Os `main()` dos processos configuram o logger raiz; nada vaza entre testes."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    quiet = {name: logging.getLogger(name).level for name in QUIET}
    yield
    for handler in root.handlers[:]:
        if handler not in handlers:
            root.removeHandler(handler)
            handler.close()
    for handler in handlers:
        if handler not in root.handlers:
            root.addHandler(handler)
    root.setLevel(level)
    for name, previous in quiet.items():
        logging.getLogger(name).setLevel(previous)


FIXTURES = Path(__file__).parent / "fixtures"


@dataclass
class FakeSandbox:
    """O `serve()` real do wrapper atrás de um socket TCP local, sem systemd."""

    runner: SocketSandbox
    root: Path
    pauses: list[str]


@pytest.fixture
def fake_sandbox(tmp_path: Path) -> Iterator[FakeSandbox]:
    replace = {
        "/bin/bash": shutil.which("bash") or "bash",
        "/usr/bin/python3": sys.executable,
        sandbox_run.BROWSER[0]: sys.executable,
        sandbox_run.BROWSER[2]: str(FIXTURES / "fake_browser.py"),
    }
    pauses: list[str] = []

    def launch(
        request: dict[str, object], unit: str
    ) -> tuple[subprocess.Popen[bytes], Callable[[], None]]:
        workspace = tmp_path / "ws" / str(request["session"])
        workspace.mkdir(parents=True, exist_ok=True)
        process = subprocess.Popen(
            [replace.get(item, item) for item in sandbox_run.command(request)],
            cwd=workspace,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        return process, process.kill

    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            # Sem folga: aqui não há RuntimeMaxSec, então o próprio wrapper encerra.
            source, target = cast(IO[bytes], self.rfile), cast(IO[bytes], self.wfile)
            sandbox_run.serve(source, target, launch, pauses.append, grace=0)

    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    async def connect() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        return await asyncio.open_connection("127.0.0.1", port, limit=REPLY_LIMIT)

    yield FakeSandbox(SocketSandbox(connect), tmp_path, pauses)
    server.shutdown()
    server.server_close()
