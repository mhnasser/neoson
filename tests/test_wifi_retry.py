"""A unidade só pede reconexão quando o Wi-Fi está parado, sem atrapalhar o resto."""

import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

UNIT = Path(__file__).parents[1] / "infra" / "neoson-wifi-retry.service"


@pytest.mark.skipif(sys.platform == "win32", reason="unidade do systemd usa sh")
@pytest.mark.parametrize(
    "state,retries",
    [
        ("disconnected", True),
        ("connected", False),
        ("connecting (getting IP configuration)", False),
        # Wi-Fi desligado de propósito.
        ("unavailable", False),
    ],
)
def test_wifi_retry_runs_only_when_idle(
    tmp_path: Path, state: str, retries: bool
) -> None:
    fake = tmp_path / "nmcli"
    # A interface p2p fica sempre "disconnected" na Pi e não pode contar.
    lines = f"wlan0:{state}\np2p-dev-wlan0:disconnected\neth0:unavailable\n"
    fake.write_text(f"#!/bin/sh\nprintf %s {shlex.quote(lines)}\n", encoding="utf-8")
    fake.chmod(0o755)
    condition = next(
        line.removeprefix("ExecCondition=")
        for line in UNIT.read_text(encoding="utf-8").splitlines()
        if line.startswith("ExecCondition=")
    )
    result = subprocess.run(
        shlex.split(condition),
        env={"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
        check=False,
    )
    assert (result.returncode == 0) is retries
