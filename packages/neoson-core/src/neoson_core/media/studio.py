"""Persistência de rascunhos e operações locais do studio de mídia."""

import io
import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from neoson_core.infrastructure.db import connect, migrate, transaction
from neoson_core.media.assets import MediaRejected

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


@dataclass(frozen=True, slots=True)
class StudioDraft:
    session_id: UUID
    current_asset_id: str
    history: tuple[str, ...]
    created_at: str
    updated_at: str


class StudioDraftStore:
    """Guarda o estado do studio separado dos ativos derivados."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        with self._connection() as connection:
            migrate(connection)

    def get(self, session_id: UUID) -> StudioDraft | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM media_studio_drafts WHERE session_id = ?",
                (str(session_id),),
            ).fetchone()
        return None if row is None else self._draft(row)

    def start(self, session_id: UUID, asset_id: str) -> StudioDraft:
        now = _now()
        with self._connection() as connection, transaction(connection):
            connection.execute(
                "INSERT INTO media_studio_drafts "
                "(session_id,current_asset_id,created_at,updated_at) "
                "VALUES (?,?,?,?) "
                "ON CONFLICT(session_id) DO UPDATE SET "
                "current_asset_id=excluded.current_asset_id, "
                "history_json='[]', "
                "updated_at=excluded.updated_at",
                (str(session_id), asset_id, now, now),
            )
        draft = self.get(session_id)
        if draft is None:  # pragma: no cover - guarded by the transaction above
            raise RuntimeError("Rascunho não foi criado.")
        return draft

    def set_current(self, session_id: UUID, asset_id: str) -> StudioDraft:
        draft = self._required(session_id)
        return self._replace(
            draft,
            current_asset_id=asset_id,
            history=(*draft.history, draft.current_asset_id),
        )

    def undo(self, session_id: UUID) -> StudioDraft:
        draft = self._required(session_id)
        if not draft.history:
            return draft
        return self._replace(
            draft,
            current_asset_id=draft.history[-1],
            history=draft.history[:-1],
        )

    def cancel(self, session_id: UUID) -> None:
        with self._connection() as connection, transaction(connection):
            connection.execute(
                "DELETE FROM media_studio_drafts WHERE session_id = ?",
                (str(session_id),),
            )

    def _replace(
        self,
        draft: StudioDraft,
        *,
        current_asset_id: str,
        history: tuple[str, ...],
    ) -> StudioDraft:
        updated = _now()
        with self._connection() as connection, transaction(connection):
            connection.execute(
                "UPDATE media_studio_drafts SET current_asset_id=?, "
                "history_json=?, updated_at=? WHERE session_id=?",
                (
                    current_asset_id,
                    json.dumps(history),
                    updated,
                    str(draft.session_id),
                ),
            )
        result = self.get(draft.session_id)
        if result is None:  # pragma: no cover - guarded by the transaction above
            raise RuntimeError("Rascunho desapareceu durante a atualização.")
        return result

    def _required(self, session_id: UUID) -> StudioDraft:
        draft = self.get(session_id)
        if draft is None:
            raise MediaRejected("Não há um studio ativo nesta conversa.")
        return draft

    @staticmethod
    def _draft(row: sqlite3.Row) -> StudioDraft:
        return StudioDraft(
            session_id=UUID(row["session_id"]),
            current_asset_id=row["current_asset_id"],
            history=tuple(json.loads(row["history_json"])),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = connect(self._db_path)
        try:
            yield connection
        finally:
            connection.close()


def composite_background(source: bytes, background: str) -> bytes:
    """Coloca um fundo local sob uma imagem que já tenha transparência."""
    try:
        from PIL import Image
    except ImportError:
        raise MediaRejected("Instale o extra de mídia com Pillow.") from None
    try:
        with Image.open(io.BytesIO(source)) as opened:
            subject = opened.convert("RGBA")
            if subject.getchannel("A").getextrema() == (255, 255):
                raise MediaRejected("Remova o fundo antes de aplicar um novo ambiente.")
            canvas = _background(subject.size, background, Image)
            canvas.alpha_composite(subject)
            output = io.BytesIO()
            canvas.save(output, format="PNG")
            return output.getvalue()
    except MediaRejected:
        raise
    except Exception as error:
        raise MediaRejected("Não consegui aplicar o fundo local.") from error


def _background(size: tuple[int, int], background: str, image_type: Any) -> Any:
    if _HEX.fullmatch(background):
        return image_type.new("RGBA", size, background)
    if background == "transparent":
        return image_type.new("RGBA", size, (0, 0, 0, 0))
    if background in {"sunset", "por-do-sol"}:
        top, bottom = (255, 115, 80, 255), (70, 45, 130, 255)
    elif background in {"neon", "funk"}:
        top, bottom = (245, 25, 140, 255), (20, 35, 100, 255)
    elif background == "gradient":
        top, bottom = (235, 245, 255, 255), (80, 110, 180, 255)
    else:
        raise MediaRejected(
            "Fundo local inválido; use transparente, uma cor #RRGGBB, "
            "gradient, sunset ou neon."
        )
    column = image_type.new("RGBA", (1, size[1]))
    height = max(1, size[1] - 1)
    column.putdata(
        [
            tuple(
                round(a * (1 - y / height) + b * y / height)
                for a, b in zip(top, bottom, strict=True)
            )
            for y in range(size[1])
        ]
    )
    return column.resize(size)


def _now() -> str:
    return datetime.now(UTC).isoformat()
