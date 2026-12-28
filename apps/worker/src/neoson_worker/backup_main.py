"""Comando `neoson-backup`: cópia do banco, do vault, dos documentos e da mídia."""

import argparse
import sys
import tarfile
import tempfile
from collections.abc import Sequence
from pathlib import Path

from neoson_core.infrastructure import backup
from neoson_core.infrastructure.config import ConfigError, load_settings
from neoson_worker.backup_pull import pull, pull_stream


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="neoson-backup",
        description="Backup e restauração dos dados do NeoSon.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="cria um backup novo")
    create.add_argument("--dest", type=Path, help="padrão: NEOSON_BACKUP_PATH")
    create.add_argument("--keep", type=_positive, help=KEEP_HELP)
    fetch = commands.add_parser("pull", help="busca o backup mais novo da Pi por SSH")
    fetch.add_argument("--remote", required=True, help="host ou alias do SSH")
    fetch.add_argument("--remote-dir", help="pasta de backups na Pi (sem --stream)")
    fetch.add_argument(
        "--stream",
        action="store_true",
        help="recebe o backup gerado na hora pela Pi (`export`, comando da chave SSH)",
    )
    fetch.add_argument("--dest", type=Path, help="padrão: NEOSON_BACKUP_PATH")
    fetch.add_argument("--keep", type=_positive, help=KEEP_HELP)
    fetch.add_argument(
        "--vault", type=Path, help="espelho do vault (pasta nova ou espelho anterior)"
    )
    commands.add_parser(
        "export",
        help="gera um backup temporário e o envia como tar pelo stdout; nada fica aqui",
    )
    check = commands.add_parser("verify", help="confere um backup")
    check.add_argument("path", type=Path)
    restore = commands.add_parser(
        "restore", help="restaura um backup (pare o gateway e o worker antes)"
    )
    restore.add_argument("path", type=Path)
    restore.add_argument(
        "--force",
        action="store_true",
        help="se já houver dados, guarda-os de lado (renomeia) e restaura",
    )
    args = parser.parse_args(argv)
    if args.command == "pull" and not (args.stream or args.remote_dir):
        parser.error("pull exige --remote-dir ou --stream")

    try:
        settings = load_settings()
    except ConfigError as error:
        raise SystemExit(str(error)) from None

    try:
        if args.command == "create":
            info = backup.create(
                settings.db_path,
                settings.vault_path,
                args.dest or settings.backup_path,
                settings.documents_path,
                settings.media_path,
            )
            print(f"Backup criado em {info.path}")
            _describe(info)
            _prune(info.path, args.keep)
        elif args.command == "export":
            _export(
                settings.db_path,
                settings.vault_path,
                settings.documents_path,
                settings.media_path,
            )
        elif args.command == "pull":
            destination = args.dest or settings.backup_path
            info = (
                pull_stream(args.remote, destination)
                if args.stream
                else pull(args.remote, args.remote_dir, destination)
            )
            print(f"Backup da Pi conferido em {info.path}")
            _describe(info)
            if args.vault:
                backup.mirror_vault(info.path, args.vault)
                print(f"Vault espelhado em {args.vault}")
            _prune(info.path, args.keep)
        elif args.command == "verify":
            _describe(backup.verify(args.path))
            print("Backup íntegro.")
        else:
            kept = backup.restore(
                args.path,
                settings.db_path,
                settings.vault_path,
                force=args.force,
                documents_path=settings.documents_path,
                media_path=settings.media_path,
            )
            for path in kept:
                print(f"Guardado de lado: {path}")
            print(f"Restaurado de {args.path}")
    except (backup.BackupError, OSError) as error:
        print(f"Erro: {error}", file=sys.stderr)
        return 1
    return 0


KEEP_HELP = "depois do sucesso, mantém este e os N-1 outros mais novos"


def _export(db: Path, vault: Path, documents: Path, media: Path) -> None:
    """Backup consistente numa pasta temporária, enviado e apagado: nada fica no disco.

    O stdout é o próprio tar; mensagens vão para o stderr.
    """
    with tempfile.TemporaryDirectory(prefix=".exportacao-", dir=db.parent) as folder:
        info = backup.create(db, vault, Path(folder), documents, media)
        with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as archive:
            archive.add(info.path, arcname=info.path.name)
        print(f"Backup enviado: {info.path.name}", file=sys.stderr)


def _positive(value: str) -> int:
    if not value.isdigit() or int(value) < 1:
        raise argparse.ArgumentTypeError("use um inteiro maior que zero")
    return int(value)


def _prune(current: Path, keep: int | None) -> None:
    if keep:
        for path in backup.prune(current.parent, keep, current):
            print(f"Backup antigo apagado: {path.name}")


def _describe(info: backup.BackupInfo) -> None:
    counts = ", ".join(f"{table}={count}" for table, count in info.counts.items())
    print(
        f"  criado em {info.created_at:%Y-%m-%d %H:%M} UTC"
        f" | esquema v{info.schema_version} | {counts}"
        f" | vault: {info.vault_files} arquivo(s)"
        f" | documentos: {info.document_files} original(is)"
        f" | fotos e mídias: {info.media_files} arquivo(s)"
    )


if __name__ == "__main__":
    raise SystemExit(main())
