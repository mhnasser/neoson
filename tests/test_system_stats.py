import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from neoson_worker.system_stats import (
    LOG_LIMIT,
    Service,
    Stats,
    StatsReader,
    alerts,
    parse_journal,
    parse_services,
    parse_throttled,
    parse_wireless,
    read_logs,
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


def fake_root(tmp_path: Path, zones: dict[str, str] | None = None) -> Path:
    proc = tmp_path / "proc"
    proc.mkdir(parents=True)
    (proc / "stat").write_text(STAT)
    (proc / "meminfo").write_text(
        "MemTotal: 8000 kB\nMemAvailable: 6000 kB\n"
        "SwapTotal: 2000 kB\nSwapFree: 1500 kB\n"
    )
    (proc / "uptime").write_text("106320.55 400000.00\n")
    (proc / "loadavg").write_text("0.90 0.5 0.4 3/412 999\n")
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


def reader(root: Path, outputs: dict[str, str | None] | None = None) -> StatsReader:
    answers = outputs or {}

    def run(command: list[str]) -> str | None:
        return answers.get(command[0])

    return StatsReader(root=root, disk=root, run=run)


def test_cpu_per_core_from_two_samples(tmp_path: Path) -> None:
    root = fake_root(tmp_path)
    stats = reader(root)
    (root / "proc/stat").write_text(STAT_LATER)
    assert stats.sample().cpu == [50.0, 0.0]


def test_memory_swap_and_disk_in_bytes(tmp_path: Path) -> None:
    root = fake_root(tmp_path)
    sample = reader(root).sample()
    assert sample.memory_used == 2_048_000
    assert sample.memory_total == 8_192_000
    assert (sample.swap_used, sample.swap_total) == (512_000, 2_048_000)
    assert 0 < sample.disk_used <= sample.disk_total
    (root / "proc/meminfo").write_text("MemTotal: 8000 kB\nMemAvailable: 6000 kB\n")
    assert (reader(root).sample().swap_total, reader(root).sample().swap_used) == (0, 0)


def write_files(folder: Path, values: dict[str, str]) -> None:
    folder.mkdir(parents=True)
    for name, value in values.items():
        (folder / name).write_text(value + "\n")


def test_cpu_frequency_is_core_average_and_highest_max(tmp_path: Path) -> None:
    root = fake_root(tmp_path)
    for core, current in (("cpu0", "1500000"), ("cpu1", "2100000")):
        write_files(
            root / f"sys/devices/system/cpu/{core}/cpufreq",
            {"scaling_cur_freq": current, "cpuinfo_max_freq": "2400000"},
        )
    sample = reader(root).sample()
    assert (sample.cpu_mhz, sample.cpu_max_mhz) == (1800.0, 2400.0)


def test_no_cpufreq_means_no_frequency(tmp_path: Path) -> None:
    sample = reader(fake_root(tmp_path)).sample()
    assert (sample.cpu_mhz, sample.cpu_max_mhz) == (None, None)


def test_processes_threads_load_uptime(tmp_path: Path) -> None:
    sample = reader(fake_root(tmp_path)).sample()
    assert (sample.load1, sample.load5, sample.load15) == (0.9, 0.5, 0.4)
    assert (sample.threads, sample.processes) == (412, 2)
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


WIRELESS = (
    "Inter-| sta-|   Quality        |   Discarded packets   | Missed | WE\n"
    " face | tus | link level noise |  nwid  crypt   frag  | beacon | 22\n"
    " wlan0: 0000   70.  -36.  -256        0      0      0      7      0        0\n"
)


def test_wifi_signal_from_proc_net_wireless(tmp_path: Path) -> None:
    assert parse_wireless(WIRELESS) == -36.0
    assert parse_wireless(WIRELESS.split(" wlan0")[0]) is None  # cabo: sem interface
    root = fake_root(tmp_path)
    assert reader(root).sample().wifi_dbm is None
    (root / "proc/net").mkdir()
    (root / "proc/net/wireless").write_text(WIRELESS)
    assert reader(root).sample().wifi_dbm == -36.0


SHOW = """Type=simple
Id=neoson-gateway.service
ActiveState=active
UnitFileState=enabled
ConditionResult=yes
StateChangeTimestamp=@1797801455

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
    services = parse_services(SHOW)
    assert [s.name for s in services if s.down] == ["neoson-worker", "neoson-backup"]
    assert [s.name for s in services] == [
        "neoson-gateway",
        "neoson-worker",
        "neoson-backup-pull",
        "neoson-backup",
        "neoson-chest",
        "neoson-robot",
    ]
    gateway = services[0]
    assert (gateway.state, gateway.since) == ("active", 1797801455)
    assert not gateway.oneshot
    assert services[1].since is None and services[3].oneshot
    seen: list[list[str]] = []

    def run(command: list[str]) -> str | None:
        seen.append(command)
        return SHOW if command[0] == "systemctl" else None

    root = fake_root(tmp_path)
    assert StatsReader(root=root, disk=root, run=run).sample().services == services
    assert "--all" in seen[0]  # sem ele, um serviço habilitado e parado some da lista


WHATSAPP = "neoson-whatsapp.service"


def journal(*entries: dict[str, object]) -> str:
    return "\n".join(json.dumps(entry) for entry in entries)


def entry(
    message: object, unit: str = "neoson-gateway.service", **extra: object
) -> dict[str, object]:
    return {
        "__REALTIME_TIMESTAMP": "1797945961235172",
        "PRIORITY": "6",
        "_SYSTEMD_USER_UNIT": unit,
        "MESSAGE": message,
        **extra,
    }


def test_journal_keeps_only_warnings_and_errors_newest_first() -> None:
    lines = parse_journal(
        journal(
            entry("2026-12-20 17:23:41,304 WARNING neoson_core.engine.loop run 2"),
            entry('2026-12-22 10:37:49,668 INFO uvicorn.access "GET /ready"'),
            entry("2026-12-22 10:40:00,001 ERROR neoson_gateway.voice Voz falhou"),
            entry("Traceback (most recent call last):"),
            entry(
                "neoson-whatsapp.service: Failed with result 'exit-code'.",
                unit="init.scope",
                USER_UNIT="neoson-whatsapp.service",
                PRIORITY="4",
            ),
            entry('{"component":"whatsapp","event":"connected"}', WHATSAPP),
            entry(
                '{"component":"whatsapp","event":"disconnected","reason":428}',
                WHATSAPP,
            ),
            entry(
                '{"level":"ERROR","logger":"neoson_worker.worker","message":"falhou"}',
                "neoson-worker.service",
            ),
            entry("Started neoson-gateway.service.", unit="init.scope", PRIORITY="6"),
        )
    )
    assert [(line.unit, line.level, line.message, line.failed) for line in lines] == [
        ("neoson-worker", "error", "neoson_worker.worker falhou", False),
        ("neoson-whatsapp", "warning", "disconnected (motivo 428)", False),
        (
            "neoson-whatsapp",
            "error",
            "neoson-whatsapp.service: Failed with result 'exit-code'.",
            True,
        ),
        ("neoson-gateway", "error", "neoson_gateway.voice Voz falhou", False),
        ("neoson-gateway", "warning", "neoson_core.engine.loop run 2", False),
    ]
    assert lines[0].time == 1797945961.235172


def test_journal_hides_secrets_and_long_numbers_and_skips_junk() -> None:
    lines = parse_journal(
        journal(
            entry("2026-12-22 10:00:00,000 WARNING x pedido token=abc123xyz"),
            entry("2026-12-22 10:00:00,000 WARNING x contato 5511987654321 sem resposta"),
            entry([104, 105]),  # bytes fora do UTF-8 viram lista
            entry("sem data", PRIORITY="x"),
            {"MESSAGE": "sem hora"},
        )
        + "\nnão é json"
    )
    assert [line.message for line in lines] == [
        "x contato … sem resposta",
        "x pedido [redigido]",
    ]


def test_journal_keeps_the_newest_lines_up_to_the_limit() -> None:
    many = [
        entry(f"2026-12-22 10:00:00,000 WARNING x aviso {n}")
        for n in range(LOG_LIMIT + 5)
    ]
    lines = parse_journal(journal(*many))
    assert len(lines) == LOG_LIMIT
    assert lines[0].message == f"x aviso {LOG_LIMIT + 4}"


def test_read_logs_asks_journalctl_for_the_neoson_units_of_the_last_day() -> None:
    seen: list[list[str]] = []

    def run(command: list[str]) -> str | None:
        seen.append(command)
        return None

    assert read_logs(run) == []
    assert seen[0][:3] == ["journalctl", "--user", "--unit=neoson-*"]
    assert "--since=-24h" in seen[0] and "--output=json" in seen[0]


def make(**changes: object) -> Stats:
    values: dict[str, object] = {
        "cpu": [10.0, 20.0],
        "memory_used": 1,
        "memory_total": 2,
        "disk_used": 10,
        "disk_total": 100,
        "cpu_mhz": None,
        "cpu_max_mhz": None,
        "temperature_c": 50.0,
        "uptime_s": 60.0,
        "load1": 0.1,
        "load5": 0.1,
        "load15": 0.1,
        "swap_used": 0,
        "swap_total": 0,
        "wifi_dbm": None,
        "processes": 10,
        "threads": 20,
        "services": [],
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
    worker = Service(
        name="neoson-worker", state="failed", since=None, oneshot=False, down=True
    )
    running = worker.model_copy(update={"name": "neoson-gateway", "down": False})
    assert alerts(make(services=[worker, running]), hot_c=75) == [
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
        {"swap_used": 1},
        {
            "services": [
                {
                    "name": "rm -rf",
                    "state": "active",
                    "since": None,
                    "oneshot": False,
                    "down": False,
                }
            ]
        },
        {"extra": 1},
    ],
)
def test_stats_rejects_bad_values(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        make(**changes)
