"""Comando `neoson-backup`: cria, verifica e restaura banco, vault e documentos."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from neoson_core.infrastructure import backup
from neoson_core.infrastructure.config import ConfigError, load_settings
from neoson_worker.backup_pull import pull


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="neoson-backup",
        description="Backup e restauração do SQLite e do vault do NeoSon.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="cria um backup novo")
    create.add_argument("--dest", type=Path, help="padrão: NEOSON_BACKUP_PATH")
    create.add_argument("--keep", type=_positive, help=KEEP_HELP)
    fetch = commands.add_parser("pull", help="busca o backup mais novo da Pi por SSH")
    fetch.add_argument("--remote", required=True, help="host ou alias do SSH")
    fetch.add_argument("--remote-dir", required=True, help="pasta de backups na Pi")
    fetch.add_argument("--dest", type=Path, help="padrão: NEOSON_BACKUP_PATH")
    fetch.add_argument("--keep", type=_positive, help=KEEP_HELP)
    fetch.add_argument(
        "--vault", type=Path, help="espelho do vault (pasta nova ou espelho anterior)"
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
            )
            print(f"Backup criado em {info.path}")
            _describe(info)
            _prune(info.path, args.keep)
        elif args.command == "pull":
            destination = args.dest or settings.backup_path
            info = pull(args.remote, args.remote_dir, destination)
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
            )
            for path in kept:
                print(f"Guardado de lado: {path}")
            print(f"Restaurado de {args.path}")
    except (backup.BackupError, OSError) as error:
        print(f"Erro: {error}", file=sys.stderr)
        return 1
    return 0


KEEP_HELP = "depois do sucesso, mantém este e os N-1 outros mais novos"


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
    )


if __name__ == "__main__":
    raise SystemExit(main())
