"""Wrapper falso do sandbox: mesma validação e mesmo comando do real, sem systemd.

Roda o job num workspace dentro de `FAKE_SANDBOX_ROOT` e grava `freeze`/`thaw` num
arquivo, para os testes conferirem o protocolo, os limites e o portão de voz. O
isolamento de verdade só é testável na Pi.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from infra import sandbox_run  # noqa: E402

ROOT = Path(os.environ["FAKE_SANDBOX_ROOT"])
REPLACE = {
    "/bin/bash": shutil.which("bash") or "bash",
    "/usr/bin/python3": sys.executable,
    sandbox_run.BROWSER[0]: sys.executable,
    sandbox_run.BROWSER[2]: str(Path(__file__).with_name("fake_browser.py")),
}


def main() -> int:
    action = sys.argv[1]
    if action in ("freeze", "thaw"):
        with (ROOT / "pauses.txt").open("a", encoding="utf-8") as log:
            log.write(action + "\n")
        return 0
    try:
        request = sandbox_run.validate(sys.stdin.buffer.read())
    except sandbox_run.Refused as refused:
        sys.stderr.write(f"neoson-sandbox: {refused}\n")
        return 64
    workspace = ROOT / "ws" / str(request["session"])
    workspace.mkdir(parents=True, exist_ok=True)
    argv = sandbox_run.command(request)
    argv = [REPLACE.get(item, item) for item in argv]
    content = str(request.get("content", "")).encode("utf-8")
    try:
        done = subprocess.run(
            argv,
            cwd=workspace,
            input=content if request["kind"] in ("write", "browser") else b"",
            timeout=int(str(request.get("timeout", 60))),
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124  # como o RuntimeMaxSec do systemd
    return done.returncode


if __name__ == "__main__":
    raise SystemExit(main())
