"""Leituras da Pi para o painel do sistema: /proc, /sys, statvfs, systemctl, journal."""

import json
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from neoson_core.infrastructure.logs import redact

SERVICE = re.compile(r"neoson-[a-z0-9-]{1,40}")
# Zonas da CPU (Intel, Pi): em máquinas Intel o chip do Wi-Fi pode ser o mais quente.
CPU_ZONES = {"x86_pkg_temp", "cpu-thermal", "TCPU"}
Bytes = Annotated[int, Field(ge=0, le=2**50)]
Count = Annotated[int, Field(ge=0, le=10**7)]
Load = Annotated[float, Field(ge=0, le=1e4)]
LOG_LIMIT = 100
# Linha do formato `text` dos logs do NeoSon: data, hora, nível, logger e mensagem.
PY_LOG = re.compile(r"\S+ \S+ (WARNING|ERROR|CRITICAL) (.+)", re.DOTALL)
# O painel abre sem senha no Wi-Fi: números longos (telefones, IDs) não saem do journal.
LONG_NUMBER = re.compile(r"\d{8,}")


class Service(BaseModel):
    """Uma unidade `neoson-*`; `since` é a última troca de estado (Unix)."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(pattern=SERVICE.pattern)]
    state: Annotated[str, Field(max_length=20)]
    since: float | None
    oneshot: bool
    down: bool


class Stats(BaseModel):
    """O que a Pi mostra no painel."""

    model_config = ConfigDict(extra="forbid")

    cpu: list[Annotated[float, Field(ge=0, le=100)]] = Field(
        min_length=1, max_length=256
    )
    memory_used: Bytes
    memory_total: Bytes
    disk_used: Bytes
    disk_total: Bytes
    cpu_mhz: Annotated[float, Field(ge=0, le=1e5)] | None
    cpu_max_mhz: Annotated[float, Field(ge=0, le=1e5)] | None
    temperature_c: Annotated[float, Field(ge=-50, le=150)] | None
    uptime_s: float = Field(ge=0, le=1e10)
    load1: Load
    load5: Load
    load15: Load
    swap_used: Bytes
    swap_total: Bytes
    wifi_dbm: Annotated[float, Field(ge=-150, le=50)] | None
    processes: Count
    threads: Count
    services: list[Service] = Field(max_length=50)
    throttled: Annotated[int, Field(ge=0, le=2**32)] | None

    @model_validator(mode="after")
    def _used_fits_total(self) -> Self:
        if (
            self.memory_used > self.memory_total
            or self.disk_used > self.disk_total
            or self.swap_used > self.swap_total
        ):
            raise ValueError("Uso maior que o total.")
        return self


@dataclass(frozen=True)
class LogLine:
    time: float  # Unix
    unit: str
    level: str  # "error" ou "warning"
    message: str
    failed: bool  # o systemd deu a unidade como falha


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


def parse_services(show_output: str) -> list[Service]:
    """Serviços `neoson-*`; `down` quando falharam ou estão habilitados e parados."""
    services = []
    for block in show_output.strip().split("\n\n"):
        unit = dict(line.partition("=")[::2] for line in block.splitlines())
        name = unit.get("Id", "").removesuffix(".service")
        state = unit.get("ActiveState", "")
        oneshot = unit.get("Type") == "oneshot"  # backup: parado entre execuções
        stopped = (
            state == "inactive"
            and unit.get("UnitFileState") == "enabled"
            and not oneshot
            and unit.get("ConditionResult") != "no"  # ex.: display do peito sem LCD
        )
        since = unit.get("StateChangeTimestamp", "").removeprefix("@")
        if SERVICE.fullmatch(name):
            services.append(
                Service(
                    name=name,
                    state=state[:20],
                    since=float(since) if since.isdigit() else None,
                    oneshot=oneshot,
                    down=state == "failed" or stopped,
                )
            )
    return services


def parse_wireless(text: str) -> float | None:
    """Sinal em dBm da primeira interface de /proc/net/wireless."""
    for line in text.splitlines()[2:]:
        fields = line.split()
        try:
            return float(fields[3].rstrip("."))
        except (IndexError, ValueError):
            continue
    return None


def _log_level(message: str, priority: int) -> tuple[str, str] | None:
    """Nível e texto de um aviso ou erro; `None` para o que é rotina."""
    if match := PY_LOG.fullmatch(message):
        return ("warning" if match[1] == "WARNING" else "error"), match[2]
    if message.startswith("{"):
        try:
            data = json.loads(message)
        except ValueError:
            data = None
        if isinstance(data, dict):
            if data.get("level") in ("WARNING", "ERROR", "CRITICAL"):  # formato json
                level = "warning" if data["level"] == "WARNING" else "error"
                return level, f"{data.get('logger', '')} {data.get('message', '')}"
            event = data.get("event")  # ponte do WhatsApp: só o nome do evento
            event = event.get("event") if isinstance(event, dict) else event
            if isinstance(event, str) and event != "connected":
                reason = data.get("reason")
                extra = f" (motivo {reason})" if isinstance(reason, int) else ""
                return "warning", event + extra
            return None
    if priority <= 3 or "Failed with result" in message:
        return "error", message
    return ("warning", message) if priority == 4 else None


def parse_journal(output: str) -> list[LogLine]:
    """Avisos e erros das unidades `neoson-*` (`journalctl -o json`), novos antes."""
    found = []
    for line in output.splitlines():
        try:
            entry = json.loads(line)
            message = entry["MESSAGE"]
            when = int(entry["__REALTIME_TIMESTAMP"]) / 1e6
            priority = int(entry.get("PRIORITY", 6))
        except (ValueError, KeyError, TypeError):
            continue
        if not isinstance(message, str):  # bytes que não são UTF-8 vêm como lista
            continue
        unit = entry.get("USER_UNIT") or entry.get("_SYSTEMD_USER_UNIT") or ""
        if not (level := _log_level(message.strip(), priority)):
            continue
        text = LONG_NUMBER.sub("…", redact(level[1].strip()))[:300]
        failed = priority <= 4 and "Failed with result" in message
        unit = unit.removesuffix(".service")
        found.append(LogLine(when, unit, level[0], text, failed))
    return found[::-1][:LOG_LIMIT]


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
    found += [f"Serviço parado: {s.name}" for s in stats.services if s.down]
    return found


def run_command(command: list[str]) -> str | None:
    try:
        return subprocess.run(
            command, capture_output=True, text=True, timeout=5, check=True
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def read_logs(run: Callable[[list[str]], str | None] = run_command) -> list[LogLine]:
    """Avisos e erros das últimas 24 h; meio segundo de journal na Pi 5."""
    output = run(
        [
            "journalctl",
            "--user",
            "--unit=neoson-*",
            "--since=-24h",
            "--output=json",
            "--output-fields=MESSAGE,PRIORITY,USER_UNIT,_SYSTEMD_USER_UNIT",
            "--no-pager",
            "--quiet",
        ]
    )
    return parse_journal(output) if output else []


def text_of(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return None


class StatsReader:
    """Lê a máquina a partir de `root` (`/` de verdade; uma pasta nos testes)."""

    def __init__(
        self,
        root: Path = Path("/"),
        disk: Path = Path("/"),
        run: Callable[[list[str]], str | None] = run_command,
    ) -> None:
        self._root, self._disk, self._run = root, disk, run
        self._cores = parse_core_times(self._read("proc/stat"))

    def sample(self) -> Stats:
        """CPU medida desde a amostra anterior; o resto, como está agora."""
        cores = parse_core_times(self._read("proc/stat"))
        cpu = [cpu_percent(a, b) for a, b in zip(self._cores, cores, strict=False)]
        self._cores = cores
        memory = self._meminfo()
        cpu_mhz, cpu_max_mhz = self._frequency()
        disk = shutil.disk_usage(self._disk)
        load = self._read("proc/loadavg").split()
        return Stats(
            cpu=cpu,
            memory_used=memory["MemTotal"] - memory["MemAvailable"],
            memory_total=memory["MemTotal"],
            disk_used=disk.used,
            disk_total=disk.total,
            cpu_mhz=cpu_mhz,
            cpu_max_mhz=cpu_max_mhz,
            temperature_c=self._temperature(),
            uptime_s=float(self._read("proc/uptime").split()[0]),
            load1=float(load[0]),
            load5=float(load[1]),
            load15=float(load[2]),
            swap_used=memory.get("SwapTotal", 0) - memory.get("SwapFree", 0),
            swap_total=memory.get("SwapTotal", 0),
            wifi_dbm=parse_wireless(text_of(self._root / "proc/net/wireless") or ""),
            processes=sum(p.name.isdigit() for p in (self._root / "proc").iterdir()),
            threads=int(load[3].partition("/")[2]),
            services=self._services(),
            throttled=self._throttled(),
        )

    def _read(self, name: str) -> str:
        return (self._root / name).read_text(encoding="ascii")

    def _meminfo(self) -> dict[str, int]:
        values = {}
        for line in self._read("proc/meminfo").splitlines():
            name, _, rest = line.partition(":")
            if name in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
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

    def _frequency(self) -> tuple[float | None, float | None]:
        """Média atual dos núcleos e a maior máxima, em MHz (o /sys dá kHz)."""
        current, highest = [], []
        for policy in (self._root / "sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq"):
            now = text_of(policy / "scaling_cur_freq") or ""
            top = text_of(policy / "cpuinfo_max_freq") or ""
            if now.isdigit() and top.isdigit():
                current.append(int(now) / 1000)
                highest.append(int(top) / 1000)
        if not current:
            return None, None
        return sum(current) / len(current), max(highest)

    def _services(self) -> list[Service]:
        output = self._run(
            [
                "systemctl",
                "--user",
                "show",
                "neoson-*.service",
                "--all",  # sem ele o curinga pula as unidades paradas
                "--timestamp=unix",
                "-p",
                "Id,Type,ActiveState,UnitFileState,ConditionResult,StateChangeTimestamp",
            ]
        )
        return parse_services(output) if output else []

    def _throttled(self) -> int | None:
        output = self._run(["vcgencmd", "get_throttled"])
        try:
            return parse_throttled(output) if output else None
        except ValueError:
            return None
