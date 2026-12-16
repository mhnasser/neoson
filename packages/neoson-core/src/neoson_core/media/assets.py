"""Armazenamento privado de ativos multimídia e suas versões."""

import hashlib
import mimetypes
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from neoson_core.infrastructure.db import connect, migrate, transaction


class MediaRejected(ValueError):
    """Ativo acima do limite ou com metadados inválidos."""


@dataclass(frozen=True, slots=True)
class MediaAsset:
    id: str
    sha256: str
    path: Path
    mime_type: str
    file_name: str
    kind: str
    parent_id: str | None
    run_id: str | None
    source: str
    size_bytes: int
    created_at: str


class MediaAssetStore:
    def __init__(
        self, db_path: Path, root: Path, *, max_bytes: int = 20_000_000
    ) -> None:
        self._db_path = db_path
        self._root = root
        self._max_bytes = max_bytes
        self._root.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            migrate(connection)

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    def save(
        self,
        data: bytes,
        *,
        mime_type: str,
        file_name: str = "media",
        kind: str = "source",
        source: str = "whatsapp",
        parent_id: str | None = None,
        run_id: str | None = None,
    ) -> MediaAsset:
        if not data or len(data) > self._max_bytes:
            raise MediaRejected("Mídia vazia ou acima do limite configurado.")
        if not mime_type or len(mime_type) > 128 or "/" not in mime_type:
            raise MediaRejected("Tipo de mídia inválido.")
        clean_name = Path(file_name).name[:160] or "media"
        digest = hashlib.sha256(data).hexdigest()
        existing = (
            self._find(digest, kind, parent_id, run_id) if kind == "source" else None
        )
        if existing is not None:
            return existing
        asset_id = uuid4().hex
        suffix = Path(clean_name).suffix.lower()
        if not suffix:
            suffix = mimetypes.guess_extension(mime_type) or ".bin"
        relative = Path(digest[:2]) / f"{asset_id}{suffix}"
        target = self._root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_bytes(data)
        os.replace(temporary, target)
        created = datetime.now(UTC).isoformat()
        with self._connection() as connection, transaction(connection):
            connection.execute(
                "INSERT INTO media_assets "
                "(id,sha256,path,mime_type,file_name,kind,parent_id,run_id,"
                "source,size_bytes,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    asset_id,
                    digest,
                    str(relative),
                    mime_type,
                    clean_name,
                    kind,
                    parent_id,
                    run_id,
                    source,
                    len(data),
                    created,
                ),
            )
        return MediaAsset(
            asset_id,
            digest,
            target,
            mime_type,
            clean_name,
            kind,
            parent_id,
            run_id,
            source,
            len(data),
            created,
        )

    def get(self, asset_id: str) -> MediaAsset | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM media_assets WHERE id = ?", (asset_id,)
            ).fetchone()
        return None if row is None else self._asset(row)

    def read(self, asset_id: str) -> bytes:
        asset = self.get(asset_id)
        if asset is None:
            raise MediaRejected("Ativo de mídia não encontrado.")
        try:
            data = asset.path.read_bytes()
        except OSError:
            raise MediaRejected("Arquivo de mídia indisponível.") from None
        if hashlib.sha256(data).hexdigest() != asset.sha256:
            raise MediaRejected("Hash do ativo de mídia não confere.")
        return data

    def withdraw(self, run_id: str, file_name: str) -> None:
        """Tira da entrega da execução as versões já substituídas; o arquivo fica."""
        with self._connection() as connection, transaction(connection):
            connection.execute(
                "UPDATE media_assets SET run_id = NULL "
                "WHERE run_id = ? AND file_name = ?",
                (run_id, file_name),
            )

    def outputs_for_run(self, run_id: str) -> list[MediaAsset]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM media_assets WHERE run_id = ? "
                "AND kind <> 'source' ORDER BY created_at, id",
                (run_id,),
            ).fetchall()
        return [self._asset(row) for row in rows]

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = connect(self._db_path)
        try:
            yield connection
        finally:
            connection.close()

    def _find(
        self, digest: str, kind: str, parent_id: str | None, run_id: str | None
    ) -> MediaAsset | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM media_assets WHERE sha256=? AND kind=? "
                "AND parent_id IS ? AND run_id IS ?",
                (digest, kind, parent_id, run_id),
            ).fetchone()
        return None if row is None else self._asset(row)

    def _asset(self, row: sqlite3.Row) -> MediaAsset:
        return MediaAsset(
            id=row["id"],
            sha256=row["sha256"],
            path=self._root / row["path"],
            mime_type=row["mime_type"],
            file_name=row["file_name"],
            kind=row["kind"],
            parent_id=row["parent_id"],
            run_id=row["run_id"],
            source=row["source"],
            size_bytes=row["size_bytes"],
            created_at=row["created_at"],
        )
