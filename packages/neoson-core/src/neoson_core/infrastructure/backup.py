"""Backup e restauração do SQLite e do vault (§18, ADR-002).

Cada backup é uma pasta com `neoson.db` (cópia consistente pela API de backup),
`vault/`, opcionalmente `documents/` (originais dos documentos ingeridos) e
`media/` (fotos, figurinhas e outras mídias), e `manifest.json` (hashes, versão do
esquema e contagens). Segredos (`neoson.env`) não entram no backup. Manifestos sem
`documents` ou `media` continuam válidos.
"""

import hashlib
import json
import re
import shutil
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from neoson_core.infrastructure.db import backup as sqlite_backup
from neoson_core.infrastructure.db import integrity_ok, schema_version

MANIFEST = "manifest.json"
DB_FILE = "neoson.db"
VAULT_DIR = "vault"
DOCUMENTS_DIR = "documents"
MEDIA_DIR = "media"
NAME = re.compile(r"neoson-backup-\d{8}-\d{6}")
MIRROR_MARKER = ".neoson-espelho"
COUNTED_TABLES = (
    "sessions",
    "messages",
    "runs",
    "outbox_events",
    "memory_facts",
    "graph_entities",
    "graph_facts",
    "documents",
)


class BackupError(Exception):
    """Backup ausente, incompleto ou alterado."""


@dataclass(frozen=True, slots=True)
class BackupInfo:
    path: Path
    created_at: datetime
    schema_version: int
    counts: Mapping[str, int]
    vault_files: int
    document_files: int = 0
    media_files: int = 0


def create(
    db_path: Path,
    vault_path: Path,
    destination: Path,
    documents_path: Path | None = None,
    media_path: Path | None = None,
) -> BackupInfo:
    """Cria `destination/neoson-backup-AAAAMMDD-HHMMSS` e devolve o resumo."""
    if not db_path.exists():
        raise BackupError(f"Banco não encontrado: {db_path}")
    created = datetime.now(UTC)
    target = destination / f"neoson-backup-{created:%Y%m%d-%H%M%S}"
    if target.exists():
        raise BackupError(f"Já existe um backup em {target}")
    target.mkdir(parents=True)

    sqlite_backup(db_path, target / DB_FILE)
    if vault_path.exists():
        shutil.copytree(vault_path, target / VAULT_DIR, ignore=_ignore_temporary)
    else:
        (target / VAULT_DIR).mkdir()

    manifest: dict[str, object] = {
        "format": 1,
        "created_at": created.isoformat(),
        "schema_version": _schema_version(target / DB_FILE),
        "counts": _counts(target / DB_FILE),
        "database_sha256": _sha256(target / DB_FILE),
        "vault": _vault_hashes(target / VAULT_DIR),
    }
    if documents_path is not None:
        if documents_path.exists():
            shutil.copytree(documents_path, target / DOCUMENTS_DIR)
        else:
            (target / DOCUMENTS_DIR).mkdir()
        manifest["documents"] = _vault_hashes(
            target / DOCUMENTS_DIR, include_temporary=True
        )
    if media_path is not None:
        # Depois do banco: a mídia nunca é apagada, então todo registro tem arquivo.
        # shortcut: cópia inteira a cada backup, trocar por incremental se passar de GB.
        if media_path.exists():
            shutil.copytree(
                media_path,
                target / MEDIA_DIR,
                ignore=shutil.ignore_patterns("*.*.tmp"),  # Escrita em andamento.
            )
        else:
            (target / MEDIA_DIR).mkdir()
        manifest["media"] = _vault_hashes(target / MEDIA_DIR, include_temporary=True)
    (target / MANIFEST).write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return verify(target)


def verify(path: Path) -> BackupInfo:
    """Confere manifesto, integridade do banco e hashes; `BackupError` se falhar."""
    manifest_file = path / MANIFEST
    if not manifest_file.exists():
        raise BackupError(f"Sem {MANIFEST} em {path}")
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    db_file = path / DB_FILE
    if not db_file.exists() or _sha256(db_file) != manifest["database_sha256"]:
        raise BackupError("Banco ausente ou diferente do manifesto.")
    if not integrity_ok(db_file):
        raise BackupError("Banco do backup falhou no integrity_check.")
    if _vault_hashes(path / VAULT_DIR) != manifest["vault"]:
        raise BackupError("Arquivos do vault diferentes do manifesto.")
    documents = manifest.get("documents")
    if (
        documents is not None
        and _vault_hashes(path / DOCUMENTS_DIR, include_temporary=True) != documents
    ):
        raise BackupError("Originais dos documentos diferentes do manifesto.")
    media = manifest.get("media")
    if (
        media is not None
        and _vault_hashes(path / MEDIA_DIR, include_temporary=True) != media
    ):
        raise BackupError("Arquivos de fotos e mídias diferentes do manifesto.")
    return BackupInfo(
        path=path,
        created_at=datetime.fromisoformat(manifest["created_at"]),
        schema_version=manifest["schema_version"],
        counts=manifest["counts"],
        vault_files=len(manifest["vault"]),
        document_files=len(documents or {}),
        media_files=len(media or {}),
    )


def restore(
    path: Path,
    db_path: Path,
    vault_path: Path,
    force: bool = False,
    documents_path: Path | None = None,
    media_path: Path | None = None,
) -> list[Path]:
    """Restaura um backup verificado; devolve o que foi guardado de lado.

    Sem `force`, recusa se já houver banco, vault, documentos ou mídia no destino. Com
    `force`, os atuais são renomeados (`*.antes-da-restauracao-…`), nunca apagados.
    Documentos e mídia só são restaurados quando o backup os tem e o caminho de cada
    um é informado. Pare o gateway e o worker antes.
    """
    info = verify(path)
    manifest = json.loads((path / MANIFEST).read_text(encoding="utf-8"))
    folders = {VAULT_DIR: vault_path}
    if documents_path is not None and "documents" in manifest:
        folders[DOCUMENTS_DIR] = documents_path
    if media_path is not None and "media" in manifest:
        folders[MEDIA_DIR] = media_path
    targets = [db_path, *folders.values()]
    existing = [p for p in targets if p.exists()]
    if existing and not force:
        raise BackupError(
            "Já existem dados no destino: "
            + ", ".join(str(p) for p in existing)
            + ". Use --force para guardá-los de lado e restaurar."
        )
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    if db_path.exists():
        # Traz o conteúdo do WAL para o arquivo principal: com outro nome, o SQLite
        # não emparelharia a cópia guardada com o `-wal` dela.
        connection = sqlite3.connect(db_path)
        try:
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            connection.close()
    kept = []
    for current in [*_db_files(db_path), *targets[1:]]:
        if current.exists():
            aside = current.with_name(f"{current.name}.antes-da-restauracao-{stamp}")
            current.rename(aside)
            kept.append(aside)

    db_path.parent.mkdir(parents=True, exist_ok=True)
    sqlite_backup(path / DB_FILE, db_path)
    for name, folder in folders.items():
        shutil.copytree(path / name, folder)
    if not integrity_ok(db_path) or _schema_version(db_path) != info.schema_version:
        raise BackupError("O banco restaurado não confere com o backup.")
    return kept


def prune(destination: Path, keep: int, current: Path) -> list[Path]:
    """Mantém `current` e os `keep - 1` outros mais novos do padrão; apaga o resto."""
    if keep < 1:
        raise ValueError("Mantenha ao menos um backup.")
    # `current` fica fora da conta: a Pi sem RTC pode criá-lo com relógio atrasado.
    backups = sorted(
        path
        for path in destination.iterdir()
        if path.is_dir() and NAME.fullmatch(path.name) and path != current
    )
    old = backups[: max(len(backups) - (keep - 1), 0)]
    for path in old:
        shutil.rmtree(path)
    return old


def mirror_vault(backup_dir: Path, mirror: Path) -> None:
    """Troca o espelho pelo vault de um backup verificado, conferido antes da troca."""
    manifest = json.loads((backup_dir / MANIFEST).read_text(encoding="utf-8"))
    incoming, previous = (
        mirror.with_name(f"{mirror.name}.{suffix}")
        for suffix in ("entrada", "anterior")
    )
    for path in (mirror, incoming, previous):
        if path.exists() and not (path / MIRROR_MARKER).is_file():
            raise BackupError(f"{path} existe e não é um espelho do NeoSon.")
    for path in (incoming, previous):
        if path.exists():
            shutil.rmtree(path)
    incoming.mkdir(parents=True)
    (incoming / MIRROR_MARKER).write_text(
        "Cópia do vault da Pi, substituída a cada exportação; não edite aqui.\n",
        encoding="utf-8",
    )
    shutil.copytree(backup_dir / VAULT_DIR, incoming, dirs_exist_ok=True)
    copied = _vault_hashes(incoming)
    copied.pop(MIRROR_MARKER, None)
    if copied != manifest["vault"]:
        shutil.rmtree(incoming)
        raise BackupError("A cópia do vault não confere com o manifesto.")
    if (mirror / ".obsidian").is_dir():  # Configuração do Obsidian é do PC.
        shutil.copytree(
            mirror / ".obsidian", incoming / ".obsidian", dirs_exist_ok=True
        )
    if mirror.exists():
        mirror.rename(previous)
    try:
        incoming.rename(mirror)
    except OSError:
        if previous.exists():
            previous.rename(mirror)
        raise
    if previous.exists():
        shutil.rmtree(previous)


def _db_files(db_path: Path) -> list[Path]:
    return [db_path, *(db_path.with_name(db_path.name + s) for s in ("-wal", "-shm"))]


def _schema_version(db_file: Path) -> int:
    connection = sqlite3.connect(db_file)
    try:
        return schema_version(connection)
    finally:
        connection.close()


def _counts(db_file: Path) -> dict[str, int]:
    connection = sqlite3.connect(db_file)
    try:
        existing = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        return {
            table: int(
                connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            )
            for table in COUNTED_TABLES
            if table in existing
        }
    finally:
        connection.close()


def _vault_hashes(root: Path, *, include_temporary: bool = False) -> dict[str, str]:
    if not root.exists():
        return {}
    return {
        file.relative_to(root).as_posix(): _sha256(file)
        for file in sorted(root.rglob("*"))
        if file.is_file() and (include_temporary or not file.name.endswith(".tmp"))
    }


def _sha256(file: Path) -> str:
    digest = hashlib.sha256()
    with file.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ignore_temporary(directory: str, names: list[str]) -> set[str]:
    return {name for name in names if name.endswith(".tmp")}
