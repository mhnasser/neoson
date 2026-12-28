"""Busca pelo SSH o backup mais novo da Pi; só adota a cópia conferida."""

import re
import shutil
import subprocess
import tarfile
from collections.abc import Sequence
from pathlib import Path

from neoson_core.infrastructure.backup import NAME, BackupError, BackupInfo, verify

HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
REMOTE_DIR = re.compile(r"/[A-Za-z0-9._/-]+")
SSH_OPTIONS = (
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=10",
    "-o",
    "ServerAliveInterval=15",
    "-o",
    "ServerAliveCountMax=4",
)


def pull(
    host: str,
    remote_dir: str,
    destination: Path,
    *,
    ssh: Sequence[str] = ("ssh",),
) -> BackupInfo:
    # O ssh junta os argumentos num comando do shell remoto: só nomes simples.
    if (
        not HOST.fullmatch(host)
        or not REMOTE_DIR.fullmatch(remote_dir)
        or ".." in remote_dir.split("/")
    ):
        raise BackupError("Host SSH ou pasta remota inválidos.")
    remote = [*ssh, *SSH_OPTIONS, host, "--"]
    try:
        listing = subprocess.run(
            [*remote, "ls", "-1", "--", remote_dir],
            stdin=subprocess.DEVNULL,  # Sem isso o ssh consome a entrada de quem chama.
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        listing = None
    if listing is None or listing.returncode:
        raise BackupError("Pi inacessível; a próxima execução tenta de novo.")
    names = sorted(name for name in listing.stdout.split() if NAME.fullmatch(name))
    if not names:
        raise BackupError("Nenhum backup na pasta remota.")
    name = names[-1]
    if (destination / name).exists():
        return verify(destination / name)
    return _receive([*remote, "tar", "-C", remote_dir, "-cf", "-", name], destination)


def pull_stream(
    host: str, destination: Path, *, ssh: Sequence[str] = ("ssh",)
) -> BackupInfo:
    """Recebe o backup que a Pi gera na hora (`export`, comando fixo da chave SSH)."""
    if not HOST.fullmatch(host):
        raise BackupError("Host SSH inválido.")
    return _receive([*ssh, *SSH_OPTIONS, host], destination)


def _receive(command: Sequence[str], destination: Path) -> BackupInfo:
    """Extrai o tar numa pasta de entrada e só adota a cópia que passa no `verify`."""
    destination.mkdir(parents=True, exist_ok=True)
    incoming = destination / ".entrada"
    if incoming.exists():
        shutil.rmtree(incoming)
    incoming.mkdir()
    try:
        with subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,  # Sem isso o ssh consome a entrada de quem chama.
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as process:
            assert process.stdout is not None
            with tarfile.open(fileobj=process.stdout, mode="r|") as archive:
                archive.extractall(incoming, filter="data")
            # O tar para antes do preenchimento final; fechar aqui mataria o ssh.
            while process.stdout.read(1 << 16):
                pass
        if process.returncode:
            raise BackupError("Cópia interrompida; a próxima execução tenta de novo.")
        found = [path for path in incoming.iterdir() if NAME.fullmatch(path.name)]
        if len(found) != 1 or len(list(incoming.iterdir())) != 1:
            raise BackupError("Cópia recebida inválida; nada foi adotado.")
        verify(found[0])
        target = destination / found[0].name
        if target.exists():
            shutil.rmtree(target)
        found[0].rename(target)
    except (OSError, tarfile.TarError, ValueError, KeyError):  # Manifesto ilegível.
        raise BackupError("Cópia recebida inválida; nada foi adotado.") from None
    finally:
        shutil.rmtree(incoming, ignore_errors=True)
    return verify(target)
