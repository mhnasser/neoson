from pathlib import Path

import pytest
from pydantic import ValidationError

from neoson_worker.system_stats import (
    Stats,
    StatsReader,
    alerts,
    parse_services,
    parse_throttled,
)

STAT = (
    "cpu  200 0 0 200 0 0 0 0 0 0\n"
    "cpu0 100 0 0 100 0 0 0 0 0 0\n"
    "cpu1 100 0 0 100 0 0 0 0 0 0\n"
    "intr 1 2 3\n"
)
STAT_LATER = (
    "cpu  300 0 0 300 0 0 0 0 0 0\n"
    "cpu0 150 0 0 150 0 0 0 0 0 0\n"
    "cpu1 100 0 0 200 0 0 0 0 0 0\n"
)
DISK = (
    "   8       0 sda 5 0 99 0 5 0 99 0 0 0 0\n"
    " 179       2 mmcblk0p2 10 0 1000 0 10 0 1000 0 0 0 0\n"
)
DISK_LATER = (
    "   8       0 sda 5 0 999 0 5 0 999 0 0 0 0\n"
    " 179       2 mmcblk0p2 10 0 2024 0 10 0 2024 0 0 0 0\n"
)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def fake_root(tmp_path: Path, zones: dict[str, str] | None = None) -> Path:
    proc = tmp_path / "proc"
    proc.mkdir(parents=True)
    (proc / "stat").write_text(STAT)
    (proc / "meminfo").write_text("MemTotal: 8000 kB\nMemAvailable: 6000 kB\n")
    (proc / "uptime").write_text("106320.55 400000.00\n")
    (proc / "loadavg").write_text("0.90 0.5 0.4 3/412 999\n")
    (proc / "diskstats").write_text(DISK)
    (proc / "123").mkdir()
    (proc / "456").mkdir()
    (proc / "self").mkdir()
    zones = {"cpu-thermal": "52000"} if zones is None else zones
    for number, (kind, temp) in enumerate(zones.items()):
        zone = tmp_path / f"sys/class/thermal/thermal_zone{number}"
        zone.mkdir(parents=True)
        (zone / "type").write_text(kind + "\n")
        (zone / "temp").write_text(temp + "\n")
    return tmp_path


def reader(
    root: Path, clock: Clock | None = None, outputs: dict[str, str | None] | None = None
) -> StatsReader:
    answers = outputs or {}

    def run(command: list[str]) -> str | None:
        return answers.get(command[0])

    return StatsReader(
        root=root, disk=root, root_dev=(179, 2), run=run, clock=clock or Clock()
    )


def test_cpu_per_core_from_two_samples(tmp_path: Path) -> None:
    root = fake_root(tmp_path)
    stats = reader(root)
    (root / "proc/stat").write_text(STAT_LATER)
    assert stats.sample().cpu == [50.0, 0.0]


def test_memory_and_disk_in_bytes(tmp_path: Path) -> None:
    sample = reader(fake_root(tmp_path)).sample()
    assert sample.memory_used == 2_048_000
    assert sample.memory_total == 8_192_000
    assert 0 < sample.disk_used <= sample.disk_total


def test_disk_io_rate_from_root_device(tmp_path: Path) -> None:
    root, clock = fake_root(tmp_path), Clock()
    stats = reader(root, clock)
    (root / "proc/diskstats").write_text(DISK_LATER)
    clock.now += 2
    assert stats.sample().disk_io_bps == 524288.0


def test_processes_threads_load_uptime(tmp_path: Path) -> None:
    sample = reader(fake_root(tmp_path)).sample()
    assert (sample.load1, sample.threads, sample.processes) == (0.9, 412, 2)
    assert sample.uptime_s == 106320.55


def test_temperature_prefers_cpu_zone_over_hotter_sensors(tmp_path: Path) -> None:
    root = fake_root(tmp_path, {"iwlwifi_1": "52000", "x86_pkg_temp": "44000"})
    assert reader(root).sample().temperature_c == 44.0


def test_temperature_is_hottest_zone_without_a_cpu_zone(tmp_path: Path) -> None:
    root = fake_root(tmp_path, {"acpitz": "52000", "SEN1": "61000"})
    assert reader(root).sample().temperature_c == 61.0


def test_temperature_skips_unreadable_zones(tmp_path: Path) -> None:
    root = fake_root(tmp_path, {"cpu-thermal": "erro", "acpitz": "40000"})
    assert reader(root).sample().temperature_c == 40.0
    assert reader(fake_root(tmp_path / "vazio", {})).sample().temperature_c is None


def test_throttled_parse_and_missing_command_is_none(tmp_path: Path) -> None:
    assert parse_throttled("throttled=0x50000\n") == 0x50000
    root = fake_root(tmp_path)
    assert reader(root).sample().throttled is None
    found = reader(root, outputs={"vcgencmd": "throttled=0x0\n"}).sample()
    assert found.throttled == 0


SHOW = """Type=simple
Id=neoson-gateway.service
ActiveState=active
UnitFileState=enabled
ConditionResult=yes

Id=neoson-worker.service
Type=simple
ActiveState=inactive
UnitFileState=enabled
ConditionResult=yes

Id=neoson-backup-pull.service
Type=oneshot
ActiveState=inactive
UnitFileState=static
ConditionResult=yes

Id=neoson-backup.service
Type=oneshot
ActiveState=failed
UnitFileState=static
ConditionResult=yes

Id=neoson-chest.service
Type=simple
ActiveState=inactive
UnitFileState=enabled
ConditionResult=no

Id=neoson-robot.service
Type=simple
ActiveState=inactive
UnitFileState=disabled
ConditionResult=yes
"""


def test_services_ignore_condition_failed_and_oneshot(tmp_path: Path) -> None:
    assert parse_services(SHOW) == ["neoson-worker", "neoson-backup"]
    sample = reader(fake_root(tmp_path), outputs={"systemctl": SHOW}).sample()
    assert sample.services_down == ["neoson-worker", "neoson-backup"]


def make(**changes: object) -> Stats:
    values: dict[str, object] = {
        "cpu": [10.0, 20.0],
        "memory_used": 1,
        "memory_total": 2,
        "disk_used": 10,
        "disk_total": 100,
        "disk_io_bps": 0.0,
        "temperature_c": 50.0,
        "uptime_s": 60.0,
        "load1": 0.1,
        "processes": 10,
        "threads": 20,
        "services_down": [],
        "throttled": None,
    }
    values.update(changes)
    return Stats.model_validate(values)


def test_alerts() -> None:
    assert alerts(make(), hot_c=75) == []
    assert alerts(make(temperature_c=76.0), hot_c=75) == ["Temperatura alta: 76 °C"]
    assert alerts(make(temperature_c=80.0), hot_c=85) == []
    assert alerts(make(disk_used=92), hot_c=75) == ["Disco quase cheio: 92%"]
    assert alerts(make(throttled=0x50000), hot_c=75) == [
        "Subtensão ou limitação detectada"
    ]
    assert alerts(make(services_down=["neoson-worker"]), hot_c=75) == [
        "Serviço parado: neoson-worker"
    ]


def test_stats_accepts_many_cores() -> None:
    assert len(make(cpu=[1.0] * 256).cpu) == 256
    with pytest.raises(ValidationError):
        make(cpu=[1.0] * 257)


@pytest.mark.parametrize(
    "changes",
    [
        {"cpu": [101.0]},
        {"cpu": []},
        {"memory_used": 3},
        {"disk_used": 101},
        {"services_down": ["rm -rf"]},
        {"extra": 1},
    ],
)
def test_stats_rejects_bad_values(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        make(**changes)
