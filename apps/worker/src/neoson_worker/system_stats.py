"""Leituras de hardware para o painel do sistema: /proc, /sys, statvfs e systemctl."""

import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

SERVICE = re.compile(r"neoson-[a-z0-9-]{1,40}")
# Zonas da CPU (Intel, Pi): no notebook o chip do Wi-Fi costuma ser o mais quente.
CPU_ZONES = {"x86_pkg_temp", "cpu-thermal", "TCPU"}
SECTOR_BYTES = 512
Bytes = Annotated[int, Field(ge=0, le=2**50)]
Count = Annotated[int, Field(ge=0, le=10**7)]


class Stats(BaseModel):
    """O que uma máquina mostra no painel; também valida o envio do notebook."""

    model_config = ConfigDict(extra="forbid")

    cpu: list[Annotated[float, Field(ge=0, le=100)]] = Field(
        min_length=1, max_length=256
    )
    memory_used: Bytes
    memory_total: Bytes
    disk_used: Bytes
    disk_total: Bytes
    disk_io_bps: float = Field(ge=0, le=1e11)
    temperature_c: Annotated[float, Field(ge=-50, le=150)] | None
    uptime_s: float = Field(ge=0, le=1e10)
    load1: float = Field(ge=0, le=1e4)
    processes: Count
    threads: Count
    services_down: list[Annotated[str, Field(pattern=SERVICE.pattern)]] = Field(
        max_length=50
    )
    throttled: Annotated[int, Field(ge=0, le=2**32)] | None

    @model_validator(mode="after")
    def _used_fits_total(self) -> Self:
        if self.memory_used > self.memory_total or self.disk_used > self.disk_total:
            raise ValueError("Uso maior que o total.")
        return self


@dataclass(frozen=True)
class CpuTimes:
    busy: int
    total: int


def parse_core_times(text: str) -> list[CpuTimes]:
    """Linhas cpu0..cpuN de /proc/stat; iowait conta como ocioso."""
    cores = []
    for line in text.splitlines():
        fields = line.split()
        if fields and fields[0].startswith("cpu") and fields[0] != "cpu":
            values = [int(value) for value in fields[1:9]]  # user..steal
            idle = values[3] + (values[4] if len(values) > 4 else 0)
            cores.append(CpuTimes(busy=sum(values) - idle, total=sum(values)))
    if not cores:
        raise ValueError("/proc/stat sem linhas por núcleo.")
    return cores


def cpu_percent(previous: CpuTimes, current: CpuTimes) -> float:
    elapsed = current.total - previous.total
    if elapsed <= 0:
        return 0.0
    return min(100.0, max(0.0, 100.0 * (current.busy - previous.busy) / elapsed))


def disk_sectors(text: str, device: tuple[int, int]) -> int:
    """Setores lidos + escritos do dispositivo; 0 se ele não aparecer."""
    for line in text.splitlines():
        fields = line.split()
        if len(fields) >= 10 and (int(fields[0]), int(fields[1])) == device:
            return int(fields[5]) + int(fields[9])
    return 0


def parse_services(show_output: str) -> list[str]:
    """Serviços `neoson-*` que falharam ou que estão habilitados e parados."""
    down = []
    for block in show_output.strip().split("\n\n"):
        unit = dict(line.partition("=")[::2] for line in block.splitlines())
        name = unit.get("Id", "").removesuffix(".service")
        state = unit.get("ActiveState")
        stopped = (
            state == "inactive"
            and unit.get("UnitFileState") == "enabled"
            and unit.get("Type") != "oneshot"  # backup: parado entre execuções
            and unit.get("ConditionResult") != "no"  # ex.: display do peito sem LCD
        )
        if SERVICE.fullmatch(name) and (state == "failed" or stopped):
            down.append(name)
    return down


def parse_throttled(text: str) -> int:
    """Saída de `vcgencmd get_throttled`, como `throttled=0x50000`."""
    return int(text.strip().partition("=")[2], 16)


def alerts(stats: Stats, hot_c: float) -> list[str]:
    found = []
    if stats.temperature_c is not None and stats.temperature_c >= hot_c:
        found.append(f"Temperatura alta: {stats.temperature_c:.0f} °C")
    if stats.disk_total and stats.disk_used * 100 >= 90 * stats.disk_total:
        percent = 100 * stats.disk_used / stats.disk_total
        found.append(f"Disco quase cheio: {percent:.0f}%")
    if stats.throttled:
        found.append("Subtensão ou limitação detectada")
    found += [f"Serviço parado: {name}" for name in stats.services_down]
    return found


def run_command(command: list[str]) -> str | None:
    try:
        return subprocess.run(
            command, capture_output=True, text=True, timeout=5, check=True
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def root_device(path: Path) -> tuple[int, int]:
    if sys.platform == "win32":
        return (0, 0)  # Só o Linux tem /proc/diskstats.
    device = os.stat(path).st_dev
    return os.major(device), os.minor(device)


class StatsReader:
    """Lê a máquina a partir de `root` (`/` de verdade; uma pasta nos testes)."""

    def __init__(
        self,
        root: Path = Path("/"),
        disk: Path = Path("/"),
        root_dev: tuple[int, int] | None = None,
        run: Callable[[list[str]], str | None] = run_command,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._root, self._disk, self._run, self._clock = root, disk, run, clock
        self._device = root_dev if root_dev is not None else root_device(disk)
        self._time = clock()
        self._cores = parse_core_times(self._read("proc/stat"))
        self._sectors = disk_sectors(self._read("proc/diskstats"), self._device)

    def sample(self) -> Stats:
        """CPU e E/S do disco medidas desde a amostra anterior."""
        now = self._clock()
        cores = parse_core_times(self._read("proc/stat"))
        sectors = disk_sectors(self._read("proc/diskstats"), self._device)
        elapsed = now - self._time
        moved = max(0, sectors - self._sectors) * SECTOR_BYTES
        cpu = [cpu_percent(a, b) for a, b in zip(self._cores, cores, strict=False)]
        self._time, self._cores, self._sectors = now, cores, sectors
        memory = self._meminfo()
        disk = shutil.disk_usage(self._disk)
        load = self._read("proc/loadavg").split()
        return Stats(
            cpu=cpu,
            memory_used=memory["MemTotal"] - memory["MemAvailable"],
            memory_total=memory["MemTotal"],
            disk_used=disk.used,
            disk_total=disk.total,
            disk_io_bps=moved / elapsed if elapsed > 0 else 0.0,
            temperature_c=self._temperature(),
            uptime_s=float(self._read("proc/uptime").split()[0]),
            load1=float(load[0]),
            processes=sum(p.name.isdigit() for p in (self._root / "proc").iterdir()),
            threads=int(load[3].partition("/")[2]),
            services_down=self._services(),
            throttled=self._throttled(),
        )

    def _read(self, name: str) -> str:
        return (self._root / name).read_text(encoding="ascii")

    def _meminfo(self) -> dict[str, int]:
        values = {}
        for line in self._read("proc/meminfo").splitlines():
            name, _, rest = line.partition(":")
            if name in ("MemTotal", "MemAvailable"):
                values[name] = int(rest.split()[0]) * 1024
        return values

    def _temperature(self) -> float | None:
        cpu: list[float] = []
        others: list[float] = []
        for zone in (self._root / "sys/class/thermal").glob("thermal_zone*"):
            try:
                kind = (zone / "type").read_text(encoding="ascii").strip()
                value = int((zone / "temp").read_text(encoding="ascii")) / 1000
            except (OSError, ValueError):
                continue
            if -50 <= value <= 150:  # Sensores desligados relatam valores absurdos.
                (cpu if kind in CPU_ZONES else others).append(value)
        found = cpu or others
        return max(found) if found else None

    def _services(self) -> list[str]:
        output = self._run(
            [
                "systemctl",
                "--user",
                "show",
                "neoson-*.service",
                "-p",
                "Id,Type,ActiveState,UnitFileState,ConditionResult",
            ]
        )
        return parse_services(output) if output else []

    def _throttled(self) -> int | None:
        output = self._run(["vcgencmd", "get_throttled"])
        try:
            return parse_throttled(output) if output else None
        except ValueError:
            return None
