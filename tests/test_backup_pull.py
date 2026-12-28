import os
import shutil
import sys
from functools import partial
from pathlib import Path

import pytest
from test_backup import seed

from infra import install
from neoson_core.infrastructure import backup
from neoson_worker import backup_main
from neoson_worker.backup_pull import pull, pull_stream

REMOTE_DIR = "/srv/neoson/backups"
# Emula `ssh <opções> host -- ls|tar` com uma pasta local no papel da Pi.
FAKE_SSH = """
import os, sys, tarfile
args = sys.argv[1:]
with open(os.environ["FAKE_SSH_LOG"], "a", encoding="utf-8") as log:
    log.write(" ".join(args) + "\\n")
if os.environ.get("FAKE_SSH_DOWN"):
    sys.exit(255)
command = args[args.index("--") + 1 :]
root = os.environ["FAKE_SSH_ROOT"]
if command[0] == "ls":
    print("\\n".join(sorted(os.listdir(root))))
else:
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as archive:
        archive.add(os.path.join(root, command[-1]), arcname=command[-1])
"""


class Pi:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.dir = root / "pi-backups"
        self.log = root / "ssh.log"
        script = root / "fake_ssh.py"
        script.write_text(FAKE_SSH, encoding="utf-8")
        self.ssh = (sys.executable, str(script))
        db, vault = root / "pi" / "neoson.db", root / "pi" / "vault"
        seed(db, vault)
        first = backup.create(db, vault, self.dir).path
        # Datas antigas: qualquer backup criado agora pelo relógio real é o mais novo.
        self.names = [f"neoson-backup-2020120{day}-033000" for day in (1, 2, 3)]
        for name in self.names:
            shutil.copytree(first, self.dir / name)
        shutil.rmtree(first)
        (self.dir / "notas").mkdir()
        monkeypatch.setenv("FAKE_SSH_LOG", str(self.log))
        monkeypatch.setenv("FAKE_SSH_ROOT", str(self.dir))

    def calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines()


@pytest.fixture
def pi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Pi:
    return Pi(tmp_path, monkeypatch)


def test_pull_adopts_only_the_newest_verified_backup(pi: Pi, tmp_path: Path) -> None:
    local = tmp_path / "pc"
    info = pull("neoson-pi.local", REMOTE_DIR, local, ssh=pi.ssh)
    assert info.path == local / pi.names[-1] and info.counts["messages"] == 2
    assert sorted(path.name for path in local.iterdir()) == [pi.names[-1]]
    listing, copy = pi.calls()
    assert "BatchMode=yes" in listing and "ConnectTimeout=10" in listing
    assert listing.endswith(f"neoson-pi.local -- ls -1 -- {REMOTE_DIR}")
    assert copy.endswith(f"-- tar -C {REMOTE_DIR} -cf - {pi.names[-1]}")
    # Já adotado: só confere localmente, sem baixar de novo.
    assert pull("neoson-pi.local", REMOTE_DIR, local, ssh=pi.ssh).path == info.path
    assert len(pi.calls()) == 3


@pytest.mark.parametrize("failure", ["down", "tampered", "incomplete"])
def test_pull_never_adopts_a_bad_copy(
    pi: Pi, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    newest = pi.dir / pi.names[-1]
    if failure == "down":
        monkeypatch.setenv("FAKE_SSH_DOWN", "1")
    elif failure == "tampered":
        (newest / "vault" / "Dashboard" / "Home.md").write_text("x", encoding="utf-8")
    else:
        (newest / backup.MANIFEST).unlink()
    local = tmp_path / "pc"
    local.mkdir()
    with pytest.raises(backup.BackupError):
        pull("neoson-pi.local", REMOTE_DIR, local, ssh=pi.ssh)
    assert list(local.iterdir()) == []


@pytest.mark.parametrize(
    ("host", "remote_dir"),
    [
        ("-oProxyCommand=calc", REMOTE_DIR),
        ("neoson-pi.local", "/srv/b; rm -rf ~"),
        ("neoson-pi.local", "/srv/../etc"),
        ("neoson-pi.local", "srv/backups"),
    ],
)
def test_unsafe_host_or_folder_is_refused_before_ssh(
    pi: Pi, tmp_path: Path, host: str, remote_dir: str
) -> None:
    with pytest.raises(backup.BackupError):
        pull(host, remote_dir, tmp_path / "pc", ssh=pi.ssh)
    assert not pi.log.exists()


def test_retention_never_deletes_the_backup_just_made(pi: Pi) -> None:
    # Pi sem RTC: o backup novo pode nascer com nome "mais antigo" que os outros.
    late = pi.dir / "neoson-backup-20190101-000000"
    shutil.copytree(pi.dir / pi.names[0], late)
    removed = backup.prune(pi.dir, 2, late)
    assert sorted(p.name for p in removed) == pi.names[:2]
    assert sorted(p.name for p in pi.dir.iterdir()) == [
        late.name,
        pi.names[-1],
        "notas",
    ]
    assert backup.prune(pi.dir, 1, late) == [pi.dir / pi.names[-1]]
    with pytest.raises(ValueError):
        backup.prune(pi.dir, 0, late)


def test_vault_mirror_is_checked_before_swap_and_keeps_obsidian(
    tmp_path: Path,
) -> None:
    db, vault = tmp_path / "pi" / "neoson.db", tmp_path / "pi" / "vault"
    seed(db, vault)
    mirror = tmp_path / "espelho"
    backup.mirror_vault(backup.create(db, vault, tmp_path / "b1").path, mirror)
    assert (mirror / "Dashboard" / "Home.md").read_text(encoding="utf-8") == "# Home\n"
    assert (mirror / backup.MIRROR_MARKER).is_file()
    (mirror / ".obsidian").mkdir()
    (mirror / ".obsidian" / "app.json").write_text("{}", encoding="utf-8")
    (mirror / "velha.md").write_text("some", encoding="utf-8")

    (vault / "Dashboard" / "Home.md").write_text("# Nova\n", encoding="utf-8")
    second = backup.create(db, vault, tmp_path / "b2").path
    backup.mirror_vault(second, mirror)
    assert (mirror / "Dashboard" / "Home.md").read_text(encoding="utf-8") == "# Nova\n"
    assert (mirror / ".obsidian" / "app.json").is_file()
    assert not (mirror / "velha.md").exists()

    (second / "vault" / "Dashboard" / "Home.md").write_text("x", encoding="utf-8")
    with pytest.raises(backup.BackupError):
        backup.mirror_vault(second, mirror)
    assert (mirror / "Dashboard" / "Home.md").read_text(encoding="utf-8") == "# Nova\n"
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("esp")) == [
        "espelho"
    ]

    own = tmp_path / "meu-vault"
    own.mkdir()
    (own / "nota.md").write_text("minha", encoding="utf-8")
    with pytest.raises(backup.BackupError):
        backup.mirror_vault(second, own)
    assert (own / "nota.md").read_text(encoding="utf-8") == "minha"


def test_command_line_pull_mirror_and_retention(
    pi: Pi,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name in list(os.environ):
        if name.upper().startswith("NEOSON_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(backup_main, "pull", partial(pull, ssh=pi.ssh))
    local = tmp_path / "pc"
    shutil.copytree(pi.dir / pi.names[0], local / pi.names[0])
    (local / "manual").mkdir()
    arguments = ["pull", "--remote", "neoson-pi.local", "--remote-dir", REMOTE_DIR]
    arguments += ["--dest", str(local), "--vault", str(tmp_path / "espelho")]
    assert backup_main.main([*arguments, "--keep", "1"]) == 0
    assert sorted(p.name for p in local.iterdir()) == ["manual", pi.names[-1]]
    assert (tmp_path / "espelho" / "Dashboard" / "Home.md").is_file()
    assert "Backup antigo apagado: " + pi.names[0] in capsys.readouterr().out

    monkeypatch.setenv("FAKE_SSH_DOWN", "1")
    (local / pi.names[-1]).rename(local / "neoson-backup-20201231-000000")
    assert backup_main.main(arguments) == 1
    assert "tenta de novo" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        backup_main.main([*arguments, "--keep", "0"])

    # Na Pi, o timer cria e só então aplica a retenção.
    monkeypatch.setenv("NEOSON_DB_PATH", str(tmp_path / "pi" / "neoson.db"))
    monkeypatch.setenv("NEOSON_VAULT_PATH", str(tmp_path / "pi" / "vault"))
    assert backup_main.main(["create", "--dest", str(pi.dir), "--keep", "2"]) == 0
    kept = sorted(p.name for p in pi.dir.iterdir() if backup.NAME.fullmatch(p.name))
    assert len(kept) == 2 and kept[0] == pi.names[-1]
    assert (pi.dir / "notas").is_dir()


def test_installer_offers_daily_backup_timer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert (
        install.main(
            [
                "--checkout",
                "/srv/neoson",
                "--environment",
                "/srv/private.env",
                "--services",
                "backup",
                "--no-sync",
                "--dry-run",
            ]
        )
        == 0
    )
    text = capsys.readouterr().out
    assert "neoson_worker.backup_main create --keep 7" in text
    assert "neoson-backup.timer" in text and "Persistent=true" in text
    assert "WantedBy=timers.target" in text and not list(tmp_path.iterdir())


# O preenchimento do fim do tar chega depois do conteúdo, como pode acontecer na rede.
LATE_PADDING_SSH = """
import os, sys, tarfile, time
out = sys.stdout.buffer
with tarfile.open(fileobj=out, mode="w|") as archive:
    archive.add(os.environ["FAKE_SSH_BACKUP"], arcname=sys.argv[1])
out.flush()
time.sleep(0.5)
out.write(bytes(1 << 20))
"""


def test_a_whole_copy_is_adopted_even_if_the_tar_padding_arrives_late(
    pi: Pi, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = pi.names[-1]
    monkeypatch.setenv("FAKE_SSH_BACKUP", str(pi.dir / name))
    script = tmp_path / "late_ssh.py"
    script.write_text(LATE_PADDING_SSH, encoding="utf-8")
    ssh = (sys.executable, str(script), name)
    assert pull_stream("neoson-pi.local", tmp_path / "pc", ssh=ssh).path.name == name


# Emula a chave SSH presa ao `export`: o comando enviado é ignorado e a Pi gera o tar.
STREAM_SSH = """
import os, sys
if os.environ.get("FAKE_SSH_DOWN"):
    sys.exit(255)
from neoson_worker import backup_main
sys.exit(backup_main.main(["export"]))
"""


def test_stream_pull_keeps_one_verified_copy_and_nothing_on_the_pi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in list(os.environ):
        if name.upper().startswith("NEOSON_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    pi = tmp_path / "pi"
    seed(pi / "neoson.db", pi / "vault")
    monkeypatch.setenv("NEOSON_DB_PATH", str(pi / "neoson.db"))
    monkeypatch.setenv("NEOSON_VAULT_PATH", str(pi / "vault"))
    monkeypatch.setenv("NEOSON_MEDIA_PATH", str(tmp_path / "media"))
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "a.jpg").write_bytes(b"foto")
    script = tmp_path / "stream_ssh.py"
    script.write_text(STREAM_SSH, encoding="utf-8")
    monkeypatch.setattr(
        backup_main,
        "pull_stream",
        partial(pull_stream, ssh=(sys.executable, str(script))),
    )
    copy = tmp_path / "copia"
    arguments = ["pull", "--stream", "--remote", "neoson-pi-backup"]
    arguments += ["--dest", str(copy), "--keep", "1"]

    assert backup_main.main(arguments) == 0
    assert backup_main.main(arguments) == 0
    (kept,) = list(copy.iterdir())
    assert backup.NAME.fullmatch(kept.name)
    assert backup.verify(kept).media_files == 1
    leftovers = [p.name for p in pi.iterdir() if p.name not in {"neoson.db", "vault"}]
    assert not [n for n in leftovers if n.startswith((".exportacao", "neoson-backup"))]

    monkeypatch.setenv("FAKE_SSH_DOWN", "1")
    assert backup_main.main(arguments) == 1
    assert list(copy.iterdir()) == [kept]  # a cópia anterior continua
    with pytest.raises(SystemExit):
        backup_main.main(["pull", "--remote", "neoson-pi-backup"])


def test_installer_offers_backup_pull(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    arguments = ["--checkout", "/srv/neoson", "--environment", "/srv/private.env"]
    arguments += ["--services", "backup-pull", "--no-sync", "--dry-run"]
    assert install.main(arguments) == 0
    text = capsys.readouterr().out
    assert "backup_main pull --stream --remote neoson-pi-backup --keep 1" in text
    assert "neoson-backup-pull.timer" in text and "Persistent=true" in text
