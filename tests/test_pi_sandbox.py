"""Sandbox da Pi: contrato do wrapper, executor, ferramentas e portão de voz."""

import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from infra import sandbox_run
from neoson_core.engine.sandbox import SandboxBusy, VoiceGate
from neoson_core.engine.tools import NO_VOICE_TOOLS, ToolContext, from_outside
from neoson_core.tools.sandbox import (
    BUSY,
    KEEP_BYTES,
    SANDBOX_TOOLS,
    FileRead,
    FileWrite,
    PythonRun,
    ShellRun,
    SudoSandbox,
)

FAKE = Path(__file__).parent / "fixtures/fake_sandbox.py"
SESSION = "1b4e28ba-2fa1-11d2-883f-0016d3cca427"


def request(**fields: object) -> bytes:
    return json.dumps(
        {"session": SESSION, "kind": "shell", "command": "ls", **fields}
    ).encode()


# --- wrapper (roda como root na Pi) ---


@pytest.mark.parametrize(
    "fields",
    [
        {"session": "../../etc"},
        {"kind": "sudo"},
        {"timeout": 0},
        {"timeout": 121},
        {"timeout": "60"},
        {"command": ""},
        {"command": "ls\x00rm"},
        {"command": "x" * 200_001},
    ],
)
def test_the_wrapper_refuses_requests_outside_the_contract(
    fields: dict[str, object],
) -> None:
    with pytest.raises(sandbox_run.Refused):
        sandbox_run.validate(request(**fields))
    with pytest.raises(sandbox_run.Refused):
        sandbox_run.validate(b"[1, 2]")


def test_the_unit_isolates_limits_and_keeps_the_home_network_out() -> None:
    parsed = sandbox_run.validate(request(timeout=30))
    workspace = Path("/var/lib/neoson-sandbox/ws") / SESSION

    argv = sandbox_run.unit_argv(parsed, workspace, "neoson-sb-x", memory="512M")

    properties = {argv[i + 1] for i, item in enumerate(argv) if item == "-p"}
    for expected in (
        "ProtectSystem=strict",
        "ProtectHome=yes",
        "PrivateTmp=yes",
        "NoNewPrivileges=yes",
        "ProtectProc=invisible",
        "CapabilityBoundingSet=",
        f"ReadWritePaths={workspace.as_posix()}",
        "BindReadOnlyPaths=/etc/neoson-sandbox/resolv.conf:/etc/resolv.conf",
        "MemoryMax=512M",
        "RuntimeMaxSec=30",
        "CPUQuota=100%",
        "Nice=15",
    ):
        assert expected in properties
    denied = next(p for p in properties if p.startswith("IPAddressDeny="))
    for blocked in ("127.0.0.0/8", "192.168.0.0/16", "10.0.0.0/8", "169.254.0.0/16"):
        assert blocked in denied
    # O systemd-run só aceita prefixos: nome simbólico derruba todo job com rede.
    assert all(any(c.isdigit() for c in item) for item in denied.split("=")[1].split())
    assert "--uid=neoson-sandbox" in argv and argv[-3:] == ["/bin/bash", "-c", "ls"]


def test_the_wrapper_only_knows_four_subcommands() -> None:
    assert sandbox_run.main(["rm"]) == 64
    assert sandbox_run.main(["run", "extra"]) == 64


# --- executor e ferramentas ---


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SudoSandbox:
    monkeypatch.setenv("FAKE_SANDBOX_ROOT", str(tmp_path))
    return SudoSandbox([sys.executable, str(FAKE)])


def context() -> ToolContext:
    return ToolContext(uuid4(), uuid4())


def test_python_and_files_share_the_conversation_workspace(runner: SudoSandbox) -> None:
    ctx = context()
    write = FileWrite(runner)
    wrote = asyncio.run(
        write.run(write.arguments(path="dados/notas.txt", content="olá"), ctx)
    )
    assert "Código de saída: 0" in wrote.summary
    read = FileRead(runner)
    found = asyncio.run(read.run(read.arguments(path="dados/notas.txt"), ctx))
    assert "olá" in found.summary
    code = "import pathlib; print(pathlib.Path('dados/notas.txt').read_text())"
    python = PythonRun(runner)
    ran = asyncio.run(python.run(python.arguments(code=code), ctx))
    assert "olá" in ran.summary
    other = asyncio.run(read.run(read.arguments(path="dados/notas.txt"), context()))
    assert "Código de saída: 0" not in other.summary  # outra conversa, outro workspace


def test_reading_outside_the_workspace_fails(runner: SudoSandbox) -> None:
    read = FileRead(runner)
    ctx = context()
    write = FileWrite(runner)
    escaped = asyncio.run(
        write.run(write.arguments(path="../fora.txt", content="x"), ctx)
    )
    assert "fora do workspace" in escaped.summary
    outside = asyncio.run(read.run(read.arguments(path="../../" + FAKE.name), ctx))
    assert "Código de saída: 0" not in outside.summary


@pytest.mark.skipif(shutil.which("bash") is None, reason="precisa de bash")
def test_shell_runs_and_a_flood_of_output_is_cut(runner: SudoSandbox) -> None:
    shell = ShellRun(runner)
    hello = asyncio.run(
        shell.run(shell.arguments(command="echo oi; echo ruim >&2"), context())
    )
    assert "--- saída ---\noi" in hello.summary and "ruim" in hello.summary
    flood = asyncio.run(
        runner.run(
            uuid4(),
            "python",
            "import sys\nfor _ in range(400): sys.stdout.write('x' * 65536)",
        )
    )
    assert flood.truncated and len(flood.stdout) <= KEEP_BYTES


def test_a_job_past_its_time_is_reported(runner: SudoSandbox) -> None:
    result = asyncio.run(
        runner.run(uuid4(), "python", "import time; time.sleep(5)", timeout=1)
    )

    assert result.timed_out and result.exit_code == 124


# --- voz ---


def test_voice_freezes_running_jobs_and_new_jobs_wait() -> None:
    pauses: list[str] = []

    async def pause(action: str) -> None:
        pauses.append(action)

    gate = VoiceGate(pause)

    async def scenario() -> list[str]:
        order: list[str] = []
        async with gate.job():
            async with gate.voice_turn():
                order.append("voz")
        assert pauses == ["freeze", "thaw"]

        async def job() -> None:
            async with gate.job(wait_seconds=1):
                order.append("job")

        async with gate.voice_turn():
            waiting = asyncio.create_task(job())
            await asyncio.sleep(0.05)
            assert not waiting.done()  # espera a fala acabar
            order.append("fim da voz")
        await waiting
        return order

    assert asyncio.run(scenario()) == ["voz", "fim da voz", "job"]


def test_a_long_voice_turn_makes_the_tool_say_busy(runner: SudoSandbox) -> None:
    gate = VoiceGate()
    shell = ShellRun(SudoSandbox(runner.command, gate, wait_seconds=0.05))

    async def scenario() -> str:
        async with gate.voice_turn():
            out = await shell.run(shell.arguments(command="echo oi"), context())
        return out.summary

    assert asyncio.run(scenario()) == BUSY
    with pytest.raises(SandboxBusy):
        asyncio.run(_busy_job(VoiceGate()))  # um portão por loop, como no gateway


async def _busy_job(gate: VoiceGate) -> None:
    async with gate.voice_turn():
        async with gate.job(wait_seconds=0.01):
            pass


def test_sandbox_tools_stay_off_voice_and_count_as_outside_content() -> None:
    assert SANDBOX_TOOLS <= NO_VOICE_TOOLS
    assert all(from_outside(name) for name in ("shell_run", "python_run", "file_read"))


def test_background_tasks_run_offline_and_ipv6_is_off() -> None:
    offline = sandbox_run.validate(request(network=False))
    argv = sandbox_run.unit_argv(offline, Path("/w"), "u", memory="512M")
    assert "IPAddressDeny=any" in argv
    online = sandbox_run.unit_argv(
        sandbox_run.validate(request()), Path("/w"), "u", memory="512M"
    )
    denied = next(p for p in online if p.startswith("IPAddressDeny="))
    assert "::/0" in denied
    assert "RestrictAddressFamilies=AF_INET AF_UNIX AF_NETLINK" in online
    with pytest.raises(sandbox_run.Refused):
        sandbox_run.validate(request(network="no"))


class Spy:
    def __init__(self) -> None:
        self.network: list[bool] = []

    async def run(self, session_id, kind, value, **options):  # type: ignore[no-untyped-def]
        from neoson_core.engine.sandbox import SandboxResult

        self.network.append(options["network"])
        return SandboxResult(0, "ok", "")


def test_the_tool_passes_offline_from_the_context() -> None:
    spy = Spy()
    shell = ShellRun(spy)

    asyncio.run(shell.run(shell.arguments(command="curl x"), context()))
    asyncio.run(
        shell.run(
            shell.arguments(command="curl x"),
            ToolContext(uuid4(), uuid4(), offline=True),
        )
    )

    assert spy.network == [True, False]


def test_the_wrapper_cuts_a_flood_and_kills_the_unit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    killed: list[list[str]] = []
    monkeypatch.setattr(sandbox_run, "MAX_OUTPUT", 10)
    monkeypatch.setattr(subprocess, "run", lambda argv, **_: killed.append(argv))
    target = io.BytesIO()

    sandbox_run.Budget("neoson-sb-x").copy(io.BytesIO(b"x" * 100), target)

    assert target.getvalue() == b"" and killed == [
        ["systemctl", "kill", "--signal=KILL", "neoson-sb-x"]
    ]
