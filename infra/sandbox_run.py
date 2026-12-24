#!/usr/bin/python3 -I
"""Wrapper do sandbox da Pi (ADR-026), instalado em `/usr/local/bin/neoson-sandbox-run`.

Roda como root, pela única regra do `sudoers` do usuário do gateway. Lê um pedido JSON
da entrada padrão, valida tudo e executa o comando numa unidade transitória do systemd
como o usuário `neoson-sandbox`, com o workspace da conversa como única pasta gravável,
sem acesso ao home nem à rede da casa, e com limites de memória, tempo e CPU.

Subcomandos: `run` (pedido na entrada), `freeze` e `thaw` (a voz pausa os jobs) e
`clean` (apaga workspaces parados há mais de um dia). O navegador (`browser`) é um
script fixo com Chromium, num perfil mais pesado de memória e de tarefas.
"""

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import IO

USER = "neoson-sandbox"
ROOT = Path("/var/lib/neoson-sandbox")
WORKSPACES = ROOT / "ws"
RESOLV = "/etc/neoson-sandbox/resolv.conf"
PREFIX = "neoson-sb-"
KINDS = ("shell", "python", "read", "write", "browser")
FIELDS = {
    "shell": "command",
    "python": "code",
    "read": "path",
    "write": "path",
    "browser": "url",
}
# Instalados pelo `install_sandbox.sh`: Playwright num venv do root e o script fixo.
BROWSER = (
    "/opt/neoson-sandbox/venv/bin/python",
    "-I",
    "/usr/local/lib/neoson-sandbox/browser.py",
)
SESSION = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MAX_TIMEOUT = 120
MAX_INPUT = 200_000  # bytes do pedido (código ou conteúdo de arquivo)
MAX_READ = 100_000
MAX_OUTPUT = 16_000_000  # bytes de saída; acima disso, a unidade é encerrada
STALE_SECONDS = 24 * 3600
# Rede da casa, a própria Pi e faixas especiais. O DNS vai a resolvedores públicos pelo
# resolv.conf próprio, porque o da Pi aponta para o roteador.
# Só prefixos: o `systemd-run -p` não aceita os nomes `localhost`, `link-local` e
# `multicast` que o arquivo de unidade aceita.
DENIED = (
    "127.0.0.0/8",
    "::1/128",
    "169.254.0.0/16",
    "fe80::/10",
    "224.0.0.0/4",
    "ff00::/8",
    "0.0.0.0/8",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",
    "fc00::/7",
    # Sem IPv6: a rede da casa pode ter prefixo global, que nenhuma faixa fixa cobre.
    "::/0",
)
READ_CODE = (
    "import pathlib,sys\n"
    "p=pathlib.Path(sys.argv[1]).resolve()\n"
    "w=pathlib.Path.cwd().resolve()\n"
    "assert p.is_relative_to(w) and p.is_file(), 'fora do workspace ou inexistente'\n"
    f"sys.stdout.buffer.write(p.read_bytes()[:{MAX_READ}])\n"
)
WRITE_CODE = (
    "import pathlib,sys\n"
    "p=(pathlib.Path.cwd()/sys.argv[1]).resolve()\n"
    "w=pathlib.Path.cwd().resolve()\n"
    "assert p.is_relative_to(w) and p != w, 'fora do workspace'\n"
    "p.parent.mkdir(parents=True,exist_ok=True)\n"
    "p.write_bytes(sys.stdin.buffer.read())\n"
    "print(len(p.read_bytes()))\n"
)


class Refused(ValueError):
    """Pedido fora do contrato; a mensagem é segura para o gateway."""


def validate(raw: bytes) -> dict[str, object]:
    if len(raw) > MAX_INPUT + 10_000:
        raise Refused("pedido grande demais")
    try:
        request = json.loads(raw)
    except ValueError:
        raise Refused("pedido não é JSON") from None
    if not isinstance(request, dict):
        raise Refused("pedido não é um objeto")
    session, kind = request.get("session"), request.get("kind")
    if not isinstance(session, str) or not SESSION.fullmatch(session):
        raise Refused("sessão inválida")
    if kind not in KINDS:
        raise Refused("tipo de job inválido")
    timeout = request.get("timeout", 60)
    if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT:
        raise Refused("tempo inválido")
    field = FIELDS[str(kind)]
    value = request.get(field)
    if not isinstance(value, str) or not value or "\x00" in value:
        raise Refused(f"{field} inválido")
    if len(value.encode("utf-8")) > MAX_INPUT:
        raise Refused(f"{field} grande demais")
    if kind == "browser" and not re.fullmatch(r"https?://[^\s]{1,2000}", value):
        raise Refused("url inválida")
    if type(request.get("network", True)) is not bool:
        raise Refused("rede inválida")
    content = request.get("content", "")
    if kind in ("write", "browser") and (
        not isinstance(content, str) or len(content.encode("utf-8")) > MAX_INPUT
    ):
        raise Refused("conteúdo inválido")
    return request


def command(request: dict[str, object]) -> list[str]:
    kind, value = request["kind"], request.get(FIELDS[str(request["kind"])])
    assert isinstance(value, str)
    if kind == "shell":
        return ["/bin/bash", "-c", value]
    if kind == "python":
        return ["/usr/bin/python3", "-I", "-c", value]
    if kind == "read":
        return ["/usr/bin/python3", "-I", "-c", READ_CODE, value]
    if kind == "browser":
        return [*BROWSER, value]
    return ["/usr/bin/python3", "-I", "-c", WRITE_CODE, value]


def unit_argv(
    request: dict[str, object], workspace: Path, unit: str, *, memory: str
) -> list[str]:
    """A unidade transitória com todas as proteções da ADR-026."""
    timeout = int(str(request.get("timeout", 60)))
    home = workspace.as_posix()
    properties = [
        "ProtectSystem=strict",
        "ProtectHome=yes",
        "PrivateTmp=yes",
        "PrivateDevices=yes",
        "NoNewPrivileges=yes",
        "ProtectProc=invisible",
        "ProcSubset=pid",
        "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes",
        "ProtectControlGroups=yes",
        "RestrictSUIDSGID=yes",
        "LockPersonality=yes",
        "RestrictAddressFamilies=AF_INET AF_UNIX AF_NETLINK",
        "RestrictNamespaces=yes",
        "CapabilityBoundingSet=",
        "AmbientCapabilities=",
        # As outras conversas somem: o mesmo usuário não lê o workspace alheio.
        f"TemporaryFileSystem={WORKSPACES.as_posix()}:ro",
        f"BindPaths={home}",
        f"ReadWritePaths={home}",
        f"BindReadOnlyPaths={RESOLV}:/etc/resolv.conf",
        f"MemoryMax={memory}",
        "MemorySwapMax=0",
        "CPUQuota=100%",
        # O Chromium abre muitos processos e threads; o resto cabe em 64.
        f"TasksMax={256 if request['kind'] == 'browser' else 64}",
        f"RuntimeMaxSec={timeout}",
        "Nice=15",
        "IOSchedulingClass=idle",
        # Sem rede nenhuma nas tarefas de fundo; senão, só a internet pública.
        "IPAddressDeny=any"
        if request.get("network") is False
        else f"IPAddressDeny={' '.join(DENIED)}",
        f"Environment=HOME={home}",
        "Environment=LANG=C.UTF-8",
        "Environment=PYTHONIOENCODING=utf-8",
        "Environment=PATH=/usr/local/bin:/usr/bin:/bin",
    ]
    argv = [
        "systemd-run",
        "--quiet",
        "--wait",
        "--pipe",
        "--collect",
        f"--unit={unit}",
        f"--uid={USER}",
        f"--gid={USER}",
        f"--working-directory={home}",
    ]
    for item in properties:
        argv += ["-p", item]
    return argv + ["--", *command(request)]


def workspace_for(session: str) -> Path:
    path = WORKSPACES / session
    if not path.exists():
        path.mkdir(mode=0o700, parents=True)
        shutil.chown(path, USER, USER)
    os.utime(path)
    return path


def run(raw: bytes) -> int:
    try:
        request = validate(raw)
    except Refused as refused:
        sys.stderr.write(f"neoson-sandbox: {refused}\n")
        return 64
    session = str(request["session"])
    workspace = workspace_for(session)
    unit = f"{PREFIX}{session[:8]}-{secrets.token_hex(4)}"
    memory = "1G" if request["kind"] == "browser" else "512M"
    stdin = str(request.get("content", "")).encode("utf-8")
    process = subprocess.Popen(
        unit_argv(request, workspace, unit, memory=memory),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdin and process.stdout and process.stderr
    budget = Budget(unit)
    copies = [
        threading.Thread(target=budget.copy, args=(src, dst), daemon=True)
        for src, dst in (
            (process.stdout, sys.stdout.buffer),
            (process.stderr, sys.stderr.buffer),
        )
    ]
    for copy in copies:
        copy.start()
    process.stdin.write(stdin if request["kind"] in ("write", "browser") else b"")
    process.stdin.close()
    code = process.wait()
    for copy in copies:
        copy.join(5)
    return code


class Budget:
    """Repassa a saída da unidade até `MAX_OUTPUT`; acima disso, encerra a unidade."""

    def __init__(self, unit: str) -> None:
        self.unit, self.total, self.lock = unit, 0, threading.Lock()

    def copy(self, source: IO[bytes], target: IO[bytes]) -> None:
        while chunk := source.read(65536):
            with self.lock:
                self.total += len(chunk)
                over = self.total > MAX_OUTPUT
            if over:
                subprocess.run(
                    ["systemctl", "kill", "--signal=KILL", self.unit], check=False
                )
                break
            target.write(chunk)
            target.flush()


def units() -> list[str]:
    listed = subprocess.run(
        ["systemctl", "list-units", "--plain", "--no-legend", f"{PREFIX}*"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return [line.split()[0] for line in listed.splitlines() if line.strip()]


def clean(now: float | None = None) -> int:
    limit = (now or time.time()) - STALE_SECONDS
    for path in WORKSPACES.iterdir() if WORKSPACES.is_dir() else ():
        if SESSION.fullmatch(path.name) and path.stat().st_mtime < limit:
            shutil.rmtree(path, ignore_errors=True)
    return 0


def main(argv: Sequence[str]) -> int:
    if len(argv) != 1 or argv[0] not in ("run", "freeze", "thaw", "clean"):
        sys.stderr.write("uso: neoson-sandbox-run run|freeze|thaw|clean\n")
        return 64
    if argv[0] == "run":
        return run(sys.stdin.buffer.read())
    if argv[0] == "clean":
        return clean()
    for unit in units():
        subprocess.run(["systemctl", argv[0], unit], check=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
